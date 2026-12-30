"""The Student page's reads (docs/portal/MOCK-SPEC.md 2.7), keyed by the
account's internal id: the account and its devices, a timeline merged from
the tables that record what happened, the timetable, and the Sync, Push queue
and Sessions tabs. Each read writes `student.view`, once per operator and
account in 10 minutes. A deleted account answers its deregister receipt only.

Crashes come with their table (docs/portal/MOCK-SPEC.md 4, item 7); until
then the timeline has none."""
from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from ..audit import audit
from ..db import get_pool, json_list, jsonb
from ..departments import shown_departments
from ..operator_text import Reason
from ..switches import OVERRIDABLE, acting
from .moodle._push_queue import payload_of, queued, summary
from .moodle.push import forward_to_backend, run_pipeline_now
from .users import (
    ACCOUNT_STATE,
    CHANGES_SQL,
    COURSES_SQL,
    PUSH_AT,
    PUSH_OUTCOME_ROWS,
    TERM_SQL,
    WEEK_SQL,
)

router = APIRouter(prefix="/api/students/{user_id}")

VIEW = "student.view"
PAGE = 40
KINDS = ("sign_in", "sync", "push", "course_change", "switch", "session", "crash", "intervention")
SWITCHES = {
    **OVERRIDABLE,
    "sync_courses": "sync_courses",
    "sync_assignments": "sync_assignments",
    "sync_live_activity": "sync_live_activity",
}
# sync_job_stale_lock_minutes in server/config.py: a running job locked this
# long is one the worker takes back.
STALE_LOCK = timedelta(minutes=10)

_USER_SQL = f"""
SELECT u.id::text, u.student_id, u.display_name, u.locale, u.created_at,
       u.last_login_at, {ACCOUNT_STATE} AS account
FROM users u
LEFT JOIN external_accounts ea ON ea.user_id = u.id AND ea.provider = 'ntust_sso'
WHERE u.id = $1 AND u.deleted_at IS NULL
"""

_DEPARTMENTS_SQL = "SELECT kind, name FROM user_departments WHERE user_id = $1 ORDER BY name"

_RECEIPT_SQL = """
SELECT ts, detail FROM admin_audit_log
WHERE action = 'user.deregister' AND target_user_id = $1
ORDER BY ts DESC LIMIT 1
"""

# A device as the Student and Device pages show it.
DEVICE_SELECT = f"""
SELECT id, user_id, id::text AS device_id, client_device_id, platform, app_version, deleted_at,
       COALESCE(device_model, '') AS model, NULLIF(app_build, '') AS app_build, os_version,
       COALESCE(last_seen_at, created_at) AS last_seen_at, created_at,
       sync_assignment_reminders, pen_pal_push_enabled, notification_permission,
       {", ".join(f"{acting(k)} AS {c}" if k in OVERRIDABLE else c for k, c in SWITCHES.items())},
       (
           SELECT json_build_object('provider', t.provider, 'environment', t.environment)
           FROM device_push_tokens t
           WHERE t.device_id = user_devices.id AND t.status = 'active'
             AND t.token_kind = 'standard'
           ORDER BY t.id DESC LIMIT 1
       ) AS push_token,
       (
           SELECT json_object_agg(o.switch, json_build_object(
               'value', o.value, 'at', o.created_at, 'by', o.created_by
           ))
           FROM admin_sync_overrides o
           WHERE o.device_id = user_devices.id AND o.released_at IS NULL
       ) AS overrides
FROM user_devices
"""
_DEVICES_SQL = f"""{DEVICE_SELECT}
WHERE user_id = $1 AND deleted_at IS NULL
ORDER BY last_seen_at DESC NULLS LAST, created_at
"""

# Each source newest first and cut to a page, then merged. ($2, $5) is the
# cursor, the last entry shown's time and id, $3 the kinds, $4 a page and one.
# "a" sorts the account's creation below a sign-in of the same instant.
# A crash entry's detail, from `crash_reports k`.
CRASH_DETAIL = "jsonb_build_object('id', k.id, 'exception', k.exception_type, 'top_frame', k.top_frame)"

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
-- Every session carries its sign-in's time through the rotations, so one
-- entry per sign-in outlasts the pruned sessions before the newest. Its id
-- is made from the sign-in, not from a session that may be pruned.
(SELECT 'sign_in', i.id, i.signed_in_at, i.device_id::text, '{{}}'::jsonb
 FROM (
     SELECT DISTINCT s.signed_in_at, s.device_id,
            's' || (hashtextextended(coalesce(s.device_id::text, '') || s.signed_in_at::text, 0)
                    & 9223372036854775807) AS id
     FROM auth_sessions s
     WHERE s.user_id = $1 AND s.signed_in_at IS NOT NULL AND 'sign_in' = ANY($3)
 ) AS i
 WHERE (i.signed_in_at, i.id) < ($2, $5)
 ORDER BY 3 DESC, 2 DESC LIMIT $4)
