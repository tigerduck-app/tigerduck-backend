"""Outbound push work: one job per intended notification, one delivery
row per device it was actually sent to."""

from __future__ import annotations
import uuid
from datetime import UTC, datetime
import sqlalchemy as sa
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from server.db import Base
from .enums import PushDeliveryStatus, PushJobStatus

#: The statuses under which a push job's `(user_id, dedupe_key)` is taken:
#: the predicate of `ux_push_jobs_dedupe_active` below.
PUSH_JOB_DEDUPE_ACTIVE_STATUSES: tuple[str, ...] = (
    PushJobStatus.pending.value,
    PushJobStatus.processing.value,
    PushJobStatus.sent.value,
    PushJobStatus.partial_failed.value,
)

#: Those statuses as SQL text, for an `ON CONFLICT` aimed at that partial
#: index: as bound values, a generic plan of the statement would not find the
#: index (Postgres 42P10). Built from the statuses, while the index keeps its
#: own text, so a status added here fails the tests until a migration follows.
PUSH_JOB_DEDUPE_ACTIVE_WHERE = sa.text(
    "status IN (" + ", ".join(f"'{s}'" for s in PUSH_JOB_DEDUPE_ACTIVE_STATUSES) + ")"
)

#: The statuses a push job ends in, as SQL text for the same reason: the
#: predicate of `idx_push_jobs_finished`.
PUSH_JOB_FINISHED_WHERE = sa.text(
    "status IN ('sent', 'partial_failed', 'failed', 'cancelled')"
)

#: A job yet to go out, as SQL text for the same reason: the predicate of
#: `idx_push_jobs_due` and `idx_push_jobs_user_pending`.
PUSH_JOB_PENDING_WHERE = sa.text("status = 'pending'")

#: A sync trigger that holds its dedupe key, as SQL text for the same reason:
#: the predicate of `idx_push_jobs_sync_trigger`.
SYNC_TRIGGER_ACTIVE_WHERE = sa.text(
    f"scenario = 'sync_trigger' AND {PUSH_JOB_DEDUPE_ACTIVE_WHERE.text}"
)

#: A delivered assignment reminder that carries its due time, and that due
#: time in epoch seconds, as SQL text for the same reason: the predicate and
#: expression of `idx_push_jobs_reminder_due`. Postgres may read the due time
#: before it tests the predicate, so the cast checks the type itself.
SENT_REMINDER_WHERE = sa.text(
    "channel = 'assignment' AND status IN ('sent', 'partial_failed')"
    " AND jsonb_typeof(payload -> 'due_epoch') = 'number'"
)
REMINDER_DUE_EPOCH = (
    "CASE WHEN jsonb_typeof(payload -> 'due_epoch') = 'number'"
    " THEN (payload ->> 'due_epoch')::float8 END"
)

#: What a finished job's dedupe key becomes once the job lets go of it: the
#: key, this mark and the job's id.
RELEASED_KEY_MARK = ":finished:"

#: A finished job that still holds its dedupe key in
#: `ux_push_jobs_dedupe_active`, as SQL text for the same reason: the
#: predicate of `idx_push_jobs_key_held`.
PUSH_JOB_KEY_HELD_WHERE = sa.text(
    "status IN ('sent', 'partial_failed')"
    f" AND dedupe_key NOT LIKE '%{RELEASED_KEY_MARK}%'"
)


