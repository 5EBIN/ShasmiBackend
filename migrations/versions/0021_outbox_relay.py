"""The outbox relay: shasmi_relay and shasmi_priv.outbox_take() for the worker (polling publisher).

Revision ID: 0021
Revises: 0020
"""

from pathlib import Path

from alembic import op

revision = "0021"
down_revision = "0020"

SQL = Path(__file__).resolve().parent.parent / "sql" / "0021_outbox_relay.sql"


def upgrade() -> None:
    op.execute(SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    raise NotImplementedError("forward-only: write a new migration")
