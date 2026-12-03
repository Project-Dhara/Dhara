"""Persist ordered column schema (header_path) on datasets for catalogue download.

Revision ID: 009_dataset_columns_schema
Revises: 008_nco_match_jobs
Create Date: 2026-11-29

Additive only — ADD COLUMN IF NOT EXISTS.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "009_dataset_columns_schema"
down_revision: Union[str, None] = "008_nco_match_jobs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()
    conn.execute(
        text(
            """
            ALTER TABLE datasets
            ADD COLUMN IF NOT EXISTS columns_schema JSONB
            """
        )
    )


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(text("ALTER TABLE datasets DROP COLUMN IF EXISTS columns_schema"))
