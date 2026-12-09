"""The daily trends of the portal's Push and Sync pages (docs/portal/MOCK-SPEC.md
2.3): what each night counts from the raw push, sync and school rows, what
it counts again, the school requests counted by their clients, and what
the portal reads. In the server suite for the reason
test_portal_sync_job_retry.py gives."""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, text

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app.db import get_pool  # noqa: E402
from portal.app.routes import trends as routes  # noqa: E402
from portal.app.routes.users import PUSH_OUTCOMES  # noqa: E402
from server import trends  # noqa: E402
from server.auth.models import ExternalAccount, PushJob, User  # noqa: E402
from server.db import build_session_factory  # noqa: E402
from server.syncjobs.models import SyncJob, SyncRun  # noqa: E402
from server.tests.test_portal_overview import _deliveries, pool  # noqa: E402, F401

pytestmark = pytest.mark.asyncio(loop_scope="session")

# 01:00 Taipei on Dec 3: Dec 2 is the last finished day.
NOW = datetime(2026, 12, 2, 17, 0, tzinfo=UTC)
DEC_2 = datetime(2026, 12, 2, 4, 0, tzinfo=UTC)
DEC_1 = datetime(2026, 12, 1, 4, 0, tzinfo=UTC)


async def _rows(engine) -> set[tuple]:
    async with build_session_factory(engine)() as s:
        rows = (await s.execute(select(trends.DailyTrend).where(trends.DailyTrend.metric != trends.COUNTED))).scalars()
        return {(r.metric, r.day.isoformat(), r.key, r.value) for r in rows}


async def _seed(db_session, pool) -> None:
    user = User(student_id="b1")
    db_session.add(user)
    await db_session.flush()
    job = PushJob(user_id=user.id, dedupe_key="k", channel="course", scenario="s", fire_at=DEC_2, payload={},
                  status="sent")
    cancelled = PushJob(user_id=user.id, dedupe_key="c", channel="course", scenario="s", fire_at=DEC_2,
                        payload={}, status="cancelled", updated_at=DEC_2)
    skipped = PushJob(user_id=user.id, dedupe_key="sk", channel="course", scenario="s", fire_at=DEC_2,
                      payload={}, status="failed", last_error="all_tokens_skipped", updated_at=DEC_1)
    account = ExternalAccount(user_id=user.id, provider="ntust_sso", external_user_id="b1")
    db_session.add_all([job, cancelled, skipped, account])
    await db_session.flush()
    sync = SyncJob(user_id=user.id, external_account_id=account.id, job_type="ntust_courses")
    db_session.add(sync)
    await db_session.flush()
    db_session.add_all([
        SyncRun(sync_job_id=sync.id, user_id=user.id, status=status, error=error, started_at=DEC_2,
                finished_at=DEC_2)
        for status, error in (("succeeded", None), ("succeeded", "grades_partial"), ("failed", "http_503"),
                              ("failed", "credential_invalid:moodle_token_invalid"), ("running", None))
    ])
    await db_session.commit()
    await _deliveries(pool, job, "sent", 3, DEC_2)
    await _deliveries(pool, job, "failed", 1, DEC_2)
    await pool.execute(
        "UPDATE push_deliveries SET sent_at = $1 WHERE status = 'sent'", DEC_2,
    )
    # Its deliveries were all skipped: the job is counted, once.
    await _deliveries(pool, skipped, "skipped", 2, DEC_1)


async def test_a_night_counts_each_finished_day_and_recounts_the_last_three(db_session, pool, prepared_engine, test_settings):
    trends._school.clear()
    await _seed(db_session, pool)
    bucket = trends._bucket(DEC_2)
    trends._school.update({
        (bucket, "moodle", "sent"): 3, (bucket, "moodle", "answered"): 2,
        (bucket, "courses", "sent"): 1, (bucket, "courses", "answered"): 1,
    })
    factory = build_session_factory(prepared_engine)
    await trends.flush_school_counts(factory, test_settings)
    await trends.count_daily_trends(factory, test_settings, NOW)

    counted = await _rows(prepared_engine)
    assert {
        ("push", "2026-12-02", "accepted", 3.0), ("push", "2026-12-02", "failed", 1.0),
        ("push", "2026-12-02", "cancelled", 1.0), ("push", "2026-12-01", "skipped", 1.0),
        ("sync", "2026-12-02", "ok", 2.0),
        ("sync", "2026-12-02", "failed", 1.0), ("sync", "2026-12-02", "sign_in", 1.0),
        ("school", "2026-12-02", "moodle", 66.7), ("school", "2026-12-02", "courses", 100.0),
    } == counted

    # A delivery that settles after its day is counted the next night.
    await pool.execute("UPDATE push_deliveries SET status = 'sent', sent_at = $1 WHERE status = 'failed'", DEC_2)
    await trends.count_daily_trends(factory, test_settings, NOW + timedelta(days=1))

    recounted = await _rows(prepared_engine)
    assert ("push", "2026-12-02", "accepted", 4.0) in recounted
    assert not any(r[:3] == ("push", "2026-12-02", "failed") for r in recounted)


