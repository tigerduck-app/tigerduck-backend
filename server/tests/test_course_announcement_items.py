"""The review items an extraction turns into: add, replace and remove per
course code, skipped codes, make-up classes and exams shown as they are,
contradictions across announcements and items already past. Every
announcement and answer here is invented."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import event, func, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from server.auth.models import User
from server.course_announcements.history import queue_reextraction
from server.course_announcements.ingest import queue_extractions
from server.course_announcements.items import mark_past_items, refuse_approvals
from server.course_announcements.models import (
    CourseAnnouncement,
    CourseAnnouncementExtraction,
    CourseAnnouncementItem,
    CourseAnnouncementItemDecision,
)
from server.scheduler.runtime import build_scheduler
from server.sync.models import UserCourse
from server.tests.conftest import (
    AnnouncementCourse,
    extracted_change,
    extracted_exam,
    extraction_answer,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")

CANCEL_19 = extraction_answer(labels=["class_cancel"], course_changes=[extracted_change()])
HELD_19 = extraction_answer(
    labels=["class_change"], held_as_usual=[{"date": "2026-11-19", "evidence": "11/19 照常上課"}]
)
NOT_SENT = {"class_cancel": 0.01}
EXAM_INFO = {"exam_info": 0.98}
# On a Tuesday, when the course has no class.
FINAL = extracted_exam(kind="final", date="2027-01-05", evidence="期末考 1/5")


def _summary(items) -> list[tuple]:
    return [
        (item.course_no, item.kind, item.action, item.state, item.payload.get("start_date"))
        for item in items
    ]


async def test_a_change_is_an_add_item_per_code_with_class_times_and_the_rest_skipped(
    announcement_course: AnnouncementCourse,
):
    await announcement_course.post(codes=("CS1001301", "CS1001302"))

    await announcement_course.extract(CANCEL_19)

    items = await announcement_course.items()
    assert _summary(items) == [
        ("CS1001301", "course_change", "add", "pending", "2026-11-19"),
        ("CS1001302", "course_change", None, "skipped", None),
    ]
    add = items[0]
    assert add.passes_checks and add.evidence == "11/19（四）停課"
    assert add.payload == {
        "kind": "cancelled",
        "mode": "day",
        "start_date": "2026-11-19",
        "end_date": "2026-11-19",
        "excluded_weekdays": [],
        "periods": None,
        "room": None,
        "start_time": None,
        "end_time": None,
        "note_zh": None,
        "note_en": None,
    }
    assert add.checks["contradiction"] == {"ok": True, "announcement_id": None}
    assert await announcement_course.changes() == []


async def test_a_change_stated_twice_is_one_item(announcement_course):
    await announcement_course.post()

    await announcement_course.extract(
        extraction_answer(
            labels=["class_cancel"],
            course_changes=[extracted_change(), extracted_change(evidence="11/19（四）停課")],
        )
    )

    assert len(await announcement_course.items()) == 1


async def test_make_up_classes_and_exams_are_shown_and_wait_for_nobody(announcement_course):
    await announcement_course.post(text="11/21 補課；期末考 1/5，範圍第一到四章；小考另行通知")
    makeup = {
        "date": "2026-11-21",
        "start_time": "09:10",
        "end_time": None,
        "periods": None,
        "room": "IB-302",
        "evidence": "11/21 補課",
    }
    final = extracted_exam(
        kind="final", date="2027-01-05", scope="第一到四章", evidence="期末考 1/5，範圍第一到四章"
    )
    quiz = {**final, "kind": "quiz", "date": None, "scope": None, "evidence": "小考另行通知"}

    await announcement_course.extract(
        extraction_answer(labels=["exam_info"], makeup_classes=[makeup], exams=[final, quiz])
    )

    items = await announcement_course.items()
    assert [(i.course_no, i.kind, i.action, i.state) for i in items] == [
        ("CS1001301", "makeup", None, "info"),
        (None, "exam", None, "info"),
        (None, "exam", None, "info"),
    ]
    assert items[0].payload == {k: v for k, v in makeup.items() if k != "evidence"}
    assert [i.evidence for i in items] == ["11/21 補課", "期末考 1/5，範圍第一到四章", "小考另行通知"]
    assert await announcement_course.changes() == []


async def test_a_midterm_announced_for_a_class_day_is_a_pending_assessment(
    announcement_course,
):
    await announcement_course.post(
        text="11/16（一）期中考，範圍第一到四章",
        scores=EXAM_INFO,
        codes=("CS1001301", "CS1001302"),
    )

    await announcement_course.extract(
        extraction_answer(labels=["exam_info"], exams=[extracted_exam(scope="第一到四章")])
    )

    item, exam = await announcement_course.items()
    assert (item.course_no, item.kind, item.action, item.state) == (
        "CS1001301", "course_change", "add", "pending",
    )
    assert (exam.kind, exam.state, exam.payload["scope"]) == ("exam", "info", "第一到四章")
    assert item.payload == {
        "kind": "assessment",
        "mode": "day",
        "start_date": "2026-11-16",
        "end_date": "2026-11-16",
        "excluded_weekdays": [],
        "periods": None,
        "room": None,
        "start_time": None,
        "end_time": None,
        "note_zh": "期中考",
        "note_en": "Midterm exam",
    }
    assert item.evidence == "11/16（一）期中考"
    assert item.checks["exam_details"] == {"ok": True}
    assert item.checks["other_date"] == {"ok": True, "change_ids": []}
    assert item.passes_checks


async def test_a_postponed_exam_holds_the_post_and_names_the_applied_old_date(
    announcement_course,
):
    old = await announcement_course.applied(
        None, date(2026, 11, 16), kind="assessment", note_zh="期中考", note_en="Midterm exam"
    )
    text = "期中考延到 11/23（一）"
    await announcement_course.post(text=text, scores={"exam_change": 0.98})

    await announcement_course.extract(
        extraction_answer(
            labels=["exam_change"],
            exams=[extracted_exam(date="2026-11-23", moved=True, evidence=text)],
        ),
        auto_apply=True,
    )

    item, _exam = await announcement_course.items()
    assert (item.action, item.state, item.payload["start_date"]) == ("add", "pending", "2026-11-23")
    assert item.checks["other_date"] == {"ok": False, "change_ids": [old]}
    assert [c.id for c in await announcement_course.changes()] == [old]


async def test_an_exam_moved_to_a_day_without_class_still_names_the_applied_old_date(
    announcement_course,
):
    old = await announcement_course.applied(
        None, date(2026, 11, 16), kind="assessment", note_zh="期中考", note_en="Midterm exam"
    )
    text = "期中考延到 11/21（六）"
    await announcement_course.post(text=text, scores={"exam_change": 0.98})

    await announcement_course.extract(
        extraction_answer(
            labels=["exam_change"],
            exams=[extracted_exam(date="2026-11-21", moved=True, evidence=text)],
        ),
        auto_apply=True,
    )

    item, exam = await announcement_course.items()
    assert (item.kind, item.action, item.state) == ("course_change", "add", "pending")
    assert item.checks["other_date"] == {"ok": False, "change_ids": [old]}
    assert (exam.kind, exam.state) == ("exam", "info")
    assert [c.id for c in await announcement_course.changes()] == [old]


async def test_a_moved_exam_holds_the_posts_other_changes_once_its_own_item_is_past(
    announcement_course,
):
    old = await announcement_course.applied(
        None, date(2026, 11, 9), kind="assessment", note_zh="期中考", note_en="Midterm exam"
    )
    moved = "期中考延到 11/16（一）"
    await announcement_course.post(
        text=f"{moved}；11/19（四）停課", scores={"exam_change": 0.98, "class_cancel": 0.98}
    )
    # Extracted after the new exam day, so only the cancellation waits as an add.
    announcement_course.now = datetime(2026, 11, 17, 2, 0, tzinfo=UTC)

    await announcement_course.extract(
        extraction_answer(
            labels=["exam_change", "class_cancel"],
            exams=[extracted_exam(moved=True, evidence=moved)],
            course_changes=[extracted_change()],
        ),
        auto_apply=True,
    )

    items = {i.payload.get("kind"): i for i in await announcement_course.items()}
    assert (items["assessment"].state, items["assessment"].checks["other_date"]) == (
        "past", {"ok": False, "change_ids": [old]},
    )
    assert (items["cancelled"].state, items["cancelled"].passes_checks) == ("pending", True)
    assert [c.id for c in await announcement_course.changes()] == [old]


async def test_a_moved_exam_names_every_assessment_of_its_name_on_another_day(
    announcement_course,
):
    first, second = [
        await announcement_course.applied(
            None, day, kind="assessment", note_zh="期中考", note_en="Midterm exam"
        )
        for day in (date(2026, 11, 9), date(2026, 11, 16))
    ]
    text = "第二次期中考由 11/16 改到 11/23（一）"
    await announcement_course.post(text=text, scores={"exam_change": 0.98})

    await announcement_course.extract(
        extraction_answer(
            labels=["exam_change"],
            exams=[extracted_exam(name="第二次期中考", date="2026-11-23", moved=True,
                                  evidence=text)],
        )
    )

    item, _exam = await announcement_course.items()
    assert item.checks["other_date"] == {"ok": False, "change_ids": [first, second]}


@pytest.mark.parametrize(
    ("recorded", "exam", "text"),
    [
        (("期中考", "Midterm exam", date(2026, 11, 9)),
         {"name": "第二次期中考", "date": "2026-11-23"}, "第二次期中考 11/23（一）"),
        (("期末簡報", "Final presentation", date(2027, 1, 4)),
         {"kind": "presentation", "name": "期末簡報第二場", "date": "2027-01-07"},
         "期末簡報第二場 1/7（四）"),
        (("期中考", "Midterm exam", date(2026, 11, 16)),
         {"name": "期中考補考", "date": "2026-11-19"}, "期中考補考 11/19（四）"),
    ],
    ids=["second-midterm", "later-session", "make-up-exam"],
)
async def test_another_exam_of_the_same_name_is_no_move(announcement_course, recorded, exam, text):
    note_zh, note_en, day = recorded
    await announcement_course.applied(
        None, day, kind="assessment", note_zh=note_zh, note_en=note_en
    )
    await announcement_course.post(text=text, scores=EXAM_INFO)

    await announcement_course.extract(
        extraction_answer(labels=["exam_info"], exams=[extracted_exam(**exam, evidence=text)]),
        auto_apply=True,
    )

    item, _exam = await announcement_course.items()
    assert item.checks["other_date"] == {"ok": True, "change_ids": []}
    assert (item.state, len(await announcement_course.changes())) == ("applied", 2)


async def test_an_exam_on_a_day_without_class_that_does_not_move_stays_information(
    announcement_course,
):
    await announcement_course.applied(
        None, date(2026, 11, 16), kind="assessment", note_zh="期中考", note_en="Midterm exam"
    )
    text = "第二次期中考 11/21（六）"
    await announcement_course.post(text=text, scores=EXAM_INFO)

    await announcement_course.extract(
        extraction_answer(
            labels=["exam_info"],
            exams=[extracted_exam(name="第二次期中考", date="2026-11-21", evidence=text)],
        )
    )

    assert [(i.kind, i.state) for i in await announcement_course.items()] == [("exam", "info")]


async def test_a_quiz_on_another_date_is_another_quiz(announcement_course):
    await announcement_course.applied(
        None, date(2026, 11, 16), kind="assessment", note_zh="小考", note_en="Quiz"
    )
    text = "11/23（一）小考"
    await announcement_course.post(text=text, scores=EXAM_INFO)

    await announcement_course.extract(
        extraction_answer(
            labels=["exam_info"],
            exams=[extracted_exam(kind="quiz", date="2026-11-23", evidence=text)],
        )
    )

    item, _exam = await announcement_course.items()
    assert item.checks["other_date"] == {"ok": True, "change_ids": []}


@pytest.mark.parametrize(
    "details",
    [{"room": "TR-313"}, {"start_time": "13:00"}, {"end_time": "15:00"}],
    ids=["room", "start", "end"],
)
async def test_an_exam_in_its_own_room_or_time_waits_for_review(announcement_course, details):
    await announcement_course.post(text="11/16（一）期中考", scores=EXAM_INFO)

    await announcement_course.extract(
        extraction_answer(labels=["exam_info"], exams=[extracted_exam(**details)]),
        auto_apply=True,
    )

    item, exam = await announcement_course.items()
    assert (item.payload["kind"], item.state, item.passes_checks) == ("assessment", "pending", False)
    assert item.checks["exam_details"] == {"ok": False}
    assert {field: exam.payload[field] for field in details} == details
    assert await announcement_course.changes() == []


async def test_an_exam_whose_room_and_start_are_extracted_changes_applies(announcement_course):
    text = "11/16（一）期中考改至 TR-313，13:00 開始"
    await announcement_course.post(text=text, scores={"exam_info": 0.98, "class_change": 0.98})

    await announcement_course.extract(
        extraction_answer(
            labels=["exam_info", "class_change"],
            exams=[extracted_exam(room=" TR-313", start_time="13:00", evidence=text)],
            course_changes=[
                extracted_change(kind=kind, start_date="2026-11-16", end_date="2026-11-16",
                                 evidence=text, **field)
                for kind, field in (("room", {"room": "TR-313"}), ("start", {"start_time": "13:00"}))
            ],
        ),
        auto_apply=True,
    )

    assert sorted(c.kind for c in await announcement_course.changes()) == [
        "assessment", "room", "start",
    ]


async def test_rooms_are_stored_as_the_timetable_writes_them(announcement_course):
    await announcement_course.list_rooms("EE-503")
    text = "11/16（一）期中考改至 EE503"
    await announcement_course.post(text=text, scores={"exam_info": 0.98, "class_change": 0.98})

    await announcement_course.extract(
        extraction_answer(
            labels=["exam_info", "class_change"],
            exams=[extracted_exam(room="ee 503", evidence=text)],
            course_changes=[
                extracted_change(kind="room", room="EE503", start_date="2026-11-16",
                                 end_date="2026-11-16", evidence=text)
            ],
        )
    )

    items = await announcement_course.items()
    assert [(i.kind, i.payload.get("kind"), i.payload["room"]) for i in items] == [
        ("course_change", "room", "EE-503"),
        ("course_change", "assessment", None),
        ("exam", "midterm", "EE-503"),
    ]
    assert items[1].checks["exam_details"] == {"ok": True}


async def test_one_students_timetable_changes_how_no_room_is_written(announcement_course):
    await announcement_course.list_rooms("IB-305")
    # A longer code that starts with IB, and a room no one else lists.
    await announcement_course.list_rooms("IB3-1", "TR-313", students=1)
    text = "11/19 改到 IB305；11/23 改到 TR313"
    await announcement_course.post(text=text, scores={"class_change": 0.98})

    await announcement_course.extract(
        extraction_answer(
            labels=["class_change"],
            course_changes=[
                extracted_change(kind="room", room="IB305", evidence="11/19 改到 IB305"),
                extracted_change(kind="room", room="TR313", start_date="2026-11-23",
                                 end_date="2026-11-23", evidence="11/23 改到 TR313"),
            ],
        )
    )

    assert [i.payload["room"] for i in await announcement_course.items()] == ["IB-305", "TR313"]


async def test_a_later_post_writing_the_room_without_its_hyphen_does_not_contradict(
    announcement_course,
):
    def room(value: str, evidence: str) -> dict:
        return extraction_answer(
            labels=["class_change"],
            course_changes=[extracted_change(kind="room", room=value, evidence=evidence)],
        )

    await announcement_course.list_rooms("EE-503")
    await announcement_course.post(text="11/19 改到 EE-503", scores={"class_change": 0.98})
    await announcement_course.post(
        2, text="提醒：11/19 改到 EE503", posted=timedelta(days=1), scores={"class_change": 0.98}
    )
    # The later post goes to the LLM first.
    await announcement_course.extract(room("EE503", "11/19 改到 EE503"))
    await announcement_course.extract(room("EE-503", "11/19 改到 EE-503"))

    (item,) = await announcement_course.items()
    assert item.checks["contradiction"] == {"ok": True, "announcement_id": None}


async def test_a_pending_item_holding_its_room_as_extracted_is_not_contradicted_by_it(
    announcement_course,
):
    def room(evidence: str) -> dict:
        return extraction_answer(
            labels=["class_change"],
            course_changes=[extracted_change(kind="room", room="IB302", evidence=evidence)],
        )

    await announcement_course.post(text="11/19 改到 IB302", scores={"class_change": 0.98})
    # No timetable lists IB-302 yet, so the item keeps IB302.
    await announcement_course.extract(room("11/19 改到 IB302"))
    await announcement_course.list_rooms("IB-302")
    await announcement_course.post(
        2, text="提醒：11/19 改到 IB302", posted=timedelta(days=1), scores={"class_change": 0.98}
    )

    await announcement_course.extract(room("11/19 改到 IB302"))

    (item,) = await announcement_course.items()
    assert item.payload["room"] == "IB302"
    assert item.checks["contradiction"] == {"ok": True, "announcement_id": None}


@pytest.mark.parametrize(
    ("kind", "contradicted"), [("quiz", True), ("midterm", False)], ids=["another", "the-same"]
)
async def test_a_later_post_stating_another_assessment_contradicts_an_older_one(
    announcement_course, kind, contradicted
):
    await announcement_course.post(text="11/16（一）期中考", scores=EXAM_INFO)
    later = await announcement_course.post(
        2, text="11/16（一）期中考", posted=timedelta(days=1), scores=EXAM_INFO
    )
    # The later post goes to the LLM first, in shadow mode.
    await announcement_course.extract(
        extraction_answer(labels=["exam_info"], exams=[extracted_exam(kind=kind)])
    )
    await announcement_course.extract(
        extraction_answer(labels=["exam_info"], exams=[extracted_exam()]), auto_apply=True
    )

    item, _ = await announcement_course.items()
    assert item.checks["contradiction"] == {
        "ok": not contradicted, "announcement_id": later if contradicted else None,
    }
    assert [c.kind for c in await announcement_course.changes()] == (
        [] if contradicted else ["assessment"]
    )


async def test_a_later_post_stating_another_assessment_marks_a_pending_one(announcement_course):
    await announcement_course.post(text="11/16（一）期中考", scores=EXAM_INFO)
    await announcement_course.extract(
        extraction_answer(labels=["exam_info"], exams=[extracted_exam()])
    )

    later = await announcement_course.post(
        2, text="11/16（一）小考", posted=timedelta(days=1), scores=EXAM_INFO
    )
    await announcement_course.extract(
        extraction_answer(
            labels=["exam_info"], exams=[extracted_exam(kind="quiz", evidence="11/16（一）小考")]
        )
    )

    item, _ = await announcement_course.items()
    assert (item.state, item.passes_checks) == ("pending", False)
    assert item.checks["contradiction"] == {"ok": False, "announcement_id": later}


@pytest.mark.parametrize(
    ("kind", "name", "names"),
    [
        ("final", "考試", ("期末考", "Final exam")),
        ("quiz", "考試", ("小考", "Quiz")),
        ("presentation", "期中報告", ("期中簡報", "Midterm presentation")),
        ("presentation", "Final oral presentation", ("期末簡報", "Final presentation")),
        ("presentation", " 口頭報告 ", ("口頭報告", None)),
        ("presentation", "期中與期末報告", ("期中與期末報告", None)),
    ],
)
async def test_an_exam_is_named_by_its_kind(announcement_course, kind, name, names):
    await announcement_course.post(text="11/16（一）考試", scores=EXAM_INFO)

    await announcement_course.extract(
        extraction_answer(
            labels=["exam_info"],
            exams=[extracted_exam(kind=kind, name=name, evidence="11/16（一）考試")],
        )
    )

    item, _ = await announcement_course.items()
    assert (item.payload["note_zh"], item.payload["note_en"]) == names


async def test_an_exam_of_another_kind_keeps_its_name_and_waits_for_an_english_one(
    announcement_course,
):
    await announcement_course.post(text="11/16（一）期中專題展示", scores=EXAM_INFO)

    await announcement_course.extract(
        extraction_answer(
            labels=["exam_info"],
            exams=[
                extracted_exam(kind="other", name=" 期中專題展示 ", evidence="11/16（一）期中專題展示")
            ],
        ),
        auto_apply=True,
    )

    item, _ = await announcement_course.items()
    assert (item.state, item.payload["note_zh"], item.payload["note_en"]) == (
        "pending", "期中專題展示", None,
    )
    assert not item.passes_checks
    assert item.checks["rules"]["codes"] == ["format"]
    assert await announcement_course.changes() == []


@pytest.mark.parametrize("day", ["2026-11-17", "2027-01-11", None])
async def test_an_exam_on_a_day_without_class_stays_information(announcement_course, day):
    """A Tuesday the course does not meet, a Monday after the term, and no date."""
    await announcement_course.post(text="期中考", scores=EXAM_INFO)

    await announcement_course.extract(
        extraction_answer(labels=["exam_info"], exams=[extracted_exam(date=day, evidence="期中考")])
    )

    assert [(i.kind, i.state, i.payload["date"]) for i in await announcement_course.items()] == [
        ("exam", "info", day),
    ]


async def test_a_class_moved_online_is_an_online_item(announcement_course):
    await announcement_course.post(text="11/19（四）改線上上課", scores={"class_change": 0.98})

    await announcement_course.extract(
        extraction_answer(
            labels=["class_change"],
            course_changes=[extracted_change(kind="online", evidence="11/19（四）改線上上課")],
        )
    )

    (item,) = await announcement_course.items()
    assert (item.kind, item.action, item.state, item.payload["kind"]) == (
        "course_change", "add", "pending", "online",
    )
    assert (item.payload["room"], item.payload["note_zh"]) == (None, None)
    assert item.passes_checks


async def test_a_recorded_lecture_is_applied_as_a_cancellation_with_its_note(
    announcement_course,
):
    text = "11/19（四）改為錄影授課"
    await announcement_course.post(text=text)

    await announcement_course.extract(
        extraction_answer(
            labels=["class_cancel"],
            course_changes=[extracted_change(note_zh="錄影授課", evidence=text)],
        ),
        auto_apply=True,
    )

    (item,) = await announcement_course.items()
    assert (item.state, item.payload["kind"]) == ("applied", "cancelled")
    (change,) = await announcement_course.changes()
    assert (change.kind, change.note_zh, change.note_en) == (
        "cancelled", "錄影授課", "Recorded lecture",
    )


async def test_a_post_restating_a_recorded_lecture_as_a_cancellation_makes_no_item(
    announcement_course,
):
    await announcement_course.applied(
        None, date(2026, 11, 19), note_zh="錄影授課", note_en="Recorded lecture"
    )
    await announcement_course.post()

    await announcement_course.extract(CANCEL_19, auto_apply=True)

    assert await announcement_course.items() == []
    assert len(await announcement_course.changes()) == 1


async def test_an_edit_of_a_recorded_lecture_stated_without_its_note_keeps_the_note(
    announcement_course,
):
    key = await announcement_course.post(text="11/19 第 6、7 節改為錄影授課")
    applied = await announcement_course.applied(
        key, date(2026, 11, 19), periods=["6", "7"], note_zh="錄影授課", note_en="Recorded lecture"
    )

    await announcement_course.post(text="11/19 第 6 節停課", edited=timedelta(hours=1))
    await announcement_course.extract(
        extraction_answer(
            labels=["class_cancel"],
            course_changes=[extracted_change(periods=["6"], evidence="11/19 第 6 節停課")],
        )
    )

    (item,) = await announcement_course.items()
    assert (item.action, item.course_change_id) == ("replace", applied)
    assert (item.payload["periods"], item.payload["note_zh"], item.payload["note_en"]) == (
        ["6"], "錄影授課", "Recorded lecture",
    )


@pytest.mark.parametrize("source", ["operator", "another-post"])
async def test_a_recorded_lecture_of_a_cancellation_already_recorded_replaces_it(
    announcement_course, source
):
    first = await announcement_course.post()
    applied = await announcement_course.applied(
        first if source == "another-post" else None, date(2026, 11, 19)
    )
    text = "11/19（四）改為錄影授課"
    later = await announcement_course.post(2, text=text, posted=timedelta(days=1))

    await announcement_course.extract(
        extraction_answer(
            labels=["class_cancel"],
            course_changes=[extracted_change(note_zh="錄影授課", evidence=text)],
        ),
        auto_apply=True,
    )

    (item,) = await announcement_course.items(later)
    assert (item.action, item.state, item.course_change_id) == ("replace", "pending", applied)
    assert (item.payload["note_zh"], item.payload["note_en"]) == ("錄影授課", "Recorded lecture")
    assert item.passes_checks


async def test_a_cancellation_another_post_states_as_a_recorded_lecture_stays(
    announcement_course,
):
    first = await announcement_course.post()
    applied = await announcement_course.applied(first, date(2026, 11, 19))
    await announcement_course.extract(CANCEL_19)
    text = "11/19（四）改為錄影授課"
    await announcement_course.post(2, text=text, posted=timedelta(days=1))
    await announcement_course.extract(
        extraction_answer(
            labels=["class_cancel"],
            course_changes=[extracted_change(note_zh="錄影授課", evidence=text)],
        )
    )

    await announcement_course.post(text="課程講義已上傳", edited=timedelta(days=2))
    await announcement_course.extract(extraction_answer())

    assert await announcement_course.items(first) == []
    assert [c.id for c in await announcement_course.changes()] == [applied]


async def test_a_class_on_a_weekday_the_courses_never_meet_on_is_make_up_information(
    announcement_course,
):
    async with announcement_course.factory() as session:
        user = await session.scalar(select(User))
        session.add(
            UserCourse(
                user_id=user.id, semester="1151", course_key="client:1151:CS1001302",
                course_no="CS1001302", course_name="資料結構", schedule_json={"2": ["3"]},
            )
        )
        await session.commit()
    text = "11/21（六）9:10 線上上課"
    await announcement_course.post(
        text=text, scores={"class_change": 0.98}, codes=("CS1001301", "CS1001302")
    )

    await announcement_course.extract(
        extraction_answer(
            labels=["class_change"],
            course_changes=[
                extracted_change(kind="online", start_date="2026-11-21", end_date="2026-11-21",
                                 evidence=text)
            ],
        )
    )

    items = await announcement_course.items()
    assert [(i.course_no, i.kind, i.action, i.state) for i in items] == [
        ("CS1001301", "makeup", None, "info"),
        ("CS1001302", "makeup", None, "info"),
    ]
    assert items[0].payload == {
        "date": "2026-11-21", "start_time": None, "end_time": None, "periods": None, "room": None,
    }
    assert items[0].evidence == text


async def test_a_make_up_filed_as_a_change_holds_the_posts_other_changes_for_review(
    announcement_course,
):
    text = "11/19（四）停課，11/21（六）線上補課"
    await announcement_course.post(text=text, scores={"class_cancel": 0.98, "class_change": 0.98})

    await announcement_course.extract(
        extraction_answer(
            labels=["class_cancel", "class_change"],
            course_changes=[
                extracted_change(evidence="11/19（四）停課"),
                extracted_change(kind="online", start_date="2026-11-21", end_date="2026-11-21",
                                 evidence="11/21（六）線上補課"),
            ],
        ),
        auto_apply=True,
    )

    items = await announcement_course.items()
    assert [(i.kind, i.state) for i in items] == [("course_change", "pending"), ("makeup", "info")]
    assert items[0].passes_checks
    assert await announcement_course.changes() == []


@pytest.mark.parametrize(
    ("text", "day", "certain"),
    [("11/28（五）改為線上上課", "2026-11-28", True), ("11/21（六）線上上課", "2026-11-21", False)],
    ids=["weekday-differs", "not-certain"],
)
async def test_a_change_on_an_off_day_the_post_may_have_wrong_stays_a_change_to_review(
    announcement_course, text, day, certain
):
    await announcement_course.post(text=text, scores={"class_change": 0.98})

    await announcement_course.extract(
        extraction_answer(
            labels=["class_change"],
            certain=certain,
            course_changes=[
                extracted_change(kind="online", start_date=day, end_date=day, evidence=text)
            ],
        )
    )

    (item,) = await announcement_course.items()
    assert (item.kind, item.action, item.state) == ("course_change", "add", "pending")
    assert not item.passes_checks


async def test_a_make_up_stated_in_parts_is_one_class_and_another_meeting_stays_apart(
    announcement_course,
):
    room = "11/21（六）補課改到 IB-302"
    start = "11/21（六）補課 09:10 開始"
    other = "11/21（六）第 6 節另在 TR-411 補課"
    await announcement_course.post(text=f"{room}，{start}。{other}", scores={"class_change": 0.98})
    day = {"start_date": "2026-11-21", "end_date": "2026-11-21"}

    await announcement_course.extract(
        extraction_answer(
            labels=["class_change"],
            course_changes=[
                extracted_change(kind="room", room="IB-302", evidence=room, **day),
                extracted_change(kind="start", start_time="09:10", evidence=start, **day),
                extracted_change(kind="room", room="TR-411", periods=["6"], evidence=other, **day),
            ],
        )
    )

    items = await announcement_course.items()
    assert [(i.kind, i.state) for i in items] == [("makeup", "info")] * 2
    assert [i.payload for i in items] == [
        {"date": "2026-11-21", "start_time": "09:10", "end_time": None, "periods": None,
         "room": "IB-302"},
        {"date": "2026-11-21", "start_time": None, "end_time": None, "periods": ["6"],
         "room": "TR-411"},
    ]
    assert items[0].evidence == room


async def test_a_make_up_stated_once_as_a_make_up_and_once_as_a_change_is_one_class(
    announcement_course,
):
    periods = "11/21（六）第 9-10 節補課"
    room = "11/21（六）第 9、10 節補課在 IB-302"
    await announcement_course.post(text=f"{periods}，{room}", scores={"class_change": 0.98})

    await announcement_course.extract(
        extraction_answer(
            labels=["class_change"],
            makeup_classes=[
                {"date": "2026-11-21", "start_time": None, "end_time": None,
                 "periods": ["S9-10"], "room": None, "evidence": periods},
            ],
            course_changes=[
                extracted_change(kind="room", room="IB-302", periods=["9", "10"],
                                 start_date="2026-11-21", end_date="2026-11-21", evidence=room)
            ],
        )
    )

    (item,) = await announcement_course.items()
    assert (item.course_no, item.kind, item.evidence) == ("CS1001301", "makeup", periods)
    assert item.payload == {
        "date": "2026-11-21", "start_time": None, "end_time": None, "periods": ["9", "10"],
        "room": "IB-302",
    }


async def test_a_make_up_naming_the_class_it_replaces_is_make_up_information(
    announcement_course,
):
    text = "週四的課補到 11/21（六）線上上課"
    await announcement_course.post(text=text, scores={"class_change": 0.98})

    await announcement_course.extract(
        extraction_answer(
            labels=["class_change"],
            course_changes=[
                extracted_change(kind="online", start_date="2026-11-21", end_date="2026-11-21",
                                 evidence=text)
            ],
        )
    )

    (item,) = await announcement_course.items()
    assert (item.kind, item.state) == ("makeup", "info")


async def test_a_make_up_keeps_the_description_of_the_change_it_was_filed_as(
    announcement_course,
):
    text = "11/21（六）線上補課，使用 Teams"
    await announcement_course.post(text=text, scores={"class_change": 0.98})

    await announcement_course.extract(
        extraction_answer(
            labels=["class_change"],
            course_changes=[
                extracted_change(kind="online", start_date="2026-11-21", end_date="2026-11-21",
                                 note_zh="使用 Teams", evidence=text)
            ],
        )
    )

    (item,) = await announcement_course.items()
    assert (item.kind, item.state) == ("makeup", "info")
    assert item.payload == {
        "date": "2026-11-21", "start_time": None, "end_time": None, "periods": None,
        "room": None, "note_zh": "使用 Teams",
    }


async def test_a_time_is_read_against_the_configured_first_period(announcement_course):
    settings = announcement_course.settings
    times = {**settings.course_period_start_times, "1": "07:10"}
    announcement_course.settings = settings.model_copy(update={"course_period_start_times": times})
    text = "11/19（四）提早到 07:30 上課"
    await announcement_course.post(text=text, scores={"class_change": 0.98})

    await announcement_course.extract(
        extraction_answer(
            labels=["class_change"],
            course_changes=[extracted_change(kind="start", start_time="07:30", evidence=text)],
        )
    )

    (item,) = await announcement_course.items()
    assert item.checks["rules"] == {"ok": True, "codes": [], "change_ids": []}


async def test_a_time_is_read_against_the_earliest_period_when_the_first_is_not_configured(
    announcement_course,
):
    settings = announcement_course.settings
    times = {p: t for p, t in settings.course_period_start_times.items() if p != "1"}
    announcement_course.settings = settings.model_copy(update={"course_period_start_times": times})
    text = "11/19（四）提早到 08:30 上課"
    await announcement_course.post(text=text, scores={"class_change": 0.98})

    await announcement_course.extract(
        extraction_answer(
            labels=["class_change"],
            course_changes=[extracted_change(kind="start", start_time="08:30", evidence=text)],
        )
    )

    (item,) = await announcement_course.items()
    assert item.checks["rules"]["codes"] == ["format"]


@pytest.mark.parametrize(
    ("times", "start"),
    [({}, "08:00"), ({"1": "8:10"}, "08:30")],
    ids=["early-start", "no-leading-zero"],
)
async def test_a_class_may_start_up_to_half_an_hour_before_the_first_period(
    announcement_course, times, start
):
    settings = announcement_course.settings
    announcement_course.settings = settings.model_copy(
        update={"course_period_start_times": {**settings.course_period_start_times, **times}}
    )
    text = f"11/19（四）提早到 {start} 上課"
    await announcement_course.post(text=text, scores={"class_change": 0.98})

    await announcement_course.extract(
        extraction_answer(
            labels=["class_change"],
            course_changes=[extracted_change(kind="start", start_time=start, evidence=text)],
        )
    )

    (item,) = await announcement_course.items()
    assert item.checks["rules"] == {"ok": True, "codes": [], "change_ids": []}


async def test_a_range_past_the_term_ends_on_its_last_day(announcement_course):
    text = "11/16 起到學期末改到 IB-302"
    await announcement_course.post(text=text, scores={"class_change": 0.98})

    await announcement_course.extract(
        extraction_answer(
            labels=["class_change"],
            course_changes=[
                extracted_change(kind="room", room="IB-302", mode="range",
                                 start_date="2026-11-16", end_date="2027-01-31", evidence=text)
            ],
        )
    )

    (item,) = await announcement_course.items()
    assert (item.payload["start_date"], item.payload["end_date"]) == ("2026-11-16", "2027-01-08")
    assert item.checks["term"]["ok"] and item.passes_checks


@pytest.mark.parametrize(
    ("first", "last"),
    [("2027-01-11", "2027-01-31"), ("2026-12-01", "2027-12-15")],
    ids=["starts-after", "ends-a-year-later"],
)
async def test_a_range_not_ending_the_term_is_left_as_it_is(announcement_course, first, last):
    await announcement_course.post(text="停課")

    await announcement_course.extract(
        extraction_answer(
            labels=["class_cancel"],
            course_changes=[
                extracted_change(mode="range", start_date=first, end_date=last, evidence="停課")
            ],
        ),
        auto_apply=True,
    )

    (item,) = await announcement_course.items()
    assert (item.payload["end_date"], item.checks["term"]["ok"]) == (last, False)
    assert await announcement_course.changes() == []


async def test_a_cancellation_on_a_weekday_the_course_never_meets_on_waits_for_review(
    announcement_course,
):
    await announcement_course.post(text="11/21（六）補課取消")

    await announcement_course.extract(
        extraction_answer(
            labels=["class_cancel"],
            course_changes=[
                extracted_change(start_date="2026-11-21", end_date="2026-11-21",
                                 evidence="11/21（六）補課取消")
            ],
        )
    )

    (item,) = await announcement_course.items()
    assert (item.kind, item.action, item.state) == ("course_change", "add", "pending")
    assert not item.checks["class_day"]["ok"]


async def test_an_edit_changing_an_applied_room_is_a_replace_item(announcement_course):
    key = await announcement_course.post(text="11/19 第 6、7 節改到 IB-302")
    applied = await announcement_course.applied(
        key, date(2026, 11, 19), kind="room", room="IB-302", periods=["6", "7"]
    )
    room = extracted_change(
        kind="room", room="IB-303", periods=["6", "7"], evidence="11/19 第 6、7 節改到 IB-303"
    )

    await announcement_course.post(text="11/19 第 6、7 節改到 IB-303", edited=timedelta(hours=1))
    await announcement_course.extract(
        extraction_answer(labels=["class_change"], course_changes=[room])
    )

    (item,) = await announcement_course.items()
    assert (item.action, item.state, item.course_change_id) == ("replace", "pending", applied)
    assert item.payload["room"] == "IB-303"
    assert item.checks["rules"]["ok"]


def _room(room: str, period: str) -> dict:
    return extracted_change(
        kind="room", room=room, periods=[period], evidence=f"11/19 第 {period} 節改到 {room}"
    )


async def _two_rooms(announcement_course) -> tuple[str, int, int]:
    """Announcement 1 with its two applied room changes on Thursday 11/19,
    period 6 and period 7."""
    key = await announcement_course.post(text="11/19 第 6 節改到 IB-302，第 7 節改到 IB-303")
    six = await announcement_course.applied(
        key, date(2026, 11, 19), kind="room", room="IB-302", periods=["6"]
    )
    seven = await announcement_course.applied(
        key, date(2026, 11, 19), kind="room", room="IB-303", periods=["7"]
    )
    return key, six, seven


async def test_an_edit_replaces_the_change_of_its_periods(announcement_course):
    _, _, seven = await _two_rooms(announcement_course)

    await announcement_course.post(
        text="11/19 第 6 節改到 IB-302，第 7 節改到 T4-201", edited=timedelta(hours=1)
    )
    await announcement_course.extract(
        extraction_answer(
            labels=["class_change"],
            course_changes=[_room("IB-302", "6"), _room("T4-201", "7")],
        )
    )

    (item,) = await announcement_course.items()
    assert (item.action, item.course_change_id, item.payload["room"]) == (
        "replace",
        seven,
        "T4-201",
    )


async def test_an_edit_dropping_one_periods_change_removes_that_one(announcement_course):
    _, _, seven = await _two_rooms(announcement_course)

    await announcement_course.post(text="11/19 第 6 節改到 IB-302", edited=timedelta(hours=1))
    await announcement_course.extract(
        extraction_answer(labels=["class_change"], course_changes=[_room("IB-302", "6")])
    )

    (item,) = await announcement_course.items()
    assert (item.action, item.course_change_id) == ("remove", seven)


async def test_two_facts_never_replace_one_applied_change(announcement_course):
    key = await announcement_course.post(text="11/19 第 6、7 節改到 IB-302")
    applied = await announcement_course.applied(
        key, date(2026, 11, 19), kind="room", room="IB-302", periods=["6", "7"]
    )

    await announcement_course.post(
        text="11/19 第 6 節改到 T4-201，第 7 節改到 T4-202", edited=timedelta(hours=1)
    )
    await announcement_course.extract(
        extraction_answer(
            labels=["class_change"],
            course_changes=[_room("T4-201", "6"), _room("T4-202", "7")],
        )
    )

    items = await announcement_course.items()
    assert [(i.action, i.course_change_id) for i in items] == [
        ("replace", applied),
        ("add", None),
    ]


async def test_a_held_day_on_a_weekday_an_applied_range_leaves_out_removes_nothing(
    announcement_course,
):
    first = await announcement_course.post(text="11/16 到 11/30 週一停課")
    await announcement_course.applied(
        first,
        date(2026, 11, 16),
        mode="range",
        end_date=date(2026, 11, 30),
        excluded_weekdays=[2, 3, 4, 5, 6, 7],
    )
    later = await announcement_course.post(
        2, text="11/19 照常上課", posted=timedelta(days=1), scores={"class_change": 0.95}
    )

    await announcement_course.extract(HELD_19)

    assert await announcement_course.items(later) == []


async def test_an_unchanged_applied_change_needs_no_item(announcement_course):
    key = await announcement_course.post()
    await announcement_course.applied(key, date(2026, 11, 19))

    await announcement_course.extract(CANCEL_19)

    assert await announcement_course.items() == []


@pytest.mark.parametrize("source", ["operator", "another-post"])
async def test_a_reminder_of_an_exam_already_recorded_needs_no_item(announcement_course, source):
    first = await announcement_course.post(text="11/16（一）期中考", scores=EXAM_INFO)
    await announcement_course.applied(
        first if source == "another-post" else None,
        date(2026, 11, 16),
        kind="assessment",
        note_zh="期中考",
        note_en="Midterm",
    )
    later = await announcement_course.post(
        2, text="提醒：11/16（一）期中考", posted=timedelta(days=1), scores=EXAM_INFO
    )

    await announcement_course.extract(
        extraction_answer(labels=["exam_info"], exams=[extracted_exam()])
    )

    assert [(i.kind, i.state) for i in await announcement_course.items(later)] == [
        ("exam", "info"),
    ]


async def test_a_change_another_post_still_states_stays_when_its_own_post_drops_it(
    announcement_course,
):
    first = await announcement_course.post()
    applied = await announcement_course.applied(first, date(2026, 11, 19))
    await announcement_course.extract(CANCEL_19)
    later = await announcement_course.post(
        2, text="提醒：11/19（四）停課", posted=timedelta(days=1)
    )
    await announcement_course.extract(CANCEL_19)
    assert await announcement_course.items(later) == []

    await announcement_course.post(text="課程講義已上傳", edited=timedelta(days=2))
    await announcement_course.extract(extraction_answer())

    assert await announcement_course.items(first) == []
    assert [c.id for c in await announcement_course.changes()] == [applied]


async def test_a_change_no_post_states_any_more_gets_one_remove_item(announcement_course):
    first = await announcement_course.post()
    applied = await announcement_course.applied(first, date(2026, 11, 19))
    await announcement_course.extract(CANCEL_19)
    later = await announcement_course.post(
        2, text="提醒：11/19（四）停課", posted=timedelta(days=1)
    )
    await announcement_course.extract(CANCEL_19)
    await announcement_course.post(text="課程講義已上傳", edited=timedelta(days=2))
    await announcement_course.extract(extraction_answer())

    async def removals() -> list[tuple]:
        return [
            (item.course_change_id, item.state)
            for key in (first, later)
            for item in await announcement_course.items(key)
            if item.action == "remove"
        ]

    await announcement_course.post(
        2, text="下週見", posted=timedelta(days=1), edited=timedelta(days=2)
    )
    await announcement_course.extract(extraction_answer())
    assert await removals() == [(applied, "pending")]

    await announcement_course.post(text="課程講義已更新", edited=timedelta(days=3))
    await announcement_course.extract(extraction_answer())
    assert await removals() == [(applied, "pending")]


async def test_a_post_that_drops_its_change_for_a_moved_exam_offers_both(announcement_course):
    first, second = [
        await announcement_course.applied(
            None, day, kind="assessment", note_zh="期中考", note_en="Midterm exam"
        )
        for day in (date(2026, 11, 9), date(2026, 11, 16))
    ]
    post = await announcement_course.post()
    cancelled = await announcement_course.applied(post, date(2026, 11, 19))
    await announcement_course.extract(CANCEL_19)
    text = "第二次期中考由 11/16 改到 11/23（一）"
    await announcement_course.post(text=text, edited=timedelta(days=1), scores={"exam_change": 0.98})

    await announcement_course.extract(
        extraction_answer(
            labels=["exam_change"],
            exams=[extracted_exam(name="第二次期中考", date="2026-11-23", moved=True,
                                  evidence=text)],
        )
    )

    items = await announcement_course.items(post)
    assert [i.checks["other_date"] for i in items if i.payload.get("kind") == "assessment"] == [
        {"ok": False, "change_ids": [first, second]}
    ]
    assert [(i.action, i.course_change_id) for i in items if i.action == "remove"] == [
        ("remove", cancelled)
    ]

async def test_a_post_stating_a_range_to_the_end_of_the_term_restates_the_shortened_change(
    announcement_course,
):
    text = "11/30 起停課至學期末"
    until_term_end = extraction_answer(
        labels=["class_cancel"],
        course_changes=[
            extracted_change(mode="range", start_date="2026-11-30", end_date="2027-01-31",
                             evidence=text)
        ],
    )
    first = await announcement_course.post(text=text)
    applied = await announcement_course.applied(
        first, date(2026, 11, 30), mode="range", end_date=date(2027, 1, 8)
    )
    await announcement_course.extract(until_term_end)
    await announcement_course.post(2, text=f"提醒：{text}", posted=timedelta(days=1))
    await announcement_course.extract(until_term_end)

    await announcement_course.post(text="課程講義已上傳", edited=timedelta(days=2))
    await announcement_course.extract(extraction_answer())

    assert await announcement_course.items(first) == []
    assert [c.id for c in await announcement_course.changes()] == [applied]


async def _extractions(course: AnnouncementCourse, key: str) -> list[str]:
    async with course.factory() as session:
        rows = await session.scalars(
            select(CourseAnnouncementExtraction.status)
            .where(CourseAnnouncementExtraction.announcement_id == key)
            .order_by(CourseAnnouncementExtraction.id)
        )
        return list(rows)


async def test_an_edit_routed_not_sent_still_removes_the_change_taken_from_it(
    announcement_course,
):
    key = await announcement_course.post()
    applied = await announcement_course.applied(key, date(2026, 11, 19))

    await announcement_course.post(
        text="更正：本週照常上課", edited=timedelta(hours=1), scores=NOT_SENT
    )
    assert await _extractions(announcement_course, key) == ["superseded", "queued"]
    await announcement_course.extract(extraction_answer())

    items = await announcement_course.items()
    assert _summary(items) == [
        ("CS1001301", "course_change", "remove", "pending", "2026-11-19"),
    ]
    assert items[0].course_change_id == applied


async def test_an_edit_routed_not_sent_with_no_change_taken_from_it_queues_nothing(
    announcement_course,
):
    key = await announcement_course.post()
    await announcement_course.extract(CANCEL_19)

    await announcement_course.post(
        text="更正：本週照常上課", edited=timedelta(hours=1), scores=NOT_SENT
    )

    assert await _extractions(announcement_course, key) == ["done"]


async def test_reextract_queues_a_not_sent_announcement_a_change_was_taken_from(
    announcement_course,
):
    key = await announcement_course.post(scores=NOT_SENT)
    other = await announcement_course.post(2, scores=NOT_SENT)
    await announcement_course.applied(key, date(2026, 11, 19))

    assert await queue_reextraction(announcement_course.factory, announcement_course.now) == 1

    assert await _extractions(announcement_course, key) == ["queued"]
    assert await _extractions(announcement_course, other) == []


async def test_a_corrected_date_removes_the_applied_day_and_adds_the_new_one(
    announcement_course,
):
    key = await announcement_course.post()
    applied = await announcement_course.applied(key, date(2026, 11, 19))

    await announcement_course.post(text="更正：11/23（一）停課", edited=timedelta(hours=1))
    await announcement_course.extract(
        extraction_answer(
            labels=["class_cancel"],
            course_changes=[
                extracted_change(
                    start_date="2026-11-23", end_date="2026-11-23", evidence="11/23（一）停課"
                )
            ],
        )
    )

    items = await announcement_course.items()
    assert _summary(items) == [
        ("CS1001301", "course_change", "add", "pending", "2026-11-23"),
        ("CS1001301", "course_change", "remove", "pending", "2026-11-19"),
    ]
    assert (items[1].course_change_id, items[1].evidence) == (applied, None)
    assert [c.id for c in await announcement_course.changes()] == [applied]


async def test_a_later_notice_held_as_usual_removes_an_applied_cancellation(
    announcement_course,
):
    first = await announcement_course.post()
    applied = await announcement_course.applied(first, date(2026, 11, 19))

    later = await announcement_course.post(
        2, text="11/19 照常上課", posted=timedelta(days=1), scores={"class_change": 0.95}
    )
    await announcement_course.extract(HELD_19)

    (item,) = await announcement_course.items(later)
    assert (item.action, item.state, item.course_change_id) == ("remove", "pending", applied)
    assert item.evidence == "11/19 照常上課"
    assert [c.id for c in await announcement_course.changes()] == [applied]


async def test_a_later_notice_held_as_usual_contradicts_a_pending_cancellation(
    announcement_course,
):
    await announcement_course.post()
    await announcement_course.extract(CANCEL_19)

    later = await announcement_course.post(
        2, text="11/19 照常上課", posted=timedelta(days=1), scores={"class_change": 0.95}
    )
    await announcement_course.extract(HELD_19)

    (item,) = await announcement_course.items()
    assert item.state == "pending" and not item.passes_checks
    assert item.checks["contradiction"] == {"ok": False, "announcement_id": later}
    assert await announcement_course.items(later) == []


async def test_an_item_held_while_a_later_notice_is_stored_is_marked_once_it_is_let_go(
    announcement_course,
):
    """An approval that holds the item refuses once the notice is stored, and
    the next one cannot take the item before it shows the contradiction."""
    await announcement_course.post()
    await announcement_course.extract(CANCEL_19)
    (item,) = await announcement_course.items()
    later = await announcement_course.post(
        2, text="11/19 照常上課", posted=timedelta(days=1), scores={"class_change": 0.95}
    )

    async with announcement_course.factory() as approval:
        await approval.get(CourseAnnouncementItem, item.id, with_for_update=True)
        storing = asyncio.create_task(announcement_course.extract(HELD_19))
        async with asyncio.timeout(10):
            while not await approval.scalar(
                select(func.count()).where(
                    CourseAnnouncementExtraction.announcement_id == later,
                    CourseAnnouncementExtraction.status == "done",
                )
            ):
                await asyncio.sleep(0.01)
        free = select(func.pg_try_advisory_xact_lock(
            func.hashtextextended(f"course_announcement_item|{item.id}", 0)
        ))
        assert not await approval.scalar(free)
        await approval.rollback()
        await storing
        assert await approval.scalar(free)

    (item,) = await announcement_course.items()
    assert item.checks["contradiction"] == {"ok": False, "announcement_id": later}


async def test_the_session_that_has_approvals_refused_never_idles_out(announcement_course):
    async with announcement_course.factory() as session:
        await refuse_approvals(session, [1])
        idle = await session.scalar(
            text("SELECT current_setting('idle_in_transaction_session_timeout')")
        )
    assert idle == "0"


async def test_a_later_notice_held_as_usual_leaves_an_applied_room_change(announcement_course):
    first = await announcement_course.post(text="11/19 改到 IB-302")
    applied = await announcement_course.applied(
        first, date(2026, 11, 19), kind="room", room="IB-302"
    )

    later = await announcement_course.post(
        2, text="11/19 照常上課", posted=timedelta(days=1), scores={"class_change": 0.95}
    )
    await announcement_course.extract(HELD_19)

    assert await announcement_course.items(later) == []
    assert [c.id for c in await announcement_course.changes()] == [applied]


async def test_a_later_notice_held_as_usual_does_not_contradict_a_pending_room_change(
    announcement_course,
):
    text = "11/19 改到 IB-302"
    await announcement_course.post(text=text, scores={"class_change": 0.98})
    await announcement_course.extract(
        extraction_answer(
            labels=["class_change"],
            course_changes=[extracted_change(kind="room", room="IB-302", evidence=text)],
        )
    )

    await announcement_course.post(
        2, text="11/19 照常上課", posted=timedelta(days=1), scores={"class_change": 0.95}
    )
    await announcement_course.extract(HELD_19)

    (item,) = await announcement_course.items()
    assert item.checks["contradiction"] == {"ok": True, "announcement_id": None}


@pytest.mark.parametrize(
    ("held", "removed"),
    [("11/19 恢復實體上課", True), ("11/19 照常上課", False)],
    ids=["in-person", "as-usual"],
)
async def test_a_later_notice_holding_the_day_in_person_removes_an_applied_online_class(
    announcement_course, held, removed
):
    first = await announcement_course.post(text="11/19 改為線上上課")
    applied = await announcement_course.applied(first, date(2026, 11, 19), kind="online")
    later = await announcement_course.post(
        2, text=held, posted=timedelta(days=1), scores={"class_change": 0.95}
    )

    await announcement_course.extract(
        extraction_answer(
            labels=["class_change"], held_as_usual=[{"date": "2026-11-19", "evidence": held}]
        )
    )

    items = await announcement_course.items(later)
    assert [(i.action, i.course_change_id) for i in items] == (
        [("remove", applied)] if removed else []
    )


async def test_a_later_notice_holding_the_day_in_person_contradicts_a_pending_online_class(
    announcement_course,
):
    text = "11/19 改為線上上課"
    await announcement_course.post(text=text, scores={"class_change": 0.98})
    await announcement_course.extract(
        extraction_answer(
            labels=["class_change"],
            course_changes=[extracted_change(kind="online", evidence=text)],
        )
    )
    held = "11/19 恢復實體上課"
    later = await announcement_course.post(
        2, text=held, posted=timedelta(days=1), scores={"class_change": 0.95}
    )

    await announcement_course.extract(
        extraction_answer(
            labels=["class_change"], held_as_usual=[{"date": "2026-11-19", "evidence": held}]
        )
    )

    (item,) = await announcement_course.items()
    assert item.checks["contradiction"] == {"ok": False, "announcement_id": later}


async def test_a_group_only_later_post_contradicts_and_leaves_the_decision(
    announcement_course,
):
    await announcement_course.post()
    await announcement_course.extract(CANCEL_19)

    later = await announcement_course.post(
        2,
        text="11/19 照常上課",
        posted=timedelta(days=1),
        scores={"class_change": 0.95},
        group_id=12,
    )
    await announcement_course.extract(HELD_19)

    (item,) = await announcement_course.items()
    assert (item.state, item.checks["contradiction"]["announcement_id"]) == ("pending", later)


async def test_an_older_announcement_extracted_after_a_later_held_notice_is_contradicted(
    announcement_course,
):
    await announcement_course.post()
    later = await announcement_course.post(
        2, text="11/19 照常上課", posted=timedelta(days=1), scores={"class_change": 0.95}
    )
    # The later post goes to the LLM first.
    await announcement_course.extract(HELD_19)
    await announcement_course.extract(CANCEL_19)

    (item,) = await announcement_course.items()
    assert (item.action, item.state, item.passes_checks) == ("add", "pending", False)
    assert item.checks["contradiction"] == {"ok": False, "announcement_id": later}


async def test_an_applied_change_extracted_again_after_a_later_held_notice_is_removed(
    announcement_course,
):
    first = await announcement_course.post()
    await announcement_course.post(
        2, text="11/19 照常上課", posted=timedelta(days=1), scores={"class_change": 0.95}
    )
    await announcement_course.extract(HELD_19)
    applied = await announcement_course.applied(first, date(2026, 11, 19))

    await announcement_course.extract(CANCEL_19)

    (item,) = await announcement_course.items(first)
    assert (item.action, item.state, item.course_change_id) == ("remove", "pending", applied)


async def test_storing_a_new_version_of_the_later_post_lifts_the_contradiction(
    announcement_course,
):
    await announcement_course.post()
    await announcement_course.extract(CANCEL_19)
    await announcement_course.post(
        2, text="11/19 照常上課", posted=timedelta(days=1), scores={"class_change": 0.95}
    )
    await announcement_course.extract(HELD_19)

    await announcement_course.post(
        2,
        text="投影片已上傳",
        posted=timedelta(days=1),
        edited=timedelta(hours=1),
        scores={"materials": 0.97},
    )

    (item,) = await announcement_course.items()
    assert item.checks["contradiction"] == {"ok": True, "announcement_id": None}
    assert item.passes_checks


async def test_facts_whose_days_have_passed_are_past_at_extraction(announcement_course):
    announcement_course.now = datetime(2026, 11, 20, 4, 0, tzinfo=UTC)
    await announcement_course.post(text="11/19（四）停課，11/18 已補課")

    await announcement_course.extract(
        extraction_answer(
            labels=["class_cancel"],
            course_changes=[extracted_change()],
            makeup_classes=[
                {
                    "date": "2026-11-18",
                    "start_time": None,
                    "end_time": None,
                    "periods": None,
                    "room": None,
                    "evidence": "11/18 已補課",
                }
            ],
        )
    )

    assert [(i.kind, i.state) for i in await announcement_course.items()] == [
        ("course_change", "past"),
        ("makeup", "past"),
    ]


async def test_the_daily_pass_marks_waiting_items_past_the_next_day_in_taipei(
    announcement_course,
):
    await announcement_course.post(text="11/19（四）停課，11/20 小考；期末考另行公告")
    # On a Friday, when the course has no class.
    exam = extracted_exam(kind="quiz", date="2026-11-20", evidence="11/20 小考")
    undated = {**exam, "kind": "final", "date": None, "evidence": "期末考另行公告"}
    await announcement_course.extract(
        extraction_answer(
            labels=["class_cancel", "exam_info"],
            course_changes=[extracted_change()],
            exams=[exam, undated],
        )
    )
    factory = announcement_course.factory

    # 23:59 on 11/20 in Taipei, then midnight.
    assert await mark_past_items(factory, datetime(2026, 11, 20, 15, 59, tzinfo=UTC)) == 1
    assert await mark_past_items(factory, datetime(2026, 11, 20, 16, 0, tzinfo=UTC)) == 1

    assert [(i.kind, i.state) for i in await announcement_course.items()] == [
        ("course_change", "past"),
        ("exam", "past"),
        ("exam", "info"),
    ]


async def test_a_re_extract_leaves_one_current_set_of_exams(announcement_course):
    key = await announcement_course.post(text="期末考 1/5")
    answer = extraction_answer(labels=["exam_info"], exams=[FINAL])
    await announcement_course.extract(answer)
    async with announcement_course.factory() as session:
        assert await queue_extractions(session, "1151", CourseAnnouncement.id == key) == 1
        await session.commit()
    announcement_course.now += timedelta(minutes=1)

    await announcement_course.extract(answer)

    assert [(i.kind, i.state) for i in await announcement_course.items()] == [
        ("exam", "superseded"),
        ("exam", "info"),
    ]


async def test_an_edited_post_leaves_one_current_set_of_exams(announcement_course):
    await announcement_course.post(text="期末考 1/5")
    await announcement_course.extract(extraction_answer(labels=["exam_info"], exams=[FINAL]))

    await announcement_course.post(text="更正：期末考 1/6", edited=timedelta(hours=1))
    assert [i.state for i in await announcement_course.items()] == ["superseded"]
    await announcement_course.extract(
        extraction_answer(
            labels=["exam_info"],
            exams=[{**FINAL, "date": "2027-01-06", "evidence": "更正：期末考 1/6"}],
        )
    )

    items = await announcement_course.items()
    assert [(i.state, i.payload["date"]) for i in items] == [
        ("superseded", "2027-01-05"),
        ("info", "2027-01-06"),
    ]


async def test_a_store_shares_the_term_and_changes_it_reads_under_the_course_lock(
    announcement_course, prepared_engine
):
    """A key share lock, since the portal updates a change FOR NO KEY UPDATE
    before it takes the course lock."""
    await announcement_course.post()
    seen: list[str] = []

    def record(_conn, _cursor, statement, *_args) -> None:
        seen.append(statement)

    event.listen(prepared_engine.sync_engine, "before_cursor_execute", record)
    try:
        await announcement_course.extract(CANCEL_19)
    finally:
        event.remove(prepared_engine.sync_engine, "before_cursor_execute", record)

    locks = {
        table: [s.split(" FOR ", 1)[1] for s in seen if f"FROM {table}" in s and " FOR " in s]
        for table in ("semester_terms", "course_changes")
    }
    assert locks == {
        "semester_terms": ["KEY SHARE"],
        "course_changes": ["KEY SHARE OF course_changes"],
    }


async def test_the_daily_pass_is_scheduled_after_midnight_in_taipei(test_settings):
    settings = test_settings.model_copy(
        update={"announcement_classifier_url": "http://classifier.test:40002"}
    )
    scheduler = build_scheduler(async_sessionmaker(), object(), settings, llm=object())

    job = scheduler.get_job("course_announcement_past")
    fields = {f.name: str(f) for f in job.trigger.fields if not f.is_default}
    assert fields == {"hour": "0", "minute": "5"}
    assert str(job.trigger.timezone) == "Asia/Taipei"
    assert build_scheduler(
        async_sessionmaker(), object(), test_settings, llm=object()
    ).get_job("course_announcement_past") is None


# --- What an operator did by hand ---------------------------------------------


async def _by_hand(announcement_course, item_id: int, **values) -> None:
    """Item `item_id` as the Course changes page leaves it after an operator
    edits or deletes the change it wrote."""
    async with announcement_course.factory() as session:
        await session.execute(
            update(CourseAnnouncementItem).where(CourseAnnouncementItem.id == item_id)
            .values(**values)
        )
        await session.commit()


async def _decisions(announcement_course, item_id: int) -> list[tuple]:
    async with announcement_course.factory() as session:
        rows = await session.execute(
            select(CourseAnnouncementItemDecision.decided_by,
                   CourseAnnouncementItemDecision.action,
                   CourseAnnouncementItemDecision.payload)
            .where(CourseAnnouncementItemDecision.item_id == item_id)
            .order_by(CourseAnnouncementItemDecision.id)
        )
        return [tuple(r) for r in rows]


async def test_an_edit_over_a_change_an_operator_edited_waits_on_their_choice(
    announcement_course,
):
    key = await announcement_course.post(text="11/19 第 6、7 節改到 IB-302")
    await announcement_course.extract(
        extraction_answer(labels=["class_change"], course_changes=[_room("IB-302", "6")])
    )
    (first,) = await announcement_course.items()
    change = await announcement_course.applied(
        key, date(2026, 11, 19), kind="room", room="IB-305", periods=["6"]
    )
    edited_at = datetime(2026, 11, 14, 2, 0, tzinfo=UTC)
    await _by_hand(
        announcement_course, first.id, state="edited", course_change_id=change,
        edited_by="lead@example.com", edited_at=edited_at,
    )

    await announcement_course.post(text="11/19 第 6 節改到 IB-303", edited=timedelta(hours=1))
    await announcement_course.extract(
        extraction_answer(labels=["class_change"], course_changes=[_room("IB-303", "6")]),
        auto_apply=True,
    )

    item = (await announcement_course.items())[-1]
    assert (item.action, item.state, item.course_change_id) == ("replace", "pending", change)
    assert (item.edited_by, item.edited_at) == ("lead@example.com", edited_at)
    assert item.reextracted_payload == item.payload
    assert item.payload["room"] == "IB-303"
    assert await _decisions(announcement_course, item.id) == [
        ("course-announcements", "reextracted", item.payload)
    ]
    assert [c.room for c in await announcement_course.changes()] == ["IB-305"]


async def test_a_change_an_operator_deleted_stated_again_waits_on_their_choice(
    announcement_course,
):
    await announcement_course.post()
    await announcement_course.extract(CANCEL_19)
    (first,) = await announcement_course.items()
    await _by_hand(announcement_course, first.id, state="removed", deleted_change_id=4321)

    await announcement_course.post(text="提醒：11/19（四）停課", edited=timedelta(hours=1))
    await announcement_course.extract(CANCEL_19, auto_apply=True)

    item = (await announcement_course.items())[-1]
    assert (item.action, item.state, item.deleted_change_id) == ("add", "pending", 4321)
    assert await _decisions(announcement_course, item.id) == [
        ("course-announcements", "reextracted", item.payload)
    ]
    # Never applied while it waits.
    assert await announcement_course.changes() == []


async def _by_hand_on_change(announcement_course, change_id: int, action: str) -> None:
    """Change `change_id` edited or deleted on the Course changes page, as far
    as its history goes (portal/app/routes/course_changes.py `_keep_history`)."""
    async with announcement_course.factory() as session:
        await session.execute(text(
            "INSERT INTO course_change_history (change_id, term_code, changed_by, action, before)"
            " SELECT id, term_code, 'lead@example.com', :action, to_jsonb(c)"
            " FROM course_changes AS c WHERE id = :id"
        ), {"id": change_id, "action": action})
        if action == "deleted":
            await session.execute(
                text("DELETE FROM course_changes WHERE id = :id"), {"id": change_id}
            )
        await session.commit()


async def test_a_change_moved_by_hand_then_deleted_is_matched_as_it_was_deleted(
    announcement_course,
):
    key = await announcement_course.post()
    await announcement_course.extract(CANCEL_19)
    (first,) = await announcement_course.items()
    moved = await announcement_course.applied(key, date(2026, 11, 16))
    await _by_hand_on_change(announcement_course, moved, "deleted")
    await _by_hand(announcement_course, first.id, state="removed", deleted_change_id=moved)

    await announcement_course.post(text="11/16（一）停課", edited=timedelta(hours=1))
    await announcement_course.extract(
        extraction_answer(
            labels=["class_cancel"],
            course_changes=[extracted_change(start_date="2026-11-16", end_date="2026-11-16",
                                             evidence="11/16（一）停課")],
        )
    )

    item = (await announcement_course.items())[-1]
    assert (item.action, item.deleted_change_id) == ("add", moved)


async def test_an_edit_over_a_change_added_by_hand_and_edited_waits_on_a_choice(
    announcement_course,
):
    """A change added by hand from the announcement has no item; its history
    says an operator edited it."""
    key = await announcement_course.post(text="11/19 第 6 節改到 IB-305")
    change = await announcement_course.applied(
        key, date(2026, 11, 19), kind="room", room="IB-305", periods=["6"]
    )
    await _by_hand_on_change(announcement_course, change, "edited")

    await announcement_course.post(text="11/19 第 6 節改到 IB-303", edited=timedelta(hours=1))
    await announcement_course.extract(
        extraction_answer(labels=["class_change"], course_changes=[_room("IB-303", "6")])
    )

    item = (await announcement_course.items())[-1]
    assert (item.action, item.course_change_id, item.edited_by) == (
        "replace", change, "lead@example.com",
    )
    assert item.reextracted_payload == item.payload


@pytest.mark.parametrize("wrote", ["item", "operator"])
async def test_a_change_moved_by_hand_to_another_day_stated_again_waits_on_a_choice(
    announcement_course, wrote
):
    """The post still states the first day: one replace item, not an add for
    that day beside a removal of the operator's change."""
    key = await announcement_course.post()
    await announcement_course.extract(CANCEL_19)
    (first,) = await announcement_course.items()
    change = await announcement_course.applied(key, date(2026, 11, 19))
    if wrote == "item":
        await _by_hand(
            announcement_course, first.id, state="edited", course_change_id=change,
            edited_by="lead@example.com", edited_at=datetime(2026, 11, 14, 2, 0, tzinfo=UTC),
        )
    await _by_hand_on_change(announcement_course, change, "edited")
    async with announcement_course.factory() as session:
        await session.execute(text(
            "UPDATE course_changes SET start_date = '2026-11-16', end_date = '2026-11-16'"
            " WHERE id = :id"
        ), {"id": change})
        await session.commit()
    before = {i.id for i in await announcement_course.items()}

    await announcement_course.post(text="提醒：11/19（四）停課", edited=timedelta(hours=1))
    await announcement_course.extract(CANCEL_19, auto_apply=True)

    (item,) = [i for i in await announcement_course.items() if i.id not in before]
    assert (item.action, item.state, item.course_change_id, item.edited_by) == (
        "replace", "pending", change, "lead@example.com",
    )
    assert item.reextracted_payload == item.payload
    assert item.payload["start_date"] == "2026-11-19"
    assert [c.start_date for c in await announcement_course.changes()] == [date(2026, 11, 16)]


