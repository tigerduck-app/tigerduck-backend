"""Pen pal pairings, their one-time codes and the pen_pals settings namespace

Revision ID: d4a7e2b9c6f1
Revises: 5c1e8a2f7d3b
Create Date: 2026-12-09 04:30:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'd4a7e2b9c6f1'
down_revision: str | Sequence[str] | None = '5c1e8a2f7d3b'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NAMESPACES_BEFORE = (
    "'home_layout', 'appearance', 'assignment_display', "
    "'notification', 'browser', 'language', "
    "'schedule_display', 'watch', 'wearos', 'club_subscriptions'"
)
_NAMESPACES = _NAMESPACES_BEFORE + ", 'pen_pals'"


def _replace_namespace_check(namespaces: str) -> str:
    return (
        "ALTER TABLE user_settings_documents"
        " DROP CONSTRAINT IF EXISTS chk_settings_namespace,"
        f" ADD CONSTRAINT chk_settings_namespace CHECK (namespace IN ({namespaces}))"
    )


def upgrade() -> None:
    # Every statement may run again after a rollback that kept the schema.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS pen_pal_pairings (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            low_user_id UUID NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            high_user_id UUID NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            paired_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            low_allows_live_class_table BOOLEAN NOT NULL DEFAULT true,
            low_allows_clubs BOOLEAN NOT NULL DEFAULT false,
            low_allows_assignments BOOLEAN NOT NULL DEFAULT false,
            high_allows_live_class_table BOOLEAN NOT NULL DEFAULT true,
            high_allows_clubs BOOLEAN NOT NULL DEFAULT false,
            high_allows_assignments BOOLEAN NOT NULL DEFAULT false,
            CONSTRAINT uq_pen_pal_pairings_pair UNIQUE (low_user_id, high_user_id),
            CONSTRAINT chk_pen_pal_pairings_order CHECK (low_user_id < high_user_id)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_pen_pal_pairings_high_user_id"
        " ON pen_pal_pairings (high_user_id)"
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS pen_pal_codes (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            code_hash VARCHAR(64) NOT NULL,
            owner_user_id UUID NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            state VARCHAR(16) NOT NULL DEFAULT 'waiting',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            expires_at TIMESTAMPTZ NOT NULL,
            requester_user_id UUID REFERENCES users (id) ON DELETE CASCADE,
            asked_at TIMESTAMPTZ,
            requester_read_at TIMESTAMPTZ,
            pairing_id UUID,
            CONSTRAINT uq_pen_pal_codes_hash UNIQUE (code_hash),
            CONSTRAINT chk_pen_pal_codes_state
                CHECK (state IN ('waiting', 'asked', 'paired', 'spent'))
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_pen_pal_codes_owner_user_id ON pen_pal_codes (owner_user_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_pen_pal_codes_requester_user_id"
        " ON pen_pal_codes (requester_user_id) WHERE requester_user_id IS NOT NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_pen_pal_codes_expires_at ON pen_pal_codes (expires_at)"
    )
    op.execute(_replace_namespace_check(_NAMESPACES))


def downgrade() -> None:
    """Drops every pairing and code, and deletes every pen_pals document,
    which the narrowed check would refuse."""
    op.execute("DROP TABLE IF EXISTS pen_pal_codes")
    op.execute("DROP TABLE IF EXISTS pen_pal_pairings")
    op.execute("DELETE FROM user_settings_documents WHERE namespace = 'pen_pals'")
    op.execute(_replace_namespace_check(_NAMESPACES_BEFORE))
