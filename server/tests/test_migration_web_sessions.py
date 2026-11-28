"""The web sessions migration: `auth_sessions.kind`, its approving device
and client, the new revoked reasons, and `web_pairings`, run by Alembic on
a database of its own the way a deploy runs it."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "858533db712e"
DOWN_REVISION = "fefd80be557b"
NEW_COLUMNS = {"kind", "approved_by_device_id", "client"}

_APP_SESSION = """
WITH u AS (INSERT INTO users (student_id) VALUES ('b1') RETURNING id),
d AS (
    INSERT INTO user_devices (user_id, client_device_id, platform)
    SELECT id, 'iphone-b1', 'ios' FROM u RETURNING id, user_id
)
INSERT INTO auth_sessions (user_id, device_id, refresh_token_hash, expires_at)
SELECT user_id, id, 'app', now() + interval '90 days' FROM d
"""

_WEB_SESSION = """
INSERT INTO auth_sessions
    (user_id, device_id, kind, approved_by_device_id, client, refresh_token_hash, expires_at)
SELECT user_id, {device}, 'web', id, '{{"browser": "Chrome"}}', :hash, now() + interval '30 days'
FROM user_devices WHERE client_device_id = 'iphone-b1'
"""


async def _columns(conn: AsyncConnection) -> set[str]:
    rows = await conn.execute(
        text(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_name = 'auth_sessions'"
        )
    )
    return set(rows.scalars())


async def _has_pairings(conn: AsyncConnection) -> bool:
    return bool(await conn.scalar(text("SELECT to_regclass('web_pairings') IS NOT NULL")))


async def _reason_check(conn: AsyncConnection) -> str:
    return await conn.scalar(
        text(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint"
            " WHERE conname = 'chk_revoked_reason'"
        )
    )


async def test_upgrade_adds_web_sessions_and_downgrade_signs_them_out(
    migration_db_url: str,
) -> None:
    _alembic(migration_db_url, "upgrade", DOWN_REVISION)
    engine = create_async_engine(migration_db_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(_APP_SESSION))

        _alembic(migration_db_url, "upgrade", REVISION)
        async with engine.begin() as conn:
            assert NEW_COLUMNS <= await _columns(conn)
            assert await _has_pairings(conn)
            assert "approver_signed_out" in await _reason_check(conn)
            # The existing row is an app's.
            assert await conn.scalar(
                text("SELECT kind FROM auth_sessions WHERE refresh_token_hash = 'app'")
            ) == "app"
            await conn.execute(text(_WEB_SESSION.format(device="NULL")), {"hash": "web"})
            await conn.execute(
                text(
                    "UPDATE auth_sessions SET revoked_at = now(),"
                    " revoked_reason = 'ended_by_app' WHERE refresh_token_hash = 'web'"
                )
            )
            await conn.execute(
                text(
                    "INSERT INTO web_pairings"
                    " (code_hash, poll_secret_hash, confirmation_number, client, expires_at)"
                    " VALUES ('c', 'p', '0427', '{}', now() + interval '2 minutes')"
                )
            )
        # A web session on a device, and a kind nobody knows, are refused.
        for statement, params in (
            (_WEB_SESSION.format(device="id"), {"hash": "web-on-device"}),
            (
                "INSERT INTO auth_sessions (user_id, kind, refresh_token_hash, expires_at)"
                " SELECT id, 'tv', 'tv', now() + interval '1 day' FROM users",
                {},
            ),
            (
                "INSERT INTO web_pairings"
                " (code_hash, poll_secret_hash, confirmation_number, client, expires_at)"
                " VALUES ('c2', 'p', '12a4', '{}', now())",
                {},
            ),
            (
                "INSERT INTO web_pairings"
                " (code_hash, poll_secret_hash, confirmation_number, client, expires_at, status)"
                " VALUES ('c3', 'p', '1234', '{}', now(), 'approved')",
                {},
            ),
        ):
            with pytest.raises(IntegrityError):
                async with engine.begin() as conn:
                    await conn.execute(text(statement), params)

        # Deleting the approving device takes its web session with it, and
        # leaves the pairings it decided without it.
        async with engine.begin() as conn:
            await conn.execute(text(_WEB_SESSION.format(device="NULL")), {"hash": "web-2"})
            await conn.execute(
                text(
                    "INSERT INTO web_pairings (code_hash, poll_secret_hash,"
                    " confirmation_number, client, expires_at, status, user_id,"
                    " decided_by_device_id, decided_at)"
                    " SELECT 'decided', 'p', '1234', '{}', now(), 'denied', user_id, id, now()"
                    " FROM user_devices WHERE client_device_id = 'iphone-b1'"
                )
            )
            await conn.execute(text("DELETE FROM auth_sessions WHERE refresh_token_hash = 'app'"))
            await conn.execute(text("DELETE FROM user_devices"))
            assert await conn.scalar(
                text("SELECT count(*) FROM auth_sessions WHERE kind = 'web'")
            ) == 0
            kept = (
                await conn.execute(
                    text(
                        "SELECT status, decided_by_device_id, user_id IS NOT NULL"
                        " FROM web_pairings WHERE code_hash = 'decided'"
                    )
                )
            ).one()
            assert tuple(kept) == ("denied", None, True)
            await conn.execute(text("DELETE FROM users"))
            assert await conn.scalar(
                text("SELECT user_id FROM web_pairings WHERE code_hash = 'decided'")
            ) is None
            await conn.execute(text(_APP_SESSION.replace("('b1')", "('b2')")))
            await conn.execute(text(_WEB_SESSION.format(device="NULL")), {"hash": "web-3"})

        _alembic(migration_db_url, "downgrade", DOWN_REVISION)
        async with engine.begin() as conn:
            assert not NEW_COLUMNS & await _columns(conn)
            assert not await _has_pairings(conn)
            assert "approver_signed_out" not in await _reason_check(conn)
            hashes = set(
                (await conn.execute(text("SELECT refresh_token_hash FROM auth_sessions"))).scalars()
            )
            assert hashes == {"app"}

        # Again, and again over what a rollback by stamp leaves in place.
        _alembic(migration_db_url, "upgrade", REVISION)
        _alembic(migration_db_url, "stamp", DOWN_REVISION)
        _alembic(migration_db_url, "upgrade", "head")
        async with engine.begin() as conn:
            assert NEW_COLUMNS <= await _columns(conn)
            assert await _has_pairings(conn)
    finally:
        await engine.dispose()
