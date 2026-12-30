"""What a student's pen pal reads of them on `/v4/pen-pals/{id}/…`, and the
pause state and versions the list carries."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select, text

from server.academic_calendar.models import SemesterTerm
from server.auth.models import AdminSyncOverride
from server.pen_pals import shared
from server.sync.models import (
    UserAssignment,
    UserAssignmentOverride,
    UserCourse,
    UserCourseOverride,
    UserCourseTombstone,
)
from server.syncjobs.assignments import apply_fetched_assignments
from server.syncjobs.moodle_client import FetchedAssignment, FetchedCourse
from server.tests.test_pen_pal_codes import db, pair, set_device, student, three

pytestmark = pytest.mark.asyncio(loop_scope="session")

TERM = "1151"
NOW = datetime.now(UTC)
DUE = datetime(2027, 1, 5, 15, 59, tzinfo=UTC)
DESCRIPTION = (
    '<p>第一題</p><img src="https://moodle.example/pluginfile/1.png" alt="圖">'
    '<p>看<a href="https://moodle.example/mod/resource/2">講義</a></p><script>alert(1)</script>'
)


async def terms(client, *codes: str) -> None:
    """Publishes the terms, the last one begun most recently."""
    today = date.today()
    async with db(client) as session:
        for age, code in enumerate(reversed(codes)):
            start = today - timedelta(days=30 + 200 * age)
            session.add(SemesterTerm(code=code, start_date=start, end_date=start + timedelta(days=120)))
        await session.commit()


async def course(
    client, who: dict, number: str | None, *, term: str = TERM, colour: str | None = None,
    ignores: bool = False, key: str | None = None, **columns,
) -> int:
    """A course on the student's class table; returns its row's id."""
    user = uuid.UUID(who["x-user"])
    async with db(client) as session:
        row = UserCourse(
            user_id=user, semester=term, course_key=key or f"client:{term}:{number}",
            course_no=number, course_name="資料結構", classroom="TR-313", **columns,
        )
        session.add(row)
        await session.flush()
        session.add(
            UserCourseOverride(
                user_id=user, user_course_id=row.id, color_hex=colour,
                ignore_assignments=ignores, custom_names={"zh": "微積分救我"},
            )
        )
        await session.commit()
        return row.id


async def tombstone(client, who: dict, number: str, **columns) -> None:
    async with db(client) as session:
        session.add(
            UserCourseTombstone(
                user_id=uuid.UUID(who["x-user"]), course_key=f"client:{TERM}:{number}",
                semester=TERM, course_no=number, **columns,
            )
        )
        await session.commit()


async def assignment(client, who: dict, course_id: int | None, moodle_id: int, *, mark: str | None = None, **columns) -> None:
    """An assignment the backend's own Moodle read wrote, unless `columns` says otherwise."""
    user = uuid.UUID(who["x-user"])
    values = {"title": f"HW{moodle_id}", "moodle_read_at": NOW, "moodle_course_id": 7001, **columns}
    async with db(client) as session:
        row = UserAssignment(user_id=user, user_course_id=course_id, moodle_assignment_id=moodle_id, **values)
        session.add(row)
        await session.flush()
        if mark:
            session.add(UserAssignmentOverride(user_id=user, user_assignment_id=row.id, local_status=mark, note="先寫這個"))
        await session.commit()


async def allow(client, who: dict, pairing: str, **switches: bool) -> None:
    changed = await client.patch(f"/v4/pen-pals/{pairing}", headers=who, json={"allow": switches})
    assert changed.status_code == 200, changed.text


async def read(client, who: dict, pairing: str, kind: str, etag: str | None = None):
    headers = {**who, "If-None-Match": etag} if etag else who
    return await client.get(f"/v4/pen-pals/{pairing}/{kind}", headers=headers)


async def listed(client, who: dict, etag: str | None = None):
    headers = {**who, "If-None-Match": etag} if etag else who
    return await client.get("/v4/pen-pals", headers=headers)


async def clubs_of(client, who: dict, document: dict, base_revision: int | None = None) -> None:
    body = {"document": document, "base_revision": base_revision}
    stored = await client.put("/v4/settings/club_subscriptions", headers=who, json=body)
    assert stored.status_code == 200, stored.text


