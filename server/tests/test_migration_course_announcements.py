"""The migration that adds the course announcement tables and
`course_changes.source_announcement_id`, run by Alembic on a database of its
own the way a deploy runs it."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "22370b5daa3b"
BEFORE = "bbb33844e87e"

_TABLES = (
    "user_moodle_courses",
    "course_announcement_courses",
    "course_announcements",
    "course_announcement_extractions",
    "course_announcement_items",
)

# Columns with their defaults, constraints and indexes as Postgres reports them.
_SHAPE = text(
    """
    SELECT c.relname || ' ' || a.attname || ' ' || format_type(a.atttypid, a.atttypmod)
           || CASE WHEN a.attnotnull THEN ' not null' ELSE '' END
           || coalesce(' default ' || pg_get_expr(d.adbin, d.adrelid), '')
    FROM pg_attribute a
    JOIN pg_class c ON c.oid = a.attrelid
    LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
    WHERE c.relname = ANY(:tables) AND c.relkind = 'r' AND a.attnum > 0
      AND NOT a.attisdropped
    UNION ALL
    SELECT c.relname || ' ' || conname || ' ' || pg_get_constraintdef(p.oid)
    FROM pg_constraint p JOIN pg_class c ON c.oid = p.conrelid
    WHERE c.relname = ANY(:tables)
    UNION ALL
    SELECT indexdef FROM pg_indexes WHERE tablename = ANY(:tables)
    """
).bindparams(tables=[*_TABLES, "course_changes"])

# Later migrations replace these checks: fefd80be557b those of course_changes,
# 985325bf4826 those of course_announcements; c7e5a1f3d9b2 adds the review
# inbox's columns to the items, e7c2a9d4f6b1 the reports' to the courses.
_LATER = (
    "chk_course_change_kind",
    "chk_course_change_note",
    "chk_course_announcement_route",
    "chk_course_announcement_classified",
    "ix_course_announcements_discussion",
    *(
        f"course_announcement_items {column} "
        for column in (
            "reason_code", "note", "handled_manually", "version", "edited_by", "edited_at",
            "reextracted_payload", "deleted_change_id",
        )
    ),
    *(
        f"course_announcement_courses {column} "
        for column in ("read_at", "chased_discussion_id", "chased_at")
    ),
)


def _now(shapes) -> set[str]:
    return {shape for shape in shapes if not any(name in shape for name in _LATER)}


_LEFT = text(
    "SELECT count(*) FROM pg_class WHERE relname = ANY(:tables) AND relkind = 'r'"
).bindparams(tables=list(_TABLES))

_SOURCE_COLUMN = text(
    "SELECT count(*) FROM information_schema.columns"
    " WHERE table_name = 'course_changes' AND column_name = 'source_announcement_id'"
)


async def test_upgrade_builds_the_tables_the_models_declare(
    migration_db_url: str, db_session
) -> None:
    declared = _now((await db_session.scalars(_SHAPE)).all())
    assert any("source_announcement_id" in shape for shape in declared)
    assert any("ux_course_announcement_extractions_live" in shape for shape in declared)
    _alembic(migration_db_url, "upgrade", REVISION)
    engine = create_async_engine(migration_db_url)
    try:
        async with engine.connect() as conn:
            assert _now((await conn.scalars(_SHAPE)).all()) == declared

        # A second run, after a rollback that kept the tables, changes nothing.
        _alembic(migration_db_url, "stamp", BEFORE)
        _alembic(migration_db_url, "upgrade", REVISION)
        async with engine.connect() as conn:
            assert _now((await conn.scalars(_SHAPE)).all()) == declared

        _alembic(migration_db_url, "downgrade", BEFORE)
        async with engine.connect() as conn:
            assert await conn.scalar(_LEFT) == 0
            assert await conn.scalar(_SOURCE_COLUMN) == 0
    finally:
        await engine.dispose()


async def test_one_unfinished_extraction_per_version(db_session) -> None:
    await db_session.execute(
        text(
            "INSERT INTO course_announcements (id, term_code, moodle_course_id, raw_subject,"
            " raw_message, subject, posted_at, modified_at, group_id, has_attachment)"
            " VALUES ('1-2', '1151', 7, 'Invented', '<p>Invented</p>', 'Invented', now(),"
            " now(), -1, false)"
        )
    )
    version = await db_session.scalar(
        text("SELECT modified_at FROM course_announcements WHERE id = '1-2'")
    )
    insert = text(
        "INSERT INTO course_announcement_extractions (announcement_id, version, status)"
        " VALUES ('1-2', :version, :status)"
        " ON CONFLICT (announcement_id, version) WHERE status IN ('queued', 'running')"
        " DO NOTHING RETURNING id"
    )
    assert await db_session.scalar(insert, {"version": version, "status": "queued"})
    assert await db_session.scalar(insert, {"version": version, "status": "queued"}) is None
    assert await db_session.scalar(insert, {"version": version, "status": "done"})
    assert await db_session.scalar(insert, {"version": version, "status": "failed"})
    await db_session.rollback()


async def test_an_announcement_keeps_its_raw_post_exactly_while_unclassified(db_session) -> None:
    insert = text(
        "INSERT INTO course_announcements (id, term_code, moodle_course_id, raw_subject,"
        " raw_message, subject, text, scores, labels, route, posted_at, modified_at,"
        " group_id, has_attachment)"
        " VALUES ('1-2', '1151', 7, :raw, :raw, 'Invented', :text, CAST(:scores AS jsonb),"
        " :labels, :route, now(), now(), -1, false)"
    )
    classified = {"text": "Invented", "scores": "{}", "labels": []}
    refused = [
        {"raw": None, "route": "unclassified", "text": None, "scores": None, "labels": None},
        {"raw": "<p>Invented</p>", "route": "sent", **classified},
        {"raw": None, "route": "not_sent", **classified, "text": None},
    ]
    for values in refused:
        with pytest.raises(IntegrityError):
            async with db_session.begin_nested():
                await db_session.execute(insert, values)
    await db_session.execute(insert, {"raw": None, "route": "sent", **classified})
    await db_session.rollback()
