"""The captcha reads counted against each account, and the evaluation pages
the apps could not read. Keep in sync with `e9c4a7b2d5f1_captcha_reads.py`
and `f4b9d2a7c1e8_course_evaluation_reports.py`."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from server.db import Base, among

REPORT_RETENTION_DAYS = 90
REPORT_KINDS = ("list", "form", "unknown_form")
REPORT_TERMS = ("final", "midterm")
# As crash reports'.
REPORT_PLATFORMS = ("ios", "ipados", "macos", "android")


class CaptchaRead(Base):
    __tablename__ = "captcha_reads"
    __table_args__ = (Index("idx_captcha_reads_user", "user_id", "read_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    read_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CourseEvaluationReport(Base):
    """A page an app could not read, or a form the rules do not fully list, as the
    app sent it with the school session's values blanked."""

    __tablename__ = "course_evaluation_reports"
    __table_args__ = (
        UniqueConstraint("user_id", "page_sha256", name="uq_course_evaluation_reports_page"),
        CheckConstraint(among("kind", REPORT_KINDS), name="chk_course_evaluation_reports_kind"),
        CheckConstraint(among("term", REPORT_TERMS), name="chk_course_evaluation_reports_term"),
        CheckConstraint(
            among("platform", REPORT_PLATFORMS), name="chk_course_evaluation_reports_platform"
        ),
        Index("idx_course_evaluation_reports_user", "user_id", "received_at"),
        Index("idx_course_evaluation_reports_received", "received_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(String(16))
    term: Mapped[str] = mapped_column(String(8))
    problems: Mapped[list[Any]] = mapped_column(JSONB)
    page: Mapped[str] = mapped_column(Text)
    page_sha256: Mapped[str] = mapped_column(String(64))
    # The ETag of the rules the app read the page by.
    rules_etag: Mapped[str | None] = mapped_column(String(80), nullable=True)
    platform: Mapped[str] = mapped_column(String(16))
    app_version: Mapped[str] = mapped_column(String(32))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
