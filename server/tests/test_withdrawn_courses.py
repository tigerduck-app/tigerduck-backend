"""A course withdrawn from in the second round (二次退選): stored apart from the
enrolled ones, off everything that reads those, and shown as such to the
student's apps alone (`server/sync/withdrawn_courses.py`)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select, text, update

from server.academic_calendar.models import SemesterTerm
from server.db import build_session_factory
from server.push.reminders import ignored_courses
from server.sync.merge import to_clock
from server.sync.models import UserAssignment, UserChangeLog, UserCourse, UserCourseTombstone
from server.syncjobs.models import UserMoodleCourse
from server.tests.test_pen_pal_shared import TERM, assignment, course, paired, read
from server.tests.test_sync_course_roster import _login

pytestmark = pytest.mark.asyncio(loop_scope="session")

MATH, OTHER = "CS3003302", "CS2001301"


def _key(no: str, term: str = TERM) -> str:
    return f"client:{term}:{no}"


def _item(no: str, term: str = TERM) -> dict:
    return {"semester": term, "course_no": no, "course_name": no, "schedule_json": {"3": ["6", "7"]}}


async def _send(client, headers, courses=(), withdrawn=None, *, term=TERM, roster=True, version="v4", **extra) -> dict:
    body = {"courses": [_item(no, term) for no in courses], **extra}
    if roster:
        body["roster_terms"] = [term]
    if withdrawn is not None:
        body["withdrawn_courses"] = [_item(no, term) for no in withdrawn]
    answer = await client.post(f"/{version}/sync/courses/upload", headers=headers, json=body)
    assert answer.status_code == 200, answer.text
    return answer.json()


async def _full(client, headers, version="v4") -> dict[str, tuple[str, bool]]:
    answer = await client.get(f"/{version}/sync/full", headers=headers)
    assert answer.status_code == 200
    return {c["course_key"]: (c["enrollment_status"], c["withdrawn"]) for c in answer.json()["courses"]}


def _db(client):
    return build_session_factory(client.app.state.engine)()


async def _publish(client) -> None:
    today = date.today()
    async with _db(client) as session:
        session.add(SemesterTerm(code=TERM, start_date=today - timedelta(days=60), end_date=today + timedelta(days=60)))
        await session.commit()


# --- What an upload stores ----------------------------------------------------


@pytest.mark.parametrize("version", ["v3", "v4"])
async def test_every_app_reads_a_withdrawn_course_as_dropped_and_a_newer_one_as_withdrawn(client, version) -> None:
    phone = await _login(client)
    await _send(client, phone, [MATH, OTHER], version=version)

    await _send(client, phone, [OTHER], [MATH], version=version)

    for reader in ("v3", "v4"):
        assert await _full(client, phone, reader) == {_key(MATH): ("dropped", True), _key(OTHER): ("enrolled", False)}


async def test_a_course_the_backend_never_had_and_the_terms_only_one_are_stored(client) -> None:
    phone = await _login(client)

    await _send(client, phone, [], [MATH], roster=False)

    assert await _full(client, phone) == {_key(MATH): ("dropped", True)}


async def test_the_other_devices_hear_of_it_once(client) -> None:
    phone = await _login(client)
    await _send(client, phone, [MATH, OTHER])

    async def logged() -> int:
        async with _db(client) as session:
            rows = await session.scalars(select(UserChangeLog.payload))
            return [r["course_key"] for r in rows].count(_key(MATH))

    before = await logged()
    await _send(client, phone, [OTHER], [MATH])
    await _send(client, phone, [OTHER], [MATH])

    assert await logged() == before + 1


async def test_a_roster_from_an_app_that_cannot_tell_takes_no_mark_back(client) -> None:
    phone = await _login(client)
    await _send(client, phone, [OTHER], [MATH])

    # As an app from before the field may read the list: the withdrawn row as any other.
    await _send(client, phone, [MATH, OTHER], version="v3")
    assert (await _full(client, phone))[_key(MATH)] == ("dropped", True)

    # The same list from one that can tell.
    await _send(client, phone, [MATH, OTHER], [])
    assert (await _full(client, phone))[_key(MATH)] == ("enrolled", False)


async def test_a_course_dropped_without_the_mark_is_not_withdrawn(client) -> None:
    phone = await _login(client)
    await _send(client, phone, [MATH, OTHER], [])

    await _send(client, phone, [OTHER], [])

    assert (await _full(client, phone))[_key(MATH)] == ("dropped", False)


async def test_a_roster_of_withdrawn_courses_alone_drops_what_it_leaves_out(client) -> None:
    phone = await _login(client)
    await _send(client, phone, [MATH, OTHER])

    await _send(client, phone, [], [MATH], roster=False)
    assert (await _full(client, phone))[_key(OTHER)] == ("enrolled", False)
    await _send(client, phone, [], [MATH])

    assert await _full(client, phone) == {_key(MATH): ("dropped", True), _key(OTHER): ("dropped", False)}


async def test_a_course_listed_both_ways_is_taken(client) -> None:
    phone = await _login(client)
    await _send(client, phone, [MATH], [MATH])
    assert await _full(client, phone) == {_key(MATH): ("enrolled", False)}


async def test_a_hand_added_course_stays_and_a_hand_add_takes_the_mark_back(client) -> None:
    phone = await _login(client)
    add = [{"course_key": _key(MATH), "hlc": to_clock(datetime.now(UTC) - timedelta(minutes=5))}]
    await _send(client, phone, [OTHER], [MATH])

    await _send(client, phone, [MATH], adds=add, roster=False)
    assert (await _full(client, phone))[_key(MATH)] == ("enrolled", False)

    await _send(client, phone, [OTHER], [MATH])
    assert (await _full(client, phone))[_key(MATH)] == ("enrolled", False)


async def test_a_release_before_the_mark_can_enroll_the_row_again(client) -> None:
    phone = await _login(client)
    await _send(client, phone, [], [MATH], roster=False)
    async with _db(client) as session:
        # A rollback's upload: it knows no `withdrawn` column.
        await session.execute(update(UserCourse).values(enrollment_status="enrolled"))
        await session.commit()

    assert await _full(client, phone) == {_key(MATH): ("enrolled", False)}

    await _send(client, phone, [OTHER])
    assert (await _full(client, phone))[_key(MATH)] == ("dropped", False)


async def test_a_reset_gives_way_to_the_schools_list_and_a_hide_does_not(client) -> None:
    phone = await _login(client)
    await _send(client, phone, [MATH, OTHER])
    async with _db(client) as session:
        user_id = await session.scalar(select(UserCourse.user_id).limit(1))
        for no, reset in ((MATH, True), (OTHER, False)):
            session.add(UserCourseTombstone(
                user_id=user_id, course_key=_key(no), semester=TERM, course_no=no, deleted_by_reset=reset,
            ))
        await session.commit()

    await _send(client, phone, [], [MATH, OTHER], roster=False)

    async with _db(client) as session:
        assert (await session.scalars(select(UserCourseTombstone.course_key))).all() == [_key(OTHER)]


# --- What no longer counts it -------------------------------------------------


@pytest.mark.parametrize("shown", [False, True])
async def test_its_assignments_are_not_reminded_of(client, shown) -> None:
    """Whether the app marks it or, not showing such courses, leaves it out."""
    await _publish(client)
    phone = await _login(client)
    await _send(client, phone, [MATH, OTHER])
    await _send(client, phone, [OTHER], [MATH] if shown else [])
    async with _db(client) as session:
        user_id = await session.scalar(select(UserCourse.user_id).limit(1))
        now = datetime.now(UTC)
        for moodle_id, idnumber in ((1, f"{TERM}{MATH}"), (2, f"{TERM}{OTHER}"), (3, f"1141{MATH}")):
            session.add(UserMoodleCourse(
                user_id=user_id, moodle_course_id=moodle_id, idnumber=idnumber, full_name="", last_seen_at=now,
            ))
        await session.commit()
        assert await ignored_courses(session, {user_id}, now) == {user_id: ({1}, {MATH})}

    # Taken after all, under a row of its own.
    async with _db(client) as session:
        session.add(UserCourse(
            user_id=user_id, semester=TERM, course_key="other", course_no=MATH, course_name=MATH,
        ))
        await session.commit()
        assert await ignored_courses(session, {user_id}, now) == {}


async def test_a_course_dropped_in_an_earlier_term_and_taken_now_is_reminded_of(client) -> None:
    """Its teacher may go on with the earlier term's Moodle course."""
    await _publish(client)
    phone = await _login(client)
    await _send(client, phone, [MATH])
    async with _db(client) as session:
        user_id = await session.scalar(select(UserCourse.user_id).limit(1))
        now = datetime.now(UTC)
        session.add(UserCourse(
            user_id=user_id, semester="1141", course_key=_key(MATH, "1141"), course_no=MATH, course_name=MATH,
            enrollment_status="dropped",
        ))
        session.add(UserMoodleCourse(
            user_id=user_id, moodle_course_id=3, idnumber=f"1141{MATH}", full_name="", last_seen_at=now,
        ))
        await session.commit()
        assert await ignored_courses(session, {user_id}, now) == {}