async def paired(client) -> tuple[dict, dict, dict, str]:
    """Owner, pen pal, a third student and the pairing, with one term published."""
    a, b, c = await three(client)
    await terms(client, TERM)
    return a, b, c, await pair(client, a, b)


def refused(response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]


async def test_the_class_table_is_course_numbers_and_colours_by_term(client) -> None:
    a, b, _, pairing = await paired(client)
    await terms(client, "1142")
    await course(client, a, "CS3001301", colour="#D35400")
    await course(client, a, "MA1001302")
    await course(client, a, "EE2002701", term="1142", colour="#0a84ff")
    await course(client, a, "PE1000101", enrollment_status="dropped")
    await course(client, a, "GE3000101", source="user_added")
    await course(client, a, None, source="user_added", key="client:1151:manual-1")

    answer = await read(client, b, pairing, "class-table")

    assert answer.status_code == 200, answer.text
    assert answer.json()["terms"] == [
        {"semester": "1142", "courses": [{"course_no": "EE2002701", "color": "#0a84ff"}]},
        {
            "semester": "1151",
            "courses": [
                {"course_no": "CS3001301", "color": "#D35400"},
                {"course_no": "GE3000101", "color": None},
                {"course_no": "MA1001302", "color": None},
            ],
        },
    ]
    for leaked in ("資料結構", "微積分救我", "TR-313"):
        assert leaked not in answer.text


async def test_past_terms_are_shared_by_a_switch_of_their_own(client) -> None:
    a, b, _ = await three(client)
    await terms(client, "1142", TERM)
    async with db(client) as session:
        ahead = date.today() + timedelta(days=60)
        session.add(SemesterTerm(code="1152", start_date=ahead, end_date=ahead + timedelta(days=120)))
        await session.commit()
    pairing = await pair(client, a, b)
    await allow(client, a, pairing, assignments=True)
    for term, moodle_id in (("1142", 1), (TERM, 2), ("1152", 3)):
        await assignment(client, a, await course(client, a, "CS3001301", term=term), moodle_id)

    async def shown() -> tuple[list[str], list[int]]:
        table = await read(client, b, pairing, "class-table")
        homework = await read(client, b, pairing, "assignments")
        (pen_pal,) = (await listed(client, b)).json()["pen_pals"]
        versions = pen_pal["versions"]
        assert (versions["class_table"], versions["assignments"]) == (table.json()["version"], homework.json()["version"])
        return [t["semester"] for t in table.json()["terms"]], [h["id"] for h in homework.json()["assignments"]]

    assert await shown() == ([TERM, "1152"], [2, 3])
    await allow(client, a, pairing, past_class_tables=True)
    assert await shown() == (["1142", TERM, "1152"], [1, 2, 3])
    await allow(client, a, pairing, latest_class_table=False)
    assert await shown() == (["1142"], [1])


async def test_a_hidden_course_stays_out_though_a_device_uploaded_it_again(client) -> None:
    a, b, _, pairing = await paired(client)
    await course(client, a, "EE2002701")
    await tombstone(client, a, "EE2002701")
    await course(client, a, "CS3001301")
    await tombstone(client, a, "CS3001301", deleted_by_reset=True)
    # A removed hand-add beside the roster's row of the same course hides nothing.
    await course(client, a, "MA1001302")
    await tombstone(client, a, "MA1001302", user_added=True)
    # Stored again as a hand-add, by a first upload's retry, it stays removed.
    await course(client, a, "GE3000101", source="user_added")
    await tombstone(client, a, "GE3000101", user_added=True)
    # A hidden course under the key an older app gave it.
    await course(client, a, "PE1000101", key="PE1000101")
    await tombstone(client, a, "PE1000101")

    answer = await read(client, b, pairing, "class-table")

    assert answer.json()["terms"] == [{"semester": TERM, "courses": [{"course_no": "MA1001302", "color": None}]}]


@pytest.mark.parametrize(
    ("number", "term", "colour"),
    [
        ("HELLO THERE!", TERM, None),
        ("cs3001301", TERM, None),
        ("CS3001301\n", TERM, None),
        ("ＣＳ３００１", TERM, None),
        ("MEETMEATTHELIBRARY", TERM, None),
        ("CS3001301", "hi there", None),
        ("CS3001301", "", None),
    ],
)
async def test_a_value_that_is_not_well_formed_reaches_no_pen_pal(client, number, term, colour) -> None:
    a, b, _, pairing = await paired(client)
    await course(client, a, number, term=term, colour=colour)

    assert (await read(client, b, pairing, "class-table")).json()["terms"] == []


