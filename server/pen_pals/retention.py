"""The nightly purge of what pen pals leave behind."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import and_, exists, or_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from server.auth.models import User
from server.config import Settings
from server.db import delete_in_batches
from server.pen_pals.models import (
    PenPalCode,
    PenPalLink,
    PenPalReceived,
    PenPalReport,
    PenPalRequestPush,
    PenPalSent,
    PenPalSuspension,
)

logger = structlog.get_logger(__name__)

#: One-time codes and requests go this long after they expired, and the
#: request pushes the limits count.
RETENTION_DAYS = 1
#: A reset link answers those who asked with it as long as a request stands.
RESET_LINK_DAYS = 30
#: A report, and a suspension once it is lifted or its account is gone.
MODERATION_DAYS = 365


async def prune_pen_pals(session_factory: async_sessionmaker[AsyncSession], settings: Settings) -> int:
    now = datetime.now(UTC)
    expired, reset, moderated = (
        now - timedelta(days=days) for days in (RETENTION_DAYS, RESET_LINK_DAYS, MODERATION_DAYS)
    )
    without_account = and_(
        PenPalSuspension.account_deleted_at < moderated,
        ~exists().where(User.student_id == PenPalSuspension.student_id),
    )
    total = 0
    for model, where in (
        (PenPalCode, PenPalCode.expires_at < expired),
        (PenPalSent, PenPalSent.expires_at < expired),
        (PenPalReceived, PenPalReceived.expires_at < expired),
        (PenPalRequestPush, PenPalRequestPush.at < expired),
        (PenPalLink, PenPalLink.reset_at < reset),
        (PenPalReport, PenPalReport.created_at < moderated),
        (PenPalSuspension, or_(PenPalSuspension.lifted_at < moderated, without_account)),
    ):
        deleted, stopped = await delete_in_batches(session_factory, model, where)
        logger.info("pen_pals.retention.done", table=model.__tablename__, deleted=deleted, stopped_early=stopped)
        total += deleted
    return total
