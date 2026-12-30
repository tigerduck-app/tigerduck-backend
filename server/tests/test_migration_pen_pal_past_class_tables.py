"""The past class tables' switch and Moodle's user id, migrated by Alembic on
a database of its own the way a deploy runs it (`entrypoint.sh`)."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "b3f7d1c8a5e2"
DOWN_REVISION = "e7c2a9d4f6b1"


async def test_who_shared_every_term_goes_on_and_a_rerun_shares_nothing_more(migration_db_url: str) -> None:
    _alembic(migration_db_url, "upgrade", DOWN_REVISION)
    engine = create_async_engine(migration_db_url)

    async def run(statement: str) -> list[tuple]:
        async with engine.begin() as conn:
            result = await conn.execute(text(statement))
            return [tuple(r) for r in result] if result.returns_rows else []

    pairing = """
        WITH a AS (INSERT INTO users DEFAULT VALUES RETURNING id), b AS (INSERT INTO users DEFAULT VALUES RETURNING id)
        INSERT INTO pen_pal_pairings (low_user_id, high_user_id, low_allows_live_class_table, paired_at)
        SELECT least(a.id, b.id), greatest(a.id, b.id), {low}, '{at}' FROM a, b
    """
    switches = """
        SELECT low_allows_live_class_table, low_allows_past_class_tables, high_allows_past_class_tables
        FROM pen_pal_pairings ORDER BY paired_at
    """
    try:
        await run(pairing.format(low="true", at="2026-12-01"))
        await run(pairing.format(low="false", at="2026-12-02"))
        _alembic(migration_db_url, "upgrade", REVISION)
        assert await run(switches) == [(True, True, True), (False, False, True)]
        assert await run("SELECT count(moodle_user_id) FROM users") == [(0,)]

        # A rollback stamps the database back and keeps the columns
        # (MIGRATE.md). The release before then pairs two more students and
        # turns one switch off, which covers every term there.
        _alembic(migration_db_url, "stamp", DOWN_REVISION)
        await run(pairing.format(low="true", at="2026-12-03"))
        await run("UPDATE pen_pal_pairings SET low_allows_live_class_table = false WHERE paired_at < '2026-12-02'")
        _alembic(migration_db_url, "upgrade", REVISION)
        assert await run(switches) == [(False, False, True), (False, False, True), (True, False, False)]

        _alembic(migration_db_url, "downgrade", DOWN_REVISION)
        columns = "SELECT 1 FROM information_schema.columns WHERE column_name LIKE '%past_class_tables' OR column_name = 'moodle_user_id'"
        assert await run(columns) == []
    finally:
        await engine.dispose()
