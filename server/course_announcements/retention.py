"""Clear a course announcement's text `announcement_text_retention_days`
after its term's last day (semester_terms.end_date), with what quotes it:
the text can name people. The decisions on its items and the term's course
change history go then too. The announcement row, its extractions and their
items' facts and checks stay, and so do the course changes taken from them.
A version never classified is never classified after."""

from __future__ import annotations

from datetime import datetime, timedelta

import structlog
from sqlalchemy import case, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from server.academic_calendar.models import CourseChangeHistory, SemesterTerm
from server.academic_calendar.terms import SCHOOL_TZ
from server.config import Settings
from server.course_announcements.models import (
    AnnouncementRoute,
    CourseAnnouncement,
    CourseAnnouncementExtraction,
    CourseAnnouncementItem,
    CourseAnnouncementItemDecision,
    ExtractionStatus,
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
                    CourseAnnouncement.route == AnnouncementRoute.unclassified.value,
                ),
            )
            .values(
                subject="",
                text=case((CourseAnnouncement.text.is_not(None), ""), else_=None),
                raw_subject=None,
                raw_message=None,
                route=case(
                    (
                        CourseAnnouncement.route == AnnouncementRoute.unclassified.value,
                        AnnouncementRoute.cleared.value,
                    ),
                    else_=CourseAnnouncement.route,
                ),
            )
        )
        # One queued or running would write what it quotes back.
        stopped = await session.execute(
            update(CourseAnnouncementExtraction)
            .where(
                CourseAnnouncementExtraction.id.in_(extractions),
                CourseAnnouncementExtraction.status.in_(
                    (ExtractionStatus.queued.value, ExtractionStatus.running.value)
                ),
            )
            .values(status=ExtractionStatus.superseded.value)
        )
        outputs = await session.execute(
            update(CourseAnnouncementExtraction)
            .where(
                CourseAnnouncementExtraction.id.in_(extractions),
                CourseAnnouncementExtraction.raw_output.is_not(None),
            )
            .values(raw_output=None)
        )
        # An operator's rejection reason can quote it too.
        items = await session.execute(
            update(CourseAnnouncementItem)
            .where(
                CourseAnnouncementItem.extraction_id.in_(extractions),
                or_(
                    CourseAnnouncementItem.evidence.is_not(None),
                    CourseAnnouncementItem.reason.is_not(None),
                    CourseAnnouncementItem.note.is_not(None),
                ),
            )
            .values(evidence=None, reason=None, note=None)
        )
        decisions = await session.execute(
            delete(CourseAnnouncementItemDecision).where(
                CourseAnnouncementItemDecision.item_id.in_(
                    select(CourseAnnouncementItem.id).where(
                        CourseAnnouncementItem.extraction_id.in_(extractions)
                    )
                )
            )
        )
        history = await session.execute(
            delete(CourseChangeHistory).where(CourseChangeHistory.term_code.in_(ended))
        )
    cleared = result.rowcount or 0
    logger.info(
        "course_announcements.text_retention.done",
        cleared=cleared,
        stopped=stopped.rowcount or 0,
        outputs=outputs.rowcount or 0,
        items=items.rowcount or 0,
        decisions=decisions.rowcount or 0,
        history=history.rowcount or 0,
        last_day=last_day.isoformat(),
        retention_days=settings.announcement_text_retention_days,
    )
    return cleared
