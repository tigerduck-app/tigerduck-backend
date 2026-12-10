"""auth_sessions carries the sign-in each session descends from

Revision ID: d2b7f4a9c6e1
Revises: c4e8b1a6d3f7
Create Date: 2026-12-10 06:00:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'd2b7f4a9c6e1'
down_revision: str | Sequence[str] | None = 'c4e8b1a6d3f7'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# A sign-in ends the sessions its device held, so each session descends from
# the newest sign-in on its device before it: a session nothing replaced,
# other than a rival that lost (`_rotate_again` in server/auth/service.py),
# which nothing points to either. Walking each chain link by link instead ran
# past two minutes on the 440,000 rows in production; this is one pass. A
# rival that lost is left null, and so is a replaced session the purge is
# about to take (server/auth/retention.py), which is then not rewritten just
# before it is deleted. A second run fills only what is still null, from the
# times the sessions around it carry: after a purge the first one left of a
# sign-in is no longer the one that signed in.
_FILL = """
WITH marked AS (
    SELECT s.id, s.device_id,
           coalesce(s.signed_in_at, CASE WHEN
               s.revoked_reason IS DISTINCT FROM 'superseded'
               AND NOT EXISTS (
                   SELECT 1 FROM auth_sessions p WHERE p.replaced_by_session_id = s.id
               ) THEN s.issued_at END) AS began_at
    FROM auth_sessions s
    WHERE s.device_id IS NOT NULL
), began AS (
    SELECT id, max(began_at) OVER (PARTITION BY device_id ORDER BY id) AS signed_in_at
    FROM marked
)
UPDATE auth_sessions s SET signed_in_at = b.signed_in_at
FROM began b
WHERE s.id = b.id AND s.signed_in_at IS NULL AND b.signed_in_at IS NOT NULL
  AND s.revoked_reason IS DISTINCT FROM 'superseded'
  AND (s.revoked_reason IS DISTINCT FROM 'rotated'
       OR s.revoked_at >= now() - interval '14 days'
       OR s.reuse_detected_at >= now() - interval '14 days'
       OR EXISTS (
           SELECT 1 FROM auth_sessions n
           WHERE n.id = s.replaced_by_session_id
             AND n.revoked_at IS NULL AND n.first_used_at IS NULL
       ))
"""


def upgrade() -> None:
    # Each in a transaction of its own, so the fill holds no lock on the whole table.
    with op.get_context().autocommit_block():
        op.execute("ALTER TABLE auth_sessions ADD COLUMN IF NOT EXISTS signed_in_at timestamptz")
        op.execute(_FILL)


def downgrade() -> None:
    op.execute("ALTER TABLE auth_sessions DROP COLUMN IF EXISTS signed_in_at")
