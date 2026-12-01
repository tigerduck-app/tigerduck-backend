"""What the portal's Student and Device timelines read besides the tables
the server keeps anyway (docs/portal/MOCK-SPEC.md 4, item 6): refused
sign-ins and refreshes, each provider attempt of a push, the switches an
app changed, and the sync results an app reports. Each goes with the
account and is purged after `RECORD_RETENTION_DAYS`. Keep in sync with
`b5e2d7c4a1f8_timeline_sources.py`."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from server.db import Base, foreign_key_index

# Days each record is kept (R1, R20, R21, R3 in
# _handoff/reviews/codex-portal-records-retention.md).
RECORD_RETENTION_DAYS = {
    "auth_attempts": 30,
    "push_attempts": 14,
    "device_switch_changes": 30,
    "device_sync_applies": 30,
}

# The requests an auth attempt records.
AUTH_STAGES = ("login", "refresh", "credentials")
# What an app reports after it applies the server's sync data.
SYNC_APPLY_RESULTS = ("applied", "failed")
# What `UNUserNotificationCenter` or `NotificationManagerCompat` reports.
NOTIFICATION_PERMISSIONS = ("allowed", "denied", "provisional")


def _among(column: str, values) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _user_at(table: str) -> Index:
    return Index(f"idx_{table}_user", "user_id", text("at DESC"))


class AuthAttempt(Base):
    """A refused sign-in, refresh or credential update of an account that
    exists (R1, R15), written apart from the refused request's rollback."""

    __tablename__ = "auth_attempts"
    __table_args__ = (
        CheckConstraint(_among("stage", AUTH_STAGES), name="chk_auth_attempts_stage"),
        _user_at("auth_attempts"),
        Index("idx_auth_attempts_at", "at"),
        foreign_key_index("auth_attempts", "device_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_devices.id", ondelete="SET NULL"), nullable=True
    )
    stage: Mapped[str] = mapped_column(String(16))
    # The refusal's `detail`, such as moodle_verification_failed.
    code: Mapped[str] = mapped_column(String(64))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PushAttempt(Base):
    """One provider send of a delivery, with APNs' or FCM's answer (R20)."""

    __tablename__ = "push_attempts"
    __table_args__ = (
        CheckConstraint(
            _among("result", ("accepted", "rejected")), name="chk_push_attempts_result"
        ),
        _user_at("push_attempts"),
        Index("idx_push_attempts_at", "at"),
        foreign_key_index("push_attempts", "push_job_id"),
        foreign_key_index("push_attempts", "device_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    push_job_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("push_jobs.id", ondelete="CASCADE")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_devices.id", ondelete="SET NULL"), nullable=True
    )
    provider: Mapped[str] = mapped_column(String(16))
    attempt: Mapped[int] = mapped_column(Integer)
    result: Mapped[str] = mapped_column(String(16))
    # The provider's reason for a rejection, or `exception` when the send raised.
    code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DeviceSwitchChange(Base):
    """A switch an app turned on or off, by its `user_devices` column (R21)."""

    __tablename__ = "device_switch_changes"
    __table_args__ = (
        _user_at("device_switch_changes"),
        Index("idx_device_switch_changes_at", "at"),
        foreign_key_index("device_switch_changes", "device_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    device_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_devices.id", ondelete="CASCADE")
    )
    switch: Mapped[str] = mapped_column(String(32))
    value: Mapped[bool] = mapped_column(Boolean)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DeviceSyncApply(Base):
    """An app's report that it applied the server's sync data, or failed to (R3)."""

    __tablename__ = "device_sync_applies"
    __table_args__ = (
        CheckConstraint(
            _among("result", SYNC_APPLY_RESULTS), name="chk_device_sync_applies_result"
        ),
        _user_at("device_sync_applies"),
        Index("idx_device_sync_applies_at", "at"),
        foreign_key_index("device_sync_applies", "device_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    device_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_devices.id", ondelete="CASCADE")
    )
    result: Mapped[str] = mapped_column(String(16))
    code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
