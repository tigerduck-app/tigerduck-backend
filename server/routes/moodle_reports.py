"""`POST /v4/moodle/reports` (docs/api-v4.md): the forum discussions in the
student's own Moodle notification list, by their ids alone."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from server.auth.dependencies import CurrentAuthDep
from server.course_announcements.reports import take_report
from server.db import BIGINT_VALUES, SessionDep
from server.feature_flags import flags_of

router = APIRouter(prefix="/moodle/reports", tags=["moodle-reports"])

MoodleId = Annotated[int, Field(strict=True, ge=1, lt=BIGINT_VALUES.stop)]


class Discussion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    forum_id: MoodleId
    discussion_id: MoodleId


class MoodleReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    discussions: list[Discussion] = Field(max_length=50)


@router.post("", status_code=status.HTTP_204_NO_CONTENT)
async def report(
    payload: MoodleReport, request: Request, auth: CurrentAuthDep, session: SessionDep
) -> None:
    if not (await flags_of(session, request.app.state, auth.user_id))["moodle_reports"]:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "not_enabled")
    # Moodle numbers discussions upwards, so the last of each forum is its newest.
    newest = {d.forum_id: d.discussion_id for d in sorted(payload.discussions, key=lambda d: d.discussion_id)}
    await take_report(session, user_id=auth.user_id, newest=newest, now=datetime.now(UTC))
