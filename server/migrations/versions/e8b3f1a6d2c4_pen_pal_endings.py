"""Ending a pen pal pairing cleans both documents and queues its log line

Revision ID: e8b3f1a6d2c4
Revises: d4a7e2b9c6f1
Create Date: 2026-12-09 06:00:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'e8b3f1a6d2c4'
down_revision: str | Sequence[str] | None = 'd4a7e2b9c6f1'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ENDED = """
CREATE OR REPLACE FUNCTION pen_pal_pairing_ended() RETURNS trigger
LANGUAGE plpgsql SET search_path = public AS $$
DECLARE
    student uuid;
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
        SELECT id, document, revision INTO stored FROM user_settings_documents
        WHERE user_id = student AND namespace = 'pen_pals' AND deleted_at IS NULL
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
        VALUES (student, 'settings_document', 'pen_pals', 'upsert',
                jsonb_build_object('revision', stored.revision + 1))
        RETURNING revision INTO change;
        UPDATE user_sync_state SET current_revision = change, updated_at = now() WHERE user_id = student;
    END LOOP;
    RETURN OLD;
END $$
"""


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS pen_pal_endings (
            id BIGSERIAL PRIMARY KEY,
            pairing_id UUID NOT NULL,
            ended_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(_ENDED)
    op.execute("DROP TRIGGER IF EXISTS trg_pen_pal_pairing_ended ON pen_pal_pairings")
    op.execute(
        "CREATE TRIGGER trg_pen_pal_pairing_ended AFTER DELETE ON pen_pal_pairings"
        " FOR EACH ROW EXECUTE FUNCTION pen_pal_pairing_ended()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_pen_pal_pairing_ended ON pen_pal_pairings")
    op.execute("DROP FUNCTION IF EXISTS pen_pal_pairing_ended()")
    op.execute("DROP TABLE IF EXISTS pen_pal_endings")
