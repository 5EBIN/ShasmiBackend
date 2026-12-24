"""Server-side sessions (shasmi_priv.auth_sessions) and first sign-in provisioning."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from shasmi.adapters.db._sql import first_row

__all__ = ["provision_user", "session_get", "session_insert", "session_revoke", "session_revoke_user",
           "session_touch", "user_by_sub"]  # fmt: skip

_BY_SUB = text("SELECT user_id FROM shasmi.user_identities WHERE idp_subject = :sub AND deleted_at IS NULL")
_PROVISION = text("SELECT shasmi_priv.provision_user(:id, :name)")
_INSERT = text("""
INSERT INTO shasmi_priv.auth_sessions
       (id, user_id, idp_session_id, aal, device_id, created_at, last_seen_at, idle_expires_at,
        absolute_expires_at)
VALUES (:id, :user_id, :idp_session_id, :aal, :device_id, :now, :now, :idle, :absolute)
""")
_GET = text("""
SELECT id, user_id, idp_session_id, aal, device_id, created_at, last_seen_at, idle_expires_at,
       absolute_expires_at, revoked_at FROM shasmi_priv.auth_sessions WHERE id = :id
""")
_TOUCH = text(
    "UPDATE shasmi_priv.auth_sessions SET last_seen_at = :now, idle_expires_at = :idle WHERE id = :id"
)
_REVOKE = text("UPDATE shasmi_priv.auth_sessions SET revoked_at = :now WHERE id = :id AND revoked_at IS NULL")
_REVOKE_USER = text(
    "UPDATE shasmi_priv.auth_sessions SET revoked_at = :now "
    "WHERE user_id = :user AND revoked_at IS NULL RETURNING id"
)


def user_by_sub(s: Session, sub: str) -> UUID | None:
    """The user linked to a verified token subject (RLS: only the caller's own identity is visible)."""
    v = s.execute(_BY_SUB, {"sub": sub}).scalar_one_or_none()
    return UUID(str(v)) if v else None


def provision_user(s: Session, user_id: UUID, name: str) -> None:
    """First sign-in: create the user and identity from the bound sub and email (never an email argument)."""
    s.execute(_PROVISION, {"id": user_id, "name": name})


def session_insert(s: Session, row: dict[str, Any]) -> None:
    """Insert a session row."""
    s.execute(_INSERT, row)


def session_get(s: Session, sid: UUID) -> dict[str, Any] | None:
    """One session row."""
    return first_row(s, _GET, {"id": sid})


def session_touch(s: Session, sid: UUID, now: datetime, idle: datetime) -> None:
    """Slide the idle expiry."""
    s.execute(_TOUCH, {"id": sid, "now": now, "idle": idle})


def session_revoke(s: Session, sid: UUID, now: datetime) -> None:
    """Sign out one session."""
    s.execute(_REVOKE, {"id": sid, "now": now})


def session_revoke_user(s: Session, user: UUID, now: datetime) -> int:
    """Sign out everywhere (also after a password change or member removal)."""
    return len(s.execute(_REVOKE_USER, {"user": user, "now": now}).all())
