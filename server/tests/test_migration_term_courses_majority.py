"""The migration that has `term_courses` take the class times most of a course's
students have, run by Alembic on a database of its own the way a deploy runs it."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "d7a3c9e1f5b8"
BEFORE = "a4f7c2d9e6b3"
_VIEW = text("SELECT pg_get_viewdef('term_courses'::regclass)")


async def test_upgrade_builds_the_view_the_model_declares(migration_db_url: str, db_session) -> None:
    declared = await db_session.scalar(_VIEW)
    engine = create_async_engine(migration_db_url)

    async def view() -> str:
        async with engine.connect() as conn:
            return await conn.scalar(_VIEW)

    try:
        _alembic(migration_db_url, "upgrade", BEFORE)
        by_latest = await view()
        _alembic(migration_db_url, "upgrade", REVISION)
        assert await view() == declared != by_latest
        _alembic(migration_db_url, "downgrade", BEFORE)
        assert await view() == by_latest
    finally:
        await engine.dispose()
