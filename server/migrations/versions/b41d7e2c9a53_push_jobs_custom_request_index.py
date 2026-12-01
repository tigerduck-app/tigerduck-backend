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


_INDEX = "idx_push_jobs_custom_request"


def upgrade() -> None:
    """Built without blocking the push pipeline's writes; a second run changes nothing."""
    with op.get_context().autocommit_block():
        # A build that failed leaves an invalid index, which IF NOT EXISTS keeps.
        invalid = op.get_bind().scalar(
            sa.text("SELECT NOT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:i)"),
            {"i": _INDEX},
        )
        if invalid:
            op.execute(f"DROP INDEX CONCURRENTLY {_INDEX}")
        op.execute(
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {_INDEX}"
            " ON push_jobs (split_part(dedupe_key, ':', 2))"
            " WHERE channel = 'custom'"
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_INDEX}")
