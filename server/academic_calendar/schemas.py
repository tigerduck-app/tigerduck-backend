"""Wire shapes for the public academic-calendar feed.

Field names are deliberately short and date-only (`YYYY-MM-DD`, no time, no
zone): every consumer is a Taiwan-local calendar day, and handing the clients
an instant would invite each of them to pick its own interpretation of when a
holiday starts.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated

from pydantic import BaseModel, Field


class SemesterOut(BaseModel):
    code: str
    start: date
    #: Inclusive last day of classes.
    end: date
    name_zh: str = ""
    name_en: str = ""


class HolidayOut(BaseModel):
    id: int
    name_zh: str
    name_en: str
    start: date
    #: Inclusive last day; a single-day holiday has start == end.
    end: date


class AcademicCalendarResponse(BaseModel):
    """Everything a client needs to decide "is there class today".

    Sent whole rather than paginated or date-filtered. The entire school
    calendar is a few dozen rows, and a client that holds all of it can
    answer questions about next month offline — which matters because the
    apps plan a class's Live Activity days ahead and may decide with no
    network.
    """

    #: Opaque change marker — the newest `updated_at` across both tables,
    #: as an integer epoch second. Clients keep the last one they saw and
    #: skip the parse when it has not moved. Also drives the ETag.
    revision: int
    semesters: list[SemesterOut]
    holidays: list[HolidayOut]


class SchoolEventOut(BaseModel):
    """One event of the school's published calendar, always whole days."""

    #: Stable while the school keeps the event; opaque.
    id: str
    #: As the school wrote it, in Chinese.
    title: str
    start: date
    #: Inclusive last day; a single-day event has start == end.
    end: date


class SchoolEventsResponse(BaseModel):
    #: ROC academic year, 115 from August 2026.
    academic_year: int
    events: list[SchoolEventOut]


class CourseChangeOut(BaseModel):
    """One change to a course's classes. Dates are Taipei school days, times
    `HH:mm` in Taipei; `class_days` are the days it applies to, resolved
    against the term, its holidays and the course's meetings."""

    id: int
    course_no: str
    #: `cancelled`, `room`, `start`, `end` or `note`, and `assessment` or
    #: `online` for a client that lists it in `kinds`.
    kind: str
    #: `day` uses `day`; `range` uses `from`, `to` and `excluded_weekdays`.
    mode: str
    day: date | None
    from_: date | None = Field(serialization_alias="from")
    to: date | None
    #: ISO weekdays, 1 (Monday) to 7.
    excluded_weekdays: list[int]
    #: NTUST periods; None is every period of the course that day.
    periods: list[str] | None
    class_days: list[date]
    room: str | None
    start: str | None
    end: str | None
    #: A note's text (English None falls back to Chinese), an assessment's
    #: names, or an online or cancelled class's optional description (a
    #: recorded lecture's is 錄影授課 / Recorded lecture).
    note_zh: str | None
    note_en: str | None
    updated_at: datetime


class CourseChangesResponse(BaseModel):
    """A term's changes, whole: one missing from a later answer was deleted."""

    term: str
    changes: list[CourseChangeOut]


class CourseChangesQuery(BaseModel):
    """What a session asks course changes for. The courses travel here, in
    the body, because the request's address is logged."""

    #: The term the client built `courses` for; the current one when left out.
    term: str | None = Field(default=None, max_length=16)
    kinds: list[Annotated[str, Field(max_length=32)]] = Field(default=[], max_length=16)
    #: How many may be listed is the route's to refuse, by its own code.
    courses: list[Annotated[str, Field(max_length=64)]]
    #: The `version` of the answer the client holds for this term, these
    #: kinds and these courses.
    version: str | None = Field(default=None, max_length=64)


class CourseChangesAnswer(BaseModel):
    """The listed courses' changes in `term`, whole, or `unchanged` with no
    changes when the client's `version` still stands."""

    term: str
    version: str
    unchanged: bool
    changes: list[CourseChangeOut]
