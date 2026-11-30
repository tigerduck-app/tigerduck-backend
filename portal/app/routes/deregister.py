"""Deregister (hard-delete) a student and all associated data.

`lookup` finds the student by id or name, and by id the receipts of earlier
deregisters. `preview` lists every row the account's deletion removes, table
by table through each cascade, and stores the preview (`admin_previews`). The
deregister runs only on a preview the request names, before it expires and
once, deletes everything, and records a receipt in admin_audit_log under a
reference to the student id that only the portal's key can derive. A repeat
naming the same student id answers with the first report.
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import unicodedata
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

import asyncpg
from asyncpg.exceptions import DeadlockDetectedError
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

from ..audit import audit
from ..db import get_pool
from ..student_ids import deregister_reference, student_id_key

router = APIRouter(prefix="/api/deregister")
logger = logging.getLogger(__name__)

# The sync executor locks a job before the users row its run needs, the other
# way round from here, so Postgres may abort this as a deadlock (server/AGENTS.md).
_ATTEMPTS = 3
ACTION = "user.deregister"
PREVIEW_TTL = timedelta(minutes=10)

# Trimmed before its length is checked; a blank one answers 400.
StudentId = Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)]


class DeregisterRequest(BaseModel):
    preview_id: uuid.UUID
    # Typed by the operator; it must name the previewed account.
    student_id: StudentId
    reason: str = Field(min_length=1, max_length=200)

    @field_validator("reason")
    @classmethod
    def _one_line(cls, v: str) -> str:
        v = v.strip()
        if not v or any(unicodedata.category(c)[0] == "C" or c in "\u2028\u2029" for c in v):
            raise ValueError("reason must be one line")
        return v

    @model_validator(mode="after")
    def _reason_keeps_the_id_out(self) -> DeregisterRequest:
        # The audit row keeps the reason as typed, and never the student id.
        key = student_id_key(self.student_id)
        if key and key in self.reason.upper():
            raise ValueError("reason names the student id")
        return self


class PreviewRequest(BaseModel):
    student_id: StudentId


class LookupRequest(BaseModel):
    # A student id or part of a name.
    q: str = Field(min_length=1, max_length=64)


class CountFailed(Exception):
    """The impact of a deletion could not be counted in full."""


def _iso(ts) -> str | None:
    return ts.isoformat() if ts else None


def _error(code: str, status: int, detail: str | None = None) -> JSONResponse:
    content = {"error": code} if detail is None else {"error": code, "detail": detail}
    return JSONResponse(content=content, status_code=status)


def _reference_key(request: Request) -> str | None:
    """The key a deregister reference is derived with; a development stack
    without one uses a fixed key."""
    settings = request.app.state.settings
    if settings.deregister_reference_key:
        return settings.deregister_reference_key
    return "development" if settings.env == "development" else None


# A student id matches whole, as login keys it ($2); anything else is part of a name.
_LOOKUP_SQL = """
WITH found AS (
    SELECT id FROM users WHERE student_id = $2
), named AS (
    SELECT id FROM users
    WHERE NOT EXISTS (SELECT 1 FROM found)
      AND strpos(lower(display_name), lower($1)) > 0
)
SELECT u.student_id, u.display_name, u.created_at,
       count(d.id) AS devices, max(d.last_seen_at) AS last_active
