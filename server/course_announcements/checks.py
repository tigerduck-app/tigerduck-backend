"""The checks an extracted course change must pass before it may change
`course_changes` without an operator.

The rules a change keeps against the course's class times and its other
changes are the database's `course_change_violations`
(server/academic_calendar/models.py), which the portal calls too; a caller
takes `lock_courses` first, in the transaction that writes.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy import bindparam, select, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.types import Date, SmallInteger, Text

from server.academic_calendar.models import CourseChange, SemesterTerm
from server.academic_calendar.periods import PERIOD_RANK
from server.academic_calendar.terms import TermDates

ROOM_MAX = 128
# The fields of a change besides its days, which tell two changes of a day apart.
VALUE_FIELDS = ("periods", "room", "start_time", "end_time", "note_zh")
# As in `course_change_violations` (server/academic_calendar/models.py), a room
# change and an online class clash, since both say where the class is held.
_PLACE_KINDS = frozenset({"room", "online"})
_KIND_FIELDS = {
    "cancelled": ("note_zh",),
    "room": ("room",),
    "start": ("start_time",),
    "end": ("end_time",),
    "assessment": ("note_zh", "note_en"),
    "online": ("note_zh",),
    "note": ("note_zh",),
}
_OPTIONAL_FIELDS = frozenset({"cancelled", "online"})
# The labels both the classifier and the extraction must give a change of a kind.
_LABELS = {
    "cancelled": frozenset({"class_cancel"}),
    "assessment": frozenset({"exam_info", "exam_change"}),
}
_CLASS_CHANGE = frozenset({"class_change"})
# An exam's own room and times, each with the kind of change that states it.
_EXAM_DETAILS = (("room", "room"), ("start_time", "start"), ("end_time", "end"))
#: The assessment an extracted exam of each kind becomes, named as the
#: portal's presets name it (portal/web/src/pages/course-changes/ChangeDialog.tsx).
EXAM_NAMES = {
    "midterm": ("期中考", "Midterm exam"),
    "final": ("期末考", "Final exam"),
    "quiz": ("小考", "Quiz"),
    "midterm_presentation": ("期中簡報", "Midterm presentation"),
    "final_presentation": ("期末簡報", "Final presentation"),
}
#: The note of a recorded lecture, which is a cancelled class, named as the
#: portal's preset names it; a cancelled class takes no other.
RECORDED_LECTURE = ("錄影授課", "Recorded lecture")
# The recorded lecture's note as the extraction may word or punctuate it.
_RECORDED = re.compile(r"[\s。.！!]*(?:改為|改成|改)?(?:線上)?錄影授課[\s。.！!]*")
# The words in a presentation's name that tell a midterm one from a final one.
_TERM_HALVES = {"midterm": ("期中", "midterm"), "final": ("期末", "final")}

_LOCK = text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))")
_VIOLATIONS = text(
    "SELECT code, day, change_id FROM course_change_violations("
    ":term, :course, :kind, :mode, :first, :last, :excluded, :periods, :editing)"
).bindparams(
    bindparam("first", type_=Date),
    bindparam("last", type_=Date),
    bindparam("excluded", type_=ARRAY(SmallInteger)),
    bindparam("periods", type_=ARRAY(Text)),
)
_MEETING_WEEKDAYS = text(
    "SELECT m.weekday FROM term_courses AS t CROSS JOIN LATERAL course_meetings(t.schedule_json)"
    " AS m WHERE t.semester = :term AND t.course_no = :course"
)
_NOT_CLASS_DAY = {"no_meetings", "no_class_day", "holiday"}
# How far past the term's last day a range may end and still mean "until the
# end of the term", which the LLM writes as the end of a month.
_TERM_END_SLACK = timedelta(days=31)
# How much earlier than the first period a class may be moved to start.
_EARLY_START = timedelta(minutes=30)

# Monday to Sunday.
ZH_WEEKDAYS = "一二三四五六日"
# The letters NTUST's timetable writes before a period: M2 is Monday's second.
_WEEKDAY_LETTERS = "MTWRFSU"
_PERIODS = tuple(PERIOD_RANK)
_PERIOD_SPAN = re.compile(r"(10|[1-9A-D])\s*[-–~]\s*(10|[1-9A-D])")
_WEEKDAY_CHARS = {char: n for n, char in enumerate(ZH_WEEKDAYS, start=1)} | {"天": 7}
_ZH_WEEKDAY = re.compile(r"(?:週|周|星期|禮拜)([一二三四五六日天])|[（(]([一二三四五六日])[）)]")
_EN_WEEKDAYS = {
    "mon": 1, "monday": 1, "tue": 2, "tues": 2, "tuesday": 2, "wed": 3, "wednesday": 3,
    "thu": 4, "thur": 4, "thurs": 4, "thursday": 4, "fri": 5, "friday": 5,
    "sat": 6, "saturday": 6, "sun": 7, "sunday": 7,
}
_EN_WEEKDAY = re.compile(
    r"\b(" + "|".join(sorted(_EN_WEEKDAYS, key=len, reverse=True)) + r")\b", re.IGNORECASE
)
# A day held as usual in these words is held in person, which ends an online class too.
_IN_PERSON = re.compile(r"實體|面授|in[- ]person|face[- ]to[- ]face", re.IGNORECASE)


def change_payload(fact: Mapping[str, Any]) -> dict[str, Any]:
    """An extracted change in `course_changes` field names, with only its
    kind's own value, as the portal reads a change; a cancelled class keeps
    only the note of a recorded lecture (`RECORDED_LECTURE`)."""
    periods = normalize_periods(fact["periods"], _weekdays(fact, *days_of(fact)))
    own = _KIND_FIELDS.get(fact["kind"], ())
    values = {field: _strip(fact[field]) if field in own else None for field in VALUE_FIELDS[1:]}
    note = (values["note_zh"], None)
    if fact["kind"] == "cancelled":
        recorded = _RECORDED.fullmatch(note[0] or "")
        note = RECORDED_LECTURE if recorded else (None, None)
    return {
        "kind": fact["kind"],
        "mode": fact["mode"],
        "start_date": fact["start_date"],
        "end_date": fact["end_date"],
        "excluded_weekdays": sorted(set(fact["excluded_weekdays"])),
        "periods": periods,
        **values,
        "note_zh": note[0],
        "note_en": note[1],
    }


def normalize_periods(
    periods: Sequence[str] | None, weekdays: Collection[int]
) -> list[str] | None:
    """Extracted periods as NTUST names them (`_periods`), in its order when
    each is a period."""
    if not periods:
        return periods
    named = _periods(periods, weekdays)
    if set(named) <= set(PERIOD_RANK):
        return sorted(set(named), key=PERIOD_RANK.__getitem__)
    return named


def _periods(periods: Iterable[str], weekdays: Collection[int]) -> list[str]:
    """Periods as NTUST names them: without the timetable's weekday letter
    when `weekdays` is that weekday alone (W2 on a Wednesday), a range spelt
    out."""
    named = []
    for period in (p.strip() for p in periods):
        if len(period) > 1 and {_WEEKDAY_LETTERS.find(period[0]) + 1} == set(weekdays):
            period = period[1:]
        span = _PERIOD_SPAN.fullmatch(period)
        if span and PERIOD_RANK[span[1]] <= PERIOD_RANK[span[2]]:
            named.extend(_PERIODS[PERIOD_RANK[span[1]] : PERIOD_RANK[span[2]] + 1])
        else:
            named.append(period)
    return named


def within_term(payload: dict[str, Any], term_days: TermDates | None) -> dict[str, Any]:
    """A range that starts in the term and runs up to `_TERM_END_SLACK` past
    its last day ending on that day, as a post's "until the end of the term"
    means; a later end is a wrong date the term check shows."""
    first, last = days_of(payload)
    if (
        term_days is None
        or payload["mode"] != "range"
        or not first <= term_days[1] < last <= term_days[1] + _TERM_END_SLACK
    ):
        return payload
    return {**payload, "end_date": term_days[1].isoformat()}


def stated_changes(
    output: Mapping[str, Any], listed: Collection[str], term_days: TermDates | None
) -> tuple[dict[str, Any], ...]:
    """The changes an extraction states, as its items take them: rooms
    normalized, a range to the end of the term shortened (`within_term`) and
    each dated exam an assessment."""
    output = normalize_rooms(output, listed)
    return tuple(
        within_term(change_payload(fact), term_days) for fact in output["course_changes"]
    ) + tuple(exam_payload(exam) for exam in output["exams"] if exam["date"])


def exam_payload(exam: Mapping[str, Any]) -> dict[str, Any]:
    """An extracted exam with a date as an assessment of the course's
    meetings that day, named by its kind (`EXAM_NAMES`), a presentation by
    the half of the term its name states; any other exam keeps its
    extracted Chinese name and has no English one, which an operator gives
    it."""
    kind = exam["kind"]
    if kind == "presentation":
        name = (exam.get("name") or "").casefold()
        halves = [half for half, words in _TERM_HALVES.items() if any(w in name for w in words)]
        kind = f"{halves[0]}_presentation" if len(halves) == 1 else kind
    note_zh, note_en = EXAM_NAMES.get(kind, (_strip(exam.get("name")), None))
    return {
        "kind": "assessment",
        "mode": "day",
        "start_date": exam["date"],
        "end_date": exam["date"],
        "excluded_weekdays": [],
        "periods": None,
        "room": None,
        "start_time": None,
        "end_time": None,
        "note_zh": note_zh,
        "note_en": note_en,
    }


def exam_details(
    exams: Iterable[Mapping[str, Any]], changes: Iterable[Mapping[str, Any]]
) -> dict[str, bool]:
    """The exam details check of an assessment: each room and time its exams
    state is one an extracted change of the exam's day states too, since an
    assessment keeps the meeting's own room and times."""
    changes = list(changes)

    def stated(exam: Mapping[str, Any], field: str, kind: str) -> bool:
        value = _strip(exam[field])
        return not value or any(
            change["kind"] == kind
            and change[field] == value
            and covers_day(change, date.fromisoformat(exam["date"]))
            for change in changes
        )

    return {
        "ok": all(stated(exam, field, kind) for exam in exams for field, kind in _EXAM_DETAILS)
    }


