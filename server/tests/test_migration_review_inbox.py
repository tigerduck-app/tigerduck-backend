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
        # Item 3 wrote change 7, which an operator then edited; item 6, a later
        # extraction's replacement of it, waits.
        await conn.execute(text(
            "INSERT INTO semester_terms (code, start_date, end_date)"
            " VALUES ('1151', '2026-09-14', '2027-01-08')"
        ))
        await conn.execute(text(
            "INSERT INTO course_changes (id, term_code, course_no, kind, mode, start_date,"
            " end_date, created_by, updated_by) VALUES (7, '1151', 'CS2001301', 'cancelled',"
            " 'day', '2026-11-05', '2026-11-05', 'lead', 'lead')"
        ))
        await conn.execute(text(
            "UPDATE course_announcement_items SET course_change_id = 7 WHERE id = 3"
        ))
        await conn.execute(text(
            "INSERT INTO course_announcement_items (id, extraction_id, course_no, kind, action,"
            " payload, state, course_change_id, passes_checks) VALUES (6, 1, 'CS2001301',"
            " 'course_change', 'replace', '{\"kind\": \"cancelled\"}', 'pending', 7, false)"
        ))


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
                (6, None, None, "lead", True, 1),
            ]
            waiting = await conn.scalar(text(
                "SELECT reextracted_payload = payload FROM course_announcement_items WHERE id = 6"
            ))
            assert waiting is True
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

        # A second run, after a rollback that kept the schema, changes nothing
        # but item 7: 4.8.1 queued it over change 8, which no item wrote and
        # an operator edited by hand before the rollback.
        _alembic(migration_db_url, "stamp", BEFORE)
        async with engine.begin() as conn:
            await conn.execute(text(
                "INSERT INTO course_changes (id, term_code, course_no, kind, mode, start_date,"
                " end_date, created_by, updated_by) VALUES (8, '1151', 'CS2001301', 'cancelled',"
                " 'day', '2026-11-12', '2026-11-12', 'lead', 'lead')"
            ))
            await conn.execute(text(
                "INSERT INTO course_change_history (change_id, term_code, changed_by, action,"
                " before) VALUES (8, '1151', 'lead', 'edited', '{}')"
            ))
            await conn.execute(text(
                "INSERT INTO course_announcement_items (id, extraction_id, course_no, kind,"
                " action, payload, state, course_change_id, passes_checks) VALUES (7, 1,"
                " 'CS2001301', 'course_change', 'replace', '{\"kind\": \"cancelled\"}',"
                " 'pending', 8, false)"
            ))
        _alembic(migration_db_url, "upgrade", REVISION)
        async with engine.connect() as conn:
            again = (await conn.execute(text(
                "SELECT id, reason_code, edited_by, version FROM course_announcement_items"
                " ORDER BY id"
            ))).all()
            waiting = await conn.scalar(text(
                "SELECT reextracted_payload IS NOT NULL FROM course_announcement_items"
                " WHERE id = 7"
            ))
        assert [tuple(r) for r in again] == [
            (1, "other", None, 1), (2, "duplicate", None, 1), (3, None, "lead", 1),
            (4, None, None, 2), (5, None, None, 1), (6, None, "lead", 1), (7, None, "lead", 2),
        ]
        assert waiting is True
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
            assert reasons == ["The date is a typo.", "duplicate", None, None, None, None, None]
    finally:
        await engine.dispose()
