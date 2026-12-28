"""The academic calendar and the course changes.

`/semesters` is public: terms and holidays are the school's published
calendar, and an app that is not signed in still shows a class table from
cache and has to know not to ring on a holiday. `/school-events`, the events
of the calendar the school publishes for people to read, takes `feed_session`
as bulletins do.

Course changes need a session (tigerduck-app docs/decisions/0033). A session
asks with `POST /course-changes`, naming its courses in the body. The GET is
what the apps released before that ask with, and answers them the whole term
until `feeds_require_session` is on (`server/feed_access.py`).
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Annotated
from zoneinfo import ZoneInfo

import structlog
from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from sqlalchemy import select

from server.academic_calendar.changes import LISTED_KINDS, as_note, load_course_changes
from server.academic_calendar.models import AcademicHoliday, SchoolCalendar, SemesterTerm
from server.academic_calendar.school_events import academic_year
from server.academic_calendar.schemas import (
    AcademicCalendarResponse,
    CourseChangeOut,
    CourseChangesAnswer,
    CourseChangesQuery,
    CourseChangesResponse,
    HolidayOut,
    SchoolEventsResponse,
    SemesterOut,
)
from server.academic_calendar.terms import current_term_code
from server.auth.dependencies import CurrentAuthDep, FeedSessionDep
from server.db import SessionDep
from server.feed_access import feeds_require_session
from server.http_cache import not_modified

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/calendar", tags=["academic-calendar"])

_TAIPEI = ZoneInfo("Asia/Taipei")
# As the semesters feed: an operator edit reaches devices the same day, and a
# launch-time fetch on every device is no thundering herd.
_CACHE_CONTROL = "public, max-age=300"
# The same for every session, so a cache between must not hand it to one without.
_SESSION_CACHED = "private, no-cache"
# An answer to a session is that caller's.
_PRIVATE = "private, no-store"

#: The most course numbers one request lists. It bounds a request's size, not
#: who reads what: the school's course numbers are public.
MAX_LISTED_COURSES = 2000


@router.get("/semesters", response_model=AcademicCalendarResponse)
async def get_academic_calendar(
    request: Request, response: Response, session: SessionDep
) -> AcademicCalendarResponse | Response:
    """Every published term and holiday, newest term first.

    The app calls this on every launch to notice edits, so the response
    carries an ETag: an unchanged calendar costs a 304 and no body. The
    revision is the newest `updated_at` across both tables — a single
    integer the client can compare without parsing the payload.
    """
    terms = (
        (await session.execute(select(SemesterTerm).order_by(SemesterTerm.code.desc())))
        .scalars()
        .all()
    )
    holidays = (
        (
            await session.execute(
                select(AcademicHoliday).order_by(AcademicHoliday.start_date)
            )
        )
        .scalars()
        .all()
    )

    stamps = [t.updated_at for t in terms] + [h.updated_at for h in holidays]
    # An empty calendar still needs a stable revision; 0 says "nothing
    # published yet" and lets the client tell that apart from a fetch it
    # has not made.
    revision = int(max(stamps).timestamp()) if stamps else 0

    # The tag hashes the newest timestamp at full precision, not the
    # whole-second `revision`: two edits inside one second would otherwise
    # share a tag, and a conditional client would keep the first edit's
    # dates until something else changed. Row counts ride along so a
    # delete — which removes the newest timestamp rather than advancing it
    # — still changes the tag; revision alone would let a client keep a
    # stale holiday after the operator removed it.
    newest = max(stamps).isoformat() if stamps else "0"
    tag = hashlib.sha256(
        f"{newest}:{len(terms)}:{len(holidays)}".encode()
    ).hexdigest()[:32]
    etag = f'W/"{tag}"'
    cache_control = _CACHE_CONTROL

    if not_modified(request.headers.get("if-none-match"), etag):
        return Response(
            status_code=status.HTTP_304_NOT_MODIFIED,
            headers={"ETag": etag, "Cache-Control": cache_control},
        )

    payload = AcademicCalendarResponse(
        revision=revision,
        semesters=[
            SemesterOut(
                code=t.code,
                start=t.start_date,
                end=t.end_date,
                name_zh=t.name_zh,
                name_en=t.name_en,
            )
            for t in terms
        ],
        holidays=[
            HolidayOut(
                id=h.id,
                name_zh=h.name_zh,
                name_en=h.name_en,
                start=h.start_date,
                end=h.end_date,
            )
            for h in holidays
        ],
    )

    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = cache_control
    return payload


@router.get("/school-events", response_model=SchoolEventsResponse)
async def get_school_events(
    request: Request, response: Response, session: SessionDep, auth: FeedSessionDep
) -> SchoolEventsResponse | Response:
    """The published calendar of the current academic year, or of the newest
    one before it while its own has not been read. 404 before any was."""
    calendar = await session.scalar(
        select(SchoolCalendar)
        .where(SchoolCalendar.academic_year <= academic_year(datetime.now(UTC)))
        .order_by(SchoolCalendar.academic_year.desc())
        .limit(1)
    )
    if calendar is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="school_events_not_found")
    etag = f'W/"{calendar.academic_year}-{calendar.updated_at.timestamp():.6f}"'
    headers = {"ETag": etag, "Cache-Control": _SESSION_CACHED}
    if not_modified(request.headers.get("if-none-match"), etag):
        return Response(
            status_code=status.HTTP_304_NOT_MODIFIED, headers={**headers, "Vary": "Authorization"}
        )
    response.headers.update(headers)
    return SchoolEventsResponse(academic_year=calendar.academic_year, events=calendar.events)


async def _term_code(session: SessionDep, term: str | None) -> str:
    """`term`, or the current term (`current_term_code`) when it is left out."""
    code = term or await current_term_code(session, datetime.now(UTC))
    if code is None or await session.get(SemesterTerm, code) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="term_not_found")
    return code


def _digest(code: str, listed: set[str], rows: list) -> "hashlib._Hash":
    """Over the term, the listed kinds and each change's id, edit time and
    class days: a client that starts listing a kind, a delete, an edit and a
    calendar edit that moves a change's class days each change it."""
    digest = hashlib.sha256(code.encode())
    if listed:
        # Only then, so a client that lists none keeps the tag it stored.
        digest.update(f"|kinds={','.join(sorted(listed))}".encode())
    for row in rows:
        days = ",".join(day.isoformat() for day in row.class_days)
        digest.update(f"|{row.id}:{row.updated_at.isoformat()}:{days}".encode())
    return digest


