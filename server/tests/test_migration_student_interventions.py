"""The migration that adds the student interventions, run by Alembic on a
database of its own the way a deploy runs it."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "8d4f1b6e2a90"
BEFORE = "2c1b9aad09e0"


async def test_a_rerun_keeps_the_history_and_the_downgrade_drops_it(migration_db_url) -> None:
    _alembic(migration_db_url, "upgrade", REVISION)
    engine = create_async_engine(migration_db_url)
    try:
        async with engine.begin() as conn:
            user = (await conn.execute(text(
                "INSERT INTO users (student_id, display_name) VALUES ('B1', 'W') RETURNING id"
            ))).scalar_one()
            await conn.execute(text(
                "INSERT INTO student_interventions (user_id, action, reason_code, reason, actor)"
                " VALUES (:u, 'rerun_sync', 'test', 'Check', 'ops')"
            ), {"u": user})
            await conn.execute(text(
                "INSERT INTO admin_audit_log (actor, action, reason_code) VALUES ('ops', 'sync.rerun', 'test')"
            ))

        # A rollback that kept the schema, then the upgrade again.
        _alembic(migration_db_url, "stamp", BEFORE)
        _alembic(migration_db_url, "upgrade", REVISION)
        async with engine.connect() as conn:
            kept = (await conn.execute(text(
                "SELECT (SELECT count(*) FROM student_interventions),"
                " (SELECT reason_code FROM admin_audit_log)"
            ))).one()
        assert tuple(kept) == (1, "test")

        _alembic(migration_db_url, "downgrade", BEFORE)
        async with engine.connect() as conn:
            left = (await conn.execute(text(
                "SELECT to_regclass('student_interventions'), to_regclass('admin_sync_overrides'),"
                " (SELECT count(*) FROM information_schema.columns"
                "  WHERE table_name = 'admin_audit_log' AND column_name = 'reason_code')"
            ))).one()
        assert tuple(left) == (None, None, 0)
    finally:
        await engine.dispose()
