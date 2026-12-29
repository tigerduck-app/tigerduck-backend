"""`POST /v4/moodle/reports`: what a student's notification list does to the
next poll of each of their courses."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select

from server.auth.models import User
from server.course_announcements.models import CourseAnnouncement, CourseAnnouncementCourse
from server.course_announcements.reports import take_report
from server.feature_flags import PREFIX
from server.syncjobs.models import UserMoodleCourse
from server.system_settings import SystemSetting
from server.tests.test_api_v4 import bearer, login

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 11, 16, 2, 0, tzinfo=UTC)
READ = NOW - timedelta(minutes=40)
DUE = READ + timedelta(hours=1)
COURSE, FORUM = 7001, 501
REPORTS = "/v4/moodle/reports"


@pytest_asyncio.fixture(loop_scope="session")
async def student(db_session) -> User:
    user = User(student_id="B11015001")
    db_session.add(user)
    await db_session.flush()
    return await _enrol(db_session, user)


async def _enrol(db_session, user: User) -> User:
    """In a course read 40 minutes ago, whose newest discussion is 20."""
    db_session.add_all([
        UserMoodleCourse(
            user_id=user.id, moodle_course_id=COURSE, idnumber="1151CS2006301",
            full_name="Data Structures", last_seen_at=NOW,
        ),
        CourseAnnouncementCourse(
            moodle_course_id=COURSE, term_code="1151", forum_id=FORUM,
            latest_post_at=NOW - timedelta(days=1), read_at=READ, next_due_at=DUE,
        ),
        _announcement(10, NOW - timedelta(days=3)),
        _announcement(20, NOW - timedelta(days=1)),
    ])
    await db_session.commit()
    return user


def _announcement(discussion: int, at: datetime, course: int = COURSE) -> CourseAnnouncement:
    return CourseAnnouncement(
        id=f"{discussion}-{discussion + 900}", term_code="1151", moodle_course_id=course,
        raw_subject="Quiz", raw_message="Quiz", subject="Quiz", posted_at=at, modified_at=at,
        group_id=-1, has_attachment=False,
    )


async def _state(db_session) -> CourseAnnouncementCourse:
    return await db_session.get(CourseAnnouncementCourse, COURSE, populate_existing=True)


async def _set(db_session, **values) -> None:
    state = await _state(db_session)
    for name, value in values.items():
        setattr(state, name, value)
    await db_session.commit()


async def _report(
    db_session, user: User, newest: int, *, forum: int = FORUM, now: datetime = NOW
) -> datetime | None:
    """Report `newest` as the forum's newest discussion and return when the
    course is due."""
    await take_report(db_session, user_id=user.id, newest={forum: newest}, now=now)
    await db_session.commit()
    return (await _state(db_session)).next_due_at


async def test_a_discussion_the_backend_has_not_read_makes_the_course_due_now(
    db_session, student
) -> None:
    assert await _report(db_session, student, 30) == NOW


async def test_a_list_ending_at_the_newest_discussion_holds_the_poll_to_3_hours(
    db_session, student
) -> None:
    polled = (await _state(db_session)).updated_at

    assert await _report(db_session, student, 20) == READ + timedelta(hours=3)
    assert (await _state(db_session)).updated_at == polled


async def test_reports_never_hold_past_3_hours_from_the_last_read(db_session, student) -> None:
    for minutes in (0, 60, 170):
        due = await _report(db_session, student, 20, now=NOW + timedelta(minutes=minutes))
        assert due == READ + timedelta(hours=3)


async def test_a_hold_never_brings_a_quiet_course_forward(db_session, student) -> None:
    quiet = READ + timedelta(hours=12)
    await _set(db_session, latest_post_at=NOW - timedelta(days=30), next_due_at=quiet)

    assert await _report(db_session, student, 20) == quiet


@pytest.mark.parametrize(
    ("newest", "forum"), [(10, FORUM), (20, 999), (30, 999)],
    ids=["older", "other-forum", "new-in-other-forum"],
)
async def test_a_list_that_says_nothing_of_the_newest_discussion_changes_nothing(
    db_session, student, newest, forum
) -> None:
    assert await _report(db_session, student, newest, forum=forum) == DUE


async def test_another_courses_announcement_is_not_this_courses(db_session, student) -> None:
    db_session.add(_announcement(40, NOW, course=7002))
    await db_session.commit()

    assert await _report(db_session, student, 40) == NOW


async def test_a_student_moves_only_their_own_courses(db_session, student) -> None:
    other = User(student_id="B11015002")
    db_session.add(other)
    await db_session.commit()

    assert await _report(db_session, other, 30) == DUE


async def test_invented_ids_make_a_course_due_once_an_hour_and_hide_no_real_one(
    db_session, student
) -> None:
    await _report(db_session, student, 2**62)
    read, due = NOW + timedelta(minutes=1), NOW + timedelta(hours=12)
    await _set(db_session, read_at=read, next_due_at=due)

    assert await _report(db_session, student, 2**62 + 1, now=NOW + timedelta(minutes=59)) == due
    later = NOW + timedelta(hours=1)
    assert await _report(db_session, student, 30, now=later) == later


async def test_a_discussion_no_holder_sees_is_looked_for_once_a_day(db_session, student) -> None:
    await _report(db_session, student, 30)
    due = NOW + timedelta(days=3)
    await _set(db_session, read_at=NOW + timedelta(minutes=1), next_due_at=due)

    assert await _report(db_session, student, 30, now=NOW + timedelta(hours=23)) == due
    tomorrow = NOW + timedelta(days=1)
    assert await _report(db_session, student, 30, now=tomorrow) == tomorrow


async def test_a_course_waiting_for_a_reported_discussion_is_not_held(db_session, student) -> None:
    await _report(db_session, student, 30)

    assert await _report(db_session, student, 20, now=NOW + timedelta(minutes=1)) == NOW


async def test_a_hold_leaves_the_retry_of_a_failed_poll(db_session, student) -> None:
    retry = DUE + timedelta(minutes=15)
    await _set(db_session, next_due_at=retry)

    assert await _report(db_session, student, 20) == retry


@pytest.mark.parametrize("newest", [20, 30])
async def test_a_course_never_polled_stays_first_in_line(db_session, student, newest) -> None:
    await _set(db_session, read_at=None, next_due_at=None)

    assert await _report(db_session, student, newest) is None


# --- The route -----------------------------------------------------------------

NEW = {"forum_id": FORUM, "discussion_id": 30}
READ_ONES = [{"forum_id": FORUM, "discussion_id": n} for n in (10, 20)]


@pytest_asyncio.fixture(loop_scope="session")
async def headers(client, db_session) -> dict[str, str]:
    signed_in = bearer(await login(client))
    await _enrol(db_session, await db_session.scalar(select(User)))
    return signed_in


async def _turn_on(db_session) -> None:
    await db_session.merge(
        SystemSetting(key=f"{PREFIX}moodle_reports", value={"enabled": True, "percent": 100})
    )
    await db_session.commit()


async def test_a_report_reaches_the_poll(client, db_session, headers) -> None:
    await _turn_on(db_session)

    body = {"discussions": [READ_ONES[1], NEW, READ_ONES[0]]}

    answer = await client.post(REPORTS, headers=headers, json=body)

    assert (answer.status_code, answer.content) == (204, b"")
    assert (await _state(db_session)).chased_discussion_id == 30


async def test_a_report_without_the_flag_or_a_session_is_refused(
    client, db_session, headers
) -> None:
    off = await client.post(REPORTS, headers=headers, json={"discussions": [NEW]})
    signed_out = await client.post(REPORTS, json={"discussions": [NEW]})

    assert (off.status_code, off.json()["error"]) == (403, "not_enabled")
    assert signed_out.status_code == 401
    assert (await _state(db_session)).chased_discussion_id is None


@pytest.mark.parametrize(
    "discussions",
    [
        [NEW] * 51,
        [NEW | {"discussion_id": 2**63}],
        [NEW | {"discussion_id": 0}],
        [NEW | {"discussion_id": "30"}],
        [NEW | {"subject": "Quiz moved"}],
    ],
    ids=["too-many", "past-bigint", "zero", "text", "announcement-text"],
)
async def test_only_a_short_list_of_ids_is_taken(client, db_session, headers, discussions) -> None:
    await _turn_on(db_session)

    answer = await client.post(REPORTS, headers=headers, json={"discussions": discussions})

    assert answer.status_code == 422
    assert (await db_session.scalar(select(CourseAnnouncementCourse.chased_discussion_id))) is None
