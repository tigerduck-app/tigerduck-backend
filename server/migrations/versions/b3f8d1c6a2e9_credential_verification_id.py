"""credential_verification_id

Revision ID: b3f8d1c6a2e9
Revises: 15281b3a4f51
Create Date: 2026-12-23 00:30:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'b3f8d1c6a2e9'
down_revision: str | Sequence[str] | None = '15281b3a4f51'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """The volatile default gives each stored credential a value of its own."""
    op.execute(
        "ALTER TABLE external_account_credentials"
        " ADD COLUMN IF NOT EXISTS verification_id uuid NOT NULL DEFAULT gen_random_uuid()"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE external_account_credentials DROP COLUMN IF EXISTS verification_id")
