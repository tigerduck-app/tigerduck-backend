"""Pen pals: a pairing of two students, and the one-time codes that make one.

Keep in sync with `d4a7e2b9c6f1_pen_pals.py`.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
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
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, MappedColumn, mapped_column

from server.db import Base, among, foreign_key_index

#: What a student lets a pen pal see of them, in the order the API lists them.
SWITCHES = ("live_class_table", "clubs", "assignments")
#: The switches that are on when two students pair.
ON_AT_PAIRING = frozenset({"live_class_table"})

CODE_STATES = ("waiting", "asked", "paired", "spent")


def _switch(on: bool) -> MappedColumn[bool]:
    return mapped_column(Boolean, nullable=False, default=on, server_default=text("true" if on else "false"))


class PenPalPairing(Base):
    """Two students, the one with the lower id as `low`, and what each lets
    the other see. Ending a pairing deletes its row."""

    __tablename__ = "pen_pal_pairings"
    __table_args__ = (
        UniqueConstraint("low_user_id", "high_user_id", name="uq_pen_pal_pairings_pair"),
        CheckConstraint("low_user_id < high_user_id", name="chk_pen_pal_pairings_order"),
        Index("idx_pen_pal_pairings_high_user_id", "high_user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=func.gen_random_uuid()
    )
    low_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    high_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    paired_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    low_allows_live_class_table: Mapped[bool] = _switch(True)
    low_allows_clubs: Mapped[bool] = _switch(False)
    low_allows_assignments: Mapped[bool] = _switch(False)
    high_allows_live_class_table: Mapped[bool] = _switch(True)
    high_allows_clubs: Mapped[bool] = _switch(False)
    high_allows_assignments: Mapped[bool] = _switch(False)

    def side(self, user_id: uuid.UUID) -> str:
        return "low" if user_id == self.low_user_id else "high"

    def other(self, user_id: uuid.UUID) -> uuid.UUID:
        return self.high_user_id if user_id == self.low_user_id else self.low_user_id

    def allowed_by(self, user_id: uuid.UUID) -> dict[str, bool]:
        """What `user_id` lets the other student see."""
        side = self.side(user_id)
        return {switch: getattr(self, f"{side}_allows_{switch}") for switch in SWITCHES}

    def allow(self, user_id: uuid.UUID, changes: dict[str, bool]) -> None:
        side = self.side(user_id)
        for switch, on in changes.items():
            setattr(self, f"{side}_allows_{switch}", on)


class PenPalCode(Base):
    """A one-time code its owner shows, the one request it takes and what
    became of it. `code_hash` is the SHA-256 of the code, which no row keeps."""

    __tablename__ = "pen_pal_codes"
    __table_args__ = (
        UniqueConstraint("code_hash", name="uq_pen_pal_codes_hash"),
        CheckConstraint(among("state", CODE_STATES), name="chk_pen_pal_codes_state"),
        Index("idx_pen_pal_codes_owner_user_id", "owner_user_id"),
        foreign_key_index("pen_pal_codes", "requester_user_id"),
        Index("idx_pen_pal_codes_expires_at", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=func.gen_random_uuid()
    )
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="waiting", server_default="waiting")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    requester_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    asked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When the requester last read what became of the request.
    requester_read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # No foreign key: the row outlives a pairing that ends within its hour.
    pairing_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
