"""review inbox

Review items gain a version for batch approvals, a rejection's reason code,
note and hand handling, and what a re-extraction over a hand-edited or
deleted change waits on; every decision on an item and a course change's
values before each edit or delete are appended to their own tables
(docs/portal/MOCK-SPEC.md 2.6 and 4, item 3).

Revision ID: c7e5a1f3d9b2
Revises: b41d7e2c9a53
Create Date: 2026-12-01 13:00:00.000000

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'c7e5a1f3d9b2'
down_revision: Union[str, Sequence[str], None] = 'b41d7e2c9a53'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ITEMS = 'course_announcement_items'

_VERSION_FUNCTION = """
CREATE OR REPLACE FUNCTION course_announcement_item_version() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.version := OLD.version + 1;
    RETURN NEW;
END
$$
"""
_VERSION_TRIGGER = """
CREATE OR REPLACE TRIGGER trg_course_announcement_item_version
BEFORE UPDATE ON course_announcement_items
FOR EACH ROW WHEN (
    (OLD.state, OLD.payload, OLD.checks, OLD.passes_checks, OLD.course_change_id,
     OLD.reextracted_payload, OLD.deleted_change_id)
    IS DISTINCT FROM
    (NEW.state, NEW.payload, NEW.checks, NEW.passes_checks, NEW.course_change_id,
     NEW.reextracted_payload, NEW.deleted_change_id)
)
EXECUTE FUNCTION course_announcement_item_version()
"""

_COLUMNS = (
    ("reason_code", "varchar(16)"),
    ("note", "text"),
    ("handled_manually", "boolean"),
    ("version", "integer NOT NULL DEFAULT 1"),
    ("edited_by", "text"),
    ("edited_at", "timestamp with time zone"),
    ("reextracted_payload", "jsonb"),
    ("deleted_change_id", "integer"),
)


# Every statement may run again after a rollback that kept the schema.
def upgrade() -> None:
    op.execute(
        f"ALTER TABLE {_ITEMS} "
        + ", ".join(f"ADD COLUMN IF NOT EXISTS {name} {kind}" for name, kind in _COLUMNS)
    )
    op.execute(
        f"UPDATE {_ITEMS} SET reason_code = 'other', note = reason"
        " WHERE state = 'rejected' AND reason IS NOT NULL AND reason_code IS NULL"
    )
    # An edit before this revision may have come from an approval too; taking
    # each for a hand edit asks before a re-extraction overwrites it.
    op.execute(
        f"UPDATE {_ITEMS} SET edited_by = decided_by, edited_at = decided_at"
        " WHERE state = 'edited' AND decided_by IS NOT NULL AND edited_by IS NULL"
    )
    # A replacement already waiting over such a change waits on the choice, as
    # one a re-extraction stores from now on does.
    op.execute(
        f"UPDATE {_ITEMS} AS i SET reextracted_payload = i.payload,"
        " edited_by = e.edited_by, edited_at = e.edited_at"
        f" FROM {_ITEMS} AS e"
        " WHERE i.state = 'pending' AND i.action = 'replace' AND i.reextracted_payload IS NULL"
        " AND e.course_change_id = i.course_change_id AND e.state = 'edited'"
        " AND e.edited_by IS NOT NULL"
    )
    op.execute(_VERSION_FUNCTION)
    op.execute(_VERSION_TRIGGER)
    op.execute(
        f"""
        CREATE TABLE IF NOT EXISTS course_announcement_item_decisions (
            id BIGSERIAL PRIMARY KEY,
            item_id BIGINT NOT NULL REFERENCES {_ITEMS} (id) ON DELETE CASCADE,
            decided_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            decided_by TEXT NOT NULL,
            action VARCHAR(16) NOT NULL,
            payload JSONB,
            reason_code VARCHAR(16),
            note TEXT,
            handled_manually BOOLEAN,
            CONSTRAINT chk_course_announcement_item_decision_action CHECK (
                action IN ('approved', 'approved_batch', 'rejected', 'edited', 'deleted',
                           'reextracted', 'kept_edited', 'took_reextracted', 'recreated',
                           'kept_deleted')
            )
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_course_announcement_item_decisions_item"
        " ON course_announcement_item_decisions (item_id, id)"
    )
    # The approvals and rejections made before, which the Overview counts.
    op.execute(
        "INSERT INTO course_announcement_item_decisions"
        " (item_id, decided_at, decided_by, action, payload, reason_code, note, handled_manually)"
        " SELECT i.id, i.decided_at, i.decided_by, i.state,"
        " CASE WHEN i.state = 'approved' THEN i.payload END,"
        " i.reason_code, i.note, i.handled_manually"
        f" FROM {_ITEMS} AS i"
        " WHERE i.state IN ('approved', 'rejected')"
        " AND i.decided_by IS NOT NULL AND i.decided_at IS NOT NULL"
        " AND NOT EXISTS (SELECT 1 FROM course_announcement_item_decisions AS d"
        " WHERE d.item_id = i.id)"
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS course_change_history (
            id BIGSERIAL PRIMARY KEY,
            change_id INTEGER NOT NULL,
            term_code VARCHAR(8) NOT NULL,
            changed_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            changed_by TEXT NOT NULL,
            action VARCHAR(8) NOT NULL,
            before JSONB NOT NULL,
            CONSTRAINT chk_course_change_history_action CHECK (action IN ('edited', 'deleted'))
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_course_change_history_change"
        " ON course_change_history (change_id, id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_course_change_history_term"
        " ON course_change_history (term_code)"
    )
    # On a run after a rollback, a change no item wrote was edited by hand
    # when its history holds an edit; a replacement 4.8.1 queued over it waits
    # on the choice too.
    op.execute(
        f"UPDATE {_ITEMS} AS i SET reextracted_payload = i.payload,"
        " edited_by = h.changed_by, edited_at = h.changed_at"
        " FROM (SELECT DISTINCT ON (change_id) change_id, changed_by, changed_at"
        " FROM course_change_history WHERE action = 'edited'"
        " ORDER BY change_id, id DESC) AS h"
        " WHERE i.state = 'pending' AND i.action = 'replace' AND i.reextracted_payload IS NULL"
        " AND h.change_id = i.course_change_id AND NOT EXISTS ("
        f" SELECT 1 FROM {_ITEMS} AS w WHERE w.course_change_id = i.course_change_id"
        " AND w.state IN ('applied', 'approved', 'edited'))"
    )


def downgrade() -> None:
    # A rejection made since keeps its note, or its code, where the old pages read it.
    op.execute(
        f"UPDATE {_ITEMS} SET reason = COALESCE(note, reason_code)"
        " WHERE state = 'rejected' AND reason IS NULL"
    )
    op.execute("DROP TABLE IF EXISTS course_change_history")
    op.execute("DROP TABLE IF EXISTS course_announcement_item_decisions")
    op.execute(f"DROP TRIGGER IF EXISTS trg_course_announcement_item_version ON {_ITEMS}")
    op.execute("DROP FUNCTION IF EXISTS course_announcement_item_version()")
    op.execute(
        f"ALTER TABLE {_ITEMS} "
        + ", ".join(f"DROP COLUMN IF EXISTS {name}" for name, _ in _COLUMNS)
    )
