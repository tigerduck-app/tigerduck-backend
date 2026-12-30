"""Pen pals: a switch of its own for past class tables; users: Moodle's id

Revision ID: b3f7d1c8a5e2
Revises: e7c2a9d4f6b1
Create Date: 2026-12-30 22:30:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'b3f7d1c8a5e2'
down_revision: str | Sequence[str] | None = 'e7c2a9d4f6b1'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# The class table switch covered every term, so who shared goes on sharing
# past ones. A rerun after a rollback that kept the schema only takes away:
# a switch turned off meanwhile covered every term too.
def upgrade() -> None:
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS moodle_user_id BIGINT")
    for side in ("low", "high"):
        past, latest = f"{side}_allows_past_class_tables", f"{side}_allows_live_class_table"
        op.execute(
            f"""
            DO $$ BEGIN
                IF EXISTS (
                    SELECT 1 FROM information_schema.columns
                    WHERE table_schema = 'public' AND table_name = 'pen_pal_pairings' AND column_name = '{past}'
                ) THEN
                    UPDATE pen_pal_pairings SET {past} = false WHERE {past} AND NOT {latest};
                ELSE
                    ALTER TABLE pen_pal_pairings ADD COLUMN {past} BOOLEAN NOT NULL DEFAULT false;
                    UPDATE pen_pal_pairings SET {past} = true WHERE {latest};
                END IF;
            END $$
            """
        )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE pen_pal_pairings"
        " DROP COLUMN IF EXISTS low_allows_past_class_tables,"
        " DROP COLUMN IF EXISTS high_allows_past_class_tables"
    )
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS moodle_user_id")
