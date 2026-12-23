"""The school's course changes as the apps' feed and the class pushes read
them (tigerduck-backend#177): each change with the class days today's
calendar leaves it.

The portal writes the changes (portal/app/routes/course_changes.py) and reads
them with the same rule; the portal image cannot import `server`, so both
take a course from `term_courses` and work the class days out with
`course_class_days`, in the database.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import date

from sqlalchemy import Row, String, bindparam, exists, select, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

from server.academic_calendar.models import CourseChange
from server.i18n import translate

#: The kinds a client reads only when it lists them in the feed's `kinds`;
#: any other client gets each as a note (`as_note`), since released apps drop
#: a change of a kind they do not know.
LISTED_KINDS = frozenset({"assessment", "online"})

_CHANGES = text(
    """
WITH latest AS (
    SELECT semester, course_no, schedule_json FROM term_courses
    WHERE semester = ANY(:terms)
      AND (CAST(:courses AS text[]) IS NULL OR course_no = ANY(:courses))
      -- An array, which the planner applies before it weighs the term's every course.
      AND course_no = ANY(ARRAY(SELECT course_no FROM course_changes WHERE term_code = ANY(:terms)))
)
SELECT c.*, course_class_days(c.term_code, l.schedule_json, c.start_date,
                              c.end_date, c.excluded_weekdays, c.periods) AS class_days,
       ARRAY(SELECT m.weekday FROM course_meetings(l.schedule_json) AS m
             WHERE c.periods IS NULL OR c.periods <@ m.periods) AS meeting_weekdays
FROM course_changes c
LEFT JOIN latest l ON l.semester = c.term_code AND l.course_no = c.course_no
WHERE c.term_code = ANY(:terms)
  AND (CAST(:courses AS text[]) IS NULL OR c.course_no = ANY(:courses))
ORDER BY c.start_date, c.course_no, c.id
"""
).bindparams(
    bindparam("terms", type_=ARRAY(String)), bindparam("courses", type_=ARRAY(String))
)


async def load_course_changes(
    session: AsyncSession,
    terms: Collection[str],
    *,
    course_no: str | None = None,
    courses: Collection[str] | None = None,
) -> Sequence[Row]:
    """The changes of `terms`, by first day; with `course_no`, that course's
    alone, and with `courses`, those courses'. A change whose `class_days`
    are empty stays: a holiday a user put back is a class day for that user."""
    if course_no is not None:
        courses = [course_no]
    if not terms or (courses is not None and not courses):
        return []
    if course_no is not None and not await session.scalar(
        # The send-time check asks once per push; most courses have no change,
        # and this index lookup spares them the scan of the term's rows.
        select(
            exists().where(
                CourseChange.term_code.in_(list(terms)),
                CourseChange.course_no == course_no,
            )
        )
    ):
        return []
    return (
        await session.execute(
            _CHANGES,
            {"terms": list(terms), "courses": None if courses is None else list(courses)},
        )
    ).all()


def meeting_changes(
    changes: Sequence[Row], *, term: str, course_no: str, day: date, period: str
) -> dict[str, Row]:
    """The changes, by kind, to the meeting of `course_no` that starts in
    `period` on `day`; notes left out.

    The portal takes one change of a kind per course, day and period, so a
    kind has at most one here. A change covers the days of its own range the
    course still meets on in its periods, holidays too, so it reaches a holiday
    the user put back; a push on any other holiday is stopped before it asks.
    """
    return {
        change.kind: change
        for change in changes
        if change.kind != "note"
        and change.term_code == term
        and change.course_no == course_no
        and change.start_date <= day <= change.end_date
        and day.isoweekday() not in change.excluded_weekdays
        and day.isoweekday() in change.meeting_weekdays
        and (change.periods is None or period in change.periods)
    }


def as_note(change: Row) -> tuple[str | None, str | None]:
    """The texts of the note an assessment or online change goes out as to a
    client that does not read its kind: the assessment's names, or the online
    class's description, else `course_change_online` in Chinese and English."""
    if change.kind == "online" and change.note_zh is None:
        return (
            translate("course_change_online", "zh-Hant"),
            translate("course_change_online", "en"),
        )
    return change.note_zh, change.note_en
