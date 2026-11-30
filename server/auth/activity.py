"""What the backend sees of the apps, kept per Taipei day: the days each
device was active with its app version, build and channel
(`device_active_days`), and how often the apps leave the version out
(`version_reporting_days`). Both are pruned in server/auth/retention.py."""

from __future__ import annotations

import uuid
from datetime import datetime

import structlog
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
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from server.academic_calendar.terms import SCHOOL_TZ
from server.auth.models import DeviceActiveDay, UserDevice, VersionReportingDay
from server.auth.models.enums import APP_FAMILIES

logger = structlog.get_logger(__name__)

#: The version suffix of the Android app's F-Droid builds ("4.1.0-fdroid").
FDROID_SUFFIX = "-fdroid"


#: The device's app version, a blank one read as unknown.
APP_VERSION = func.nullif(func.btrim(UserDevice.app_version), "")


def app_channel() -> ColumnElement[str]:
    """Where a device's app came from, from its `user_devices` row: its
    family (APP_FAMILIES), with Android split into `android_play` and
    `android_fdroid` by the version, or `android` while the version is
    unknown."""
    family = case(APP_FAMILIES, value=UserDevice.platform, else_="other")
    return case(
        (family != "android", family),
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
