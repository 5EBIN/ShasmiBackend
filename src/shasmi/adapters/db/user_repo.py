"""SQL for notices: the email address of an active, not pseudonymised person (RLS: self or same org)."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

__all__ = ["notice_email"]

_EMAIL = text("""
SELECT email FROM shasmi.users WHERE id = :u AND is_active AND pseudonymised_at IS NULL
""")


def notice_email(s: Session, user: UUID) -> str | None:
    """Where a notice to `user` goes, or None."""
    value = s.execute(_EMAIL, {"u": user}).scalar_one_or_none()
    return str(value) if value else None
