"""The migration that adds Home's snow switch, run by Alembic on a database of
its own the way a deploy runs it."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "c5a8e2f7b9d4"
BEFORE = "f4b9d2a7c1e8"


async def test_a_rerun_keeps_the_switch_and_the_downgrade_drops_it(migration_db_url) -> None:
    _alembic(migration_db_url, "upgrade", REVISION)
    engine = create_async_engine(migration_db_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("INSERT INTO home_settings (id) VALUES (1) ON CONFLICT DO NOTHING"))
            default = (await conn.execute(text("SELECT snow FROM home_settings"))).scalar_one()
            await conn.execute(text("UPDATE home_settings SET snow = true WHERE id = 1"))

        # A rollback that kept the schema, then the upgrade again.
        _alembic(migration_db_url, "stamp", BEFORE)
        _alembic(migration_db_url, "upgrade", REVISION)
        async with engine.connect() as conn:
            kept = (await conn.execute(text("SELECT snow FROM home_settings"))).scalar_one()

        _alembic(migration_db_url, "downgrade", BEFORE)
        async with engine.connect() as conn:
            left = (await conn.execute(text(
                "SELECT count(*) FROM information_schema.columns"
                " WHERE table_name = 'home_settings' AND column_name = 'snow'"
            ))).scalar_one()
        assert (default, kept, left) == (False, True, 0)
    finally:
        await engine.dispose()
