"""Pen pals: a pairing of two students, and the one-time codes that make one.

Keep in sync with `d4a7e2b9c6f1_pen_pals.py` and `e8b3f1a6d2c4_pen_pal_endings.py`.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    DDL,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    event,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, MappedColumn, mapped_column

from server.db import Base, among, foreign_key_index

#: What a student lets a pen pal see of them, in the order the API lists them:
#: the class tables of the current term and later ones, and of earlier ones.
SWITCHES = ("latest_class_table", "past_class_tables", "clubs", "assignments")
#: The one class table switch apps before iOS 4.3.0 have, for every term.
EVERY_CLASS_TABLE = "live_class_table"

CODE_STATES = ("waiting", "asked", "paired", "spent")


def _switch(on: bool, column: str | None = None) -> MappedColumn[bool]:
    default = {"default": on, "server_default": text("true" if on else "false")}
    return mapped_column(*filter(None, (column, Boolean)), nullable=False, **default)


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
    # Under the column's name from before the past terms had a switch of their own.
    low_allows_latest_class_table: Mapped[bool] = _switch(True, "low_allows_live_class_table")
    low_allows_past_class_tables: Mapped[bool] = _switch(False)
    low_allows_clubs: Mapped[bool] = _switch(False)
    low_allows_assignments: Mapped[bool] = _switch(False)
    high_allows_latest_class_table: Mapped[bool] = _switch(True, "high_allows_live_class_table")
    high_allows_past_class_tables: Mapped[bool] = _switch(False)
    high_allows_clubs: Mapped[bool] = _switch(False)
    high_allows_assignments: Mapped[bool] = _switch(False)

    def side(self, user_id: uuid.UUID) -> str:
        return "low" if user_id == self.low_user_id else "high"

    def other(self, user_id: uuid.UUID) -> uuid.UUID:
        return self.high_user_id if user_id == self.low_user_id else self.low_user_id

    def allowed_by(self, user_id: uuid.UUID) -> dict[str, bool]:
        """What `user_id` lets the other student see. The older apps' one
        class table switch reads as on while either of the two is."""
        side = self.side(user_id)
        allowed = {switch: getattr(self, f"{side}_allows_{switch}") for switch in SWITCHES}
        return {EVERY_CLASS_TABLE: allowed["latest_class_table"] or allowed["past_class_tables"], **allowed}

    def allow(self, user_id: uuid.UUID, changes: dict[str, bool]) -> None:
        """Sets the switches `changes` names. The older apps' one turns both
        class table switches off, and only the latest on, so that a device
        with an older app never shares past terms again."""
        side = self.side(user_id)
        changes = dict(changes)
        every = changes.pop(EVERY_CLASS_TABLE, None)
        if every is not None:
            changes = {"latest_class_table": every, **({} if every else {"past_class_tables": False}), **changes}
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


class PenPalEnding(Base):
    """An ended pairing, by its id alone, for the portal to copy into the
    account deletion log, which a restore replays (`portal/app/restore.py`);
    the portal deletes the row a week later."""

    __tablename__ = "pen_pal_endings"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    pairing_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    ended_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# However a pairing's row goes (a student's ending, an account's deletion, an
# operator, a restore's replay), this takes its entry and its place in `order`
# out of both students' `pen_pals` documents and queues the line for the log.
PAIRING_ENDED_SQL = """
CREATE OR REPLACE FUNCTION pen_pal_pairing_ended() RETURNS trigger
LANGUAGE plpgsql SET search_path = public AS $$
DECLARE
    student uuid;
    stored record;
    cleaned jsonb;
    change bigint;
BEGIN
    INSERT INTO pen_pal_endings (pairing_id) VALUES (OLD.id);
    FOREACH student IN ARRAY ARRAY[OLD.low_user_id, OLD.high_user_id] LOOP
        -- An account that is being deleted takes its documents with it.
        CONTINUE WHEN NOT EXISTS (SELECT 1 FROM users WHERE id = student);
        -- The order every writer of a settings document takes: sync state, then the document.
        INSERT INTO user_sync_state (user_id) VALUES (student) ON CONFLICT (user_id) DO NOTHING;
        PERFORM 1 FROM user_sync_state WHERE user_id = student FOR UPDATE;
        SELECT id, document, revision INTO stored FROM user_settings_documents
        WHERE user_id = student AND namespace = 'pen_pals' AND deleted_at IS NULL
        FOR UPDATE;
        CONTINUE WHEN NOT FOUND;
        cleaned := stored.document;
        IF jsonb_typeof(cleaned -> 'pen_pals') = 'object' THEN
            cleaned := jsonb_set(cleaned, '{pen_pals}', COALESCE(
                (SELECT jsonb_object_agg(key, value) FROM jsonb_each(cleaned -> 'pen_pals')
                 WHERE lower(key) <> OLD.id::text),
                '{}'::jsonb));
        END IF;
        IF jsonb_typeof(cleaned #> '{order,ids}') = 'array' THEN
            cleaned := jsonb_set(cleaned, '{order,ids}', COALESCE(
                (SELECT jsonb_agg(item ORDER BY place)
                 FROM jsonb_array_elements(cleaned #> '{order,ids}') WITH ORDINALITY AS listed(item, place)
                 WHERE jsonb_typeof(item) <> 'string' OR lower(item #>> '{}') <> OLD.id::text),
                '[]'::jsonb));
        END IF;
        CONTINUE WHEN cleaned = stored.document;
        UPDATE user_settings_documents
        SET document = cleaned, revision = stored.revision + 1, updated_by_device_id = NULL, updated_at = now()
        WHERE id = stored.id;
        INSERT INTO user_change_log (user_id, entity_type, entity_id, operation, payload)
        VALUES (student, 'settings_document', 'pen_pals', 'upsert',
                jsonb_build_object('revision', stored.revision + 1))
        RETURNING revision INTO change;
        UPDATE user_sync_state SET current_revision = change, updated_at = now() WHERE user_id = student;
    END LOOP;
    RETURN OLD;
END $$
"""
PAIRING_ENDED_TRIGGER_SQL = (
    "DROP TRIGGER IF EXISTS trg_pen_pal_pairing_ended ON pen_pal_pairings",
    "CREATE TRIGGER trg_pen_pal_pairing_ended AFTER DELETE ON pen_pal_pairings"
    " FOR EACH ROW EXECUTE FUNCTION pen_pal_pairing_ended()",
)

event.listen(Base.metadata, "after_create", DDL(PAIRING_ENDED_SQL))
for _statement in PAIRING_ENDED_TRIGGER_SQL:
    event.listen(Base.metadata, "after_create", DDL(_statement))
