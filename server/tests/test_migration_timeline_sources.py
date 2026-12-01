"""The migration that adds the Student page's records, run by Alembic on a
database of its own the way a deploy runs it."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "b5e2d7c4a1f8"
BEFORE = "8d4f1b6e2a90"
TABLES = ("auth_attempts", "push_attempts", "device_switch_changes", "device_sync_applies")


async def test_a_rerun_keeps_the_records_and_the_downgrade_drops_them(migration_db_url) -> None:
    _alembic(migration_db_url, "upgrade", REVISION)
    engine = create_async_engine(migration_db_url)
    try:
        async with engine.begin() as conn:
            user = (await conn.execute(text("INSERT INTO users DEFAULT VALUES RETURNING id"))).scalar_one()
            device = (await conn.execute(text(
                "INSERT INTO user_devices (user_id, client_device_id, platform, notification_permission)"
                " VALUES (:u, 'c-1', 'ios', 'denied') RETURNING id"
            ), {"u": user})).scalar_one()
            await conn.execute(text(
                "INSERT INTO auth_attempts (user_id, device_id, stage, code)"
                " VALUES (:u, :d, 'login', 'moodle_verification_failed')"
            ), {"u": user, "d": device})

        # A rollback that kept the schema, then the upgrade again.
        _alembic(migration_db_url, "stamp", BEFORE)
        _alembic(migration_db_url, "upgrade", REVISION)
        async with engine.connect() as conn:
            kept = (await conn.execute(text(
                "SELECT (SELECT count(*) FROM auth_attempts),"
                " (SELECT notification_permission FROM user_devices)"
            ))).one()
        assert tuple(kept) == (1, "denied")

        _alembic(migration_db_url, "downgrade", BEFORE)
        async with engine.connect() as conn:
            left = (await conn.execute(text(
                "SELECT " + ", ".join(f"to_regclass('{t}')" for t in TABLES) + ","
                " (SELECT count(*) FROM information_schema.columns"
                "  WHERE table_name = 'user_devices' AND column_name LIKE 'notification_permission%')"
            ))).one()
        assert tuple(left) == (None, None, None, None, 0)
    finally:
        await engine.dispose()
