"""The checks an extracted course change passes before it may apply, one by
one. Every announcement and answer here is invented."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select

from server.academic_calendar.models import AcademicHoliday, CourseChange, SemesterTerm
from server.auth.models import User
from server.course_announcements import checks
from server.course_announcements.checks import (
    Announcement,
    Statement,
    change_payload,
    check_change,
    contradiction,
    exam_payload,
    listed_rooms,
    lock_courses,
    meeting_weekdays,
    normalize_room,
    passes,
    stated_weekdays,
)
from server.sync.models import UserCourse
from server.tests.conftest import extracted_change, extracted_exam

pytestmark = pytest.mark.asyncio(loop_scope="session")

POSTED = datetime(2026, 11, 13, 9, 0, tzinfo=UTC)
# Monday periods 3-4 in TR-313 and Thursday 6-7 in IB-201.
MEETS = {"1": ["3", "4"], "4": ["6", "7"]}
ROOMS = {"1-3": "TR-313", "1-4": "TR-313", "4-6": "IB-201", "4-7": "IB-201"}
TEXT = "停課通知\n\n11/19（四）停課，11/19 第 6、7 節改到 IB-302。"


def _announcement(**fields) -> Announcement:
    return Announcement(
        **{
            "text": TEXT,
            "labels": ["class_cancel", "class_change"],
            "group_id": -1,
            "posted_at": POSTED,
            "visible_from": None,
            "llm_labels": ["class_cancel", "class_change"],
            "certain": True,
            **fields,
        }
    )


@pytest_asyncio.fixture(loop_scope="session")
async def course(db_session):
    """Term 1151 with a holiday on Thursday 11/26, and a student of
    CS1001301 with class times."""
    db_session.add_all(
        [
            SemesterTerm(code="1151", start_date=date(2026, 9, 14), end_date=date(2027, 1, 8)),
            AcademicHoliday(
                name_zh="校慶", name_en="Anniversary",
                start_date=date(2026, 11, 26), end_date=date(2026, 11, 26),
            ),
        ]
    )
    user = User()
    db_session.add(user)
    await db_session.flush()
    db_session.add(
        UserCourse(
            user_id=user.id, semester="1151", course_key="client:1151:CS1001301",
            course_no="CS1001301", course_name="資料結構", schedule_json=MEETS,
            classroom_map=ROOMS,
        )
    )
    await db_session.commit()


async def _check(
    db_session, fact=None, *, announcement=None, course_no="CS1001301", payload=None,
    first_period_start=time(8, 10), **kw
):
    term_days = await lock_courses(db_session, "1151", [course_no])
    checks = await check_change(
        db_session,
        term="1151",
        term_days=term_days,
        course_no=course_no,
        payload=payload or change_payload(fact or extracted_change()),
        evidence=(fact or extracted_change())["evidence"],
        announcement=announcement or _announcement(),
        first_period_start=first_period_start,
        **kw,
    )
    await db_session.rollback()
    return checks


def _failed(checks) -> list[str]:
    return [name for name, check in checks.items() if not check["ok"]]


async def test_a_cancellation_on_a_class_day_passes_every_check(db_session, course):
    checks = await _check(db_session)

    assert _failed(checks) == []
    assert passes(checks)
    assert checks["rules"] == {"ok": True, "codes": [], "change_ids": []}


async def test_evidence_must_be_quoted_from_the_text(db_session, course):
    for evidence in ("11/19 停課", "", "   "):
        checks = await _check(db_session, extracted_change(evidence=evidence))
        assert _failed(checks) == ["evidence"]


async def test_a_day_outside_the_term_fails_the_term_check(db_session, course):
    fact = extracted_change(start_date="2027-01-14", end_date="2027-01-14", evidence="停課")

    assert "term" in _failed(await _check(db_session, fact))


async def test_a_term_not_published_fails_the_term_check(db_session, course):
    term_days = await lock_courses(db_session, "1152", ["CS1001301"])

    assert term_days is None


async def test_a_day_the_course_does_not_meet_fails_the_class_day_check(db_session, course):
    fact = extracted_change(start_date="2026-11-18", end_date="2026-11-18", evidence="停課")

    assert _failed(await _check(db_session, fact)) == ["class_day"]


async def test_a_holiday_fails_the_class_day_check(db_session, course):
    fact = extracted_change(start_date="2026-11-26", end_date="2026-11-26", evidence="停課")

    assert _failed(await _check(db_session, fact)) == ["class_day"]


@pytest.mark.parametrize(
    ("evidence", "ok"),
    [
        ("11/19（四）停課", True),
        ("11/19 週四停課", True),
        ("下週四停課", True),
        ("11/19 停課", True),
        ("11/19（三）停課", False),
        ("11/19 星期三停課", False),
        ("No class on Wed., 11/19", False),
        ("No class on Thursday 11/19", True),
    ],
)
async def test_a_stated_weekday_must_match_the_date(db_session, course, evidence, ok):
    text = f"停課通知\n\n{evidence}"
    checks = await _check(
        db_session, extracted_change(evidence=evidence), announcement=_announcement(text=text)
    )

    assert checks["weekday"]["ok"] is ok
    assert _failed(checks) == ([] if ok else ["weekday"])


async def test_stated_weekdays_read_each_form():
    assert stated_weekdays("週一至週五、星期六、禮拜天（三）(二) Fri, sunday") == {
        1, 2, 3, 5, 6, 7,
    }
    assert stated_weekdays("第三週，週末，Sunny Monterey") == set()


@pytest.mark.parametrize(
    ("day", "periods", "normalized"),
    [
        ("2026-11-17", ["T6", "T7"], ["6", "7"]),
        ("2026-11-20", ["F9-10"], ["9", "10"]),
        ("2026-11-18", ["W2"], ["2"]),
        ("2026-11-19", ["R6", " 7"], ["6", "7"]),
        ("2026-11-19", ["10–B"], ["10", "A", "B"]),
        ("2026-11-19", ["7", "6", "6"], ["6", "7"]),
        ("2026-11-19", ["TA"], ["TA"]),
        ("2026-11-19", ["T6"], ["T6"]),
        ("2026-11-19", ["11"], ["11"]),
        ("2026-11-19", ["4-3"], ["4-3"]),
    ],
)
async def test_periods_drop_the_days_weekday_letter_and_expand_ranges(day, periods, normalized):
    fact = extracted_change(start_date=day, end_date=day, periods=periods)

    assert change_payload(fact)["periods"] == normalized


async def test_a_ranges_periods_drop_a_weekday_letter_only_when_it_is_for_that_day_alone():
    mondays = extracted_change(
        mode="range", start_date="2026-11-16", end_date="2026-11-30",
        excluded_weekdays=[2, 3, 4, 5, 6, 7], periods=["M3"],
    )
    every_day = extracted_change(
        mode="range", start_date="2026-11-16", end_date="2026-11-30", periods=["M3", "R6"]
    )

    assert change_payload(mondays)["periods"] == ["3"]
    assert change_payload(every_day)["periods"] == ["M3", "R6"]


@pytest.mark.parametrize(
    ("note", "names"),
    [
        (" 錄影授課 ", ("錄影授課", "Recorded lecture")),
        ("錄影授課。", ("錄影授課", "Recorded lecture")),
        ("改為錄影授課", ("錄影授課", "Recorded lecture")),
        ("線上錄影授課", ("錄影授課", "Recorded lecture")),
        ("不提供錄影授課", (None, None)),
        ("老師出差", (None, None)),
        (None, (None, None)),
    ],
)
async def test_a_cancelled_class_keeps_only_the_recorded_lecture_note(
    db_session, course, note, names
):
    payload = change_payload(extracted_change(note_zh=note))

    assert (payload["note_zh"], payload["note_en"]) == names
    assert passes(await _check(db_session, payload=payload))


async def test_a_period_the_course_does_not_meet_in_breaks_the_rules(db_session, course):
    fact = extracted_change(periods=["3"])

    checks = await _check(db_session, fact)

    assert _failed(checks) == ["rules"]
    assert checks["rules"]["codes"] == ["missing_periods"]


async def test_a_value_its_kind_needs_missing_breaks_the_rules(db_session, course):
    fact = extracted_change(kind="room", room=None, evidence="11/19 第 6、7 節改到 IB-302")

    checks = await _check(db_session, fact)

    assert checks["rules"] == {"ok": False, "codes": ["format"], "change_ids": []}


@pytest.mark.parametrize(
    ("fields", "ok"),
    [
        ({"room": "IB-201"}, False),
        ({"room": "IB-201", "periods": ["6"]}, False),
        ({"room": "TR-313"}, True),
        ({"room": "IB-302"}, True),
        ({"room": "TR-313", "mode": "range", "start_date": "2026-11-16"}, True),
        ({"room": "TR-313", "mode": "range", "start_date": "2026-11-16",
          "end_date": "2026-11-30", "excluded_weekdays": [2, 3, 4, 5, 6, 7]}, False),
    ],
    ids=["own-room", "own-room-period", "mondays-room", "another", "range", "mondays"],
)
async def test_a_room_change_to_the_courses_own_room_fails_the_timetable_check(
    db_session, course, fields, ok
):
    checks = await _check(db_session, extracted_change(kind="room", evidence="停課", **fields))

    assert checks["timetable"] == {"ok": ok}


async def test_the_timetable_check_reads_its_rooms_in_any_case_and_falls_back_to_the_courses(
    db_session, course
):
    user = await db_session.scalar(select(User))
    db_session.add(
        UserCourse(
            user_id=user.id, semester="1151", course_key="client:1151:CS1001302",
            course_no="CS1001302", course_name="資料結構", schedule_json=MEETS,
            classroom="TR-412", classroom_map={"1-3": "tr-411", "1-4": "tr-411"},
        )
    )
    await db_session.commit()

    async def ok(room, day="2026-11-19"):
        fact = extracted_change(kind="room", room=room, start_date=day, end_date=day, evidence="")
        return (await _check(db_session, fact, course_no="CS1001302"))["timetable"]["ok"]

    assert not await ok("TR-411", "2026-11-16")
    assert not await ok("TR-412")
    assert await ok("TR-413")
    assert "timetable" not in await _check(db_session)


@pytest.mark.parametrize(
    ("kind", "value", "ok"),
    [
        ("start", "07:00", False),
        ("start", "07:39", False),
        ("start", "07:40", True),
        ("start", "08:00", True),
        ("start", "19:00", True),
        ("end", "07:30", False),
        ("end", "15:00", True),
    ],
)
async def test_a_time_over_half_an_hour_before_the_first_period_breaks_the_rules(
    db_session, course, kind, value, ok
):
    fact = extracted_change(kind=kind, **{f"{kind}_time": value})

    checks = await _check(db_session, fact)

    assert checks["rules"] == {"ok": ok, "codes": [] if ok else ["format"], "change_ids": []}


async def test_a_day_change_spanning_days_breaks_the_rules(db_session, course):
    fact = extracted_change(end_date="2026-11-23")

    assert (await _check(db_session, fact))["rules"]["codes"] == ["format"]


async def test_a_clash_with_an_operators_range_change_names_it_and_leaves_it(
    db_session, course
):
    range_change = CourseChange(
        term_code="1151", course_no="CS1001301", kind="room", mode="range",
        start_date=date(2026, 11, 1), end_date=date(2026, 11, 30), excluded_weekdays=[],
        room="T4-201", created_by="ops@example.com", updated_by="ops@example.com",
    )
    db_session.add(range_change)
    await db_session.commit()
    change_id = range_change.id
    fact = extracted_change(
        kind="room", room="IB-302", periods=["6", "7"], evidence="11/19 第 6、7 節改到 IB-302"
    )

    checks = await _check(db_session, fact)

    assert _failed(checks) == ["rules"]
    assert checks["rules"] == {"ok": False, "codes": ["clash"], "change_ids": [change_id]}
    stored = await db_session.scalar(
        select(CourseChange).execution_options(populate_existing=True)
    )
    assert (stored.room, stored.start_date, stored.end_date) == (
        "T4-201",
        date(2026, 11, 1),
        date(2026, 11, 30),
    )
    # Replacing that change itself is no clash.
    assert (await _check(db_session, fact, editing=change_id))["rules"]["ok"]


@pytest.mark.parametrize(
    ("kind", "classifier", "llm", "ok"),
    [
        ("cancelled", ["class_cancel"], ["class_cancel"], True),
        ("cancelled", ["class_change"], ["class_cancel"], False),
        ("cancelled", ["class_cancel"], [], False),
        ("room", ["class_change"], ["class_change"], True),
        ("room", ["class_cancel"], ["class_change"], False),
    ],
)
async def test_the_classifier_and_the_llm_must_agree_on_the_kind(
    db_session, course, kind, classifier, llm, ok
):
    fact = extracted_change(
        kind=kind,
        room="IB-302" if kind == "room" else None,
        evidence="11/19 第 6、7 節改到 IB-302" if kind == "room" else "11/19（四）停課",
    )

    checks = await _check(
        db_session, fact, announcement=_announcement(labels=classifier, llm_labels=llm)
    )

    assert checks["labels"]["ok"] is ok


@pytest.mark.parametrize(
    ("classifier", "llm", "ok"),
    [
        (["exam_info"], ["exam_info"], True),
        (["exam_change"], ["exam_info", "class_change"], True),
        (["class_change"], ["exam_info"], False),
        (["exam_info"], ["class_change"], False),
    ],
)
async def test_an_assessment_takes_an_exam_label_from_both(
    db_session, course, classifier, llm, ok
):
    exam = extracted_exam(date="2026-11-19", evidence="11/19（四）停課")

    checks = await _check(
        db_session, exam, payload=exam_payload(exam),
        announcement=_announcement(labels=classifier, llm_labels=llm),
    )

    assert checks["labels"]["ok"] is ok
    assert checks["rules"]["ok"]


async def test_an_assessment_without_its_english_name_breaks_the_rules(db_session, course):
    exam = extracted_exam(kind="other", name="期中專題", date="2026-11-19")

    payload = exam_payload(exam)
    checks = await _check(db_session, exam, payload=payload)

    assert (payload["note_zh"], payload["note_en"]) == ("期中專題", None)
    assert checks["rules"] == {"ok": False, "codes": ["format"], "change_ids": []}


async def test_an_online_class_needs_no_description(db_session, course):
    fact = extracted_change(kind="online", note_zh="  ")

    assert (await _check(db_session, extracted_change(kind="online")))["rules"]["ok"]
    assert (await _check(db_session, fact))["rules"]["codes"] == ["format"]


async def test_an_uncertain_extraction_fails_the_certainty_check(db_session, course):
    checks = await _check(db_session, announcement=_announcement(certain=False))

    assert _failed(checks) == ["certain"]


@pytest.mark.parametrize(
    "fields",
    [{"group_id": 12}, {"visible_from": POSTED + timedelta(days=1)}],
    ids=["group", "visible-later"],
)
async def test_a_post_not_seen_by_the_whole_course_from_its_post_fails(
    db_session, course, fields
):
    checks = await _check(db_session, announcement=_announcement(**fields))

    assert _failed(checks) == ["visibility"]


async def test_a_post_visible_from_its_post_time_passes(db_session, course):
    checks = await _check(db_session, announcement=_announcement(visible_from=POSTED))

    assert checks["visibility"]["ok"]


async def test_a_course_meets_on_the_weekdays_of_its_class_times(db_session, course):
    assert await meeting_weekdays(db_session, "1151", "CS1001301") == {1, 4}
    assert await meeting_weekdays(db_session, "1151", "CS1001302") == set()


LISTED = frozenset(
    {
        "E1-137", "EE-503", "HHC-D507", "IB-101", "IB-601", "IB-601-2", "MA-405", "T4-405",
        "TR-310-2", "TR-313", "TR-609",
    }
)


@pytest.mark.parametrize(
    ("room", "normalized"),
    [
        ("EE503", "EE-503"),
        ("IB601-2", "IB-601-2"),
        ("TR 609", "TR-609"),
        ("Tr310-2", "TR-310-2"),
        ("管院大樓MA405", "MA-405"),
        ("研揚大樓 TR313", "TR-313"),
        ("線上 EE503", "線上 EE503"),
        ("教室EE503", "教室EE503"),
        ("IB 305-306", "IB 305-306"),
        ("IB305-306", "IB305-306"),
        ("ＩＢ１０１", "IB-101"),
        ("Lab E1-137", "E1-137"),
        ("T4 405", "T4-405"),
        ("IB–601", "IB-601"),
        ("E1137", "E1-137"),
        (" E1-137 ", "E1-137"),
        ("HHC-D507", "HHC-D507"),
        ("華夏校區", "華夏校區"),
        ("TR-313、TR-314", "TR-313、TR-314"),
        ("H103", "H103"),
        ("TRA", "TRA"),
        ("HHCD507", "HHCD507"),
        ("RB B1", "RB B1"),
        ("EE504", "EE504"),
        (None, None),
    ],
)
async def test_a_room_is_written_as_the_timetable_writes_rooms(room, normalized):
    assert normalize_room(room, LISTED) == normalized


async def test_empty_or_long_text_is_only_stripped():
    long = ("TR" + " " * 5000 + "!", "管" + "\u0085" * 5000 + "!", "TR" + "-1" * 5000 + "-")
    for room in ("", " ", *long):
        assert normalize_room(room, LISTED) == room.strip()


async def test_a_code_that_starts_a_longer_one_reads_as_the_listed_room():
    listed = frozenset({"IB-305", "IB3-101"})

    assert normalize_room("IB305", listed) == "IB-305"
    assert normalize_room("ib3 101", listed) == "IB3-101"
    assert normalize_room("IB3101", listed | {"IB-3101"}) == "IB3101"


async def test_a_one_letter_code_is_split_only_at_its_hyphen():
    assert normalize_room("R10", {"R-10"}) == "R10"
    assert normalize_room("r 10", {"R-10"}) == "r 10"
    assert normalize_room("r - 10", {"R-10"}) == "R-10"


async def _student(db_session, course_no: str, semester: str = "1151", **rooms) -> None:
    user = User()
    db_session.add(user)
    await db_session.flush()
    db_session.add(
        UserCourse(
            user_id=user.id, semester=semester, course_key=f"client:{semester}:{course_no}",
            course_no=course_no, course_name="電路學", **rooms,
        )
    )


async def test_rooms_count_once_two_students_timetables_list_them(db_session, course):
    await _student(
        db_session, "EE1001301", classroom="TR-313",
        classroom_map={"2-3": " e1-137", "2-4": "華夏校區", "2-5": "IB-201", "2-6": "ABCDE-1"},
    )
    await _student(db_session, "MA1001301", classroom="E1-137", classroom_map={"3-1": "AU-101"})
    await _student(db_session, "MA1001301", "1142", classroom="AU-101")
    await db_session.commit()

    assert await listed_rooms(db_session, "1151") == {"TR-313", "IB-201", "E1-137"}


async def test_one_students_upload_changes_how_no_room_is_written(db_session, course):
    await _student(db_session, "EE1001301", classroom="TR-313")
    await _student(db_session, "EE1001301", classroom="IB-305")
    await _student(db_session, "EE1001302", classroom="IB-305")
    # One student, with a code that starts with IB and a room no one else lists.
    await _student(
        db_session, "EE1001303", classroom="IB3-1", classroom_map={"2-3": "AU-101", "2-4": "IB3-05"}
    )
    await db_session.commit()

    listed = await listed_rooms(db_session, "1151")
    assert normalize_room("IB305", listed) == "IB-305"
    assert normalize_room("TR313", listed) == "TR-313"
    assert normalize_room("AU101", listed) == "AU101"


async def test_listed_rooms_are_the_most_listed_up_to_a_cap(db_session, course, monkeypatch):
    monkeypatch.setattr(checks, "_MAX_ROOMS", 2)
    for course_no in ("EE1001301", "EE1001302"):
        await _student(db_session, course_no, classroom="E1-137", classroom_map={"2-3": "AU-101"})
    await _student(db_session, "EE1001303", classroom="E1-137", classroom_map={"2-3": "TR-313"})
    await db_session.commit()

    # E1-137 three students, AU-101 and TR-313 two each, a tie the name breaks.
    assert await listed_rooms(db_session, "1151") == {"E1-137", "AU-101"}


def _statement(
    n: int, posted: datetime, *, held=(), held_as="照常上課", changes=(), codes=("CS1001301",)
):
    return Statement(
        announcement_id=f"{n}-{n}",
        posted_at=posted,
        course_codes=frozenset(codes),
        changes=tuple(change_payload(c) for c in changes),
        held=tuple((day, held_as) for day in held),
    )


async def test_a_later_post_holding_the_day_as_usual_contradicts_the_change():
    statements = [
        _statement(1, POSTED - timedelta(days=1), held=[date(2026, 11, 19)]),
        _statement(2, POSTED + timedelta(days=1), held=[date(2026, 11, 19)]),
        _statement(3, POSTED + timedelta(days=2), held=[date(2026, 11, 19)]),
        _statement(4, POSTED + timedelta(days=3), held=[date(2026, 11, 19)], codes=["EE1"]),
    ]

    mark = contradiction(
        course_no="CS1001301",
        payload=change_payload(extracted_change()),
        announcement_id="0-0",
        posted_at=POSTED,
        statements=statements,
    )

    assert mark == {"ok": False, "announcement_id": "3-3"}


async def test_a_later_post_holding_the_day_in_person_contradicts_an_online_class():
    def mark(held_as: str, kind: str = "online", **fields):
        return contradiction(
            course_no="CS1001301",
            payload=change_payload(extracted_change(kind=kind, **fields)),
            announcement_id="0-0",
            posted_at=POSTED,
            statements=[
                _statement(1, POSTED + timedelta(hours=1), held=[date(2026, 11, 19)],
                           held_as=held_as)
            ],
        )

    assert mark("11/19 恢復實體上課") == {"ok": False, "announcement_id": "1-1"}
    assert mark("11/19 照常上課")["ok"]
    assert mark("11/19 恢復實體上課", "room", room="IB-302")["ok"]


async def test_a_change_for_other_periods_of_the_day_does_not_contradict():
    room = extracted_change(kind="room", room="IB-302", periods=["3", "4"])
    later = _statement(
        1,
        POSTED + timedelta(hours=1),
        changes=[extracted_change(kind="room", room="T4-201", periods=["6", "7"])],
    )

    mark = contradiction(
        course_no="CS1001301",
        payload=change_payload(room),
        announcement_id="0-0",
        posted_at=POSTED,
        statements=[later],
    )

    assert mark == {"ok": True, "announcement_id": None}


async def test_a_day_held_as_usual_on_a_weekday_the_range_leaves_out_does_not_contradict():
    weekdays = extracted_change(
        mode="range", start_date="2026-11-16", end_date="2026-11-30", excluded_weekdays=[4]
    )

    def mark(held: date):
        return contradiction(
            course_no="CS1001301",
            payload=change_payload(weekdays),
            announcement_id="0-0",
            posted_at=POSTED,
            statements=[_statement(1, POSTED + timedelta(hours=1), held=[held])],
        )

    # Thursday 11/19 is left out; Monday 11/23 is not.
    assert mark(date(2026, 11, 19))["ok"]
    assert not mark(date(2026, 11, 23))["ok"]


async def test_only_a_different_change_of_the_kind_contradicts():
    room = extracted_change(kind="room", room="IB-302")
    later = POSTED + timedelta(hours=1)

    def mark(*changes):
        return contradiction(
            course_no="CS1001301",
            payload=change_payload(room),
            announcement_id="0-0",
            posted_at=POSTED,
            statements=[_statement(1, later, changes=changes)],
        )

    assert mark(room)["ok"]
    assert mark(extracted_change())["ok"]
    assert mark(extracted_change(kind="room", room="IB-302", start_date="2026-11-23",
                                 end_date="2026-11-23"))["ok"]
    assert mark(extracted_change(kind="room", room="T4-201")) == {
        "ok": False,
        "announcement_id": "1-1",
    }


async def test_a_later_online_class_contradicts_a_room_change_and_the_reverse():
    room = extracted_change(kind="room", room="IB-302")
    online = extracted_change(kind="online", room=None)
    later = POSTED + timedelta(hours=1)

    def mark(payload, stated):
        return contradiction(
            course_no="CS1001301",
            payload=change_payload(payload),
            announcement_id="0-0",
            posted_at=POSTED,
            statements=[_statement(1, later, changes=[stated])],
        )

    assert mark(room, online) == {"ok": False, "announcement_id": "1-1"}
    assert mark(online, room) == {"ok": False, "announcement_id": "1-1"}
    assert mark(online, online)["ok"]


async def test_a_later_cancellation_with_or_without_the_recorded_lecture_note_agrees():
    plain = extracted_change()
    recorded = extracted_change(note_zh="錄影授課")
    later = POSTED + timedelta(hours=1)

    def mark(payload, stated):
        return contradiction(
            course_no="CS1001301",
            payload=change_payload(payload),
            announcement_id="0-0",
            posted_at=POSTED,
            statements=[_statement(1, later, changes=[stated])],
        )

    assert mark(recorded, plain)["ok"]
    assert mark(plain, recorded)["ok"]
