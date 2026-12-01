"""The migration that adds the minimum app versions, run by Alembic on a
database of its own the way a deploy runs it."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "2c1b9aad09e0"
BEFORE = "c7e5a1f3d9b2"


async def test_a_rerun_keeps_the_minimums_and_the_downgrade_drops_them(migration_db_url) -> None:
    _alembic(migration_db_url, "upgrade", REVISION)
    engine = create_async_engine(migration_db_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(
                "INSERT INTO app_min_versions (channel, min_version, updated_by)"
                " VALUES ('apple', '4.1.0', 'ops')"
            ))
            await conn.execute(text(
                "INSERT INTO min_version_history (channel, min_version, reason, by)"
                " VALUES ('apple', '4.1.0', 'Sync fix', 'ops')"
            ))

        # A rollback that kept the schema, then the upgrade again.
        _alembic(migration_db_url, "stamp", BEFORE)
        _alembic(migration_db_url, "upgrade", REVISION)
        async with engine.connect() as conn:
            kept = (await conn.execute(text(
                "SELECT (SELECT min_version FROM app_min_versions),"
                " (SELECT count(*) FROM min_version_history)"
            ))).one()
        assert tuple(kept) == ("4.1.0", 1)

        _alembic(migration_db_url, "downgrade", BEFORE)
        async with engine.connect() as conn:
            left = (await conn.execute(text(
                "SELECT to_regclass('app_min_versions'), to_regclass('min_version_history'),"
                " (SELECT count(*) FROM information_schema.columns"
                "  WHERE table_name = 'user_devices' AND column_name = 'version_registered_at')"
            ))).one()
        assert tuple(left) == (None, None, 0)
    finally:
        await engine.dispose()
