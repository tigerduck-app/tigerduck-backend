"""Deletes again, as the backend starts, every account the portal deleted.

A restored dump taken before a deletion holds the account again. The portal
records each deletion outside the database (`record_deletion` in
portal/app/restore.py); users ids are random, so one never names a later account.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import structlog
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from server.auth.models import User
from server.auth.service import lock_accounts
from server.config import Settings
from server.db import in_array

logger = structlog.get_logger(__name__)


def logged_deletions(path: Path) -> set[uuid.UUID]:
    try:
        lines = path.read_text().splitlines()
    except FileNotFoundError:
        return set()
    deleted = set()
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            # A blank line, or one the portal died writing before its commit.
            continue
        try:
            deleted.add(uuid.UUID(entry["user_id"]))
        except (TypeError, KeyError, ValueError):
            raise RuntimeError(f"{path}: a line names no user id: {line[:80]}") from None
    return deleted


async def replay_account_deletions(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> int:
    """Returns how many accounts it deleted. Raises, so the backend does not
    start, when the log's volume is missing outside development."""
    path = settings.account_deletions_log
    if not path.parent.is_dir():
        if settings.env != "development":
            raise RuntimeError(f"{path.parent} is not mounted")
        logger.warning("account_deletions.log_missing", path=str(path))
        return 0
    user_ids = logged_deletions(path)
    if not user_ids:
        return 0
    async with session_factory() as session, session.begin():
        await lock_accounts(session, *user_ids)
        result = await session.execute(delete(User).where(in_array(User.id, user_ids)))
    if result.rowcount:
        logger.info("account_deletions.replayed", accounts=result.rowcount)
    return result.rowcount
