"""The Student page's reads (docs/portal/MOCK-SPEC.md 2.7), keyed by the
account's internal id: the account and its devices, a timeline merged from
the tables that record what happened, the timetable, and the Sync, Push queue
and Sessions tabs. Each read writes `student.view`, once per operator and
account in 10 minutes. A deleted account answers its deregister receipt only.

Sources the spec adds later are empty until their tables exist: sign-in
failures (R1), applies (R3), notification permission (R18), send attempts
(R20), admin overrides, crashes and interventions."""
from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from ..audit import audit
from ..db import get_pool
from .moodle._push_queue import payload_of, queued, summary
from .users import (
    ACCOUNT_STATE,
    CHANGES_SQL,
    CLASS_REMINDERS_ON,
    COURSES_SQL,
    NOTIFICATION_DOC,
    PUSH_AT,
    PUSH_OUTCOME_ROWS,
    SETTLED_DELIVERIES,
    TERM_SQL,
    WEEK_SQL,
    json_list,
)

router = APIRouter(prefix="/api/students/{user_id}")

VIEW = "student.view"
PAGE = 40
KINDS = ("sign_in", "sync", "push", "course_change", "session")
SWITCHES = {
    "cloud_sync": "cloud_sync_enabled",
    "sync_courses": "sync_courses",
    "sync_assignments": "sync_assignments",
    "sync_live_activity": "sync_live_activity",
    "server_push": "server_push_enabled",
    "bulletin_push": "bulletin_push_enabled",
}
# sync_job_stale_lock_minutes in server/config.py: a running job locked this
# long is one the worker takes back.
STALE_LOCK = timedelta(minutes=10)

_USER_SQL = f"""
SELECT u.id::text, u.student_id, u.display_name, u.locale, u.created_at,
       u.last_login_at, {ACCOUNT_STATE} AS account, {CLASS_REMINDERS_ON} AS class_reminders
FROM users u
LEFT JOIN external_accounts ea ON ea.user_id = u.id AND ea.provider = 'ntust_sso'
{NOTIFICATION_DOC}
WHERE u.id = $1 AND u.deleted_at IS NULL
"""

_RECEIPT_SQL = """
SELECT ts, detail FROM admin_audit_log
WHERE action = 'user.deregister' AND target_user_id = $1
ORDER BY ts DESC LIMIT 1
"""

_DEVICES_SQL = f"""
SELECT id, id::text AS device_id, client_device_id, platform, app_version, deleted_at,
       COALESCE(device_model, '') AS model, NULLIF(app_build, '') AS app_build, os_version,
       COALESCE(last_seen_at, created_at) AS last_seen_at, created_at,
       sync_assignment_reminders, {", ".join(SWITCHES.values())},
       (
           SELECT json_build_object('provider', t.provider, 'environment', t.environment)
           FROM device_push_tokens t
           WHERE t.device_id = user_devices.id AND t.status = 'active'
             AND t.token_kind = 'standard'
           ORDER BY t.id DESC LIMIT 1
       ) AS push_token
FROM user_devices
WHERE user_id = $1 AND deleted_at IS NULL
ORDER BY last_seen_at DESC NULLS LAST, created_at
"""

