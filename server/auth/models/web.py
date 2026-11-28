"""TigerDuck Web's sign-in pairings (docs/web-sessions.md, section 2)."""

from __future__ import annotations

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, String, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from server.db import Base

from .enums import WebPairingStatus


class WebPairing(Base):
    """A browser's request to sign in, which an app approves or denies.

    Only hashes of its two secrets are kept: the code the QR code carries,
    which the app sends, and the poll secret the page keeps. The session is
    made when the page picks the approval up, so the cookie's token exists
    only in that reply.
    """

    __tablename__ = "web_pairings"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
        default=uuid.uuid4,
    )
    # SHA-256, hex, of the code and the poll secret.
    code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    poll_secret_hash: Mapped[str] = mapped_column(String(64))
    confirmation_number: Mapped[str] = mapped_column(String(4))
    # The browser's description for the approve screen (`web_client.py`).
    client: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(
        String(16),
        default=WebPairingStatus.pending.value,
        server_default=WebPairingStatus.pending.value,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # The account and the device whose app approved or denied it. Either
    # going leaves the pairing, without them, so the page still learns its
    # end: a pickup then finds no approver (docs/web-sessions.md, section 2).
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    decided_by_device_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user_devices.id", ondelete="SET NULL"),
        nullable=True,
    )
    decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    picked_up_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    web_session_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("auth_sessions.id", ondelete="SET NULL"), nullable=True
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'approved', 'denied', 'cancelled', 'used')",
            name="chk_web_pairing_status",
        ),
        CheckConstraint(
            "confirmation_number ~ '^[0-9]{4}$'", name="chk_web_pairing_number"
        ),
        CheckConstraint(
            "status NOT IN ('approved', 'denied', 'used') OR decided_at IS NOT NULL",
            name="chk_web_pairing_decision",
        ),
        CheckConstraint(
            "status <> 'used' OR picked_up_at IS NOT NULL",
            name="chk_web_pairing_pickup",
        ),
        # The nightly purge (`server/auth/retention.py`).
        Index("idx_web_pairings_expires", "expires_at"),
    )
