"""The migration that drops the storage 4.20.0 stopped using, run by Alembic
on a database of its own the way a deploy runs it."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "e2b6d4f8a1c7"
BEFORE = "d7a3c9e1f5b8"
_TABLES = "('user_bulletin_states', 'user_course_skipped_dates')"
_SCHEMA = [
    "SELECT table_name, column_name, data_type, is_nullable, column_default"
    f" FROM information_schema.columns WHERE table_name IN {_TABLES}",
    f"SELECT indexname, indexdef FROM pg_indexes WHERE tablename IN {_TABLES}",
    "SELECT conrelid::regclass::text, pg_get_constraintdef(oid) FROM pg_constraint"
    f" WHERE conrelid::regclass::text IN {_TABLES}",
]


async def test_it_goes_both_ways(migration_db_url: str) -> None:
    _alembic(migration_db_url, "upgrade", BEFORE)
    engine = create_async_engine(migration_db_url)

    async def schema() -> list[set[tuple]]:
        async with engine.connect() as conn:
            return [{tuple(row) for row in await conn.execute(text(q))} for q in _SCHEMA]

    try:
        before = await schema()
        assert all(before)
        _alembic(migration_db_url, "upgrade", REVISION)
        assert not any(await schema())
        _alembic(migration_db_url, "stamp", BEFORE)
        _alembic(migration_db_url, "upgrade", REVISION)
        _alembic(migration_db_url, "downgrade", BEFORE)
        assert await schema() == before
    finally:
        await engine.dispose()
