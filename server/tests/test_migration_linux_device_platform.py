"""The migration that admits the `linux` device platform, run by Alembic on a
database of its own the way a deploy runs it."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from server.auth.models import UserDevicePlatform
from server.tests.conftest import _alembic, _run_alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "d6f1b8a3e5c4"
BEFORE = "d6e1a8c4f2b7"

_INSERT = text(
    "INSERT INTO user_devices (user_id, client_device_id, platform)"
    " VALUES (:user_id, :platform, :platform)"
)
_DEVICES = text("SELECT client_device_id, platform FROM user_devices")


async def _devices(engine) -> dict[str, str]:
    async with engine.connect() as conn:
        return {row.client_device_id: row.platform for row in await conn.execute(_DEVICES)}


async def test_downgrade_requires_every_linux_device_to_be_gone(migration_db_url) -> None:
    _alembic(migration_db_url, "upgrade", BEFORE)
    engine = create_async_engine(migration_db_url)

    async def add(platform: str) -> None:
        async with engine.begin() as conn:
            await conn.execute(_INSERT, {"user_id": user_id, "platform": platform})

    try:
        async with engine.begin() as conn:
            user_id = await conn.scalar(text("INSERT INTO users DEFAULT VALUES RETURNING id"))
        with pytest.raises(IntegrityError, match="chk_device_platform"):
            await add("linux")

        _alembic(migration_db_url, "upgrade", REVISION)
        # Every platform the app can register, and nothing else.
        every = {p.value: p.value for p in UserDevicePlatform}
        for platform in every:
            await add(platform)
        with pytest.raises(IntegrityError, match="chk_device_platform"):
            await add("beos")

        # A rollback by stamp keeps the schema; the next start upgrades again.
        _alembic(migration_db_url, "stamp", BEFORE)
        _alembic(migration_db_url, "upgrade", REVISION)
        assert await _devices(engine) == every

        async with engine.begin() as conn:
            await conn.execute(text(
                "INSERT INTO auth_sessions (user_id, device_id, refresh_token_hash, expires_at)"
                " SELECT user_id, id, 'hash', now() + interval '1 day' FROM user_devices"
                " WHERE platform = 'linux'"
            ))

        # A soft-deleted row still needs the Linux check, just like a live one.
        for deleted in (False, True):
            if deleted:
                async with engine.begin() as conn:
                    await conn.execute(text(
                        "UPDATE user_devices SET deleted_at = now() WHERE platform = 'linux'"
                    ))
            refused = _run_alembic(migration_db_url, "downgrade", BEFORE)
            assert refused.returncode != 0
            assert "chk_device_platform" in refused.stderr
            assert await _devices(engine) == every
            async with engine.connect() as conn:
                assert await conn.scalar(text("SELECT version_num FROM alembic_version")) == REVISION
                kept = (await conn.execute(text(
                    "SELECT d.client_device_id, d.deleted_at IS NOT NULL, s.revoked_at"
                    " FROM auth_sessions s JOIN user_devices d ON d.id = s.device_id"
                    " WHERE s.refresh_token_hash = 'hash' AND s.user_id = d.user_id"
                ))).one()
                assert tuple(kept) == ("linux", deleted, None)

        # Clear only the test fixture so the old schema can be exercised.
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM user_devices WHERE platform = 'linux'"))
        _alembic(migration_db_url, "downgrade", BEFORE)
        assert await _devices(engine) == {p: p for p in every if p != "linux"}
        with pytest.raises(IntegrityError, match="chk_device_platform"):
            await add("linux")
    finally:
        await engine.dispose()
