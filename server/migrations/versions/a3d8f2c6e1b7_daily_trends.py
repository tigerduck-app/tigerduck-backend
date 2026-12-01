"""daily trends

The push, sync and school server counts per day the portal's Push and Sync
pages chart, and the 15-minute school request counts they come from
(docs/portal/MOCK-SPEC.md 2.3; R11, R12, R24).

Revision ID: a3d8f2c6e1b7
Revises: f1a6c3e8b2d4
Create Date: 2026-12-01 22:00:00.000000

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'a3d8f2c6e1b7'
down_revision: Union[str, Sequence[str], None] = 'f1a6c3e8b2d4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Every statement may run again after a rollback that kept the schema.
def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_trends (
            metric TEXT NOT NULL,
            day DATE NOT NULL,
            key TEXT NOT NULL,
            value DOUBLE PRECISION NOT NULL,
            PRIMARY KEY (metric, day, key)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS school_checks_15m (
            bucket TIMESTAMP WITH TIME ZONE NOT NULL,
            target TEXT NOT NULL,
            ok INTEGER NOT NULL DEFAULT 0,
            failed INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (bucket, target)
        )
        """
    )


def downgrade() -> None:
    for table in ("school_checks_15m", "daily_trends"):
        op.execute(f"DROP TABLE IF EXISTS {table}")
