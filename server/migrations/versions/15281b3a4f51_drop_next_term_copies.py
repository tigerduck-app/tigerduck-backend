"""drop_next_term_copies

Revision ID: 15281b3a4f51
Revises: c5a8e2f7b9d4
Create Date: 2026-12-21 17:30:00.000000

"""
from collections.abc import Sequence

from alembic import op

from server.sync.next_term_copies import COPIES_1152_DELETE

# revision identifiers, used by Alembic.
revision: str = '15281b3a4f51'
down_revision: str | Sequence[str] | None = 'c5a8e2f7b9d4'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Data only: replace the 1151 courses the apps filed under 1152 with
    tombstones (see server/sync/next_term_copies.py). Overrides and skipped
    dates cascade."""
    op.execute(COPIES_1152_DELETE)


def downgrade() -> None:
    """Nothing to restore: the rows were copies of the user's 1151 courses."""
