"""The migration that stores when a course's announcements were last read, run
by Alembic on a database of its own the way a deploy runs it."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "e7c2a9d4f6b1"
BEFORE = "d4b8e6f2a1c9"
COLUMNS = "read_at, chased_discussion_id, chased_at"


async def test_a_rerun_forgets_what_the_columns_held_and_the_downgrade_drops_them(
    migration_db_url,
) -> None:
    _alembic(migration_db_url, "upgrade", REVISION)
    engine = create_async_engine(migration_db_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(
                "INSERT INTO course_announcement_courses"
                f" (moodle_course_id, term_code, forum_id, {COLUMNS})"
                " VALUES (7001, '1151', 501, now(), 30, now())"
            ))

        # A rollback that kept the schema, then the upgrade again.
        _alembic(migration_db_url, "stamp", BEFORE)
        _alembic(migration_db_url, "upgrade", REVISION)
        async with engine.connect() as conn:
            kept = (await conn.execute(text(
                f"SELECT forum_id, {COLUMNS} FROM course_announcement_courses"
            ))).one()
            index = await conn.scalar(text("SELECT to_regclass('ix_course_announcements_discussion')"))
        assert tuple(kept) == (501, None, None, None)
        assert index is not None

        _alembic(migration_db_url, "downgrade", BEFORE)
        async with engine.connect() as conn:
            left = await conn.scalar(text(
                "SELECT count(*) FROM information_schema.columns"
                " WHERE table_name = 'course_announcement_courses'"
                " AND column_name IN ('read_at', 'chased_discussion_id', 'chased_at')"
            ))
            index = await conn.scalar(text("SELECT to_regclass('ix_course_announcements_discussion')"))
        assert (left, index) == (0, None)
    finally:
        await engine.dispose()