@router.get("/course-changes", response_model=CourseChangesResponse)
async def get_course_changes(
    request: Request,
    response: Response,
    session: SessionDep,
    auth: FeedSessionDep,
    term: str | None = None,
    kinds: Annotated[list[str] | None, Query()] = None,
) -> CourseChangesResponse | Response:
    """A term's course changes, whole, for the apps that ask without naming
    their courses: every released one, with or without a session, until
    `feeds_require_session` is on. Then a request without a session is
    refused (`FeedSessionDep`) and a session is answered no change here, and
    asks with the POST below.

    `kinds` lists, comma-separated, the kinds of `LISTED_KINDS` the client
    reads; a change of a kind it leaves out goes out as a note (`as_note`),
    and a value the backend does not know is ignored.

    A client replaces its copy of the term on each 200.
    """
    listed = {kind.strip() for value in kinds or () for kind in value.split(",")} & LISTED_KINDS
    code = await _term_code(session, term)
    if auth is not None and await feeds_require_session(session, request.app.state):
        # `feed_session` let a request without a session through only while
        # the setting was off, so only a session is asked here.
        response.headers["Cache-Control"] = _PRIVATE
        return CourseChangesResponse(term=code, changes=[])
    # A change left no class day has nothing for the apps to apply.
    rows = [row for row in await load_course_changes(session, [code]) if row.class_days]

    etag = f'W/"{_digest(code, listed, rows).hexdigest()[:32]}"'
    if not_modified(request.headers.get("if-none-match"), etag):
        return Response(
            status_code=status.HTTP_304_NOT_MODIFIED,
            headers={"ETag": etag, "Cache-Control": _CACHE_CONTROL, "Vary": "Authorization"},
        )

    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = _CACHE_CONTROL
    return CourseChangesResponse(
        term=code, changes=[_change_out(row, listed) for row in rows]
    )


@router.post("/course-changes", response_model=CourseChangesAnswer)
async def query_course_changes(
    query: CourseChangesQuery,
    response: Response,
    session: SessionDep,
    auth: CurrentAuthDep,
) -> CourseChangesAnswer:
    """The changes of the courses the caller lists, in `term`. A read: it
    changes nothing and may be sent again.

    HTTP has no "not modified" for a POST, so the body names the `version`
    the client holds and the answer is `unchanged` when it still stands. The
    version covers the term, the kinds, the listed courses and their changes,
    so a longer list or another term is always answered in full.
    """
    if len(query.courses) > MAX_LISTED_COURSES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="too_many_courses")
    listed = {kind.strip() for kind in query.kinds} & LISTED_KINDS
    code = await _term_code(session, query.term)
    wanted = set(query.courses)
    rows = [
        row
        for row in await load_course_changes(session, [code], courses=wanted)
        if row.class_days
    ]

    digest = _digest(code, listed, rows)
    digest.update(f"|courses={','.join(sorted(wanted))}".encode())
    version = digest.hexdigest()[:32]
    response.headers["Cache-Control"] = _PRIVATE
    unchanged = query.version == version
    return CourseChangesAnswer(
        term=code,
        version=version,
        unchanged=unchanged,
        changes=[] if unchanged else [_change_out(row, listed) for row in rows],
    )


def _change_out(row, listed: set[str]) -> CourseChangeOut:
    kind, note_zh, note_en = row.kind, row.note_zh, row.note_en
    if kind in LISTED_KINDS and kind not in listed:
        kind = "note"
        note_zh, note_en = as_note(row)
    return CourseChangeOut(
        id=row.id,
        course_no=row.course_no,
        kind=kind,
        mode=row.mode,
        day=row.start_date if row.mode == "day" else None,
        from_=row.start_date if row.mode == "range" else None,
        to=row.end_date if row.mode == "range" else None,
        excluded_weekdays=row.excluded_weekdays,
        periods=row.periods,
        class_days=row.class_days,
        room=row.room,
        start=row.start_time,
        end=row.end_time,
        note_zh=note_zh,
        note_en=note_en,
        updated_at=row.updated_at.astimezone(_TAIPEI).replace(microsecond=0),
    )
