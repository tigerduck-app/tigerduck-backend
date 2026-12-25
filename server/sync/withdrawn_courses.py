"""The courses a student withdrew from in the second round (二次退選).

Course selection keeps such a course on its list to the end of the term, marked
as withdrawn from, and the apps show it so on the class table. Its row is
`dropped` like that of any course the student left, which is what every reader
of enrolled rows and every released app takes off the class table, and holds
`withdrawn` beside the status: an app from before the mark reads a status it
does not know as enrolled.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import Row, delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from server.sync import course_rows
from server.sync.models import CourseSource, EnrollmentStatus, UserCourse, UserCourseTombstone


def is_withdrawn(course: UserCourse | Row) -> bool:
    """Whether the student withdrew from `course`. Both columns, as a release
    from before the mark enrolls a row again without clearing it."""
    return bool(course.withdrawn) and course.enrollment_status == EnrollmentStatus.dropped.value


async def store(
    session: AsyncSession,
    user_id: uuid.UUID,
    device_id: uuid.UUID | None,
    courses: Sequence,
    now: datetime,
) -> set[str]:
    """Stores `courses`, upload items the school's list marks as withdrawn
    from. Answers the keys whose mark is new.

    A course the student added by hand stays as it is. A hidden one is stored
    beside the record of hiding it, which keeps it off every class table, so
    that its assignments are not reminded of. A reset does not outlast the
    school's list, as in `upload_courses`. The caller holds the user's sync
    lock.
    """
    items = {f"client:{c.semester}:{c.course_no}": c for c in courses}
    if not items:
        return set()
    stored = {
        row.course_key: row
        for row in await session.scalars(
            select(UserCourse).where(UserCourse.user_id == user_id, UserCourse.course_key.in_(items))
        )
    }
    for key, row in stored.items():
        if row.source == CourseSource.user_added.value or row.added_at is not None:
            del items[key]
    if not items:
        return set()
    await session.execute(
        delete(UserCourseTombstone).where(
            UserCourseTombstone.user_id == user_id,
            UserCourseTombstone.course_key.in_(items),
            UserCourseTombstone.deleted_by_reset.is_(True),
        )
    )
    mark = {"enrollment_status": EnrollmentStatus.dropped.value, "withdrawn": True}
    for item in items.values():
        await course_rows.upsert(
            session, user_id, device_id, item, now,
            new={"source": CourseSource.ntust_portal.value, **mark}, known=mark,
        )
    return {key for key in items if key not in stored or not is_withdrawn(stored[key])}