async def test_a_change_added_by_hand_and_deleted_stated_again_waits_on_a_choice(
    announcement_course,
):
    key = await announcement_course.post()
    change = await announcement_course.applied(key, date(2026, 11, 19))
    await _by_hand_on_change(announcement_course, change, "deleted")

    await announcement_course.post(text="提醒：11/19（四）停課", edited=timedelta(hours=1))
    await announcement_course.extract(CANCEL_19, auto_apply=True)

    item = (await announcement_course.items())[-1]
    assert (item.action, item.state, item.deleted_change_id) == ("add", "pending", change)
    assert await announcement_course.changes() == []


async def test_a_change_added_by_hand_moved_then_deleted_is_matched_as_first_added(
    announcement_course,
):
    key = await announcement_course.post()
    change = await announcement_course.applied(key, date(2026, 11, 19))
    await _by_hand_on_change(announcement_course, change, "edited")
    async with announcement_course.factory() as session:
        await session.execute(text(
            "UPDATE course_changes SET start_date = '2026-11-16', end_date = '2026-11-16'"
            " WHERE id = :id"
        ), {"id": change})
        await session.commit()
    await _by_hand_on_change(announcement_course, change, "deleted")

    await announcement_course.post(text="提醒：11/19（四）停課", edited=timedelta(hours=1))
    await announcement_course.extract(CANCEL_19, auto_apply=True)

    item = (await announcement_course.items())[-1]
    assert (item.action, item.state, item.deleted_change_id) == ("add", "pending", change)
    assert await announcement_course.changes() == []


async def test_a_change_an_operator_deleted_is_not_what_another_day_states(
    announcement_course,
):
    await announcement_course.post()
    await announcement_course.extract(CANCEL_19)
    (first,) = await announcement_course.items()
    await _by_hand(announcement_course, first.id, state="removed", deleted_change_id=4321)

    await announcement_course.post(text="11/16（一）停課", edited=timedelta(hours=1))
    await announcement_course.extract(
        extraction_answer(
            labels=["class_cancel"],
            course_changes=[extracted_change(start_date="2026-11-16", end_date="2026-11-16",
                                             evidence="11/16（一）停課")],
        )
    )

    item = (await announcement_course.items())[-1]
    assert (item.action, item.deleted_change_id) == ("add", None)
    assert await _decisions(announcement_course, item.id) == []
