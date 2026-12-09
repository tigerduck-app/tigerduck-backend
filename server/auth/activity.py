"""What the backend sees of the apps, kept per Taipei day: the days each
device was active with its app version, build and channel
(`device_active_days`), and how often the apps leave the version out
(`version_reporting_days`); and per 5 minutes, the accounts with a signed-in
request (`user_activity_5m`). All are pruned in server/auth/retention.py."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from collections.abc import Mapping
from typing import Any

import structlog
from fastapi import BackgroundTasks
from sqlalchemy import (
    ColumnElement,
    Date,
    DateTime,
    case,
    func,
    literal,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import Insert, insert
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from server.academic_calendar.terms import SCHOOL_TZ
from server.auth.models import (
    DeviceActiveDay,
    UserActivityBucket,
    UserDevice,
    VersionReportingDay,
)
from server.auth.models.enums import APP_FAMILIES
from server.db import session_scope

logger = structlog.get_logger(__name__)

#: The version suffix of the Android app's F-Droid builds ("4.1.0-fdroid").
FDROID_SUFFIX = "-fdroid"


#: The device's app version, a blank one read as unknown.
APP_VERSION = func.nullif(func.btrim(UserDevice.app_version), "")

#: The device's app family (APP_FAMILIES), or `other`.
APP_FAMILY = case(APP_FAMILIES, value=UserDevice.platform, else_="other")


#: The apps send `background` here with a request made while the student is
#: not using the app (a background refresh, a widget, a push extension). A
#: request without the header comes from a release older than it.
APP_STATE_HEADER = "TigerDuck-App-State"


def sent_in_background(headers: Mapping[str, str]) -> bool:
    return headers.get(APP_STATE_HEADER, "").strip().lower() == "background"


def app_channel() -> ColumnElement[str]:
    """Where a device's app came from, from its `user_devices` row: its
    family (APP_FAMILIES), with Android split into `android_play` and
    `android_fdroid` by the version, or `android` while the version is
    unknown."""
    return case(
        (APP_FAMILY != "android", APP_FAMILY),
        (APP_VERSION.endswith(FDROID_SUFFIX), "android_fdroid"),
        (APP_VERSION.is_not(None), "android_play"),
        else_="android",
    )


async def device_seen(
    session: AsyncSession, user_id: uuid.UUID, device_id: uuid.UUID, at: datetime
) -> None:
    """Mark the user's device seen at `at`: its `last_seen_at`, then its
    active day. A device row gone meanwhile records nothing."""
    seen = await session.execute(
        update(UserDevice)
        .where(UserDevice.id == device_id, UserDevice.user_id == user_id)
        .values(last_seen_at=at)
    )
    if seen.rowcount:
        await record_active_day(session, device_id, at)


async def record_active_day(
    session: AsyncSession, device_id: uuid.UUID | None, at: datetime
) -> None:
    """Widen the device's Taipei day `at` falls on to include `at`, and take
    the app version, build and channel the device row holds once it holds a
    version.

    Called where the device is seen: a sign-in, a refresh, a sync. After the
    transaction has locked the device row, by writing it or a row that
    references it, so the write waits for nothing a device delete holds.
    """
    if device_id is None:
        return
    stmt = insert(DeviceActiveDay).from_select(
        ["device_id", "day", "first_at", "last_at", "app_version", "app_build", "channel"],
        select(
            UserDevice.id,
            literal(at.astimezone(SCHOOL_TZ).date(), Date()),
            literal(at, DateTime(timezone=True)),
            literal(at, DateTime(timezone=True)),
            APP_VERSION,
            UserDevice.app_build,
            app_channel(),
        ).where(UserDevice.id == device_id),
    )
    reported = stmt.excluded.app_version.is_not(None)
    await _write_stats(
        session,
        stmt.on_conflict_do_update(
            index_elements=[DeviceActiveDay.device_id, DeviceActiveDay.day],
            set_={
                "first_at": func.least(DeviceActiveDay.first_at, stmt.excluded.first_at),
                "last_at": func.greatest(DeviceActiveDay.last_at, stmt.excluded.last_at),
                **{
                    column: case(
                        (reported, getattr(stmt.excluded, column)),
                        else_=getattr(DeviceActiveDay, column),
                    )
                    for column in ("app_version", "app_build", "channel")
                },
            },
        ),
    )


async def count_version_report(
    session: AsyncSession,
    endpoint: str,
    platform: str,
    app_version: str | None,
    at: datetime,
) -> None:
    """Count one request to `endpoint` by whether it sent the app version.

    The last write of its transaction: every request to the endpoint
    updates the same row, which stays locked until the commit.
    """
    column = (
        "missing" if app_version is None else "blank" if not app_version.strip() else "present"
    )
    stmt = insert(VersionReportingDay).values(
        day=at.astimezone(SCHOOL_TZ).date(),
        endpoint=endpoint,
        family=APP_FAMILIES.get(platform, "other"),
        **{column: 1},
    )
    await _write_stats(
        session,
        stmt.on_conflict_do_update(
            index_elements=[
                VersionReportingDay.day,
                VersionReportingDay.endpoint,
                VersionReportingDay.family,
            ],
            set_={column: getattr(VersionReportingDay, column) + 1},
        ),
    )


#: A `user_activity_5m` bucket's width.
ACTIVITY_BUCKET_SECONDS = 300


def activity_bucket(at: datetime) -> datetime:
    """The start of the `user_activity_5m` bucket `at` falls in."""
    seconds = int(at.timestamp())
    return datetime.fromtimestamp(seconds - seconds % ACTIVITY_BUCKET_SECONDS, UTC)


@dataclass
class _RecordedActivity:
    """The (account, device) pairs this worker has written a row for in the
    current bucket, or is writing, so a pair costs one write per bucket."""

    bucket: datetime | None = None
    pairs: set[tuple[uuid.UUID, uuid.UUID | None]] = field(default_factory=set)

    def claim(self, bucket: datetime, pair: tuple[uuid.UUID, uuid.UUID | None]) -> bool:
        if self.bucket is not None and bucket < self.bucket:
            # A response that outlived its bucket: written, and not remembered.
            return True
        if bucket != self.bucket:
            self.bucket, self.pairs = bucket, set()
        if pair in self.pairs:
            return False
        self.pairs.add(pair)
        return True

    def release(self, bucket: datetime, pair: tuple[uuid.UUID, uuid.UUID | None]) -> None:
        if bucket == self.bucket:
            self.pairs.discard(pair)


_RECORDED = _RecordedActivity()


def note_signed_in_request(
    background_tasks: BackgroundTasks,
    app_state: Any,
    user_id: uuid.UUID,
    device_id: uuid.UUID | None,
    at: datetime,
) -> None:
    """Record the account active in `at`'s bucket once the response is out,
    in a transaction of its own: the request's may be rolled back, and an
    insert racing another worker's would wait for it to commit. A request
    whose handler fails sends no response and runs no task, so the pair is
    claimed only by the task."""
    background_tasks.add_task(
        _record_activity, app_state, activity_bucket(at), user_id, device_id
    )


async def _record_activity(
    app_state: Any, bucket: datetime, user_id: uuid.UUID, device_id: uuid.UUID | None
) -> None:
    if not _RECORDED.claim(bucket, (user_id, device_id)):
        return
    family = select(APP_FAMILY).where(UserDevice.id == device_id).scalar_subquery()
    stmt = (
        insert(UserActivityBucket)
        .values(bucket=bucket, family=func.coalesce(family, "other"), user_id=user_id)
        .on_conflict_do_nothing()
    )
    try:
        async with session_scope(app_state.session_factory) as session:
            await session.execute(stmt)
    except SQLAlchemyError as exc:
        _RECORDED.release(bucket, (user_id, device_id))
        logger.warning(
            "auth.activity.write_failed",
            table=UserActivityBucket.__tablename__,
            error=type(exc).__name__,
        )


async def _write_stats(session: AsyncSession, stmt: Insert) -> None:
    """Run `stmt` in a savepoint, so that its failure leaves the request it
    counts to go on."""
    await session.flush()
    try:
        async with session.begin_nested():
            await session.execute(stmt)
    except DBAPIError as exc:
        logger.warning(
            "auth.activity.write_failed",
            table=stmt.table.name,
            sqlstate=getattr(exc.orig, "sqlstate", None),
        )
