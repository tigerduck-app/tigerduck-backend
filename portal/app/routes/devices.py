"""Registered-devices list, read directly from the v3 tables.

Replaces the old `/v2/devices` proxy: the portal now reads
`users` + `user_devices` + `device_push_tokens` over the tigerduck-db
network instead of calling the public backend API. Response shape is kept
identical to what the SPA already consumes (`DeviceRow`), so the v3 origin
is transparent to the frontend.

Field mapping (v2 device_registrations → v3):
  device_id        ← user_devices.id            (server UUID, stable key)
  user_id          ← users.student_id           (human-meaningful owner)
  user_uuid        ← users.id                   (the student page's key)
  device_class     ← user_devices.device_class, or from platform for a row
                     registered before that column (ios→iphone, ipados→ipad,
                     macos→mac, else "")
  bundle_id/apns_env ← the device's push token row
  has_pts_token    ← a push_to_start token exists
  has_device_token ← a standard token exists
"""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from ..audit import audit
from ..db import get_pool
from ..lists import NAME_ORDER, ListQuery, ListSpec, list_page, matching_rows, version_order
from ..switches import acting

router = APIRouter(prefix="/api/devices")

# The stored form factor, or the one a pre-column row's platform implies.
DEVICE_CLASS_SQL = """COALESCE(NULLIF(ud.device_class, ''), CASE ud.platform
            WHEN 'ios'    THEN 'iphone'
            WHEN 'ipados' THEN 'ipad'
            WHEN 'macos'  THEN 'mac'
            ELSE ''
        END)"""

_LIST_SQL = """
WITH dev AS (
    SELECT
        ud.id::text                            AS device_id,
        COALESCE(u.student_id, u.id::text)     AS user_id,
        u.id::text                             AS user_uuid,
        ud.platform                            AS platform,
        """ + DEVICE_CLASS_SQL + """         AS device_class,
        """ + acting("server_push", "ud") + """ AS server_push_enabled,
        ud.created_at                          AS created_at,
        ud.updated_at                          AS updated_at,
        ud.client_device_id                    AS client_device_id,
        ud.app_version                         AS app_version,
        ud.os_version                          AS os_version,
        """ + acting("cloud_sync", "ud") + """ AS cloud_sync_enabled,
        ud.last_seen_at                        AS last_seen_at,
        u.student_id                           AS student_id,
        u.display_name                         AS display_name,
        (
            SELECT t.bundle_id FROM device_push_tokens t
            WHERE t.device_id = ud.id AND t.status = 'active'
            ORDER BY (t.token_kind = 'standard') DESC NULLS LAST, t.id
            LIMIT 1
        )                                      AS bundle_id,
        (
            SELECT t.environment FROM device_push_tokens t
            WHERE t.device_id = ud.id AND t.status = 'active'
            ORDER BY (t.token_kind = 'standard') DESC NULLS LAST, t.id
            LIMIT 1
        )                                      AS apns_env,
        EXISTS(
            SELECT 1 FROM device_push_tokens t
            WHERE t.device_id = ud.id
              AND t.token_kind = 'push_to_start' AND t.status = 'active'
        )                                      AS has_pts_token,
        EXISTS(
            SELECT 1 FROM device_push_tokens t
            WHERE t.device_id = ud.id
              AND t.token_kind = 'standard' AND t.status = 'active'
              AND t.provider = 'apns'
        )                                      AS has_device_token,
        EXISTS(
            SELECT 1 FROM device_push_tokens t
            WHERE t.device_id = ud.id
              AND t.token_kind = 'standard' AND t.status = 'active'
              AND t.provider = 'fcm'
        )                                      AS has_fcm_token
    FROM user_devices ud
    JOIN users u ON u.id = ud.user_id
    WHERE ud.deleted_at IS NULL
)
SELECT * FROM dev
WHERE (
    $1::text IS NULL
    OR lower(client_device_id) LIKE $1
    OR lower(COALESCE(student_id, '')) LIKE $1
    OR lower(COALESCE(display_name, '')) LIKE $1
    OR device_id LIKE $1
)
ORDER BY updated_at DESC, device_id
LIMIT $2 OFFSET $3
"""

_COUNT_SQL = """
SELECT count(*)
FROM user_devices ud
JOIN users u ON u.id = ud.user_id
WHERE ud.deleted_at IS NULL
  AND (
    $1::text IS NULL
    OR lower(ud.client_device_id) LIKE $1
    OR lower(COALESCE(u.student_id, '')) LIKE $1
    OR lower(COALESCE(u.display_name, '')) LIKE $1
    OR ud.id::text LIKE $1
  )
"""


