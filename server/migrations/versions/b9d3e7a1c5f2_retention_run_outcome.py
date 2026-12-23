"""keep how each nightly purge ended beside what it deleted

Revision ID: b9d3e7a1c5f2
Revises: e2b6d4f8a1c7
Create Date: 2026-12-24 03:00:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'b9d3e7a1c5f2'
down_revision: str | Sequence[str] | None = 'e2b6d4f8a1c7'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """A second run changes nothing."""
    op.execute(
        "ALTER TABLE retention_runs ADD COLUMN IF NOT EXISTS outcome text NOT NULL DEFAULT 'done'"
        " CONSTRAINT chk_retention_runs_outcome CHECK (outcome IN ('done', 'partial', 'failed'))"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE retention_runs DROP COLUMN IF EXISTS outcome")
