"""crash reports

The crash reports the apps upload, which the portal's Recent crashes page
and the Student and Device timelines read (docs/portal/MOCK-SPEC.md 4, item
7). A report goes with the account it names.

Revision ID: c7d2e9a4f1b3
Revises: b5e2d7c4a1f8
Create Date: 2026-12-01 20:00:00.000000

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'c7d2e9a4f1b3'
down_revision: Union[str, Sequence[str], None] = 'b5e2d7c4a1f8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Every statement may run again after a rollback that kept the schema.
def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS crash_reports (
            id BIGSERIAL PRIMARY KEY,
            client_device_id VARCHAR(128) NOT NULL,
            client_report_id VARCHAR(64) NOT NULL,
            user_id UUID REFERENCES users (id) ON DELETE CASCADE,
            device_id UUID REFERENCES user_devices (id) ON DELETE SET NULL,
            platform VARCHAR(16) NOT NULL,
            app_version VARCHAR(32) NOT NULL,
            app_build VARCHAR(32),
            os_version VARCHAR(32) NOT NULL,
            model VARCHAR(64) NOT NULL,
            source VARCHAR(16) NOT NULL,
            exception_type VARCHAR(128) NOT NULL,
            top_frame VARCHAR(400) NOT NULL,
            signature VARCHAR(64) NOT NULL,
            frames JSONB NOT NULL,
            symbolicated BOOLEAN NOT NULL DEFAULT false,
            occurred_at TIMESTAMP WITH TIME ZONE NOT NULL,
            received_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            CONSTRAINT uq_crash_reports_report UNIQUE (client_device_id, client_report_id),
            CONSTRAINT chk_crash_reports_source
                CHECK (source IN ('metrickit', 'exit_info', 'uncaught_handler')),
            CONSTRAINT chk_crash_reports_platform
                CHECK (platform IN ('ios', 'ipados', 'macos', 'android'))
        )
        """
    )
    # The list and the purge, a student's reports, one cause's count, the
    # rows a deleted device's foreign key finds, and the signed-out daily cap.
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_crash_reports_occurred ON crash_reports (occurred_at DESC)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_crash_reports_user"
        " ON crash_reports (user_id, occurred_at DESC)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_crash_reports_signature"
        " ON crash_reports (signature, occurred_at)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_crash_reports_device_id ON crash_reports (device_id)"
        " WHERE device_id IS NOT NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_crash_reports_unnamed ON crash_reports (received_at)"
        " WHERE device_id IS NULL"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS crash_reports")