UNION ALL
(SELECT 'session', 'e' || s.id, s.revoked_at, s.device_id::text,
        jsonb_build_object('reason', s.revoked_reason)
 FROM auth_sessions s
 WHERE s.user_id = $1 AND (s.revoked_at, 'e' || s.id) < ($2, $5) AND 'session' = ANY($3)
   AND s.revoked_reason NOT IN ('rotated', 'superseded')
 ORDER BY 3 DESC, 2 DESC LIMIT $4)
UNION ALL
(SELECT 'intervention', 'i' || i.id, i.created_at, i.device_id::text,
        jsonb_build_object('id', i.id, 'action', i.action, 'actor', i.actor,
                           'reason_code', i.reason_code, 'reason', i.reason,
                           'before', i.before, 'after', i.after,
                           'undone', i.undone_by IS NOT NULL,
                           'override', o.id IS NOT NULL, 'held', o.released_at IS NULL,
                           'released_by', o.released_by)
 FROM student_interventions i
 LEFT JOIN admin_sync_overrides o ON o.id = i.override_id
 WHERE i.user_id = $1 AND (i.created_at, 'i' || i.id) < ($2, $5) AND 'intervention' = ANY($3)
 ORDER BY 3 DESC, 2 DESC LIMIT $4)
UNION ALL
(SELECT 'sign_in', 'f' || a.id, a.at, a.device_id::text,
        jsonb_build_object('refused', a.stage, 'code', a.code)
 FROM auth_attempts a
 WHERE a.user_id = $1 AND (a.at, 'f' || a.id) < ($2, $5) AND 'sign_in' = ANY($3)
 ORDER BY 3 DESC, 2 DESC LIMIT $4)
UNION ALL
(SELECT 'switch', 'w' || w.id, w.at, w.device_id::text,
        jsonb_build_object('switch', w.switch, 'value', w.value)
 FROM device_switch_changes w
 WHERE w.user_id = $1 AND (w.at, 'w' || w.id) < ($2, $5) AND 'switch' = ANY($3)
 ORDER BY 3 DESC, 2 DESC LIMIT $4)
UNION ALL
(SELECT 'sync', 'y' || y.id, y.at, y.device_id::text,
        jsonb_build_object('apply', y.result, 'code', y.code)
 FROM device_sync_applies y
 WHERE y.user_id = $1 AND (y.at, 'y' || y.id) < ($2, $5) AND 'sync' = ANY($3)
 ORDER BY 3 DESC, 2 DESC LIMIT $4)
UNION ALL
(SELECT 'crash', 'k' || k.id, k.occurred_at, k.device_id::text, {CRASH_DETAIL}
 FROM crash_reports k
 WHERE k.user_id = $1 AND (k.occurred_at, 'k' || k.id) < ($2, $5) AND 'crash' = ANY($3)
 ORDER BY 3 DESC, 2 DESC LIMIT $4)
ORDER BY at DESC, id DESC
LIMIT $4
"""

# A refused request's entry by its stage (`auth_attempts`).
_REFUSED = {
    "login": "Sign-in refused",
    "refresh": "Session refresh refused",
    "credentials": "Moodle token refused",
}
# An app switch by its `user_devices` column (`device_switch_changes`).
_SWITCH_LABEL = {
    "cloud_sync_enabled": "Cloud sync",
    "server_push_enabled": "Server push",
    "bulletin_push_enabled": "Bulletin push",
    "pen_pal_push_enabled": "Pen pal notifications",
    "sync_courses": "Sync courses",
    "sync_course_colors": "Sync course colors",
    "sync_course_names": "Sync course names",
    "sync_assignments": "Sync assignments",
    "sync_assignment_reminders": "Assignment reminders",
    "sync_live_activity": "Live Activities",
}

# The refusals no later success of their stage answered: a sign-in, a session
# issued by a sign-in or refresh, a Moodle token verified. A duplicate refresh
# within the grace period is routine.
_FAILURE_SQL = """
SELECT a.stage, a.code, a.at, count(*) OVER () AS count
FROM auth_attempts a
WHERE a.user_id = $1 AND a.at > COALESCE($2, '-infinity'::timestamptz)
  AND a.code <> 'refresh_duplicate'
  AND NOT (a.stage = 'refresh' AND EXISTS (
      SELECT 1 FROM auth_sessions s WHERE s.user_id = $1 AND s.issued_at > a.at))
  AND NOT (a.stage = 'credentials' AND EXISTS (
      SELECT 1 FROM external_accounts e
      WHERE e.user_id = $1 AND e.last_auth_success_at > a.at))