async def _school_counts(engine) -> dict[str, tuple[int, int]]:
    async with build_session_factory(engine)() as s:
        rows = (await s.execute(text("SELECT target, sum(ok), sum(failed) FROM school_checks_15m GROUP BY target"))).all()
    return {r[0]: (r[1], r[2]) for r in rows}


async def test_a_school_request_is_counted_by_its_client(db_session, prepared_engine, test_settings):
    from server.course_catalog import refresh

    trends._school.clear()
    answers = iter([httpx.Response(503), httpx.Response(200, json={"ok": 1}), httpx.Response(404)])

    class Stalls(httpx.AsyncByteStream):
        async def __aiter__(self):
            raise httpx.ReadTimeout("body")
            yield b""

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/down"):
            raise httpx.ConnectError("down", request=request)
        if request.url.path.endswith("/stalls"):
            return httpx.Response(200, stream=Stalls())
        return next(answers)

    async def stop(request: httpx.Request) -> None:
        if request.url.path.endswith("/stopped"):
            raise RuntimeError("stopped before sending")

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(answer), event_hooks=trends.school_hooks("courses", {"request": [stop]})
    )
    refresh.RETRY_BASE_SECONDS, saved = 0, refresh.RETRY_BASE_SECONDS
    try:
        # A 503 and its retry; the course system's own retry is not counted twice.
        assert await refresh._call(client, "path") == {"ok": 1}
        # A 404 is the server answering.
        assert (await client.get("https://school.test/missing")).status_code == 404
        with pytest.raises(httpx.ConnectError):
            await client.get("https://school.test/down")
        # Headers, then a body that times out.
        with pytest.raises(httpx.ReadTimeout):
            await client.get("https://school.test/stalls")
        with pytest.raises(RuntimeError):
            await client.get("https://school.test/stopped")
    finally:
        refresh.RETRY_BASE_SECONDS = saved
        await client.aclose()

    factory = build_session_factory(prepared_engine)
    await trends.flush_school_counts(factory, test_settings)
    assert await _school_counts(prepared_engine) == {"courses": (2, 3)}

    # A request flushed as sent and answered after evens out in its bucket.
    bucket = trends._bucket(DEC_2)
    trends._school[(bucket, "bulletins", "sent")] += 1
    await trends.flush_school_counts(factory, test_settings)
    trends._school[(bucket, "bulletins", "answered")] += 1
    await trends.flush_school_counts(factory, test_settings)
    assert (await _school_counts(prepared_engine))["bulletins"] == (1, 0)


async def test_the_trend_counts_what_the_push_page_counts(db_session, pool, prepared_engine, test_settings):
    at = datetime.now(UTC) - timedelta(days=1)
    user = User(student_id="b1")
    db_session.add(user)
    await db_session.flush()
    job = PushJob(user_id=user.id, dedupe_key="k", channel="course", scenario="s", fire_at=at, payload={},
                  status="sent")
    no_device, skipped = (
        PushJob(user_id=user.id, dedupe_key=key, channel="course", scenario="s", fire_at=at, payload={},
                status="failed", last_error=error, updated_at=at)
        for key, error in (("none", "no_active_tokens"), ("skipped", "all_tokens_skipped"))
    )
    db_session.add_all([job, no_device, skipped])
    await db_session.commit()
    for status, n in (("sent", 3), ("failed", 2), ("pending", 1), ("skipped", 1)):
        await _deliveries(pool, job, status, n, at)
    await _deliveries(pool, skipped, "skipped", 2, at)

    await trends.count_daily_trends(build_session_factory(prepared_engine), test_settings)

    page = {r["status"]: r["n"] for r in await pool.fetch(
        PUSH_OUTCOMES + "SELECT status, count(*) AS n FROM outcomes GROUP BY status"
    )}
    counted = {key: value for metric, _, key, value in await _rows(prepared_engine) if metric == "push"}
    assert (counted["accepted"], counted["failed"]) == (page["sent"], page["failed"]) == (3, 2)
    # Neither offered anything: the one with no token and the one all skipped.
    assert counted["skipped"] == 2


async def test_a_quiet_metric_keeps_its_saved_days(db_session, pool, prepared_engine, test_settings):
    yesterday = datetime.now(UTC).astimezone(routes.TAIPEI).date() - timedelta(days=1)
    long_ago = yesterday - timedelta(days=30)
    await pool.execute("INSERT INTO daily_trends (metric, day, key, value) VALUES ('sync', $1, 'ok', 4)", long_ago)
    # Counted every night since, with nothing to count.
    await pool.execute(
        "INSERT INTO daily_trends (metric, day, key, value) VALUES ('counted', $1, 'sync', 0)",
        yesterday - timedelta(days=1),
    )

    await trends.count_daily_trends(build_session_factory(prepared_engine), test_settings)

    assert ("sync", long_ago.isoformat(), "ok", 4.0) in await _rows(prepared_engine)