# Each source newest first and cut to a page, then merged. ($2, $5) is the
# cursor, the last entry shown's time and id, $3 the kinds, $4 a page and one.
# "a" sorts the account's creation below a sign-in of the same instant.
_TIMELINE_SQL = f"""
(SELECT 'sign_in' AS kind, 'a' AS id, created_at AS at, NULL AS device_id,
        '{{"created": true}}'::jsonb AS d
 FROM users WHERE id = $1 AND (created_at, 'a') < ($2, $5) AND 'sign_in' = ANY($3))
UNION ALL
(SELECT 'sync', 'r' || r.id, r.started_at, NULL,
        jsonb_build_object('job_type', j.job_type, 'status', r.status,
                           'fetched', r.fetched_count, 'changed', r.changed_count,
                           'error', left(r.error, 200))
 FROM sync_runs r JOIN sync_jobs j ON j.id = r.sync_job_id
 WHERE r.user_id = $1 AND (r.started_at, 'r' || r.id) < ($2, $5) AND 'sync' = ANY($3)
 ORDER BY 3 DESC, 2 DESC LIMIT $4)
UNION ALL
(SELECT 'push', 'p' || j.id || '-' || COALESCE(pd.id, 0), {PUSH_AT},
        COALESCE(pd.device_id, j.device_id)::text,
        jsonb_build_object('job_id', j.id, 'channel', j.channel, 'payload', j.payload,
                           'status', COALESCE(pd.status, j.status),
                           'code', COALESCE(pd.failure_code, left(j.last_error, 80)))
 {PUSH_OUTCOME_ROWS}
   AND ({PUSH_AT}, 'p' || j.id || '-' || COALESCE(pd.id, 0)) < ($2, $5) AND 'push' = ANY($3)
 ORDER BY 3 DESC, 2 DESC LIMIT $4)
UNION ALL
(SELECT 'course_change', 'c' || ch.id, ch.created_at, NULL,
        jsonb_build_object('kind', ch.kind, 'course_no', ch.course_no, 'name', uc.course_name)
 FROM course_changes ch
 CROSS JOIN LATERAL (
     SELECT course_name FROM user_courses
     WHERE user_id = $1 AND semester = ch.term_code AND course_no = ch.course_no
       AND enrollment_status = 'enrolled'
     ORDER BY id LIMIT 1
 ) AS uc
 WHERE (ch.created_at, 'c' || ch.id) < ($2, $5) AND 'course_change' = ANY($3)
 ORDER BY 3 DESC, 2 DESC LIMIT $4)
UNION ALL
-- A session no other replaced began with a sign-in; a rotation is routine.
(SELECT 'sign_in', 's' || s.id, s.issued_at, s.device_id::text, '{{}}'::jsonb
 FROM auth_sessions s
 WHERE s.user_id = $1 AND (s.issued_at, 's' || s.id) < ($2, $5) AND 'sign_in' = ANY($3)
   AND NOT EXISTS (
       SELECT 1 FROM auth_sessions p WHERE p.user_id = $1 AND p.replaced_by_session_id = s.id
   )
 ORDER BY 3 DESC, 2 DESC LIMIT $4)
UNION ALL
(SELECT 'session', 'e' || s.id, s.revoked_at, s.device_id::text,
        jsonb_build_object('reason', s.revoked_reason)
 FROM auth_sessions s
 WHERE s.user_id = $1 AND (s.revoked_at, 'e' || s.id) < ($2, $5) AND 'session' = ANY($3)
   AND s.revoked_reason NOT IN ('rotated', 'superseded')
 ORDER BY 3 DESC, 2 DESC LIMIT $4)
ORDER BY at DESC, id DESC
LIMIT $4
"""

_SESSION_ENDS = {
    "logout": ("Signed out", "ok", "Signed out"),
    "expired": ("Session expired", "off", "Expired"),
    "admin_revoked": ("Session ended by an operator", "warn", "Revoked"),
    "credential_revoked": ("Session ended with the school sign-in", "warn", "Revoked"),
    "reuse_detected": ("Refresh token reused", "warn", "Reuse"),
}

_SHARED_SQL = """
SELECT (SELECT count(*) FROM user_courses WHERE user_id = $1) AS courses,
       (SELECT count(*) FROM user_assignments WHERE user_id = $1 AND deleted_at IS NULL)
           AS assignments,
       (SELECT count(*) FROM user_course_overrides WHERE user_id = $1 AND color_hex IS NOT NULL)
           AS colors,
       (SELECT count(*) FROM user_course_overrides
        WHERE user_id = $1 AND custom_names IS NOT NULL
          AND custom_names NOT IN ('{}'::jsonb, '[]'::jsonb, 'null'::jsonb)) AS names,
       (SELECT count(*) FROM user_course_tombstones WHERE user_id = $1) AS tombstones
"""

_ATTEMPTS_SQL = f"""
SELECT pd.id, COALESCE(pd.sent_at, pd.updated_at) AS at, pj.channel, pj.payload,
       pd.device_id::text, pd.provider, pd.status, pd.failure_code
FROM push_deliveries pd
JOIN push_jobs pj ON pj.id = pd.push_job_id
WHERE pd.user_id = $1 AND pd.status IN {SETTLED_DELIVERIES}
ORDER BY at DESC, pd.id DESC
LIMIT 50
"""

