"""The migration that records the backend's own reading of an assignment,
run by Alembic on a database of its own."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "a9d2c7e4b1f8"
BEFORE = "e8b3f1a6d2c4"

_MARKED = text(
    "SELECT title, moodle_read_at, moodle_due_at, moodle_cutoff_at FROM user_assignments ORDER BY moodle_assignment_id"
)


async def test_a_rerun_after_a_rollback_unmarks_every_assignment(migration_db_url: str) -> None:
    _alembic(migration_db_url, "upgrade", REVISION)
    engine = create_async_engine(migration_db_url)
    try:
        async with engine.begin() as conn:
            user = await conn.scalar(text("INSERT INTO users DEFAULT VALUES RETURNING id"))
            await conn.execute(
                text(
                    "INSERT INTO user_assignments (user_id, moodle_course_id, moodle_assignment_id, title,"
                    " moodle_read_at, moodle_due_at, moodle_cutoff_at)"
                    " VALUES (:user, 7001, 1, 'HW1', now(), now(), now()), (:user, 7001, 2, 'HW2', NULL, NULL, NULL)"
                ),
                {"user": user},
            )
        # A rollback that kept the schema: the older release rewrites the text
        # and knows nothing of the three columns.
        _alembic(migration_db_url, "stamp", BEFORE)
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE user_assignments SET title = 'rewritten' WHERE moodle_assignment_id = 1"))
        _alembic(migration_db_url, "upgrade", REVISION)

        async with engine.connect() as conn:
            assert [tuple(row) for row in await conn.execute(_MARKED)] == [
                ("rewritten", None, None, None),
                ("HW2", None, None, None),
            ]

        _alembic(migration_db_url, "downgrade", BEFORE)
        async with engine.connect() as conn:
            columns = await conn.scalars(
                text("SELECT column_name FROM information_schema.columns WHERE table_name = 'user_assignments'")
            )
            assert not {"moodle_read_at", "moodle_due_at", "moodle_cutoff_at"} & set(columns)
    finally:
        await engine.dispose()
