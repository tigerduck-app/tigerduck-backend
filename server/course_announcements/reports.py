"""What the students' own Moodle notification lists do to the course
announcement poll: a discussion the backend has not read makes its course due
at once, and a list whose newest discussion is the backend's newest puts the
next poll off. Nothing reported is stored as an announcement."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from server.course_announcements.models import CourseAnnouncement, CourseAnnouncementCourse
from server.metrics import observe_moodle_report
from server.syncjobs.models import UserMoodleCourse

# The longest a report puts a course's poll off, from its last read.
HELD_INTERVAL = timedelta(hours=3)
# Between two polls that reports ask for of one course, so invented ids cost
# no more than the poll of an active course does.
CHASE_INTERVAL = timedelta(hours=1)
# Before one discussion is looked for again: it may be one that no holder
# sees, such as a deleted one.
SAME_CHASE_INTERVAL = timedelta(days=1)


async def take_report(
    session: AsyncSession, *, user_id: uuid.UUID, newest: Mapping[int, int], now: datetime
) -> None:
    """Reschedule the student's courses by `newest`, the newest discussion in
    their notification list of each forum. A forum that is no course's news
    forum counts for nothing."""
    state = CourseAnnouncementCourse
    courses = (
        await session.scalars(
            select(state)
            .join(UserMoodleCourse, UserMoodleCourse.moodle_course_id == state.moodle_course_id)
            .where(UserMoodleCourse.user_id == user_id, state.forum_id.in_(list(newest)))
            # As a poll locks the courses it writes (`poller._record_poll`).
            .order_by(state.moodle_course_id)
            .with_for_update(of=state)
        )
    ).all()
    stored = await session.execute(
        select(
            CourseAnnouncement.moodle_course_id, CourseAnnouncement.id, CourseAnnouncement.posted_at
        ).where(
            CourseAnnouncement.term_code.in_({c.term_code for c in courses}),
            CourseAnnouncement.moodle_course_id.in_([c.moodle_course_id for c in courses]),
        )
    )
    posted_at = {(course, key.split("-")[0]): at for course, key, at in stored.tuples()}
    for course in courses:
        discussion = newest[course.forum_id]
        posted = posted_at.get((course.moodle_course_id, str(discussion)))
        change = _chase(course, discussion, now) if posted is None else _hold(course, posted)
        observe_moodle_report("none" if not change else "chase" if posted is None else "hold")
        if change:
            await session.execute(
                update(state)
                .where(state.moodle_course_id == course.moodle_course_id)
                # `updated_at` is when the course was last polled, for the portal.
                .values(**change, updated_at=state.updated_at)
            )


def _chase(
    course: CourseAnnouncementCourse, discussion_id: int, now: datetime
) -> dict[str, object]:
    # Never polled, so already due before every course that was.
    if course.next_due_at is None:
        return {}
    same = course.chased_discussion_id == discussion_id
    wait = SAME_CHASE_INTERVAL if same else CHASE_INTERVAL
    if course.chased_at is not None and now < course.chased_at + wait:
        return {}
    return {
        "chased_discussion_id": discussion_id,
        "chased_at": now,
        "next_due_at": min(now, course.next_due_at),
    }


def _hold(course: CourseAnnouncementCourse, posted_at: datetime) -> dict[str, object]:
    if course.next_due_at is None or course.read_at is None:
        return {}
    chasing = course.chased_at is not None and course.read_at <= course.chased_at
    if chasing or (course.latest_post_at is not None and posted_at < course.latest_post_at):
        return {}
    held = course.read_at + HELD_INTERVAL
    return {"next_due_at": held} if held > course.next_due_at else {}
