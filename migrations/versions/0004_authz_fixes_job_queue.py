"""Roles-design fixes from T2 (epoch bump without a bound org; delegations in project visibility)
and job discovery for workers (shasmi_priv.job_queue, claimable_job_owners). Additive.

Revision ID: 0004
Revises: 0003
"""

from pathlib import Path

from alembic import op

revision = "0004"
down_revision = "0003"

SQL = Path(__file__).resolve().parent.parent / "sql" / "0004_authz_fixes_job_queue.sql"


def upgrade() -> None:
    op.execute(SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    raise NotImplementedError("forward-only: write a new migration")