@pytest.mark.parametrize("colour", ["red", "#D3540", "#D35400FF", "javascript:x", "#GGGGGG", "#D35400\n"])
async def test_a_colour_that_is_not_one_is_left_out(client, colour) -> None:
    a, b, _, pairing = await paired(client)
    await course(client, a, "CS3001301", colour=colour)

    assert (await read(client, b, pairing, "class-table")).json()["terms"][0]["courses"] == [
        {"course_no": "CS3001301", "color": None}
    ]


async def test_only_a_pen_pal_reads_and_only_under_their_own_pairing(client) -> None:
    a, b, c, pairing = await paired(client)
    other = await pair(client, a, c)
    await course(client, a, "CS3001301")
    await course(client, b, "MA1001302")

    for kind in ("class-table", "clubs", "assignments"):
        assert refused(await read(client, c, pairing, kind)) == (404, "pen_pal_not_found")
        assert refused(await read(client, b, str(uuid.uuid4()), kind)) == (404, "pen_pal_not_found")
        assert refused(await read(client, b, other, kind)) == (404, "pen_pal_not_found")
    # Each side reads the other's, never their own.
    assert "MA1001302" in (await read(client, a, pairing, "class-table")).text
    assert "CS3001301" in (await read(client, b, pairing, "class-table")).text


async def test_an_ended_pairing_reads_nothing(client) -> None:
    a, b, _, pairing = await paired(client)
    assert (await client.delete(f"/v4/pen-pals/{pairing}", headers=a)).status_code == 204

    assert refused(await read(client, b, pairing, "class-table")) == (404, "pen_pal_not_found")


@pytest.mark.parametrize("off", [{"sync_courses": False}, {"cloud_sync_enabled": False}])
@pytest.mark.parametrize("who", ["owner", "reader"])
async def test_a_paused_pairing_reads_nothing_whoever_paused_it(client, off, who) -> None:
    a, b, _, pairing = await paired(client)
    await allow(client, a, pairing, clubs=True, assignments=True)
    await course(client, a, "CS3001301")
    await set_device(client, a if who == "owner" else b, **off)

    for kind in ("class-table", "clubs", "assignments"):
        assert refused(await read(client, b, pairing, kind)) == (409, "paused")


async def test_a_pairing_with_an_account_that_is_not_active_is_paused(client) -> None:
    a, b, _, pairing = await paired(client)
    async with db(client) as session:
        await session.execute(text("UPDATE users SET status = 'suspended' WHERE id = :id"), {"id": a["x-user"]})
        await session.commit()

    assert refused(await read(client, b, pairing, "class-table")) == (409, "paused")


async def test_a_pairing_reads_again_once_sync_is_back_on(client) -> None:
    a, b, _, pairing = await paired(client)
    await course(client, a, "CS3001301")
    await set_device(client, a, sync_courses=False)
    paused = await read(client, b, pairing, "class-table")
    await set_device(client, a, sync_courses=True)

    assert refused(paused) == (409, "paused")
    assert "CS3001301" in (await read(client, b, pairing, "class-table")).text


async def test_paused_is_answered_before_frozen_and_not_allowed(client) -> None:
    a, b, _, pairing = await paired(client)
    await allow(client, a, pairing, live_class_table=False)
    await set_device(client, a, sync_courses=False)

    for kind in ("class-table", "clubs", "assignments"):
        assert refused(await read(client, b, pairing, kind)) == (409, "paused")


async def test_a_second_device_that_still_syncs_keeps_the_pairing_from_pausing(client) -> None:
    a, b, _, pairing = await paired(client)
    await student(client, "B11234567", device="tablet")
    await set_device(client, a, sync_courses=False)

    assert (await read(client, b, pairing, "class-table")).status_code == 200


