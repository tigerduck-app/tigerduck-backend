"""Pen pals: persistent links, requests, blocks, reports and suspensions

Revision ID: c8d2f5a9b1e4
Revises: b3f7d1c8a5e2
Create Date: 2026-12-30 23:00:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'c8d2f5a9b1e4'
down_revision: str | Sequence[str] | None = 'b3f7d1c8a5e2'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NAMESPACES_BEFORE = (
    "'home_layout', 'appearance', 'assignment_display', "
    "'notification', 'browser', 'language', "
    "'schedule_display', 'watch', 'wearos', 'club_subscriptions', 'pen_pals'"
)
_NAMESPACES = _NAMESPACES_BEFORE + ", 'pen_pals_page'"

_TABLES = (
    """
    CREATE TABLE IF NOT EXISTS pen_pal_links (
        code VARCHAR(32) PRIMARY KEY,
        student_id VARCHAR(64) NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        reset_at TIMESTAMPTZ
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pen_pal_sent (
        sender VARCHAR(64) NOT NULL,
        target VARCHAR(64) NOT NULL,
        via VARCHAR(16) NOT NULL,
        target_name VARCHAR(128),
        sent_at TIMESTAMPTZ NOT NULL,
        expires_at TIMESTAMPTZ NOT NULL,
        PRIMARY KEY (sender, target),
        CONSTRAINT chk_pen_pal_sent_via CHECK (via IN ('link', 'student_id'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pen_pal_received (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        target VARCHAR(64) NOT NULL,
        sender VARCHAR(64) NOT NULL,
        sender_name VARCHAR(128),
        received_at TIMESTAMPTZ NOT NULL,
        expires_at TIMESTAMPTZ NOT NULL,
        withdrawn BOOLEAN NOT NULL DEFAULT false,
        CONSTRAINT uq_pen_pal_received_pair UNIQUE (target, sender)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pen_pal_blocks (
        blocker VARCHAR(64) NOT NULL,
        blocked VARCHAR(64) NOT NULL,
        blocked_name VARCHAR(128),
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (blocker, blocked)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pen_pal_request_pushes (
        id BIGSERIAL PRIMARY KEY,
        target VARCHAR(64) NOT NULL,
        sender VARCHAR(64) NOT NULL,
        at TIMESTAMPTZ NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pen_pal_reports (
        id BIGSERIAL PRIMARY KEY,
        reporter VARCHAR(64) NOT NULL,
        reporter_name VARCHAR(128),
        reported VARCHAR(64) NOT NULL,
        reported_name VARCHAR(128),
        reason VARCHAR(16) NOT NULL,
        details VARCHAR(500) NOT NULL DEFAULT '',
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        handled_at TIMESTAMPTZ,
        handled_by VARCHAR(128),
        outcome VARCHAR(16),
        CONSTRAINT chk_pen_pal_reports_reason CHECK (reason IN ('harassment', 'impersonation', 'other')),
        CONSTRAINT chk_pen_pal_reports_outcome CHECK (outcome IN ('dismissed', 'suspended'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pen_pal_suspensions (
        id BIGSERIAL PRIMARY KEY,
        student_id VARCHAR(64) NOT NULL,
        since TIMESTAMPTZ NOT NULL DEFAULT now(),
        by VARCHAR(128) NOT NULL,
        reason VARCHAR(500) NOT NULL DEFAULT '',
        lifted_at TIMESTAMPTZ,
        lifted_by VARCHAR(128),
        account_deleted_at TIMESTAMPTZ
    )
    """,
)

_INDEXES = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_pen_pal_links_open ON pen_pal_links (student_id) WHERE reset_at IS NULL",
    "CREATE INDEX IF NOT EXISTS idx_pen_pal_links_student_id ON pen_pal_links (student_id)",
    "CREATE INDEX IF NOT EXISTS idx_pen_pal_sent_target ON pen_pal_sent (target)",
    "CREATE INDEX IF NOT EXISTS idx_pen_pal_sent_expires_at ON pen_pal_sent (expires_at)",
    "CREATE INDEX IF NOT EXISTS idx_pen_pal_received_sender ON pen_pal_received (sender)",
    "CREATE INDEX IF NOT EXISTS idx_pen_pal_received_expires_at ON pen_pal_received (expires_at)",
    "CREATE INDEX IF NOT EXISTS idx_pen_pal_blocks_blocked ON pen_pal_blocks (blocked)",
    "CREATE INDEX IF NOT EXISTS idx_pen_pal_request_pushes_target_at ON pen_pal_request_pushes (target, at)",
    "CREATE INDEX IF NOT EXISTS idx_pen_pal_reports_created_at ON pen_pal_reports (created_at)",
    "CREATE INDEX IF NOT EXISTS idx_pen_pal_reports_reporter ON pen_pal_reports (reporter, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_pen_pal_reports_reported ON pen_pal_reports (reported)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_pen_pal_suspensions_open"
    " ON pen_pal_suspensions (student_id) WHERE lifted_at IS NULL",
    "CREATE INDEX IF NOT EXISTS idx_pen_pal_suspensions_student_id ON pen_pal_suspensions (student_id)",
)

_ENDED = """
CREATE OR REPLACE FUNCTION pen_pal_pairing_ended() RETURNS trigger
LANGUAGE plpgsql SET search_path = public AS $$
DECLARE
    student uuid;
    listing text;
    stored record;
    cleaned jsonb;
    change bigint;
BEGIN
    INSERT INTO pen_pal_endings (pairing_id) VALUES (OLD.id);
    FOREACH student IN ARRAY ARRAY[OLD.low_user_id, OLD.high_user_id] LOOP
        -- An account that is being deleted takes its documents with it.
        CONTINUE WHEN NOT EXISTS (SELECT 1 FROM users WHERE id = student);
        -- The order every writer of a settings document takes: sync state, then the document.
        INSERT INTO user_sync_state (user_id) VALUES (student) ON CONFLICT (user_id) DO NOTHING;
        PERFORM 1 FROM user_sync_state WHERE user_id = student FOR UPDATE;
        FOREACH listing IN ARRAY ARRAY['pen_pals', 'pen_pals_page'] LOOP
            SELECT id, document, revision INTO stored FROM user_settings_documents
            WHERE user_id = student AND namespace = listing AND deleted_at IS NULL
            FOR UPDATE;
            CONTINUE WHEN NOT FOUND;
            cleaned := stored.document;
            IF jsonb_typeof(cleaned -> 'pen_pals') = 'object' THEN
                cleaned := jsonb_set(cleaned, '{pen_pals}', COALESCE(
                    (SELECT jsonb_object_agg(key, value) FROM jsonb_each(cleaned -> 'pen_pals')
                     WHERE lower(key) <> OLD.id::text),
                    '{}'::jsonb));
            END IF;
            IF jsonb_typeof(cleaned #> '{order,ids}') = 'array' THEN
                cleaned := jsonb_set(cleaned, '{order,ids}', COALESCE(
                    (SELECT jsonb_agg(item ORDER BY place)
                     FROM jsonb_array_elements(cleaned #> '{order,ids}') WITH ORDINALITY AS listed(item, place)
                     WHERE jsonb_typeof(item) <> 'string' OR lower(item #>> '{}') <> OLD.id::text),
                    '[]'::jsonb));
            END IF;
            CONTINUE WHEN cleaned = stored.document;
            UPDATE user_settings_documents
            SET document = cleaned, revision = stored.revision + 1, updated_by_device_id = NULL, updated_at = now()
            WHERE id = stored.id;
            INSERT INTO user_change_log (user_id, entity_type, entity_id, operation, payload)
            VALUES (student, 'settings_document', listing, 'upsert',
                    jsonb_build_object('revision', stored.revision + 1))
            RETURNING revision INTO change;
            UPDATE user_sync_state SET current_revision = change, updated_at = now() WHERE user_id = student;
        END LOOP;
    END LOOP;
    RETURN OLD;
END $$
"""
_LOCK = """
CREATE OR REPLACE FUNCTION pen_pal_lock(VARIADIC students text[]) RETURNS void
LANGUAGE plpgsql SET search_path = public AS $$
DECLARE
    student int;
BEGIN
    FOR student IN SELECT DISTINCT hashtext(upper(id)) FROM unnest(students) AS id WHERE id IS NOT NULL ORDER BY 1 LOOP
        PERFORM pg_advisory_xact_lock(1413763155, student);
    END LOOP;
END $$
"""
_DELETED = """
CREATE OR REPLACE FUNCTION pen_pal_account_deleted() RETURNS trigger
LANGUAGE plpgsql SET search_path = public AS $$
DECLARE
    gone text := upper(OLD.student_id);
BEGIN
    DELETE FROM pen_pal_links WHERE student_id = gone;
    DELETE FROM pen_pal_sent WHERE sender = gone OR (target = gone AND via = 'link');
    DELETE FROM pen_pal_received WHERE target = gone;
    UPDATE pen_pal_received SET withdrawn = true WHERE sender = gone AND NOT withdrawn;
    DELETE FROM pen_pal_blocks WHERE blocker = gone;
    DELETE FROM pen_pal_request_pushes WHERE target = gone;
    UPDATE pen_pal_suspensions SET account_deleted_at = now() WHERE student_id = gone;
    RETURN OLD;
END $$
"""
_DELETED_TRIGGER = (
    "DROP TRIGGER IF EXISTS trg_pen_pal_account_deleted ON users",
    "CREATE TRIGGER trg_pen_pal_account_deleted AFTER DELETE ON users"
    " FOR EACH ROW WHEN (OLD.student_id IS NOT NULL) EXECUTE FUNCTION pen_pal_account_deleted()",
)

# What two students who are pen pals still hold of each other.
_BETWEEN_PEN_PALS = """
    DELETE FROM {table} USING pen_pal_pairings p
    JOIN users low ON low.id = p.low_user_id JOIN users high ON high.id = p.high_user_id
    WHERE ({one}, {other}) IN ((low.student_id, high.student_id), (high.student_id, low.student_id))
"""


def _replace_namespace_check(namespaces: str) -> str:
    return (
        "ALTER TABLE user_settings_documents"
        " DROP CONSTRAINT IF EXISTS chk_settings_namespace,"
        f" ADD CONSTRAINT chk_settings_namespace CHECK (namespace IN ({namespaces}))"
    )


# Every statement may run again after a rollback that kept the schema. The
# release before leaves these tables alone but pairs students by one-time
# codes, whose requests and blocks of each other the rerun removes. Accounts
# it deletes are cleaned by the trigger, which stays.
def upgrade() -> None:
    for statement in (*_TABLES, *_INDEXES, _ENDED, _LOCK, _DELETED, *_DELETED_TRIGGER):
        op.execute(statement)
    op.execute("ALTER TABLE pen_pal_pairings ADD COLUMN IF NOT EXISTS low_acted BOOLEAN")
    op.execute("ALTER TABLE user_devices ADD COLUMN IF NOT EXISTS pen_pal_push_enabled BOOLEAN")
    for table, one, other in (
        ("pen_pal_sent", "sender", "target"),
        ("pen_pal_received", "sender", "target"),
        ("pen_pal_blocks", "blocker", "blocked"),
    ):
        op.execute(_BETWEEN_PEN_PALS.format(table=table, one=one, other=other))
    op.execute(_replace_namespace_check(_NAMESPACES))


def downgrade() -> None:
    """Drops every link, request, block, report and suspension, and deletes
    every pen_pals_page document, which the narrowed check would refuse. The
    pairing trigger's function stays as it is: it finds no such document."""
    op.execute("DROP TRIGGER IF EXISTS trg_pen_pal_account_deleted ON users")
    op.execute("DROP FUNCTION IF EXISTS pen_pal_account_deleted()")
    op.execute("DROP FUNCTION IF EXISTS pen_pal_lock(text[])")
    for table in ("links", "sent", "received", "blocks", "request_pushes", "reports", "suspensions"):
        op.execute(f"DROP TABLE IF EXISTS pen_pal_{table}")
    op.execute("ALTER TABLE pen_pal_pairings DROP COLUMN IF EXISTS low_acted")
    op.execute("ALTER TABLE user_devices DROP COLUMN IF EXISTS pen_pal_push_enabled")
    op.execute("DELETE FROM user_settings_documents WHERE namespace = 'pen_pals_page'")
    op.execute(_replace_namespace_check(_NAMESPACES_BEFORE))
