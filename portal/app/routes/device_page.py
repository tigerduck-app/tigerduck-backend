"""The Device page (docs/portal/MOCK-SPEC.md 2.7): one device by the id the
Devices list gives it, a signed-in device's `user_devices.id` or an app's
`device_registrations.device_id` when it never signed in. It shows the
device, its bulletin push state and its pushes; a signed-in device links to
its student."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from ..audit import audit
from ..db import get_pool, jsonb
from .devices import REGISTRATION_PLATFORM_SQL, REGISTRATION_TOKEN_SQL
from .student import (
    CRASH_DETAIL,
    DEVICE_SELECT,
    PAGE,
    crash_entry,
    device_view,
    next_cursor,
    parse_cursor,
    push_entry,
)

router = APIRouter(prefix="/api/devices")

_SIGNED_IN_SQL = f"""{DEVICE_SELECT}
WHERE id = $1 AND deleted_at IS NULL
  AND user_id IN (SELECT id FROM users WHERE deleted_at IS NULL)"""

_REGISTRATION_SQL = f"""
SELECT r.device_id, {REGISTRATION_PLATFORM_SQL} AS platform, r.platform = 'android' AS android,
       r.apns_env, r.server_push_enabled, r.linked_user_id,
       {REGISTRATION_TOKEN_SQL} IS NOT NULL AS has_token, r.created_at, r.updated_at
FROM device_registrations r
WHERE r.device_id = $1
"""

# A signed-in device's bulletin rules and pushes: its own subscriptions and
# the deliveries of the bulletin channel.
_SIGNED_IN_BULLETIN_SQL = """
SELECT (SELECT count(*) FROM user_bulletin_subscriptions WHERE device_id = $1 AND enabled) AS subscriptions,
       (SELECT max(pd.sent_at) FROM push_deliveries pd JOIN push_jobs pj ON pj.id = pd.push_job_id
        WHERE pd.device_id = $1 AND pj.channel = 'bulletin' AND pd.status = 'sent') AS last_push_at
"""

# An anonymous registration's, keyed by its id.
_BULLETIN_SQL = """
SELECT (SELECT count(*) FROM bulletin_subscriptions WHERE device_id = $1 AND enabled) AS subscriptions,
       (SELECT max(sent_at) FROM bulletin_dispatches WHERE device_id = $1 AND status = 'sent')
           AS last_push_at
"""

# A signed-in device's settled deliveries; an anonymous one's bulletin
# dispatches. $2, $3 the cursor, $4 a page and one.
_SIGNED_IN_PUSHES_SQL = """
SELECT 'd' || pd.id AS id, COALESCE(pd.sent_at, pd.updated_at) AS at, pj.id AS job_id,
       pj.channel, pj.payload, pd.status, pd.failure_code AS code
FROM push_deliveries pd
JOIN push_jobs pj ON pj.id = pd.push_job_id
WHERE pd.device_id = $1 AND pd.status IN ('sent', 'failed')
  AND (COALESCE(pd.sent_at, pd.updated_at), 'd' || pd.id) < ($2, $3)
ORDER BY 2 DESC, 1 DESC
LIMIT $4
"""

# The device's crash reports: a signed-in device's by its row, an app that
# never signed in by its own id ($1 or $5). $2, $3 the cursor, $4 a page and one.
_CRASHES_SQL = f"""
SELECT 'k' || k.id AS id, k.occurred_at AS at, {CRASH_DETAIL} AS d
FROM crash_reports k
WHERE (k.device_id = $1 OR (k.device_id IS NULL AND k.client_device_id = $5))
  AND (k.occurred_at, 'k' || k.id) < ($2, $3)
ORDER BY 2 DESC, 1 DESC
LIMIT $4
"""

_DISPATCHES_SQL = """
SELECT 'b' || d.id AS id, COALESCE(d.sent_at, d.updated_at) AS at, b.title, d.status,
       left(d.last_error, 80) AS code
FROM bulletin_dispatches d
JOIN bulletins b ON b.id = d.bulletin_id
WHERE d.device_id = $1 AND d.status IN ('sent', 'failed')
  AND (COALESCE(d.sent_at, d.updated_at), 'b' || d.id) < ($2, $3)
