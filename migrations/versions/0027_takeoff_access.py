"""Takeoff access: takeoff.read, and takeoff keys for existing internal roles (Sprint 3 T4).

Revision ID: 0027
Revises: 0026
"""

from pathlib import Path

from alembic import op

revision = "0027"
down_revision = "0026"

SQL = Path(__file__).resolve().parent.parent / "sql" / "0027_takeoff_access.sql"


def upgrade() -> None:
    op.execute(SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    raise NotImplementedError("forward-only: write a new migration")
