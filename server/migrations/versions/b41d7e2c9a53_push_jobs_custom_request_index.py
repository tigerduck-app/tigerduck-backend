"""push_jobs custom request index

Indexes custom push jobs by the request id in their dedupe key, for the
portal's recent sends, which count each send's jobs by outcome.

Revision ID: b41d7e2c9a53
Revises: 066db7bbd120
Create Date: 2026-12-01 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b41d7e2c9a53'
down_revision: Union[str, Sequence[str], None] = '066db7bbd120'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        'idx_push_jobs_custom_request',
        'push_jobs',
        [sa.text("split_part(dedupe_key, ':', 2)")],
        unique=False,
        postgresql_where=sa.text("channel = 'custom'"),
    )


def downgrade() -> None:
    op.drop_index('idx_push_jobs_custom_request', table_name='push_jobs')
