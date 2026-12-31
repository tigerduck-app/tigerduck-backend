"""user_devices.platform admits linux

Revision ID: d6f1b8a3e5c4
Revises: d6e1a8c4f2b7
Create Date: 2026-12-26 12:00:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'd6f1b8a3e5c4'
down_revision: str | Sequence[str] | None = 'd6e1a8c4f2b7'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BEFORE = "'ios', 'ipados', 'macos', 'windows', 'watchos', 'wearos', 'android', 'web'"


def _replace_platform_check(platforms: str) -> str:
    return (
        "ALTER TABLE user_devices"
        " DROP CONSTRAINT IF EXISTS chk_device_platform,"
        f" ADD CONSTRAINT chk_device_platform CHECK (platform IN ({platforms}))"
    )


def upgrade() -> None:
    """The new check reads every row once. A second run changes nothing, as
    after a rollback by stamp (MIGRATE.md)."""
    op.execute(_replace_platform_check(_BEFORE + ", 'linux'"))


def downgrade() -> None:
    """Fails and changes nothing while a Linux device remains, a deleted one
    included: MIGRATE.md has the rollback by stamp."""
    op.execute(_replace_platform_check(_BEFORE))
