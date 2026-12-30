"""The migration that adds pen pal links, requests, blocks, reports and
suspensions, run by Alembic on a database of its own."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from server.pen_pals.models import ACCOUNT_DELETED_SQL, ACCOUNT_DELETED_TRIGGER_SQL, PAIRING_ENDED_SQL, STUDENT_LOCK_SQL
from server.tests.conftest import _alembic
from server.tests.test_migration_added_tables import _SHAPE

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "c8d2f5a9b1e4"
BEFORE = "b3f7d1c8a5e2"
MIGRATION = Path(__file__).parents[1] / "migrations" / "versions" / f"{REVISION}_pen_pal_requests.py"

_TABLES = ("links", "sent", "received", "blocks", "request_pushes", "reports", "suspensions")
_CHECK = text("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'chk_settings_namespace'")

_SENT = "INSERT INTO pen_pal_sent (sender, target, via, sent_at, expires_at) VALUES ('{}', '{}', 'link', now(), now())"
_RECEIVED = "INSERT INTO pen_pal_received (sender, target, received_at, expires_at) VALUES ('{}', '{}', now(), now())"
_BLOCK = "INSERT INTO pen_pal_blocks (blocker, blocked) VALUES ('{}', '{}')"


def test_the_tests_schema_has_the_migrations_functions() -> None:
    written = MIGRATION.read_text()

    assert all(sql.strip() in written for sql in (PAIRING_ENDED_SQL, STUDENT_LOCK_SQL, ACCOUNT_DELETED_SQL))
    assert all(statement.split(" FOR EACH ROW")[0] in written for statement in ACCOUNT_DELETED_TRIGGER_SQL)


async def test_upgrade_builds_the_tables_and_the_check_the_models_declare(migration_db_url: str, db_session) -> None:
    async def shapes(connection) -> dict[str, set[str]]:
        built = {name: set((await connection.scalars(_SHAPE, {"name": f"pen_pal_{name}"})).all()) for name in _TABLES}
        return {**built, "namespaces": set((await connection.scalars(_CHECK)).all())}

    declared = await shapes(db_session)
    assert all(declared.values())
    _alembic(migration_db_url, "upgrade", REVISION)
    engine = create_async_engine(migration_db_url)
    try:
        async with engine.connect() as conn:
            assert await shapes(conn) == declared
    finally:
        await engine.dispose()


async def test_a_rerun_drops_what_two_pen_pals_hold_of_each_other(migration_db_url: str) -> None:
    _alembic(migration_db_url, "upgrade", REVISION)
    engine = create_async_engine(migration_db_url)

    async def run(*statements: str) -> list[tuple]:
        async with engine.begin() as conn:
            for statement in statements:
                result = await conn.execute(text(statement))
            return [tuple(row) for row in result] if result.returns_rows else []

    try:
        await run(
            "INSERT INTO users (student_id) VALUES ('A'), ('B'), ('C')",
            *(insert.format(*pair) for insert in (_SENT, _RECEIVED, _BLOCK) for pair in ("AB", "BA", "AC")),
        )
        # The release before, after a rollback that kept the schema, pairs A
        # and B by a one-time code.
        _alembic(migration_db_url, "stamp", BEFORE)
        await run(
            "INSERT INTO pen_pal_pairings (low_user_id, high_user_id)"
            " SELECT least(a.id, b.id), greatest(a.id, b.id) FROM users a, users b"
            " WHERE a.student_id = 'A' AND b.student_id = 'B'"
        )
        _alembic(migration_db_url, "upgrade", REVISION)
        assert await run("SELECT sender, target FROM pen_pal_sent") == [("A", "C")]
        assert await run("SELECT sender, target FROM pen_pal_received") == [("A", "C")]
        assert await run("SELECT blocker, blocked FROM pen_pal_blocks") == [("A", "C")]

        _alembic(migration_db_url, "downgrade", BEFORE)
        left = "SELECT relname FROM pg_class WHERE relkind = 'r' AND relname LIKE 'pen\\_pal\\_%' ORDER BY 1"
        assert await run(left) == [("pen_pal_codes",), ("pen_pal_endings",), ("pen_pal_pairings",)]
        assert await run("DELETE FROM users RETURNING student_id") != []
    finally:
        await engine.dispose()
