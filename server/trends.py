"""The daily trends the portal's Push and Sync pages chart
(docs/portal/MOCK-SPEC.md 2.3; R11, R12, R24): push outcomes and sync run
outcomes per Taipei day, counted each night from the raw tables before they
are pruned, and the school servers' daily success from 15-minute counts of
the requests the backend sends them. The daily rows are kept forever, the
15-minute ones 90 days."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal

import httpx
import structlog
from sqlalchemy import Date, DateTime, Double, Integer, Text, delete, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column

from server.academic_calendar.terms import SCHOOL_TZ as TAIPEI
from server.config import Settings
from server.db import Base, delete_in_batches, lift_timeouts, session_scope

logger = structlog.get_logger(__name__)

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


# (bucket, target, "sent" or "answered") since the last flush.
_school: Counter[tuple[datetime, str, str]] = Counter()


def _bucket(at: datetime) -> datetime:
    return at - timedelta(minutes=at.minute % 15, seconds=at.second, microseconds=at.microsecond)


def school_hooks(target: SchoolTarget, hooks: Mapping[str, list] | None = None) -> dict[str, list]:
    """`hooks` and two more that count each request a client sends to a
    school server: sent, then answered unless 429 or 5xx, since a refusal of
    one account or item is the server answering. One never answered failed.
    Last among the request hooks, so a request an earlier one stops was
    never sent. httpx runs response hooks before the body is read, so the
    answered hook reads it: a body that times out is not answered."""

    async def sent(request: httpx.Request) -> None:
        bucket = _bucket(datetime.now(timezone.utc))
        request.extensions["school_bucket"] = bucket
        _school[(bucket, target, "sent")] += 1

    async def answered(response: httpx.Response) -> None:
        bucket = response.request.extensions.get("school_bucket")
        if bucket is not None and response.status_code != 429 and response.status_code < 500:
            await response.aread()
            _school[(bucket, target, "answered")] += 1

    hooks = hooks or {}
    return {
        **hooks,
        "request": [*hooks.get("request", []), sent],
        "response": [*hooks.get("response", []), answered],
    }


async def flush_school_counts(session_factory: async_sessionmaker[AsyncSession], settings: Settings) -> None:
    """Adds the counts taken since the last flush to their buckets; counts
    that fail to write are put back for the next one."""
    taken = dict(_school)
    _school.clear()
    if not taken:
        return
    rows: dict[tuple[datetime, str], dict] = {}
    for (bucket, target, kind), n in taken.items():
        row = rows.setdefault((bucket, target), {"bucket": bucket, "target": target, "ok": 0, "failed": 0})
        # A request answered after a flush that took it as sent evens out there.
        if kind == "sent":
            row["failed"] += n
        else:
            row["ok"] += n
            row["failed"] -= n
    try:
        async with session_scope(session_factory) as session:
            stmt = insert(SchoolCheck).values(list(rows.values()))
            await session.execute(
                stmt.on_conflict_do_update(
                    index_elements=["bucket", "target"],
                    set_={"ok": SchoolCheck.ok + stmt.excluded.ok, "failed": SchoolCheck.failed + stmt.excluded.failed},
                )
            )
    except BaseException:
        # A cancelled write, as at shutdown, rolls back too.
        _school.update(taken)
        raise


_TAIPEI_DAY = "(({col}) AT TIME ZONE 'Asia/Taipei')::date"

_PUSH_SQL = f"""
SELECT day, key, count(*) AS value FROM (
    SELECT {_TAIPEI_DAY.format(col="COALESCE(pd.sent_at, pd.updated_at)")} AS day,
           CASE pd.status WHEN 'sent' THEN 'accepted' ELSE pd.status END AS key
    FROM push_deliveries pd
    WHERE pd.status IN ('sent', 'failed') AND pd.updated_at >= :start
    UNION ALL
    SELECT {_TAIPEI_DAY.format(col="j.updated_at")},
           CASE WHEN j.status = 'cancelled' THEN 'cancelled'
                WHEN j.last_error IN ('all_tokens_skipped', 'no_active_tokens') THEN 'skipped'
                ELSE 'failed' END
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
       CASE WHEN status = 'succeeded' THEN 'ok'
            -- server/syncjobs/executor.py writes `credential_invalid:<reason>`.
            WHEN error LIKE 'credential\\_invalid%' THEN 'sign_in'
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
# A row under this metric, keyed by a metric's name, holds the last day that
# metric was counted through, so the portal never shows a day not yet counted.
COUNTED = "counted"


async def count_daily_trends(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings, now: datetime | None = None
) -> int:
    """Counts each metric's days after the day it was last counted through,
    and its last `RECOUNT_DAYS` finished days again, to yesterday; the first
    night reaches a year back, the raw rows' window. A metric not counted for
    longer keeps its saved days, whose raw rows may be gone. One metric that
    fails leaves the others counted and is raised after them. Returns the
    rows written."""
    at = now or datetime.now(timezone.utc)
    last = at.astimezone(TAIPEI).date() - timedelta(days=1)
    written = 0
    failed: Exception | None = None
    for metric, sql in METRICS.items():
        try:
            written += await _count_metric(session_factory, metric, sql, last)
        except Exception as exc:
            logger.exception("trends.metric_failed", metric=metric)
            failed = failed or exc
    logger.info("trends.counted", rows=written, last=last.isoformat())
    if failed is not None:
        raise failed
    return written


async def _count_metric(
    session_factory: async_sessionmaker[AsyncSession], metric: str, sql: str, last: date
) -> int:
    async with session_scope(session_factory) as session:
        # The first night reads a year of raw rows.
        await lift_timeouts(session)
        counted = await session.scalar(
            select(DailyTrend.day).where(DailyTrend.metric == COUNTED, DailyTrend.key == metric)
        )
        first = (
            min(counted + timedelta(days=1), last - timedelta(days=RECOUNT_DAYS - 1))
            if counted
            else last - timedelta(days=BACKFILL_DAYS)
        )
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
        await session.execute(
            delete(DailyTrend).where(DailyTrend.metric == COUNTED, DailyTrend.key == metric)
        )
        session.add(DailyTrend(metric=COUNTED, day=last, key=metric, value=len(rows)))
    return len(rows)


async def prune_school_checks(session_factory: async_sessionmaker[AsyncSession], settings: Settings) -> int:
    """The 15-minute school counts past `SCHOOL_RETENTION`."""
    deleted, stopped = await delete_in_batches(
        session_factory, SchoolCheck, SchoolCheck.bucket < datetime.now(timezone.utc) - SCHOOL_RETENTION
    )
    logger.info("school_checks.retention.done", deleted=deleted, stopped_early=stopped)
    return deleted
