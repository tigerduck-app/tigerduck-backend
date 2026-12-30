"""The Backup page's status (`GET /api/backup/status`, docs/portal/MOCK-SPEC.md
2.13): what the host's backup script records in `ops` (each kind's last
success and failure, each part of a run, each restic snapshot's size), the
account deletion log, the database's size and what each nightly purge
deleted. Read only; the restic and GPG secrets never leave the host (Q52).
"""
from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends

from ..db import get_pool, jsonb
from ..restore import logged_since, unlogged_deletions

router = APIRouter(prefix="/api/backup")

State = Literal["ok", "stale", "failed", "not_configured"]
RuleState = Literal["ok", "partial", "stale", "failed", "not_configured"]
TAIPEI = ZoneInfo("Asia/Taipei")
GIB = 1024**3

# The snapshot runs (deploy/launchd/ai.tigerduck.snapshot.plist); the Sunday
# 06:30 run also takes the full file and the restore tests, and the first
# Sunday's the restic check.
TIMES = (time(6, 30), time(14, 30), time(22, 30))
SNAPSHOT_STALE, SNAPSHOT_FAILED = timedelta(hours=8, minutes=30), timedelta(hours=16, minutes=30)
LEGACY_STALE, LEGACY_FAILED = timedelta(hours=26), timedelta(hours=50)
WEEKLY_STALE = timedelta(days=8)
CHECK_STALE = timedelta(days=35)
# The purges run nightly and as the backend starts.
PURGE_STALE = timedelta(hours=26)
R2_CAP, R2_WARN = 9_500_000_000, 8_500_000_000
R2_DAYS = 30
DISK_BUDGET, DISK_RESERVE = 100 * GIB, 20 * GIB
RUNS_SHOWN = 30

# The nightly purges by scheduler job id (server/scheduler/runtime.py): label
# and what the window counts from.
RETENTION_RULES = (
    ("bulletin_retention", "School bulletins and their matches", "created"),
    ("sync_changelog_retention", "Sync change log", "created"),
    ("push_job_retention", "Push jobs and deliveries", "created"),
    ("admin_audit_retention", "Admin audit log", "created"),
    ("sync_history_retention", "Sync runs and sync log", "created"),
    ("auth_session_retention", "Sessions", "expiry"),
    ("device_history_retention", "Active days, version reports, retired devices, old push tokens", "created"),
    ("announcement_text_retention", "Course announcement text", "term_end"),
    ("timeline_record_retention", "Student page records", "created"),
    ("crash_report_retention", "Crash reports and course evaluation reports", "created"),
    ("school_check_retention", "School server request counts", "created"),
    ("pen_pal_code_retention", "Pen pal codes and requests", "expiry"),
)

_ORDER = {"ok": 0, "not_configured": 1, "stale": 2, "failed": 3}


def worst(*states: State) -> State:
    return max(states, key=_ORDER.__getitem__, default="not_configured")


def backup_state(
    row, now: datetime, stale: timedelta, failed: timedelta, *, two_failed: bool = False
) -> State:
    """A backup's: overdue after `stale` or when its last run failed, failed
    after `failed` or when its last two runs failed."""
    if row is None or (row["last_success_at"] is None and row["last_failure_at"] is None):
        return "not_configured"
    success, failure = row["last_success_at"], row["last_failure_at"]
    if success is None or now - success > failed or two_failed:
        return "failed"
    if (failure is not None and failure > success) or now - success > stale:
        return "stale"
    return "ok"


def check_state(row, now: datetime, stale: timedelta) -> State:
    """A check's: failed when its last run failed, overdue after `stale`."""
    if row is None or (row["last_success_at"] is None and row["last_failure_at"] is None):
        return "not_configured"
    success, failure = row["last_success_at"], row["last_failure_at"]
    if failure is not None and (success is None or failure > success):
        return "failed"
    return "stale" if now - success > stale else "ok"


def next_run(now: datetime) -> datetime:
    local = now.astimezone(TAIPEI)
    for days in range(2):
        day = local.date() + timedelta(days=days)
        for at in TIMES:
            slot = datetime.combine(day, at, TAIPEI)
            if slot > now:
                return slot
    raise AssertionError("a run every day")


def next_sunday(after: datetime, *, first_of_month: bool = False) -> datetime:
    """The Sunday 06:30 run after `after`, or the month's first one."""
    day = after.astimezone(TAIPEI).date()
    while True:
        slot = datetime.combine(day, TIMES[0], TAIPEI)
        if day.isoweekday() == 7 and slot > after and (not first_of_month or day.day <= 7):
            return slot
        day += timedelta(days=1)