# A live session, with when the chain of rotations it ends began and whether
# any token in it was presented again (auth marks the reused, revoked one,
# server/auth/service.py). UNION, not
# UNION ALL: a refresh retried within its grace links two sessions both ways
# (_rotate_again in server/auth/service.py).
_SESSIONS_SQL = """
WITH RECURSIVE live AS (
    SELECT id FROM auth_sessions
    WHERE user_id = $1 AND revoked_at IS NULL AND expires_at > now()
), chain AS (
    SELECT id AS live, id, issued_at FROM auth_sessions WHERE id IN (SELECT id FROM live)
    UNION
    SELECT c.live, p.id, p.issued_at
    FROM chain c JOIN auth_sessions p ON p.user_id = $1 AND p.replaced_by_session_id = c.id
)
SELECT s.id::text, s.device_id::text, min(c.issued_at) AS created_at,
       COALESCE(s.last_used_at, s.issued_at) AS refreshed_at, s.expires_at,
       bool_or(m.reuse_detected_at IS NOT NULL) AS reuse_detected
FROM auth_sessions s
JOIN chain c ON c.live = s.id
JOIN auth_sessions m ON m.id = c.id
GROUP BY s.id
ORDER BY refreshed_at DESC
"""


async def _account(conn, request: Request, user_id: uuid.UUID) -> None:
    """404 for an account that is not there; audits the read of one that is."""
    exists = "SELECT EXISTS (SELECT 1 FROM users WHERE id = $1 AND deleted_at IS NULL)"
    if not await conn.fetchval(exists, user_id):
        raise HTTPException(404, "student not found")
    await audit(conn, request, VIEW, user_id=user_id)


def _device(row) -> dict:
    return {
        "device_id": row["device_id"],
        "client_device_id": row["client_device_id"],
        "platform": row["platform"],
        "model": row["model"],
        "app_version": row["app_version"] or None,
        "app_build": row["app_build"],
        "os_version": row["os_version"] or None,
        "push_token": json.loads(row["push_token"]) if row["push_token"] else None,
        "notifications": None,
        "last_seen_at": row["last_seen_at"],
        "created_at": row["created_at"],
        "switches": {key: row[column] for key, column in SWITCHES.items()},
        "overrides": {},
    }


@router.get("")
async def student(
    user_id: uuid.UUID, request: Request, pool: Annotated[Any, Depends(get_pool)]
) -> dict:
    async with pool.acquire() as conn:
        user = await conn.fetchrow(_USER_SQL, user_id)
        if user is None:
            receipt = await conn.fetchrow(_RECEIPT_SQL, user_id)
            if receipt is None:
                raise HTTPException(404, "student not found")
            detail = json.loads(receipt["detail"]) if isinstance(receipt["detail"], str) else receipt["detail"]
            await audit(conn, request, VIEW, user_id=user_id)
            return {
                "id": str(user_id),
                "deleted": {
                    "at": receipt["ts"],
                    # Only the portal deletes an account today.
                    "by": "admin",
                    "receipt": detail.get("receipt"),
                    # A count (portal/app/routes/deregister.py).
                    "devices": int(detail.get("devices") or 0),
                    "rows": sum((detail.get("deleted_counts") or {}).values()),
                },
            }
        devices = await conn.fetch(_DEVICES_SQL, user_id)
        await audit(conn, request, VIEW, user_id=user_id)
    return {
        "id": user["id"],
        "student_id": user["student_id"],
        "display_name": user["display_name"] or "",
        "created_at": user["created_at"],
        "locale": user["locale"],
        "class_reminders": user["class_reminders"],
        "account": {
            "state": user["account"],
            "last_sign_in_at": user["last_login_at"],
            "failure": None,
        },
        "devices": [_device(d) for d in devices],
        "deleted": None,
    }