async def test_the_school_counts_are_pruned_past_their_window(db_session, prepared_engine, test_settings):
    now = datetime.now(UTC)
    old, kept = trends._bucket(now - timedelta(days=91)), trends._bucket(now - timedelta(days=89))
    factory = build_session_factory(prepared_engine)
    async with factory() as s:
        s.add_all([trends.SchoolCheck(bucket=at, target="moodle", ok=1, failed=0) for at in (old, kept)])
        await s.commit()

    assert await trends.prune_school_checks(factory, test_settings) == 1

    async with factory() as s:
        assert (await s.execute(select(trends.SchoolCheck.bucket))).scalars().all() == [kept]


async def test_the_portal_reads_the_last_finished_days_with_gaps_as_zero(db_session, pool, monkeypatch):
    yesterday = datetime.now(UTC).astimezone(routes.TAIPEI).date() - timedelta(days=1)
    for metric, day, key, value in (
        ("push", yesterday - timedelta(days=40), "accepted", 5),
        ("push", yesterday, "accepted", 7),
        ("school", yesterday, "moodle", 99.5),
        ("counted", yesterday, "push", 2),
        ("counted", yesterday, "school", 1),
    ):
        await pool.execute(
            "INSERT INTO daily_trends (metric, day, key, value) VALUES ($1, $2, $3, $4)", metric, day, key, value
        )

    push = await routes.trend("push", 7, pool=pool)
    school = await routes.trend("school", 7, pool=pool)
    sync = await routes.trend("sync", 30, pool=pool)

    assert push["since"] == yesterday - timedelta(days=40)
    assert [d["day"] for d in push["days"]] == [yesterday - timedelta(days=6 - i) for i in range(7)]
    assert push["days"][-1]["values"] == {"accepted": 7, "failed": 0, "skipped": 0, "cancelled": 0}
    assert push["days"][0]["values"]["accepted"] == 0
    assert school["days"] == [{"day": yesterday, "values": {"moodle": 99.5}}]
    assert (sync["since"], sync["days"]) == (None, [])
    assert isinstance(yesterday, date)


async def test_the_portal_shows_no_day_the_night_has_not_counted(db_session, pool):
    yesterday = datetime.now(UTC).astimezone(routes.TAIPEI).date() - timedelta(days=1)
    for metric, day, key in (
        ("push", yesterday - timedelta(days=3), "accepted"),
        ("counted", yesterday - timedelta(days=1), "push"),
    ):
        await pool.execute("INSERT INTO daily_trends (metric, day, key, value) VALUES ($1, $2, $3, 1)", metric, day, key)

    push = await routes.trend("push", 7, pool=pool)

    assert push["days"][-1]["day"] == yesterday - timedelta(days=1)


async def test_a_failing_metric_leaves_the_others_counted(db_session, prepared_engine, test_settings, monkeypatch):
    monkeypatch.setitem(trends.METRICS, "push", "SELECT * FROM no_such_table")
    factory = build_session_factory(prepared_engine)

    with pytest.raises(Exception):
        await trends.count_daily_trends(factory, test_settings, NOW)

    async with factory() as s:
        counted = set((await s.execute(
            select(trends.DailyTrend.key).where(trends.DailyTrend.metric == trends.COUNTED)
        )).scalars())
    assert counted == {"sync", "school"}


async def test_the_portal_takes_the_days_from_the_query_string(pool):
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[get_pool] = lambda: pool
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://portal") as client:
        week = await client.get("/api/analytics/trends/push", params={"days": "7"})
        other = await client.get("/api/analytics/trends/push", params={"days": "8"})
    assert (week.status_code, week.json()["since"], other.status_code) == (200, None, 422)


async def test_the_migration_reruns_and_downgrades(migration_db_url) -> None:
    from sqlalchemy.ext.asyncio import create_async_engine

    from server.tests.conftest import _alembic

    _alembic(migration_db_url, "upgrade", "a3d8f2c6e1b7")
    _alembic(migration_db_url, "stamp", "f1a6c3e8b2d4")
    _alembic(migration_db_url, "upgrade", "a3d8f2c6e1b7")
    _alembic(migration_db_url, "downgrade", "f1a6c3e8b2d4")
    engine = create_async_engine(migration_db_url)
    try:
        async with engine.connect() as conn:
            left = (await conn.execute(text(
                "SELECT to_regclass('daily_trends'), to_regclass('school_checks_15m')"
            ))).one()
    finally:
        await engine.dispose()
    assert tuple(left) == (None, None)
