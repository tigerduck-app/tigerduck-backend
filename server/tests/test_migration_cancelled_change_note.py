"""The migration that lets a cancelled course change carry a note, run by
Alembic on a database of its own the way a deploy runs it."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "03d951d0be92"
BEFORE = "fefd80be557b"

_CONSTRAINTS = text(
    "SELECT conname || ' ' || pg_get_constraintdef(oid) FROM pg_constraint"
    " WHERE conrelid = 'course_changes'::regclass"
)
_INSERT = text(
    "INSERT INTO course_changes (id, term_code, course_no, kind, mode, start_date, end_date,"
    " room, start_time, end_time, note_zh, note_en, created_by, updated_by) VALUES (:id,"
    " '1151', 'CS2001301', :kind, 'day', '2026-11-05', '2026-11-05', :room, :start_time,"
    " :end_time, :note_zh, :note_en, 'ops', 'ops')"
)
_ROWS = text("SELECT id, kind, note_zh, note_en FROM course_changes ORDER BY id")

# A row of every kind the production schema holds, each as the old rule allows.
_EVERY_KIND = [
    (1, "cancelled", None, None),
    (2, "room", None, None),
    (3, "start", None, None),
    (4, "end", None, None),
    (5, "assessment", "期中考", "Midterm exam"),
    (6, "online", "同步視訊", None),
    (7, "online", None, None),
    (8, "note", "補課", "Make-up class"),
]


async def _seed(engine: AsyncEngine, rows) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO semester_terms (code, start_date, end_date)"
                " VALUES ('1151', '2026-09-14', '2027-01-08') ON CONFLICT DO NOTHING"
            )
        )
        for change_id, kind, note_zh, note_en in rows:
            await conn.execute(
                _INSERT,
                {
                    "id": change_id, "kind": kind, "note_zh": note_zh, "note_en": note_en,
                    "room": "IB-101" if kind == "room" else None,
                    "start_time": "09:10" if kind == "start" else None,
                    "end_time": "11:00" if kind == "end" else None,
                },
            )


async def _rows(engine: AsyncEngine) -> list[tuple]:
    async with engine.connect() as conn:
        return [tuple(row) for row in (await conn.execute(_ROWS)).all()]


async def _constraints(engine: AsyncEngine) -> set[str]:
    async with engine.connect() as conn:
        return set((await conn.scalars(_CONSTRAINTS)).all())


async def test_upgrade_builds_the_constraints_the_model_declares(
    migration_db_url: str, db_session
) -> None:
    declared = set((await db_session.scalars(_CONSTRAINTS)).all())
    _alembic(migration_db_url, "upgrade", BEFORE)
    engine = create_async_engine(migration_db_url)
    try:
        before = await _constraints(engine)
        # Only the note rule differs.
        assert {d.split(" ", 1)[0] for d in before ^ declared} == {"chk_course_change_note"}

        _alembic(migration_db_url, "upgrade", REVISION)
        assert await _constraints(engine) == declared

        # A second run, after a rollback that kept it, changes nothing.
        _alembic(migration_db_url, "stamp", BEFORE)
        _alembic(migration_db_url, "upgrade", REVISION)
        assert await _constraints(engine) == declared

        _alembic(migration_db_url, "downgrade", BEFORE)
        assert await _constraints(engine) == before
    finally:
        await engine.dispose()


async def test_the_rows_of_every_kind_stay_as_they_are(migration_db_url: str) -> None:
    _alembic(migration_db_url, "upgrade", BEFORE)
    engine = create_async_engine(migration_db_url)
    try:
        await _seed(engine, _EVERY_KIND)

        _alembic(migration_db_url, "upgrade", REVISION)
        assert await _rows(engine) == _EVERY_KIND

        _alembic(migration_db_url, "downgrade", BEFORE)
        assert await _rows(engine) == _EVERY_KIND
    finally:
        await engine.dispose()


async def test_a_downgrade_drops_the_notes_of_cancelled_changes(
    migration_db_url: str,
) -> None:
    _alembic(migration_db_url, "upgrade", BEFORE)
    engine = create_async_engine(migration_db_url)
    try:
        await _seed(engine, _EVERY_KIND)
        _alembic(migration_db_url, "upgrade", REVISION)
        await _seed(
            engine,
            [(100, "cancelled", "錄影授課", "Recorded lecture"), (101, "cancelled", "錄影授課", None)],
        )

        _alembic(migration_db_url, "downgrade", BEFORE)

        assert await _rows(engine) == [
            *_EVERY_KIND, (100, "cancelled", None, None), (101, "cancelled", None, None)
        ]
    finally:
        await engine.dispose()
