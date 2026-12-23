"""A course withdrawn from in the second round (二次退選): stored apart from the
enrolled ones, off everything that reads those, and shown as such to the
student's apps and pen pals (`server/sync/withdrawn_courses.py`)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select, text, update

from server.academic_calendar.models import SemesterTerm
from server.db import build_session_factory
from server.push.reminders import ignored_courses
from server.sync.merge import to_clock
from server.sync.models import UserChangeLog, UserCourse, UserCourseTombstone
from server.syncjobs.models import UserMoodleCourse
from server.tests.test_pen_pal_shared import TERM, assignment, course, paired, read, tombstone
from server.tests.test_sync_course_roster import _login

pytestmark = pytest.mark.asyncio(loop_scope="session")

NEXT = "1152"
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

    # As every released app reads the list: the withdrawn row as any other.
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


@pytest.mark.parametrize("hidden", [False, True])
async def test_the_course_can_be_taken_again_next_term(client, hidden) -> None:
    await _publish(client)
    phone = await _login(client)
    await _send(client, phone, [MATH, OTHER])
    if hidden:
        gone = await client.delete(f"/v4/sync/courses/{_key(MATH)}?age_ms=0&kind=hide", headers=phone)
        assert gone.status_code == 200, gone.text
    await _send(client, phone, [OTHER], [MATH])

    answer = await _send(client, phone, [MATH, OTHER], term=NEXT)

    # The course still taken is a copy of this term's, as before.
    assert answer["accepted_keys"] == [_key(MATH, NEXT)]


@pytest.mark.parametrize("hidden", [False, True])
async def test_a_course_refused_next_term_before_its_withdrawal_can_be_taken_there(client, hidden) -> None:
    await _publish(client)
    phone = await _login(client)
    await _send(client, phone, [MATH, OTHER])
    await _send(client, phone, [MATH, OTHER], term=NEXT)
    if hidden:
        gone = await client.delete(f"/v4/sync/courses/{_key(MATH, NEXT)}?age_ms=0&kind=hide", headers=phone)
        assert gone.status_code == 200, gone.text

    await _send(client, phone, [OTHER], [MATH])
    async with _db(client) as session:
        left = set((await session.scalars(select(UserCourseTombstone.course_key))).all())
    answer = await _send(client, phone, [MATH, OTHER], term=NEXT)

    # The user's own hide of it stays, as does the copy of the course still taken.
    assert left == ({_key(MATH, NEXT), _key(OTHER, NEXT)} if hidden else {_key(OTHER, NEXT)})
    assert answer["accepted_keys"] == ([] if hidden else [_key(MATH, NEXT)])


async def test_an_upload_of_both_terms_reads_its_own_withdrawal(client) -> None:
    await _publish(client)
    phone = await _login(client)
    await _send(client, phone, [MATH])

    answer = await client.post("/v4/sync/courses/upload", headers=phone, json={
        "courses": [_item(MATH, NEXT)], "withdrawn_courses": [_item(MATH)], "roster_terms": [NEXT],
    })

    assert answer.json()["accepted_keys"] == [_key(MATH, NEXT)]


async def test_its_assignments_are_not_reminded_of(client) -> None:
    await _publish(client)
    phone = await _login(client)
    await _send(client, phone, [OTHER], [MATH])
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

        # Taken under the other department's number: one Moodle course for both.
        session.add(UserCourse(
            user_id=user_id, semester=TERM, course_key="other", course_no=other_no, course_name=other_no,
        ))
        await session.commit()
        assert await ignored_courses(session, {user_id}, now) == {user_id: (set(), {MATH})}


async def test_the_term_course_view_leaves_it_out(client) -> None:
    """The view the course changes and their notifications check against."""
    phone = await _login(client)
    await _send(client, phone, [OTHER], [MATH])
    async with _db(client) as session:
        assert (await session.scalars(text("SELECT course_no FROM term_courses"))).all() == [OTHER]


# --- What a pen pal reads -----------------------------------------------------


async def test_a_pen_pal_reads_it_apart_from_the_courses_taken(client) -> None:
    a, b, _, pairing = await paired(client)
    await course(client, a, OTHER, colour="#112233")
    before = (await read(client, b, pairing, "class-table")).json()
    # As before the mark, for a student who withdrew from nothing.
    assert before["terms"] == [{"semester": TERM, "courses": [{"course_no": OTHER, "color": "#112233"}]}]

    left = await course(client, a, MATH, colour="#445566", enrollment_status="dropped", withdrawn=True)
    await course(client, a, "CS1001301", enrollment_status="dropped")
    await assignment(client, a, left, 9)
    after = (await read(client, b, pairing, "class-table")).json()

    assert after["terms"] == [{
        "semester": TERM,
        "courses": [{"course_no": OTHER, "color": "#112233"}],
        "withdrawn": [{"course_no": MATH, "color": "#445566"}],
    }]
    assert after["version"] != before["version"]


async def test_a_hidden_withdrawn_course_reaches_no_pen_pal_and_one_taken_as_well_is_taken(client) -> None:
    a, b, _, pairing = await paired(client)
    await course(client, a, MATH, enrollment_status="dropped", withdrawn=True)
    await tombstone(client, a, MATH)
    await course(client, a, OTHER, enrollment_status="dropped", withdrawn=True)
    await course(client, a, OTHER, key="moodle:7")

    terms = (await read(client, b, pairing, "class-table")).json()["terms"]

    assert terms == [{"semester": TERM, "courses": [{"course_no": OTHER, "color": None}]}]


async def test_a_term_of_withdrawn_courses_alone_is_a_term(client) -> None:
    a, b, _, pairing = await paired(client)
    await course(client, a, MATH, enrollment_status="dropped", withdrawn=True)

    terms = (await read(client, b, pairing, "class-table")).json()["terms"]

    assert terms == [{"semester": TERM, "courses": [], "withdrawn": [{"course_no": MATH, "color": None}]}]
