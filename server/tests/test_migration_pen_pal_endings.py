"""The migration that makes ending a pen pal pairing clean both documents,
run by Alembic on a database of its own."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from server.pen_pals.models import PAIRING_ENDED_SQL, PAIRING_ENDED_TRIGGER_SQL
from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "e8b3f1a6d2c4"
BEFORE = "d4a7e2b9c6f1"
MIGRATION = Path(__file__).parents[1] / "migrations" / "versions" / f"{REVISION}_pen_pal_endings.py"

_USER = text("INSERT INTO users DEFAULT VALUES RETURNING id")
_STATE = text(
    "SELECT (SELECT count(*) FROM pen_pal_endings),"
    " (SELECT count(*) FROM user_change_log WHERE entity_id = 'pen_pals'),"
    " (SELECT document::text || ' ' || revision FROM user_settings_documents)"
)


def test_the_tests_schema_ends_a_pairing_as_the_migration_does() -> None:
    written = MIGRATION.read_text()

    assert PAIRING_ENDED_SQL.strip() in written
    assert all(statement.split(" FOR EACH ROW")[0] in written for statement in PAIRING_ENDED_TRIGGER_SQL)


async def test_a_rerun_keeps_the_trigger_once_and_the_downgrade_drops_it(migration_db_url: str) -> None:
    _alembic(migration_db_url, "upgrade", REVISION)
    # A rollback that kept the schema, then the upgrade again.
    _alembic(migration_db_url, "stamp", BEFORE)
    _alembic(migration_db_url, "upgrade", REVISION)
    engine = create_async_engine(migration_db_url)
    try:
        async with engine.begin() as conn:
            first, second = sorted([await conn.scalar(_USER), await conn.scalar(_USER)])
            pairing = await conn.scalar(
                text("INSERT INTO pen_pal_pairings (low_user_id, high_user_id) VALUES (:low, :high) RETURNING id"),
                {"low": first, "high": second},
            )
            await conn.execute(
                text(
                    "INSERT INTO user_settings_documents (user_id, namespace, document)"
                    " VALUES (:user_id, 'pen_pals', jsonb_build_object("
                    "'pen_pals', jsonb_build_object(upper(CAST(:pairing AS text)), 1, 'other', 2),"
                    " 'order', jsonb_build_object('ids', jsonb_build_array("
                    "CAST(:pairing AS text), upper(CAST(:pairing AS text)), 'other', 3))))"
                ),
                {"user_id": first, "pairing": str(pairing)},
            )
            await conn.execute(text("DELETE FROM users WHERE id = :id"), {"id": second})

            assert tuple((await conn.execute(_STATE)).one()) == (
                1,
                1,
                '{"order": {"ids": ["other", 3]}, "pen_pals": {"other": 2}} 2',
            )

        _alembic(migration_db_url, "downgrade", BEFORE)
        async with engine.connect() as conn:
            left = await conn.execute(
                text("SELECT to_regclass('pen_pal_endings'), to_regproc('pen_pal_pairing_ended')")
            )
            assert tuple(left.one()) == (None, None)
    finally:
        await engine.dispose()
