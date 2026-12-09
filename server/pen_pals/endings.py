"""The endings a restore from a backup repeats.

The pairing's trigger queues each ending in `pen_pal_endings`; the portal
copies the queue into the account deletion log (`portal/app/restore.py`) and
ends the logged pairings again after a restore. The backend ends them again
as it starts, for a restore made without the portal.
"""

from __future__ import annotations

import json
import uuid

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from server.config import Settings
from server.db import in_array, lift_timeouts
from server.pen_pals import pairings
from server.pen_pals.models import PenPalPairing

logger = structlog.get_logger(__name__)

#: The key of a line of the account deletion log that names an ended pairing.
LINE_KEY = "pen_pal_pairing"


def ended_pairing(line: str) -> uuid.UUID | None:
    """The pairing a line of the account deletion log ends, if it ends one."""
    try:
        return uuid.UUID(str(json.loads(line)[LINE_KEY]))
    except (ValueError, TypeError, KeyError):
        return None


async def replay_pen_pal_endings(session_factory: async_sessionmaker[AsyncSession], settings: Settings) -> int:
    """Ends each logged pairing the database holds again; returns how many.
    A pairing the two made later has an id of its own and stays."""
    try:
        lines = settings.account_deletions_log.read_text(errors="replace").splitlines()
    except (FileNotFoundError, NotADirectoryError):
        return 0
    logged = {pairing for line in lines if (pairing := ended_pairing(line)) is not None}
    if not logged:
        return 0
    ended = 0
    async with session_factory() as session, session.begin():
        await lift_timeouts(session)
        present = (await session.scalars(select(PenPalPairing.id).where(in_array(PenPalPairing.id, logged)))).all()
        for pairing_id in present:
            ended += await pairings.end(session, pairing_id)
    if ended:
        logger.info("pen_pal_endings.replayed", pairings=ended)
    return ended
