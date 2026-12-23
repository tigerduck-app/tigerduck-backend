"""drop the columns and the table nothing uses since 4.15.0, and the indexes no
query reads; the assignment's course gets an index its foreign key can use

Revision ID: a4f7c2d9e6b3
Revises: b3f8d1c6a2e9
Create Date: 2026-12-23 05:30:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'a4f7c2d9e6b3'
down_revision: str | Sequence[str] | None = 'b3f8d1c6a2e9'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = {
    "user_courses": "raw_payload jsonb",
    "user_assignments": "raw_payload jsonb",
    "external_account_credentials": "last_used_at timestamptz",
}
_UNREAD_INDEXES = {
    "idx_sync_jobs_due": "sync_jobs (status, run_after, priority) WHERE status = 'pending'",
    "idx_user_assignments_due": "user_assignments (user_id, due_at)"
    " WHERE deleted_at IS NULL AND provider_is_submitted = false",
    "idx_user_assignments_course": "user_assignments (user_course_id) WHERE deleted_at IS NULL",
    "idx_user_settings_user_updated": "user_settings_documents (user_id, updated_at)"
    " WHERE deleted_at IS NULL",
}


def upgrade() -> None:
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_user_assignments_user_course_id"
        " ON user_assignments (user_course_id) WHERE user_course_id IS NOT NULL"
    )
    for name in _UNREAD_INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {name}")
    for table, column in _COLUMNS.items():
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS {column.split()[0]}")
    op.execute("DROP TABLE IF EXISTS custom_push_dispatches")


def downgrade() -> None:
    """The columns and the table come back empty."""
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS custom_push_dispatches (
            id              bigserial PRIMARY KEY,
            request_id      varchar(32) NOT NULL,
            device_id       varchar(128) NOT NULL
                            REFERENCES device_registrations (device_id) ON DELETE CASCADE,
            title           varchar(500) NOT NULL,
            body            text NOT NULL,
            force_ring      boolean NOT NULL,
            notification_id varchar(64) NOT NULL,
            target_classes  varchar(64) NOT NULL DEFAULT '',
            status          varchar(16) NOT NULL,
            attempts        bigint NOT NULL,
            last_error      text,
            created_at      timestamptz NOT NULL DEFAULT now(),
            updated_at      timestamptz NOT NULL DEFAULT now(),
            sent_at         timestamptz
        )
        """
    )
    for name, definition in {
        "ix_custom_push_dispatches_request_id": "(request_id)",
        "ix_custom_push_dispatches_device_id": "(device_id)",
        "ix_custom_push_pending": "(status) WHERE status = 'pending'",
    }.items():
        op.execute(f"CREATE INDEX IF NOT EXISTS {name} ON custom_push_dispatches {definition}")
    for table, column in _COLUMNS.items():
        op.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column}")
    for name, definition in _UNREAD_INDEXES.items():
        op.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {definition}")
    op.execute("DROP INDEX IF EXISTS idx_user_assignments_user_course_id")
