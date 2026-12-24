"""Engine inputs missing from v0.6: item plug category, lump sum, rate override, provisional sums,
worksheet line basis, resource currency and per, project exchange rates. Additive only.

Revision ID: 0003
Revises: 0002
"""

from pathlib import Path

from alembic import op

revision = "0003"
down_revision = "0002"

SQL = Path(__file__).resolve().parent.parent / "sql" / "0003_engine_inputs.sql"


def upgrade() -> None:
    op.execute(SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    raise NotImplementedError("forward-only: write a new migration")