async def test_frozen_serves_no_class_table_and_no_assignments_but_clubs(client) -> None:
    a, b, _, pairing = await paired(client)
    await allow(client, a, pairing, clubs=True, assignments=True)
    await course(client, a, "CS3001301")
    kept = (await read(client, b, pairing, "class-table")).headers["etag"]
    await allow(client, a, pairing, live_class_table=False)

    assert refused(await read(client, b, pairing, "class-table")) == (403, "class_table_frozen")
    assert refused(await read(client, b, pairing, "class-table", kept)) == (403, "class_table_frozen")
    assert refused(await read(client, b, pairing, "assignments")) == (403, "class_table_frozen")
    assert (await read(client, b, pairing, "clubs")).status_code == 200
    # B's own switch says nothing of what B may read.
    assert (await read(client, a, pairing, "class-table")).status_code == 200


async def test_clubs_and_assignments_are_refused_until_allowed(client) -> None:
    a, b, _, pairing = await paired(client)

    assert refused(await read(client, b, pairing, "clubs")) == (403, "not_allowed")
    assert refused(await read(client, b, pairing, "assignments")) == (403, "not_allowed")
    assert refused(await read(client, b, pairing, "clubs", "*")) == (403, "not_allowed")


async def test_the_clubs_are_the_subscribed_ones_with_their_colours(client) -> None:
    a, b, _, pairing = await paired(client)
    await allow(client, a, pairing, clubs=True)
    stamp = "2026-11-02T14:00:00.000Z"
    await clubs_of(
        client,
        a,
        {
            "clubs": {
                "93": {"subscribed": True, "subscribed_at": stamp, "color": "#D35400", "color_at": stamp},
                "33": {"subscribed": True, "subscribed_at": stamp, "color": "url(x)", "color_at": stamp},
                "34": {"subscribed": True, "subscribed_at": stamp, "color": "#D35400"},
                "35": {"subscribed": True, "subscribed_at": stamp, "color": "#D35400", "color_at": "soon"},
                "12": {"subscribed": False, "subscribed_at": stamp, "color": "#000000", "color_at": stamp},
                "13": {"subscribed": True, "color": "#000000", "color_at": stamp},
                "14": {"subscribed": True, "subscribed_at": 5},
                "7": {"subscribed": "yes", "subscribed_at": stamp},
                "8": "subscribed",
                "093": {"subscribed": True, "subscribed_at": stamp},
                "<b>9</b>": {"subscribed": True, "subscribed_at": stamp},
                "-4": {"subscribed": True, "subscribed_at": stamp},
                "１０": {"subscribed": True, "subscribed_at": stamp},
            },
            "order": {"ids": [93, 33], "at": stamp},
        },
    )

    answer = await read(client, b, pairing, "clubs")

    assert answer.json()["clubs"] == [
        {"id": 33, "color": None}, {"id": 34, "color": None}, {"id": 35, "color": None},
        {"id": 93, "color": "#D35400"},
    ]


@pytest.mark.parametrize("document", [{}, {"clubs": []}, {"clubs": "x"}, {"clubs": {"1": None}}])
async def test_a_clubs_document_of_another_shape_reads_as_no_clubs(client, document) -> None:
    a, b, _, pairing = await paired(client)
    await allow(client, a, pairing, clubs=True)
    await clubs_of(client, a, document)

    assert (await read(client, b, pairing, "clubs")).json()["clubs"] == []


async def test_an_assignment_is_what_the_teacher_set_and_whether_it_is_done(client) -> None:
    a, b, _, pairing = await paired(client)
    await allow(client, a, pairing, assignments=True)
    listed_course = await course(client, a, "CS3001301")
    await assignment(
        client, a, listed_course, 501, mark="none", intro_html=DESCRIPTION,
        moodle_due_at=DUE, moodle_cutoff_at=DUE + timedelta(days=1),
        due_at=DUE + timedelta(days=7), cutoff_at=DUE + timedelta(days=7), extension_due_at=DUE + timedelta(days=7),
        moodle_url="https://moodle.example/mod/assign/view.php?id=501",
        provider_grade="87.5", provider_grading_status="graded", course_name="資料結構（一）",
    )
    await assignment(client, a, listed_course, 502, provider_is_submitted=True)
    await assignment(client, a, listed_course, 503, mark="locally_completed", provider_is_submitted=True)

    answer = await read(client, b, pairing, "assignments")

    assert answer.status_code == 200, answer.text
    assert answer.json()["assignments"] == [
        {
            "id": 501, "semester": TERM, "course_no": "CS3001301", "title": "HW501",
            "due_at": "2027-01-05T15:59:00Z", "cutoff_at": "2027-01-06T15:59:00Z",
            "description": "第一題\n看\n講義", "done": False,
        },
        {
            "id": 502, "semester": TERM, "course_no": "CS3001301", "title": "HW502",
            "due_at": None, "cutoff_at": None, "description": "", "done": True,
        },
        {
            "id": 503, "semester": TERM, "course_no": "CS3001301", "title": "HW503",
            "due_at": None, "cutoff_at": None, "description": "", "done": True,
        },
    ]
    for leaked in ("moodle.example", "87.5", "graded", "先寫這個", "alert", "資料結構", "2027-01-12"):
        assert leaked not in answer.text


