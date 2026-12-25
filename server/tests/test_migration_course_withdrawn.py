"""The course `withdrawn` migration, run by Alembic on a database of its own
the way a deploy runs it (`entrypoint.sh`)."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "c3a7e5d1f9b2"
DOWN_REVISION = "b9d3e7a1c5f2"


async def test_existing_courses_take_no_mark_and_a_rollback_keeps_the_column(migration_db_url: str) -> None:
    _alembic(migration_db_url, "upgrade", DOWN_REVISION)
    engine = create_async_engine(migration_db_url)

    async def run(statement: str) -> list[tuple]:
        async with engine.begin() as conn:
            result = await conn.execute(text(statement))
            return [tuple(r) for r in result] if result.returns_rows else []

    insert = """
        WITH u AS (INSERT INTO users DEFAULT VALUES RETURNING id)
        INSERT INTO user_courses (user_id, semester, course_key, course_no, course_name, enrollment_status)
        SELECT id, '1151', 'client:1151:CS3003302', 'CS3003302', '離散數學', 'dropped' FROM u
    """
    marks = "SELECT withdrawn FROM user_courses"
    try:
        await run(insert)
        _alembic(migration_db_url, "upgrade", REVISION)
        assert await run(marks) == [(False,)]

        # A rollback stamps the database back and keeps the column
        # (MIGRATE.md): the release before still writes rows, and the next
        # start upgrades over it again.
        _alembic(migration_db_url, "stamp", DOWN_REVISION)
        await run(insert)
        _alembic(migration_db_url, "upgrade", REVISION)
        assert await run(marks) == [(False,), (False,)]

        _alembic(migration_db_url, "downgrade", DOWN_REVISION)
        columns = "SELECT 1 FROM information_schema.columns WHERE table_name = 'user_courses' AND column_name = 'withdrawn'"
        assert await run(columns) == []
    finally:
        await engine.dispose()
