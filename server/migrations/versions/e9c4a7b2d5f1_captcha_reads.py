"""captcha reads

The course evaluation captchas the backend read for each account, which
bound how many it reads in 30 days.

Revision ID: e9c4a7b2d5f1
Revises: d2b7f4a9c6e1
Create Date: 2026-12-16 02:00:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'e9c4a7b2d5f1'
down_revision: str | Sequence[str] | None = 'd2b7f4a9c6e1'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Every statement may run again after a rollback that kept the schema.
def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS captcha_reads (
            id BIGSERIAL PRIMARY KEY,
            user_id UUID NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            read_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_captcha_reads_user ON captcha_reads (user_id, read_at)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS captcha_reads")
