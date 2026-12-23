"""The Backup page's status (docs/portal/MOCK-SPEC.md 2.13 and 5.1) against the
ops tables monitoring/postgres/monitor-role.sh creates: each threshold edge,
Not set up without an off-site run, the next run across midnight, a failed
run's stage and code, and no path or host in the response. In the server
suite for the reason test_portal_sync_job_retry.py gives."""

from __future__ import annotations

import json
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app import restore  # noqa: E402
from portal.app.routes import backup_status as routes  # noqa: E402
from server.tests.test_portal_overview import pool  # noqa: E402, F401

pytestmark = pytest.mark.asyncio(loop_scope="session")

REPO = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 1, 9, 7, 30, tzinfo=UTC)
H = timedelta(hours=1)


@pytest_asyncio.fixture(loop_scope="session")
async def ops(pool):
    """The ops tables, from monitor-role.sh's own statements."""
    script = (REPO / "monitoring/postgres/monitor-role.sh").read_text()
    ddl = re.search(r"(CREATE SCHEMA IF NOT EXISTS ops;.*?)\nSQL\n", script, re.S).group(1)
    await pool.execute(ddl)
    yield
    await pool.execute("DROP SCHEMA ops CASCADE")


async def _status(pool) -> dict:
    async with pool.acquire() as conn:
        return await routes.status_at(conn, NOW)


@pytest.mark.parametrize(
    ("success", "failure", "two_failed", "state"),
    [
        (8 * H + timedelta(minutes=29), None, False, "ok"),
        (8 * H + timedelta(minutes=31), None, False, "stale"),
        (2 * H, H, False, "stale"),
        (16 * H + timedelta(minutes=31), None, False, "failed"),
        (2 * H, H, True, "failed"),
        (None, H, False, "failed"),
        (None, None, False, "not_configured"),
    ],
)
async def test_a_backup_turns_on_its_age_and_failures(success, failure, two_failed, state):
    row = {"last_success_at": success and NOW - success, "last_failure_at": failure and NOW - failure}

    assert routes.backup_state(
        row, NOW, routes.SNAPSHOT_STALE, routes.SNAPSHOT_FAILED, two_failed=two_failed
    ) == state


@pytest.mark.parametrize(
    ("success", "failure", "state"),
    [
        (timedelta(days=7), None, "ok"),
        (timedelta(days=9), None, "stale"),
        (timedelta(days=1), timedelta(hours=1), "failed"),
    ],
)
async def test_a_check_fails_on_its_last_run_and_goes_overdue_on_age(success, failure, state):
    row = {"last_success_at": NOW - success, "last_failure_at": failure and NOW - failure}

    assert routes.check_state(row, NOW, routes.WEEKLY_STALE) == state


async def test_two_failed_runs_in_a_row_fail_the_last_backup_on_both_pages(pool, db_session, ops):
    from portal.app.routes import overview

    await pool.execute("INSERT INTO ops.backup_status VALUES ('snapshot', $1, $2)", NOW - 9 * H, NOW - H)
    for ago in (9 * H, H):
        await pool.execute(
            "INSERT INTO ops.backup_parts (kind, started_at, finished_at, exit_status) VALUES ('snapshot_r2', $1, $1, 1)",
            NOW - ago,
        )
    body = await _status(pool)
    async with pool.acquire() as conn:
        light = await overview._backup(conn, NOW)

    assert (body["last_state"], light["state"]) == ("failed", "bad")


async def test_two_runs_that_could_not_start_fail_the_last_backup(pool, db_session, ops):
    await pool.execute("INSERT INTO ops.backup_status VALUES ('snapshot', $1, $2)", NOW - 9 * H, NOW - H)
    for ago, status in ((17 * H, 0), (9 * H, 1), (H, 1)):
        await pool.execute(
            "INSERT INTO ops.backup_parts (kind, started_at, finished_at, exit_status) VALUES ('run_snapshot', $1, $1, $2)",
            NOW - ago, status,
        )

    body = await _status(pool)

    assert body["last_state"] == "failed"


