"""Migration c4e8b1a6d3f7: auth_sessions gets the index for the count of
reused tokens, and the Live Activity update tokens registered before they
took an expiry get one."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "c4e8b1a6d3f7"
BEFORE = "a9d2c7e4b1f8"
_VALID = (
    "SELECT count(*) FROM pg_index JOIN pg_class ON oid = indexrelid"
    " WHERE indisvalid AND relname = 'idx_auth_sessions_reuse_detected'"
)
_EXPIRIES = (
    "SELECT token_hash, expires_at > now() + interval '7 days 23 hours', expires_at"
    " FROM device_push_tokens ORDER BY token_hash"
)


async def test_upgrade_gives_update_tokens_an_expiry_and_survives_a_rerun(migration_db_url: str) -> None:
    _alembic(migration_db_url, "upgrade", BEFORE)
    engine = create_async_engine(migration_db_url)
    user, phone = uuid.uuid4(), uuid.uuid4()
    try:
        async with engine.begin() as conn:
            await conn.execute(text("INSERT INTO users (id, student_id) VALUES (:u, 'b1')"), {"u": user})
            await conn.execute(
                text(
                    "INSERT INTO user_devices (id, user_id, client_device_id, platform)"
                    " VALUES (:d, :u, 'iphone-1', 'ios')"
                ),
                {"d": phone, "u": user},
            )
            for kind, name in (("live_activity_update", "activity"), ("standard", "standard")):
                await conn.execute(
                    text(
                        "INSERT INTO device_push_tokens"
                        " (device_id, provider, token_kind, token_hash, token_value, scope_key)"
                        " VALUES (:d, 'apns', :kind, :name, :name, :name)"
                    ),
                    {"d": phone, "kind": kind, "name": name},
                )

            await conn.execute(
                text(
                    "INSERT INTO daily_trends (metric, day, key, value) VALUES"
                    " ('counted', '2026-12-09', 'push', 3), ('counted', '2026-12-09', 'sync', 3),"
                    " ('push', '2026-12-09', 'failed', 2)"
                )
            )

        _alembic(migration_db_url, "upgrade", REVISION)
        async with engine.connect() as conn:
            # The saved push days wait for a recount; the other metrics keep theirs.
            assert (await conn.execute(text("SELECT metric, key FROM daily_trends ORDER BY 1, 2"))).all() == [
                ("counted", "sync"), ("push", "failed"),
            ]
            first = (await conn.execute(text(_EXPIRIES))).all()
            assert [(name, later) for name, later, _ in first] == [("activity", True), ("standard", None)]
            assert await conn.scalar(text(_VALID)) == 1

        _alembic(migration_db_url, "downgrade", BEFORE)
        async with engine.begin() as conn:
            assert await conn.scalar(text(_VALID)) == 0
            # What a build that failed leaves behind.
            await conn.execute(
                text(
                    "CREATE INDEX idx_auth_sessions_reuse_detected ON auth_sessions (reuse_detected_at)"
                )
            )
            await conn.execute(
                text(
                    "UPDATE pg_index SET indisvalid = false"
                    " WHERE indexrelid = 'idx_auth_sessions_reuse_detected'::regclass"
                )
            )
        _alembic(migration_db_url, "upgrade", REVISION)
        async with engine.connect() as conn:
            assert (await conn.execute(text(_EXPIRIES))).all() == first
            assert await conn.scalar(text(_VALID)) == 1
    finally:
        await engine.dispose()
