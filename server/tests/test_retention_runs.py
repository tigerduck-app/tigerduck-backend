"""What each nightly purge deleted, recorded for the portal's Backup page
(docs/portal/MOCK-SPEC.md 2.13), and the migration that adds the table."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import create_async_engine

from server.db import build_session_factory
from server.retention_runs import RetentionRun
from server.scheduler import runtime
from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_a_purge_records_what_it_deleted_and_a_year_old_record_goes(
    prepared_engine, test_settings, db_session
):
    factory = build_session_factory(prepared_engine)
    async with factory() as s:
        s.add(RetentionRun(rule_key="old", deleted=1, ran_at=datetime.now(UTC) - timedelta(days=366)))
        await s.commit()

    async def purge(session_factory, settings):
        return 4

    deleted = await runtime.run_purge(factory, test_settings, "auth_session_retention", purge)

    async with factory() as s:
        rows = (await s.execute(select(RetentionRun.rule_key, RetentionRun.deleted, RetentionRun.keep_days))).all()
    assert deleted == 4
    assert [tuple(r) for r in rows] == [("auth_session_retention", 4, test_settings.auth_session_retention_days)]


async def test_the_migration_reruns_and_downgrades(migration_db_url) -> None:
    _alembic(migration_db_url, "upgrade", "f1a6c3e8b2d4")
    _alembic(migration_db_url, "stamp", "e4b8c1d6a9f2")
    _alembic(migration_db_url, "upgrade", "f1a6c3e8b2d4")
    _alembic(migration_db_url, "downgrade", "e4b8c1d6a9f2")
    engine = create_async_engine(migration_db_url)
    try:
        async with engine.connect() as conn:
            left = await conn.scalar(text("SELECT to_regclass('retention_runs')"))
    finally:
        await engine.dispose()
    assert left is None
