"""Org tiers (shared, subdomain, dedicated), single-membership orgs and the my_orgs() sign-in lookup.

Revision ID: 0010
Revises: 0009
"""

from pathlib import Path

from alembic import op

revision = "0010"
down_revision = "0009"

SQL = Path(__file__).resolve().parent.parent / "sql" / "0010_org_tiers_membership_lookup.sql"


def upgrade() -> None:
    op.execute(SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    raise NotImplementedError("forward-only: write a new migration")