def _row_to_device(r) -> dict:
    return {
        "device_id": r["device_id"],
        "user_id": r["user_id"],
        "user_uuid": r["user_uuid"],
        "client_device_id": r["client_device_id"],
        "student_id": r["student_id"],
        "display_name": r["display_name"],
        "platform": r["platform"],
        "device_class": r["device_class"],
        "bundle_id": r["bundle_id"] or "",
        "apns_env": r["apns_env"] or "",
        "server_push_enabled": r["server_push_enabled"],
        "has_pts_token": r["has_pts_token"],
        "has_device_token": r["has_device_token"],
        "has_fcm_token": r["has_fcm_token"],
        "app_version": r["app_version"] or None,
        "os_version": r["os_version"] or None,
        "cloud_sync_enabled": r["cloud_sync_enabled"],
        "last_seen_at": r["last_seen_at"].isoformat() if r["last_seen_at"] else None,
        "created_at": r["created_at"].isoformat() if r["created_at"] else None,
        "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
    }


@router.get("")
async def list_devices(
    request: Request,
    pool=Depends(get_pool),
    # The Devices page loads every device at once for its own sorting and charts.
    limit: int = Query(default=200, ge=1, le=10_000),
    offset: int = Query(default=0, ge=0),
    search: str | None = Query(default=None, max_length=128),
) -> JSONResponse:
    needle = None
    if search and search.strip():
        needle = f"%{search.strip().lower()}%"
    async with pool.acquire() as conn:
        total = await conn.fetchval(_COUNT_SQL, needle)
        rows = await conn.fetch(_LIST_SQL, needle, limit, offset)
        await audit(conn, request, "user.list", count=len(rows))
    return JSONResponse(
        content={
            "items": [_row_to_device(r) for r in rows],
            "total": int(total or 0),
        }
    )


# A registration `r`'s platform as a signed-in device names it.
REGISTRATION_PLATFORM_SQL = """CASE WHEN r.platform = 'android' THEN 'android'
            WHEN r.device_class = 'ipad' THEN 'ipados'
            WHEN r.device_class = 'mac' THEN 'macos'
            ELSE 'ios' END"""
# The token a registration `r`'s pushes go to, or null (`_delivery_token` in
# server/routes/user_devices.py): Android keeps its FCM token in pts_token_hex.
REGISTRATION_TOKEN_SQL = """NULLIF(CASE WHEN r.platform = 'android' THEN r.pts_token_hex
                   ELSE r.device_token_hex END, '')"""

# The Devices page's server-paged list (docs/portal/MOCK-SPEC.md 2.5): signed-in
# devices, and the registrations of apps that never signed in.
_QUERY_SQL = """
SELECT ud.id::text AS device_id, ud.client_device_id, u.id::text AS user_id,
       u.student_id, u.display_name, ud.platform,
       COALESCE(ud.device_model, '') AS model,
       NULLIF(ud.app_version, '') AS app_version, NULLIF(ud.app_build, '') AS app_build,
       NULLIF(ud.os_version, '') AS os_version,
       CASE WHEN NOT EXISTS (
                SELECT 1 FROM device_push_tokens t
                WHERE t.device_id = ud.id AND t.token_kind = 'standard' AND t.status = 'active'
            ) THEN 'no_token'
            WHEN """ + acting("server_push", "ud") + """ THEN 'on' ELSE 'off' END AS push,
       """ + acting("cloud_sync", "ud") + """ AS cloud_sync,
       COALESCE(ud.last_seen_at, ud.created_at) AS last_seen_at, ud.created_at,
       'signed_in' AS account_filter
FROM user_devices ud
JOIN users u ON u.id = ud.user_id AND u.deleted_at IS NULL
WHERE ud.deleted_at IS NULL
UNION ALL
SELECT r.device_id, r.device_id, NULL, NULL, NULL,
       """ + REGISTRATION_PLATFORM_SQL + """,
       '', NULL, NULL, NULL,
       CASE WHEN """ + REGISTRATION_TOKEN_SQL + """ IS NULL THEN 'no_token'
            WHEN r.server_push_enabled THEN 'on' ELSE 'off' END,
       NULL, r.updated_at, r.created_at, 'none'
FROM device_registrations r
WHERE r.linked_user_id IS NULL
"""

