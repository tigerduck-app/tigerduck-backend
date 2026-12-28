"""user_departments: the departments a student is in, double majors in and
minors in

Revision ID: a6d2f8b4c1e7
Revises: c3a7e5d1f9b2
Create Date: 2026-12-29 04:00:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'a6d2f8b4c1e7'
down_revision: str | Sequence[str] | None = 'c3a7e5d1f9b2'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# The table may exist already after a rollback that kept the schema.
def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS user_departments (
            user_id UUID NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            kind VARCHAR(16) NOT NULL,
            name VARCHAR(64) NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, kind, name),
            CONSTRAINT chk_user_departments_kind CHECK (kind IN ('major', 'double_major', 'minor'))
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS user_departments")
