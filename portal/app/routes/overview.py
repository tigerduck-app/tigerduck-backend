"""Overview: the status lights and the review card (`GET /api/overview`) and
the accounts active per interval (`GET /api/overview/activity`),
docs/portal/MOCK-SPEC.md 2.1. Every light's state and its thresholds are
decided here; the page only draws them.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException

from ..db import get_pool
from .backup_status import latest_parts, run_state
from .users import PUSH_OUTCOMES

router = APIRouter(prefix="/api/overview")
logger = logging.getLogger(__name__)

TAIPEI = ZoneInfo("Asia/Taipei")

# Interval minutes -> the hours of points it spans.
# Minutes per point, and the hours the chart spans: 48 points, or 36 for 10
# minutes; 7 days stays inside user_activity_5m's year.
SPAN_HOURS = {10: 6, 30: 24, 60: 48, 720: 576, 1440: 1152, 10080: 8064}
# Points start on Taipei's clock: half days at 00:00 and 12:00, weeks on Monday.
_FIRST_POINT = datetime(2026, 11, 30, tzinfo=TAIPEI)

PUSH_WINDOW = timedelta(hours=24)
PUSH_OK, PUSH_WARN = 0.99, 0.97

REVIEW_WINDOW = timedelta(days=30)
REVIEW_WARN_AGE, REVIEW_BAD_AGE = timedelta(days=1), timedelta(days=3)
REVIEW_WARN_COUNT = 20

BACKUP_KIND = "snapshot"
_BACKUP_STATE = {"ok": "ok", "stale": "warn", "failed": "bad"}

TLS_WARN_DAYS, TLS_BAD_DAYS = 60, 30

STALE_AFTER = {
    "backend": timedelta(minutes=10),
    "moodle_queue": timedelta(minutes=10),
    "push": timedelta(minutes=30),
    "school": timedelta(minutes=30),
    "reviews": timedelta(minutes=10),
    "backup": timedelta(hours=9),
    "tls": timedelta(days=1),
}

# The lights whose records have not landed, and the record each waits for.
NOT_YET = {
    "backend": "G9, job results",
    "moodle_queue": "G7, queue health",
    "school": "R24, server probes",
}

State = Literal["ok", "warn", "bad"]


def _light(key: str, state: str, **fields) -> dict:
    return {
        "key": key,
        "state": state,
        "value": None,
        "detail": None,
        "as_of": None,
        "stale_after_s": int(STALE_AFTER[key].total_seconds()),
        "needs": None,
        "last_state": None,
        "error": None,
        "history": None,
        **fields,
    }


def _measured(key: str, state: State, as_of: datetime | None, now: datetime, **fields) -> dict:
    """A light from a measurement taken at `as_of`, `stale` once that is
    older than the light allows, unless its numbers are bad now: the backup
    light's job stopping is what makes it both."""
    if state != "bad" and as_of is not None and now - as_of > STALE_AFTER[key]:
        return _light(key, "stale", as_of=as_of, last_state=state, **fields)
    return _light(key, state, as_of=as_of, **fields)


def _no_data(key: str, needs: str) -> dict:
    return _light(key, "no_data", needs=needs)


