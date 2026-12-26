"""IPC and variations (Sprint 3 T3): taking-over and defects dates, certified totals, certified IPCs locked.

Revision ID: 0029
Revises: 0028
"""

from pathlib import Path

from alembic import op

revision = "0029"
down_revision = "0028"

SQL = Path(__file__).resolve().parent.parent / "sql" / "0029_post_contract.sql"


def upgrade() -> None:
    op.execute(SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    raise NotImplementedError("forward-only: write a new migration")
