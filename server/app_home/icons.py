"""The icons each app version ships, as its devices report them at register
(`app_icons`), which the portal's Default icon list chooses among."""

from __future__ import annotations

import re
from datetime import datetime, timedelta

import structlog
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from server.app_home.models import AppVersionIcons
from server.auth.models.enums import APP_FAMILIES

logger = structlog.get_logger(__name__)

# How stale `last_seen_at` may grow before a report refreshes it.
SEEN_REFRESH = timedelta(days=1)
# The apps that switch icons (docs/portal/MOCK-SPEC.md 3.5); a Watch or a Mac
# sharing the phone's version would report another list for it.
ICON_PLATFORMS = frozenset({"ios", "ipados", "android"})
# A release number with an optional flavor, as both apps send it.
_VERSION = re.compile(r"\d{1,4}(\.\d{1,4}){0,3}(-[a-z]{1,16})?")
# Versions a family keeps, the most recently seen; a client that loops register
# with made-up versions cannot grow the table past it.
FAMILY_VERSIONS_MAX = 100
# Namespace ("TDIC") of the per-family lock a new version's row is counted and
# added under, in the two-int4 key form of server/auth/service.py's sign-in lock.
_NEW_VERSION_LOCK = 0x54444943


async def report_icons(
    session: AsyncSession, platform: str, app_version: str | None, icons: list[str], now: datetime
) -> None:
    family = APP_FAMILIES.get(platform)
    version = app_version or ""
    if platform not in ICON_PLATFORMS or family is None or not _VERSION.fullmatch(version):
        return
    key = (AppVersionIcons.family == family, AppVersionIcons.app_version == version)
    stored = (await session.execute(select(AppVersionIcons.icons, AppVersionIcons.last_seen_at).where(*key))).first()
    # Every launch registers; an upsert locks the version's one row even when
    # nothing changes, so a report like the stored one only reads.
    if stored is not None and stored.icons == icons and stored.last_seen_at > now - SEEN_REFRESH:
        return
    if stored is not None:
        # Only an insert under the family lock may add a row, so a version retired
        # since the read stays retired until its next report.
        await session.execute(update(AppVersionIcons).where(*key).values(icons=icons, last_seen_at=now))
        return
    await session.execute(select(func.pg_advisory_xact_lock(_NEW_VERSION_LOCK, func.hashtext(family))))
    newest = (
        select(AppVersionIcons.app_version)
        .where(AppVersionIcons.family == family)
        .order_by(AppVersionIcons.last_seen_at.desc(), AppVersionIcons.app_version.desc())
        .limit(FAMILY_VERSIONS_MAX - 1)
    )
    retired = await session.execute(
        delete(AppVersionIcons).where(
            AppVersionIcons.family == family, AppVersionIcons.app_version.not_in(newest)
        )
    )
    if retired.rowcount:
        logger.info("app_home.icon_versions_retired", family=family, count=retired.rowcount)
    insert = pg_insert(AppVersionIcons).values(
        family=family, app_version=version, icons=icons, first_seen_at=now, last_seen_at=now
    )
    await session.execute(
        insert.on_conflict_do_update(
            index_elements=[AppVersionIcons.family, AppVersionIcons.app_version],
            set_={"icons": insert.excluded.icons, "last_seen_at": now},
        )
    )