def _last(row) -> datetime | None:
    if row is None:
        return None
    times = [t for t in (row["last_success_at"], row["last_failure_at"]) if t is not None]
    return max(times, default=None)


async def _table(conn, name: str) -> bool:
    return await conn.fetchval("SELECT to_regclass($1) IS NOT NULL", name)


async def _status_rows(conn) -> dict:
    if not await _table(conn, "ops.backup_status"):
        return {}
    rows = await conn.fetch("SELECT kind, last_success_at, last_failure_at FROM ops.backup_status")
    return {r["kind"]: r for r in rows}


SNAPSHOT_TARGETS = ("snapshot_r2", "snapshot_offsite")
# The script's row for a whole snapshot run, one that could not start included.
SNAPSHOT_RUN = "run_snapshot"


def failed_twice(parts: dict, kind: str) -> bool:
    latest = parts.get(kind, [])[:2]
    return len(latest) == 2 and all(p["exit_status"] != 0 for p in latest)


def left_out(parts: dict, target: str) -> bool:
    """Whether the last run that got through did so without `target`, a
    repository the host's settings no longer name."""
    through = next((r for r in parts.get(SNAPSHOT_RUN, []) if r["exit_status"] == 0), None)
    latest = parts.get(target, [])[:1]
    return bool(through and latest and latest[0]["started_at"] < through["started_at"])


def run_state(row, parts: dict, now: datetime) -> State:
    """The snapshot run's, which fails once its last two runs, or the last two
    of a repository it still takes, failed."""
    targets = [t for t in SNAPSHOT_TARGETS if not left_out(parts, t)]
    two = any(failed_twice(parts, kind) for kind in (SNAPSHOT_RUN, *targets))
    return backup_state(row, now, SNAPSHOT_STALE, SNAPSHOT_FAILED, two_failed=two)


async def latest_parts(conn) -> dict:
    """Each kind's two latest parts, and its latest that succeeded."""
    if not await _table(conn, "ops.backup_parts"):
        return {}
    latest = await conn.fetch(
        """
        SELECT kind, started_at, finished_at, exit_status, detail
        FROM (SELECT p.*, row_number() OVER (PARTITION BY kind ORDER BY started_at DESC) AS n,
                     row_number() OVER (PARTITION BY kind, exit_status = 0 ORDER BY started_at DESC) AS alike
              FROM ops.backup_parts p) p
        WHERE n <= 2 OR (exit_status = 0 AND alike = 1)
        ORDER BY kind, started_at DESC
        """
    )
    by_kind: dict[str, list] = {}
    for r in latest:
        by_kind.setdefault(r["kind"], []).append(r)
    return by_kind


async def _parts(conn) -> tuple[dict, list]:
    """Each kind's two latest parts, and the run list with the snapshot each
    stored."""
    by_kind = await latest_parts(conn)
    if not by_kind:
        return {}, []
    runs = await conn.fetch(
        """
        SELECT p.id, p.kind, p.started_at, p.finished_at, p.exit_status, p.detail, s.stored_bytes
        FROM ops.backup_parts p
        LEFT JOIN LATERAL (
            SELECT stored_bytes FROM ops.backup_snapshots
            WHERE p.kind = 'snapshot_' || target AND taken_at BETWEEN p.started_at AND p.finished_at
            ORDER BY taken_at DESC LIMIT 1
        ) s ON true
        WHERE p.kind IN ('snapshot_r2', 'snapshot_offsite', 'full')
           -- A run that ended before its first snapshot.
           OR (p.kind = 'run_snapshot' AND p.exit_status <> 0 AND NOT EXISTS (
               SELECT 1 FROM ops.backup_parts AS q
               WHERE q.kind IN ('snapshot_r2', 'snapshot_offsite')
                 AND q.started_at BETWEEN p.started_at AND p.finished_at))
        ORDER BY p.started_at DESC, p.id DESC
        LIMIT $1
        """,
        RUNS_SHOWN,
    )
    return by_kind, runs


def _seconds(part) -> int | None:
    return round((part["finished_at"] - part["started_at"]).total_seconds()) if part else None


