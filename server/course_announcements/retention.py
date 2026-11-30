"""Clear a course announcement's text `announcement_text_retention_days`
after its term's last day (semester_terms.end_date), with what quotes it:
the text can name people. The announcement row, its extractions and their
items' facts stay, and so do the course changes taken from them."""

from __future__ import annotations

from datetime import datetime, timedelta

import structlog
from sqlalchemy import case, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from server.academic_calendar.models import SemesterTerm
from server.academic_calendar.terms import SCHOOL_TZ
from server.config import Settings
from server.course_announcements.models import (
    CourseAnnouncement,
    CourseAnnouncementExtraction,
    CourseAnnouncementItem,
)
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
    announcements = select(CourseAnnouncement.id).where(
        CourseAnnouncement.term_code.in_(ended)
    )
    extractions = select(CourseAnnouncementExtraction.id).where(
        CourseAnnouncementExtraction.announcement_id.in_(announcements)
    )
    async with session_scope(session_factory) as session:
        await lift_timeouts(session)
        result = await session.execute(
            update(CourseAnnouncement)
            .where(
                CourseAnnouncement.term_code.in_(ended),
                or_(
                    CourseAnnouncement.subject != "",
                    CourseAnnouncement.text != "",
                    CourseAnnouncement.raw_subject != "",
                    CourseAnnouncement.raw_message != "",
                ),
            )
            # An unclassified version must keep raw text, so it gets "".
            .values(
                subject="",
                text="",
                raw_subject=case(
                    (CourseAnnouncement.raw_subject.is_not(None), ""), else_=None
                ),
                raw_message=case(
                    (CourseAnnouncement.raw_message.is_not(None), ""), else_=None
                ),
            )
        )
        outputs = await session.execute(
            update(CourseAnnouncementExtraction)
            .where(
                CourseAnnouncementExtraction.id.in_(extractions),
                CourseAnnouncementExtraction.raw_output.is_not(None),
            )
            .values(raw_output=None)
        )
        evidence = await session.execute(
            update(CourseAnnouncementItem)
            .where(
                CourseAnnouncementItem.extraction_id.in_(extractions),
                CourseAnnouncementItem.evidence.is_not(None),
            )
            .values(evidence=None)
        )
    cleared = result.rowcount or 0
    logger.info(
        "course_announcements.text_retention.done",
        cleared=cleared,
        outputs=outputs.rowcount or 0,
        evidence=evidence.rowcount or 0,
        last_day=last_day.isoformat(),
        retention_days=settings.announcement_text_retention_days,
    )
    return cleared
