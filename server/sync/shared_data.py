"""Deleting a student's shared sync data: the cleanup after their last device
stops syncing a kind (`server/routes/user_devices.py`), and an operator's
delete from the portal's Student page."""

from __future__ import annotations

import uuid

from sqlalchemy import ColumnElement, delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from server.auth.models import UserDevice
from server.sync.changelog import append_change, lock_sync_state
from server.sync.models import (
    UserAssignment,
    UserAssignmentOverride,
    UserCourse,
    UserCourseOverride,
    UserCourseRoster,
    UserCourseTombstone,
    UserDepartment,
    UserSemesterReset,
)


def syncing_devices(user_id: uuid.UUID) -> tuple[ColumnElement[bool], ...]:
    """The student's devices whose own TigerSync switch is on, which shared
    data is kept for. An operator's override (`admin_sync_overrides`) neither
    keeps data nor brings it back (Q56)."""
    return (
        UserDevice.user_id == user_id,
        UserDevice.deleted_at.is_(None),
        UserDevice.cloud_sync_enabled.is_(True),
    )


async def delete_shared_data(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    courses: bool,
    assignment_marks: bool,
    assignments: bool,
) -> None:
    """Deletes each kind asked for.

    Each deleted course and assignment gets a `delete` changelog entry (the
    shape of DELETE /sync/courses), so clients that later poll /changes drop
    their copies. Course overrides go with their courses by ON DELETE
    CASCADE; tombstones are server-side bookkeeping with no changelog type.
    The student's departments go with the courses: the apps send both from
    the school, under the class table's switch.
    Assignment marks dropped on their own get no entry: both apps read marks
    from /sync/full only."""
    if not (courses or assignment_marks or assignments):
        return
    # Before any row it deletes, as every writer of the user's sync data
    # takes it, so two writers never wait on each other's rows.
    state = await lock_sync_state(session, user_id)
    entries: list[tuple[str, str, dict | None]] = []
    if courses:
        for model in (
            UserCourseOverride, UserCourseTombstone, UserSemesterReset, UserCourseRoster, UserDepartment,
        ):
            await session.execute(delete(model).where(model.user_id == user_id))
        rows = (
            await session.execute(
                delete(UserCourse)
                .where(UserCourse.user_id == user_id)
                .returning(UserCourse.id, UserCourse.course_key)
            )
        ).all()
        entries.extend(("course", str(r.id), {"course_key": r.course_key}) for r in rows)
    if assignment_marks:
        await session.execute(
            delete(UserAssignmentOverride).where(UserAssignmentOverride.user_id == user_id)
        )
    if assignments:
        rows = (
            await session.execute(
                delete(UserAssignment)
                .where(UserAssignment.user_id == user_id)
                .returning(UserAssignment.id)
            )
        ).all()
        entries.extend(("assignment", str(r.id), None) for r in rows)
    for entity_type, entity_id, payload in entries:
        await append_change(
            session,
            user_id=user_id,
            entity_type=entity_type,
            entity_id=entity_id,
            operation="delete",
            payload=payload,
            locked_state=state,
        )


async def count_shared_data(session: AsyncSession, user_id: uuid.UUID) -> list[tuple[str, int]]:
    """What `delete_shared_data` with every kind would remove, by label."""

    def count(model, *where):
        return select(func.count()).select_from(model).where(model.user_id == user_id, *where)

    named = text("user_course_overrides.custom_names NOT IN ('{}'::jsonb, '[]'::jsonb, 'null'::jsonb)")
    queries = (
        ("Courses", count(UserCourse)),
        ("Course colors", count(UserCourseOverride, UserCourseOverride.color_hex.is_not(None))),
        ("Custom course names", count(UserCourseOverride, UserCourseOverride.custom_names.is_not(None), named)),
        ("Assignments", count(UserAssignment)),
        ("Departments", count(UserDepartment)),
        ("Tombstones", count(UserCourseTombstone)),
    )
    return [(label, (await session.execute(q)).scalar_one()) for label, q in queries]