async def test_an_older_moodle_course_the_term_still_uses_is_found_by_its_assignments(client) -> None:
    """Until the next fetch they stay linked to the term's course the student
    dropped, though the Moodle course names an earlier term."""
    await _publish(client)
    phone = await _login(client)
    await _send(client, phone, [MATH, OTHER])
    await _send(client, phone, [OTHER], [MATH])
    async with _db(client) as session:
        rows = {row.course_no: row for row in await session.scalars(select(UserCourse))}
        user_id, now = rows[MATH].user_id, datetime.now(UTC)
        for moodle_id, no in ((3, MATH), (4, OTHER)):
            session.add(UserMoodleCourse(
                user_id=user_id, moodle_course_id=moodle_id, idnumber=f"1141{no}", full_name="", last_seen_at=now,
            ))
            session.add(UserAssignment(
                user_id=user_id, moodle_course_id=moodle_id, moodle_assignment_id=moodle_id, title="HW",
                course_no=no, user_course_id=rows[no].id, moodle_semester="1141",
            ))
        await session.commit()
        assert await ignored_courses(session, {user_id}, now) == {user_id: ({3}, {MATH})}

        # Taken after all, under a row of its own.
        session.add(UserCourse(
            user_id=user_id, semester=TERM, course_key="other", course_no=MATH, course_name=MATH,
        ))
        await session.commit()
        assert await ignored_courses(session, {user_id}, now) == {}


