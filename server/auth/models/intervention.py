"""An operator's changes to a student from the portal's Student page
(docs/portal/MOCK-SPEC.md 2.7). Keep in sync with
`8d4f1b6e2a90_student_interventions.py`."""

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
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from server.db import Base, foreign_key_index

# A device's switch an operator may override, and its column on user_devices.
SWITCH_COLUMNS = {
    "cloud_sync": "cloud_sync_enabled",
    "sync_courses": "sync_courses",
    "sync_assignments": "sync_assignments",
    "sync_live_activity": "sync_live_activity",
    "server_push": "server_push_enabled",
    "bulletin_push": "bulletin_push_enabled",
}

# The switches the server acts on (`effective` in server/auth/switch_overrides.py),
# the only ones an override can change. The others are read only by the
# shared-data cleanup, which an override never counts in (Q56).
OVERRIDABLE_SWITCHES = ("cloud_sync", "server_push", "bulletin_push")

REASON_CODES = ("student_request", "support_case", "bug_investigation", "data_repair", "test")


def _among(column: str, values) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class AdminSyncOverride(Base):
    """An operator's value for a device's switch. It holds until the app
    changes or reports that switch (`released_by` app_change or app_report),
    the operator undoes it, a later override replaces it, or the device
    signs out."""

    __tablename__ = "admin_sync_overrides"
    __table_args__ = (
        CheckConstraint(
            _among("switch", OVERRIDABLE_SWITCHES), name="chk_admin_sync_overrides_switch"
        ),
        CheckConstraint(
            _among("released_by", ("app_change", "app_report", "undo", "replaced", "signed_out")),
            name="chk_admin_sync_overrides_released_by",
        ),
        CheckConstraint(
            "(released_at IS NULL) = (released_by IS NULL)",
            name="chk_admin_sync_overrides_released",
        ),
        Index(
            "uq_admin_sync_overrides_held",
            "device_id",
            "switch",
            unique=True,
            postgresql_where=text("released_at IS NULL"),
        ),
        foreign_key_index("admin_sync_overrides", "user_id"),
        foreign_key_index("admin_sync_overrides", "device_id"),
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
    app_value_before: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    created_by: Mapped[str] = mapped_column(Text)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    released_by: Mapped[str | None] = mapped_column(String(16), nullable=True)


class StudentIntervention(Base):
    """One intervention with its reason and before and after values,
    deleted with the account; the audit row keeps only the reason code
    (Q57)."""

    __tablename__ = "student_interventions"
    __table_args__ = (
        CheckConstraint(
            _among("reason_code", REASON_CODES), name="chk_student_interventions_reason_code"
        ),
        Index(
            "idx_student_interventions_user",
            "user_id",
            text("created_at DESC"),
            text("id DESC"),
        ),
        foreign_key_index("student_interventions", "device_id"),
        foreign_key_index("student_interventions", "override_id"),
        foreign_key_index("student_interventions", "undone_by"),
        Index("uq_student_interventions_request", "request_id", unique=True),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_devices.id", ondelete="SET NULL"), nullable=True
    )
    override_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("admin_sync_overrides.id", ondelete="SET NULL"), nullable=True
    )
    action: Mapped[str] = mapped_column(String(32))
    reason_code: Mapped[str] = mapped_column(String(32))
    reason: Mapped[str] = mapped_column(Text)
    before: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    after: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    actor: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    undone_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("student_interventions.id", ondelete="SET NULL"), nullable=True
    )
    # The portal's id for one confirmed run, so a retried request answers
    # the first run rather than repeating it.
    request_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
