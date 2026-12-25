"""user_courses.withdrawn: a course the student withdrew from in the second
round

Revision ID: c3a7e5d1f9b2
Revises: b9d3e7a1c5f2
Create Date: 2026-12-23 12:00:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'c3a7e5d1f9b2'
down_revision: str | Sequence[str] | None = 'b9d3e7a1c5f2'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Existing rows take false: nothing stored says which dropped course was
    withdrawn from, and the next upload marks it. The column is added without
    rewriting the table, and a second run changes nothing."""
    op.execute("ALTER TABLE user_courses ADD COLUMN IF NOT EXISTS withdrawn BOOLEAN NOT NULL DEFAULT false")


def downgrade() -> None:
    op.execute("ALTER TABLE user_courses DROP COLUMN IF EXISTS withdrawn")
