"""The portal's Overview (docs/portal/MOCK-SPEC.md 2.1): each light's state
at its threshold edges, `no_data`, `stale` and `unknown`, the review card's
counts, and the accounts active per interval, run against the server's
tables. In the server suite for the reason test_portal_sync_job_retry.py
gives."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from types import SimpleNamespace

import asyncpg
import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import update

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app.config import Settings as PortalSettings
from portal.app.db import _asyncpg_dsn
from portal.app.routes import overview as routes
from server.auth.models import ExternalAccount, PushJob, User, UserActivityBucket, UserDevice
from server.course_announcements.models import (
    CourseAnnouncementItem,
    CourseAnnouncementItemDecision,
)
from server.config import Settings
from server.scheduler.runtime import RETENTION_PURGES
from server.syncjobs.models import SyncJob
from server.tests.conftest import (
    AnnouncementCourse,
    extracted_change,
    extraction_answer,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 12, 1, 9, 7, 30, tzinfo=UTC)


@pytest_asyncio.fixture(loop_scope="session")
async def pool(test_settings, db_session):
    p = await asyncpg.create_pool(_asyncpg_dsn(test_settings.database_url), min_size=1, max_size=2)
    yield p
    await p.close()


@pytest_asyncio.fixture(loop_scope="session")
async def backup_status(pool):
    """ops.backup_status as monitoring/postgres/monitor-role.sh creates it."""
    await pool.execute(
        "CREATE SCHEMA IF NOT EXISTS ops;"
        " CREATE TABLE IF NOT EXISTS ops.backup_status"
        " (kind text PRIMARY KEY, last_success_at timestamptz, last_failure_at timestamptz)"
    )
    yield
    await pool.execute("DROP SCHEMA ops CASCADE")


async def _job(db_session) -> PushJob:
    user = User(student_id="b1")
    db_session.add(user)
    await db_session.flush()
    job = PushJob(user_id=user.id, dedupe_key="k", channel="system", scenario="s", fire_at=NOW,
                  payload={}, status="sent")
    db_session.add(job)
    await db_session.commit()
    return job


async def _deliveries(pool, job: PushJob, status: str, n: int, at: datetime) -> None:
    await pool.execute(
        "INSERT INTO push_deliveries (push_job_id, user_id, provider, token_kind, token_hash,"
        " status, updated_at, next_retry_at)"
        " SELECT $1, $2, 'apns', 'standard', $3 || g, $3, $4, $4 FROM generate_series(1, $5) g",
        job.id, job.user_id, status, at, n,
    )


async def _light(pool, check, now: datetime = NOW) -> dict:
    async with pool.acquire() as conn:
        return await check(conn, now)


# The Push page's outcomes reach back 8 days from the database's clock, so
# the push lights are read at the real time.
@pytest.mark.parametrize(
    ("failed", "state", "value"),
    [(1, "ok", "99.0%"), (2, "warn", "98.0%"), (3, "warn", "97.0%"), (4, "bad", "96.0%")],
)
async def test_push_is_the_accepted_share_of_the_last_day(
    pool, db_session, failed, state, value
) -> None:
    now = datetime.now(UTC)
    job = await _job(db_session)
    await _deliveries(pool, job, "sent", 100 - failed, now - timedelta(minutes=5))
    await _deliveries(pool, job, "failed", failed, now - timedelta(hours=23))
    light = await _light(pool, routes._push, now)
    assert (light["state"], light["value"]) == (state, value)
    assert light["detail"] == f"{100 - failed} of 100 accepted"


async def test_push_rounds_its_share_down(pool, db_session) -> None:
    now = datetime.now(UTC)
    job = await _job(db_session)
    await _deliveries(pool, job, "sent", 197, now - timedelta(minutes=5))
    await _deliveries(pool, job, "failed", 2, now - timedelta(minutes=5))
    light = await _light(pool, routes._push, now)
    assert (light["state"], light["value"]) == ("warn", "98.9%")


async def test_push_counts_what_the_push_page_counts(pool, db_session) -> None:
    now = datetime.now(UTC)
    hour = now.replace(minute=0, second=0, microsecond=0)
    job = await _job(db_session)
    await _deliveries(pool, job, "sent", 3, hour - timedelta(minutes=89))
    for status in ("pending", "skipped"):
        await _deliveries(pool, job, status, 5, now - timedelta(minutes=5))
    await _deliveries(pool, job, "failed", 5, now - timedelta(hours=25))
    # A job that ran out of attempts with a delivery still pending fails with
    # nothing sent or refused; one that found no token, or whose deliveries
    # were all skipped, fails having offered nothing.
    no_device, stuck, all_skipped = (
        PushJob(user_id=job.user_id, dedupe_key=key, channel="system", scenario="s",
                fire_at=now, payload={}, status="failed", last_error=error,
                updated_at=now - timedelta(minutes=5))
        for key, error in (
            ("no device", "no_active_tokens"),
            ("stuck", "max_attempts"),
            ("all skipped", "all_tokens_skipped"),
        )
    )
    db_session.add_all([no_device, stuck, all_skipped])
    await db_session.commit()
    await _deliveries(pool, stuck, "pending", 1, now - timedelta(minutes=5))
    await _deliveries(pool, all_skipped, "skipped", 2, now - timedelta(minutes=5))
    light = await _light(pool, routes._push, now)
    assert light["detail"] == "3 of 4 accepted, 1 without a token"
    history = light["history"]
    assert len(history) == 24
    assert history[-1]["at"] == hour
    assert [p["value"] for p in history[-3:]] == [3, 0, 0]


async def test_push_is_bad_when_every_job_found_no_token(pool, db_session) -> None:
    now = datetime.now(UTC)
    job = await _job(db_session)
    db_session.add(
        PushJob(user_id=job.user_id, dedupe_key="none", channel="system", scenario="s", fire_at=now,
                payload={}, status="failed", last_error="no_active_tokens",
                updated_at=now - timedelta(minutes=5))
    )
    await db_session.commit()
    light = await _light(pool, routes._push, now)
    assert (light["state"], light["value"], light["detail"]) == ("bad", "None sent", "1 without a token")


async def test_push_without_deliveries_has_no_data_and_goes_stale(pool, db_session) -> None:
    now = datetime.now(UTC)
    job = await _job(db_session)
    assert (await _light(pool, routes._push, now))["state"] == "no_data"
    await _deliveries(pool, job, "sent", 1, now - timedelta(minutes=31))
    light = await _light(pool, routes._push, now)
    assert (light["state"], light["last_state"]) == ("stale", "ok")


@pytest.mark.parametrize(
    ("pending", "waited", "state", "detail"),
    [
        (0, None, "ok", None),
        (3, timedelta(hours=23), "ok", "Oldest waiting 23 h"),
        (3, timedelta(days=1), "ok", "Oldest waiting 1 d"),
        (3, timedelta(hours=25), "warn", "Oldest waiting 1 d"),
        (20, timedelta(minutes=5), "ok", "Oldest waiting 5 min"),
        (21, timedelta(minutes=5), "warn", "Oldest waiting 5 min"),
        (3, timedelta(days=3), "warn", "Oldest waiting 3 d"),
        (3, timedelta(days=3, minutes=1), "bad", "Oldest waiting 3 d"),
    ],
)
async def test_reviews_turn_on_the_oldest_wait_and_the_count(pending, waited, state, detail) -> None:
    changed = NOW - timedelta(hours=4)
    stats = {"pending": pending, "oldest_pending_at": waited and NOW - waited, "changed_at": changed}
    light = routes._reviews(stats, NOW)
    assert (light["state"], light["value"], light["detail"]) == (state, str(pending), detail)
    # When the inbox last changed, however long ago: the count is taken now.
    assert light["as_of"] == changed


async def test_review_stats_count_the_inbox_and_the_last_30_days(
    pool, announcement_course: AnnouncementCourse
) -> None:
    # Each announcement's item state and its decisions, newest last.
    decided = {
        1: ("pending", [("reextracted", 1)]),
        2: ("approved", [("approved_batch", 29)]),
        3: ("superseded", []),
        4: ("rejected", [("rejected", 31)]),
        5: ("rejected", [("kept_edited", 1)]),
        # Approved, then its change edited by hand: still an approval.
        6: ("edited", [("approved", 3), ("edited", 2)]),
        # Each choice counts as the approval or the rejection it is.
        7: ("approved", [("reextracted", 5), ("took_reextracted", 4)]),
        8: ("approved", [("recreated", 2)]),
        9: ("rejected", [("kept_deleted", 0.5)]),
    }
    # The pending announcement holds two items, and the inbox counts both.
    second = extracted_change(start_date="2026-11-26", end_date="2026-11-26")
    for n in decided:
        await announcement_course.post(n)
        changes = [extracted_change(), second] if n == 1 else [extracted_change()]
        await announcement_course.extract(
            extraction_answer(labels=["class_cancel"], course_changes=changes)
        )
    ids = {
        n: [item.id for item in await announcement_course.items(f"{100 + n}-{900 + n}")]
        for n in decided
    }
    assert len(ids[1]) == 2
    async with announcement_course.factory() as session:
        for n, (state, decisions) in decided.items():
            await session.execute(
                update(CourseAnnouncementItem)
                .where(CourseAnnouncementItem.id.in_(ids[n]))
                .values(
                    state=state, created_at=NOW - timedelta(days=n), updated_at=NOW - timedelta(days=n)
                )
            )
            session.add_all(
                CourseAnnouncementItemDecision(
                    item_id=ids[n][0], decided_by="ops", action=action,
                    decided_at=NOW - timedelta(days=days),
                )
                for action, days in decisions
            )
        await session.commit()
    async with pool.acquire() as conn:
        stats = await routes._review_stats(conn, NOW)
    assert stats == {
        "pending": 2,
        "oldest_pending_at": NOW - timedelta(days=1),
        "changed_at": NOW - timedelta(days=0.5),
        "reviewed_30d": 6,
        "approved_30d": 4,
        "rejected_30d": 2,
    }
    async with announcement_course.factory() as session:
        await session.execute(
            update(CourseAnnouncementItem)
            .where(CourseAnnouncementItem.id == ids[3][0])
            .values(updated_at=NOW - timedelta(hours=1))
        )
        await session.commit()
    async with pool.acquire() as conn:
        assert (await routes._review_stats(conn, NOW))["changed_at"] == NOW - timedelta(hours=1)


async def test_backup_without_its_table_or_a_run_has_no_data(pool, db_session) -> None:
    assert (await _light(pool, routes._backup))["needs"] == "ops.backup_status"


@pytest.mark.parametrize(
    ("success", "failure", "state", "value"),
    [
        (timedelta(hours=8, minutes=29), None, "ok", "8 h ago"),
        (timedelta(hours=16, minutes=29), timedelta(hours=1), "warn", "16 h ago"),
        (timedelta(hours=8, minutes=31), None, "warn", "8 h ago"),
        (timedelta(hours=2), timedelta(hours=1), "warn", "2 h ago"),
        (timedelta(hours=2), timedelta(hours=3), "ok", "2 h ago"),
        (timedelta(hours=16, minutes=31), timedelta(hours=1), "bad", "16 h ago"),
        (None, timedelta(hours=1), "bad", "Failed"),
    ],
)
async def test_backup_turns_on_the_last_success_and_failure(
    pool, db_session, backup_status, success, failure, state, value
) -> None:
    await pool.execute(
        "INSERT INTO ops.backup_status VALUES ('snapshot', $1, $2)",
        success and NOW - success,
        failure and NOW - failure,
    )
    light = await _light(pool, routes._backup)
    assert (light["state"], light["value"]) == (state, value)
    failed_last = failure is not None and (success is None or failure < success)
    assert (light["detail"] is not None) == failed_last


async def test_backup_goes_stale_when_no_run_is_recorded(pool, db_session, backup_status) -> None:
    assert (await _light(pool, routes._backup))["state"] == "no_data"
    await pool.execute(
        "INSERT INTO ops.backup_status VALUES ('snapshot', $1, NULL)", NOW - timedelta(hours=9, minutes=1)
    )
    light = await _light(pool, routes._backup)
    assert (light["state"], light["last_state"]) == ("stale", "warn")


async def test_a_backup_job_that_stopped_is_bad_not_stale(pool, db_session, backup_status) -> None:
    await pool.execute(
        "INSERT INTO ops.backup_status VALUES ('snapshot', $1, NULL)", NOW - timedelta(hours=17)
    )
    light = await _light(pool, routes._backup)
    assert (light["state"], light["value"]) == ("bad", "17 h ago")


async def _pin_set(pool, name: str, expires: timedelta, results: dict) -> None:
    await pool.execute(
        "INSERT INTO tls_pin_sets (id, domains, pins, expires_at, monitored_hosts, watch_results,"
        " updated_at) VALUES ($1, '[]', '[]', $2, $3, $4, now())",
        name, NOW + expires, json.dumps(list(results)), json.dumps(results),
    )


def _check(at: datetime, matches: int | None = 1, succeeded: datetime | None = None) -> dict:
    return {
        "checked_at": at.isoformat(),
        "last_success_at": (succeeded or at).isoformat(),
        "gauges": {"trusted": 1, "matches": matches, "chain": ""},
    }


@pytest.mark.parametrize(
    ("days", "matches", "state", "detail"),
    [
        (60, 1, "ok", "First pin set expires Jan 30"),
        (59, 1, "warn", "First pin set expires Jan 29"),
        (30, 1, "warn", "First pin set expires Dec 31"),
        (29, 1, "bad", "First pin set expires Dec 30"),
        (200, 0, "bad", "b.example matches no pin"),
    ],
)
async def test_tls_turns_on_the_first_expiry_and_the_pins_served(
    pool, db_session, days, matches, state, detail
) -> None:
    await _pin_set(pool, "a", timedelta(days=days, hours=1), {"a.example": _check(NOW)})
    await _pin_set(pool, "b", timedelta(days=300), {"b.example": _check(NOW, matches)})
    light = await _light(pool, routes._tls)
    assert (light["state"], light["value"], light["detail"]) == (state, f"{days} d", detail)


async def test_tls_without_sets_has_no_data_and_goes_stale(pool, db_session) -> None:
    assert (await _light(pool, routes._tls))["state"] == "no_data"
    await _pin_set(pool, "a", timedelta(days=90), {"a.example": _check(NOW - timedelta(days=1, minutes=1))})
    light = await _light(pool, routes._tls)
    assert (light["state"], light["last_state"]) == ("stale", "ok")


async def test_tls_goes_stale_when_a_host_has_failed_its_checks_for_a_day(pool, db_session) -> None:
    await _pin_set(pool, "a", timedelta(days=90), {
        "a.example": _check(NOW),
        "b.example": _check(NOW, succeeded=NOW - timedelta(days=1, minutes=1)),
    })
    light = await _light(pool, routes._tls)
    assert (light["state"], light["last_state"]) == ("stale", "ok")


async def test_tls_is_stale_while_a_host_has_never_been_checked(pool, db_session) -> None:
    never = {"checked_at": NOW.isoformat(), "error": "timeout"}
    await _pin_set(pool, "a", timedelta(days=90), {"a.example": _check(NOW), "b.example": never})
    await _pin_set(pool, "b", timedelta(days=90), {"c.example": {}})
    light = await _light(pool, routes._tls)
    assert (light["state"], light["last_state"], light["detail"]) == (
        "stale", "ok", "b.example not checked yet",
    )
    # A known bad result still shows.
    await _pin_set(pool, "c", timedelta(days=90), {"d.example": _check(NOW, matches=0)})
    assert (await _light(pool, routes._tls))["state"] == "bad"


async def _ran(pool, ago: timedelta, **other: timedelta | None) -> None:
    """Every nightly job last ran `ago` before NOW, but those in `other`: at
    their own time, or never when it is None."""
    runs = {key: other.get(key, ago) for key in (*routes.NIGHTLY_JOBS, *other)}
    await pool.executemany(
        "INSERT INTO retention_runs (rule_key, ran_at, deleted) VALUES ($1, $2, 0)",
        [(key, NOW - at) for key, at in runs.items() if at is not None],
    )


async def test_the_nightly_jobs_are_the_ones_the_scheduler_runs() -> None:
    assert set(routes.NIGHTLY_JOBS) == {key for key, _ in RETENTION_PURGES}


@pytest.mark.parametrize(
    ("other", "state", "value", "detail"),
    [
        ({}, "ok", "12 / 12", None),
        ({"push_job_retention": timedelta(hours=26)}, "ok", "12 / 12", None),
        (
            {"push_job_retention": timedelta(hours=26, minutes=1)},
            "warn", "11 / 12", "push_job_retention has not finished for 1 d",
        ),
        ({"push_job_retention": timedelta(hours=50)}, "warn", "11 / 12", "push_job_retention has not finished for 2 d"),
        (
            {"bulletin_retention": timedelta(hours=27), "sync_history_retention": timedelta(hours=50, minutes=1)},
            "bad", "10 / 12", "sync_history_retention has not finished for 2 d",
        ),
        ({"pen_pal_code_retention": None}, "bad", "11 / 12", "pen_pal_code_retention has never finished"),
        # A job the scheduler no longer runs.
        ({"retired_retention": timedelta(days=9)}, "ok", "12 / 12", None),
    ],
)
async def test_backend_counts_the_nightly_jobs_that_ran_and_names_the_latest(
    pool, db_session, other, state, value, detail
) -> None:
    await _ran(pool, timedelta(hours=3), **other)
    light = await _light(pool, routes._backend)
    assert (light["state"], light["value"], light["detail"]) == (state, value, detail)
    assert light["as_of"] == NOW - timedelta(hours=3)


@pytest.mark.parametrize("outcome", ["failed", "partial"])
async def test_backend_counts_no_run_that_did_not_finish(pool, db_session, outcome) -> None:
    await _ran(pool, timedelta(hours=3), push_job_retention=timedelta(hours=51))
    await pool.execute(
        "INSERT INTO retention_runs (rule_key, ran_at, deleted, outcome) VALUES ('push_job_retention', $1, 0, $2)",
        NOW - timedelta(hours=3), outcome,
    )
    light = await _light(pool, routes._backend)
    assert (light["state"], light["detail"]) == ("bad", "push_job_retention has not finished for 2 d")


async def test_backend_without_a_recorded_run_has_no_data(pool, db_session) -> None:
    await _ran(pool, timedelta(hours=3), **dict.fromkeys(routes.NIGHTLY_JOBS))
    assert (await _light(pool, routes._backend))["needs"] == "retention_runs"


async def test_backend_is_bad_while_a_due_push_waits(pool, db_session) -> None:
    await _ran(pool, timedelta(hours=1))
    job = await _job(db_session)
    waiting = dict(user_id=job.user_id, channel="system", scenario="s", payload={}, status="pending",
                   available_at=NOW - timedelta(hours=1))
    db_session.add(PushJob(dedupe_key="just due", fire_at=NOW - timedelta(minutes=4), **waiting))
    db_session.add(PushJob(dedupe_key="later", fire_at=NOW + timedelta(hours=1), **waiting))
    await db_session.commit()
    assert (await _light(pool, routes._backend))["state"] == "ok"

    # Fired two days ago and put off since: due from when it could be sent.
    stuck = {**waiting, "available_at": NOW - timedelta(minutes=20)}
    db_session.add(PushJob(dedupe_key="stuck", fire_at=NOW - timedelta(days=2), **stuck))
    await db_session.commit()
    light = await _light(pool, routes._backend)
    assert (light["state"], light["detail"]) == ("bad", "1 push due for 20 min")

    await pool.execute("DELETE FROM retention_runs")
    light = await _light(pool, routes._backend)
    assert (light["state"], light["value"], light["as_of"]) == ("bad", "0 / 12", None)


@pytest.mark.parametrize(("claimed", "state"), [(9, "ok"), (11, "bad")])
async def test_backend_is_bad_while_a_claimed_push_stays_unsent(pool, db_session, claimed, state) -> None:
    await _ran(pool, timedelta(hours=1))
    job = await _job(db_session)
    db_session.add(PushJob(
        user_id=job.user_id, channel="system", scenario="s", payload={}, dedupe_key="claimed",
        status="processing", fire_at=NOW - timedelta(hours=1), available_at=NOW - timedelta(hours=1),
        locked_by="w", locked_at=NOW - timedelta(minutes=claimed),
    ))
    await db_session.commit()
    light = await _light(pool, routes._backend)
    assert (light["state"], light["detail"]) == (state, "1 push due for 11 min" if state == "bad" else None)


_SETTINGS = PortalSettings.model_construct(sync_job_device_active_days=90, sync_job_device_push_days=14)
_REQUEST = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=_SETTINGS)))


async def _queue(conn, now: datetime, settings: PortalSettings = _SETTINGS) -> dict:
    return await routes._queue(conn, now, settings)


async def test_the_queue_counts_by_the_workers_configured_windows(pool, db_session, monkeypatch) -> None:
    await pool.execute(
        "INSERT INTO sync_policies (job_type, enabled, default_interval_seconds)"
        " VALUES ('moodle_assignments', true, 3600) ON CONFLICT (job_type) DO UPDATE SET enabled = true"
    )
    await _sync_job(db_session, "b1", late=timedelta(hours=5), seen=timedelta(days=100))
    assert (await _light(pool, _queue))["state"] == "ok"
    wider = PortalSettings.model_construct(sync_job_device_active_days=180, sync_job_device_push_days=14)
    assert (await _light(pool, lambda conn, now: routes._queue(conn, now, wider)))["state"] == "bad"

    monkeypatch.setenv("TIGERDUCK_SYNC_JOB_DEVICE_ACTIVE_DAYS", "180")
    monkeypatch.setenv("TIGERDUCK_SYNC_JOB_DEVICE_PUSH_DAYS", "7")
    backend, portal = Settings(_env_file=None, env="development"), PortalSettings.from_env()
    for name in ("sync_job_device_active_days", "sync_job_device_push_days"):
        assert getattr(portal, name) == getattr(backend, name)
        assert PortalSettings.model_fields[name].default == Settings.model_fields[name].default


async def _sync_job(
    db_session, student: str, *, late: timedelta, syncing: bool = True, status: str = "pending",
    seen: timedelta = timedelta(days=1), **switches: bool,
) -> None:
    user = User(student_id=student)
    db_session.add(user)
    await db_session.flush()
    account = ExternalAccount(user_id=user.id, provider="ntust_sso", external_user_id=student)
    db_session.add_all([
        account,
        UserDevice(user_id=user.id, client_device_id=student, platform="ios", cloud_sync_enabled=syncing,
                   last_seen_at=NOW - seen, **switches),
    ])
    await db_session.flush()
    db_session.add(SyncJob(user_id=user.id, external_account_id=account.id, job_type="moodle_assignments",
                           status=status, run_after=NOW - late))
    await db_session.commit()


async def test_the_queue_turns_on_the_jobs_the_worker_would_claim(pool, db_session) -> None:
    assert (await _light(pool, _queue))["state"] == "no_data"
    await pool.execute(
        "INSERT INTO system_settings (key, value) VALUES ('moodle_suspended_until', $1::jsonb)",
        # Not a time: the worker reads no pause in it.
        json.dumps({"until": 20991231}),
    )
    await pool.execute(
        "INSERT INTO sync_policies (job_type, enabled, default_interval_seconds)"
        " VALUES ('moodle_assignments', true, 3600) ON CONFLICT (job_type) DO UPDATE SET enabled = true"
    )
    await _sync_job(db_session, "b1", late=timedelta(minutes=9))
    await _sync_job(db_session, "b2", late=timedelta(hours=5), syncing=False)
    await _sync_job(db_session, "b3", late=timedelta(hours=5), status="running")
    # A device the worker no longer serves: unseen for 90 days, with no push.
    await _sync_job(db_session, "b6", late=timedelta(hours=5), seen=timedelta(days=91))
    await _sync_job(
        db_session, "b7", late=timedelta(hours=5),
        sync_courses=False, sync_assignments=False, sync_assignment_reminders=False,
    )
    # The worker runs one job of a user at a time.
    await pool.execute(
        "INSERT INTO sync_policies (job_type, enabled, default_interval_seconds)"
        " VALUES ('calendar', true, 3600) ON CONFLICT (job_type) DO UPDATE SET enabled = true"
    )
    await pool.execute(
        "INSERT INTO sync_jobs (user_id, external_account_id, job_type, status, run_after)"
        " SELECT user_id, external_account_id, 'calendar', 'pending', $1 FROM sync_jobs"
        " WHERE status = 'running'",
        NOW - timedelta(hours=5),
    )
    light = await _light(pool, _queue)
    assert (light["state"], light["value"], light["detail"]) == ("ok", "On time", "1 running")

    await _sync_job(db_session, "b4", late=timedelta(minutes=40))
    light = await _light(pool, _queue)
    assert (light["state"], light["value"]) == ("warn", "40 min")
    assert light["detail"] == "Oldest overdue, 1 waiting, 1 running"

    await _sync_job(db_session, "b5", late=timedelta(minutes=61))
    assert (await _light(pool, _queue))["state"] == "bad"

    await pool.execute(
        "UPDATE sync_jobs SET locked_at = $1 WHERE status = 'running'", NOW - timedelta(minutes=30)
    )
    assert (await _light(pool, _queue))["value"] == "1 h"
    await pool.execute(
        "UPDATE sync_jobs SET locked_at = $1 WHERE status = 'running'", NOW - timedelta(minutes=31)
    )
    light = await _light(pool, _queue)
    assert (light["state"], light["value"]) == ("bad", "Stuck")
    assert light["detail"] == "A job running for 31 min, 2 waiting"

    await pool.execute(
        "UPDATE system_settings SET value = $1::jsonb WHERE key = 'moodle_suspended_until'",
        json.dumps({"until": (NOW + timedelta(hours=2)).replace(tzinfo=None).isoformat()}),
    )
    light = await _light(pool, _queue)
    assert (light["state"], light["value"]) == ("bad", "Paused")


async def _checks(pool, target: str, ago: timedelta, ok: int, failed: int) -> None:
    await pool.execute(
        "INSERT INTO school_checks_15m (bucket, target, ok, failed) VALUES ($1, $2, $3, $4)",
        NOW.replace(minute=0, second=0, microsecond=0) - ago, target, ok, failed,
    )


async def test_school_shows_the_server_doing_worst_over_the_day(pool, db_session) -> None:
    assert (await _light(pool, routes._school))["state"] == "no_data"
    await _checks(pool, "moodle", timedelta(hours=3), 970, 30)
    await _checks(pool, "courses", timedelta(minutes=15), 100, 0)
    await _checks(pool, "bulletins", timedelta(hours=25), 0, 50)
    # Too few requests in the day to judge.
    await _checks(pool, "bulletins", timedelta(hours=2), 10, 9)
    light = await _light(pool, routes._school, NOW.replace(minute=0, second=0, microsecond=0))
    assert (light["state"], light["value"], light["detail"]) == ("ok", "97.0%", "Moodle, the lowest of 2")

    await _checks(pool, "moodle", timedelta(hours=4), 0, 1)
    assert (await _light(pool, routes._school, NOW.replace(minute=0, second=0, microsecond=0)))["state"] == "warn"


async def test_school_counts_the_bucket_the_last_hour_began_in(pool, db_session) -> None:
    await _checks(pool, "moodle", timedelta(hours=5), 10_000, 0)
    await _checks(pool, "courses", timedelta(minutes=15), 100, 0)
    # 08:00 to 08:15, part of the hour before 09:07.
    await _checks(pool, "moodle", timedelta(hours=1), 0, 10)
    assert (await _light(pool, routes._school))["state"] == "bad"
    await pool.execute("UPDATE school_checks_15m SET bucket = bucket - interval '15 minutes' WHERE ok = 0")
    assert (await _light(pool, routes._school))["state"] == "ok"


async def test_school_is_bad_for_a_quiet_server_that_stops_answering(pool, db_session) -> None:
    await _checks(pool, "bulletins", timedelta(minutes=15), 0, 10)
    light = await _light(pool, routes._school)
    assert (light["state"], light["value"]) == ("bad", "0.0%")
    assert light["detail"] == "Bulletins failing in the last hour"


async def test_school_is_bad_when_a_server_fails_most_of_the_last_hour(pool, db_session) -> None:
    hour = NOW.replace(minute=0, second=0, microsecond=0)
    await _checks(pool, "moodle", timedelta(hours=5), 10_000, 0)
    await _checks(pool, "moodle", timedelta(minutes=15), 4, 5)
    assert (await _light(pool, routes._school, hour))["state"] == "ok"

    await _checks(pool, "moodle", timedelta(minutes=30), 0, 1)
    light = await _light(pool, routes._school, hour)
    assert (light["state"], light["detail"]) == ("bad", "Moodle failing in the last hour")


async def test_the_overview_lists_every_light_and_a_failed_check_is_unknown(
    pool, db_session, monkeypatch
) -> None:
    async def broken(conn, now):
        raise asyncpg.UndefinedTableError("relation does not exist")

    monkeypatch.setattr(routes, "_tls", broken)
    body = await routes.overview(_REQUEST, pool)
    lights = {light["key"]: light for light in body["lights"]}
    assert list(lights) == ["backend", "moodle_queue", "push", "school", "reviews", "backup", "tls"]
    assert {k for k, light in lights.items() if light["state"] == "no_data"} == {
        "backend", "moodle_queue", "school", "push", "backup",
    }
    assert lights["backend"]["needs"] == "retention_runs"
    assert (lights["tls"]["state"], lights["tls"]["error"]) == ("unknown", "UndefinedTableError")
    assert body["reviews"]["pending"] == 0


async def test_a_failed_review_query_leaves_the_card_unknown(pool, db_session, monkeypatch) -> None:
    async def broken(conn, now):
        raise asyncpg.QueryCanceledError("canceling statement due to statement timeout")

    monkeypatch.setattr(routes, "_review_stats", broken)
    body = await routes.overview(_REQUEST, pool)
    reviews = next(light for light in body["lights"] if light["key"] == "reviews")
    assert (reviews["state"], body["reviews"]) == ("unknown", None)


async def _active(db_session, user: User, family: str, *buckets: datetime) -> None:
    db_session.add_all(
        UserActivityBucket(bucket=b, family=family, user_id=user.id) for b in buckets
    )


async def test_activity_counts_distinct_accounts_per_interval(pool, db_session) -> None:
    ann = User(student_id="b1", created_at=NOW - timedelta(days=30))
    ben = User(student_id="b2", created_at=NOW - timedelta(hours=1))
    gone = User(student_id="b3", created_at=NOW - timedelta(days=30),
                deleted_at=NOW - timedelta(minutes=30))
    # An account counts from the instant it is made until the instant it goes.
    joined = User(student_id="b4", created_at=datetime(2026, 12, 1, 8, 45, tzinfo=UTC))
    left = User(student_id="b5", created_at=NOW - timedelta(days=30),
                deleted_at=datetime(2026, 12, 1, 9, tzinfo=UTC))
    db_session.add_all([ann, ben, gone, joined, left])
    await db_session.flush()
    last = datetime(2026, 12, 1, 8, 45, tzinfo=UTC)
    await _active(db_session, ann, "apple", last, last + timedelta(minutes=5))
    await _active(db_session, ann, "android", last + timedelta(minutes=10))
    await _active(db_session, ben, "android", last, last - timedelta(minutes=30))
    # In the interval still running, so in no point.
    await _active(db_session, ben, "android", last + timedelta(minutes=15))
    await db_session.commit()

    async with pool.acquire() as conn:
        body = await routes.activity_points(conn, NOW, 30)
        android = await routes.activity_points(conn, NOW, 30, "android")
    points = body["points"]
    assert (body["from"], body["to"], len(points)) == (
        datetime(2026, 11, 30, 9, tzinfo=UTC), datetime(2026, 12, 1, 9, tzinfo=UTC), 48
    )
    assert [(p["at"], p["active"], p["total"]) for p in points[-3:]] == [
        (datetime(2026, 12, 1, 7, 30, tzinfo=UTC), 0, 3),
        (datetime(2026, 12, 1, 8, tzinfo=UTC), 1, 4),
        (datetime(2026, 12, 1, 8, 30, tzinfo=UTC), 2, 3),
    ]
    assert [p["active"] for p in android["points"][-2:]] == [1, 2]


@pytest.mark.parametrize(
    ("interval", "hours"),
    [(10, 6), (30, 24), (60, 48), (720, 576), (1440, 1152), (10080, 8064)],
)
async def test_each_interval_spans_its_hours(pool, db_session, interval, hours) -> None:
    async with pool.acquire() as conn:
        body = await routes.activity_points(conn, NOW, interval)
    assert body["to"] - body["from"] == timedelta(hours=hours)
    assert len(body["points"]) == hours * 60 // interval


@pytest.mark.parametrize(
    ("interval", "to"),
    [
        # NOW is Tuesday 2026-12-01 17:07:30 in Taipei.
        (10, datetime(2026, 12, 1, 17, tzinfo=routes.TAIPEI)),
        (30, datetime(2026, 12, 1, 17, tzinfo=routes.TAIPEI)),
        (60, datetime(2026, 12, 1, 17, tzinfo=routes.TAIPEI)),
        (720, datetime(2026, 12, 1, 12, tzinfo=routes.TAIPEI)),
        (1440, datetime(2026, 12, 1, tzinfo=routes.TAIPEI)),
        (10080, datetime(2026, 11, 30, tzinfo=routes.TAIPEI)),
    ],
)
async def test_points_start_on_taipeis_clock(pool, interval, to) -> None:
    async with pool.acquire() as conn:
        body = await routes.activity_points(conn, NOW, interval)
    assert body["to"] == to


async def test_a_week_before_the_first_point_still_starts_on_monday(pool) -> None:
    sunday = datetime(2026, 11, 1, 10, tzinfo=routes.TAIPEI)
    async with pool.acquire() as conn:
        body = await routes.activity_points(conn, sunday, 10080)
    assert body["to"] == datetime(2026, 10, 26, tzinfo=routes.TAIPEI)


async def test_another_interval_is_refused(pool) -> None:
    with pytest.raises(HTTPException) as refused:
        await routes.activity(interval=20, family=None, pool=pool)
    assert refused.value.status_code == 422
