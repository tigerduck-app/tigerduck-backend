"""Migration d2b7f4a9c6e1: each session takes the issue time of the newest
sign-in on its device before it."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "d2b7f4a9c6e1"
BEFORE = "c4e8b1a6d3f7"
_STARTS = (
    "SELECT s.refresh_token_hash, o.refresh_token_hash FROM auth_sessions s"
    " LEFT JOIN auth_sessions o ON o.issued_at = s.signed_in_at ORDER BY 1"
)
# name, device, days since issue, days since replaced, reason, replaced by
_SESSIONS = (
    ("origin", 1, 30, 20, "rotated", "second"),
    ("second", 1, 20, 2, "rotated", "live"),
    ("live", 1, 2, None, None, None),
    ("resent", 2, 9, 1, "rotated", "rival b"),
    ("rival a", 2, 8, None, None, "rival b"),
    ("rival b", 2, 7, None, None, "rival a"),
    ("lost", 2, 6, 5, "superseded", "rival a"),
    ("again", 2, 5, None, None, None),
    ("deviceless", None, 4, None, None, None),
    ("unanswered", 3, 41, 31, "rotated", "waiting"),
    ("waiting", 3, 31, None, None, None),
    ("sent again", 4, 42, 32, "rotated", "used since"),
    ("used since", 4, 32, None, None, None),
)
_FILLED = [
    ("again", "again"), ("deviceless", None), ("live", "origin"), ("lost", None), ("origin", None),
    ("resent", "resent"), ("rival a", "resent"), ("rival b", "resent"), ("second", "origin"),
    ("sent again", "sent again"), ("unanswered", "unanswered"), ("used since", "sent again"),
    ("waiting", "unanswered"),
]


async def test_upgrade_fills_the_sign_in_time_and_survives_a_rerun(migration_db_url: str) -> None:
    _alembic(migration_db_url, "upgrade", BEFORE)
    engine = create_async_engine(migration_db_url)
    user = uuid.uuid4()
    try:
        async with engine.begin() as conn:
            await conn.execute(text("INSERT INTO users (id, student_id) VALUES (:u, 'b1')"), {"u": user})
            devices = {1: uuid.uuid4(), 2: uuid.uuid4(), 3: uuid.uuid4(), 4: uuid.uuid4(), None: None}
            for n, device in devices.items():
                if device is not None:
                    await conn.execute(
                        text(
                            "INSERT INTO user_devices (id, user_id, client_device_id, platform)"
                            " VALUES (:d, :u, :name, 'ios')"
                        ),
                        {"d": device, "u": user, "name": f"iphone-{n}"},
                    )
            for name, device, issued, replaced, reason, _ in _SESSIONS:
                await conn.execute(
                    text(
                        "INSERT INTO auth_sessions (user_id, device_id, refresh_token_hash, issued_at,"
                        " expires_at, revoked_at, revoked_reason) VALUES (:u, :d, :name,"
                        " now() - make_interval(days => :issued), now() + interval '60 days',"
                        " now() - make_interval(days => :replaced), :reason)"
                    ),
                    {"u": user, "d": devices[device], "name": name, "issued": issued,
                     "replaced": replaced, "reason": reason},
                )
            for name, *_, successor in _SESSIONS:
                await conn.execute(
                    text(
                        "UPDATE auth_sessions SET replaced_by_session_id ="
                        " (SELECT id FROM auth_sessions WHERE refresh_token_hash = :successor)"
                        " WHERE refresh_token_hash = :name"
                    ),
                    {"name": name, "successor": successor},
                )
            # The purge keeps a replaced session a reuse was lately marked on.
            await conn.execute(text(
                "UPDATE auth_sessions SET first_used_at = now() WHERE refresh_token_hash = 'used since'"
            ))
            await conn.execute(text(
                "UPDATE auth_sessions SET reuse_detected_at = now() - interval '1 day'"
                " WHERE refresh_token_hash = 'sent again'"
            ))

        _alembic(migration_db_url, "upgrade", REVISION)
        async with engine.connect() as conn:
            # The origin was replaced long enough ago for the purge to take it,
            # the rival that lost never was a sign-in, a second sign-in on a
            # device starts its own chain, and a token whose successor was
            # never used may still be rotated again.
            assert [tuple(r) for r in await conn.execute(text(_STARTS))] == _FILLED

        # Rolled back keeping the schema: the older release adds a session without the time.
        _alembic(migration_db_url, "stamp", BEFORE)
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE auth_sessions SET signed_in_at = NULL WHERE refresh_token_hash = 'live'")
            )
        _alembic(migration_db_url, "upgrade", REVISION)
        async with engine.connect() as conn:
            assert [tuple(r) for r in await conn.execute(text(_STARTS))] == _FILLED

        # The same after the purge took the session that signed in.
        times = "SELECT refresh_token_hash, signed_in_at FROM auth_sessions ORDER BY 1"
        _alembic(migration_db_url, "stamp", BEFORE)
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM auth_sessions WHERE refresh_token_hash = 'origin'"))
            filled = [tuple(r) for r in await conn.execute(text(times))]
            await conn.execute(
                text("UPDATE auth_sessions SET signed_in_at = NULL WHERE refresh_token_hash = 'live'")
            )
        _alembic(migration_db_url, "upgrade", REVISION)
        async with engine.connect() as conn:
            assert [tuple(r) for r in await conn.execute(text(times))] == filled

        _alembic(migration_db_url, "downgrade", BEFORE)
        async with engine.connect() as conn:
            columns = await conn.scalar(
                text(
                    "SELECT count(*) FROM information_schema.columns"
                    " WHERE table_name = 'auth_sessions' AND column_name = 'signed_in_at'"
                )
            )
        assert columns == 0
    finally:
        await engine.dispose()
