"""Prune terminal push_jobs `push_job_retention_days` after they were
created, and their cascade-deleted push_deliveries; before that, let a
finished job's dedupe key go `DEDUPE_KEY_HOLD` after its last update."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import structlog
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from server.auth.models import (
    PUSH_JOB_FINISHED_WHERE,
    PUSH_JOB_KEY_HELD_WHERE,
    RELEASED_KEY_MARK,
    PushJob,
)
from server.config import Settings
from server.db import PRUNE_BATCH_ROWS, delete_in_batches, lift_timeouts, session_scope

logger = structlog.get_logger(__name__)

#: How long a sent job keeps its `(user_id, dedupe_key)` in
#: `ux_push_jobs_dedupe_active` after its last update. Past it the job keeps
#: its row under a key of its own, and the same key can be filed again: a
#: reauth prompt for a credential that failed again, for one.
DEDUPE_KEY_HOLD = timedelta(days=7)

# The longest key that still fits push_jobs.dedupe_key (256) with the mark
# and a bigint id after it.
_KEPT_KEY_LENGTH = 256 - len(RELEASED_KEY_MARK) - 20


async def prune_terminal_push_jobs(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> int:
    released = await release_held_keys(session_factory)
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
        released=released,
        deleted=deleted,
        stopped_early=stopped_early,
        cutoff=cutoff.isoformat(),
        retention_days=settings.push_job_retention_days,
    )
    return deleted


async def release_held_keys(session_factory: async_sessionmaker[AsyncSession]) -> int:
    """Move every sent job past `DEDUPE_KEY_HOLD` to a key of its own, as
    `routes/live_activities_v3.py` does for a finished end job. A batch per
    transaction; a job another transaction holds waits for the next night."""
    held_until = datetime.now(timezone.utc) - DEDUPE_KEY_HOLD
    released = 0
    while True:
        batch = (
            select(PushJob.id)
            .where(PUSH_JOB_KEY_HELD_WHERE, PushJob.updated_at < held_until)
            .limit(PRUNE_BATCH_ROWS)
            .with_for_update(skip_locked=True)
        )
        async with session_scope(session_factory) as session:
            await lift_timeouts(session)
            result = await session.execute(
                update(PushJob)
                .where(PushJob.id.in_(batch.scalar_subquery()))
                .values(
                    dedupe_key=func.concat(
                        func.left(PushJob.dedupe_key, _KEPT_KEY_LENGTH),
                        RELEASED_KEY_MARK,
                        PushJob.id,
                    ),
                    # Not a change to the job: the portal and the exporter
                    # read updated_at as when it settled.
                    updated_at=PushJob.updated_at,
                )
                .execution_options(synchronize_session=False)
            )
        released += result.rowcount
        if result.rowcount < PRUNE_BATCH_ROWS:
            return released
