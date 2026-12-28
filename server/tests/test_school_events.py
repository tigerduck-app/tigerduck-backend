"""The school's published calendar: which file is read, what is taken from it,
what stays stored when a read fails, and the feed. The school's page and file
are stand-ins; no test reaches a real host."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select

from server.academic_calendar.models import SchoolCalendar
from server.academic_calendar.school_events import (
    CalendarUnavailable,
    academic_year,
    parse_events,
    refresh_school_events,
)
from server.config import Settings
from server.db import build_session_factory
from server.links.models import Link
from server.links.rules import Page

pytestmark = pytest.mark.asyncio(loop_scope="session")

FIXTURES = Path(__file__).parent / "fixtures"
PATH = "/v4/calendar/school-events"
PAGE_URL = "https://www.academic.ntust.edu.tw/p/404-1048-78935.php"
FILE_URL = "https://www.academic.ntust.edu.tw/var/file/115.ics"
PAGE = (
    '<a href="/var/file/115.pdf">115學年度行事曆</a>'
    '<a href="/var/file/115.ics"><span>115學年度</span>行事曆(ics檔案)</a>'
    '<a href="/var/file/114.ics">2025/114學年度行事曆(ics檔案)</a>'
)
NOW = datetime(2026, 12, 29, tzinfo=UTC)


def _ics(*events: str) -> str:
    body = "".join(f"BEGIN:VEVENT\r\n{e}\r\nEND:VEVENT\r\n" for e in events)
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n{body}END:VCALENDAR\r\n"


MIDTERM = (
    "UID:midterm\r\nDTSTART;VALUE=DATE:20261102\r\nDTEND;VALUE=DATE:20261107\r\n"
    "SUMMARY;LANGUAGE=zh-tw:期中考試\r\nX-ALT-DESC;FMTTYPE=text/html:<html>SUMMARY:no\r\n  </html>"
)
MAKE_UP = "UID:day\r\nDTSTART;VALUE=DATE:20260920\r\nDTEND;VALUE=DATE:20260921\r\nSUMMARY:補行上課\\, 全\r\n 校"


class School:
    """The calendar page and its files; `file` is 115's."""

    def __init__(self, file: str, page: str = PAGE) -> None:
        self.answers = {PAGE_URL: page, FILE_URL: file}
        self.asked: list[str] = []

    async def __call__(self, url: str) -> Page:
        self.asked.append(url)
        body = self.answers.get(url)
        return Page(status=404 if body is None else 200, final_url=url, body=body or "")


async def _refresh(client, school: School, now: datetime = NOW) -> bool:
    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        if await session.get(Link, "ntust-calendar") is None:
            session.add(Link(name="ntust-calendar", target_url=PAGE_URL, updated_by="test"))
            await session.commit()
    return await refresh_school_events(factory, Settings(), fetch=school, now=now)


async def test_an_event_keeps_its_title_whole_days_and_inclusive_end() -> None:
    assert parse_events(_ics(MIDTERM, MAKE_UP)) == [
        {"id": "midterm", "title": "期中考試", "start": "2026-11-02", "end": "2026-11-06"},
        {"id": "day", "title": "補行上課, 全校", "start": "2026-09-20", "end": "2026-09-20"},
    ]


async def test_the_schools_own_file_is_read() -> None:
    """Two events of 115's file as published, their HTML shortened."""
    events = parse_events((FIXTURES / "school_calendar_115.ics").read_bytes().decode())
    assert [(e["title"], e["start"], e["end"]) for e in events] == [
        ("研究所新生註冊截止", "2026-08-20", "2026-08-20"),
        (
            "1.研究所舊生及大學部新、舊生註冊截止 2.前一學期研究所畢業生完成離校手續截止日 3.暑假結束",
            "2026-08-31",
            "2026-08-31",
        ),
    ]


async def test_a_quoted_parameter_may_hold_a_colon() -> None:
    [event] = parse_events(_ics('DTSTART:20260920\r\nSUMMARY;ALTREP="cid:a;b@ntust":校慶: 停課'))
    assert event["title"] == "校慶: 停課"


