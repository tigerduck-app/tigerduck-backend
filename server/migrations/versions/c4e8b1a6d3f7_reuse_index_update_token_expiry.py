"""auth_sessions gets an index for the count of reused tokens, and the Live
Activity update tokens registered before they took an expiry get one

Revision ID: c4e8b1a6d3f7
Revises: a9d2c7e4b1f8
Create Date: 2026-12-10 03:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'c4e8b1a6d3f7'
down_revision: str | Sequence[str] | None = 'a9d2c7e4b1f8'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "idx_auth_sessions_reuse_detected"


def upgrade() -> None:
    """Built without blocking refreshes; a second run changes nothing."""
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
            " ON auth_sessions (reuse_detected_at)"
            " WHERE reuse_detected_at IS NOT NULL"
        )
    # Nothing invalidated a token when its activity ended. One registered lately
    # may have its end push to come, up to a week ahead
    # (UPDATE_TOKEN_LONGEST_COUNTDOWN, server/routes/live_activities_v3.py).
    # The push days saved so far count a job that found no token as failed.
    # Without the mark of how far they are counted, the next count takes
    # them all from the raw rows again (server/trends.py).
    op.execute("DELETE FROM daily_trends WHERE metric = 'counted' AND key = 'push'")
    op.execute(
        "UPDATE device_push_tokens SET expires_at = now() + interval '8 days'"
        " WHERE token_kind = 'live_activity_update' AND expires_at IS NULL"
    )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_INDEX}")