async def test_an_assignment_the_owner_left_out_is_not_read(client) -> None:
    a, b, _, pairing = await paired(client)
    await allow(client, a, pairing, assignments=True)
    kept = await course(client, a, "CS3001301")
    ignored = await course(client, a, "MA1001302", ignores=True)
    hidden = await course(client, a, "EE2002701")
    await tombstone(client, a, "EE2002701")
    await assignment(client, a, kept, 1)
    await assignment(client, a, kept, 2, mark="ignored")
    await assignment(client, a, kept, 3, mark="archived")
    await assignment(client, a, kept, 10, mark="locally_completed")
    await assignment(client, a, kept, 4, deleted_at=NOW)
    await assignment(client, a, ignored, 5)
    await assignment(client, a, hidden, 6)
    await assignment(client, a, None, 7)
    # Linked by a release from before the backend recorded its own reading.
    await assignment(client, a, kept, 8, moodle_read_at=None, title="來我家玩")
    # The setting on another row of the same course, and no Moodle course id on it.
    legacy = await course(client, a, "GE3000101", key="GE3000101")
    await course(client, a, "GE3000101", ignores=True, enrollment_status="dropped")
    await assignment(client, a, legacy, 9)

    answer = await read(client, b, pairing, "assignments")

    assert [found["id"] for found in answer.json()["assignments"]] == [1]


async def test_an_assignment_only_an_app_reported_waits_for_the_backends_own_read(client) -> None:
    a, b, _, pairing = await paired(client)
    await allow(client, a, pairing, assignments=True)
    await course(client, a, "CS3001301")
    uploaded = await client.post(
        "/v4/sync/assignments/upload",
        headers=a,
        json={"assignments": [{"moodle_assignment_id": 501, "course_no": "CS3001301", "course_name": "x", "title": "來我家玩", "due_at": "2027-02-01T00:00:00Z"}]},
    )
    assert uploaded.status_code == 200, uploaded.text
    before = (await read(client, b, pairing, "assignments")).json()["assignments"]

    async with db(client) as session:
        await apply_fetched_assignments(
            session,
            user_id=uuid.UUID(a["x-user"]),
            fetched=[
                FetchedAssignment(7001, 501, "資料結構", "HW1", DUE, None, None, "https://moodle.example/1", "<p>讀第三章</p>"),
                FetchedAssignment(7001, 502, "資料結構", "HW2", None, DUE, None, None, None),
            ],
            enrolled=[FetchedCourse(7001, "CS3001301", "資料結構", None, None, idnumber="1151CS3001301")],
            now=datetime.now(UTC),
        )
        await session.commit()
    after = (await read(client, b, pairing, "assignments")).json()["assignments"]

    assert before == []
    # The app's later date is kept as the student's extension, and not served.
    assert after == [
        {
            "id": 501, "semester": TERM, "course_no": "CS3001301", "title": "HW1",
            "due_at": "2027-01-05T15:59:00Z", "cutoff_at": None, "description": "讀第三章", "done": False,
        },
        {
            "id": 502, "semester": TERM, "course_no": "CS3001301", "title": "HW2",
            "due_at": None, "cutoff_at": "2027-01-05T15:59:00Z", "description": "", "done": False,
        },
    ]
    async with db(client) as session:
        row = await session.scalar(select(UserAssignment).where(UserAssignment.moodle_assignment_id == 501))
    assert (row.due_at, row.extension_due_at, row.moodle_due_at) == (
        datetime(2027, 2, 1, tzinfo=UTC), datetime(2027, 2, 1, tzinfo=UTC), DUE,
    )