async def test_a_time_is_taken_as_its_taipei_day() -> None:
    late = "UID:a\r\nDTSTART:20260920T170000Z\r\nDTEND:20260920T180000Z\r\nSUMMARY:說明會"
    until_midnight = "UID:b\r\nDTSTART:20260920T180000\r\nDTEND:20260921T000000\r\nSUMMARY:晚會"
    events = parse_events(_ics(late, until_midnight))
    assert [(e["start"], e["end"]) for e in events] == [
        ("2026-09-21", "2026-09-21"),
        ("2026-09-20", "2026-09-20"),
    ]


async def test_an_event_with_no_title_or_no_day_is_left_out() -> None:
    assert parse_events(_ics("DTSTART:20260920", "SUMMARY:x", "DTSTART:soon\r\nSUMMARY:x")) == []


@pytest.mark.parametrize("cut", ["", "<html>busy</html>", _ics(MIDTERM)[:-20]])
async def test_a_file_cut_short_is_refused(cut: str) -> None:
    with pytest.raises(CalendarUnavailable):
        parse_events(cut)


async def test_an_academic_year_starts_in_august_in_taipei() -> None:
    assert academic_year(datetime(2026, 7, 31, 15, 59, tzinfo=UTC)) == 114
    assert academic_year(datetime(2026, 7, 31, 16, 0, tzinfo=UTC)) == 115


async def test_an_unchanged_calendar_costs_a_304(client) -> None:
    assert (await client.get(PATH)).status_code == 404
    school = School(_ics(MIDTERM))
    assert await _refresh(client, school) is True
    assert school.asked == [PAGE_URL, FILE_URL]

    first = await client.get(PATH)
    assert first.json() == {
        "academic_year": 115,
        "events": [{"id": "midterm", "title": "期中考試", "start": "2026-11-02", "end": "2026-11-06"}],
    }
    held = {"If-None-Match": first.headers["etag"]}
    assert await _refresh(client, school) is False
    again = await client.get(PATH, headers=held)
    assert again.status_code == 304
    for answer in (first, again):
        assert answer.headers["cache-control"] == "private, no-cache"
        assert answer.headers["vary"] == "Authorization"

    assert await _refresh(client, School(_ics(MIDTERM, MAKE_UP))) is True
    changed = await client.get(PATH, headers=held)
    assert (changed.status_code, len(changed.json()["events"])) == (200, 2)


@pytest.mark.parametrize(
    "school",
    [
        School(_ics()),
        School(_ics(*[MAKE_UP] * 1001)),
        School("<html>busy</html>"),
        School(_ics(MAKE_UP), page="<html>maintenance</html>"),
        School(_ics(MAKE_UP), page='<a href="/var/file/gone.ics">115學年度</a>'),
    ],
)
async def test_a_failed_read_leaves_the_stored_events(client, school: School) -> None:
    await _refresh(client, School(_ics(MIDTERM)))
    with pytest.raises(CalendarUnavailable):
        await _refresh(client, school)
    async with build_session_factory(client.app.state.engine)() as session:
        stored = (await session.execute(select(SchoolCalendar))).scalars().all()
    assert [(c.academic_year, len(c.events)) for c in stored] == [(115, 1)]


async def test_a_link_turned_off_is_not_read(client) -> None:
    async with build_session_factory(client.app.state.engine)() as session:
        session.add(Link(name="ntust-calendar", target_url=PAGE_URL, updated_by="test", enabled=False))
        await session.commit()
    school = School(_ics(MIDTERM))
    with pytest.raises(CalendarUnavailable):
        await _refresh(client, school)
    assert school.asked == []


async def test_last_years_calendar_stands_in_until_this_years_is_read(client) -> None:
    page = '<a href="/var/file/115.ics">114學年度</a>'
    await _refresh(client, School(_ics(MIDTERM), page=page), now=datetime(2026, 7, 1, tzinfo=UTC))
    assert (await client.get(PATH)).json()["academic_year"] == 114
