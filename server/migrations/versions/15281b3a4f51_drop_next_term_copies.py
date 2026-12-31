"""drop_next_term_copies

Revision ID: 15281b3a4f51
Revises: c5a8e2f7b9d4
Create Date: 2026-12-21 17:30:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '15281b3a4f51'
down_revision: str | Sequence[str] | None = 'c5a8e2f7b9d4'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# From 2026-12-21 the course-selection site lists the term in session on its
# first list page and the next term on a page of its own. Apps released before
# then filed the first page's courses under the next term.
COPIES_1152_DELETE = """
WITH copies AS (
    DELETE FROM user_courses c
    WHERE c.semester = '1152'
      AND c.source = 'ntust_portal'
      AND c.added_at IS NULL
      AND (
          EXISTS (
              SELECT 1 FROM user_courses p
              WHERE p.user_id = c.user_id AND p.semester = '1151' AND p.course_no = c.course_no
          )
          OR EXISTS (
              SELECT 1 FROM user_course_tombstones p
              WHERE p.user_id = c.user_id AND p.semester = '1151' AND p.course_no = c.course_no
          )
      )
    RETURNING c.user_id, c.course_key, c.semester, c.course_no
), marked AS (
    INSERT INTO user_course_tombstones (user_id, course_key, semester, course_no, deleted_at)
    SELECT user_id, course_key, semester, course_no, now() FROM copies
    ON CONFLICT (user_id, course_key) DO UPDATE
    SET deleted_at = now(), deleted_by_reset = false, user_added = false, deleted_by_device_id = NULL
    WHERE user_course_tombstones.deleted_by_reset OR user_course_tombstones.user_added
    RETURNING user_id, course_key
), logged AS (
    INSERT INTO user_change_log (user_id, entity_type, entity_id, operation, payload)
    SELECT user_id, 'course', course_key, 'delete', jsonb_build_object('course_key', course_key)
    FROM copies
    RETURNING user_id, revision
)
INSERT INTO user_sync_state (user_id, current_revision)
SELECT user_id, max(revision) FROM logged GROUP BY user_id
ON CONFLICT (user_id) DO UPDATE
SET current_revision = GREATEST(user_sync_state.current_revision, EXCLUDED.current_revision)
"""


def upgrade() -> None:
    """Data only: replace the 1151 courses the apps filed under 1152 with
    tombstones. Overrides and skipped dates cascade."""
    op.execute(COPIES_1152_DELETE)


def downgrade() -> None:
    """Nothing to restore: the rows were copies of the user's 1151 courses."""
