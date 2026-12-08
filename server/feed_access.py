"""Which feeds need a session (tigerduck-app docs/decisions/0033).

`feeds_require_session`, a `system_settings` row an operator sets
(MIGRATE.md), turns enforcement on: the course change and bulletin GETs then
answer 401 without a session, and a push that carries a bulletin goes only
to a device that has one. Off, a request without `Authorization` is served
as before, for the apps released before they sent one. The routes' check is
`feed_session` (`server/auth/dependencies.py`)."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from server.state_cache import cached
from server.system_settings import SystemSetting

KEY = "feeds_require_session"


async def read_feeds_require_session(session: AsyncSession) -> bool:
    """The stored setting, for a job that runs outside a request. On only as
    `{"on": true}`; any other value leaves the feeds as they were."""
    row = await session.get(SystemSetting, KEY)
    return row is not None and isinstance(row.value, dict) and row.value.get("on") is True


async def feeds_require_session(session: AsyncSession, state: object) -> bool:
    """The setting, through the workers' cache (`server/state_cache.py`)."""
    return await cached(state, KEY, lambda: read_feeds_require_session(session))
