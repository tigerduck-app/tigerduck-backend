"""The icons each app version ships, as its devices report them at register
(`app_icons`), which the portal's Default icon list chooses among."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from server.app_home.models import AppVersionIcons
from server.auth.models.enums import APP_FAMILIES

# How stale `last_seen_at` may grow before a report refreshes it.
SEEN_REFRESH = timedelta(days=1)


async def report_icons(
    session: AsyncSession, platform: str, app_version: str | None, icons: list[str], now: datetime
) -> None:
    family = APP_FAMILIES.get(platform)
    version = (app_version or "").strip()
    if family is None or not version:
        return
    key = (AppVersionIcons.family == family, AppVersionIcons.app_version == version)
    stored = (await session.execute(select(AppVersionIcons.icons, AppVersionIcons.last_seen_at).where(*key))).first()
    # Every launch registers; an upsert locks the version's one row even when
    # nothing changes, so a report like the stored one only reads.
    if stored is not None and stored.icons == icons and stored.last_seen_at > now - SEEN_REFRESH:
        return
    insert = pg_insert(AppVersionIcons).values(
        family=family, app_version=version, icons=icons, first_seen_at=now, last_seen_at=now
    )
    await session.execute(
        insert.on_conflict_do_update(
            index_elements=[AppVersionIcons.family, AppVersionIcons.app_version],
            set_={"icons": insert.excluded.icons, "last_seen_at": now},
        )
    )
