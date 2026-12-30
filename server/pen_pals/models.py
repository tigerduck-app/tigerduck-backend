"""Pen pals: a pairing of two students, the one-time codes and the requests
that make one, and blocks, reports and suspensions.

Keep in sync with `d4a7e2b9c6f1_pen_pals.py`, `e8b3f1a6d2c4_pen_pal_endings.py`,
`b3f7d1c8a5e2_pen_pal_past_class_tables.py` and `c8d2f5a9b1e4_pen_pal_requests.py`.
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
REQUEST_VIAS = ("link", "student_id")
REPORT_REASONS = ("harassment", "impersonation", "other")
REPORT_OUTCOMES = ("dismissed", "suspended")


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
    # Whose step made the pairing; null when both watched it happen.
    low_acted: Mapped[bool | None] = mapped_column(Boolean)

    def side(self, user_id: uuid.UUID) -> str:
        return "low" if user_id == self.low_user_id else "high"

    def other(self, user_id: uuid.UUID) -> uuid.UUID:
        return self.high_user_id if user_id == self.low_user_id else self.low_user_id

    def made_by(self, user_id: uuid.UUID) -> bool:
        """Whether the pairing is no news to `user_id`."""
        return self.low_acted is None or self.low_acted == (self.side(user_id) == "low")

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


# The tables below name students by student ID in upper case, not by account:
# a request to an ID without an account must look like any other, and reports
# and suspensions outlive the account.


def _student_id(**options: bool) -> MappedColumn[str]:
    return mapped_column(String(64), nullable=False, **options)


def _name() -> MappedColumn[str | None]:
    return mapped_column(String(128))


def _at(*, now: bool = False, required: bool = True) -> MappedColumn:
    default = {"server_default": func.now()} if now else {}
    return mapped_column(DateTime(timezone=True), nullable=not required, **default)


class PenPalLink(Base):
    """A student's persistent link by its code, one that is open and those
    reset within a month. The code is kept as text, since every device of the
    student shows it."""

    __tablename__ = "pen_pal_links"
    __table_args__ = (
        Index("uq_pen_pal_links_open", "student_id", unique=True, postgresql_where=text("reset_at IS NULL")),
        Index("idx_pen_pal_links_student_id", "student_id"),
    )

    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    student_id: Mapped[str] = _student_id()
    created_at: Mapped[datetime] = _at(now=True)
    reset_at: Mapped[datetime | None] = _at(required=False)


class PenPalSent(Base):
    """A request as its sender sees it. Only what the sender does, a pairing
    of the two and expiry change it, so a refusal or a block never shows."""

    __tablename__ = "pen_pal_sent"
    __table_args__ = (
        CheckConstraint(among("via", REQUEST_VIAS), name="chk_pen_pal_sent_via"),
        Index("idx_pen_pal_sent_target", "target"),
        Index("idx_pen_pal_sent_expires_at", "expires_at"),
    )

    sender: Mapped[str] = _student_id(primary_key=True)
    target: Mapped[str] = _student_id(primary_key=True)
    via: Mapped[str] = mapped_column(String(16), nullable=False)
    # Null for a request by student ID, whose sender is not told whether the ID has an account.
    target_name: Mapped[str | None] = _name()
    sent_at: Mapped[datetime] = _at()
    expires_at: Mapped[datetime] = _at()


class PenPalReceived(Base):
    """A request as its target sees it, one by link only. Its `id` is new at
    each arrival, so an accept never reaches a later request."""

    __tablename__ = "pen_pal_received"
    __table_args__ = (
        UniqueConstraint("target", "sender", name="uq_pen_pal_received_pair"),
        Index("idx_pen_pal_received_sender", "sender"),
        Index("idx_pen_pal_received_expires_at", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=func.gen_random_uuid()
    )
    target: Mapped[str] = _student_id()
    sender: Mapped[str] = _student_id()
    sender_name: Mapped[str | None] = _name()
    received_at: Mapped[datetime] = _at()
    expires_at: Mapped[datetime] = _at()
    withdrawn: Mapped[bool] = _switch(False)


class PenPalBlock(Base):
    """`blocker` takes nothing from `blocked`, who is never told."""

    __tablename__ = "pen_pal_blocks"
    __table_args__ = (Index("idx_pen_pal_blocks_blocked", "blocked"),)

    blocker: Mapped[str] = _student_id(primary_key=True)
    blocked: Mapped[str] = _student_id(primary_key=True)
    blocked_name: Mapped[str | None] = _name()
    created_at: Mapped[datetime] = _at(now=True)


class PenPalRequestPush(Base):
    """A request that pushed to its target within the last day, for the limits."""

    __tablename__ = "pen_pal_request_pushes"
    __table_args__ = (Index("idx_pen_pal_request_pushes_target_at", "target", "at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    target: Mapped[str] = _student_id()
    sender: Mapped[str] = _student_id()
    at: Mapped[datetime] = _at()


class PenPalReport(Base):
    """What one student reported of another, for the operators."""

    __tablename__ = "pen_pal_reports"
    __table_args__ = (
        CheckConstraint(among("reason", REPORT_REASONS), name="chk_pen_pal_reports_reason"),
        CheckConstraint(among("outcome", REPORT_OUTCOMES), name="chk_pen_pal_reports_outcome"),
        Index("idx_pen_pal_reports_created_at", "created_at"),
        Index("idx_pen_pal_reports_reporter", "reporter", "created_at"),
        Index("idx_pen_pal_reports_reported", "reported"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    reporter: Mapped[str] = _student_id()
    reporter_name: Mapped[str | None] = _name()
    reported: Mapped[str] = _student_id()
    reported_name: Mapped[str | None] = _name()
    reason: Mapped[str] = mapped_column(String(16), nullable=False)
    details: Mapped[str] = mapped_column(String(500), nullable=False, default="", server_default="")
    created_at: Mapped[datetime] = _at(now=True)
    handled_at: Mapped[datetime | None] = _at(required=False)
    handled_by: Mapped[str | None] = mapped_column(String(128))
    outcome: Mapped[str | None] = mapped_column(String(16))


class PenPalSuspension(Base):
    """An operator's stop on a student's new pen pals, until one lifts it."""

    __tablename__ = "pen_pal_suspensions"
    __table_args__ = (
        Index("uq_pen_pal_suspensions_open", "student_id", unique=True, postgresql_where=text("lifted_at IS NULL")),
        Index("idx_pen_pal_suspensions_student_id", "student_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    student_id: Mapped[str] = _student_id()
    since: Mapped[datetime] = _at(now=True)
    by: Mapped[str] = mapped_column(String(128), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False, default="", server_default="")
    lifted_at: Mapped[datetime | None] = _at(required=False)
    lifted_by: Mapped[str | None] = mapped_column(String(128))
    account_deleted_at: Mapped[datetime | None] = _at(required=False)


# However a pairing's row goes (a student's ending, an account's deletion, an
# operator, a restore's replay), this takes its entry and its place in `order`
# out of both students' `pen_pals` and `pen_pals_page` documents and queues the
# line for the log.
PAIRING_ENDED_SQL = """
CREATE OR REPLACE FUNCTION pen_pal_pairing_ended() RETURNS trigger
LANGUAGE plpgsql SET search_path = public AS $$
DECLARE
    student uuid;
    listing text;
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
        FOREACH listing IN ARRAY ARRAY['pen_pals', 'pen_pals_page'] LOOP
            SELECT id, document, revision INTO stored FROM user_settings_documents
            WHERE user_id = student AND namespace = listing AND deleted_at IS NULL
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
            VALUES (student, 'settings_document', listing, 'upsert',
                    jsonb_build_object('revision', stored.revision + 1))
            RETURNING revision INTO change;
            UPDATE user_sync_state SET current_revision = change, updated_at = now() WHERE user_id = student;
        END LOOP;
    END LOOP;
    RETURN OLD;
