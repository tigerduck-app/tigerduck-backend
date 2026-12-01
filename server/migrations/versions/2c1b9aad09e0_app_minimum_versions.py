"""app minimum versions

The portal sets the oldest app version each channel (Apple, Play, F-Droid)
still serves, and every change is kept with its reason; a device records
when a sign-in or register last wrote its version, which the portal reads
to tell whether stored versions are current (docs/portal/MOCK-SPEC.md 2.2
and 4, item 2).

Revision ID: 2c1b9aad09e0
Revises: c7e5a1f3d9b2
Create Date: 2026-12-01 17:00:00.000000

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = '2c1b9aad09e0'
down_revision: Union[str, Sequence[str], None] = 'c7e5a1f3d9b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Every statement may run again after a rollback that kept the schema.
def upgrade() -> None:
    op.execute(
        "ALTER TABLE user_devices"
        " ADD COLUMN IF NOT EXISTS version_registered_at TIMESTAMP WITH TIME ZONE"
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS app_min_versions (
            channel VARCHAR(16) PRIMARY KEY,
            min_version VARCHAR(32),
            updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            updated_by TEXT NOT NULL,
            CONSTRAINT chk_app_min_versions_channel
                CHECK (channel IN ('apple', 'play', 'fdroid'))
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS min_version_history (
            id BIGSERIAL PRIMARY KEY,
            channel VARCHAR(16) NOT NULL,
            min_version VARCHAR(32),
            reason TEXT NOT NULL,
            at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            by TEXT NOT NULL
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS min_version_history")
    op.execute("DROP TABLE IF EXISTS app_min_versions")
    op.execute("ALTER TABLE user_devices DROP COLUMN IF EXISTS version_registered_at")