DEVICES = ListSpec(
    base_sql=f"""
SELECT *, COALESCE(app_version, 'none') AS app_version_filter,
       {version_order("app_version")} AS app_version_order,
       CASE WHEN cloud_sync IS NULL THEN 'none' WHEN cloud_sync THEN 'on' ELSE 'off' END
           AS cloud_sync_filter
FROM ({_QUERY_SQL}) d
""",
    match_sql=(
        "(strpos(lower(device_id), lower($1)) > 0"
        " OR strpos(lower(client_device_id), lower($1)) > 0"
        " OR strpos(lower(COALESCE(student_id, '')), lower($1)) > 0"
        " OR strpos(lower(COALESCE(display_name, '')), lower($1)) > 0)"
    ),
    filters={
        "account": "account_filter",
        "platform": "platform",
        "app_version": "app_version_filter",
        "push": "push",
        "cloud_sync": "cloud_sync_filter",
    },
    sorts={
        "last_seen_at": "last_seen_at",
        "created_at": "created_at",
        "student_id": "student_id",
        "display_name": NAME_ORDER,
        "platform": "platform",
        "app_version": "app_version_order",
        "os_version": "os_version",
        "model": "model",
    },
    default_sort="-last_seen_at",
    # A signed-in device and an app that never signed in may share an id.
    unique="device_id, user_id",
    facet_order_sql={
        "account": "array_position(ARRAY['signed_in', 'none'], account_filter)",
        "platform": "platform",
        "app_version": (
            f"(app_version_filter = 'none'), {version_order('app_version_filter')} DESC NULLS LAST,"
            " app_version_filter DESC"
        ),
        "push": "array_position(ARRAY['on', 'off', 'no_token'], push)",
        "cloud_sync": "array_position(ARRAY['on', 'off', 'none'], cloud_sync_filter)",
    },
)

_ROW = (
    "device_id", "client_device_id", "user_id", "student_id", "display_name", "platform", "model",
    "app_version", "app_build", "os_version", "push", "cloud_sync", "last_seen_at", "created_at",
)


@router.post("/query")
async def query_devices(request: Request, query: ListQuery, pool=Depends(get_pool)) -> dict:
    async with pool.acquire() as conn:
        page = await list_page(conn, DEVICES, query)
        await audit(conn, request, "user.list", count=len(page["items"]))
    page["items"] = [{k: r[k] for k in _ROW} for r in page["items"]]
    return page


def _picked(body: dict, key: str) -> list[str]:
    ids = body.get(key, [])
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise HTTPException(422, f"{key} must be a list of ids")
    return ids


def _changed(now: int, expect: int) -> HTTPException:
    return HTTPException(
        409, f"The filters now match {now} devices, not {expect}. Nothing was deregistered."
    )


@router.post("/deregister")
async def deregister_devices(
    request: Request,
    pool=Depends(get_pool),
    body: dict = Body(default={}),
) -> JSONResponse:
    """Deregisters the picked signed-in `device_ids` and `registration_ids`
    of apps that never signed in, or with `match` and `expect` every row the
    list's search and filters keep, refused when they no longer match
    `expect` rows (Q68)."""
    match = None
    if "match" in body:
        try:
            match = ListQuery.model_validate(body["match"])
        except ValidationError as e:
            raise HTTPException(422, "match is not a device query") from e
        expect = body.get("expect")
        if not isinstance(expect, int) or isinstance(expect, bool):
            raise HTTPException(422, "expect must be the count the operator confirmed")
    device_ids = _picked(body, "device_ids")
    registration_ids = _picked(body, "registration_ids")
    if match is None and not device_ids and not registration_ids:
        return JSONResponse(content={"deleted": 0})
    async with pool.acquire() as conn:
        # Atomic: without the explicit transaction each statement
        # autocommits, and a crash between them would leave a soft-deleted
        # device with still-active push tokens. A 409 rolls back the rest.
        async with conn.transaction():
            if match is not None:
                rows = await matching_rows(conn, DEVICES, match, "device_id, user_id")
                await _hold(conn, rows)
                # Held, no row can change; one that changed or appeared since the read shows here.
                held = await matching_rows(conn, DEVICES, match, "device_id, user_id")
                if len(held) != expect or {tuple(r) for r in held} != {tuple(r) for r in rows}:
                    raise _changed(len(held), expect)
                device_ids = [r["device_id"] for r in rows if r["user_id"]]
                registration_ids = [r["device_id"] for r in rows if not r["user_id"]]
            count = await _deregister_signed_in(conn, request, device_ids)
            count += await _silence_anonymous(conn, request, registration_ids)
            if match is not None:
                # A row deregistered, signed in or signed out since the count.
                if count != expect:
                    raise _changed(count, expect)
                await audit(conn, request, "device.deregister_matching", count=count, filters=match.filters)
    return JSONResponse(content={"deleted": count})


async def _lock_accounts(conn, device_ids: list[str]) -> None:
    """The devices' accounts, locked before anything of theirs as every
    sign-in and sign-out locks them."""
    await conn.execute("""
        SELECT a.id FROM external_accounts a
        JOIN user_devices d ON d.user_id = a.user_id
        WHERE d.id::text = ANY($1::text[]) AND d.deleted_at IS NULL
        ORDER BY a.id
        FOR UPDATE OF a
    """, device_ids)