def _run(r) -> dict:
    snapshot = r["kind"].startswith("snapshot_")
    ok = r["exit_status"] == 0
    detail = jsonb(r["detail"]) or {}
    if ok or r["kind"] == "full":
        failed_stage = None
    else:
        failed_stage = "start" if r["kind"] == SNAPSHOT_RUN else "restic_" + r["kind"].removeprefix("snapshot_")
    return {
        "id": r["id"],
        "kind": "full" if r["kind"] == "full" else "incremental",
        "target": r["kind"].removeprefix("snapshot_") if snapshot else None,
        "started_at": r["started_at"],
        "duration_s": _seconds(r),
        "state": "ok" if ok else "failed",
        "failed_stage": failed_stage,
        "error": None if ok else f"exit_{r['exit_status']}",
        "dump_bytes": None,
        "added_bytes": (r["stored_bytes"] if snapshot else detail.get("bytes")) if ok else None,
    }


async def _snapshots(conn, now: datetime) -> dict:
    if not await _table(conn, "ops.backup_snapshots"):
        return {}
    rows = await conn.fetch(
        """
        SELECT target,
               count(*) FILTER (WHERE target <> 'r2' OR taken_at > $1) AS items,
               sum(stored_bytes) AS stored,
               (array_agg(bucket_bytes ORDER BY taken_at DESC) FILTER (WHERE bucket_bytes IS NOT NULL))[1] AS bucket
        FROM ops.backup_snapshots
        GROUP BY target
        """,
        now - timedelta(days=R2_DAYS),
    )
    return {r["target"]: r for r in rows}


def _check(id_: str, rows: list, parts: dict, now: datetime, stale: timedelta, monthly: bool) -> dict:
    """One verification from the kinds that make it up, at its worst."""
    present = [(kind, row) for kind, row in rows if row is not None]
    state = worst(*(check_state(row, now, stale) for _, row in present)) if present else "not_configured"
    last_at = max((t for _, row in present if (t := _last(row))), default=None)
    # A failed check names the part that failed, not a later one that passed.
    latest = max(
        (
            p
            for kind, _ in present
            for p in parts.get(kind, [])[:1]
            if state != "failed" or p["exit_status"] != 0
        ),
        key=lambda p: p["started_at"],
        default=None,
    )
    return {
        "id": id_,
        "state": state,
        "last_at": last_at,
        "due_at": next_sunday(last_at or now, first_of_month=monthly),
        "duration_s": _seconds(latest),
        "error": f"exit_{latest['exit_status']}" if state == "failed" and latest else None,
    }


def rule_state(row, now: datetime) -> RuleState:
    """A purge's: overdue once a night passed without a run."""
    if row is None:
        return "not_configured"
    if row["outcome"] != "failed" and now - row["ran_at"] > PURGE_STALE:
        return "stale"
    return "ok" if row["outcome"] == "done" else row["outcome"]


def disk_state(part, free: int | None, now: datetime) -> State:
    """The disk check's: failed when it measured nothing."""
    if part is None:
        return "not_configured"
    if free is None or free * 1024 < DISK_RESERVE:
        return "failed"
    return "stale" if now - part["started_at"] > SNAPSHOT_STALE else "ok"


async def _retention(conn, now: datetime) -> dict:
    if not await _table(conn, "retention_runs"):
        rows = {}
    else:
        rows = {
            r["rule_key"]: r
            for r in await conn.fetch(
                """
                SELECT DISTINCT ON (rule_key) rule_key, ran_at, deleted, keep_days, outcome
                FROM retention_runs ORDER BY rule_key, ran_at DESC
                """
            )
        }
    return {
        "last_run_at": max((r["ran_at"] for r in rows.values()), default=None),
        "rules": [
            {
                "key": key,
                "label": label,
                "keep_days": rows[key]["keep_days"] if key in rows else None,
                "counted_from": counted_from,
                "deleted_last_run": rows[key]["deleted"] if key in rows else None,
                "last_at": rows[key]["ran_at"] if key in rows else None,
                "state": rule_state(rows.get(key), now),
            }
            for key, label, counted_from in RETENTION_RULES
        ],
    }


@router.get("/status")
async def backup_status(pool=Depends(get_pool)) -> dict:
    async with pool.acquire() as conn:
        return await status_at(conn, datetime.now(UTC))


