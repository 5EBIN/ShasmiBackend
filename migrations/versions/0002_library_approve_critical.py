"""library.rate.approve is CRITICAL: every approve/certify/lock/award/open key is (RBAC rule RB-05).

Revision ID: 0002
Revises: 0001
"""

from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade() -> None:
    op.execute("UPDATE shasmi.permissions SET tier = 'CRITICAL' WHERE key = 'library.rate.approve'")


def downgrade() -> None:
    raise NotImplementedError("forward-only: write a new migration")
