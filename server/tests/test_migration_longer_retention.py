"""Migration 985325bf4826: user_devices takes the app build,
device_active_days moves to Taipei days with the app version, build and
channel and takes the days of the sessions still kept,
version_reporting_days is created, course_announcements takes the route
cleared, and the history tables kept a year and the device keys get their
indexes."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "985325bf4826"
BEFORE = "c4e1a7b9d2f6"
INDEXES = [
    "idx_change_log_device",
    "idx_push_jobs_key_held",
    "idx_push_jobs_reminder_due",
    "idx_push_jobs_sync_trigger",
    "idx_push_jobs_user_pending",
    "idx_push_deliveries_device",
    "idx_push_deliveries_finished",
    "idx_push_deliveries_token",
    "idx_push_jobs_device",
    "idx_push_jobs_finished",
    "idx_sync_log_entries_ts",
    "idx_push_jobs_user",
    "idx_push_deliveries_user",
    "idx_user_courses_updated_by_device_id",
    "idx_user_course_tombstones_deleted_by_device_id",
    "idx_user_course_overrides_custom_name_device_id",
    "idx_user_course_overrides_color_hex_device_id",
    "idx_user_course_overrides_ignore_assignments_device_id",
    "idx_user_course_skipped_dates_created_by_device_id",
    "idx_user_course_skipped_dates_deleted_by_device_id",
    "idx_user_assignment_overrides_local_status_device_id",
    "idx_user_assignment_overrides_note_device_id",
    "idx_user_settings_documents_created_by_device_id",
    "idx_user_settings_documents_updated_by_device_id",
    "idx_user_bulletin_subscriptions_device_id",
    "idx_user_bulletin_subscriptions_created_by_device_id",
    "idx_user_bulletin_subscriptions_updated_by_device_id",
    "idx_user_bulletin_states_read_device_id",
    "idx_user_bulletin_states_starred_device_id",
    "idx_user_bulletin_states_hidden_device_id",
]
_VALID = "SELECT relname FROM pg_index JOIN pg_class ON oid = indexrelid WHERE indisvalid"
_TIMES = "SELECT day, first_at, last_at FROM device_active_days ORDER BY day"
_DAYS = (
    "SELECT day, first_at, last_at, app_version, app_build, channel"
    " FROM device_active_days ORDER BY day"
)
_BUILD = (
    "SELECT count(*) FROM information_schema.columns"
    " WHERE table_name = 'user_devices' AND column_name = 'app_build'"
)
_REPORTS = "SELECT to_regclass('version_reporting_days') IS NOT NULL"
_CLEARED = (
    "INSERT INTO course_announcements (id, term_code, moodle_course_id, subject, posted_at,"
    " modified_at, group_id, has_attachment, route)"
    " VALUES ('1-1', '1141', 7001, '', now(), now(), -1, false, 'cleared')"
)
_CLEARED_LEFT = "SELECT count(*) FROM course_announcements WHERE route = 'cleared'"
# 08:00 on 2 November in Taipei.
DAY = datetime(2026, 11, 2, tzinfo=UTC)
NOV_2, NOV_3 = DAY.date(), (DAY + timedelta(days=1)).date()


async def test_upgrade_keeps_the_days_of_the_sessions_and_survives_a_rerun(
    migration_db_url: str,
) -> None:
    _alembic(migration_db_url, "upgrade", BEFORE)
    engine = create_async_engine(migration_db_url)
    user, phone = uuid.uuid4(), uuid.uuid4()
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO users (id, student_id) VALUES (:u, 'b1')"), {"u": user}
            )
            await conn.execute(
                text(
                    "INSERT INTO user_devices (id, user_id, client_device_id, platform)"
                    " VALUES (:d, :u, 'iphone-1', 'ios')"
                ),
                {"d": phone, "u": user},
            )
            for hours in (1, 9, 23, 25):
                at = DAY + timedelta(hours=hours)
                await conn.execute(
                    text(
                        "INSERT INTO auth_sessions"
                        " (user_id, device_id, refresh_token_hash, created_at, expires_at)"
                        " VALUES (:u, :d, :h, :at, :expires)"
                    ),
                    {"u": user, "d": phone, "h": str(hours), "at": at,
                     "expires": at + timedelta(days=90)},
                )
            # A UTC day kept at a session prune before, which spans two Taipei days.
            await conn.execute(
                text("INSERT INTO device_active_days VALUES (:d, :day, :first, :last)"),
                {"d": phone, "day": NOV_2, "first": DAY, "last": DAY + timedelta(hours=20)},
            )

        _alembic(migration_db_url, "upgrade", REVISION)
        times = [
            (NOV_2, DAY, DAY + timedelta(hours=9)),
            (NOV_3, DAY + timedelta(hours=20), DAY + timedelta(hours=25)),
        ]
        async with engine.begin() as conn:
            assert [tuple(row) for row in await conn.execute(text(_TIMES))] == times
            assert await conn.scalar(text(_REPORTS))
            assert await conn.scalar(text(_BUILD)) == 1
            valid = set((await conn.scalars(text(_VALID))).all())
            assert valid >= set(INDEXES)
            await conn.execute(text(_CLEARED))
            await conn.execute(
                text(
                    "UPDATE device_active_days SET app_version = '4.1.0-fdroid',"
                    " app_build = '31', channel = 'android_fdroid' WHERE day = :d"
                ),
                {"d": NOV_3},
            )
            # An earlier time on 3 November with another version, build and
            # channel, each greater as text than the latest's but one.
            await conn.execute(
                text(
                    "UPDATE device_active_days SET last_at = :at, app_version = '4.1.0',"
                    " app_build = '40', channel = 'android_play' WHERE day = :d"
                ),
                {"d": NOV_2, "at": DAY + timedelta(hours=21)},
            )
        expected = [
            (*times[0], "4.1.0", "40", "android_play"),
            (*times[1], "4.1.0-fdroid", "31", "android_fdroid"),
        ]

        # A rollback that only stamps back runs it again over the same rows.
        _alembic(migration_db_url, "stamp", BEFORE)
        _alembic(migration_db_url, "upgrade", REVISION)
        async with engine.connect() as conn:
            assert [tuple(row) for row in await conn.execute(text(_DAYS))] == expected

        _alembic(migration_db_url, "downgrade", BEFORE)
        async with engine.connect() as conn:
            assert not set((await conn.scalars(text(_VALID))).all()) & set(INDEXES)
            assert not await conn.scalar(text(_REPORTS))
            assert await conn.scalar(text(_BUILD)) == 0
            assert [tuple(row) for row in await conn.execute(text(_TIMES))] == times
            # The cleared version stays, which the release before never reads.
            assert await conn.scalar(text(_CLEARED_LEFT)) == 1
    finally:
        await engine.dispose()
