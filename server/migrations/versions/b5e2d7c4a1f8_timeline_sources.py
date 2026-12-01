"""timeline sources

What the portal's Student and Device timelines read besides the tables the
server keeps anyway: refused sign-ins and refreshes, each provider attempt
of a push, the switches an app changed, the sync results an app reports,
and the notification permission it last reported (docs/portal/MOCK-SPEC.md
4, item 6). Each table goes with the account.

Revision ID: b5e2d7c4a1f8
Revises: 8d4f1b6e2a90
Create Date: 2026-12-01 19:00:00.000000

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'b5e2d7c4a1f8'
down_revision: Union[str, Sequence[str], None] = '8d4f1b6e2a90'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_USER = "user_id UUID NOT NULL REFERENCES users (id) ON DELETE CASCADE"
_AT = "at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()"
_TABLES = {
    "auth_attempts": f"""
        id BIGSERIAL PRIMARY KEY,
        {_USER},
        device_id UUID REFERENCES user_devices (id) ON DELETE SET NULL,
        stage VARCHAR(16) NOT NULL,
        code VARCHAR(64) NOT NULL,
        {_AT},
        CONSTRAINT chk_auth_attempts_stage CHECK (stage IN ('login', 'refresh', 'credentials'))
    """,
    "push_attempts": f"""
        id BIGSERIAL PRIMARY KEY,
        push_job_id BIGINT NOT NULL REFERENCES push_jobs (id) ON DELETE CASCADE,
        {_USER},
        device_id UUID REFERENCES user_devices (id) ON DELETE SET NULL,
        provider VARCHAR(16) NOT NULL,
        attempt INTEGER NOT NULL,
        result VARCHAR(16) NOT NULL,
        code VARCHAR(64),
        {_AT},
        CONSTRAINT chk_push_attempts_result CHECK (result IN ('accepted', 'rejected'))
    """,
    "device_switch_changes": f"""
        id BIGSERIAL PRIMARY KEY,
        {_USER},
        device_id UUID NOT NULL REFERENCES user_devices (id) ON DELETE CASCADE,
        switch VARCHAR(32) NOT NULL,
        value BOOLEAN NOT NULL,
        {_AT}
    """,
    "device_sync_applies": f"""
        id BIGSERIAL PRIMARY KEY,
        {_USER},
        device_id UUID NOT NULL REFERENCES user_devices (id) ON DELETE CASCADE,
        result VARCHAR(16) NOT NULL,
        code VARCHAR(64),
        {_AT},
        CONSTRAINT chk_device_sync_applies_result CHECK (result IN ('applied', 'failed'))
    """,
}
# Each foreign key's rows, found when the row it refers to is deleted.
_FOREIGN_KEYS = (
    ("auth_attempts", "device_id"),
    ("push_attempts", "push_job_id"),
    ("push_attempts", "device_id"),
    ("device_switch_changes", "device_id"),
    ("device_sync_applies", "device_id"),
)


# Every statement may run again after a rollback that kept the schema.
def upgrade() -> None:
    for table, columns in _TABLES.items():
        op.execute(f"CREATE TABLE IF NOT EXISTS {table} ({columns})")
        # A student's rows newest first, and the retention purge's.
        op.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_user ON {table} (user_id, at DESC)")
        op.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_at ON {table} (at)")
    for table, column in _FOREIGN_KEYS:
        op.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{table}_{column} ON {table} ({column})"
            f" WHERE {column} IS NOT NULL"
        )
    op.execute(
        "ALTER TABLE user_devices"
        " ADD COLUMN IF NOT EXISTS notification_permission VARCHAR(16),"
        " ADD COLUMN IF NOT EXISTS notification_permission_at TIMESTAMP WITH TIME ZONE"
    )
    op.execute(
        "ALTER TABLE user_devices DROP CONSTRAINT IF EXISTS chk_user_devices_notification_permission"
    )
    op.execute(
        "ALTER TABLE user_devices ADD CONSTRAINT chk_user_devices_notification_permission"
        " CHECK (notification_permission IN ('allowed', 'denied', 'provisional'))"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE user_devices DROP CONSTRAINT IF EXISTS chk_user_devices_notification_permission"
    )
    op.execute(
        "ALTER TABLE user_devices"
        " DROP COLUMN IF EXISTS notification_permission_at,"
        " DROP COLUMN IF EXISTS notification_permission"
    )
    for table in reversed(list(_TABLES)):
        op.execute(f"DROP TABLE IF EXISTS {table}")