async def _hold(conn, rows) -> None:
    """Locks the matched rows, with the accounts and push tokens a device's
    columns come from, until the transaction ends. The locks are as strong as
    the updates that follow, no stronger: a session refresh inserting a row
    that references the device takes a key-share lock on it while holding
    the old session, which `_sign_out` then waits for."""
    signed_in = [r["device_id"] for r in rows if r["user_id"]]
    anonymous = [r["device_id"] for r in rows if not r["user_id"]]
    await _lock_accounts(conn, signed_in)
    await conn.execute(
        "SELECT 1 FROM user_devices WHERE id::text = ANY($1::text[]) ORDER BY id FOR NO KEY UPDATE", signed_in
    )
    await conn.execute(
        "SELECT 1 FROM device_push_tokens WHERE device_id::text = ANY($1::text[]) ORDER BY id FOR NO KEY UPDATE",
        signed_in,
    )
    await conn.execute(
        "SELECT 1 FROM device_registrations WHERE device_id = ANY($1::text[]) ORDER BY device_id FOR NO KEY UPDATE",
        anonymous,
    )


async def _deregister_signed_in(conn, request: Request, device_ids: list[str]) -> int:
    if not device_ids:
        return 0
    # Signs the devices out as the app's own sign-out does
    # (`delete_device` in server/routes/user_devices.py).
    await _lock_accounts(conn, device_ids)
    deleted = await conn.fetch("""
        UPDATE user_devices
        SET deleted_at = now()
        WHERE id::text = ANY($1::text[])
          AND deleted_at IS NULL
        RETURNING id, user_id, client_device_id
    """, device_ids)
    for d in deleted:
        await audit(
            conn, request, "device.deregister",
            user_id=d["user_id"], device_id=d["id"],
        )
    if deleted:
        await _sign_out(conn, deleted)
        await conn.execute("""
            UPDATE device_push_tokens
            SET status = 'invalidated'
            WHERE device_id::text = ANY($1::text[])
              AND status = 'active'
        """, device_ids)
        # As `release_signed_out` in server/auth/switch_overrides.py.
        await conn.execute("""
            UPDATE admin_sync_overrides
            SET released_at = now(), released_by = 'signed_out'
            WHERE device_id::text = ANY($1::text[]) AND released_at IS NULL
        """, device_ids)
    return len(deleted)


async def _silence_anonymous(conn, request: Request, device_ids: list[str]) -> int:
    """Clears the push token of apps that never signed in, as a token the
    provider refused is cleared (`_forget_dead_token` in
    server/bulletins/dispatcher.py), so pushes stop until the app registers
    again. The registration keeps its secret and subscriptions."""
    if not device_ids:
        return 0
    silenced = await conn.fetch("""
        UPDATE device_registrations
        SET pts_token_hex = CASE WHEN platform = 'android' THEN '' ELSE pts_token_hex END,
            device_token_hex = CASE WHEN platform = 'android' THEN device_token_hex END
        WHERE device_id = ANY($1::text[]) AND linked_user_id IS NULL
        RETURNING device_id
    """, device_ids)
    if silenced:
        await audit(
            conn, request, "device.deregister_anonymous",
            count=len(silenced), device_ids=[r["device_id"] for r in silenced],
        )
    return len(silenced)


async def _sign_out(conn, deleted) -> None:
    """Revoke the deregistered devices' sessions, unlink their anonymous
    registrations and drop a Moodle token no device of its student is left
    for (tigerduck-backend#85)."""
    device_ids = [d["id"] for d in deleted]
    # In id order and repeated, for the reasons `delete_device` gives.
    while live := await conn.fetch("""
        SELECT id FROM auth_sessions
        WHERE device_id = ANY($1::uuid[]) AND revoked_at IS NULL
        ORDER BY id
        FOR UPDATE
    """, device_ids):
        await conn.execute("""
            UPDATE auth_sessions
            SET revoked_at = now(), revoked_reason = 'admin_revoked'
            WHERE id = ANY($1::bigint[])
        """, [r["id"] for r in live])
    await conn.execute("""
        UPDATE device_registrations r
        SET linked_user_id = NULL
        FROM unnest($1::text[], $2::uuid[]) AS d(client_device_id, user_id)
        WHERE r.device_id = d.client_device_id AND r.linked_user_id = d.user_id
    """, [d["client_device_id"] for d in deleted], [d["user_id"] for d in deleted])
    await conn.execute("""
        DELETE FROM external_account_credentials c
        USING external_accounts a
        WHERE c.external_account_id = a.id
          AND a.user_id = ANY($1::uuid[])
          AND NOT EXISTS (
              SELECT 1 FROM user_devices d
              WHERE d.user_id = a.user_id AND d.deleted_at IS NULL
          )
    """, list({d["user_id"] for d in deleted}))