ORDER BY 2 DESC, 1 DESC
LIMIT $4
"""


def _as_uuid(device_id: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(device_id)
    except ValueError:
        return None


async def _signed_in(conn, device_id: str):
    as_uuid = _as_uuid(device_id)
    return await conn.fetchrow(_SIGNED_IN_SQL, as_uuid) if as_uuid else None


def _registration_view(row) -> dict:
    return {
        "device_id": row["device_id"],
        "client_device_id": row["device_id"],
        "platform": row["platform"],
        "model": "",
        "app_version": None,
        "app_build": None,
        "os_version": None,
        "push_token": (
            {"provider": "fcm" if row["android"] else "apns", "environment": row["apns_env"]}
            if row["has_token"]
            else None
        ),
        "notifications": None,
        "last_seen_at": row["updated_at"],
        "created_at": row["created_at"],
        "switches": {"bulletin_push": row["server_push_enabled"]},
        "overrides": {},
    }


@router.get("/{device_id}")
async def device_detail(
    device_id: str, request: Request, pool: Annotated[Any, Depends(get_pool)]
) -> dict:
    async with pool.acquire() as conn:
        signed_in = await _signed_in(conn, device_id)
        if signed_in is not None:
            await audit(conn, request, "student.view", user_id=signed_in["user_id"])
            view = device_view(signed_in)
            bulletin = await conn.fetchrow(_SIGNED_IN_BULLETIN_SQL, signed_in["id"])
            user_id = signed_in["user_id"]
            enabled = view["switches"]["bulletin_push"]
        else:
            registration = await conn.fetchrow(_REGISTRATION_SQL, device_id)
            if registration is None:
                raise HTTPException(404, "device not found")
            await audit(conn, request, "device.view", registration_id=device_id)
            view = _registration_view(registration)
            bulletin = await conn.fetchrow(_BULLETIN_SQL, device_id)
            user_id = registration["linked_user_id"]
            enabled = registration["server_push_enabled"]
    return {
        "device": view,
        "user_id": str(user_id) if user_id else None,
        "bulletin": {
            "enabled": enabled,
            "subscriptions": bulletin["subscriptions"],
            "last_push_at": bulletin["last_push_at"],
        },
    }


def _push(row) -> dict:
    title, detail, tone, status = push_entry(
        {"channel": row["channel"], "payload": row["payload"], "status": row["status"], "code": row["code"]}
    )
    return {"title": title, "detail": detail, "tone": tone, "status": status, "push_job_id": row["job_id"]}


def _dispatch(row) -> dict:
    sent = row["status"] == "sent"
    return {
        "title": row["title"],
        "detail": None,
        "tone": "ok" if sent else "bad",
        "status": "Accepted" if sent else (row["code"] or "Failed"),
    }


@router.get("/{device_id}/timeline")
async def device_timeline(
    device_id: str,
    request: Request,
    pool: Annotated[Any, Depends(get_pool)],
    before: Annotated[str | None, Query(max_length=100)] = None,
    kinds: Annotated[str, Query(max_length=200)] = "",
) -> dict:
    at, last = parse_cursor(before)
    asked = kinds.split(",") if kinds else ("push", "crash")
    async with pool.acquire() as conn:
        signed_in = await _signed_in(conn, device_id)
        if signed_in is not None:
            await audit(conn, request, "student.view", user_id=signed_in["user_id"])
            pushes = _SIGNED_IN_PUSHES_SQL, signed_in["id"], _push
            crashed_on = signed_in["id"], None
        else:
            if not await conn.fetchval("SELECT EXISTS (SELECT 1 FROM device_registrations WHERE device_id = $1)", device_id):
                raise HTTPException(404, "device not found")
            await audit(conn, request, "device.view", registration_id=device_id)
            pushes = _DISPATCHES_SQL, device_id, _dispatch
            crashed_on = None, device_id
        entries = []
        if "push" in asked:
            sql, key, shown = pushes
            entries += [
                {"id": r["id"], "at": r["at"], "kind": "push", "device_id": None, **shown(r)}
                for r in await conn.fetch(sql, key, at, last, PAGE + 1)
            ]
        if "crash" in asked:
            entries += [
                {"id": r["id"], "at": r["at"], "kind": "crash", "device_id": None, **crash_entry(jsonb(r["d"]))}
                for r in await conn.fetch(_CRASHES_SQL, crashed_on[0], at, last, PAGE + 1, crashed_on[1])
            ]
    # Each source's newest after the cursor, merged.
    entries.sort(key=lambda e: (e["at"], e["id"]), reverse=True)
    shown_entries = entries[:PAGE]
    more = len(entries) > PAGE
    return {"entries": shown_entries, "next_before": next_cursor(shown_entries) if more else None}

