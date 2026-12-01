"""app home

The greeting rules and default icon order the portal's Home page writes and
`/v4/app-home` serves, and the icons each app version reports shipping
(docs/portal/MOCK-SPEC.md 4, item 8).

Revision ID: e4b8c1d6a9f2
Revises: c7d2e9a4f1b3
Create Date: 2026-12-01 20:00:00.000000

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'e4b8c1d6a9f2'
down_revision: Union[str, Sequence[str], None] = 'c7d2e9a4f1b3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Every statement may run again after a rollback that kept the schema.
def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS home_greetings (
            id SERIAL PRIMARY KEY,
            enabled BOOLEAN NOT NULL DEFAULT true,
            start_time TIME NOT NULL,
            end_time TIME NOT NULL,
            weekdays SMALLINT[] NOT NULL DEFAULT '{}',
            date_from DATE,
            date_to DATE,
            family VARCHAR(8),
            min_version VARCHAR(32),
            weight SMALLINT NOT NULL,
            text_zh VARCHAR(24) NOT NULL,
            text_en VARCHAR(48) NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            updated_by TEXT NOT NULL,
            CONSTRAINT chk_home_greetings_weekdays
                CHECK (weekdays <@ ARRAY[1, 2, 3, 4, 5, 6, 7]::smallint[]),
            CONSTRAINT chk_home_greetings_dates
                CHECK (date_from IS NULL OR date_to IS NULL OR date_from <= date_to),
            CONSTRAINT chk_home_greetings_family CHECK (family IN ('apple', 'android')),
            CONSTRAINT chk_home_greetings_min_version
                CHECK (min_version IS NULL OR family IS NOT NULL),
            CONSTRAINT chk_home_greetings_weight CHECK (weight BETWEEN 1 AND 100)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS home_settings (
            id SMALLINT PRIMARY KEY DEFAULT 1,
            icon_order TEXT[] NOT NULL DEFAULT '{}',
            updated_at TIMESTAMP WITH TIME ZONE,
            updated_by TEXT,
            CONSTRAINT chk_home_settings_one_row CHECK (id = 1),
            CONSTRAINT chk_home_settings_icon_order CHECK (cardinality(icon_order) <= 10)
        )
        """
    )
    op.execute("INSERT INTO home_settings (id) VALUES (1) ON CONFLICT DO NOTHING")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS app_version_icons (
            family VARCHAR(8) NOT NULL,
            app_version VARCHAR(32) NOT NULL,
            icons TEXT[] NOT NULL,
            first_seen_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            last_seen_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            PRIMARY KEY (family, app_version),
            CONSTRAINT chk_app_version_icons_family CHECK (family IN ('apple', 'android'))
        )
        """
    )


def downgrade() -> None:
    for table in ("app_version_icons", "home_settings", "home_greetings"):
        op.execute(f"DROP TABLE IF EXISTS {table}")
