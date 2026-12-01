"""An app's report that it applied the server's sync data, or failed to
(R3, `device_sync_applies`), which the portal's Student page lists."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from server.auth.dependencies import CurrentAuthDep
from server.auth.models import DeviceSyncApply, UserDevice
from server.db import SessionDep

router = APIRouter(prefix="/sync", tags=["sync"])

# Reports per device in `APPLY_WINDOW_SECONDS`: more than an app that
# reports each sync sends, few enough that a looping one cannot fill the table.
APPLY_MAX_REPORTS = 30
APPLY_WINDOW_SECONDS = 3600


class SyncApplyReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result: Literal["applied", "failed"]
    # The app's reason for a failure, such as `decode` or `local_store`.
    code: str | None = Field(default=None, max_length=64, pattern=r"^[a-z0-9_.-]+$")


@router.post("/applied", status_code=status.HTTP_204_NO_CONTENT)
async def report_sync_apply(
    report: SyncApplyReport, auth: CurrentAuthDep, request: Request, session: SessionDep
) -> None:
    if auth.device_id is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "device_id_required")
    limiter = request.app.state.sync_apply_limiter
    key = str(auth.device_id)
    if not limiter.allow(key):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too_many_sync_reports")
    limiter.record(key)
    # A phone signed into another account since loses its old device row, and
    # an access token issued before still carries it.
    device = await session.get(UserDevice, auth.device_id)
    if device is None or device.user_id != auth.user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "device_not_found")
    session.add(
        DeviceSyncApply(
            user_id=auth.user_id,
            device_id=auth.device_id,
            result=report.result,
            code=report.code if report.result == "failed" else None,
        )
    )
