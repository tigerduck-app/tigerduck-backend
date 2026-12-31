"""release_next_term_copies

Revision ID: d6e1a8c4f2b7
Revises: c8d2f5a9b1e4
Create Date: 2027-01-01 01:10:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'd6e1a8c4f2b7'
down_revision: str | Sequence[str] | None = 'c8d2f5a9b1e4'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Releases 4.19.1 to 4.28.0 hid a school course of 1152 whose number the
# student holds in 1151, with a tombstone no device wrote. As a removal it
# hides nothing and lets a roster list the course. It stays because Android
# 4.2.0 sends its hides again for a term the backend holds nothing of, and it
# keeps its time so that a course added by hand since still wins.
COPY_HIDES_1152_TO_REMOVALS = """
WITH released AS (
    UPDATE user_course_tombstones t
    SET user_added = true
    WHERE t.semester = '1152'
      AND t.deleted_by_device_id IS NULL
      AND NOT t.deleted_by_reset
      AND NOT t.user_added
      AND (
          EXISTS (
              SELECT 1 FROM user_courses p
              WHERE p.user_id = t.user_id AND p.semester = '1151' AND p.course_no = t.course_no
          )
          OR EXISTS (
              SELECT 1 FROM user_course_tombstones p
              WHERE p.user_id = t.user_id AND p.semester = '1151' AND p.course_no = t.course_no
          )
      )
    RETURNING t.user_id, t.course_key
), logged AS (
    INSERT INTO user_change_log (user_id, entity_type, entity_id, operation, payload)
    SELECT user_id, 'course', course_key, 'delete', jsonb_build_object('course_key', course_key)
    FROM released
    RETURNING user_id, revision
)
INSERT INTO user_sync_state (user_id, current_revision)
SELECT user_id, max(revision) FROM logged GROUP BY user_id
ON CONFLICT (user_id) DO UPDATE
SET current_revision = GREATEST(user_sync_state.current_revision, EXCLUDED.current_revision)
"""


def upgrade() -> None:
    """Data only: a student who takes a course of the same number again next
    term sees it. A rerun finds none."""
    op.execute(COPY_HIDES_1152_TO_REMOVALS)


def downgrade() -> None:
    """Nothing to restore: the apps served now file no such copies."""
