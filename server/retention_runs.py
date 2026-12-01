"""What each nightly purge deleted (`retention_runs`), which the portal's
Backup page lists beside the purge's window (docs/portal/MOCK-SPEC.md 2.13).
Rows are kept a year."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone

import structlog
from sqlalchemy import BigInteger, DateTime, Index, Integer, Text, delete, func, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column

from server.config import Settings
from server.db import Base, session_scope

logger = structlog.get_logger(__name__)

RUN_RETENTION = timedelta(days=365)

Purge = Callable[[async_sessionmaker[AsyncSession], Settings], Awaitable[int]]


class RetentionRun(Base):
    __tablename__ = "retention_runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # The purge's scheduler job id, such as `push_job_retention`.
    rule_key: Mapped[str] = mapped_column(Text)
    ran_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    deleted: Mapped[int] = mapped_column(Integer)
    keep_days: Mapped[int | None] = mapped_column(Integer)

    __table_args__ = (Index("idx_retention_runs_rule", "rule_key", text("ran_at DESC")),)


async def run_recorded(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    rule_key: str,
    purge: Purge,
    keep_days: int | None,
) -> int:
    """Runs `purge` and records what it deleted; a record that fails is
    logged, since the purge it describes has already committed."""
    deleted = await purge(session_factory, settings)
    try:
        async with session_scope(session_factory) as session:
            session.add(RetentionRun(rule_key=rule_key, deleted=deleted or 0, keep_days=keep_days))
            await session.execute(
                delete(RetentionRun).where(RetentionRun.ran_at < datetime.now(timezone.utc) - RUN_RETENTION)
            )
    except Exception:
        logger.exception("retention.record_failed", rule_key=rule_key)
    return deleted
