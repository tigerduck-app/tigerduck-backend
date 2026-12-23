"""The accounts with a signed-in request per 5 minutes (`user_activity_5m`),
written after the response in a transaction of their own, and their daily
counts (`active_users_daily`), written before the year-old buckets go."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, time, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError

from server.academic_calendar.terms import SCHOOL_TZ
from server.auth import activity, retention
from server.auth.activity import activity_bucket
from server.auth.models import ActiveUsersDay, User, UserActivityBucket, VersionReportingDay
from server.auth.retention import prune_device_history
from server.config import Settings
from server.db import build_session_factory
from server.retention_runs import RetentionRun
from server.scheduler.runtime import run_purge
from server.tests.test_auth_refresh import LOGIN_BODY, _bearer, do_login

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _rows(client, *columns) -> list[tuple]:
    async with build_session_factory(client.app.state.engine)() as session:
        return sorted(tuple(row) for row in await session.execute(select(*columns)))


async def _poll(client, tokens: dict) -> None:
    response = await client.get("/v3/sync/revision", headers=_bearer(tokens))
    assert response.status_code == 200, response.text


async def test_buckets_start_on_five_minute_marks() -> None:
    at = datetime(2026, 12, 1, 9, 14, 59, 999_999, tzinfo=UTC)
    assert activity_bucket(at) == datetime(2026, 12, 1, 9, 10, tzinfo=UTC)
    assert activity_bucket(at.replace(minute=15, second=0, microsecond=0)) == datetime(
        2026, 12, 1, 9, 15, tzinfo=UTC
    )


async def test_a_signed_in_request_marks_its_account_once_per_bucket(client, monkeypatch) -> None:
    writes = []
    scope = activity.session_scope

    def counted(factory):
        writes.append(factory)
        return scope(factory)

    bucket = datetime(2026, 12, 1, 9, 10, tzinfo=UTC)
    monkeypatch.setattr(activity, "session_scope", counted)
    monkeypatch.setattr(activity, "activity_bucket", lambda at: bucket)
    # An earlier test's request at the real time leaves a later bucket, behind
    # which this fixed one counts as outlived and is written each time.
    monkeypatch.setattr(activity, "_RECORDED", activity._RecordedActivity())
    tokens = await do_login(client)
    assert await _rows(client, UserActivityBucket.family) == []
    for _ in range(3):
        await _poll(client, tokens)
    assert await _rows(client, UserActivityBucket.bucket, UserActivityBucket.family) == [
        (bucket, "apple")
    ]
    assert len(writes) == 1


async def test_a_request_sent_in_the_background_marks_nobody(client) -> None:
    tokens = await do_login(client)
    for state in ("background", " Background "):
        response = await client.get(
            "/v3/sync/revision", headers={**_bearer(tokens), "TigerDuck-App-State": state}
        )
        assert response.status_code == 200, response.text
    assert await _rows(client, UserActivityBucket.family) == []
    response = await client.get(
        "/v3/sync/revision", headers={**_bearer(tokens), "TigerDuck-App-State": "active"}
    )
    assert response.status_code == 200, response.text
    assert await _rows(client, UserActivityBucket.family) == [("apple",)]


async def test_a_late_request_from_an_earlier_bucket_keeps_the_current_one() -> None:
    recorded = activity._RecordedActivity()
    pair = (uuid.uuid4(), None)
    bucket = datetime(2026, 12, 1, 9, 10, tzinfo=UTC)
    assert recorded.claim(bucket, pair)
    assert recorded.claim(bucket - timedelta(minutes=5), pair)
    assert not recorded.claim(bucket, pair)


async def test_each_family_of_an_account_is_marked(client) -> None:
    tokens = await do_login(client)
    response = await client.post(
        "/v3/auth/login",
        json={**LOGIN_BODY, "device_info": {"client_device_id": "pixel", "platform": "android"}},
    )
    assert response.status_code == 200, response.text
    await _poll(client, tokens)
    await _poll(client, response.json())
    users = {user for (user,) in await _rows(client, UserActivityBucket.user_id)}
    assert len(users) == 1
    assert [f for (f,) in await _rows(client, UserActivityBucket.family)] == ["android", "apple"]


async def test_a_request_whose_handler_fails_leaves_the_next_to_mark_it(client) -> None:
    tokens = await do_login(client)
    refused = await client.post(
        "/v3/sync/courses/upload", json={"courses": "none"}, headers=_bearer(tokens)
    )
    assert refused.status_code == 422, refused.text
    assert await _rows(client, UserActivityBucket.family) == []
    await _poll(client, tokens)
    assert await _rows(client, UserActivityBucket.family) == [("apple",)]


async def test_a_failed_write_answers_the_request_and_tries_again(client, monkeypatch) -> None:
    tokens = await do_login(client)
    scope = activity.session_scope

    def failing(factory):
        monkeypatch.setattr(activity, "session_scope", scope)
        raise OperationalError("INSERT", {}, Exception("connection lost"))

    monkeypatch.setattr(activity, "session_scope", failing)
    await _poll(client, tokens)
    assert await _rows(client, UserActivityBucket.family) == []
    await _poll(client, tokens)
    assert await _rows(client, UserActivityBucket.family) == [("apple",)]


async def test_daily_counts_are_kept_before_the_buckets_go(db_session, prepared_engine) -> None:
    ann, ben = User(student_id="b1"), User(student_id="b2")
    db_session.add_all([ann, ben])
    await db_session.flush()
    today = datetime.now(UTC).astimezone(SCHOOL_TZ).date()
    cutoff = datetime.combine(today - timedelta(days=365), time(), SCHOOL_TZ)
    gone_day = (cutoff - timedelta(days=1)).date()
    gone = cutoff - timedelta(hours=1)
    db_session.add_all(
        UserActivityBucket(bucket=bucket, family=family, user_id=user.id)
        for bucket, family, user in [
            (gone, "apple", ann),
            (gone - timedelta(hours=2), "apple", ann),
            (gone, "android", ann),
            (gone, "android", ben),
            (cutoff, "apple", ben),
        ]
    )
    # Written by a night whose purge stopped early.
    db_session.add(ActiveUsersDay(day=gone_day - timedelta(days=1), family="all", users=9))
    # Ten minutes apart on one UTC date, on either side of Taipei's midnight.
    midnight = datetime.combine(gone_day, time(), SCHOOL_TZ)
    db_session.add_all(
        UserActivityBucket(bucket=bucket, family="apple", user_id=user.id)
        for bucket, user in [
            (gone - timedelta(days=1), ann),
            (midnight - timedelta(minutes=5), ben),
            (midnight + timedelta(minutes=5), ben),
        ]
    )
    await db_session.commit()

    await prune_device_history(build_session_factory(prepared_engine), Settings())

    async with build_session_factory(prepared_engine)() as session:
        days = sorted(
            tuple(r)
            for r in await session.execute(
                select(ActiveUsersDay.day, ActiveUsersDay.family, ActiveUsersDay.users)
            )
        )
        kept = (await session.execute(select(UserActivityBucket.bucket))).scalars().all()
    earlier = gone_day - timedelta(days=1)
    assert days == [
        (earlier, "all", 9),
        (earlier, "apple", 2),
        (gone_day, "all", 2),
        (gone_day, "android", 2),
        (gone_day, "apple", 2),
    ]
    assert kept == [cutoff]


async def test_a_failed_daily_count_keeps_the_buckets_and_prunes_the_rest(
    db_session, prepared_engine, monkeypatch
) -> None:
    user = User(student_id="b1")
    db_session.add(user)
    await db_session.flush()
    settings = Settings()
    today = datetime.now(UTC).astimezone(SCHOOL_TZ).date()
    old = datetime.combine(
        today - timedelta(days=settings.user_activity_retention_days + 1), time(), SCHOOL_TZ
    )
    db_session.add_all([
        UserActivityBucket(bucket=old, family="apple", user_id=user.id),
        VersionReportingDay(
            day=today - timedelta(days=settings.version_report_retention_days + 1),
            endpoint="e", family="apple", present=1,
        ),
    ])
    await db_session.commit()
    monkeypatch.setattr(
        retention, "_COUNT_ACTIVE_USERS", text("SELECT :tz, :before FROM no_such_table")
    )

    await run_purge(build_session_factory(prepared_engine), settings, "device_history_retention", prune_device_history)

    async with build_session_factory(prepared_engine)() as session:
        buckets = (await session.execute(select(UserActivityBucket.bucket))).scalars().all()
        reports = (await session.execute(select(VersionReportingDay.day))).scalars().all()
        outcome = await session.scalar(select(RetentionRun.outcome))
    assert (buckets, reports, outcome) == ([old], [], "partial")
