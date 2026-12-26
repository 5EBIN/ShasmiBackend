"""Sprint 3 contracts v3: seam tables and columns for tracks T1 to T10, and their permission keys.

Revision ID: 0022
Revises: 0021
"""

from pathlib import Path

from alembic import op

revision = "0022"
down_revision = "0021"

SQL = Path(__file__).resolve().parent.parent / "sql" / "0022_sprint3_contracts.sql"


def upgrade() -> None:
    op.execute(SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    raise NotImplementedError("forward-only: write a new migration")