class PushJob(Base):
    """One logical notification to a user (fan-out happens in
    push_deliveries). Created Phase 1, activated Phase 4."""

    __tablename__ = "push_jobs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user_devices.id", ondelete="SET NULL"),
        nullable=True,
    )
    dedupe_key: Mapped[str] = mapped_column(String(256))
    channel: Mapped[str] = mapped_column(String(32))
    scenario: Mapped[str] = mapped_column(String(64))
    fire_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Client-side default, not just server_default: the claim in
    # push/pipeline.py compares this column against datetime.now(UTC), so
    # a value stamped by the database's own now() can read as not-yet-
    # available when the database clock leads the app host's -- the same
    # clock the claim later uses. server_default stays as a floor for any
    # row written outside SQLAlchemy's insert path.
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )
    priority: Mapped[int] = mapped_column(Integer, default=100, server_default="100")
    payload: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(
        String(16), default=PushJobStatus.pending.value, server_default="pending"
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    locked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    locked_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "channel IN ('assignment', 'course', 'bulletin', 'system', 'custom', 'schedule')",
            name="chk_push_job_channel",
        ),
        CheckConstraint(
            "status IN ('pending', 'processing', 'sent', "
            "'partial_failed', 'failed', 'cancelled')",
            name="chk_push_job_status",
        ),
        CheckConstraint(
            "attempts >= 0 AND max_attempts > 0", name="chk_push_job_attempts"
        ),
        # The spec's original partial index only
        # covered pending/processing, which let the next 8-hour sync round
        # re-create an already-sent reminder. Covering delivered states too
        # makes the dedupe key durable; "notify again because content
        # changed" must use a NEW dedupe_key (e.g. embed due_at) after
        # cancelling the old job.
        Index(
            "ux_push_jobs_dedupe_active",
            "user_id",
            "dedupe_key",
            unique=True,
            postgresql_where=sa.text(
                "status IN ('pending', 'processing', 'sent', 'partial_failed')"
            ),
        ),
        Index(
            "idx_push_jobs_due",
            "status",
            "fire_at",
            "available_at",
            "priority",
            postgresql_where=PUSH_JOB_PENDING_WHERE,
        ),
        # The stale-lock sweep that opens every push tick. Only the few jobs
        # mid-delivery are in `processing`, out of a year of mostly finished
        # rows.
        Index(
            "idx_push_jobs_stale_lock",
            "locked_at",
            postgresql_where=sa.text("status = 'processing'"),
        ),
        # The jobs finished lately, which sql-exporter counts every 30 seconds,
        # out of a year of finished jobs.
        Index(
            "idx_push_jobs_finished",
            "updated_at",
            postgresql_where=PUSH_JOB_FINISHED_WHERE,
        ),
        # Deleting a device sets null on its jobs.
        Index(
            "idx_push_jobs_device",
            "device_id",
            postgresql_where=sa.text("device_id IS NOT NULL"),
        ),
        # A custom push's jobs by the request id in their dedupe key
        # (`custom:<request id>:<device>`), which the portal's recent sends
        # count every few seconds while one is queueing.
        Index(
            "idx_push_jobs_custom_request",
            sa.text("split_part(dedupe_key, ':', 2)"),
            postgresql_where=sa.text("channel = 'custom'"),
        ),
        # A user's jobs, which the portal's user and inspection pages read
        # newest first, and a deregister's cascade deletes.
        Index("idx_push_jobs_user", "user_id", "created_at"),
        # A user's jobs yet to go out on a channel, which the schedule,
        # reminder and cancel scans read by key prefix, out of a year of the
        # user's jobs.
        Index(
            "idx_push_jobs_user_pending",
            "user_id",
            "channel",
            postgresql_where=PUSH_JOB_PENDING_WHERE,
        ),
        # A user's latest sync trigger (`push.sync_trigger`).
        Index(
            "idx_push_jobs_sync_trigger",
            "user_id",
            "fire_at",
            "id",
            postgresql_where=SYNC_TRIGGER_ACTIVE_WHERE,
        ),
        # The reminders whose due time just passed, read every 30 seconds
        # (`push.reminders.wake_at_due_times`).
        Index(
            "idx_push_jobs_reminder_due",
            sa.text(f"({REMINDER_DUE_EPOCH})"),
            postgresql_where=SENT_REMINDER_WHERE,
        ),
        # The finished jobs whose key `push.retention` lets go of.
        Index(
            "idx_push_jobs_key_held",
            "updated_at",
            postgresql_where=PUSH_JOB_KEY_HELD_WHERE,
        ),
    )
class PushDelivery(Base):
    """One push_job sent to one specific token. Provider / token columns are
    denormalized so history survives token-row deletion."""

    __tablename__ = "push_deliveries"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    push_job_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("push_jobs.id", ondelete="CASCADE")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user_devices.id", ondelete="SET NULL"),
        nullable=True,
    )
    push_token_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("device_push_tokens.id", ondelete="SET NULL"),
        nullable=True,
    )
    provider: Mapped[str] = mapped_column(String(16))
    token_kind: Mapped[str] = mapped_column(String(32))
    token_hash: Mapped[str] = mapped_column(String(64))
    scope_key: Mapped[str] = mapped_column(String(160), default="", server_default="")
    status: Mapped[str] = mapped_column(
        String(16), default=PushDeliveryStatus.pending.value, server_default="pending"
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    provider_message_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True
    )
    failure_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    failure_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_retry_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'sent', 'failed', 'skipped')",
            name="chk_delivery_status",
        ),
        CheckConstraint(
            "provider IN ('apns', 'fcm')", name="chk_delivery_provider"
        ),
        CheckConstraint(
            "token_kind IN ('standard', 'push_to_start', 'live_activity_update')",
            name="chk_delivery_token_kind",
        ),
        CheckConstraint(
            "attempts >= 0 AND max_attempts > 0", name="chk_delivery_attempts"
        ),
        Index(
            "ux_push_delivery_job_token",
            "push_job_id",
            "token_hash",
            "token_kind",
            "scope_key",
            unique=True,
        ),
        Index(
            "idx_push_deliveries_pending",
            "status",
            "next_retry_at",
            postgresql_where=sa.text("status = 'pending'"),
        ),
        # The deliveries finished lately, which sql-exporter counts every 30
        # seconds, out of a year of them.
        Index(
            "idx_push_deliveries_finished",
            "updated_at",
            postgresql_where=sa.text("status <> 'pending'"),
        ),
        # Deleting a push token or a device sets null on its deliveries.
        Index(
            "idx_push_deliveries_token",
            "push_token_id",
            postgresql_where=sa.text("push_token_id IS NOT NULL"),
        ),
        Index(
            "idx_push_deliveries_device",
            "device_id",
            postgresql_where=sa.text("device_id IS NOT NULL"),
        ),
        # A user's deliveries, as `idx_push_jobs_user`.
        Index("idx_push_deliveries_user", "user_id", "created_at"),
    )