async def _part(pool, kind: str, ago: timedelta, status: int = 0, detail: str | None = None) -> None:
    await pool.execute(
        "INSERT INTO ops.backup_parts (kind, started_at, finished_at, exit_status, detail)"
        " VALUES ($1, $2, $3, $4, $5::jsonb)",
        kind, NOW - ago, NOW - ago + timedelta(minutes=3), status, detail,
    )


@pytest.mark.parametrize(("then_failed", "last_state"), [((), "ok"), ((H / 2,), "ok"), ((H / 2, H / 3), "failed")])
async def test_a_repository_taken_off_the_settings_counts_for_nothing(
    pool, db_session, ops, then_failed, last_state
):
    for kind, success, failure in (
        ("snapshot", H, 9 * H), ("snapshot_r2", H, None), ("deletions_r2", H, None),
        ("snapshot_offsite", 40 * H, 9 * H), ("deletions_offsite", 40 * H, 9 * H),
        ("drill_snapshot_r2", H, None), ("drill_snapshot_offsite", 400 * H, 9 * H),
        ("check_r2", H, None), ("check_offsite", 4000 * H, None),
    ):
        await pool.execute(
            "INSERT INTO ops.backup_status VALUES ($1, $2, $3)", kind, NOW - success, failure and NOW - failure
        )
    for ago, status in ((17 * H, 1), (9 * H, 1), (H, 0), *((ago, 1) for ago in then_failed)):
        await _part(pool, "run_snapshot", ago, status)
    for ago in (17 * H, 9 * H):
        await _part(pool, "snapshot_offsite", ago, 1)

    body = await _status(pool)

    assert body["last_state"] == last_state
    assert {c["id"]: c["state"] for c in body["copies"]}["offsite"] == "not_configured"
    checks = {c["id"]: c["state"] for c in body["checks"]}
    assert (checks["restore_snapshot"], checks["restic_check"]) == ("ok", "ok")
    assert body["deletion_log"]["state"] == "ok"


async def test_a_deletion_log_no_run_copied_is_overdue(pool, db_session, ops):
    """The dump fails first, so the copy is never tried and has no failure."""
    await pool.execute("INSERT INTO ops.backup_status VALUES ('deletions_r2', $1, NULL)", NOW - 9 * H)

    assert (await _status(pool))["deletion_log"]["state"] == "stale"


@pytest.mark.parametrize(
    ("ago", "status", "detail", "state"),
    [
        (H, 0, '{"host_free_kb": 104857600, "db_free_kb": 104857600}', "ok"),
        (9 * H, 0, '{"host_free_kb": 104857600, "db_free_kb": 104857600}', "stale"),
        (H, 1, None, "failed"),
    ],
    ids=["measured", "measured long ago", "died before measuring"],
)
async def test_the_disk_turns_on_its_last_check(pool, db_session, ops, ago, status, detail, state):
    await _part(pool, "disk", ago, status, detail)

    assert (await _status(pool))["disk"]["state"] == state


async def test_a_run_that_could_not_start_is_listed(pool, db_session, ops):
    await _part(pool, "run_snapshot", 9 * H, 1)
    await _part(pool, "snapshot_r2", 9 * H - timedelta(minutes=1), 1)
    await _part(pool, "run_snapshot", H, 1)

    runs = (await _status(pool))["runs"]

    assert [(r["kind"], r["target"], r["state"], r["failed_stage"]) for r in runs] == [
        ("incremental", None, "failed", "start"), ("incremental", "r2", "failed", "restic_r2"),
    ]


async def test_a_purge_turns_on_its_last_run(pool, db_session):
    await pool.executemany(
        "INSERT INTO retention_runs (rule_key, ran_at, deleted, outcome) VALUES ($1, $2, $3, $4)",
        [
            ("push_job_retention", NOW - 30 * H, 5, "done"),
            ("push_job_retention", NOW - 6 * H, 0, "failed"),
            ("sync_history_retention", NOW - 6 * H, 9, "partial"),
            ("auth_session_retention", NOW - 27 * H, 7, "done"),
            ("admin_audit_retention", NOW - 6 * H, 1, "done"),
        ],
    )

    rules = {r["key"]: r["state"] for r in (await _status(pool))["retention"]["rules"]}

    assert {k: rules[f"{k}_retention"] for k in ("push_job", "sync_history", "auth_session", "admin_audit", "bulletin")} == {
        "push_job": "failed", "sync_history": "partial", "auth_session": "stale", "admin_audit": "ok",
        "bulletin": "not_configured",
    }


