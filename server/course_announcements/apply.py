"""Automatic apply: with `course_announcements_auto_apply` on, the add items
of an extraction are written to `course_changes`, all or none.

They apply only when every one passes every check, the extraction asks to
replace or remove nothing and files no make-up class as a change, and no
earlier item of the announcement for the same course, day and kind was
rejected or removed by an operator. Otherwise, and always with the setting
off, they wait for review in the portal.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, time

import structlog
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from server.academic_calendar.models import CourseChange
from server.academic_calendar.terms import TermDates
from server.admin_audit import AdminAuditLog
from server.course_announcements.checks import (
    Announcement,
    check_change,
    days_of,
    passes,
    same_class_time,
)
from server.course_announcements.models import (
    CourseAnnouncement,
    CourseAnnouncementExtraction,
    CourseAnnouncementItem,
    ItemAction,
    ItemKind,
    ItemState,
)

logger = structlog.get_logger(__name__)

# `created_by`, `updated_by`, `decided_by` and the audit actor of what this writes.
ACTOR = "course-announcements"


class _Held(Exception):
    """An add item no longer passes once the others before it are written."""


async def apply_items(
    session: AsyncSession,
    announcement: CourseAnnouncement,
    context: Announcement,
    items: Sequence[CourseAnnouncementItem],
    *,
    needs_review: bool,
    term_days: TermDates | None,
    first_period_start: time,
    now: datetime,
) -> int:
    """Write the add items among `items`, one extraction's, if they may
    apply: not when `needs_review`, the extraction asking to replace or
    remove an applied change (whether or not an item of its own does),
    filing a make-up class as a change, or moving an exam applied on
    another day. The caller holds the lock of every course code they name.
    Returns how many were written."""
    adds = [
        item
        for item in items
        if item.action == ItemAction.add.value and item.state == ItemState.pending.value
    ]
    if (
        not adds
        or not all(item.passes_checks for item in adds)
        or needs_review
        or await _decided_against(session, announcement.id, adds)
    ):
        return 0
    try:
        async with session.begin_nested():
            for item in adds:
                await _write(
                    session, announcement, context, item,
                    term_days=term_days, first_period_start=first_period_start, now=now,
                )
    except _Held:
        return 0
    logger.info("course_announcements.applied", announcement_id=announcement.id, changes=len(adds))
    return len(adds)


async def _write(
    session: AsyncSession,
    announcement: CourseAnnouncement,
    context: Announcement,
    item: CourseAnnouncementItem,
    *,
    term_days: TermDates | None,
    first_period_start: time,
    now: datetime,
) -> None:
    # Again, since an earlier item of the same extraction may now clash with it.
    checks = await check_change(
        session,
        term=announcement.term_code,
        term_days=term_days,
        course_no=item.course_no,
        payload=item.payload,
        evidence=item.evidence or "",
        announcement=context,
        first_period_start=first_period_start,
    )
    if not passes(checks):
        raise _Held
    first, last = days_of(item.payload)
    fields = {
        key: value for key, value in item.payload.items() if key not in ("start_date", "end_date")
    }
    change = CourseChange(
        **fields,
        term_code=announcement.term_code,
        course_no=item.course_no,
        start_date=first,
        end_date=last,
        created_by=ACTOR,
        updated_by=ACTOR,
        source_announcement_id=announcement.id,
    )
    session.add(change)
    await session.flush()
    session.add(
        AdminAuditLog(
            actor=ACTOR,
            action="course_change.create",
            detail={
                "change_id": change.id,
                "term": announcement.term_code,
                "course_no": item.course_no,
                "kind": change.kind,
                "announcement_id": announcement.id,
            },
        )
    )
    item.state = ItemState.applied.value
    item.course_change_id = change.id
    item.decided_by = ACTOR
    item.decided_at = now


async def _decided_against(
    session: AsyncSession, announcement_id: str, adds: Sequence[CourseAnnouncementItem]
) -> bool:
    """Whether an operator rejected or removed an earlier item of the
    announcement for the course and kind of one of `adds` at one of its class
    times. An applied item whose change is gone was removed: the portal's
    course changes delete leaves the item and nulls its change."""
    decided = await session.execute(
        select(CourseAnnouncementItem.course_no, CourseAnnouncementItem.payload)
        .join(
            CourseAnnouncementExtraction,
            CourseAnnouncementExtraction.id == CourseAnnouncementItem.extraction_id,
        )
        .where(
            CourseAnnouncementExtraction.announcement_id == announcement_id,
            CourseAnnouncementItem.kind == ItemKind.course_change.value,
            or_(
                CourseAnnouncementItem.state.in_(
                    [ItemState.rejected.value, ItemState.removed.value]
                ),
                and_(
                    CourseAnnouncementItem.state == ItemState.applied.value,
                    CourseAnnouncementItem.course_change_id.is_(None),
                ),
            ),
        )
    )
    return any(
        course_no == item.course_no
        and payload["kind"] == item.payload["kind"]
        and same_class_time(payload, item.payload)
        for course_no, payload in decided.all()
        for item in adds
    )
