"""The migration that adds the review inbox's columns, decisions and change
history, run by Alembic on a database of its own the way a deploy runs it."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "c7e5a1f3d9b2"
BEFORE = "b41d7e2c9a53"

_ITEM = text(
    "INSERT INTO course_announcement_items (id, extraction_id, course_no, kind, action, payload,"
    " state, decided_by, decided_at, reason, passes_checks)"
    " VALUES (:id, 1, 'CS2001301', 'course_change', 'add', '{\"kind\": \"cancelled\"}', :state,"
    " CAST(:by AS text), CAST(CAST(:at AS text) AS timestamptz), CAST(:reason AS text), false)"
)

# id, state, decided_by, reason
_ITEMS = [
    (1, "rejected", "ops", "The date is a typo."),
    (2, "rejected", "ops", None),
    (3, "edited", "lead", None),
    (4, "pending", None, None),
    (5, "approved", "ops", None),
]


async def _seed(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.execute(text(
            "INSERT INTO course_announcements (id, term_code, moodle_course_id, course_codes,"
            " raw_subject, raw_message, subject, posted_at, modified_at, group_id,"
            " has_attachment) VALUES ('101-901', '1151', 7001, '{CS2001301}', 'Invented',"
            " 'Invented', 'Invented', now(), now(), -1, false)"
        ))
        await conn.execute(text(
            "INSERT INTO course_announcement_extractions (id, announcement_id, version, status)"
            " VALUES (1, '101-901', now(), 'done')"
        ))
        for item_id, state, by, reason in _ITEMS:
            at = "2026-11-20 10:00+08" if by else None
            await conn.execute(
                _ITEM, {"id": item_id, "state": state, "by": by, "at": at, "reason": reason}
            )


async def _tables(engine: AsyncEngine) -> set[str]:
    async with engine.connect() as conn:
        return set((await conn.scalars(text(
            "SELECT tablename FROM pg_tables WHERE tablename IN"
            " ('course_announcement_item_decisions', 'course_change_history')"
        ))).all())


async def _decisions(engine: AsyncEngine) -> list[tuple]:
    async with engine.connect() as conn:
        rows = (await conn.execute(text(
            "SELECT item_id, decided_by, action, reason_code, note, payload IS NOT NULL"
            " FROM course_announcement_item_decisions ORDER BY item_id"
        ))).all()
    return [tuple(r) for r in rows]


async def test_the_upgrade_keeps_reasons_and_edits_and_the_downgrade_undoes_it(
    migration_db_url: str,
) -> None:
    _alembic(migration_db_url, "upgrade", BEFORE)
    engine = create_async_engine(migration_db_url)
    try:
        await _seed(engine)

        _alembic(migration_db_url, "upgrade", REVISION)

        async with engine.begin() as conn:
            rows = (await conn.execute(text(
                "SELECT id, reason_code, note, edited_by, edited_at IS NOT NULL, version"
                " FROM course_announcement_items ORDER BY id"
            ))).all()
            assert [tuple(r) for r in rows] == [
                (1, "other", "The date is a typo.", None, False, 1),
                (2, None, None, None, False, 1),
                (3, None, None, "lead", True, 1),
                (4, None, None, None, False, 1),
                (5, None, None, None, False, 1),
            ]
            await conn.execute(text(
                "UPDATE course_announcement_items SET checks = '{}' WHERE id = 4"
            ))
            await conn.execute(text(
                "UPDATE course_announcement_items SET updated_at = now() WHERE id = 3"
            ))
            # A rejection made after the upgrade keeps no reason.
            await conn.execute(text(
                "UPDATE course_announcement_items SET reason_code = 'duplicate' WHERE id = 2"
            ))
            versions = (await conn.scalars(text(
                "SELECT version FROM course_announcement_items WHERE id IN (3, 4) ORDER BY id"
            ))).all()
            assert versions == [1, 2]
        assert await _tables(engine) == {
            "course_announcement_item_decisions", "course_change_history",
        }
        decisions = [
            (1, "ops", "rejected", "other", "The date is a typo.", False),
            (2, "ops", "rejected", None, None, False),
            (5, "ops", "approved", None, None, True),
        ]
        assert await _decisions(engine) == decisions

        # A second run, after a rollback that kept the schema, changes nothing.
        _alembic(migration_db_url, "stamp", BEFORE)
        _alembic(migration_db_url, "upgrade", REVISION)
        async with engine.connect() as conn:
            again = (await conn.execute(text(
                "SELECT id, reason_code, edited_by, version FROM course_announcement_items"
                " ORDER BY id"
            ))).all()
        assert [tuple(r) for r in again] == [
            (1, "other", None, 1), (2, "duplicate", None, 1), (3, None, "lead", 1),
            (4, None, None, 2), (5, None, None, 1),
        ]
        assert await _decisions(engine) == decisions

        _alembic(migration_db_url, "downgrade", BEFORE)

        assert await _tables(engine) == set()
        async with engine.begin() as conn:
            # The trigger went with the column it raised.
            await conn.execute(text(
                "UPDATE course_announcement_items SET checks = NULL WHERE id = 4"
            ))
            reasons = (await conn.scalars(text(
                "SELECT reason FROM course_announcement_items ORDER BY id"
            ))).all()
            assert reasons == ["The date is a typo.", "duplicate", None, None, None]
    finally:
        await engine.dispose()
