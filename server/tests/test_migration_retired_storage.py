"""The migration that drops the storage 4.15.0 stopped using, run by Alembic
on a database of its own the way a deploy runs it."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "a4f7c2d9e6b3"
BEFORE = "b3f8d1c6a2e9"
_RETIRED = (
    "SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public'"
    " AND (column_name = 'raw_payload' AND table_name IN ('user_courses', 'user_assignments')"
    " OR column_name = 'last_used_at' AND table_name = 'external_account_credentials'"
    " OR table_name = 'custom_push_dispatches' AND column_name = 'id')"
)
_COURSES = "SELECT count(*) FROM user_courses"
_UNLINKED = "SELECT count(*) FROM user_assignments WHERE user_course_id IS NULL"
_PLAN = (
    "EXPLAIN UPDATE user_assignments SET user_course_id = NULL WHERE user_course_id = 1"
)


async def test_it_keeps_every_row_and_goes_both_ways(migration_db_url: str) -> None:
    _alembic(migration_db_url, "upgrade", BEFORE)
    engine = create_async_engine(migration_db_url)

    async def scalar(statement: str) -> object:
        async with engine.connect() as conn:
            return await conn.scalar(text(statement))

    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "WITH u AS (INSERT INTO users (student_id) VALUES ('B11015000') RETURNING id),"
                    " c AS (INSERT INTO user_courses (user_id, semester, course_key, course_no,"
                    " course_name, raw_payload)"
                    " SELECT id, '1151', '1151:CS1001', 'CS1001', 'Course', '{}' FROM u"
                    " RETURNING id, user_id)"
                    " INSERT INTO user_assignments (user_id, user_course_id, moodle_course_id,"
                    " moodle_assignment_id, title) SELECT user_id, id, 1, 1, 'Homework' FROM c"
                )
            )
        assert await scalar(_RETIRED) == 4

        _alembic(migration_db_url, "upgrade", REVISION)
        assert await scalar(_RETIRED) == 0
        assert await scalar(_COURSES) == 1
        assert await scalar(_UNLINKED) == 0

        _alembic(migration_db_url, "stamp", BEFORE)
        _alembic(migration_db_url, "upgrade", REVISION)

        async with engine.begin() as conn:
            await conn.execute(text("SET LOCAL enable_seqscan = off"))
            plan = "\n".join(await conn.scalars(text(_PLAN)))
            assert "idx_user_assignments_user_course_id" in plan
            await conn.execute(text("DELETE FROM user_courses"))
        assert await scalar(_UNLINKED) == 1

        _alembic(migration_db_url, "downgrade", BEFORE)
        assert await scalar(_RETIRED) == 4
    finally:
        await engine.dispose()
