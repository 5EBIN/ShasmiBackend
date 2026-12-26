"""Bid leveling (Sprint 3 T2): the directory's kind, trades and active flag; who recommended a soft award.

Revision ID: 0025
Revises: 0024
"""

from pathlib import Path

from alembic import op

revision = "0025"
down_revision = "0024"

SQL = Path(__file__).resolve().parent.parent / "sql" / "0025_procurement.sql"


def upgrade() -> None:
    op.execute(SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    raise NotImplementedError("forward-only: write a new migration")
