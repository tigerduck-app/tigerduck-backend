"""school_calendars: the events of the school's published calendar

Revision ID: d4b8e6f2a1c9
Revises: a6d2f8b4c1e7
Create Date: 2026-12-29 07:00:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'd4b8e6f2a1c9'
down_revision: str | Sequence[str] | None = 'a6d2f8b4c1e7'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# The table may exist already after a rollback that kept the schema.
def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS school_calendars (
            academic_year SMALLINT PRIMARY KEY,
            events        JSONB NOT NULL,
            updated_at    TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS school_calendars")
