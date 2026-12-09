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

import asyncpg
import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import update

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app.db import _asyncpg_dsn
from portal.app.routes import overview as routes
from server.auth.models import PushJob, User, UserActivityBucket
from server.course_announcements.models import (
    CourseAnnouncementItem,
    CourseAnnouncementItemDecision,
)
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
    stats = {"pending": pending, "oldest_pending_at": waited and NOW - waited}
    light = routes._reviews(stats, NOW)
    assert (light["state"], light["value"], light["detail"]) == (state, str(pending), detail)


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
        9: ("rejected", [("kept_deleted", 2)]),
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
                .values(state=state, created_at=NOW - timedelta(days=n))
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
        "reviewed_30d": 6,
        "approved_30d": 4,
        "rejected_30d": 2,
    }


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


async def test_the_overview_lists_every_light_and_a_failed_check_is_unknown(
    pool, db_session, monkeypatch
) -> None:
    async def broken(conn, now):
        raise asyncpg.UndefinedTableError("relation does not exist")

    monkeypatch.setattr(routes, "_tls", broken)
    body = await routes.overview(pool)
    lights = {light["key"]: light for light in body["lights"]}
    assert list(lights) == ["backend", "moodle_queue", "push", "school", "reviews", "backup", "tls"]
    assert {k for k, light in lights.items() if light["state"] == "no_data"} == {
        "backend", "moodle_queue", "school", "push", "backup",
    }
    assert lights["backend"]["needs"] == "G9, job results"
    assert (lights["tls"]["state"], lights["tls"]["error"]) == ("unknown", "UndefinedTableError")
    assert body["reviews"]["pending"] == 0


async def test_a_failed_review_query_leaves_the_card_unknown(pool, db_session, monkeypatch) -> None:
    async def broken(conn, now):
        raise asyncpg.QueryCanceledError("canceling statement due to statement timeout")

    monkeypatch.setattr(routes, "_review_stats", broken)
    body = await routes.overview(pool)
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
