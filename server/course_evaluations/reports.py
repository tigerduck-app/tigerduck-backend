"""The course evaluation pages the apps could not read, kept for fixing
`rules.json`; read on the database, nothing serves them back."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from server.auth.schemas import Line
from server.course_evaluations.models import CourseEvaluationReport

# Reports an account stores in a day: one per course of a full evaluation,
# with room for a list and a form that both changed.
DAILY_MAX = 20
# A list or form page is about 30 KB; a hundred times that is not a page.
MAX_PAGE_CHARACTERS = 200_000
# Namespace ("TDER") of the per-account report lock, in the two-int4 key form
# of the sign-in lock in server/auth/service.py.
_REPORT_LOCK = 0x54444552


class ReportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["list", "form", "unknown_form"]
    term: Literal["final", "midterm"]
    problems: list[Annotated[Line, StringConstraints(max_length=300)]] = Field(max_length=64)
    # Postgres text cannot hold a NUL.
    page: str = Field(min_length=1, max_length=MAX_PAGE_CHARACTERS, pattern=r"^[^\x00]*$")
    rules_etag: Line | None = Field(default=None, max_length=80)
    platform: Literal["ios", "ipados", "macos", "android"]
    app_version: str = Field(min_length=1, max_length=32, pattern=r"^[0-9A-Za-z.+_-]+$")


async def store(session: AsyncSession, user_id: uuid.UUID, report: ReportIn) -> None:
    """Keeps the report unless the account sent the same page before; past
    the account's daily cap it is refused with 429."""
    digest = hashlib.sha256(report.page.encode()).hexdigest()
    await session.execute(select(func.pg_advisory_xact_lock(_REPORT_LOCK, func.hashtext(str(user_id)))))
    seen = await session.scalar(
        select(CourseEvaluationReport.id).where(
            CourseEvaluationReport.user_id == user_id, CourseEvaluationReport.page_sha256 == digest
        )
    )
    if seen is not None:
        return
    today = await session.scalar(
        select(func.count()).where(
            CourseEvaluationReport.user_id == user_id,
            CourseEvaluationReport.received_at > datetime.now(UTC) - timedelta(days=1),
        )
    )
    if today >= DAILY_MAX:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too_many_evaluation_reports")
    await session.execute(
        pg_insert(CourseEvaluationReport)
        .values(
            user_id=user_id,
            kind=report.kind,
            term=report.term,
            problems=report.problems,
            page=report.page,
            page_sha256=digest,
            rules_etag=report.rules_etag,
            platform=report.platform,
            app_version=report.app_version,
        )
        .on_conflict_do_nothing(constraint="uq_course_evaluation_reports_page")
    )
