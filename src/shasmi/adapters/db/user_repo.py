"""SQL for notices: the email address of an active, not pseudonymised person, and a person's name (RLS:
self or same org)."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import TextClause, text
from sqlalchemy.orm import Session

__all__ = ["display_name", "notice_email"]

_EMAIL = text("""
SELECT email FROM shasmi.users WHERE id = :u AND is_active AND pseudonymised_at IS NULL
""")


_NAME = text("SELECT name FROM shasmi.users WHERE id = :u")


def _text(s: Session, stmt: TextClause, user: UUID) -> str | None:
    value = s.execute(stmt, {"u": user}).scalar_one_or_none()
    return str(value) if value else None


def notice_email(s: Session, user: UUID) -> str | None:
    """Where a notice to `user` goes, or None."""
    return _text(s, _EMAIL, user)


def display_name(s: Session, user: UUID) -> str | None:
    """A person's name as a notice shows it, or None."""
    return _text(s, _NAME, user)
