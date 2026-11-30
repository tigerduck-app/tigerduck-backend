"""Prune terminal push_jobs `push_job_retention_days` after they were
created, and their cascade-deleted push_deliveries."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from server.auth.models import PUSH_JOB_FINISHED_WHERE, PushJob
from server.config import Settings
from server.db import delete_in_batches

logger = structlog.get_logger(__name__)


async def prune_terminal_push_jobs(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(
        days=settings.push_job_retention_days
    )
    deleted, stopped_early = await delete_in_batches(
        session_factory,
        PushJob,
        PUSH_JOB_FINISHED_WHERE,
        PushJob.created_at < cutoff,
    )
    logger.info(
        "push_jobs.retention.done",
        deleted=deleted,
        stopped_early=stopped_early,
        cutoff=cutoff.isoformat(),
        retention_days=settings.push_job_retention_days,
    )
    return deleted
