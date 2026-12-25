"""Bind the tenant and caller to the current transaction.

Only `set_config(name, value, true)` (transaction-local), never a session `SET`: with a transaction
pooler the next transaction on the same server connection may belong to another org. RLS policies
read these settings through shasmi.current_org_id(), current_user_id(), current_sub(), current_email()
and current_aal().
The org id must come from the URL path, and membership is checked right after binding (UnitOfWork).
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

__all__ = ["bind_aal", "bind_identity", "bind_tenant"]

_BIND = text(
    "SELECT set_config('app.org_id', :org, true), set_config('app.user_id', :user, true), "
    "set_config('app.sub', :sub, true), set_config('app.email', :email, true)"
)

_AAL = text("SELECT set_config('app.aal', :aal, true)")


def bind_tenant(
    session: Session,
    *,
    org_id: UUID | None,
    user_id: UUID | None,
    sub: str | None = None,
    email: str | None = None,
) -> None:
    """Set app.org_id, app.user_id, app.sub and app.email for this transaction only."""
    session.execute(
        _BIND,
        {
            "org": str(org_id) if org_id else "",
            "user": str(user_id) if user_id else "",
            "sub": sub or "",
            "email": (email or "").lower(),
        },
    )


def bind_aal(session: Session, aal: str) -> None:
    """Set app.aal for this transaction: admin tables refuse writes unless it is aal2 (migration 0014)."""
    session.execute(_AAL, {"aal": "aal2" if aal == "aal2" else "aal1"})


def bind_identity(session: Session, *, sub: str, email: str) -> None:
    """Before a user id exists (sign-in): only the verified token's subject and email."""
    bind_tenant(session, org_id=None, user_id=None, sub=sub, email=email)
