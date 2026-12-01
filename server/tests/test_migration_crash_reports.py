"""The migration that adds crash reports, run by Alembic on a database of
its own the way a deploy runs it."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "c7d2e9a4f1b3"
BEFORE = "b5e2d7c4a1f8"


async def test_a_rerun_keeps_the_reports_and_the_downgrade_drops_them(migration_db_url) -> None:
    _alembic(migration_db_url, "upgrade", REVISION)
    engine = create_async_engine(migration_db_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(
                "INSERT INTO crash_reports (client_device_id, client_report_id, platform, app_version,"
                " os_version, model, source, exception_type, top_frame, signature, frames, occurred_at)"
                " VALUES ('c-1', 'report-0001', 'ios', '4.2.0', '27.1', 'iPhone18,1', 'metrickit',"
                " 'EXC_CRASH (SIGABRT)', 'TigerDuck + 0x10', repeat('a', 64), '[]', now())"
            ))

        # A rollback that kept the schema, then the upgrade again.
        _alembic(migration_db_url, "stamp", BEFORE)
        _alembic(migration_db_url, "upgrade", REVISION)
        async with engine.connect() as conn:
            assert (await conn.execute(text("SELECT count(*) FROM crash_reports"))).scalar_one() == 1

        _alembic(migration_db_url, "downgrade", BEFORE)
        async with engine.connect() as conn:
            left = (await conn.execute(text("SELECT to_regclass('crash_reports')"))).scalar_one()
        assert left is None
    finally:
        await engine.dispose()
