"""The migrations that each add one table, run by Alembic on a database of
their own the way a deploy runs them."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

# Columns, constraints and indexes as Postgres reports them.
_SHAPE = text(
    """
    SELECT a.attname || ' ' || format_type(a.atttypid, a.atttypmod)
           || CASE WHEN a.attnotnull THEN ' not null' ELSE '' END
    FROM pg_attribute a
    WHERE a.attrelid = to_regclass(:name) AND a.attnum > 0
      AND NOT a.attisdropped
    UNION ALL
    SELECT conname || ' ' || pg_get_constraintdef(oid) FROM pg_constraint
    WHERE conrelid = to_regclass(:name)
    UNION ALL
    SELECT indexdef FROM pg_indexes WHERE tablename = :name
    """
)


@pytest.mark.parametrize(
    ("name", "revision", "before"),
    [
        ("user_departments", "a6d2f8b4c1e7", "c3a7e5d1f9b2"),
        ("school_calendars", "d4b8e6f2a1c9", "a6d2f8b4c1e7"),
    ],
)
async def test_upgrade_builds_the_table_the_model_declares(
    migration_db_url: str, db_session, name: str, revision: str, before: str
) -> None:
    table = {"name": name}
    declared = set((await db_session.scalars(_SHAPE, table)).all())
    assert declared
    _alembic(migration_db_url, "upgrade", revision)
    engine = create_async_engine(migration_db_url)
    try:
        async with engine.connect() as conn:
            assert set((await conn.scalars(_SHAPE, table)).all()) == declared

        # A second run, after a rollback that kept the table, changes nothing.
        _alembic(migration_db_url, "stamp", before)
        _alembic(migration_db_url, "upgrade", revision)
        async with engine.connect() as conn:
            assert set((await conn.scalars(_SHAPE, table)).all()) == declared

        _alembic(migration_db_url, "downgrade", before)
        async with engine.connect() as conn:
            assert await conn.scalar(text("SELECT to_regclass(:name)"), table) is None
    finally:
        await engine.dispose()