def _push_entry(d: dict) -> tuple[str, str | None, str, str]:
    """(title, detail, tone, status) of a push that went out, failed or was cancelled."""
    title = summary({"channel": d["channel"], "payload": payload_of(d["payload"])})["title"]
    status = d["status"]
    if status == "sent":
        return title, None, "ok", "Accepted"
    if status == "cancelled":
        return title, d["code"], "off", "Cancelled"
    return title, None, "bad", d["code"] or "Failed"


def _sync_entry(d: dict) -> tuple[str, str | None, str, str]:
    title = f"Moodle sync: {d['job_type']}"
    if d["status"] == "succeeded":
        return title, f"{d['fetched']} fetched, {d['changed']} changed", "ok", "OK"
    if d["status"] == "running":
        return title, None, "off", "Running"
    if d["status"] == "cancelled":
        return title, None, "off", "Cancelled"
    return title, d["error"], "bad", "Failed"


def _entry(row) -> dict:
    d = json.loads(row["d"]) if isinstance(row["d"], str) else row["d"]
    kind = row["kind"]
    extra: dict[str, Any] = {}
    if kind == "sync":
        title, detail, tone, status = _sync_entry(d)
    elif kind == "push":
        title, detail, tone, status = _push_entry(d)
        extra["push_job_id"] = d["job_id"]
    elif kind == "course_change":
        title, detail, tone, status = (
            f"Course change: {d['name']}", f"{d['course_no']} · {d['kind']}", "ok", "Published",
        )
        extra["link"] = {"label": "Course changes", "to": "/course-changes"}
    elif kind == "session":
        title, tone, status = _SESSION_ENDS.get(d["reason"], ("Session ended", "off", "Ended"))
        detail = None
    elif d.get("created"):
        title, detail, tone, status = "Account created", None, "ok", "Created"
    else:
        title, detail, tone, status = "Signed in", None, "ok", "OK"
    return {
        "id": row["id"],
        "at": row["at"],
        "kind": kind,
        "title": title,
        "detail": detail,
        "tone": tone,
        "status": status,
        "device_id": row["device_id"],
        **extra,
    }


@router.get("/timeline")
async def timeline(
    user_id: uuid.UUID,
    request: Request,
    pool: Annotated[Any, Depends(get_pool)],
    before: Annotated[str | None, Query(max_length=100)] = None,
    kinds: Annotated[str, Query(max_length=200)] = "",
) -> dict:
    at, last = _cursor(before)
    # Kinds this backend has no source for yet show nothing.
    asked = [k for k in (kinds.split(",") if kinds else KINDS) if k in KINDS]
    async with pool.acquire() as conn:
        await _account(conn, request, user_id)
        rows = (
            await conn.fetch(_TIMELINE_SQL, user_id, at, asked, PAGE + 1, last) if asked else []
        )
    entries = [_entry(r) for r in rows[:PAGE]]
    more = len(rows) > PAGE
    return {
        "entries": entries,
        "next_before": f"{entries[-1]['at'].isoformat()}{_CURSOR}{entries[-1]['id']}" if more else None,
    }


# The page's cursor is the last entry's time and id, since entries can share a time.
_CURSOR = "~"
# The ids _TIMELINE_SQL gives its entries.
_ENTRY_ID = re.compile(r"a|[rcse][0-9]+|p[0-9]+-[0-9]+")


def _cursor(before: str | None) -> tuple[datetime, str]:
    if not before:
        return datetime.max.replace(tzinfo=UTC), ""
    at, sep, last = before.partition(_CURSOR)
    try:
        when = datetime.fromisoformat(at)
    except ValueError:
        when = None
    if when is None or when.tzinfo is None or not sep or not _ENTRY_ID.fullmatch(last):
        raise HTTPException(422, "before must be a cursor this endpoint returned")
    return when, last


@router.get("/timetable")
async def timetable(
    user_id: uuid.UUID, request: Request, pool: Annotated[Any, Depends(get_pool)]
) -> dict:
    async with pool.acquire() as conn:
        await _account(conn, request, user_id)
        term = await conn.fetchval(TERM_SQL, user_id)
        week_start = await conn.fetchval(WEEK_SQL)
        courses = await conn.fetch(COURSES_SQL, user_id, term, week_start) if term else []
        changes = await conn.fetch(CHANGES_SQL, user_id, term, week_start) if term else []
    return {
        "term": term,
        "week_start": week_start,
        "courses": [{**dict(c), "schedule": json_list(c["schedule"])} for c in courses],
        "changes": [dict(c) for c in changes],
    }


