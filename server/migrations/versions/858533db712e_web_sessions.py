"""web_sessions: TigerDuck Web's read-only sessions on auth_sessions, and
the pairings that start them

Revision ID: 858533db712e
Revises: fefd80be557b
Create Date: 2026-11-29 12:00:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '858533db712e'
down_revision: str | Sequence[str] | None = 'fefd80be557b'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_REASONS_BEFORE = (
    "'logout', 'rotated', 'superseded', 'reuse_detected', "
    "'expired', 'admin_revoked', 'credential_revoked'"
)
_REASONS = _REASONS_BEFORE + ", 'ended_by_app', 'approver_signed_out'"


def _replace_reason_check(reasons: str) -> str:
    return (
        " DROP CONSTRAINT IF EXISTS chk_revoked_reason,"
        " ADD CONSTRAINT chk_revoked_reason CHECK"
        f" (revoked_reason IS NULL OR revoked_reason IN ({reasons}))"
    )


def upgrade() -> None:
    """A session's `kind`: `app` on every existing row, or `web` for
    TigerDuck Web's (docs/web-sessions.md), which is on no device, records
    the device that approved it and goes with that device's row. Postgres
    adds the columns without rewriting the table; the checks read every
    row once.

    `web_pairings` holds the sign-in requests the apps approve, a day past
    their expiry at most (`server/auth/retention.py`).

    Runs again over what already exists, as after a rollback by stamp
    (MIGRATE.md).
    """
    op.execute(
        "ALTER TABLE auth_sessions"
        " ADD COLUMN IF NOT EXISTS kind VARCHAR(8) NOT NULL DEFAULT 'app',"
        " ADD COLUMN IF NOT EXISTS approved_by_device_id UUID"
        "  REFERENCES user_devices (id) ON DELETE CASCADE,"
        " ADD COLUMN IF NOT EXISTS client JSONB,"
        " DROP CONSTRAINT IF EXISTS chk_session_kind,"
        " ADD CONSTRAINT chk_session_kind CHECK (kind IN ('app', 'web')),"
        " DROP CONSTRAINT IF EXISTS chk_web_session_device,"
        " ADD CONSTRAINT chk_web_session_device"
        "  CHECK (kind = 'app' OR device_id IS NULL),"
        + _replace_reason_check(_REASONS)
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_auth_sessions_approved_by"
        " ON auth_sessions (approved_by_device_id)"
        " WHERE approved_by_device_id IS NOT NULL"
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS web_pairings (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            code_hash VARCHAR(64) NOT NULL UNIQUE,
            poll_secret_hash VARCHAR(64) NOT NULL,
            confirmation_number VARCHAR(4) NOT NULL,
            client JSONB NOT NULL,
            status VARCHAR(16) NOT NULL DEFAULT 'pending',
            created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
            user_id UUID REFERENCES users (id) ON DELETE CASCADE,
            decided_by_device_id UUID REFERENCES user_devices (id) ON DELETE CASCADE,
            decided_at TIMESTAMP WITH TIME ZONE,
            picked_up_at TIMESTAMP WITH TIME ZONE,
            web_session_id BIGINT REFERENCES auth_sessions (id) ON DELETE SET NULL,
            CONSTRAINT chk_web_pairing_status
                CHECK (status IN ('pending', 'approved', 'denied', 'cancelled', 'used')),
            CONSTRAINT chk_web_pairing_number CHECK (confirmation_number ~ '^[0-9]{4}$'),
            CONSTRAINT chk_web_pairing_decision CHECK (
                status NOT IN ('approved', 'denied', 'used')
                OR (user_id IS NOT NULL AND decided_by_device_id IS NOT NULL
                    AND decided_at IS NOT NULL)
            ),
            CONSTRAINT chk_web_pairing_pickup
                CHECK (status <> 'used' OR picked_up_at IS NOT NULL)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_web_pairings_expires ON web_pairings (expires_at)"
    )


def downgrade() -> None:
    """Signs every web session out: the previous release knows no web
    session and would take one for an app's. Its revoked reasons become
    `logout` on rows the retention job has not pruned yet."""
    op.execute("DROP TABLE IF EXISTS web_pairings")
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM pg_attribute
                WHERE attrelid = 'auth_sessions'::regclass
                    AND attname = 'kind'
                    AND NOT attisdropped
            ) THEN
                DELETE FROM auth_sessions WHERE kind = 'web';
            END IF;
        END $$
        """
    )
    op.execute(
        "UPDATE auth_sessions SET revoked_reason = 'logout'"
        " WHERE revoked_reason IN ('ended_by_app', 'approver_signed_out')"
    )
    op.execute("DROP INDEX IF EXISTS idx_auth_sessions_approved_by")
    op.execute(
        "ALTER TABLE auth_sessions"
        + _replace_reason_check(_REASONS_BEFORE)
        + ","
        " DROP CONSTRAINT IF EXISTS chk_web_session_device,"
        " DROP CONSTRAINT IF EXISTS chk_session_kind,"
        " DROP COLUMN IF EXISTS client,"
        " DROP COLUMN IF EXISTS approved_by_device_id,"
        " DROP COLUMN IF EXISTS kind"
    )
