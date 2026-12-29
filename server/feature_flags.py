"""Rollout flags, each on for a share of the students. An operator sets them
on the portal's Feature flags page, one `system_settings` row each; a flag
with no row has its default here."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from server.state_cache import cached
from server.system_settings import SystemSetting

PREFIX = "feature_flag."


@dataclass(frozen=True)
class Rollout:
    enabled: bool
    percent: int


OFF = Rollout(enabled=False, percent=0)
DEFAULTS = {
    "moodle_prefetch": Rollout(enabled=True, percent=100),
    "moodle_reports": Rollout(enabled=False, percent=100),
    "moodle_usage": Rollout(enabled=False, percent=100),
}


def _parse(value: object) -> Rollout:
    match value:
        case {"enabled": bool(enabled), "percent": int(percent)} if (
            not isinstance(percent, bool) and 0 <= percent <= 100
        ):
            return Rollout(enabled, percent)
    return OFF


async def _read(session: AsyncSession) -> dict[str, Rollout]:
    rows = await session.scalars(
        select(SystemSetting).where(SystemSetting.key.in_([PREFIX + key for key in DEFAULTS]))
    )
    return DEFAULTS | {row.key.removeprefix(PREFIX): _parse(row.value) for row in rows}


def in_rollout(key: str, rollout: Rollout, user_id: uuid.UUID) -> bool:
    """Hashed with the key, so each flag's share is a different set of
    students, and one student's answer stays the same while the share does."""
    bucket = int.from_bytes(hashlib.sha256(f"{key}{user_id}".encode()).digest()) % 100
    return rollout.enabled and bucket < rollout.percent


async def flags_of(session: AsyncSession, state: object, user_id: uuid.UUID) -> dict[str, bool]:
    rollouts = await cached(state, "feature_flags", lambda: _read(session))
    return {key: in_rollout(key, rollout, user_id) for key, rollout in rollouts.items()}
