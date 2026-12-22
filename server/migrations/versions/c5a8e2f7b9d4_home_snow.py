"""home snow

Whether the apps' Home tab snows, one switch the portal sets.

Revision ID: c5a8e2f7b9d4
Revises: f4b9d2a7c1e8
Create Date: 2026-12-21 08:00:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'c5a8e2f7b9d4'
down_revision: str | Sequence[str] | None = 'f4b9d2a7c1e8'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Every statement may run again after a rollback that kept the schema.
def upgrade() -> None:
    op.execute("ALTER TABLE home_settings ADD COLUMN IF NOT EXISTS snow BOOLEAN NOT NULL DEFAULT false")


def downgrade() -> None:
    op.execute("ALTER TABLE home_settings DROP COLUMN IF EXISTS snow")
