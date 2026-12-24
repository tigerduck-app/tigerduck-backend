"""drop user_bulletin_states and user_course_skipped_dates, which no release
since 4.20.0 reads or writes

Revision ID: e2b6d4f8a1c7
Revises: d7a3c9e1f5b8
Create Date: 2026-12-24 02:50:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'e2b6d4f8a1c7'
down_revision: str | Sequence[str] | None = 'd7a3c9e1f5b8'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("DROP TABLE IF EXISTS user_bulletin_states")
    op.execute("DROP TABLE IF EXISTS user_course_skipped_dates")


def downgrade() -> None:
    """The tables come back empty."""
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS user_course_skipped_dates (
            id                   bigserial PRIMARY KEY,
            user_id              uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            user_course_id       bigint NOT NULL REFERENCES user_courses (id) ON DELETE CASCADE,
            skipped_on           date NOT NULL,
            reason               text,
            created_by_device_id uuid REFERENCES user_devices (id) ON DELETE SET NULL,
            deleted_at           timestamptz,
            deleted_by_device_id uuid REFERENCES user_devices (id) ON DELETE SET NULL,
            created_at           timestamptz NOT NULL DEFAULT now(),
            updated_at           timestamptz NOT NULL DEFAULT now(),
            UNIQUE (user_id, user_course_id, skipped_on)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_course_skipped_dates_active"
        " ON user_course_skipped_dates (user_id, skipped_on) WHERE deleted_at IS NULL"
    )
    for column in ("created_by_device_id", "deleted_by_device_id"):
        op.execute(
            f"CREATE INDEX IF NOT EXISTS idx_user_course_skipped_dates_{column}"
            f" ON user_course_skipped_dates ({column}) WHERE {column} IS NOT NULL"
        )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS user_bulletin_states (
            id                 bigserial PRIMARY KEY,
            user_id            uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            bulletin_id        bigint NOT NULL REFERENCES bulletins (id) ON DELETE CASCADE,
            is_read            boolean NOT NULL DEFAULT false,
            read_updated_at    timestamptz,
            read_device_id     uuid REFERENCES user_devices (id) ON DELETE SET NULL,
            first_read_at      timestamptz,
            is_starred         boolean NOT NULL DEFAULT false,
            starred_updated_at timestamptz,
            starred_device_id  uuid REFERENCES user_devices (id) ON DELETE SET NULL,
            is_hidden          boolean NOT NULL DEFAULT false,
            hidden_updated_at  timestamptz,
            hidden_device_id   uuid REFERENCES user_devices (id) ON DELETE SET NULL,
            created_at         timestamptz NOT NULL DEFAULT now(),
            updated_at         timestamptz NOT NULL DEFAULT now(),
            UNIQUE (user_id, bulletin_id)
        )
        """
    )
    for state in ("starred", "hidden"):
        op.execute(
            f"CREATE INDEX IF NOT EXISTS idx_bulletin_states_{state}"
            f" ON user_bulletin_states (user_id, {state}_updated_at) WHERE is_{state} = true"
        )
    for state in ("read", "starred", "hidden"):
        op.execute(
            f"CREATE INDEX IF NOT EXISTS idx_user_bulletin_states_{state}_device_id"
            f" ON user_bulletin_states ({state}_device_id) WHERE {state}_device_id IS NOT NULL"
        )
