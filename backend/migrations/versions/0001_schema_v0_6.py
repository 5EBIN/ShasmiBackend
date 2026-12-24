"""Schema v0.6: 65 tables in shasmi and shasmi_priv, roles, RLS, RBAC (passes db/auth/sync/ops/rbac gates).

Revision ID: 0001
Revises:
"""

from pathlib import Path

from alembic import op

revision = "0001"
down_revision = None

SQL = Path(__file__).resolve().parent.parent / "sql" / "0001_schema_v0_6.sql"


def upgrade() -> None:
    op.execute(SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    raise NotImplementedError("forward-only: write a new migration")
