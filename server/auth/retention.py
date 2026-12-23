"""Prune auth_sessions rows `auth_session_retention_days` past their expiry,
replaced ones sooner, and the device history: active days, app version
reports, the accounts active per 5 minutes, retired devices and push tokens
that are no longer active.

A session row matters to the refresh path until its token expires: before
then, the token presented again may be rotated again or must be refused as a
reuse (`_handle_revoked_reuse` in server/auth/service.py); after it, every
answer is a 401. A replaced session whose replacement the client has used
is never rotated again, so it goes `auth_replaced_session_retention_days`
after it was replaced; its token sent after that is refused as unknown, not
as a reuse. The session reauth scan (server/push/session_reauth.py)
reads a device's newest session for longer. The days a device was active are
in `device_active_days`, written as the activity happens
(server/auth/activity.py).
"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta

import structlog
from sqlalchemy import and_, exists, func, or_, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from server.academic_calendar.terms import SCHOOL_TZ
from server.auth.models import (
    CRASH_RETENTION_DAYS,
    RECORD_RETENTION_DAYS,
    CrashReport,
    AuthAttempt,
    AuthSession,
    DeviceSwitchChange,
    DeviceSyncApply,
    PushAttempt,
    DeviceActiveDay,
    DevicePushToken,
    PushTokenStatus,
    SessionRevokedReason,
    UserActivityBucket,
    UserDevice,
    VersionReportingDay,
)
from server.auth.service import REPLACED_REASONS
from server.config import Settings
from server.course_evaluations.models import REPORT_RETENTION_DAYS, CourseEvaluationReport
from server.db import delete_in_batches, lift_timeouts, note_stopped, session_scope
from server.push.session_reauth import GIVE_UP_AFTER

logger = structlog.get_logger(__name__)


async def prune_expired_sessions(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> int:
    now = datetime.now(UTC)
    cutoff = now - timedelta(days=settings.auth_session_retention_days)
    newer = aliased(AuthSession)
    successor = aliased(AuthSession)
    superseded = SessionRevokedReason.superseded.value
    replaced_cutoff = now - timedelta(days=settings.auth_replaced_session_retention_days)
    # Its successor used, revoked or gone: `_may_rotate_again` is false for good.
    replaced_for_good = and_(
        AuthSession.revoked_reason.in_(REPLACED_REASONS),
        AuthSession.revoked_at < replaced_cutoff,
        ~exists().where(
            successor.id == AuthSession.replaced_by_session_id,
            successor.revoked_at.is_(None),
            successor.first_used_at.is_(None),
        ),
    )
    deleted, stopped_early = await delete_in_batches(
        session_factory,
        AuthSession,
        or_(AuthSession.expires_at < cutoff, replaced_for_good),
        # A reuse marked on it is what the portal and the reuse metric read.
        or_(AuthSession.reuse_detected_at.is_(None), AuthSession.reuse_detected_at < replaced_cutoff),
        # A live row pointing at another is in a ring of unused rivals
        # (`_rotate_again`); cut out, a rival used later would not revoke the rest.
        or_(
            AuthSession.revoked_at.is_not(None),
            AuthSession.replaced_by_session_id.is_(None),
        ),
        # A device's newest session is what `sessionless_devices` reads, until
        # GIVE_UP_AFTER past its end.
        or_(
            func.coalesce(AuthSession.revoked_at, AuthSession.expires_at)
            < now - GIVE_UP_AFTER,
            AuthSession.device_id.is_(None),
            AuthSession.revoked_reason == superseded,
            exists().where(
                newer.device_id == AuthSession.device_id,
                newer.id > AuthSession.id,
                newer.revoked_reason.is_distinct_from(superseded),
            ),
        ),
    )
    logger.info(
        "auth.sessions.retention.done",
        deleted=deleted,
        stopped_early=stopped_early,
        cutoff=cutoff.isoformat(),
        retention_days=settings.auth_session_retention_days,
        replaced_retention_days=settings.auth_replaced_session_retention_days,
    )
    return deleted


# The distinct accounts of each Taipei day before :before, per family and over
# all of them; a day written by an earlier night whose purge stopped early
# keeps its full count.
_COUNT_ACTIVE_USERS = text("""
INSERT INTO active_users_daily (day, family, users)
SELECT day, coalesce(family, 'all'), count(DISTINCT user_id)
FROM (
    SELECT (bucket AT TIME ZONE :tz)::date AS day, family, user_id
    FROM user_activity_5m WHERE bucket < :before
) AS a
GROUP BY GROUPING SETS ((day, family), (day))
ON CONFLICT (day, family) DO NOTHING
""")


async def prune_device_history(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> int:
    now = datetime.now(UTC)
    today = now.astimezone(SCHOOL_TZ).date()
    days = today - timedelta(days=settings.device_active_day_retention_days)
    reports = today - timedelta(days=settings.version_report_retention_days)
    tokens = now - timedelta(days=settings.push_token_retention_days)
    devices = now - timedelta(days=settings.retired_device_retention_days)
    activity = datetime.combine(
        today - timedelta(days=settings.user_activity_retention_days), time(), SCHOOL_TZ
    )
    # The buckets go only once their days are counted; the rest goes regardless.
    activity_purge = [(UserActivityBucket, [UserActivityBucket.bucket < activity])]
    try:
        async with session_scope(session_factory) as session:
            await lift_timeouts(session)
            await session.execute(
                _COUNT_ACTIVE_USERS, {"tz": SCHOOL_TZ.key, "before": activity}
            )
    except SQLAlchemyError:
        logger.exception("auth.devices.retention.active_users_failed")
        note_stopped(UserActivityBucket.__tablename__)
        activity_purge = []
    purges = (
        (DeviceActiveDay, [DeviceActiveDay.day < days]),
        (VersionReportingDay, [VersionReportingDay.day < reports]),
        *activity_purge,
        (
            DevicePushToken,
            [
                or_(
                    and_(
                        DevicePushToken.status != PushTokenStatus.active.value,
                        DevicePushToken.updated_at < tokens,
                    ),
                    # A Live Activity's update token, which nothing invalidates
                    # when the activity ends by itself.
                    DevicePushToken.expires_at < tokens,
                )
            ],
        ),
        (UserDevice, [UserDevice.deleted_at < devices]),
    )
    counts: dict[str, int] = {}
    # One stopped by deadlocks leaves its rest to the next night, not the others'.
    stopped_early: list[str] = []
    for model, where in purges:
        counts[model.__tablename__], stopped = await delete_in_batches(
            session_factory, model, *where
        )
        if stopped:
            stopped_early.append(model.__tablename__)
    logger.info(
        "auth.devices.retention.done",
        **counts,
        stopped_early=stopped_early,
        active_day_retention_days=settings.device_active_day_retention_days,
        version_report_retention_days=settings.version_report_retention_days,
        user_activity_retention_days=settings.user_activity_retention_days,
        push_token_retention_days=settings.push_token_retention_days,
        retired_device_retention_days=settings.retired_device_retention_days,
    )
    return sum(counts.values())


async def prune_timeline_records(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> int:
    """The Student page's records past `RECORD_RETENTION_DAYS`."""
    now = datetime.now(UTC)
    counts: dict[str, int] = {}
    stopped_early: list[str] = []
    for model in (AuthAttempt, PushAttempt, DeviceSwitchChange, DeviceSyncApply):
        table = model.__tablename__
        cutoff = now - timedelta(days=RECORD_RETENTION_DAYS[table])
        counts[table], stopped = await delete_in_batches(session_factory, model, model.at < cutoff)
        if stopped:
            stopped_early.append(table)
    logger.info("auth.records.retention.done", **counts, stopped_early=stopped_early)
    return sum(counts.values())


async def prune_crash_reports(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> int:
    """Crash reports past `CRASH_RETENTION_DAYS`, and course evaluation
    reports past `REPORT_RETENTION_DAYS`."""
    now = datetime.now(UTC)
    crashes, crashes_stopped = await delete_in_batches(
        session_factory, CrashReport, CrashReport.occurred_at < now - timedelta(days=CRASH_RETENTION_DAYS)
    )
    pages, pages_stopped = await delete_in_batches(
        session_factory,
        CourseEvaluationReport,
        CourseEvaluationReport.received_at < now - timedelta(days=REPORT_RETENTION_DAYS),
    )
    logger.info(
        "crash_reports.retention.done",
        deleted=crashes,
        evaluation_reports_deleted=pages,
        stopped_early=crashes_stopped or pages_stopped,
    )
    return crashes + pages