FROM users u
LEFT JOIN user_devices d ON d.user_id = u.id AND d.deleted_at IS NULL
WHERE u.id IN (SELECT id FROM found UNION ALL SELECT id FROM named)
GROUP BY u.id
ORDER BY max(d.last_seen_at) DESC NULLS LAST, u.student_id
LIMIT 50
"""

_RECEIPTS_SQL = """
SELECT ts, detail->>'receipt' AS receipt FROM admin_audit_log
WHERE action = 'user.deregister' AND detail->>'reference' = $1
ORDER BY ts DESC
"""


@router.post("/lookup")
async def lookup_students(
    body: LookupRequest,
    request: Request,
    pool=Depends(get_pool),
) -> JSONResponse:
    q = body.q
    # A blank term is part of every name.
    if not q.strip():
        return JSONResponse(content={"students": [], "deregistered": []})
    key = _reference_key(request)
    async with pool.acquire() as conn:
        rows = await conn.fetch(_LOOKUP_SQL, q.strip(), student_id_key(q))
        receipts = (
            await conn.fetch(_RECEIPTS_SQL, deregister_reference(key, q)) if key else []
        )
        await audit(conn, request, "user.list", count=len(rows))
    return JSONResponse(
        content={
            "students": [
                {
                    "student_id": r["student_id"],
                    "display_name": r["display_name"],
                    "devices": r["devices"],
                    "last_active": _iso(r["last_active"]),
                    "joined": _iso(r["created_at"]),
                }
                for r in rows
            ],
            "deregistered": [
                {"at": _iso(r["ts"]), "receipt": r["receipt"]} for r in receipts
            ],
        }
    )


@router.post("/preview")
async def preview_student(
    body: PreviewRequest,
    request: Request,
    pool=Depends(get_pool),
) -> JSONResponse:
    """What `deregister_student` would delete, in its report's shape, and
    the preview it runs on."""
    if not body.student_id:
        return _error("student_id_required", 400)
    if _reference_key(request) is None:
        return _error("reference_key_missing", 503, "deregister key not set")
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            "SELECT id, student_id, display_name, created_at FROM users"
            " WHERE student_id = $1",
            student_id_key(body.student_id),
        )
        if row is None:
            return _error("user_not_found", 404)
        try:
            # A savepoint, so a failed count leaves the transaction usable.
            async with conn.transaction():
                device_list, counts, detached = await _snapshot(conn, row["id"])
        except (CountFailed, asyncpg.PostgresError, TimeoutError):
            logger.exception("deregister preview could not count the deletion")
            return _error("count_failed", 500, "could not count every row")
        preview = await conn.fetchrow(
            "INSERT INTO admin_previews (action, expires_at, subject)"
            " VALUES ($1, now() + $2::interval, $3::jsonb) RETURNING id, expires_at",
            ACTION,
            PREVIEW_TTL,
            json.dumps({"user_id": str(row["id"])}),
        )
        await audit(conn, request, "user.view", user_id=row["id"])
    seen = [d["last_seen_at"] for d in device_list if d["last_seen_at"]]
    return JSONResponse(
        content={
            "preview_id": str(preview["id"]),
            "expires_at": _iso(preview["expires_at"]),
            "student_id": row["student_id"],
            "display_name": row["display_name"],
            "account_created_at": _iso(row["created_at"]),
            "last_active": max(seen, default=None),
            "devices": device_list,
            "deleted_counts": counts,
            "detached_counts": detached,
        }
    )


@router.post("")
async def deregister_student(
    body: DeregisterRequest,
    request: Request,
    pool=Depends(get_pool),
) -> JSONResponse:
    if not body.student_id:
        return _error("student_id_required", 400)
    key = _reference_key(request)
    if key is None:
        return _error("reference_key_missing", 503, "deregister key not set")
    reference = deregister_reference(key, body.student_id)
    async with pool.acquire() as conn:
        for attempt in range(1, _ATTEMPTS + 1):
            try:
                async with conn.transaction():
                    outcome = await _deregister(conn, body, reference)
                    if isinstance(outcome, tuple):
                        user_id, outcome = outcome
                        await audit(
                            conn, request, ACTION,
                            user_id=user_id,
                            devices=outcome["devices"],
                            reference=reference,
                            receipt=outcome["receipt"],
                            deleted_counts=outcome["deleted_counts"],
                            detached_counts=outcome["detached_counts"],
                            reason=body.reason,
                        )
                break
            except DeadlockDetectedError:
                if attempt == _ATTEMPTS:
                    raise
                logger.warning("deregister aborted as a deadlock, attempt %d", attempt)
                # Jittered, so the transaction it lost to can finish first.
                await asyncio.sleep(random.uniform(0.1, 0.5))
            except CountFailed:
                logger.exception("deregister could not count the deletion")
                return _error("count_failed", 500, "could not count every row")
            except TimeoutError:
                # The pool's command_timeout ended a statement; the transaction rolled back.
                logger.exception("deregister timed out")
                return _error("timed_out", 504, "timed out, nothing deleted")
    return outcome if isinstance(outcome, JSONResponse) else JSONResponse(content=outcome)


async def _deregister(
    conn, body: DeregisterRequest, reference: str
) -> JSONResponse | tuple[uuid.UUID, dict]:
    """One attempt, in the caller's transaction: check the preview, delete
    the account and store the report on the preview. Returns the account's
    id and the report, or the response to send as it is: a refusal, or the
    stored report when the same student id repeats a deregister whose answer
    was lost."""
    preview = await conn.fetchrow(
        "SELECT subject->>'user_id' AS user_id, expires_at, result"
        " FROM admin_previews WHERE id = $1 AND action = $2 FOR UPDATE",
        body.preview_id,
        ACTION,
    )
    if preview is None:
        return _error("preview_not_found", 404, "preview not found")
    if preview["result"] is not None:
        done = json.loads(preview["result"])
        if done.pop("reference", None) != reference:
            return _error("preview_used", 409, "preview already used")
        return JSONResponse(content={**done, "student_id": student_id_key(body.student_id)})
    if preview["expires_at"] <= datetime.now(UTC):
        return _error("preview_expired", 410, "preview expired")
    user_id = uuid.UUID(preview["user_id"])
    row = await conn.fetchrow(
        "SELECT student_id, created_at FROM users WHERE id = $1", user_id
    )
    if row is None:
        return _error("user_not_found", 404)
    if row["student_id"] != student_id_key(body.student_id):
        return _error("student_id_mismatch", 409, "student id does not match the preview")

    deleted = await _delete_account(conn, user_id)
    if deleted is None:
        return _error("user_not_found", 404)
    device_list, counts, detached = deleted
    # Counts only: it outlives the account, as the stored result does.
    report = {
        "deleted": True,
        "timestamp": datetime.now(UTC).isoformat(),
        "receipt": str(body.preview_id),
        "account_created_at": _iso(row["created_at"]),
        "devices": len(device_list),
        "deleted_counts": counts,
        "detached_counts": detached,
    }
    # Kept under the reference, never the student id it stands for.
    await conn.execute(
        "UPDATE admin_previews SET result = $2::jsonb WHERE id = $1",
        body.preview_id,
        json.dumps({**report, "reference": reference}),
    )
    return user_id, {**report, "student_id": row["student_id"]}


async def _delete_account(conn, user_id) -> tuple[list[dict], dict, dict] | None:
    """Delete the account and return `_snapshot` of what went, or None when
    another deregister deleted it first."""
    # The order sign-in takes (`lock_accounts`), then the account the retention
    # purges lock (`delete_in_batches`), before any row of either: see server/AGENTS.md.
    await conn.execute(
        "SELECT 1 FROM external_accounts WHERE user_id = $1 ORDER BY id FOR UPDATE",
        user_id,
    )
    if await conn.fetchval("SELECT 1 FROM users WHERE id = $1 FOR UPDATE", user_id) is None:
        return None
    snapshot = await _snapshot(conn, user_id)
    await conn.execute(
        """DELETE FROM external_account_credentials
           WHERE external_account_id IN (
               SELECT id FROM external_accounts WHERE user_id = $1
           )""",
        user_id,
    )
    await conn.execute("DELETE FROM external_accounts WHERE user_id = $1", user_id)
    await conn.execute("DELETE FROM users WHERE id = $1", user_id)
    return snapshot


# Every foreign key, by its first column and its column count, with its
# ON DELETE action: c cascade, n set null, d set default, a no action,
# r restrict.
_FOREIGN_KEYS = """
SELECT c.conrelid::regclass::text AS child, quote_ident(ca.attname) AS child_column,
       c.confrelid::regclass::text AS parent, quote_ident(pa.attname) AS parent_column,
       c.confdeltype::text AS on_delete, cardinality(c.conkey) AS columns
