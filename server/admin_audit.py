"""Who did what in the portal, to which account or device.

The portal writes these rows with raw SQL (`portal/app/audit.py`); the backend
owns the table and prunes rows older than `admin_audit_retention_days`. Keep
the model in sync with `d07bc39dde6c_admin_audit_log.py`.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import structlog
from sqlalchemy import BigInteger, DateTime, Index, String, Text, cast, delete, exists, func, text
from sqlalchemy.dialects.postgresql import INET, JSONB, UUID
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column

from server.bulletins.models import Bulletin
from server.config import Settings
from server.db import Base, delete_in_batches, lift_timeouts

logger = structlog.get_logger(__name__)


class AdminAuditLog(Base):
    __tablename__ = "admin_audit_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # The operator's Cloudflare Access email, or "dev".
    actor: Mapped[str] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    # No foreign keys: the record outlives the account or device it names.
    target_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    target_device_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    detail: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    ip: Mapped[str | None] = mapped_column(INET)
    # Why an operator changed a student (Q57); the free text stays in
    # student_interventions, which goes with the account.
    reason_code: Mapped[str | None] = mapped_column(String(32))

    __table_args__ = (
        Index("idx_admin_audit_ts", text("ts DESC")),
        Index(
            "idx_admin_audit_target_user",
            "target_user_id",
            text("ts DESC"),
            postgresql_where=text("target_user_id IS NOT NULL"),
        ),
    )


class AdminPreview(Base):
    """What an operator was shown before an action that cannot be taken back:
    the action runs only on it, before `expires_at`, and once. The portal's
    deregister writes it with raw SQL (`portal/app/routes/deregister.py`);
    keep the model in sync with `c4e1a7b9d2f6_admin_previews.py`."""

    __tablename__ = "admin_previews"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    # The admin_audit_log action it previews, such as `user.deregister`.
    action: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # What the action runs on, as the preview resolved it.
    subject: Mapped[dict] = mapped_column(JSONB)
    # The action's outcome, set in its transaction. A repeat of the same
    # request answers with it: a custom push resent unchanged, or a
    # deregister naming the same student id.
    result: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


# A preview outlives its expiry this long, for a repeat of its action.
PREVIEW_KEPT = timedelta(days=1)
# A custom push bulletin not yet sent, which reads the anonymous devices its
# audience holds when the dispatcher gets to it (bulletins/dispatcher.py).
_AWAITED = exists().where(
    Bulletin.notified_at.is_(None),
    Bulletin.dispatch_filter_json["audience"].astext
    == func.replace(cast(AdminPreview.id, Text), "-", ""),
)


async def prune_admin_audit_log(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> int:
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=settings.admin_audit_retention_days)
    deleted, stopped_early = await delete_in_batches(
        session_factory, AdminAuditLog, AdminAuditLog.ts < cutoff
    )
    async with session_factory() as session:
        await lift_timeouts(session)
        await session.execute(
            delete(AdminPreview).where(
                AdminPreview.expires_at < now - PREVIEW_KEPT, ~_AWAITED
            )
        )
        await session.commit()
    logger.info(
        "admin_audit.retention.done",
        deleted=deleted,
        stopped_early=stopped_early,
        cutoff=cutoff.isoformat(),
        retention_days=settings.admin_audit_retention_days,
    )
    return deleted
