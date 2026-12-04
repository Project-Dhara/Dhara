"""Taxonomy versions, headers on standards, confirmation log (Phase 2).

Revision ID: 010_taxonomy_versions_headers
Revises: 009_dataset_columns_schema
Create Date: 2026-12-04

Additive dual-write prep — keep nco_2015_codes and classification_standard_codes.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "010_taxonomy_versions_headers"
down_revision: Union[str, None] = "009_dataset_columns_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()
    for stmt in (
        "ALTER TABLE classification_standards ADD COLUMN IF NOT EXISTS header_code TEXT",
        "ALTER TABLE classification_standards ADD COLUMN IF NOT EXISTS header_definition TEXT",
        "ALTER TABLE classification_standards ADD COLUMN IF NOT EXISTS taxonomy_spec JSONB",
        "ALTER TABLE classification_standards ADD COLUMN IF NOT EXISTS current_version INTEGER NOT NULL DEFAULT 1",
        "ALTER TABLE classification_standards ADD COLUMN IF NOT EXISTS content_hash TEXT",
        "ALTER TABLE classification_standards ADD COLUMN IF NOT EXISTS assignment TEXT NOT NULL DEFAULT 'steward_confirm_only'",
    ):
        conn.execute(text(stmt))
    # Seed bundled NCO header strings (exact export labels today).
    conn.execute(
        text(
            """
            UPDATE classification_standards
               SET header_code = COALESCE(NULLIF(header_code, ''), 'NCO 2015 codes'),
                   header_definition = COALESCE(NULLIF(header_definition, ''), 'NCO definition')
             WHERE lower(name) = lower('NCO 2015')
            """
        )
    )
    conn.execute(
        text(
            """
            UPDATE classification_standards
               SET header_code = COALESCE(NULLIF(header_code, ''), name || ' codes'),
                   header_definition = COALESCE(NULLIF(header_definition, ''), name || ' definition')
             WHERE header_code IS NULL OR header_definition IS NULL
            """
        )
    )
    conn.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS classification_standard_versions (
                id SERIAL PRIMARY KEY,
                standard_id INTEGER NOT NULL
                    REFERENCES classification_standards(id) ON DELETE CASCADE,
                version INTEGER NOT NULL,
                content_hash TEXT NOT NULL,
                taxonomy_spec JSONB,
                header_code TEXT,
                header_definition TEXT,
                row_count INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                UNIQUE (standard_id, version)
            )
            """
        )
    )
    conn.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS classification_standard_version_codes (
                id SERIAL PRIMARY KEY,
                version_id INTEGER NOT NULL
                    REFERENCES classification_standard_versions(id) ON DELETE CASCADE,
                level_key TEXT NOT NULL DEFAULT 'occupation',
                code TEXT NOT NULL,
                title TEXT NOT NULL,
                parent_code TEXT,
                division_code TEXT,
                division_title TEXT,
                subdivision_code TEXT,
                subdivision_title TEXT,
                group_code TEXT,
                group_title TEXT,
                family_code TEXT,
                family_title TEXT,
                qp_nos_reference TEXT,
                extras JSONB,
                UNIQUE (version_id, level_key, code)
            )
            """
        )
    )
    conn.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS classification_confirmation_log (
                id BIGSERIAL PRIMARY KEY,
                metadata_id TEXT,
                column_id TEXT,
                column_name TEXT,
                source_value TEXT,
                standard_id INTEGER,
                standard_version INTEGER,
                chosen_code TEXT,
                chosen_level TEXT,
                chosen_title TEXT,
                rank INTEGER,
                score DOUBLE PRECISION,
                user_email TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
    )
    conn.execute(
        text(
            """
            CREATE INDEX IF NOT EXISTS ix_class_confirm_log_meta_col
                ON classification_confirmation_log (metadata_id, column_id)
            """
        )
    )


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(text("DROP TABLE IF EXISTS classification_confirmation_log"))
    conn.execute(text("DROP TABLE IF EXISTS classification_standard_version_codes"))
    conn.execute(text("DROP TABLE IF EXISTS classification_standard_versions"))
    for col in (
        "assignment",
        "content_hash",
        "current_version",
        "taxonomy_spec",
        "header_definition",
        "header_code",
    ):
        conn.execute(
            text(f"ALTER TABLE classification_standards DROP COLUMN IF EXISTS {col}")
        )