def _strip(value: str | None) -> str | None:
    return value.strip() if isinstance(value, str) else value


# A course's rooms by "weekday-period". The apps upload the map, so anything
# but an object reads as none.
_ROOM_MAP = "CASE jsonb_typeof(classroom_map) WHEN 'object' THEN classroom_map ELSE '{}' END"
# The apps upload the rooms, so a room counts once this many students'
# timetables list it, and a term keeps its most listed ones.
_MIN_ROOM_STUDENTS = 2
_MAX_ROOMS = 2000
_LISTED_ROOMS = text(
    f"""
SELECT upper(btrim(r.room)) AS room
FROM user_courses AS u
CROSS JOIN LATERAL (
    SELECT u.classroom
    UNION ALL
    SELECT value FROM jsonb_each_text({_ROOM_MAP})
) AS r(room)
WHERE u.semester = :term AND u.course_no IS NOT NULL AND u.enrollment_status = 'enrolled'
  AND btrim(r.room) ~ '^[A-Za-z][A-Za-z0-9]{{0,3}}-'
GROUP BY 1
HAVING count(DISTINCT u.user_id) >= :students
ORDER BY count(DISTINCT u.user_id) DESC, 1
LIMIT :limit
"""
)
_ROOM_FACTS = ("course_changes", "makeup_classes", "exams")
# A room as a post writes it, one form per length of its building code: a
# building's name at most, the code, then a hyphen or the number's first digit.
_ROOM_FORMS = tuple(
    re.compile(
        rf"(?:[^\x00-\x7f\s]*大樓|lab\b)?\s*([a-z][a-z0-9]{{{n}}})(\s*[-–—]\s*|\s*(?=[0-9]))"
        r"([0-9a-z]+(?:-[0-9a-z]+)*)",
        re.IGNORECASE,
    )
    for n in range(4)
)


