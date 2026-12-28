"""`/v4/departments` (docs/api-v4.md): the student's department, double majors
and minors, which an app reads from the school and sends."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import delete, exists, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from server.auth.dependencies import CurrentAuthDep
from server.auth.models import UserDevice
from server.auth.schemas import Line
from server.db import SessionDep
from server.sync.changelog import lock_sync_state
from server.sync.models import DepartmentKind, UserDepartment
from server.sync.shared_data import syncing_devices

router = APIRouter(prefix="/departments", tags=["departments"])

DepartmentName = Annotated[Line, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class DepartmentsPatch(BaseModel):
    """A kind left out or null keeps what is stored, since an app may know one
    kind and not another; an empty list says the student has none."""

    model_config = ConfigDict(extra="forbid")

    major: DepartmentName | None = None
    double_majors: list[DepartmentName] | None = Field(default=None, max_length=8)
    minors: list[DepartmentName] | None = Field(default=None, max_length=8)


@router.patch("", status_code=status.HTTP_204_NO_CONTENT)
async def update_departments(
    payload: DepartmentsPatch, auth: CurrentAuthDep, session: SessionDep
) -> None:
    sent = {
        DepartmentKind.major: None if payload.major is None else [payload.major],
        DepartmentKind.double_major: payload.double_majors,
        DepartmentKind.minor: payload.minors,
    }
    await lock_sync_state(session, auth.user_id)
    # A request still on its way when the last device stopped syncing would
    # bring back what the cleanup under the same lock deleted.
    if not await session.scalar(
        select(exists().where(*syncing_devices(auth.user_id), UserDevice.sync_courses.is_(True)))
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, "sync_off")
    for kind, names in sent.items():
        if names is None:
            continue
        await session.execute(
            delete(UserDepartment).where(
                UserDepartment.user_id == auth.user_id,
                UserDepartment.kind == kind,
                UserDepartment.name.not_in(names),
            )
        )
        if names:
            await session.execute(
                pg_insert(UserDepartment)
                .values([{"user_id": auth.user_id, "kind": kind, "name": n} for n in set(names)])
                .on_conflict_do_nothing()
            )