async def test_a_co_listed_course_is_found_under_any_of_its_numbers(client) -> None:
    await _publish(client)
    phone = await _login(client)
    await _send(client, phone, [OTHER], [MATH])
    other_no = "AS3003302"
    async with _db(client) as session:
        user_id = await session.scalar(select(UserCourse.user_id).limit(1))
        now = datetime.now(UTC)
        session.add(UserMoodleCourse(
            user_id=user_id, moodle_course_id=1, idnumber=f"{TERM}{other_no}", last_seen_at=now,
            full_name=f"1151 {other_no}/{MATH} Discrete Mathematics",
        ))
        await session.commit()
        assert await ignored_courses(session, {user_id}, now) == {user_id: ({1}, {MATH})}

        # Taken under the other department's number: one Moodle course for
        # both, whose assignments an app may have uploaded under either.
        session.add(UserCourse(
            user_id=user_id, semester=TERM, course_key="other", course_no=other_no, course_name=other_no,
        ))
        await session.commit()
        assert await ignored_courses(session, {user_id}, now) == {}


async def test_the_term_course_view_leaves_it_out(client) -> None:
    """The view the course changes and their notifications check against."""
    phone = await _login(client)
    await _send(client, phone, [OTHER], [MATH])
    async with _db(client) as session:
        assert (await session.scalars(text("SELECT course_no FROM term_courses"))).all() == [OTHER]


# --- What a pen pal reads -----------------------------------------------------


async def test_a_pen_pal_reads_nothing_of_it(client) -> None:
    a, b, _, pairing = await paired(client)
    await course(client, a, OTHER)
    before = (await read(client, b, pairing, "class-table")).json()
    left = await course(client, a, MATH, enrollment_status="dropped", withdrawn=True)
    await assignment(client, a, left, 9)

    assert (await read(client, b, pairing, "class-table")).json() == before
    assert before["terms"] == [{"semester": TERM, "courses": [{"course_no": OTHER, "color": None}]}]
