"""The school's published calendar, as the apps list it: the events of the
.ics file NTUST posts for each academic year.

The page the files are on is the `ntust-calendar` link's target, which the
portal edits and the link checker watches. The file is Outlook's, a few
megabytes of hidden HTML around some sixty all-day events, so the apps read
the events from `GET /v4/calendar/school-events` rather than the file.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from functools import partial
from urllib.parse import urljoin

import structlog
from selectolax.lexbor import LexborHTMLParser
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from server.academic_calendar.models import SchoolCalendar
from server.academic_calendar.terms import SCHOOL_TZ
from server.config import Settings
from server.db import session_scope
from server.links.checker import fetch_page
from server.links.models import Link
from server.links.rules import Page

logger = structlog.get_logger(__name__)

CALENDAR_LINK = "ntust-calendar"
# 115's file is 2.6 MB.
MAX_FILE_BYTES = 16 * 1024 * 1024
# A year has some seventy; every device is sent them all.
MAX_EVENTS = 1000

_YEAR = re.compile(r"(?<!\d)\d{3}(?!\d)")
# RFC 5545 section 3.1: a name, parameters whose quoted values may hold a colon, then the value.
_PROPERTY = re.compile(r'([^:;]++)(?:"[^"]*"|[^":])*+:(.*)')
_ESCAPED = re.compile(r"\\([\\;,nN])")

Fetch = Callable[[str], Awaitable[Page]]


class CalendarUnavailable(Exception):
    """The school's page or file did not give a year's events."""


def academic_year(now: datetime) -> int:
    """The ROC academic year at `now`, which starts in August, as the apps'
    `AcademicTerm.academicYear` has it."""
    today = now.astimezone(SCHOOL_TZ)
    return today.year - 1911 - (today.month < 8)


def file_url(page: Page, year: int) -> str | None:
    """The .ics link on the school's calendar page whose text names `year`."""
    for node in LexborHTMLParser(page.body).css("a[href]"):
        href = node.attributes.get("href") or ""
        if href.lower().endswith(".ics") and str(year) in _YEAR.findall(node.text()):
            return urljoin(page.final_url, href)
    return None


def parse_events(ics: str) -> list[dict[str, str]]:
    """The file's events in its order, as `SchoolEventOut` has them. An event
    with no title or start is left out."""
    if not ics.rstrip().endswith("END:VCALENDAR"):
        raise CalendarUnavailable("the file is cut short or is no calendar")
    events: list[dict[str, str]] = []
    fields: dict[str, str] | None = None
    # RFC 5545 section 3.1: a line that starts with a space or a tab continues the last.
    for line in re.sub(r"\r?\n[ \t]", "", ics).replace("\r\n", "\n").split("\n"):
        if line == "BEGIN:VEVENT":
            fields = {}
        elif line == "END:VEVENT" and fields is not None:
            event = _event(fields)
            if event is not None:
                events.append(event)
            fields = None
        elif fields is not None and (found := _PROPERTY.match(line)):
            fields.setdefault(found[1].upper(), found[2])
    return events


def _event(fields: dict[str, str]) -> dict[str, str] | None:
    title = _ESCAPED.sub(lambda m: " " if m[1] in "nN" else m[1], fields.get("SUMMARY", "")).strip()
    start = _day(fields.get("DTSTART", ""))
    if not title or start is None:
        return None
    # DTEND is exclusive.
    end = _day(fields.get("DTEND", ""), before=True) or start
    return {
        "id": fields.get("UID") or f"{start}-{title}",
        "title": title,
        "start": start.isoformat(),
        "end": max(start, end).isoformat(),
    }


def _day(value: str, *, before: bool = False) -> date | None:
    """The Taipei day of a DATE or DATE-TIME, or with `before` of the moment
    just before it. A time without a zone is the school's own."""
    try:
        moment = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    moment = moment.astimezone(SCHOOL_TZ) if moment.tzinfo else moment
    return (moment - timedelta(seconds=before)).date()


async def refresh_school_events(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    *,
    fetch: Fetch | None = None,
    now: datetime | None = None,
) -> bool:
    """The scheduler job: read the current academic year's file and store its
    events. Returns whether they changed. A failure raises and leaves the
    stored events as they are."""
    year = academic_year(now or datetime.now(UTC))
    get = fetch or partial(
        fetch_page, allowed_hosts=settings.links_allowed_hosts, max_bytes=MAX_FILE_BYTES
    )
    async with session_factory() as session:
        page_url = await session.scalar(
            select(Link.target_url).where(Link.name == CALENDAR_LINK, Link.enabled)
        )
    if page_url is None:
        raise CalendarUnavailable(f"no {CALENDAR_LINK} link that is on")
    url = file_url(_ok(await get(page_url)), year)
    if url is None:
        raise CalendarUnavailable(f"no .ics link for {year}")
    # In a thread: megabytes of text would hold up every request meanwhile.
    events = await asyncio.to_thread(parse_events, _ok(await get(url)).body)
    if not 0 < len(events) <= MAX_EVENTS:
        raise CalendarUnavailable(f"{len(events)} events in the file for {year}")
    statement = insert(SchoolCalendar).values(academic_year=year, events=events)
    async with session_scope(session_factory) as session:
        changed = await session.scalar(
            statement.on_conflict_do_update(
                index_elements=["academic_year"],
                set_={"events": statement.excluded.events, "updated_at": func.now()},
                where=SchoolCalendar.events != statement.excluded.events,
            ).returning(SchoolCalendar.academic_year)
        )
    logger.info(
        "school_events.refreshed", academic_year=year, events=len(events), changed=changed is not None
    )
    return changed is not None


def _ok(page: Page) -> Page:
    if page.status != 200:
        raise CalendarUnavailable(f"{page.final_url} answered {page.status}")
    return page
