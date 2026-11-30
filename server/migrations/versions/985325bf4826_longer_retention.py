"""user_devices takes the app build; device_active_days moves to Taipei days
with the app version, build and channel and takes the days of the sessions
still kept; version_reporting_days counts requests by whether they sent the
app version; course_announcements takes the route cleared; the history
tables kept a year and the device keys a retired device's delete reaches get
the indexes their purges and readers need

Revision ID: 985325bf4826
Revises: c4e1a7b9d2f6
Create Date: 2026-11-30 21:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '985325bf4826'
down_revision: str | Sequence[str] | None = 'c4e1a7b9d2f6'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEXES = {
    "idx_push_jobs_finished": "push_jobs (updated_at)"
    " WHERE status IN ('sent', 'partial_failed', 'failed', 'cancelled')",
    "idx_push_jobs_device": "push_jobs (device_id) WHERE device_id IS NOT NULL",
    "idx_push_deliveries_finished": "push_deliveries (updated_at) WHERE status <> 'pending'",
    "idx_push_deliveries_token": "push_deliveries (push_token_id)"
    " WHERE push_token_id IS NOT NULL",
    "idx_push_deliveries_device": "push_deliveries (device_id) WHERE device_id IS NOT NULL",
    "idx_sync_log_entries_ts": "sync_log_entries (ts)",
    "idx_change_log_device": "user_change_log (device_id) WHERE device_id IS NOT NULL",
    "idx_push_jobs_user_pending": "push_jobs (user_id, channel) WHERE status = 'pending'",
    "idx_push_jobs_sync_trigger": "push_jobs (user_id, fire_at, id) WHERE scenario = 'sync_trigger'"
    " AND status IN ('pending', 'processing', 'sent', 'partial_failed')",
    "idx_push_jobs_reminder_due": "push_jobs ((CASE WHEN jsonb_typeof(payload -> 'due_epoch')"
    " = 'number' THEN (payload ->> 'due_epoch')::float8 END))"
    " WHERE channel = 'assignment' AND status IN ('sent', 'partial_failed')"
    " AND jsonb_typeof(payload -> 'due_epoch') = 'number'",
    "idx_push_jobs_key_held": "push_jobs (updated_at) WHERE status IN ('sent', 'partial_failed')"
    " AND dedupe_key NOT LIKE '%:finished:%'",
    "idx_push_jobs_user": "push_jobs (user_id, created_at)",
    "idx_push_deliveries_user": "push_deliveries (user_id, created_at)",
}
# The columns a retired device's delete, or a purge, sets null or cascades to
# (server.db.foreign_key_index).
_DEVICE_KEYS = {
    "user_courses": ["updated_by_device_id"],
    "user_course_tombstones": ["deleted_by_device_id"],
    "user_course_overrides": [
        "custom_name_device_id", "color_hex_device_id", "ignore_assignments_device_id",
    ],
    "user_course_skipped_dates": ["created_by_device_id", "deleted_by_device_id"],
    "user_assignment_overrides": ["local_status_device_id", "note_device_id"],
    "user_settings_documents": ["created_by_device_id", "updated_by_device_id"],
    "user_bulletin_subscriptions": ["device_id", "created_by_device_id", "updated_by_device_id"],
    "user_bulletin_states": ["read_device_id", "starred_device_id", "hidden_device_id"],
    # Set null when a deleted device's subscription, or a purged job, goes.
    "bulletin_user_matches": ["subscription_id", "push_job_id"],
}
_INDEXES |= {
    f"idx_{table}_{column}": f"{table} ({column}) WHERE {column} IS NOT NULL"
    for table, columns in _DEVICE_KEYS.items()
    for column in columns
}
_CLASSIFIED_ELSE = (
    " ELSE raw_subject IS NULL AND raw_message IS NULL"
    " AND text IS NOT NULL AND scores IS NOT NULL AND labels IS NOT NULL END"
)
# course_announcements' route checks with the route `cleared`, a version whose
# text went before it was classified, and as the release before has them.
_ANNOUNCEMENT_CHECKS = {
    "chk_course_announcement_route": "route IN ('unclassified', 'not_sent', 'sent', 'cleared')",
    "chk_course_announcement_classified": "CASE WHEN route = 'unclassified'"
    " THEN raw_subject IS NOT NULL AND raw_message IS NOT NULL"
    " WHEN route = 'cleared' THEN raw_subject IS NULL AND raw_message IS NULL"
    + _CLASSIFIED_ELSE,
}
_ANNOUNCEMENT_CHECKS_BEFORE = {
    "chk_course_announcement_route": "route IN ('unclassified', 'not_sent', 'sent')",
    "chk_course_announcement_classified": "CASE WHEN route = 'unclassified'"
    " THEN raw_subject IS NOT NULL AND raw_message IS NOT NULL" + _CLASSIFIED_ELSE,
}


def _replace_announcement_checks(checks: dict[str, str], valid: str = "") -> None:
    op.execute(
        "ALTER TABLE course_announcements "
        + ", ".join(f"DROP CONSTRAINT IF EXISTS {name}" for name in checks)
        + ", "
        + ", ".join(f"ADD CONSTRAINT {name} CHECK ({check}){valid}" for name, check in checks.items())
    )


def upgrade() -> None:
    """The indexes are built without blocking writes; a second run changes
    nothing."""
    op.execute(
        "ALTER TABLE device_active_days ADD COLUMN IF NOT EXISTS app_version varchar(32),"
        " ADD COLUMN IF NOT EXISTS app_build varchar(32),"
        " ADD COLUMN IF NOT EXISTS channel varchar(16)"
    )
    # Each row's first and last time, and each session still kept, on the
    # Taipei day it falls on, with the version, build and channel of the
    # latest time that has them. The backend writes the days as it sees the
    # device from now on.
    op.execute(
        "CREATE TEMP TABLE old_active_days ON COMMIT DROP AS"
        " SELECT device_id, first_at, last_at, app_version, app_build, channel"
        " FROM device_active_days"
    )
    op.execute("DELETE FROM device_active_days")
    op.execute(
        """
        INSERT INTO device_active_days
            (device_id, day, first_at, last_at, app_version, app_build, channel)
        SELECT device_id, day, first_at, last_at, latest[1][1], latest[1][2], latest[1][3]
        FROM (
            SELECT device_id, (at AT TIME ZONE 'Asia/Taipei')::date AS day,
                   min(at) AS first_at, max(at) AS last_at,
                   array_agg(ARRAY[app_version, app_build, channel] ORDER BY at DESC)
                       FILTER (WHERE app_version IS NOT NULL) AS latest
            FROM (
                SELECT device_id, unnest(ARRAY[first_at, last_at]) AS at,
                       app_version, app_build, channel
                FROM old_active_days
                UNION ALL
                SELECT device_id, created_at, NULL, NULL, NULL
                FROM auth_sessions
                WHERE device_id IS NOT NULL
            ) AS seen
            GROUP BY 1, 2
        ) AS days
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS version_reporting_days (
            day      date NOT NULL,
            endpoint varchar(32) NOT NULL,
            family   varchar(16) NOT NULL,
            missing  integer NOT NULL DEFAULT 0,
            blank    integer NOT NULL DEFAULT 0,
            present  integer NOT NULL DEFAULT 0,
            PRIMARY KEY (day, endpoint, family)
        )
        """
    )
    _replace_announcement_checks(_ANNOUNCEMENT_CHECKS)
    # Last before the commit: every request reads user_devices, and this
    # holds it locked until then.
    op.execute("ALTER TABLE user_devices ADD COLUMN IF NOT EXISTS app_build varchar(32)")
    with op.get_context().autocommit_block():
        for name, definition in _INDEXES.items():
            # A build that failed leaves an invalid index, which IF NOT EXISTS keeps.
            invalid = op.get_bind().scalar(
                sa.text(
                    "SELECT NOT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:i)"
                ),
                {"i": name},
            )
            if invalid:
                op.execute(f"DROP INDEX CONCURRENTLY {name}")
            op.execute(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON {definition}")


def downgrade() -> None:
    """device_active_days keeps its Taipei days, which the release before
    reads only for their times."""
    with op.get_context().autocommit_block():
        for name in _INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
    op.execute("DROP TABLE IF EXISTS version_reporting_days")
    # The release before never writes a cleared version, and the rows stay.
    _replace_announcement_checks(_ANNOUNCEMENT_CHECKS_BEFORE, " NOT VALID")
    op.execute(
        "ALTER TABLE device_active_days DROP COLUMN IF EXISTS app_version,"
        " DROP COLUMN IF EXISTS app_build, DROP COLUMN IF EXISTS channel"
    )
    op.execute("ALTER TABLE user_devices DROP COLUMN IF EXISTS app_build")
