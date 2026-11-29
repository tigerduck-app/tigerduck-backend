"""Prune auth_sessions rows `auth_session_retention_days` past their expiry.

A row matters to the refresh path until its token expires: before then, the
token presented again may be rotated again or must be refused as a reuse
(`_handle_revoked_reuse` in server/auth/service.py); after it, every answer is
a 401. Each device's first and last session of a day stay on in
`device_active_days`, which the Userbase dashboard reads for older days.

TigerDuck Web's pairings go a day after they expire (`prune_web_pairings`).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import Row, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from server.auth.models import AuthSession, DeviceActiveDay, WebPairing
from server.config import Settings
from server.db import (
    INSERT_CHUNK_ROWS,
    PRUNE_BATCH_ROWS,
    delete_in_batches,
    lift_timeouts,
    session_scope,
)

logger = structlog.get_logger(__name__)


async def prune_expired_sessions(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> int:
    cutoff = datetime.now(UTC) - timedelta(days=settings.auth_session_retention_days)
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
        returning=[AuthSession.device_id, AuthSession.created_at],
        then=_keep_active_days,
        # Deleting a device, as a sign-in switching its account does, waits on
        # its sessions, and `_keep_active_days` needs the device. A web
        # session's approving device too: deleting it deletes the session.
        lock_devices=(AuthSession.device_id, AuthSession.approved_by_device_id),
    )
    logger.info(
        "auth.sessions.retention.done",
        deleted=deleted,
        stopped_early=stopped_early,
        cutoff=cutoff.isoformat(),
        retention_days=settings.auth_session_retention_days,
    )
    return deleted


async def _keep_active_days(session: AsyncSession, rows: Sequence[Row[Any]]) -> None:
    days: dict[tuple[uuid.UUID, date], tuple[datetime, datetime]] = {}
    for row in rows:
        if row.device_id is None:
            continue
        key = (row.device_id, row.created_at.astimezone(UTC).date())
        first, last = days.get(key, (row.created_at, row.created_at))
        days[key] = (min(first, row.created_at), max(last, row.created_at))
    # In key order, so two purges upserting the same days lock them in one order.
    values = [
        {"device_id": device_id, "day": day, "first_at": first, "last_at": last}
        for (device_id, day), (first, last) in sorted(days.items())
    ]
    for start in range(0, len(values), INSERT_CHUNK_ROWS):
        stmt = insert(DeviceActiveDay).values(values[start : start + INSERT_CHUNK_ROWS])
        await session.execute(
            stmt.on_conflict_do_update(
                index_elements=[DeviceActiveDay.device_id, DeviceActiveDay.day],
                set_={
                    "first_at": func.least(DeviceActiveDay.first_at, stmt.excluded.first_at),
                    "last_at": func.greatest(DeviceActiveDay.last_at, stmt.excluded.last_at),
                },
            )
        )


# A pairing's rows are kept this long past its expiry, for the logs' sake.
WEB_PAIRING_RETENTION = timedelta(days=1)


async def prune_web_pairings(
    session_factory: async_sessionmaker[AsyncSession], *, now: datetime | None = None
) -> int:
    """Delete the web pairings that expired over a day ago, oldest first,
    `PRUNE_BATCH_ROWS` per transaction and each without the statement
    timeout: anyone may create pairings, and a day of them in one statement
    could run past the timeout every night while the table only grew. A
    pairing locks nothing else, so no batch takes an account lock."""
    cutoff = (now or datetime.now(UTC)) - WEB_PAIRING_RETENTION
    gone = WebPairing.expires_at < cutoff
    deleted = 0
    while True:
        async with session_scope(session_factory) as session:
            await lift_timeouts(session)
            batch = (
                select(WebPairing.id)
                .where(gone)
                .order_by(WebPairing.expires_at)
                .limit(PRUNE_BATCH_ROWS)
            )
            rows = len(
                (
                    await session.execute(
                        delete(WebPairing)
                        .where(WebPairing.id.in_(batch.scalar_subquery()), gone)
                        .returning(WebPairing.id)
                    )
                ).all()
            )
        deleted += rows
        if rows < PRUNE_BATCH_ROWS:
            break
    logger.info("web.pairings.retention.done", deleted=deleted, cutoff=cutoff.isoformat())
    return deleted