FROM pg_constraint c
JOIN pg_attribute ca ON ca.attrelid = c.conrelid AND ca.attnum = c.conkey[1]
JOIN pg_attribute pa ON pa.attrelid = c.confrelid AND pa.attnum = c.confkey[1]
WHERE c.contype = 'f'
ORDER BY 1, 2
"""


async def _impact(conn, user_id) -> tuple[dict, dict]:
    """The rows the account's deletion removes, per table reached through
    `ON DELETE CASCADE` from `users`, and the rows it keeps with a column
    set to null, per `table.column`. Raises CountFailed for a reference
    that would refuse the deletion or that it cannot follow."""
    fks = await conn.fetch(_FOREIGN_KEYS)
    cascades: dict[str, list] = {"users": []}
    reached = ["users"]
    while reached:
        parent = reached.pop()
        for fk in fks:
            if fk["parent"] != parent or fk["on_delete"] != "c":
                continue
            if fk["columns"] != 1:
                raise CountFailed(f"{fk['child']} references {parent} by several columns")
            if fk["child"] not in cascades:
                cascades[fk["child"]] = []
                reached.append(fk["child"])
            cascades[fk["child"]].append(fk)

    def where(table: str, path: tuple[str, ...] = ()) -> str:
        if table == "users":
            return "id = $1"
        parts = []
        for fk in cascades[table]:
            if fk["parent"] in (*path, table):
                raise CountFailed(f"{table} cascades in a cycle through {fk['parent']}")
            parts.append(
                f"{fk['child_column']} IN (SELECT {fk['parent_column']} FROM {fk['parent']}"
                f" WHERE {where(fk['parent'], (*path, table))})"
            )
        return " OR ".join(f"({p})" for p in parts) or "false"

    deleted = {
        table: await conn.fetchval(f"SELECT count(*) FROM {table} WHERE {where(table)}", user_id)
        for table in sorted(cascades)
    }
    detached = {}
    for fk in fks:
        if fk["parent"] not in cascades or fk["on_delete"] == "c":
            continue
        if fk["columns"] != 1:
            raise CountFailed(f"{fk['child']} references {fk['parent']} by several columns")
        # A row with a null cascade column is kept, and `IN` gives null for it.
        kept = f"({where(fk['child'])}) IS NOT TRUE" if fk["child"] in cascades else "true"
        n = await conn.fetchval(
            f"SELECT count(*) FROM {fk['child']} WHERE {kept} AND {fk['child_column']} IN"
            f" (SELECT {fk['parent_column']} FROM {fk['parent']} WHERE {where(fk['parent'])})",
            user_id,
        )
        if not n:
            continue
        if fk["on_delete"] in ("a", "r"):
            raise CountFailed(f"{fk['child']}.{fk['child_column']} refuses the deletion")
        detached[f"{fk['child']}.{fk['child_column']}"] = n
    return deleted, detached


async def _snapshot(conn, user_id) -> tuple[list[dict], dict, dict]:
    """The student's registered devices, and `_impact` of the deletion."""
    devices = await conn.fetch(
        "SELECT id, client_device_id, platform, app_version, os_version, last_seen_at "
        "FROM user_devices WHERE user_id = $1 AND deleted_at IS NULL",
        user_id,
    )
    device_list = [
        {
            "device_id": str(d["id"]),
            "client_device_id": d["client_device_id"],
            "platform": d["platform"],
            "app_version": d["app_version"],
            "os_version": d["os_version"],
            "last_seen_at": d["last_seen_at"].isoformat() if d["last_seen_at"] else None,
        }
        for d in devices
    ]
    deleted, detached = await _impact(conn, user_id)
    return device_list, deleted, detached
