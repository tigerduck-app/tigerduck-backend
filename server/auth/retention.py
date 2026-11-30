"""Prune auth_sessions rows `auth_session_retention_days` past their expiry,
and the device history: active days, app version reports, retired devices
and push tokens that are no longer active.

A session row matters to the refresh path until its token expires: before
then, the token presented again may be rotated again or must be refused as a
reuse (`_handle_revoked_reuse` in server/auth/service.py); after it, every
answer is a 401. The session reauth scan (server/push/session_reauth.py)
reads a device's newest session for longer. The days a device was active are
in `device_active_days`, written as the activity happens
(server/auth/activity.py).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import exists, func, or_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from server.academic_calendar.terms import SCHOOL_TZ
from server.auth.models import (
    AuthSession,
    DeviceActiveDay,
    DevicePushToken,
    PushTokenStatus,
    SessionRevokedReason,
    UserDevice,
    VersionReportingDay,
)
from server.config import Settings
from server.db import delete_in_batches
from server.push.session_reauth import GIVE_UP_AFTER

logger = structlog.get_logger(__name__)


async def prune_expired_sessions(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> int:
    now = datetime.now(UTC)
    cutoff = now - timedelta(days=settings.auth_session_retention_days)
    newer = aliased(AuthSession)
    superseded = SessionRevokedReason.superseded.value
    deleted, stopped_early = await delete_in_batches(
        session_factory,
        AuthSession,
        AuthSession.expires_at < cutoff,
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
    )
    return deleted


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
    purges = (
        (DeviceActiveDay, [DeviceActiveDay.day < days]),
        (VersionReportingDay, [VersionReportingDay.day < reports]),
        (
            DevicePushToken,
            [
                DevicePushToken.status != PushTokenStatus.active.value,
                DevicePushToken.updated_at < tokens,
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
        push_token_retention_days=settings.push_token_retention_days,
        retired_device_retention_days=settings.retired_device_retention_days,
    )
    return sum(counts.values())
