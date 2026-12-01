"""The crash reports the apps upload (docs/portal/MOCK-SPEC.md 3.2, section 4
item 7): MetricKit's on Apple, ApplicationExitInfo's and the app's own
uncaught-exception handler's on Android. Each keeps the exception type and
the top frames, never the exception's message or reason (Q60). Keep in sync
with `c7d2e9a4f1b3_crash_reports.py`."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from server.db import Base, among, foreign_key_index

CRASH_RETENTION_DAYS = 365
CRASH_SOURCES = ("metrickit", "exit_info", "uncaught_handler")
# Watch, Wear OS, widgets and extensions do not report crashes.
CRASH_PLATFORMS = ("ios", "ipados", "macos", "android")


class CrashReport(Base):
    __tablename__ = "crash_reports"
    __table_args__ = (
        UniqueConstraint("client_device_id", "client_report_id", name="uq_crash_reports_report"),
        CheckConstraint(among("source", CRASH_SOURCES), name="chk_crash_reports_source"),
        CheckConstraint(among("platform", CRASH_PLATFORMS), name="chk_crash_reports_platform"),
        Index("idx_crash_reports_occurred", text("occurred_at DESC")),
        Index("idx_crash_reports_user", "user_id", text("occurred_at DESC")),
        Index("idx_crash_reports_signature", "signature", "occurred_at"),
        foreign_key_index("crash_reports", "device_id"),
        Index("idx_crash_reports_unnamed", "received_at", postgresql_where=text("device_id IS NULL")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # The app's own device id, signed in or not, and its id for the report.
    client_device_id: Mapped[str] = mapped_column(String(128))
    client_report_id: Mapped[str] = mapped_column(String(64))
    # The account signed in when it crashed and its device; null when unknown.
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_devices.id", ondelete="SET NULL"), nullable=True
    )
    platform: Mapped[str] = mapped_column(String(16))
    app_version: Mapped[str] = mapped_column(String(32))
    app_build: Mapped[str | None] = mapped_column(String(32), nullable=True)
    os_version: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(16))
    exception_type: Mapped[str] = mapped_column(String(128))
    # The first frame in the app's own code, as the list and tiles show it.
    top_frame: Mapped[str] = mapped_column(String(400))
    # SHA-256 of the exception type and top frame: crashes of one cause.
    signature: Mapped[str] = mapped_column(String(64))
    frames: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    symbolicated: Mapped[bool] = mapped_column(Boolean, server_default="false")
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
