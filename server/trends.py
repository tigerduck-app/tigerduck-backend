"""The daily trends the portal's Push and Sync pages chart
(docs/portal/MOCK-SPEC.md 2.3; R11, R12, R24): push outcomes and sync run
outcomes per Taipei day, counted each night from the raw tables before they
are pruned, and the school servers' daily success from 15-minute counts of
the requests the backend sends them. The daily rows are kept forever, the
15-minute ones 90 days."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import Date, DateTime, Double, Integer, Text, delete, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column

from server.config import Settings
from server.db import Base, session_scope

logger = structlog.get_logger(__name__)

TAIPEI = ZoneInfo("Asia/Taipei")

SchoolTarget = Literal["moodle", "courses", "bulletins"]
SCHOOL_TARGETS: tuple[SchoolTarget, ...] = ("moodle", "courses", "bulletins")
SCHOOL_BUCKET = timedelta(minutes=15)
SCHOOL_RETENTION = timedelta(days=90)
# Days counted again each night: a push or sync settles after its day ends.
RECOUNT_DAYS = 3
# The raw push and sync rows' window, which the first count reaches back to.
BACKFILL_DAYS = 365


class DailyTrend(Base):
    __tablename__ = "daily_trends"

    metric: Mapped[str] = mapped_column(Text, primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[float] = mapped_column(Double)


class SchoolCheck(Base):
    """Requests to one school server in a 15-minute bucket."""

    __tablename__ = "school_checks_15m"

    bucket: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    target: Mapped[str] = mapped_column(Text, primary_key=True)
    ok: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    failed: Mapped[int] = mapped_column(Integer, server_default=text("0"))


_school: Counter[tuple[datetime, str, bool]] = Counter()


def count_school(target: SchoolTarget, ok: bool, now: datetime | None = None) -> None:
    """Counts one request to a school server: `ok` when it answered, even
    with a refusal of this account or item."""
    at = now or datetime.now(timezone.utc)
    bucket = at - timedelta(minutes=at.minute % 15, seconds=at.second, microseconds=at.microsecond)
    _school[(bucket, target, ok)] += 1


async def flush_school_counts(session_factory: async_sessionmaker[AsyncSession], settings: Settings) -> None:
    """Adds the counts taken since the last flush to their buckets; counts
    that fail to write are put back for the next one."""
    taken = dict(_school)
    _school.clear()
    if not taken:
        return
    rows: dict[tuple[datetime, str], dict] = {}
    for (bucket, target, ok), n in taken.items():
        row = rows.setdefault((bucket, target), {"bucket": bucket, "target": target, "ok": 0, "failed": 0})
        row["ok" if ok else "failed"] += n
    try:
        async with session_scope(session_factory) as session:
            stmt = insert(SchoolCheck).values(list(rows.values()))
            await session.execute(
                stmt.on_conflict_do_update(
                    index_elements=["bucket", "target"],
                    set_={"ok": SchoolCheck.ok + stmt.excluded.ok, "failed": SchoolCheck.failed + stmt.excluded.failed},
                )
            )
    except Exception:
        _school.update(taken)
        raise


_TAIPEI_DAY = "(({col}) AT TIME ZONE 'Asia/Taipei')::date"

_PUSH_SQL = f"""
SELECT day, key, count(*) AS value FROM (
    SELECT {_TAIPEI_DAY.format(col="COALESCE(pd.sent_at, pd.updated_at)")} AS day,
           CASE pd.status WHEN 'sent' THEN 'accepted' ELSE pd.status END AS key
    FROM push_deliveries pd
    WHERE pd.status IN ('sent', 'failed', 'skipped') AND pd.updated_at >= :start
    UNION ALL
    SELECT {_TAIPEI_DAY.format(col="j.updated_at")},
           CASE WHEN j.status = 'cancelled' THEN 'cancelled'
                WHEN j.last_error = 'all_tokens_skipped' THEN 'skipped' ELSE 'failed' END
    FROM push_jobs j
    WHERE j.updated_at >= :start AND (j.status = 'cancelled'
       OR (j.status = 'failed' AND NOT EXISTS (
            SELECT 1 FROM push_deliveries pd WHERE pd.push_job_id = j.id AND pd.status IN ('sent', 'failed'))))
    UNION ALL
    SELECT {_TAIPEI_DAY.format(col="COALESCE(sent_at, updated_at)")},
           CASE status WHEN 'sent' THEN 'accepted' ELSE 'failed' END
    FROM bulletin_dispatches WHERE status IN ('sent', 'failed') AND updated_at >= :start
) o
WHERE day BETWEEN :first AND :last
GROUP BY day, key
"""

_SYNC_SQL = f"""
SELECT {_TAIPEI_DAY.format(col="finished_at")} AS day,
       CASE WHEN status = 'succeeded' AND error IS NULL THEN 'ok'
            WHEN status = 'succeeded' THEN 'partial'
            WHEN error = 'credential_invalid' THEN 'sign_in'
            ELSE 'failed' END AS key,
       count(*) AS value
FROM sync_runs
WHERE status IN ('succeeded', 'failed') AND finished_at >= :start
  AND {_TAIPEI_DAY.format(col="finished_at")} BETWEEN :first AND :last
GROUP BY 1, 2
"""

_SCHOOL_SQL = f"""
SELECT {_TAIPEI_DAY.format(col="bucket")} AS day, target AS key,
       round(100.0 * sum(ok) / nullif(sum(ok) + sum(failed), 0), 1) AS value
FROM school_checks_15m
WHERE bucket >= :start AND {_TAIPEI_DAY.format(col="bucket")} BETWEEN :first AND :last
GROUP BY 1, 2
HAVING sum(ok) + sum(failed) > 0
"""

METRICS = {"push": _PUSH_SQL, "sync": _SYNC_SQL, "school": _SCHOOL_SQL}




async def count_daily_trends(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings, now: datetime | None = None
) -> int:
    """Counts each metric's last finished days again, from its last counted
    day (or a year back, the raw rows' window) to yesterday, and prunes the
    15-minute school counts past 90 days. Returns the rows written."""
    at = now or datetime.now(timezone.utc)
    last = at.astimezone(TAIPEI).date() - timedelta(days=1)
    written = 0
    async with session_scope(session_factory) as session:
        for metric, sql in METRICS.items():
            counted = await session.scalar(select(func.max(DailyTrend.day)).where(DailyTrend.metric == metric))
            first = (counted - timedelta(days=RECOUNT_DAYS - 1)) if counted else last - timedelta(days=BACKFILL_DAYS)
            start = datetime.combine(first, time(), TAIPEI)
            rows = (await session.execute(text(sql), {"first": first, "last": last, "start": start})).all()
            await session.execute(
                delete(DailyTrend).where(DailyTrend.metric == metric, DailyTrend.day.between(first, last))
            )
            if rows:
                await session.execute(
                    insert(DailyTrend).values(
                        [{"metric": metric, "day": r.day, "key": r.key, "value": float(r.value)} for r in rows]
                    )
                )
            written += len(rows)
        await session.execute(delete(SchoolCheck).where(SchoolCheck.bucket < at - SCHOOL_RETENTION))
    logger.info("trends.counted", rows=written, last=last.isoformat())
    return written
