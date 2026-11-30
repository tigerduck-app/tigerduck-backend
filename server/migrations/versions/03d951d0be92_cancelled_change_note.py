"""cancelled_change_note: a cancelled course change may carry a note, as an
online one may

Revision ID: 03d951d0be92
Revises: c4e1a7b9d2f6
Create Date: 2026-11-30 12:00:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '03d951d0be92'
down_revision: str | Sequence[str] | None = 'c4e1a7b9d2f6'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NOTE = (
    "(kind IN ('cancelled', 'assessment', 'online', 'note') OR note_zh IS NULL)"
    " AND (kind NOT IN ('assessment', 'note') OR note_zh IS NOT NULL)"
    " AND (kind <> 'assessment' OR note_en IS NOT NULL)"
    " AND (note_en IS NULL OR note_zh IS NOT NULL)"
    " AND btrim(note_zh) <> '' AND btrim(note_en) <> ''"
)
_OLD_NOTE = (
    "(kind IN ('assessment', 'online', 'note') OR note_zh IS NULL)"
    " AND (kind NOT IN ('assessment', 'note') OR note_zh IS NOT NULL)"
    " AND (kind <> 'assessment' OR note_en IS NOT NULL)"
    " AND (note_en IS NULL OR note_zh IS NOT NULL)"
    " AND btrim(note_zh) <> '' AND btrim(note_en) <> ''"
)


def _note(rule: str) -> None:
    op.execute(
        "ALTER TABLE course_changes"
        " DROP CONSTRAINT IF EXISTS chk_course_change_note,"
        f" ADD CONSTRAINT chk_course_change_note CHECK ({rule})"
    )


def upgrade() -> None:
    """The note constraint server/academic_calendar/models.py declares. A
    second run changes nothing."""
    _note(_NOTE)


def downgrade() -> None:
    """A cancelled change loses its note, which the apps do not show, so the
    old constraint holds."""
    op.execute(
        "UPDATE course_changes SET note_zh = NULL, note_en = NULL, updated_at = now()"
        " WHERE kind = 'cancelled' AND note_zh IS NOT NULL"
    )
    _note(_OLD_NOTE)
