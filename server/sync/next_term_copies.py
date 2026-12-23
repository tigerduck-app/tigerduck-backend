"""School course rows of the next term that repeat a course number of the
term in session.

From 2026-12-21 the course-selection site lists the term in session on its
first list page (ChooseList/D01) and the next term on a page of its own
(ChooseList/D03), while the term it marks open for selection is the next
one. Apps released before then read the first page for the open term, so
they file the term in session's courses under the next term; course
numbers the next term also offers then show with its times.

A school row of the next term whose course number the user holds in the
term in session is refused, and a tombstone takes its place: every app
hides a course a tombstone names, including the apps that keep reading the
first page. A course added by hand is never refused.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import datetime, timedelta

from sqlalchemy import delete, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from server.academic_calendar.terms import current_term_code
from server.sync.changelog import append_change
from server.sync.models import (
    ChangeEntityType,
    CourseSource,
    UserCourse,
    UserCourseTombstone,
    UserSyncState,
)
from server.sync.withdrawn_courses import withdrawn_rows


def next_regular_term(code: str) -> str | None:
    """The fall or spring term after a fall or spring term: 1151 -> 1152,
    1152 -> 1161. None for a summer term or a code of another shape."""
    year, season = code[:3], code[3:]
    if not year.isdigit() or season not in ("1", "2"):
        return None
    return f"{year}2" if season == "1" else f"{int(year) + 1:03d}1"


async def refuse(
    session: AsyncSession,
    user_id: uuid.UUID,
    courses: Iterable,
    *,
    by_hand: set[str],
    now: datetime,
    state: UserSyncState,
    withdrawn: Iterable = (),
) -> set[str]:
    """The keys of `courses` that copy the term in session into the next
    term, each tombstoned and its stored row, if any, deleted. `courses`
    are upload items (`semester`, `course_no`); keys in `by_hand`, and
    courses stored as added by hand, stay. So does a course the student
    withdrew from this term, by its row or `withdrawn`, upload items too: they
    may take it again next term, so what hid it there as a copy goes too."""
    current = await current_term_code(session, now)
    upcoming = next_regular_term(current) if current else None
    if upcoming is None:
        return set()
    await _release(
        session, user_id, {f"client:{upcoming}:{c.course_no}" for c in withdrawn if c.semester == current}, state
    )
    courses = list(courses)
    asked = {
        c.course_no for c in courses
        if c.semester == upcoming and f"client:{upcoming}:{c.course_no}" not in by_hand
    }
    if not asked:
        return set()
    # The term in session as the user holds it: this upload's courses, the
    # stored rows and the courses hidden there, which have no row.
    held = asked & {c.course_no for c in courses if c.semester == current}
    for model in (UserCourse, UserCourseTombstone):
        held |= set((await session.scalars(
            select(model.course_no).where(
                model.user_id == user_id, model.semester == current, model.course_no.in_(asked)
            )
        )).all())
    held -= {c.course_no for c in withdrawn if c.semester == current}
    held -= set((await session.scalars(
        select(UserCourse.course_no).where(
            UserCourse.user_id == user_id, UserCourse.semester == current, withdrawn_rows()
        )
    )).all())
    held -= set((await session.scalars(
        select(UserCourse.course_no).where(
            UserCourse.user_id == user_id,
            UserCourse.semester == upcoming,
            UserCourse.course_no.in_(held),
            or_(UserCourse.source == CourseSource.user_added.value, UserCourse.added_at.is_not(None)),
        )
    )).all())
    if not held:
        return set()
    keys = {f"client:{upcoming}:{no}" for no in held}
    gone = set((await session.scalars(
        delete(UserCourse)
        .where(UserCourse.user_id == user_id, UserCourse.course_key.in_(keys))
        .returning(UserCourse.course_key)
    )).all())
    # A reset or a removal hides nothing on the device that made it, and
    # released apps read only the last 30 days' tombstones
    # (`routes/sync/snapshot.py`).
    marker = {"deleted_at": now, "deleted_by_reset": False, "user_added": False, "deleted_by_device_id": None}
    marked = set((await session.scalars(
        pg_insert(UserCourseTombstone)
        .values([
            {"user_id": user_id, "course_key": f"client:{upcoming}:{no}", "semester": upcoming,
             "course_no": no, **marker}
            for no in sorted(held)
        ])
        .on_conflict_do_update(
            index_elements=["user_id", "course_key"],
            set_=marker,
            where=or_(
                UserCourseTombstone.deleted_by_reset,
                UserCourseTombstone.user_added,
                UserCourseTombstone.deleted_at < now - timedelta(days=30),
            ),
        )
        .returning(UserCourseTombstone.course_key)
    )).all())
    # No device: the uploading app has to read the tombstone as well.
    for key in sorted(gone | marked):
        await append_change(
            session,
            user_id=user_id,
            entity_type=ChangeEntityType.course.value,
            entity_id=key,
            operation="delete",
            payload={"course_key": key},
            locked_state=state,
        )
    return keys


async def _release(session: AsyncSession, user_id: uuid.UUID, keys: set[str], state: UserSyncState) -> None:
    """Deletes the tombstones `refuse` left at `keys`, which name no device.
    One of the user's own names theirs and stays, until they remove that device."""
    if not keys:
        return
    released = (await session.scalars(
        delete(UserCourseTombstone)
        .where(
            UserCourseTombstone.user_id == user_id,
            UserCourseTombstone.course_key.in_(keys),
            UserCourseTombstone.deleted_by_device_id.is_(None),
            UserCourseTombstone.deleted_by_reset.is_(False),
            UserCourseTombstone.user_added.is_(False),
        )
        .returning(UserCourseTombstone.course_key)
    )).all()
    for key in sorted(released):
        await append_change(
            session,
            user_id=user_id,
            entity_type=ChangeEntityType.course.value,
            entity_id=key,
            operation="upsert",
            payload={"course_key": key},
            locked_state=state,
        )


