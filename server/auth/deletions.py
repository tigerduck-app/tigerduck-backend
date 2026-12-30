"""Deletes again, as the backend starts, every account the portal deleted.

A restored dump taken before a deletion holds the account again. The portal
records each deletion outside the database (`reconcile_deletions` in
portal/app/restore.py); users ids are random, so one never names a later account.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import structlog
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from server.auth.models import User
from server.auth.service import lock_accounts
from server.config import Settings
from server.db import in_array, lift_timeouts
from server.pen_pals.endings import ended_pairing
from server.pen_pals.pairings import lock_students

logger = structlog.get_logger(__name__)


def logged_deletions(path: Path) -> set[uuid.UUID]:
    try:
        lines = path.read_text().splitlines()
    except FileNotFoundError:
        return set()
    deleted = set()
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        if ended_pairing(line) is not None:
            continue
        try:
            deleted.add(uuid.UUID(json.loads(line)["user_id"]))
        except (ValueError, TypeError, KeyError):
            # Cut off, which the portal writes again, or edited by hand.
            logger.error("account_deletions.bad_line", path=str(path), line=number)
    return deleted


async def replay_account_deletions(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> int:
    """Deletes each logged account still present, one per transaction without
    the statement timeout; returns how many. Raises, so the backend does not
    start, when the log's volume is missing outside development or an account
    fails to delete: it would sign in again. The others are deleted first."""
    path = settings.account_deletions_log
    if not path.parent.is_dir():
        if settings.env != "development":
            raise RuntimeError(f"{path.parent} is not mounted")
        logger.warning("account_deletions.log_missing", path=str(path))
        return 0
    logged = logged_deletions(path)
    if not logged:
        return 0
    async with session_factory() as session:
        present = (
            await session.execute(select(User.id).where(in_array(User.id, logged)))
        ).scalars().all()
    deleted = 0
    failed = 0
    for user_id in present:
        try:
            async with session_factory() as session, session.begin():
                await lift_timeouts(session)
                await lock_accounts(session, user_id)
                await lock_students(session, user_id)
                await session.execute(delete(User).where(User.id == user_id))
        except Exception:
            logger.exception("account_deletions.replay_failed", user_id=str(user_id))
            failed += 1
            continue
        deleted += 1
    if deleted:
        logger.info("account_deletions.replayed", accounts=deleted)
    if failed:
        raise RuntimeError(f"{failed} logged account deletions failed")
    return deleted
