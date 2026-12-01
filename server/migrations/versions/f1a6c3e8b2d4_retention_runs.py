"""retention runs

What each nightly purge deleted, for the portal's Backup page
(docs/portal/MOCK-SPEC.md 4, item 9).

Revision ID: f1a6c3e8b2d4
Revises: e4b8c1d6a9f2
Create Date: 2026-12-01 21:00:00.000000

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'f1a6c3e8b2d4'
down_revision: Union[str, Sequence[str], None] = 'e4b8c1d6a9f2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Every statement may run again after a rollback that kept the schema.
def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS retention_runs (
            id BIGSERIAL PRIMARY KEY,
            rule_key TEXT NOT NULL,
            ran_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            deleted INTEGER NOT NULL,
            keep_days INTEGER
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_retention_runs_rule ON retention_runs (rule_key, ran_at DESC)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS retention_runs")