ORDER BY a.at DESC, a.id DESC
LIMIT 1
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

_ATTEMPTS_SQL = """
SELECT a.id, a.at, pj.channel, pj.payload, a.device_id::text, a.provider, a.result, a.code
FROM push_attempts a
JOIN push_jobs pj ON pj.id = a.push_job_id
WHERE a.user_id = $1
ORDER BY a.at DESC, a.id DESC
LIMIT 50
"""

# A live session, with the sign-in it descends from and whether any token of
# the sessions still kept before it was presented again (auth marks the
# reused, revoked one, server/auth/service.py). UNION, not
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
SELECT s.id::text, s.device_id::text, LEAST(min(c.issued_at), min(m.signed_in_at)) AS created_at,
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


def device_view(row) -> dict:
    overrides = json.loads(row["overrides"]) if row["overrides"] else {}
    return {
        "device_id": row["device_id"],
        "client_device_id": row["client_device_id"],
        "platform": row["platform"],
        "model": row["model"],
        "app_version": row["app_version"] or None,
        "app_build": row["app_build"],
        "os_version": row["os_version"] or None,
        "push_token": json.loads(row["push_token"]) if row["push_token"] else None,
        "notifications": row["notification_permission"],
        "last_seen_at": row["last_seen_at"],
        "created_at": row["created_at"],
        # What the server acts on (`acting` in the query), with the held overrides marked.
        "switches": {key: row[column] for key, column in SWITCHES.items()},
        "overrides": overrides,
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
            detail = jsonb(receipt["detail"])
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
        departments = await conn.fetch(_DEPARTMENTS_SQL, user_id)
        # Refused since the last sign-in; that sign-in clears them.
        failure = await conn.fetchrow(_FAILURE_SQL, user_id, user["last_login_at"])
        await audit(conn, request, VIEW, user_id=user_id)
    return {
        "id": user["id"],
        "student_id": user["student_id"],
        "departments": shown_departments(user["student_id"], departments),
        "display_name": user["display_name"] or "",
        "created_at": user["created_at"],
        "locale": user["locale"],
        "account": {
            "state": user["account"],
            "last_sign_in_at": user["last_login_at"],
            "failure": dict(failure) if failure else None,
        },
        "devices": [device_view(d) for d in devices],
        "deleted": None,
    }


def push_entry(d: dict) -> tuple[str, str | None, str, str]:
    """(title, detail, tone, status) of a push that went out, failed or was cancelled."""
    title = summary({"channel": d["channel"], "payload": payload_of(d["payload"])})["title"]
    status = d["status"]
    if status == "sent":
        return title, None, "ok", "Accepted"
    if status == "cancelled":
        return title, d["code"], "off", "Cancelled"
    return title, None, "bad", d["code"] or "Failed"


def _undo_state(d: dict) -> str | None:
    """Only a sync switch override has undo, and only while it holds (Q56)."""
    if not d["override"]:
        return None
    if d["undone"]:
        return "undone"
    return "available" if d["held"] else "released"


# An override's status by `admin_sync_overrides.released_by`.
_RELEASED_STATUS = {
    "undo": "Undone",
    "app_change": "Released: changed in the app",
    "app_report": "Released: the app reported",
    "replaced": "Replaced by a later override",
    "signed_out": "Released: signed out",
}


def _intervention_entry(d: dict) -> tuple[str, str | None, str, str, dict]:
    before, after = d["before"], d["after"]
    undo = _undo_state(d)
    shown = {
        "id": str(d["id"]),
        "action": d["action"],
        "actor": d["actor"],
        "reason_code": d["reason_code"],
        "reason": d["reason"],
        "before": before.get("value", ""),
        "after": after.get("value", ""),
        "undo": undo,
    }
    if after.get("switch"):
        shown["switch"] = after["switch"]
    status = "Undone" if undo == "undone" else _RELEASED_STATUS.get(d["released_by"], "Done")
    return before.get("title", d["action"]), before.get("target"), "ok", status, shown


def crash_entry(d: dict) -> dict:
    return {
        "title": d["exception"],
        "detail": d["top_frame"],
        "tone": "bad",
        "status": "Crashed",
        "link": {"label": "Crash", "to": f"/crashes?crash={d['id']}"},
    }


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
    d = jsonb(row["d"])
    kind = row["kind"]
    extra: dict[str, Any] = {}
    if kind == "sync" and "apply" in d:
        title, detail, tone, status = (
            ("Applied on the device", None, "ok", "Applied")
            if d["apply"] == "applied"
            else ("Apply failed on the device", d["code"], "bad", "Failed")
        )
    elif kind == "sync":
        title, detail, tone, status = _sync_entry(d)
    elif kind == "switch":
        label = _SWITCH_LABEL.get(d["switch"], d["switch"])
        title = f"{label} {'On' if d['value'] else 'Off'}"
        detail, tone, status = None, "ok" if d["value"] else "off", "Changed in the app"
    elif kind == "push":
        title, detail, tone, status = push_entry(d)
        extra["push_job_id"] = d["job_id"]
    elif kind == "course_change":
        title, detail, tone, status = (
            f"Course change: {d['name']}", f"{d['course_no']} · {d['kind']}", "ok", "Published",
        )
        extra["link"] = {"label": "Course changes", "to": "/course-changes"}
    elif kind == "session":
        title, tone, status = _SESSION_ENDS.get(d["reason"], ("Session ended", "off", "Ended"))
        detail = None
    elif kind == "intervention":
        title, detail, tone, status, extra["intervention"] = _intervention_entry(d)
    elif kind == "crash":
        return {"id": row["id"], "at": row["at"], "kind": kind, "device_id": row["device_id"], **crash_entry(d)}
    elif d.get("created"):
        title, detail, tone, status = "Account created", None, "ok", "Created"
    elif "refused" in d:
        title, detail, tone, status = _REFUSED[d["refused"]], d["code"], "bad", "Refused"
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
    at, last = parse_cursor(before)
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
        "next_before": next_cursor(entries) if more else None,
    }


