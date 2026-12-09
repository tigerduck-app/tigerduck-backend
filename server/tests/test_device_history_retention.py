"""Pruning the device history: active days, retired devices and push tokens
that are no longer active, each a year after it ended."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from server import db
from server.academic_calendar.terms import SCHOOL_TZ
from server.auth.models import (
    DeviceActiveDay,
    DevicePushToken,
    PushDelivery,
    PushJob,
    User,
    UserDevice,
    VersionReportingDay,
)
from server.auth.retention import prune_device_history
from server.config import Settings
from server.db import build_session_factory

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime.now(UTC)
GONE, KEPT = NOW - timedelta(days=366), NOW - timedelta(days=364)


async def _devices(session, *labels: str, deleted_at: dict | None = None) -> dict[str, UserDevice]:
    user = User(student_id="b1")
    session.add(user)
    await session.flush()
    devices = {
        label: UserDevice(
            user_id=user.id,
            client_device_id=label,
            platform="ios",
            deleted_at=(deleted_at or {}).get(label),
        )
        for label in labels
    }
    session.add_all(devices.values())
    await session.flush()
    return devices


def _token(
    device: UserDevice, name: str, *, status: str, updated_at: datetime,
    expires_at: datetime | None = None,
) -> DevicePushToken:
    return DevicePushToken(
        device_id=device.id,
        provider="apns",
        token_kind="standard",
        token_hash=name,
        token_value=name,
        status=status,
        updated_at=updated_at,
        expires_at=expires_at,
    )


async def test_active_days_go_a_year_after_their_day(db_session, prepared_engine) -> None:
    phone = (await _devices(db_session, "phone"))["phone"]
    today = NOW.astimezone(SCHOOL_TZ).date()
    db_session.add_all(
        DeviceActiveDay(device_id=phone.id, day=today - timedelta(days=age), first_at=NOW,
                        last_at=NOW)
        for age in (366, 365, 0)
    )
    await db_session.commit()

    await prune_device_history(build_session_factory(prepared_engine), Settings())

    days = (await db_session.execute(select(DeviceActiveDay.day))).scalars().all()
    assert sorted(days) == [today - timedelta(days=365), today]


async def test_version_reports_go_a_year_after_their_day(db_session, prepared_engine) -> None:
    today = NOW.astimezone(SCHOOL_TZ).date()
    db_session.add_all(
        VersionReportingDay(day=today - timedelta(days=age), endpoint="auth/login", family="apple")
        for age in (366, 365, 0)
    )
    await db_session.commit()

    await prune_device_history(build_session_factory(prepared_engine), Settings())

    days = (await db_session.execute(select(VersionReportingDay.day))).scalars().all()
    assert sorted(days) == [today - timedelta(days=365), today]


async def test_tokens_no_longer_active_or_long_expired_go_after_their_retention(
    db_session, prepared_engine
) -> None:
    phone = (await _devices(db_session, "phone"))["phone"]
    gone, kept = NOW - timedelta(days=31), NOW - timedelta(days=29)
    tokens = [
        _token(phone, "invalidated long ago", status="invalidated", updated_at=gone),
        _token(phone, "invalidated lately", status="invalidated", updated_at=kept),
        _token(phone, "expired long ago", status="expired", updated_at=gone),
        _token(phone, "active, untouched", status="active", updated_at=gone),
        _token(phone, "active, expired long ago", status="active", updated_at=kept, expires_at=gone),
        _token(phone, "active, expired lately", status="active", updated_at=gone, expires_at=kept),
    ]
    db_session.add_all(tokens)
    await db_session.flush()
    job = PushJob(user_id=phone.user_id, dedupe_key="k", channel="system", scenario="s",
                  fire_at=GONE, payload={}, status="sent")
    db_session.add(job)
    await db_session.flush()
    db_session.add(
        PushDelivery(push_job_id=job.id, user_id=phone.user_id, device_id=phone.id,
                     push_token_id=tokens[0].id, provider="apns", token_kind="standard",
                     token_hash="invalidated long ago", status="sent")
    )
    await db_session.commit()

    await prune_device_history(build_session_factory(prepared_engine), Settings())

    left = (await db_session.execute(select(DevicePushToken.token_hash))).scalars().all()
    assert sorted(left) == ["active, expired lately", "active, untouched", "invalidated lately"]
    delivery = await db_session.scalar(
        select(PushDelivery).execution_options(populate_existing=True)
    )
    assert (delivery.token_hash, delivery.push_token_id) == ("invalidated long ago", None)


async def test_retired_devices_go_a_year_after_retirement(db_session, prepared_engine) -> None:
    devices = await _devices(
        db_session, "retired long ago", "retired lately", "in use",
        deleted_at={"retired long ago": GONE, "retired lately": KEPT},
    )
    gone = devices["retired long ago"]
    db_session.add_all(
        [
            DeviceActiveDay(device_id=gone.id, day=KEPT.date(), first_at=KEPT, last_at=KEPT),
            _token(gone, "its token", status="active", updated_at=KEPT),
        ]
    )
    await db_session.commit()

    deleted = await prune_device_history(build_session_factory(prepared_engine), Settings())

    assert deleted == 1
    left = (await db_session.execute(select(UserDevice.client_device_id))).scalars().all()
    assert sorted(left) == ["in use", "retired lately"]
    assert await db_session.scalar(select(DeviceActiveDay.device_id)) is None
    assert await db_session.scalar(select(DevicePushToken.id)) is None


async def test_a_purge_over_a_key_of_two_columns_goes_a_batch_at_a_time(
    db_session, prepared_engine, monkeypatch
) -> None:
    monkeypatch.setattr(db, "PRUNE_BATCH_ROWS", 2)
    devices = await _devices(db_session, "a", "b", "c")
    db_session.add_all(
        DeviceActiveDay(device_id=device.id, day=at.date(), first_at=at, last_at=at)
        for device in devices.values()
        for at in (GONE, GONE - timedelta(days=1), KEPT)
    )
    await db_session.commit()
    batches = []

    async def record(session, rows) -> None:
        batches.append(len(rows))

    deleted = await db.delete_in_batches(
        build_session_factory(prepared_engine),
        DeviceActiveDay,
        DeviceActiveDay.day < (NOW - timedelta(days=365)).date(),
        then=record,
    )

    assert deleted == (6, False)
    assert batches == [2, 2, 2]
    left = (await db_session.execute(select(DeviceActiveDay.day))).scalars().all()
    assert left == [KEPT.date()] * 3


# Each foreign key to these tables whose column leads no index the key's
# lookup can use: one that is not partial, or partial on the column being set.
_UNINDEXED_KEYS = text(
    """
    SELECT c.conrelid::regclass::text || '.' || a.attname
    FROM pg_constraint AS c
    JOIN pg_attribute AS a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
    WHERE c.contype = 'f' AND c.confrelid::regclass::text = ANY(:tables)
      AND NOT EXISTS (
          SELECT 1 FROM pg_index AS i
          WHERE i.indrelid = c.conrelid AND i.indkey[0] = c.conkey[1]
            AND (i.indpred IS NULL
                 OR pg_get_expr(i.indpred, i.indrelid) = format('(%I IS NOT NULL)', a.attname))
      )
    ORDER BY 1
    """
)


# Read once when a deregister deletes its user, from tables of a few rows per
# user or course.
_READ_ONCE_PER_USER = {
    "auth_sessions.user_id",
    "course_announcement_courses.holder_user_id",
    "device_registrations.linked_user_id",
    "user_bulletin_subscriptions.user_id",
    "user_settings_documents.user_id",
}


async def test_deleting_a_user_device_or_token_finds_what_refers_to_it_by_index(
    db_session,
) -> None:
    """A deleted row's foreign keys look up the rows that refer to it, once
    per row, and the history purge deletes devices and tokens by the
    thousand; without an index each lookup reads the whole table, a year of
    history for many."""
    unindexed = set(
        await db_session.scalars(
            _UNINDEXED_KEYS, {"tables": ["users", "user_devices", "device_push_tokens"]}
        )
    )
    assert unindexed == _READ_ONCE_PER_USER