async def test_every_nightly_purge_has_a_row():
    from server.scheduler.runtime import RETENTION_PURGES

    assert [key for key, _, _ in routes.RETENTION_RULES] == [job_id for job_id, _ in RETENTION_PURGES]


async def test_the_next_run_and_the_sunday_checks_cross_midnight():
    late = datetime(2026, 12, 1, 23, 0, tzinfo=routes.TAIPEI)
    sunday = datetime(2026, 12, 6, 7, 0, tzinfo=routes.TAIPEI)

    assert routes.next_run(late) == datetime(2026, 12, 2, 6, 30, tzinfo=routes.TAIPEI)
    assert routes.next_sunday(sunday) == datetime(2026, 12, 13, 6, 30, tzinfo=routes.TAIPEI)
    assert routes.next_sunday(sunday, first_of_month=True) == datetime(2027, 1, 3, 6, 30, tzinfo=routes.TAIPEI)


async def test_without_the_ops_tables_nothing_is_set_up(pool, db_session, monkeypatch, tmp_path):
    monkeypatch.setattr(restore, "DELETIONS_LOG", tmp_path / "deletions.jsonl")

    body = await _status(pool)

    assert {c["state"] for c in body["copies"]} == {"not_configured"}
    assert {c["state"] for c in body["checks"]} == {"not_configured"}
    assert (body["runs"], body["last_success_at"], body["disk"]["state"]) == ([], None, "not_configured")
    assert body["deletion_log"]["entries"] == 0


async def test_a_deletion_the_log_lacks_fails_the_log(pool, db_session, ops, monkeypatch, tmp_path):
    log = tmp_path / "deletions.jsonl"
    log.write_text('{"user_id": "6f1c1a52-6f43-4a39-9d8e-6a0f3bd3a7a1", "at": "2026-11-20T00:00:00+00:00"}\n')
    monkeypatch.setattr(restore, "DELETIONS_LOG", log)
    await pool.execute(
        "INSERT INTO ops.backup_status VALUES ('deletions_r2', $1, NULL)", NOW - H,
    )
    await pool.execute(
        "INSERT INTO admin_audit_log (actor, action, target_user_id, ts) VALUES"
        " ('ops', 'user.deregister', '6f1c1a52-6f43-4a39-9d8e-6a0f3bd3a7a1', $1),"
        " ('ops', 'user.deregister', '0b7e4c1d-2f3a-4b5c-8d9e-0f1a2b3c4d5e', $2)",
        datetime(2026, 11, 20, tzinfo=UTC), NOW - 2 * H,
    )

    failed = await _status(pool)
    restore.append_lines(log, [{"user_id": "0b7e4c1d-2f3a-4b5c-8d9e-0f1a2b3c4d5e", "at": (NOW - 2 * H).isoformat()}], 0o644)
    logged = await _status(pool)

    assert (failed["deletion_log"]["state"], logged["deletion_log"]["state"]) == ("failed", "ok")