async def status_at(conn, now: datetime) -> dict:
    status = await _status_rows(conn)
    parts, runs = await _parts(conn)
    snapshots = await _snapshots(conn, now)
    database_bytes = await conn.fetchval("SELECT pg_database_size(current_database())")
    retention = await _retention(conn, now)
    dropped = {t.removeprefix("snapshot_") for t in SNAPSHOT_TARGETS if left_out(parts, t)}

    def of_targets(prefix: str) -> list:
        """The rows of a part each repository has, of those still taken."""
        return [(f"{prefix}{t}", status.get(f"{prefix}{t}")) for t in ("r2", "offsite") if t not in dropped]

    def copy_state(kind: str) -> State:
        if kind.removeprefix("snapshot_") in dropped:
            return "not_configured"
        return backup_state(
            status.get(kind), now, SNAPSHOT_STALE, SNAPSHOT_FAILED, two_failed=failed_twice(parts, kind)
        )

    r2, offsite = snapshots.get("r2"), snapshots.get("offsite")
    r2_bytes = r2["bucket"] if r2 else None
    r2_usage: State = (
        "not_configured" if r2_bytes is None
        else "failed" if r2_bytes > R2_CAP
        else "stale" if r2_bytes >= R2_WARN
        else "ok"
    )
    full = status.get("full")
    full_part = next((p for p in parts.get("full", []) if p["exit_status"] == 0), None)
    copies = [
        {
            "id": "offsite",
            "state": copy_state("snapshot_offsite"),
            "last_at": (status.get("snapshot_offsite") or {}).get("last_success_at"),
            "bytes": offsite["stored"] if offsite else None,
            "items": offsite["items"] if offsite else None,
        },
        {
            "id": "r2",
            "state": worst(copy_state("snapshot_r2"), r2_usage) if r2_bytes is not None else copy_state("snapshot_r2"),
            "last_at": (status.get("snapshot_r2") or {}).get("last_success_at"),
            "bytes": r2_bytes,
            "items": r2["items"] if r2 else None,
        },
        {
            "id": "weekly_full",
            "state": check_state(full, now, WEEKLY_STALE),
            "last_at": full["last_success_at"] if full else None,
            "bytes": (jsonb(full_part["detail"]) or {}).get("bytes") if full_part else None,
            "items": None,
        },
        {
            "id": "legacy_r2",
            "state": backup_state(status.get("backup"), now, LEGACY_STALE, LEGACY_FAILED),
            "last_at": (status.get("backup") or {}).get("last_success_at"),
            "bytes": None,
            "items": None,
        },
    ]
    checks = [
        _check("restore_full", [("drill_full", status.get("drill_full"))], parts, now, WEEKLY_STALE, False),
        _check(
            "restore_snapshot",
            of_targets("drill_snapshot_"),
            parts, now, WEEKLY_STALE, False,
        ),
        _check("restic_check", of_targets("check_"), parts, now, CHECK_STALE, True),
    ]
    # Copied after each snapshot that landed, so one that did not leaves it overdue.
    deletion_copies = [check_state(row, now, SNAPSHOT_STALE) for _, row in of_targets("deletions_") if row]
    # The full file's database copy is taken as it starts.
    since = full_part["started_at"] if full_part else full["last_success_at"] if full else None
    entries, newest = logged_since(since)
    # A deregister appends to the log right after it commits.
    unlogged = await unlogged_deletions(conn, now - timedelta(minutes=1))
    disk = next(iter(parts.get("disk", [])), None)
    measured = jsonb(disk["detail"]) or {} if disk else {}
    # The script fails the run when either the host or the database disk is short.
    free = min((measured[k] for k in ("host_free_kb", "db_free_kb") if k in measured), default=None)
    return {
        "checked_at": now,
        "times": [t.strftime("%H:%M") for t in TIMES],
        "next_at": next_run(now),
        "last_success_at": (status.get("snapshot") or {}).get("last_success_at"),
        "last_state": run_state(status.get("snapshot"), parts, now),
        "copies": copies,
        "r2_cap_bytes": R2_CAP,
        "r2_warn_bytes": R2_WARN,
        "checks": checks,
        "runs": [_run(r) for r in runs],
        "deletion_log": {
            "state": "failed" if unlogged else worst(*deletion_copies),
            "entries": entries,
            "since": since,
            "last_at": newest,
        },
        "disk": {
            "budget_bytes": DISK_BUDGET,
            "reserve_bytes": DISK_RESERVE,
            "free_bytes": free * 1024 if free is not None else None,
            "state": disk_state(disk, free, now),
            "parts": [{"name": "Postgres", "bytes": database_bytes}],
        },
        "retention": retention,
    }
