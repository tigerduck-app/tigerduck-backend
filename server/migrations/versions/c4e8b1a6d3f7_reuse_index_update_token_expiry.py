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


# The push days saved so far count a job that found no token as failed
# (server/trends.py). The jobs still stored say how many of a day's failures
# were skipped; a day already holding that many is left, so a second run
# moves nothing, and a day whose jobs are gone keeps its totals.
_MOVE_NO_TOKEN_DAYS = """
WITH skipped AS (
    SELECT (j.updated_at AT TIME ZONE 'Asia/Taipei')::date AS day, count(*) AS n
    FROM push_jobs j
    WHERE j.status = 'failed' AND j.last_error IN ('all_tokens_skipped', 'no_active_tokens')
      AND NOT EXISTS (SELECT 1 FROM push_deliveries pd
                      WHERE pd.push_job_id = j.id AND pd.status IN ('sent', 'failed'))
    GROUP BY 1
), moved AS (
    SELECT s.day, s.n - coalesce(t.value, 0) AS n
    FROM skipped s
    LEFT JOIN daily_trends t ON t.metric = 'push' AND t.key = 'skipped' AND t.day = s.day
    WHERE s.day <= (SELECT day FROM daily_trends WHERE metric = 'counted' AND key = 'push')
      AND s.n > coalesce(t.value, 0)
), fewer AS (
    UPDATE daily_trends t SET value = greatest(t.value - m.n, 0) FROM moved m
    WHERE t.metric = 'push' AND t.key = 'failed' AND t.day = m.day
)
INSERT INTO daily_trends (metric, day, key, value)
SELECT 'push', day, 'skipped', n FROM moved
ON CONFLICT (metric, day, key) DO UPDATE SET value = daily_trends.value + excluded.value
"""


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
    op.execute(_MOVE_NO_TOKEN_DAYS)
    op.execute(
        "UPDATE device_push_tokens SET expires_at = now() + interval '8 days'"
        " WHERE token_kind = 'live_activity_update' AND expires_at IS NULL"
    )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_INDEX}")
