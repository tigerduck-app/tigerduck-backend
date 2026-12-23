"""The migration that gives each stored credential a `verification_id`, run
by Alembic on a database of its own the way a deploy runs it."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "b3f8d1c6a2e9"
BEFORE = "15281b3a4f51"


async def test_each_credential_gets_its_own_and_a_rerun_keeps_them(migration_db_url: str) -> None:
    _alembic(migration_db_url, "upgrade", BEFORE)
    engine = create_async_engine(migration_db_url)

    async def ids() -> list:
        async with engine.connect() as conn:
            return list(
                await conn.scalars(
                    text(
                        "SELECT verification_id FROM external_account_credentials"
                        " ORDER BY external_account_id"
                    )
                )
            )

    try:
        async with engine.begin() as conn:
            for student_id in ("B11015000", "B11015001"):
                await conn.execute(
                    text(
                        "WITH u AS (INSERT INTO users (student_id) VALUES (:s) RETURNING id),"
                        " a AS (INSERT INTO external_accounts (user_id, provider, external_user_id)"
                        " SELECT id, 'ntust_sso', :s FROM u RETURNING id)"
                        " INSERT INTO external_account_credentials"
                        " (external_account_id, encryption_key_id, ciphertext, nonce, aad)"
                        " SELECT id, 'v1', '', '', '' FROM a"
                    ),
                    {"s": student_id},
                )
        _alembic(migration_db_url, "upgrade", REVISION)
        first = await ids()
        assert len(set(first)) == 2 and None not in first

        _alembic(migration_db_url, "stamp", BEFORE)
        _alembic(migration_db_url, "upgrade", REVISION)
        assert await ids() == first
    finally:
        await engine.dispose()