def _age(span: timedelta) -> str:
    minutes = max(0, int(span.total_seconds() // 60))
    if minutes < 60:
        return f"{minutes} min"
    if minutes < 24 * 60:
        return f"{minutes // 60} h"
    return f"{minutes // (24 * 60)} d"


# The outcomes the Push page counts, so the light and the page agree.
_PUSH_SQL = f"""
{PUSH_OUTCOMES}
SELECT count(*) FILTER (WHERE status = 'sent') AS accepted, count(*) AS finished, max(at) AS newest,
       (SELECT count(*) FROM push_jobs
        WHERE status = 'failed' AND last_error = 'no_active_tokens' AND updated_at >= $1) AS no_token
FROM outcomes
WHERE at >= $1
"""

_PUSH_HOURLY_SQL = f"""
{PUSH_OUTCOMES}
SELECT h.at, count(o.status) FILTER (WHERE o.status = 'sent') AS value
FROM generate_series(date_trunc('hour', $1::timestamptz) - interval '23 hours',
                     date_trunc('hour', $1::timestamptz), interval '1 hour') AS h(at)
LEFT JOIN outcomes AS o ON o.at >= h.at AND o.at < h.at + interval '1 hour'
GROUP BY h.at ORDER BY h.at
"""


async def _push(conn, now: datetime) -> dict:
    """Pushes Apple or Google accepted over the last 24 hours, of those sent
    or failed, as the Push page counts them; pending and skipped ones, and
    jobs that found no token to send to, were never offered. The detail
    still says how many jobs found none."""
    row = await conn.fetchrow(_PUSH_SQL, now - PUSH_WINDOW)
    no_token = f"{row['no_token']:,} without a token" if row["no_token"] else None
    if not row["finished"]:
        if no_token is None:
            return _no_data("push", "Push deliveries in the last 24 h")
        # Every job of the day found nobody to send to.
        return _measured("push", "bad", None, now, value="None sent", detail=no_token)
    share = row["accepted"] / row["finished"]
    # Rounded down, so an amber 98.99% never reads 99.0%.
    permille = row["accepted"] * 1000 // row["finished"]
    state: State = "ok" if share >= PUSH_OK else "warn" if share >= PUSH_WARN else "bad"
    hourly = await conn.fetch(_PUSH_HOURLY_SQL, now)
    return _measured(
        "push",
        state,
        row["newest"],
        now,
        value=f"{permille / 10:.1f}%",
        detail=", ".join(filter(None, [f"{row['accepted']:,} of {row['finished']:,} accepted", no_token])),
        history=[{"at": r["at"], "value": r["value"]} for r in hourly],
    )


# `pending` counts items, as GET /api/course-announcements/pending does for the
# sidebar and the card.
# The review decisions an operator makes (portal/app/routes/review_inbox.py):
# approving an item alone, with its announcement or by a choice, and
# rejecting one, keeping an edit or a deletion included.
_APPROVALS = "('approved', 'approved_batch', 'took_reextracted', 'recreated')"
_REJECTIONS = "('rejected', 'kept_edited', 'kept_deleted')"

_REVIEWS_SQL = f"""
SELECT (SELECT count(*) FROM course_announcement_items WHERE state = 'pending') AS pending,
       (SELECT min(created_at) FROM course_announcement_items WHERE state = 'pending')
           AS oldest_pending_at,
       count(DISTINCT e.announcement_id) AS reviewed_30d,
       count(*) FILTER (WHERE d.action IN {_APPROVALS}) AS approved_30d,
       count(*) FILTER (WHERE d.action IN {_REJECTIONS}) AS rejected_30d
FROM course_announcement_item_decisions AS d
JOIN course_announcement_items AS i ON i.id = d.item_id
JOIN course_announcement_extractions AS e ON e.id = i.extraction_id
WHERE d.decided_at >= $1 AND (d.action IN {_APPROVALS} OR d.action IN {_REJECTIONS})
"""


async def _review_stats(conn, now: datetime) -> dict:
    """The inbox and the operators' decisions of the last 30 days, kept
    when the change an item wrote is later edited or deleted. A superseded
    item is one a newer extraction replaced before anyone decided it
    (server/course_announcements/ingest.py), so it has none."""
    return dict(await conn.fetchrow(_REVIEWS_SQL, now - REVIEW_WINDOW))


def _reviews(stats: dict, now: datetime) -> dict:
    pending, oldest = stats["pending"], stats["oldest_pending_at"]
    waited = now - oldest if oldest else timedelta(0)
    state: State = (
        "bad"
        if waited > REVIEW_BAD_AGE
        else "warn"
        if waited > REVIEW_WARN_AGE or pending > REVIEW_WARN_COUNT
        else "ok"
    )
    return _measured(
        "reviews",
        state,
        now,
        now,
        value=str(pending),
        detail=f"Oldest waiting {_age(waited)}" if oldest else None,
    )


async def _backup(conn, now: datetime) -> dict:
    """The restic snapshot job's last success and failure, which
    deploy/backup/tigerduck-backup.sh records in ops.backup_status."""
    if not await conn.fetchval("SELECT to_regclass('ops.backup_status') IS NOT NULL"):
        return _no_data("backup", "ops.backup_status")
    row = await conn.fetchrow(
        "SELECT last_success_at, last_failure_at FROM ops.backup_status WHERE kind = $1",
        BACKUP_KIND,
    )
    if row is None or (row["last_success_at"] is None and row["last_failure_at"] is None):
        return _no_data("backup", "ops.backup_status snapshot run")
    success = row["last_success_at"]
    failure = row["last_failure_at"] and row["last_failure_at"].astimezone(TAIPEI)
    failed_last = failure is not None and (success is None or failure > success)
    since = now - success if success else None
    state: State = _BACKUP_STATE[run_state(row, await latest_parts(conn), now)]
    detail = f"Last run failed at {failure:%H:%M}" if failed_last and failure else None
    return _measured(
        "backup",
        state,
        max(t for t in (success, failure) if t is not None),
        now,
        value=f"{_age(since)} ago" if since is not None else "Failed",
        detail=detail,
    )


async def _tls(conn, now: datetime) -> dict:
    """The first pin set to expire, and every monitored host's last check
    against the pins the apps hold (server/tls_pins/watcher.py)."""
    sets = await conn.fetch("SELECT expires_at, monitored_hosts, watch_results FROM tls_pin_sets")
    if not sets:
        return _no_data("tls", "tls_pin_sets")
    first = min(r["expires_at"] for r in sets)
    days = (first - now).days
    unmatched, unchecked, checked = [], [], []
    for r in sets:
        results = json.loads(r["watch_results"])
        for host in json.loads(r["monitored_hosts"]):
            result = results.get(host) or {}
            # A failed check keeps the last chain's result, so a host counts
            # as measured when a check last reached it.
            if result.get("last_success_at"):
                checked.append(datetime.fromisoformat(result["last_success_at"]))
            else:
                unchecked.append(host)
            if (result.get("gauges") or {}).get("matches") == 0:
                unmatched.append(host)
    state: State = (
        "bad"
        if days < TLS_BAD_DAYS or unmatched
        else "warn"
        if days < TLS_WARN_DAYS
        else "ok"
    )
    detail = (
        f"{unmatched[0]} matches no pin"
        if unmatched
        else f"First pin set expires {first.astimezone(TAIPEI):%b} {first.astimezone(TAIPEI).day}"
    )
    if unchecked and state != "bad":
        # No check has reached it, so nothing says what it serves.
        return _light(
            "tls", "stale", last_state=state, value=f"{days} d",
            detail=f"{min(unchecked)} not checked yet",
        )
    return _measured(
        "tls", state, min(checked) if checked else None, now, value=f"{days} d", detail=detail
    )


async def _checked(key: str, check: Callable[[], Awaitable[dict]]) -> dict:
    """The light `check` builds, or `unknown` when its query fails."""
    try:
        return await check()
    except Exception as exc:
        logger.exception("overview.light_failed key=%s", key)
        return _light(key, "unknown", error=type(exc).__name__)


@router.get("")
async def overview(pool: Annotated[Any, Depends(get_pool)]) -> dict:
    now = datetime.now(UTC)
    async with pool.acquire() as conn:
        # Null when its query fails, which the reviews light then shows.
        stats: dict | None = None

        async def reviews() -> dict:
            nonlocal stats
            stats = await _review_stats(conn, now)
            return _reviews(stats, now)

        lights = {key: _no_data(key, needs) for key, needs in NOT_YET.items()}
        lights["push"] = await _checked("push", lambda: _push(conn, now))
        lights["reviews"] = await _checked("reviews", reviews)
        lights["backup"] = await _checked("backup", lambda: _backup(conn, now))
        lights["tls"] = await _checked("tls", lambda: _tls(conn, now))
    order = ("backend", "moodle_queue", "push", "school", "reviews", "backup", "tls")
    return {"generated_at": now, "lights": [lights[k] for k in order], "reviews": stats}


_ACTIVITY_SQL = """
SELECT s.at,
       (SELECT count(DISTINCT a.user_id) FROM user_activity_5m AS a
        WHERE a.bucket >= s.at AND a.bucket < s.at + $3::interval
          AND ($4::text IS NULL OR a.family = $4)) AS active,
       (SELECT count(*) FROM users AS u
        WHERE u.created_at <= s.at + $3::interval
          AND (u.deleted_at IS NULL OR u.deleted_at > s.at + $3::interval)) AS total
FROM generate_series($1::timestamptz, $2::timestamptz - $3::interval, $3::interval) AS s(at)
ORDER BY s.at
"""


async def activity_points(
    conn, now: datetime, interval: int, family: str | None = None
) -> dict:
    step = timedelta(minutes=interval)
    to = now - (now - _FIRST_POINT) % step
    start = to - timedelta(hours=SPAN_HOURS[interval])
    rows = await conn.fetch(_ACTIVITY_SQL, start, to, step, family)
    return {
        "interval_min": interval,
        "from": start,
        "to": to,
        "points": [{"at": r["at"], "active": r["active"], "total": r["total"]} for r in rows],
    }


@router.get("/activity")
async def activity(
    pool: Annotated[Any, Depends(get_pool)],
    interval: int = 60,
    family: Literal["apple", "android"] | None = None,
) -> dict:
    if interval not in SPAN_HOURS:
        raise HTTPException(422, "interval must be 10, 30, 60, 720, 1440 or 10080")
    async with pool.acquire() as conn:
        return await activity_points(conn, datetime.now(UTC), interval, family)
