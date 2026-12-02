"""cancel_class_reminders: the class reminder push is retired, so the ones
still queued are cancelled

Revision ID: 5c1e8a2f7d3b
Revises: a3d8f2c6e1b7
Create Date: 2026-12-02 23:00:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '5c1e8a2f7d3b'
down_revision: str | Sequence[str] | None = 'a3d8f2c6e1b7'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_REASON = "class_reminders_retired"


def upgrade() -> None:
    """A queued class reminder ends as the pipeline cancels a job, its pending
    deliveries skipped; one held by a stopped worker too, as recovery would
    retry it. A second run changes nothing. Jobs are locked before their
    deliveries, in the pipeline's order."""
    op.execute(
        f"UPDATE push_jobs SET status = 'cancelled', last_error = '{_REASON}',"
        " cancelled_at = now(), updated_at = now(), locked_by = NULL, locked_at = NULL"
        " WHERE channel = 'course' AND status IN ('pending', 'processing')"
    )
    op.execute(
        "UPDATE push_deliveries SET status = 'skipped',"
        f" failure_code = '{_REASON}', updated_at = now()"
        " WHERE status = 'pending'"
        " AND push_job_id IN (SELECT id FROM push_jobs WHERE channel = 'course')"
    )


def downgrade() -> None:
    """Restores nothing."""