async def listed_rooms(session: AsyncSession, term: str) -> frozenset[str]:
    """The term's timetable rooms, upper-cased, that `_MIN_ROOM_STUDENTS`
    students' timetables list, the `_MAX_ROOMS` most listed."""
    return frozenset(
        await session.scalars(
            _LISTED_ROOMS,
            {"term": term, "students": _MIN_ROOM_STUDENTS, "limit": _MAX_ROOMS},
        )
    )


def normalize_room(room: str | None, listed: Collection[str]) -> str | None:
    """`room` written as the timetable writes it when that is a room of
    `listed`: TR-313 for TR313, TR 313, Tr313, ＴＲ３１３, 研揚大樓TR313 or Lab
    TR-313. A one-letter code needs its hyphen (R10 stays). A room that reads
    as no listed room, or as two (IB305 when both IB-305 and IB3-05 are),
    is only stripped."""
    if not isinstance(room, str):
        return room
    written = unicodedata.normalize("NFKC", room).strip()
    forms = {
        f"{found[1]}-{found[3]}".upper()
        for form in _ROOM_FORMS
        if (found := form.fullmatch(written)) and (len(found[1]) > 1 or found[2].strip())
    }.intersection(listed)
    return forms.pop() if len(forms) == 1 else room.strip()


def normalize_rooms(output: Mapping[str, Any], listed: Collection[str]) -> dict[str, Any]:
    """An extraction with the room of every fact normalized (`normalize_room`)."""
    return {
        **output,
        **{
            key: [{**fact, "room": normalize_room(fact["room"], listed)} for fact in output[key]]
            for key in _ROOM_FACTS
        },
    }


