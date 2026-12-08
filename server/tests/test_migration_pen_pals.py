"""The migration that adds pen pal pairings, their codes and the `pen_pals`
settings namespace, run by Alembic on a database of its own."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "d4a7e2b9c6f1"
BEFORE = "5c1e8a2f7d3b"

_CHECK = text(
    "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'chk_settings_namespace'"
)
_DOCUMENT = text(
    "INSERT INTO user_settings_documents (user_id, namespace, document) VALUES (:user_id, 'pen_pals', '{}')"
)
_USER = text("INSERT INTO users DEFAULT VALUES RETURNING id")
_COUNTS = text(
    "SELECT (SELECT count(*) FROM pen_pal_pairings), (SELECT count(*) FROM pen_pal_codes),"
    " (SELECT count(*) FROM user_settings_documents WHERE namespace = 'pen_pals')"
)


async def test_a_rerun_keeps_the_rows_and_the_downgrade_drops_them(migration_db_url: str, db_session) -> None:
    declared = (await db_session.scalars(_CHECK)).one()
    _alembic(migration_db_url, "upgrade", BEFORE)
    engine = create_async_engine(migration_db_url)
    try:
        async with engine.begin() as conn:
            first, second = sorted([await conn.scalar(_USER), await conn.scalar(_USER)])
        with pytest.raises(IntegrityError, match="chk_settings_namespace"):
            async with engine.begin() as conn:
                await conn.execute(_DOCUMENT, {"user_id": first})

        _alembic(migration_db_url, "upgrade", REVISION)
        async with engine.begin() as conn:
            assert (await conn.scalars(_CHECK)).one() == declared
            await conn.execute(_DOCUMENT, {"user_id": first})
            await conn.execute(
                text("INSERT INTO pen_pal_pairings (low_user_id, high_user_id) VALUES (:low, :high)"),
                {"low": first, "high": second},
            )
            await conn.execute(
                text(
                    "INSERT INTO pen_pal_codes (code_hash, owner_user_id, expires_at)"
                    " VALUES ('h', :owner, now())"
                ),
                {"owner": first},
            )
        with pytest.raises(IntegrityError, match="chk_pen_pal_pairings_order"):
            async with engine.begin() as conn:
                await conn.execute(
                    text("INSERT INTO pen_pal_pairings (low_user_id, high_user_id) VALUES (:low, :high)"),
                    {"low": second, "high": first},
                )

        # A rollback that kept the schema, then the upgrade again.
        _alembic(migration_db_url, "stamp", BEFORE)
        _alembic(migration_db_url, "upgrade", REVISION)
        async with engine.connect() as conn:
            assert tuple((await conn.execute(_COUNTS)).one()) == (1, 1, 1)

        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE pen_pal_codes SET requester_user_id = :asks, state = 'asked'"), {"asks": second}
            )
            await conn.execute(text("DELETE FROM users WHERE id = :id"), {"id": second})
            assert tuple((await conn.execute(_COUNTS)).one()) == (0, 0, 1)

        _alembic(migration_db_url, "downgrade", BEFORE)
        async with engine.connect() as conn:
            left = (
                await conn.execute(text("SELECT to_regclass('pen_pal_pairings'), to_regclass('pen_pal_codes')"))
            ).one()
            assert tuple(left) == (None, None)
            assert "pen_pals" not in (await conn.scalars(_CHECK)).one()
            documents = await conn.scalar(text("SELECT count(*) FROM user_settings_documents"))
            assert documents == 0
    finally:
        await engine.dispose()
