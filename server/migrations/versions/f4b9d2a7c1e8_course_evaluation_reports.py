"""course evaluation reports

The course evaluation pages the apps could not read, and the forms one tap
may not fill, kept 90 days for fixing the rules they are read by.

Revision ID: f4b9d2a7c1e8
Revises: e9c4a7b2d5f1
Create Date: 2026-12-17 16:00:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'f4b9d2a7c1e8'
down_revision: str | Sequence[str] | None = 'e9c4a7b2d5f1'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Every statement may run again after a rollback that kept the schema.
def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS course_evaluation_reports (
            id BIGSERIAL PRIMARY KEY,
            user_id UUID NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            kind VARCHAR(16) NOT NULL,
            term VARCHAR(8) NOT NULL,
            problems JSONB NOT NULL,
            page TEXT NOT NULL,
            page_sha256 VARCHAR(64) NOT NULL,
            rules_etag VARCHAR(80),
            platform VARCHAR(16) NOT NULL,
            app_version VARCHAR(32) NOT NULL,
            received_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            CONSTRAINT uq_course_evaluation_reports_page UNIQUE (user_id, page_sha256),
            CONSTRAINT chk_course_evaluation_reports_kind
                CHECK (kind IN ('list', 'form', 'unknown_form')),
            CONSTRAINT chk_course_evaluation_reports_term CHECK (term IN ('final', 'midterm')),
            CONSTRAINT chk_course_evaluation_reports_platform
                CHECK (platform IN ('ios', 'ipados', 'macos', 'android'))
        )
        """
    )
    # An account's daily cap, and the purge.
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_course_evaluation_reports_user"
        " ON course_evaluation_reports (user_id, received_at)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_course_evaluation_reports_received"
        " ON course_evaluation_reports (received_at)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS course_evaluation_reports")
