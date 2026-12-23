"""term_courses: a course's class times take more than one student's upload to move

Revision ID: d7a3c9e1f5b8
Revises: a4f7c2d9e6b3
Create Date: 2026-12-23 04:00:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'd7a3c9e1f5b8'
down_revision: str | Sequence[str] | None = 'a4f7c2d9e6b3'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BY_THREE_STUDENTS = """
CREATE OR REPLACE VIEW term_courses AS
SELECT DISTINCT ON (semester, course_no)
       semester, course_no, course_name, course_name_en, instructors, credits,
       classroom, classroom_map, schedule_json
FROM (
    SELECT semester, course_no, course_name, course_name_en, instructors, credits,
           classroom, classroom_map, schedule_json, source, updated_at,
           count(*) OVER version AS agreeing,
           nth_value(updated_at, 3) OVER (
               version ORDER BY updated_at DESC
               ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING
           ) AS third_at
    FROM user_courses
    WHERE course_no IS NOT NULL AND enrollment_status = 'enrolled'
    WINDOW version AS (
        PARTITION BY semester, course_no, source = 'ntust_portal',
                     (SELECT jsonb_object_agg(weekday, periods) FROM course_meetings(schedule_json)),
                     nullif(classroom, ''), classroom_map
    )
) AS taken
ORDER BY semester, course_no, (source = 'ntust_portal') DESC,
         third_at DESC NULLS LAST, agreeing DESC, updated_at DESC
"""

_BY_LATEST_UPLOAD = """
CREATE OR REPLACE VIEW term_courses AS
SELECT DISTINCT ON (semester, course_no)
       semester, course_no, course_name, course_name_en, instructors, credits,
       classroom, classroom_map, schedule_json
FROM user_courses
WHERE course_no IS NOT NULL AND enrollment_status = 'enrolled'
ORDER BY semester, course_no, (source = 'ntust_portal') DESC, updated_at DESC
"""


def upgrade() -> None:
    op.execute(_BY_THREE_STUDENTS)


def downgrade() -> None:
    op.execute(_BY_LATEST_UPLOAD)
