"""What each nightly purge deleted (`retention_runs`), which the portal's
Backup page lists beside the purge's window (docs/portal/MOCK-SPEC.md 2.13).
Rows are kept a year."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone

import structlog
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    Text,
    delete,
    func,
    text,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column

from server.config import Settings
from server.db import Base, among, session_scope, stopped_tables

logger = structlog.get_logger(__name__)

RUN_RETENTION = timedelta(days=365)
# `partial`: a table's delete gave up, and the next night's run goes on.
OUTCOMES = ("done", "partial", "failed")

Purge = Callable[[async_sessionmaker[AsyncSession], Settings], Awaitable[int]]


class RetentionRun(Base):
    __tablename__ = "retention_runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # The purge's scheduler job id, such as `push_job_retention`.
    rule_key: Mapped[str] = mapped_column(Text)
    ran_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    deleted: Mapped[int] = mapped_column(Integer)
    keep_days: Mapped[int | None] = mapped_column(Integer)
    outcome: Mapped[str] = mapped_column(Text, server_default="done")

    __table_args__ = (
        CheckConstraint(among("outcome", OUTCOMES), name="chk_retention_runs_outcome"),
        Index("idx_retention_runs_rule", "rule_key", text("ran_at DESC")),
    )


async def run_recorded(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    rule_key: str,
    purge: Purge,
    keep_days: int | None,
) -> int:
    """Runs `purge` and records what it deleted and how it ended; a purge that
    raises is recorded and raises. A record that fails is logged, since what
    the purge deleted has already committed."""
    stopped: list[str] = []
    token = stopped_tables.set(stopped)
    try:
        deleted = await purge(session_factory, settings)
    except Exception:
        await _record(session_factory, rule_key, 0, keep_days, "failed")
        raise
    finally:
        stopped_tables.reset(token)
    outcome = "partial" if stopped else "done"
    await _record(session_factory, rule_key, deleted or 0, keep_days, outcome)
    return deleted


async def _record(
    session_factory: async_sessionmaker[AsyncSession],
    rule_key: str,
    deleted: int,
    keep_days: int | None,
    outcome: str,
) -> None:
    try:
        async with session_scope(session_factory) as session:
            session.add(
                RetentionRun(
                    rule_key=rule_key, deleted=deleted, keep_days=keep_days, outcome=outcome
                )
            )
            await session.execute(
                delete(RetentionRun).where(RetentionRun.ran_at < datetime.now(timezone.utc) - RUN_RETENTION)
            )
    except Exception:
        logger.exception("retention.record_failed", rule_key=rule_key)
