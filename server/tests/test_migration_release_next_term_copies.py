"""The migration that turns the hides releases 4.19.1 to 4.28.0 wrote on 1152
courses into removals, run by Alembic on a database of its own the way a deploy runs it."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "d6e1a8c4f2b7"
DOWN_REVISION = "c8d2f5a9b1e4"


async def test_only_the_hides_of_copies_become_removals_and_a_rerun_finds_none(migration_db_url: str) -> None:
    _alembic(migration_db_url, "upgrade", DOWN_REVISION)
    engine = create_async_engine(migration_db_url)
    try:
        async with engine.begin() as conn:
            user_id = await conn.scalar(text("INSERT INTO users DEFAULT VALUES RETURNING id"))
            device_id = await conn.scalar(text(
                "INSERT INTO user_devices (user_id, client_device_id, platform)"
                " VALUES (:u, 'iphone', 'ios') RETURNING id"
            ), {"u": user_id})
            await conn.execute(text(
                "INSERT INTO user_courses (user_id, course_key, semester, course_no, course_name, source)"
                " SELECT :u, 'client:1151:' || no, '1151', no, no, 'ntust_portal'"
                " FROM unnest(ARRAY['CS1', 'CS3', 'CS4', 'CS5']) no"
            ), {"u": user_id})
            tombstone = text(
                "INSERT INTO user_course_tombstones"
                " (user_id, course_key, semester, course_no, deleted_by_device_id, deleted_by_reset, user_added)"
                " VALUES (:u, 'client:' || CAST(:t AS text) || ':' || CAST(:no AS text), :t, :no, :device, :reset, :added)"
            )
            for term, no, device, reset, added in [
                ("1152", "CS1", None, False, False),
                ("1151", "CS2", None, False, False),
                ("1152", "CS2", None, False, False),
                ("1152", "CS3", device_id, False, False),
                ("1152", "CS4", None, True, False),
                ("1152", "CS5", None, False, True),
                ("1152", "CS9", None, False, False),
            ]:
                await conn.execute(tombstone, {
                    "u": user_id, "t": term, "no": no, "device": device, "reset": reset, "added": added,
                })

        _alembic(migration_db_url, "upgrade", REVISION)
        first = await _read(engine)
        # A rollback stamps the database back; the next start upgrades again.
        _alembic(migration_db_url, "stamp", DOWN_REVISION)
        _alembic(migration_db_url, "upgrade", REVISION)
        again = await _read(engine)
    finally:
        await engine.dispose()

    removals, logged, revision = first
    assert removals == ["client:1152:CS1", "client:1152:CS2", "client:1152:CS5"]
    assert [key for key, _ in logged] == ["client:1152:CS1", "client:1152:CS2"]
    assert revision == max(r for _, r in logged)
    assert again == first


async def _read(engine) -> tuple[list[str], list[tuple[str, int]], int]:
    async with engine.connect() as conn:
        removals = (await conn.execute(text(
            "SELECT course_key FROM user_course_tombstones WHERE user_added ORDER BY course_key"
        ))).scalars().all()
        logged = [tuple(r) for r in await conn.execute(text(
            "SELECT entity_id, revision FROM user_change_log ORDER BY entity_id"
        ))]
        revision = await conn.scalar(text("SELECT current_revision FROM user_sync_state"))
    return list(removals), logged, revision
