"""What the backend's own Moodle read last wrote of an assignment

Revision ID: a9d2c7e4b1f8
Revises: e8b3f1a6d2c4
Create Date: 2026-12-09 07:00:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'a9d2c7e4b1f8'
down_revision: str | Sequence[str] | None = 'e8b3f1a6d2c4'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = ("moodle_read_at", "moodle_due_at", "moodle_cutoff_at")


def upgrade() -> None:
    # Existing rows stay unmarked: who wrote their text is not known. Nor is
    # it after a rollback that kept the columns, where the older release went
    # on writing the text and the dates beside them.
    for column in _COLUMNS:
        op.execute(f"ALTER TABLE user_assignments ADD COLUMN IF NOT EXISTS {column} TIMESTAMPTZ")
    op.execute(
        "UPDATE user_assignments SET moodle_read_at = NULL, moodle_due_at = NULL, moodle_cutoff_at = NULL"
        " WHERE moodle_read_at IS NOT NULL"
    )


def downgrade() -> None:
    for column in _COLUMNS:
        op.execute(f"ALTER TABLE user_assignments DROP COLUMN IF EXISTS {column}")
