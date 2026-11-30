"""admin_previews: what an operator was shown before an action that cannot
be taken back

Revision ID: c4e1a7b9d2f6
Revises: fefd80be557b
Create Date: 2026-11-30 12:00:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'c4e1a7b9d2f6'
down_revision: str | Sequence[str] | None = 'fefd80be557b'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """The portal's deregister and custom push run only on a preview stored
    here (`server/admin_audit.py`), before it expires and once; the backend
    prunes it a day after. A second run changes nothing.
    """
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS admin_previews (
            id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            action     text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            expires_at timestamptz NOT NULL,
            subject    jsonb NOT NULL,
            result     jsonb
        )
        """
    )


def downgrade() -> None:
    """The previous release neither reads nor writes it; its rows go too."""
    op.execute("DROP TABLE IF EXISTS admin_previews")
