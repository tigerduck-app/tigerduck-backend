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
_TRENDS = "SELECT key, value::int FROM daily_trends WHERE metric = 'push' ORDER BY key"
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

            # 2026-12-08 in Taipei: two jobs without a token, one with every
            # token skipped, one refused; the day after is not counted yet.
            await conn.execute(
                text(
                    "INSERT INTO push_jobs (user_id, dedupe_key, channel, scenario, fire_at, payload,"
                    " status, last_error, updated_at)"
                    " SELECT :u, e || n, 'schedule', 's', now(), '{}', 'failed', e, at::timestamptz"
                    " FROM (VALUES ('no_active_tokens', 1, '2026-12-08 03:00+00'),"
                    " ('no_active_tokens', 2, '2026-12-08 04:00+00'),"
                    " ('all_tokens_skipped', 3, '2026-12-08 05:00+00'),"
                    " ('refused', 4, '2026-12-08 06:00+00'),"
                    " ('no_active_tokens', 5, '2026-12-10 03:00+00')) AS v(e, n, at)"
                ),
                {"u": user},
            )
            await conn.execute(
                text(
                    "INSERT INTO daily_trends (metric, day, key, value) VALUES"
                    " ('counted', '2026-12-09', 'push', 3), ('push', '2026-12-08', 'accepted', 9),"
                    " ('push', '2026-12-08', 'failed', 5), ('push', '2026-12-08', 'skipped', 1)"
                )
            )

        _alembic(migration_db_url, "upgrade", REVISION)
        async with engine.connect() as conn:
            trends = (await conn.execute(text(_TRENDS))).all()
            assert trends == [("accepted", 9), ("failed", 3), ("skipped", 3)]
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
            assert (await conn.execute(text(_TRENDS))).all() == trends
            assert await conn.scalar(text(_VALID)) == 1
    finally:
        await engine.dispose()