async def test_assignments_read_empty_unless_a_device_syncs_them(client) -> None:
    a, b, _, pairing = await paired(client)
    await allow(client, a, pairing, assignments=True)
    await assignment(client, a, await course(client, a, "CS3001301"), 1)
    await set_device(client, a, sync_assignments=False)

    answer = await read(client, b, pairing, "assignments")

    assert (answer.status_code, answer.json()["assignments"]) == (200, [])


@pytest.mark.parametrize(
    ("html", "plain"),
    [
        (None, ""),
        ("", ""),
        ("純文字 & more", "純文字 & more"),
        ("<p>a</p><p>b</p>", "a\nb"),
        ('<a href="https://x.example/y">檔案</a>', "檔案"),
        ('<img src="https://x.example/z.png" alt="偷看">', ""),
        ("<style>p{}</style><script>x()</script>ok", "ok"),
        ("&lt;script&gt;", "<script>"),
    ],
)
async def test_a_description_is_its_text(html, plain) -> None:
    assert shared.description_text(html) == plain


async def test_each_read_answers_304_to_its_own_etag_and_names_its_version(client) -> None:
    a, b, _, pairing = await paired(client)
    await allow(client, a, pairing, clubs=True, assignments=True)
    listed_course = await course(client, a, "CS3001301")
    await assignment(client, a, listed_course, 1)

    for kind in ("class-table", "clubs", "assignments"):
        first = await read(client, b, pairing, kind)
        again = await read(client, b, pairing, kind, first.headers["etag"])
        assert (first.status_code, again.status_code, again.content) == (200, 304, b"")
        assert first.headers["etag"] == f'W/"{first.json()["version"]}"' == again.headers["etag"]
        assert first.headers["cache-control"] == "private, no-cache"

    stale = (await read(client, b, pairing, "class-table")).headers["etag"]
    await course(client, a, "MA1001302")
    assert (await read(client, b, pairing, "class-table", stale)).status_code == 200


async def test_the_list_says_who_paused_a_pairing(client) -> None:
    a, b, c, pairing = await paired(client)
    await pair(client, a, c)

    async def pauses(who: dict) -> list[tuple[bool, str | None]]:
        return [(p["paused"], p["paused_by"]) for p in (await listed(client, who)).json()["pen_pals"]]

    assert await pauses(a) == [(False, None), (False, None)]
    await set_device(client, b, sync_courses=False)
    assert await pauses(a) == [(True, "them"), (False, None)]
    assert await pauses(b) == [(True, "me")]
    await set_device(client, a, cloud_sync_enabled=False)
    assert await pauses(a) == [(True, "both"), (True, "me")]
    assert await pauses(c) == [(True, "them")]
    assert {v for p in (await listed(client, a)).json()["pen_pals"] for v in p["versions"].values()} == {"0"}


async def last(client, who: dict) -> bool | None:
    return (await listed(client, who)).json()["last_sharing_device"]


async def test_the_list_says_whether_the_device_alone_keeps_pen_pals_from_pausing(client) -> None:
    phone, b, _, _ = await paired(client)
    alone = await listed(client, phone)
    tablet = await student(client, "B11234567", device="tablet")
    both = [await last(client, phone), await last(client, tablet)]
    with_tablet = (await listed(client, phone)).headers["ETag"]
    await set_device(client, phone, sync_courses=False)
    tablet_only = [await last(client, phone), await last(client, tablet)]
    await set_device(client, tablet, cloud_sync_enabled=False)

    assert alone.json()["last_sharing_device"] is True
    assert alone.headers["ETag"] != with_tablet
    assert both == [False, False]
    assert tablet_only == [False, True]
    assert [await last(client, phone), await last(client, tablet)] == [False, False]
    assert await last(client, b) is True


async def test_the_last_sharing_device_is_the_one_the_backend_acts_on(client) -> None:
    phone, _, _, _ = await paired(client)
    tablet = await student(client, "B11234567", device="tablet")
    async with db(client) as session:
        session.add(
            AdminSyncOverride(
                user_id=uuid.UUID(phone["x-user"]), device_id=uuid.UUID(phone["x-device"]),
                switch="cloud_sync", value=False, app_value_before=True, created_by="ops",
            )
        )
        await session.commit()

    assert [await last(client, phone), await last(client, tablet)] == [False, True]