async def test_the_runs_copies_and_checks_the_host_recorded(pool, db_session, ops, monkeypatch, tmp_path):
    log = tmp_path / "deletions.jsonl"
    log.write_text(
        '\n{"user_id": "6f1c1a52-6f43-4a39-9d8e-6a0f3bd3a7a1", "at": "2026-11-20T00:00:00+00:00"}'
        '\n{"user_id": "0b7e4c1d-2f3a-4b5c-8d9e-0f1a2b3c4d5e", "at": "2026-11-30T00:00:00+00:00"}\n'
    )
    monkeypatch.setattr(restore, "DELETIONS_LOG", log)
    status = [
        ("snapshot", 2 * H, None), ("snapshot_r2", 2 * H, None), ("full", 72 * H - timedelta(minutes=3), None),
        ("drill_full", 72 * H, 71 * H), ("drill_snapshot_r2", 72 * H, None),
        ("drill_snapshot_offsite", 80 * H, 72 * H),
        ("check_r2", 37 * 24 * H, None), ("backup", 27 * H, None), ("deletions_r2", 2 * H, H),
    ]
    for kind, success, failure in status:
        await pool.execute(
            "INSERT INTO ops.backup_status VALUES ($1, $2, $3)", kind, NOW - success, failure and NOW - failure
        )
    parts = [
        ("snapshot_r2", 2 * H, 0, None),
        ("snapshot_offsite", 2 * H, 1, None),
        ("full", 72 * H, 0, '{"bytes": 131000000}'),
        ("drill_full", 71 * H, 1, None),
        ("drill_snapshot_offsite", 73 * H, 2, None),
        ("drill_snapshot_r2", 72 * H, 0, None),
        ("disk", 2 * H, 0, '{"host_free_kb": 104857600, "db_free_kb": 1048576}'),
    ]
    for kind, ago, status_code, detail in parts:
        await pool.execute(
            "INSERT INTO ops.backup_parts (kind, started_at, finished_at, exit_status, detail)"
            " VALUES ($1, $2, $3, $4, $5::jsonb)",
            kind, NOW - ago, NOW - ago + timedelta(minutes=3), status_code, detail,
        )
    await pool.execute(
        "INSERT INTO ops.backup_snapshots (taken_at, target, snapshot_id, added_bytes, stored_bytes, bucket_objects, bucket_bytes)"
        " VALUES ($1, 'r2', 'a1', 40000000, 20000000, 10, 8500000000)",
        NOW - 2 * H + timedelta(minutes=2),
    )
    await pool.execute(
        "INSERT INTO retention_runs (rule_key, ran_at, deleted, keep_days) VALUES"
        " ('auth_session_retention', $1, 214, 7)",
        NOW - 6 * H,
    )

    body = await _status(pool)

    copies = {c["id"]: c for c in body["copies"]}
    assert copies["offsite"]["state"] == "not_configured"
    assert (copies["r2"]["state"], copies["r2"]["bytes"], copies["r2"]["items"]) == ("stale", 8500000000, 1)
    assert (copies["weekly_full"]["state"], copies["weekly_full"]["bytes"]) == ("ok", 131000000)
    assert copies["legacy_r2"]["state"] == "stale"
    checks = {c["id"]: c for c in body["checks"]}
    assert (checks["restore_full"]["state"], checks["restore_full"]["error"]) == ("failed", "exit_1")
    assert (checks["restore_snapshot"]["state"], checks["restore_snapshot"]["error"]) == ("failed", "exit_2")
    assert (body["last_state"], body["r2_warn_bytes"]) == ("ok", routes.R2_WARN)
    assert checks["restic_check"]["state"] == "stale"
    runs = {(r["kind"], r["target"]): r for r in body["runs"]}
    assert runs[("incremental", "r2")]["added_bytes"] == 20000000
    assert (runs[("incremental", "offsite")]["failed_stage"], runs[("incremental", "offsite")]["error"]) == (
        "restic_offsite", "exit_1",
    )
    assert (runs[("full", None)]["added_bytes"], runs[("full", None)]["duration_s"]) == (131000000, 180)
    assert body["deletion_log"] == {
        "state": "failed", "entries": 1, "since": NOW - 72 * H,
        "last_at": datetime(2026, 11, 30, tzinfo=UTC),
    }
    assert (body["disk"]["state"], body["disk"]["free_bytes"]) == ("failed", 1024**3)
    rules = {r["key"]: r for r in body["retention"]["rules"]}
    assert (rules["auth_session_retention"]["keep_days"], rules["auth_session_retention"]["deleted_last_run"]) == (7, 214)
    assert rules["push_job_retention"]["deleted_last_run"] is None
    assert "/" not in json.dumps(body, default=str)
