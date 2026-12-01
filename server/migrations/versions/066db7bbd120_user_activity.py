"""user_activity_5m: the accounts with a signed-in request in each 5-minute
bucket, per app family, kept a year; active_users_daily: the distinct
accounts of each Taipei day, kept for good

Revision ID: 066db7bbd120
Revises: 985325bf4826
Create Date: 2026-12-01 10:00:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '066db7bbd120'
down_revision: str | Sequence[str] | None = '985325bf4826'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS user_activity_5m (
            bucket timestamptz NOT NULL,
            family varchar(16) NOT NULL,
            user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            PRIMARY KEY (bucket, family, user_id)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_user_activity_5m_user_id"
        " ON user_activity_5m (user_id) WHERE user_id IS NOT NULL"
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS active_users_daily (
            day date NOT NULL,
            family varchar(16) NOT NULL,
            users integer NOT NULL,
            PRIMARY KEY (day, family)
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS active_users_daily")
    op.execute("DROP TABLE IF EXISTS user_activity_5m")