async def test_the_lists_versions_are_the_ones_the_reads_answer_with(client) -> None:
    a, b, _, pairing = await paired(client)
    stamp = "2026-11-02T14:00:00.000Z"
    await allow(client, a, pairing, clubs=True)
    await assignment(client, a, await course(client, a, "CS3001301"), 1, intro_html=DESCRIPTION)
    await clubs_of(client, a, {"clubs": {"93": {"subscribed": True, "subscribed_at": stamp}}})

    async def versions() -> dict:
        return (await listed(client, b)).json()["pen_pals"][0]["versions"]

    async def answered(kind: str) -> str:
        return (await read(client, b, pairing, kind)).json()["version"]

    not_allowed = await versions()
    await allow(client, a, pairing, assignments=True)
    allowed = await versions()
    await clubs_of(client, a, {"clubs": {"93": {"subscribed": False, "subscribed_at": stamp}}}, base_revision=1)
    unsubscribed = await versions()

    assert not_allowed == {**allowed, "assignments": "0"}
    assert allowed == unsubscribed | {"clubs": allowed["clubs"]} != unsubscribed
    assert unsubscribed == {
        "class_table": await answered("class-table"),
        "clubs": await answered("clubs"),
        "assignments": await answered("assignments"),
    }
    assert "0" not in unsubscribed.values()
    # What A may read of B is B's, not A's.
    assert (await listed(client, a)).json()["pen_pals"][0]["versions"]["class_table"] != allowed["class_table"]


async def test_one_list_read_tells_which_pen_pal_changed_what(client) -> None:
    a, b, c, _ = await paired(client)
    second = await pair(client, c, b)
    await allow(client, c, second, assignments=True)
    await course(client, a, "CS3001301")
    dropped = await course(client, c, "MA1001302")
    await assignment(client, c, dropped, 9)

    first = await listed(client, b)
    unchanged = await listed(client, b, first.headers["etag"])
    async with db(client) as session:
        await session.execute(text("UPDATE user_courses SET enrollment_status = 'dropped' WHERE id = :id"), {"id": dropped})
        await session.commit()
    after = await listed(client, b, first.headers["etag"])

    assert (first.status_code, unchanged.status_code, after.status_code) == (200, 304, 200)
    assert first.headers["etag"] == f'W/"{first.json()["version"]}"'
    before_a, before_c = (p["versions"] for p in first.json()["pen_pals"])
    after_a, after_c = (p["versions"] for p in after.json()["pen_pals"])
    assert after_a == before_a
    assert after_c["class_table"] != before_c["class_table"]
    assert after_c["assignments"] != before_c["assignments"]
    assert after_c["clubs"] == before_c["clubs"] == "0"


async def test_a_switch_turned_off_changes_the_list(client) -> None:
    a, b, _, pairing = await paired(client)
    first = await listed(client, b)
    await allow(client, a, pairing, live_class_table=False)

    after = await listed(client, b, first.headers["etag"])

    assert after.status_code == 200
    assert after.json()["pen_pals"][0]["versions"]["class_table"] == "0"


async def test_an_ending_after_a_requests_checks_does_not_reach_its_data(client, monkeypatch) -> None:
    a, b, _, pairing = await paired(client)
    await course(client, a, "CS3001301")
    bodies = shared.bodies

    async def bodies_after_an_ending(*args):
        # Committed by another session once the request has checked the pairing.
        async with db(client) as other:
            await other.execute(text("DELETE FROM user_courses"))
            await other.execute(text("DELETE FROM pen_pal_pairings"))
            await other.commit()
        return await bodies(*args)

    monkeypatch.setattr(shared, "bodies", bodies_after_an_ending)
    answered = await read(client, b, pairing, "class-table")
    monkeypatch.setattr(shared, "bodies", bodies)
    await course(client, a, "CS3001301")
    await pair(client, a, b)
    monkeypatch.setattr(shared, "bodies", bodies_after_an_ending)
    in_the_list = await listed(client, b)
    monkeypatch.setattr(shared, "bodies", bodies)

    assert "CS3001301" in answered.text
    assert answered.json()["version"] == in_the_list.json()["pen_pals"][0]["versions"]["class_table"]
    assert (await listed(client, b)).json()["pen_pals"] == []
    # The level is the transaction's own: the pool's connections are as before.
    async with db(client) as session:
        assert await session.scalar(text("SHOW transaction_isolation")) == "read committed"