# The rows the apps filed under 1152 before this module refused them, as
# `refuse` treats them. A rerun finds none.
COPIES_1152_DELETE = text("""
WITH copies AS (
    DELETE FROM user_courses c
    WHERE c.semester = '1152'
      AND c.source = 'ntust_portal'
      AND c.added_at IS NULL
      AND (
          EXISTS (
              SELECT 1 FROM user_courses p
              WHERE p.user_id = c.user_id AND p.semester = '1151' AND p.course_no = c.course_no
          )
          OR EXISTS (
              SELECT 1 FROM user_course_tombstones p
              WHERE p.user_id = c.user_id AND p.semester = '1151' AND p.course_no = c.course_no
          )
      )
    RETURNING c.user_id, c.course_key, c.semester, c.course_no
), marked AS (
    INSERT INTO user_course_tombstones (user_id, course_key, semester, course_no, deleted_at)
    SELECT user_id, course_key, semester, course_no, now() FROM copies
    ON CONFLICT (user_id, course_key) DO UPDATE
    SET deleted_at = now(), deleted_by_reset = false, user_added = false, deleted_by_device_id = NULL
    WHERE user_course_tombstones.deleted_by_reset OR user_course_tombstones.user_added
    RETURNING user_id, course_key
), logged AS (
    INSERT INTO user_change_log (user_id, entity_type, entity_id, operation, payload)
    SELECT user_id, 'course', course_key, 'delete', jsonb_build_object('course_key', course_key)
    FROM copies
    RETURNING user_id, revision
)
INSERT INTO user_sync_state (user_id, current_revision)
SELECT user_id, max(revision) FROM logged GROUP BY user_id
ON CONFLICT (user_id) DO UPDATE
SET current_revision = GREATEST(user_sync_state.current_revision, EXCLUDED.current_revision)
""")