def stored_payload(change: CourseChange) -> dict[str, Any]:
    """A stored change in the shape of `change_payload`."""
    return {
        "kind": change.kind,
        "mode": change.mode,
        "start_date": change.start_date.isoformat(),
        "end_date": change.end_date.isoformat(),
        "excluded_weekdays": sorted(change.excluded_weekdays),
        "periods": change.periods,
        **{field: getattr(change, field) for field in VALUE_FIELDS[1:]},
        "note_en": change.note_en,
    }


def days_of(payload: Mapping[str, Any]) -> tuple[date, date]:
    return date.fromisoformat(payload["start_date"]), date.fromisoformat(payload["end_date"])


def covers_day(payload: Mapping[str, Any], day: date) -> bool:
    """Whether a change, as a payload, reaches `day`: in its range and not on
    a weekday it leaves out."""
    first, last = days_of(payload)
    return first <= day <= last and day.isoweekday() not in payload["excluded_weekdays"]


def same_class_time(one: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    """Whether two changes, as payloads, reach a class time in common: a day
    both cover and a period both name, no periods being the whole day."""
    if (
        one["periods"] is not None
        and other["periods"] is not None
        and not set(one["periods"]) & set(other["periods"])
    ):
        return False
    first = max(days_of(one)[0], days_of(other)[0])
    last = min(days_of(one)[1], days_of(other)[1])
    left_out = set(one["excluded_weekdays"]) | set(other["excluded_weekdays"])
    # A week of the days both span holds every weekday they could share.
    return any(
        (first + timedelta(days=n)).isoweekday() not in left_out
        for n in range(min((last - first).days + 1, 7))
    )


async def lock_courses(
    session: AsyncSession, term: str, course_nos: Iterable[str]
) -> TermDates | None:
    """Take the lock every writer of `course_changes` takes for each course,
    in order, then the term's row FOR KEY SHARE. Returns the term's first
    and last day of classes, None for a term not published."""
    for course_no in sorted(set(course_nos)):
        await session.execute(_LOCK, {"key": f"course_changes|{term}|{course_no}"})
    row = (
        await session.execute(
            select(SemesterTerm.start_date, SemesterTerm.end_date)
            .where(SemesterTerm.code == term)
            .with_for_update(read=True, key_share=True)
        )
    ).first()
    return None if row is None else (row.start_date, row.end_date)


async def meeting_weekdays(session: AsyncSession, term: str, course_no: str) -> frozenset[int]:
    """The ISO weekdays the course meets on in the term, none when no student
    takes it with class times."""
    return frozenset(
        await session.scalars(_MEETING_WEEKDAYS, {"term": term, "course": course_no})
    )


async def is_class_day(session: AsyncSession, term: str, course_no: str, day: date) -> bool:
    """Whether the course meets on `day` in the term, a holiday not."""
    found = await session.execute(
        _VIOLATIONS,
        {
            "term": term, "course": course_no, "kind": "assessment", "mode": "day",
            "first": day, "last": day, "excluded": [], "periods": None, "editing": None,
        },
    )
    return not {row.code for row in found} & _NOT_CLASS_DAY


@dataclass(frozen=True)
class Announcement:
    """What the checks read of an announcement and its extraction."""

    text: str
    labels: Sequence[str]
    group_id: int
    posted_at: datetime
    visible_from: datetime | None
    llm_labels: Sequence[str]
    certain: bool


def passes(checks: Mapping[str, Mapping[str, Any]]) -> bool:
    return all(check["ok"] for check in checks.values())


async def check_change(
    session: AsyncSession,
    *,
    term: str,
    term_days: TermDates | None,
    course_no: str,
    payload: Mapping[str, Any],
    evidence: str,
    announcement: Announcement,
    first_period_start: time,
    editing: int | None = None,
) -> dict[str, dict[str, Any]]:
    """Each check of `payload` for `course_no`, by name, each with `ok`.
    `first_period_start` is when the first period starts; no class starts or
    ends more than `_EARLY_START` earlier, so an earlier time is an evening
    one read on a 12-hour clock."""
    first, last = days_of(payload)
    periods = payload["periods"]
    well_formed = _well_formed(payload, first, last, first_period_start)
    found = (
        await session.execute(
            _VIOLATIONS,
            {
                "term": term,
                "course": course_no,
                "kind": payload["kind"],
                "mode": payload["mode"],
                "first": first,
                "last": last,
                "excluded": payload["excluded_weekdays"],
                # The function takes NULL, every period, for a list the check refuses anyway.
                "periods": periods if well_formed else None,
                "editing": editing,
            },
        )
    ).all()
    codes = {row.code for row in found}
    broken = sorted(codes - _NOT_CLASS_DAY) + ([] if well_formed else ["format"])
    wanted = _LABELS.get(payload["kind"], _CLASS_CHANGE)
    checks = {
        "evidence": {"ok": bool(evidence.strip()) and evidence in announcement.text},
        "term": {
            "ok": term_days is not None and term_days[0] <= first and last <= term_days[1]
        },
        "class_day": {"ok": not codes & _NOT_CLASS_DAY},
        "weekday": {"ok": stated_weekdays(evidence) <= _weekdays(payload, first, last)},
        "rules": {
            "ok": not broken,
            "codes": broken,
            "change_ids": sorted({row.change_id for row in found if row.code == "clash"}),
        },
        "labels": {
            "ok": bool(wanted & set(announcement.labels))
            and bool(wanted & set(announcement.llm_labels))
        },
        "certain": {"ok": announcement.certain},
        "visibility": {
            "ok": announcement.group_id == -1
            and (
                announcement.visible_from is None
                or announcement.visible_from <= announcement.posted_at
            )
        },
    }
    if payload["kind"] == "room":
        rooms = await _timetable_rooms(session, term, course_no, payload, first, last)
        checks["timetable"] = {"ok": rooms != {(payload["room"] or "").strip().upper()}}
    return checks


_TIMETABLE_ROOMS = text(
    f"SELECT classroom, {_ROOM_MAP} AS rooms"
    " FROM term_courses WHERE semester = :term AND course_no = :course"
)


async def _timetable_rooms(
    session: AsyncSession,
    term: str,
    course_no: str,
    payload: Mapping[str, Any],
    first: date,
    last: date,
) -> set[str]:
    """The rooms the course's timetable gives the class times a change
    reaches, upper-cased as a normalized room is, or the course's one room
    when it gives none for them."""
    row = (await session.execute(_TIMETABLE_ROOMS, {"term": term, "course": course_no})).first()
    if row is None:
        return set()
    weekdays = {str(day) for day in _weekdays(payload, first, last)}
    periods = payload["periods"]
    rooms = {
        room
        for key, room in row.rooms.items()
        if isinstance(room, str)
        and key.partition("-")[0] in weekdays
        and (periods is None or key.partition("-")[2] in periods)
    } or {row.classroom or ""}
    return {room.strip().upper() for room in rooms} - {""}


def held_revokes(kind: str, evidence: str) -> bool:
    """Whether a day held as usual, as `evidence` states it, ends a change of
    `kind` on that day: a cancellation, or an online class held in person."""
    return kind == "cancelled" or (kind == "online" and _IN_PERSON.search(evidence) is not None)


def stated_weekdays(evidence: str) -> set[int]:
    """The ISO weekdays `evidence` names: 週三, 星期三, （三）, Wed."""
    days = {_WEEKDAY_CHARS[a or b] for a, b in _ZH_WEEKDAY.findall(evidence)}
    return days | {_EN_WEEKDAYS[name.lower()] for name in _EN_WEEKDAY.findall(evidence)}


def _weekdays(payload: Mapping[str, Any], first: date, last: date) -> set[int]:
    span = min((last - first).days, 6)
    return {
        (first + timedelta(days=n)).isoweekday() for n in range(span + 1)
    } - set(payload["excluded_weekdays"])


def _well_formed(
    payload: Mapping[str, Any], first: date, last: date, first_period_start: time
) -> bool:
    """Whether `course_changes` would take the payload as it stands."""
    if payload["mode"] == "day":
        days = first == last and not payload["excluded_weekdays"]
    else:
        days = first <= last
    periods = payload["periods"]
    kind = payload["kind"]
    values = all(
        isinstance(payload[field], str) and payload[field].strip()
        for field in _KIND_FIELDS.get(kind, ())
        if kind not in _OPTIONAL_FIELDS or payload[field] is not None
    )
    room = payload["room"]
    earliest = datetime.combine(first, first_period_start) - _EARLY_START
    times = all(
        payload[field] is None
        or datetime.combine(first, time.fromisoformat(payload[field])) >= earliest
        for field in ("start_time", "end_time")
    )
    return (
        days
        and values
        and times
        and (periods is None or (bool(periods) and set(periods) <= set(PERIOD_RANK)))
        and (room is None or len(room.strip()) <= ROOM_MAX)
    )


@dataclass(frozen=True)
class Statement:
    """What an announcement's current extraction, the latest of its stored
    version, says of its courses."""

    announcement_id: str
    posted_at: datetime
    course_codes: frozenset[str]
    changes: tuple[dict[str, Any], ...]
    # Each day held as usual with its evidence.
    held: tuple[tuple[date, str], ...]


_STATEMENTS = text(
    """
SELECT a.id, a.posted_at, a.course_codes, e.raw_output, t.start_date, t.end_date
FROM course_announcements AS a
LEFT JOIN semester_terms AS t ON t.code = a.term_code
JOIN LATERAL (
    SELECT raw_output FROM course_announcement_extractions AS x
    WHERE x.announcement_id = a.id AND x.status = 'done' AND x.version = a.modified_at
    ORDER BY x.id DESC LIMIT 1
) AS e ON true
WHERE a.term_code = :term AND a.course_codes && :codes
"""
).bindparams(bindparam("codes", type_=ARRAY(Text)))


async def course_statements(
    session: AsyncSession, term: str, course_nos: Iterable[str], listed: Collection[str]
) -> list[Statement]:
    """The statements of every announcement of the term that names one of
    `course_nos`, their changes as an item's (`stated_changes`)."""
    rows = await session.execute(_STATEMENTS, {"term": term, "codes": sorted(set(course_nos))})
    statements = []
    for row in rows:
        term_days = None if row.start_date is None else (row.start_date, row.end_date)
        output = row.raw_output
        statements.append(
            Statement(
                announcement_id=row.id,
                posted_at=row.posted_at,
                course_codes=frozenset(row.course_codes),
                changes=stated_changes(output, listed, term_days),
                held=tuple(
                    (date.fromisoformat(h["date"]), h["evidence"]) for h in output["held_as_usual"]
                ),
            )
        )
    return statements


def _same_rule(one: str, other: str) -> bool:
    return one == other or {one, other} <= _PLACE_KINDS


def contradiction(
    *,
    course_no: str,
    payload: Mapping[str, Any],
    announcement_id: str,
    posted_at: datetime,
    statements: Iterable[Statement],
) -> dict[str, Any]:
    """The contradiction check: whether an announcement of the course posted
    later holds a day of the change as usual in words that end it
    (`held_revokes`), or states another change of that kind for it (a room
    change or an online class for either; a cancellation with or without its
    note is the same), naming the latest that does."""
    by: Statement | None = None
    fields = [f for f in VALUE_FIELDS if f != "note_zh" or payload["kind"] != "cancelled"]
    for statement in statements:
        if (
            statement.announcement_id == announcement_id
            or course_no not in statement.course_codes
            or statement.posted_at <= posted_at
            or (by is not None and statement.posted_at <= by.posted_at)
        ):
            continue
        held = any(
            held_revokes(payload["kind"], evidence) and covers_day(payload, day)
            for day, evidence in statement.held
        )
        if held or any(
            _same_rule(other["kind"], payload["kind"])
            and same_class_time(other, payload)
            and any(other[field] != payload[field] for field in fields)
            for other in statement.changes
        ):
            by = statement
    return {"ok": by is None, "announcement_id": by and by.announcement_id}
