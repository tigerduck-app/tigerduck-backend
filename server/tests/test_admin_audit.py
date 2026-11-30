"""The admin_audit_log table the portal writes, its migration and its pruning."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import create_async_engine

from server.admin_audit import AdminAuditLog, AdminPreview, prune_admin_audit_log
from server.config import Settings
from server.db import build_session_factory
from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "d07bc39dde6c"
BEFORE = "516f9bad27f0"

_SCHEMA = """
SELECT
    (SELECT count(*) FROM information_schema.tables
      WHERE table_name = 'admin_audit_log'),
    (SELECT count(*) FROM pg_indexes
      WHERE indexname IN ('idx_admin_audit_ts', 'idx_admin_audit_target_user'))
"""


async def test_migration_creates_the_table_and_survives_a_rerun(
    migration_db_url: str,
) -> None:
    _alembic(migration_db_url, "upgrade", REVISION)
    engine = create_async_engine(migration_db_url)
    try:
        async with engine.begin() as conn:
            row = (await conn.execute(text(_SCHEMA))).one()
            assert tuple(row) == (1, 2)
            await conn.execute(
                text("INSERT INTO admin_audit_log (actor, action) VALUES ('a', 'b')")
            )
            defaults = (
                await conn.execute(
                    text("SELECT ts IS NOT NULL, detail, ip FROM admin_audit_log")
                )
            ).one()
            assert tuple(defaults) == (True, {}, None)

        # A rollback that only stamps back keeps the table and its rows.
        _alembic(migration_db_url, "stamp", BEFORE)
        _alembic(migration_db_url, "upgrade", REVISION)
        async with engine.connect() as conn:
            assert await conn.scalar(text("SELECT count(*) FROM admin_audit_log")) == 1

        _alembic(migration_db_url, "downgrade", BEFORE)
        async with engine.connect() as conn:
            assert tuple((await conn.execute(text(_SCHEMA))).one()) == (0, 0)
    finally:
        await engine.dispose()


async def test_retention_deletes_only_rows_past_the_window(
    db_session, prepared_engine
) -> None:
    now = datetime.now(UTC)
    db_session.add_all(
        [
            AdminAuditLog(actor="ops", action="old", ts=now - timedelta(days=366)),
            AdminAuditLog(actor="ops", action="new", ts=now - timedelta(days=364)),
        ]
    )
    await db_session.commit()

    deleted = await prune_admin_audit_log(
        build_session_factory(prepared_engine), Settings(admin_audit_retention_days=365)
    )

    assert deleted == 1
    left = (await db_session.execute(select(AdminAuditLog.action))).scalars().all()
    assert left == ["new"]


async def test_retention_keeps_a_preview_a_day_past_its_expiry(
    db_session, prepared_engine
) -> None:
    """For a repeat of its action, which answers the first one."""
    now = datetime.now(UTC)
    for action, expired in (("old", timedelta(days=1, minutes=1)), ("new", timedelta(hours=23))):
        db_session.add(AdminPreview(action=action, expires_at=now - expired, subject={}))
    await db_session.commit()

    await prune_admin_audit_log(build_session_factory(prepared_engine), Settings())

    left = (await db_session.execute(select(AdminPreview.action))).scalars().all()
    assert left == ["new"]


async def test_the_previews_migration_runs_on_the_schema_before_it_and_again(
    migration_db_url: str,
) -> None:
    _alembic(migration_db_url, "upgrade", "fefd80be557b")
    _alembic(migration_db_url, "upgrade", "c4e1a7b9d2f6")
    _alembic(migration_db_url, "stamp", "fefd80be557b")
    _alembic(migration_db_url, "upgrade", "c4e1a7b9d2f6")
    engine = create_async_engine(migration_db_url)
    try:
        async with engine.begin() as conn:
            row = (
                await conn.execute(
                    text(
                        "INSERT INTO admin_previews (action, expires_at, subject)"
                        " VALUES ('a', now(), '{}') RETURNING id IS NOT NULL, created_at IS NOT NULL"
                    )
                )
            ).one()
            assert tuple(row) == (True, True)
        _alembic(migration_db_url, "downgrade", "fefd80be557b")
        async with engine.connect() as conn:
            assert await conn.scalar(text("SELECT to_regclass('admin_previews')")) is None
    finally:
        await engine.dispose()
