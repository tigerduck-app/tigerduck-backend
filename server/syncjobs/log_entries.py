"""Lightweight sync event logger — writes to sync_log_entries."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


async def log_sync(
    session: AsyncSession,
    *,
    user_id: Any,
    source: str,
    message: str,
    level: str = "INFO",
    detail: dict | None = None,
    device_id: Any | None = None,
) -> None:
    try:
        from sqlalchemy import text

        async with session.begin_nested():
            await session.execute(
                text(
                    "INSERT INTO sync_log_entries (user_id, device_id, ts, level, source, message, detail) "
                    "VALUES (:uid, :did, :ts, :lvl, :src, :msg, :det)"
                ),
                {
                    "uid": user_id,
                    "did": device_id,
                    "ts": datetime.now(UTC),
                    "lvl": level,
                    "src": source,
                    "msg": message,
                    "det": json.dumps(detail) if detail else None,
                },
            )
    except Exception:
        logger.debug("sync log write failed", exc_info=True)
