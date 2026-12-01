"""review inbox

Review items gain a version for batch approvals, a rejection's reason code,
note and hand handling, and what a re-extraction over a hand-edited or
deleted change waits on; every decision on an item and a course change's
values before each edit or delete are appended to their own tables
(docs/portal/MOCK-SPEC.md 2.6 and 4, item 3).

Revision ID: c7e5a1f3d9b2
Revises: b41d7e2c9a53
Create Date: 2026-12-01 13:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


# revision identifiers, used by Alembic.
revision: str = 'c7e5a1f3d9b2'
down_revision: Union[str, Sequence[str], None] = 'b41d7e2c9a53'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ITEMS = 'course_announcement_items'

_VERSION_FUNCTION = """
CREATE OR REPLACE FUNCTION course_announcement_item_version() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.version := OLD.version + 1;
    RETURN NEW;
END
$$
"""
_VERSION_TRIGGER = """
CREATE TRIGGER trg_course_announcement_item_version
BEFORE UPDATE ON course_announcement_items
FOR EACH ROW WHEN (
    (OLD.state, OLD.payload, OLD.checks, OLD.passes_checks, OLD.course_change_id,
     OLD.reextracted_payload, OLD.deleted_change_id)
    IS DISTINCT FROM
    (NEW.state, NEW.payload, NEW.checks, NEW.passes_checks, NEW.course_change_id,
     NEW.reextracted_payload, NEW.deleted_change_id)
)
EXECUTE FUNCTION course_announcement_item_version()
"""


def upgrade() -> None:
    op.add_column(_ITEMS, sa.Column('reason_code', sa.String(16), nullable=True))
    op.add_column(_ITEMS, sa.Column('note', sa.Text(), nullable=True))
    op.add_column(_ITEMS, sa.Column('handled_manually', sa.Boolean(), nullable=True))
    op.add_column(_ITEMS, sa.Column('version', sa.Integer(), server_default='1', nullable=False))
    op.add_column(_ITEMS, sa.Column('edited_by', sa.Text(), nullable=True))
    op.add_column(_ITEMS, sa.Column('edited_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column(_ITEMS, sa.Column('reextracted_payload', JSONB(), nullable=True))
    op.add_column(_ITEMS, sa.Column('deleted_change_id', sa.Integer(), nullable=True))
    op.execute(
        "UPDATE course_announcement_items SET reason_code = 'other', note = reason"
        " WHERE state = 'rejected' AND reason IS NOT NULL"
    )
    # An edit before this revision may have come from an approval too; taking
    # each for a hand edit asks before a re-extraction overwrites it.
    op.execute(
        "UPDATE course_announcement_items SET edited_by = decided_by, edited_at = decided_at"
        " WHERE state = 'edited' AND decided_by IS NOT NULL"
    )
    op.execute(_VERSION_FUNCTION)
    op.execute(_VERSION_TRIGGER)

    op.create_table(
        'course_announcement_item_decisions',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('item_id', sa.BigInteger(), nullable=False),
        sa.Column('decided_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('decided_by', sa.Text(), nullable=False),
        sa.Column('action', sa.String(16), nullable=False),
        sa.Column('payload', JSONB(), nullable=True),
        sa.Column('reason_code', sa.String(16), nullable=True),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('handled_manually', sa.Boolean(), nullable=True),
        sa.CheckConstraint(
            "action IN ('approved', 'approved_batch', 'rejected', 'edited', 'deleted',"
            " 'reextracted', 'kept_edited', 'took_reextracted', 'recreated', 'kept_deleted')",
            name='chk_course_announcement_item_decision_action',
        ),
        sa.ForeignKeyConstraint(['item_id'], [f'{_ITEMS}.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'ix_course_announcement_item_decisions_item',
        'course_announcement_item_decisions',
        ['item_id', 'id'],
    )
    op.create_table(
        'course_change_history',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('change_id', sa.Integer(), nullable=False),
        sa.Column('term_code', sa.String(8), nullable=False),
        sa.Column('changed_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('changed_by', sa.Text(), nullable=False),
        sa.Column('action', sa.String(8), nullable=False),
        sa.Column('before', JSONB(), nullable=False),
        sa.CheckConstraint("action IN ('edited', 'deleted')", name='chk_course_change_history_action'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_course_change_history_change', 'course_change_history', ['change_id', 'id'])
    op.create_index('ix_course_change_history_term', 'course_change_history', ['term_code'])


def downgrade() -> None:
    op.drop_index('ix_course_change_history_term', table_name='course_change_history')
    op.drop_index('ix_course_change_history_change', table_name='course_change_history')
    op.drop_table('course_change_history')
    op.drop_index(
        'ix_course_announcement_item_decisions_item',
        table_name='course_announcement_item_decisions',
    )
    op.drop_table('course_announcement_item_decisions')
    op.execute(f"DROP TRIGGER IF EXISTS trg_course_announcement_item_version ON {_ITEMS}")
    op.execute("DROP FUNCTION IF EXISTS course_announcement_item_version()")
    for column in (
        'deleted_change_id', 'reextracted_payload', 'edited_at', 'edited_by',
        'version', 'handled_manually', 'note', 'reason_code',
    ):
        op.drop_column(_ITEMS, column)
