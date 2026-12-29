"""course_announcement_courses: when a course was last read, and the last
discussion a student's report made it look for

Revision ID: e7c2a9d4f6b1
Revises: d4b8e6f2a1c9
Create Date: 2026-12-30 05:00:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'e7c2a9d4f6b1'
down_revision: str | Sequence[str] | None = 'd4b8e6f2a1c9'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# The columns may exist already after a rollback that kept the schema. What
# they hold is then from before it, so a rerun starts them empty.
def upgrade() -> None:
    op.execute(
        "ALTER TABLE course_announcement_courses"
        " ADD COLUMN IF NOT EXISTS read_at TIMESTAMP WITH TIME ZONE,"
        " ADD COLUMN IF NOT EXISTS chased_discussion_id BIGINT,"
        " ADD COLUMN IF NOT EXISTS chased_at TIMESTAMP WITH TIME ZONE"
    )
    op.execute(
        "UPDATE course_announcement_courses"
        " SET read_at = NULL, chased_discussion_id = NULL, chased_at = NULL"
        " WHERE read_at IS NOT NULL OR chased_at IS NOT NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_course_announcements_discussion"
        " ON course_announcements (split_part(id, '-', 1))"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_course_announcements_discussion")
    op.execute(
        "ALTER TABLE course_announcement_courses"
        " DROP COLUMN IF EXISTS read_at,"
        " DROP COLUMN IF EXISTS chased_discussion_id,"
        " DROP COLUMN IF EXISTS chased_at"
    )