def _job_status(row, now: datetime) -> str:
    if row["status"] == "running":
        stale = row["locked_at"] is not None and row["locked_at"] < now - STALE_LOCK
        return "stuck" if stale else "running"
    if row["status"] == "failed":
        return "failed"
    if row["status"] == "pending" and (row["run_after"] is None or row["run_after"] <= now):
        return "queued"
    return "idle"


_RUN_STATUS = {"succeeded": "ok", "failed": "failed", "cancelled": "failed", "running": "running"}


@router.get("/sync")
async def sync(
    user_id: uuid.UUID, request: Request, pool: Annotated[Any, Depends(get_pool)]
) -> dict:
    async with pool.acquire() as conn:
        await _account(conn, request, user_id)
        now = datetime.now(UTC)
        jobs = await conn.fetch(
            "SELECT id, job_type, status, attempts, last_success_at, last_failure_at, "
            "left(last_error, 80) AS error_code, run_after, locked_at "
            "FROM sync_jobs WHERE user_id = $1 ORDER BY job_type",
            user_id,
        )
        runs = await conn.fetch(
            "SELECT r.id, j.job_type, r.started_at, r.finished_at, r.status, "
            "r.fetched_count, r.changed_count, left(r.error, 80) AS error_code "
            "FROM sync_runs r JOIN sync_jobs j ON j.id = r.sync_job_id "
            "WHERE r.user_id = $1 ORDER BY r.started_at DESC LIMIT 30",
            user_id,
        )
        shared = await conn.fetchrow(_SHARED_SQL, user_id)
    return {
        "jobs": [
            {
                "id": j["id"],
                "job_type": j["job_type"],
                "status": _job_status(j, now),
                "attempts": j["attempts"],
                "last_success_at": j["last_success_at"],
                "last_failure_at": j["last_failure_at"],
                "error_code": j["error_code"],
                "run_after": j["run_after"],
            }
            for j in jobs
        ],
        "runs": [
            {
                "id": r["id"],
                "job_type": r["job_type"],
                "started_at": r["started_at"],
                "seconds": (
                    round((r["finished_at"] - r["started_at"]).total_seconds())
                    if r["finished_at"] else None
                ),
                "status": _RUN_STATUS.get(r["status"], "failed"),
                "fetched": r["fetched_count"],
                "changed": r["changed_count"],
                "error_code": r["error_code"] or ("cancelled" if r["status"] == "cancelled" else None),
            }
            for r in runs
        ],
        "applies": [],
        "shared": dict(shared),
    }


@router.get("/push-queue")
async def push_queue(
    user_id: uuid.UUID, request: Request, pool: Annotated[Any, Depends(get_pool)]
) -> dict:
    async with pool.acquire() as conn:
        await _account(conn, request, user_id)
        devices = [dict(d) for d in await conn.fetch(_DEVICES_SQL, user_id)]
        jobs = await queued(conn, user_id, devices, 100)
        attempts = await conn.fetch(_ATTEMPTS_SQL, user_id)
    return {
        "queued": [
            {
                "id": j["id"],
                "kind": j["kind"] or j["scenario"],
                "title": j["title"],
                "fire_at": j["fire_at"],
                "recipients": j["recipients"],
            }
            for j in jobs
        ],
        "attempts": [
            {
                "id": a["id"],
                "at": a["at"],
                "kind": payload_of(a["payload"]).get("kind") or a["channel"],
                "device_id": a["device_id"],
                "provider": a["provider"],
                "result": "accepted" if a["status"] == "sent" else "rejected",
                "code": a["failure_code"],
            }
            for a in attempts
        ],
    }


@router.get("/sessions")
async def sessions(
    user_id: uuid.UUID, request: Request, pool: Annotated[Any, Depends(get_pool)]
) -> dict:
    async with pool.acquire() as conn:
        await _account(conn, request, user_id)
        rows = await conn.fetch(_SESSIONS_SQL, user_id)
    return {"sessions": [dict(r) for r in rows]}
