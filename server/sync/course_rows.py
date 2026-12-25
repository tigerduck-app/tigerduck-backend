"""Writing an uploaded course to `user_courses`."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import or_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from server.sync.models import UserCourse


async def upsert(
    session: AsyncSession,
    user_id: uuid.UUID,
    device_id: uuid.UUID | None,
    item,
    now: datetime,
    *,
    new: dict,
    known: dict,
) -> None:
    """Stores `item`, an upload item, with the columns `new` if the student does
    not have the course yet and `known` if they do. The caller holds the user's
    sync lock."""
    stored = UserCourse.__table__.c
    uploaded = {
        "course_name": item.course_name,
        "course_name_en": item.course_name_en,
        "moodle_id": item.moodle_id or f"{item.semester}{item.course_no}",
        "credits": item.credits,
        "classroom": item.classroom,
        "instructors": item.instructors,
        "schedule_json": item.schedule_json,
        "classroom_map": item.classroom_map,
    }
    content = {**uploaded, **known}
    await session.execute(
        pg_insert(UserCourse)
        .values(
            user_id=user_id,
            semester=item.semester,
            course_key=f"client:{item.semester}:{item.course_no}",
            course_no=item.course_no,
            fetched_at=now,
            last_seen_at=now,
            updated_by_device_id=device_id,
            **uploaded,
            **new,
        )
        .on_conflict_do_update(
            index_elements=["user_id", "semester", "course_key"],
            set_={
                **content,
                "last_seen_at": now,
                "updated_at": now,
                "version": stored.version + 1,
                "updated_by_device_id": device_id,
            },
            # An app uploads its whole timetable each time, most often unchanged.
            where=or_(*(stored[name].is_distinct_from(value) for name, value in content.items())),
        )
    )
