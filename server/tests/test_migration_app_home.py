"""The migration that adds the Home settings, run by Alembic on a database of
its own the way a deploy runs it."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "e4b8c1d6a9f2"
BEFORE = "c7d2e9a4f1b3"
TABLES = ("home_greetings", "home_settings", "app_version_icons")


async def test_a_rerun_keeps_the_settings_and_the_downgrade_drops_them(migration_db_url) -> None:
    _alembic(migration_db_url, "upgrade", REVISION)
    engine = create_async_engine(migration_db_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE home_settings SET icon_order = '{Night}' WHERE id = 1"))

        # A rollback that kept the schema, then the upgrade again.
        _alembic(migration_db_url, "stamp", BEFORE)
        _alembic(migration_db_url, "upgrade", REVISION)
        async with engine.connect() as conn:
            kept = (await conn.execute(text("SELECT icon_order FROM home_settings"))).scalars().all()
        assert kept == [["Night"]]

        _alembic(migration_db_url, "downgrade", BEFORE)
        async with engine.connect() as conn:
            left = (await conn.execute(text(
                "SELECT " + ", ".join(f"to_regclass('{t}')" for t in TABLES)
            ))).one()
        assert tuple(left) == (None, None, None)
    finally:
        await engine.dispose()
