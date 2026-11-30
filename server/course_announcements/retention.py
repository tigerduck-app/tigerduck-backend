"""Clear a course announcement's text `announcement_text_retention_days`
after its term's last day (semester_terms.end_date): the text can name
people. The announcement row, its extractions and their items stay, and so
do the course changes taken from them."""

from __future__ import annotations

from datetime import datetime, timedelta

import structlog
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from server.academic_calendar.models import SemesterTerm
from server.academic_calendar.terms import SCHOOL_TZ
from server.config import Settings
from server.course_announcements.models import AnnouncementRoute, CourseAnnouncement
from server.db import lift_timeouts, session_scope

logger = structlog.get_logger(__name__)


async def clear_announcement_text(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> int:
    last_day = datetime.now(SCHOOL_TZ).date() - timedelta(
        days=settings.announcement_text_retention_days
    )
    ended = select(SemesterTerm.code).where(SemesterTerm.end_date < last_day)
    async with session_scope(session_factory) as session:
        await lift_timeouts(session)
        result = await session.execute(
            update(CourseAnnouncement)
            .where(
                CourseAnnouncement.term_code.in_(ended),
                # An unclassified version holds its text in raw_subject and
                # raw_message until the classifier converts it, and is cleared
                # the night after.
                CourseAnnouncement.route != AnnouncementRoute.unclassified.value,
                or_(CourseAnnouncement.subject != "", CourseAnnouncement.text != ""),
            )
            .values(subject="", text="")
        )
    cleared = result.rowcount or 0
    logger.info(
        "course_announcements.text_retention.done",
        cleared=cleared,
        last_day=last_day.isoformat(),
        retention_days=settings.announcement_text_retention_days,
    )
    return cleared