END $$
"""
PAIRING_ENDED_TRIGGER_SQL = (
    "DROP TRIGGER IF EXISTS trg_pen_pal_pairing_ended ON pen_pal_pairings",
    "CREATE TRIGGER trg_pen_pal_pairing_ended AFTER DELETE ON pen_pal_pairings"
    " FOR EACH ROW EXECUTE FUNCTION pen_pal_pairing_ended()",
)

# Every write that names two students takes both their locks before any row, in
# the order of the keys, whether or not either ID has an account. The key is
# "TDPS"; the two-int4 form cannot collide with the one-bigint locks used elsewhere.
STUDENT_LOCK_SQL = """
CREATE OR REPLACE FUNCTION pen_pal_lock(VARIADIC students text[]) RETURNS void
LANGUAGE plpgsql SET search_path = public AS $$
DECLARE
    student int;
BEGIN
    FOR student IN SELECT DISTINCT hashtext(upper(id)) FROM unnest(students) AS id WHERE id IS NOT NULL ORDER BY 1 LOOP
        PERFORM pg_advisory_xact_lock(1413763155, student);
    END LOOP;
END $$
"""

# However an account goes (the portal, or the backend's replay of its log),
# this takes what the student ID held with it. A request by student ID to it
# stays until it expires, as one to an ID that never had an account does.
ACCOUNT_DELETED_SQL = """
CREATE OR REPLACE FUNCTION pen_pal_account_deleted() RETURNS trigger
LANGUAGE plpgsql SET search_path = public AS $$
DECLARE
    gone text := upper(OLD.student_id);
BEGIN
    DELETE FROM pen_pal_links WHERE student_id = gone;
    DELETE FROM pen_pal_sent WHERE sender = gone OR (target = gone AND via = 'link');
    DELETE FROM pen_pal_received WHERE target = gone;
    UPDATE pen_pal_received SET withdrawn = true WHERE sender = gone AND NOT withdrawn;
    DELETE FROM pen_pal_blocks WHERE blocker = gone;
    DELETE FROM pen_pal_request_pushes WHERE target = gone;
    UPDATE pen_pal_suspensions SET account_deleted_at = now() WHERE student_id = gone;
    RETURN OLD;
END $$
"""
ACCOUNT_DELETED_TRIGGER_SQL = (
    "DROP TRIGGER IF EXISTS trg_pen_pal_account_deleted ON users",
    "CREATE TRIGGER trg_pen_pal_account_deleted AFTER DELETE ON users"
    " FOR EACH ROW WHEN (OLD.student_id IS NOT NULL) EXECUTE FUNCTION pen_pal_account_deleted()",
)

for _function in (PAIRING_ENDED_SQL, STUDENT_LOCK_SQL, ACCOUNT_DELETED_SQL):
    event.listen(Base.metadata, "after_create", DDL(_function))
for _statement in (*PAIRING_ENDED_TRIGGER_SQL, *ACCOUNT_DELETED_TRIGGER_SQL):
    event.listen(Base.metadata, "after_create", DDL(_statement))
