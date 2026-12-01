"""student interventions

An operator's change to a student from the portal's Student page: the
override of a device's sync switch that holds until the app changes or
reports that switch, and one row per intervention with its reason and its
before and after values, deleted with the account. The audit row keeps
only the reason code (docs/portal/MOCK-SPEC.md 2.7 and 4, item 5).

Revision ID: 8d4f1b6e2a90
Revises: 2c1b9aad09e0
Create Date: 2026-12-01 18:00:00.000000

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = '8d4f1b6e2a90'
down_revision: Union[str, Sequence[str], None] = '2c1b9aad09e0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Every statement may run again after a rollback that kept the schema.
def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS admin_sync_overrides (
            id BIGSERIAL PRIMARY KEY,
            user_id UUID NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            device_id UUID NOT NULL REFERENCES user_devices (id) ON DELETE CASCADE,
            switch VARCHAR(32) NOT NULL,
            value BOOLEAN NOT NULL,
            app_value_before BOOLEAN NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            created_by TEXT NOT NULL,
            released_at TIMESTAMP WITH TIME ZONE,
            released_by VARCHAR(16),
            CONSTRAINT chk_admin_sync_overrides_switch CHECK (
                switch IN ('cloud_sync', 'server_push', 'bulletin_push')
            ),
            CONSTRAINT chk_admin_sync_overrides_released_by CHECK (
                released_by IN ('app_change', 'app_report', 'undo', 'replaced', 'signed_out')
            ),
            CONSTRAINT chk_admin_sync_overrides_released CHECK (
                (released_at IS NULL) = (released_by IS NULL)
            )
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_admin_sync_overrides_held"
        " ON admin_sync_overrides (device_id, switch) WHERE released_at IS NULL"
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS student_interventions (
            id BIGSERIAL PRIMARY KEY,
            user_id UUID NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            device_id UUID REFERENCES user_devices (id) ON DELETE SET NULL,
            override_id BIGINT REFERENCES admin_sync_overrides (id) ON DELETE SET NULL,
            action VARCHAR(32) NOT NULL,
            reason_code VARCHAR(32) NOT NULL,
            reason TEXT NOT NULL,
            before JSONB NOT NULL DEFAULT '{}'::jsonb,
            after JSONB NOT NULL DEFAULT '{}'::jsonb,
            actor TEXT NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            undone_by BIGINT REFERENCES student_interventions (id) ON DELETE SET NULL,
            request_id UUID,
            CONSTRAINT chk_student_interventions_reason_code CHECK (reason_code IN (
                'student_request', 'support_case', 'bug_investigation', 'data_repair', 'test'
            ))
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_student_interventions_user"
        " ON student_interventions (user_id, created_at DESC, id DESC)"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_student_interventions_request"
        " ON student_interventions (request_id)"
    )
    # Each foreign key's rows, found when the row it refers to is deleted.
    for table, column in (
        ("admin_sync_overrides", "user_id"),
        ("admin_sync_overrides", "device_id"),
        ("student_interventions", "device_id"),
        ("student_interventions", "override_id"),
        ("student_interventions", "undone_by"),
    ):
        op.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{table}_{column} ON {table} ({column})"
            f" WHERE {column} IS NOT NULL"
        )
    op.execute("ALTER TABLE admin_audit_log ADD COLUMN IF NOT EXISTS reason_code VARCHAR(32)")


def downgrade() -> None:
    op.execute("ALTER TABLE admin_audit_log DROP COLUMN IF EXISTS reason_code")
    op.execute("DROP TABLE IF EXISTS student_interventions")
    op.execute("DROP TABLE IF EXISTS admin_sync_overrides")