# The page's cursor is the last entry's time and id, since entries can share a time.
_CURSOR = "~"
# The ids the Student and Device timelines give their entries.
_ENTRY_ID = re.compile(r"a|[rcseibdfwyk][0-9]+|p[0-9]+-[0-9]+")


def next_cursor(entries: list[dict]) -> str:
    return f"{entries[-1]['at'].isoformat()}{_CURSOR}{entries[-1]['id']}"


def parse_cursor(before: str | None) -> tuple[datetime, str]:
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
        courses = await conn.fetch(COURSES_SQL, user_id, term) if term else []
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
        # Each device's last report; the timeline keeps the rest.
        applies = await conn.fetch(
            "SELECT device_id::text, at, result, code FROM ("
            " SELECT DISTINCT ON (device_id) device_id, at, id, result, code FROM device_sync_applies"
            " WHERE user_id = $1 ORDER BY device_id, at DESC, id DESC"
            ") latest ORDER BY at DESC, id DESC LIMIT 30",
            user_id,
        )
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
        "applies": [
            {"device_id": a["device_id"], "at": a["at"], "result": a["result"], "error_code": a["code"]}
            for a in applies
        ],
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
                # A send that raised answers nothing from the provider.
                "result": "error" if a["code"] == "exception" else a["result"],
                "code": a["code"],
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


# Interventions and the push check run on the backend's admin listener
# (server/routes/student_interventions.py), which uses the server's own push
# pipeline, sync and sign-out code and writes the audit row in the same
# transaction as the change.
JsonBody = Annotated[dict, Body()]


class InterventionRequest(BaseModel):
    """The backend checks the rest; the student's history keeps the reason."""

    model_config = ConfigDict(extra="allow")
    reason: Reason


def _admin_path(user_id: uuid.UUID, rest: str) -> str:
    return f"/admin/students/{user_id}/{rest}"


@router.get("/pen-pals")
async def pen_pals(
    user_id: uuid.UUID, request: Request, pool: Annotated[Any, Depends(get_pool)]
) -> JSONResponse:
    async with pool.acquire() as conn:
        await _account(conn, request, user_id)
    return await forward_to_backend(request, "GET", _admin_path(user_id, "pen-pals"))


@router.post("/interventions/preview")
async def preview_intervention(user_id: uuid.UUID, request: Request, body: JsonBody) -> JSONResponse:
    return await forward_to_backend(request, "POST", _admin_path(user_id, "interventions/preview"), body)


@router.post("/interventions")
async def intervene(user_id: uuid.UUID, request: Request, body: InterventionRequest) -> JSONResponse:
    answer = await forward_to_backend(
        request, "POST", _admin_path(user_id, "interventions"), body.model_dump()
    )
    action = json.loads(answer.body)["entry"]["intervention"]["action"] if answer.status_code == 200 else None
    # The push goes now rather than at the next scheduled tick.
    if action in ("resend_push", "test_push"):
        await run_pipeline_now(request, what=f"student {action}")
    return answer


@router.post("/interventions/{intervention_id}/undo")
async def undo_intervention(
    user_id: uuid.UUID, intervention_id: int, request: Request, body: InterventionRequest
) -> JSONResponse:
    return await forward_to_backend(
        request, "POST", _admin_path(user_id, f"interventions/{intervention_id}/undo"), body.model_dump()
    )


@router.post("/push-check")
async def push_check(user_id: uuid.UUID, request: Request, body: JsonBody) -> JSONResponse:
    return await forward_to_backend(request, "POST", _admin_path(user_id, "push-check"), body)
