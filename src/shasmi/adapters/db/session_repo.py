"""Server-side sessions (shasmi_priv.auth_sessions) and first sign-in provisioning."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import TextClause, text
from sqlalchemy.orm import Session

from shasmi.adapters.db._sql import first_row
from shasmi.ports.protocols import VerifiedIdentity

__all__ = [
    "accept_invitation",
    "member_org",
    "provision_user",
    "session_get",
    "session_insert",
    "session_revoke",
    "session_revoke_user",
    "session_set_auth",
    "session_touch",
    "sign_up_company",
    "step_up_settings",
    "support_grant_for",
    "user_by_sub",
]  # fmt: skip

_BY_SUB = text("SELECT user_id FROM shasmi.user_identities WHERE idp_subject = :sub AND deleted_at IS NULL")
_PROVISION = text("SELECT shasmi_priv.provision_user(:id, :name)")
_MEMBER_ORG = text("SELECT shasmi_priv.member_org(:code)")
_SIGN_UP = text("SELECT shasmi_priv.sign_up_company(:id, :name, :currency, :code)")
_ACCEPT = text("SELECT shasmi_priv.accept_invitation(:hash)")
_SUPPORT_GRANT = text("SELECT grant_id, org_id, scope, expires_at FROM shasmi_priv.support_grant_for(:code)")
_INSERT = text("""
INSERT INTO shasmi_priv.auth_sessions
       (id, user_id, org_id, idp_session_id, aal, device_id, created_at, last_seen_at, idle_expires_at,
        absolute_expires_at, amr, authenticated_at, factor_verified_at, mfa_trusted_until, actor_kind,
        support_grant_id, support_reason)
VALUES (:id, :user_id, :org_id, :idp_session_id, :aal, :device_id, :now, :now, :idle, :absolute,
        CAST(:amr AS text[]), :authenticated_at, :factor_verified_at, :mfa_trusted_until, :actor_kind,
        :support_grant_id, :support_reason)
""")
_GET = text("""
SELECT id, user_id, org_id, idp_session_id, aal, device_id, created_at, last_seen_at, idle_expires_at,
       absolute_expires_at, revoked_at, amr, authenticated_at, factor_verified_at, mfa_trusted_until,
       actor_kind, support_grant_id, support_reason
  FROM shasmi_priv.auth_sessions WHERE id = :id
""")
_TOUCH = text(
    "UPDATE shasmi_priv.auth_sessions SET last_seen_at = :now, idle_expires_at = :idle WHERE id = :id"
)
_SET_AUTH = text(
    "UPDATE shasmi_priv.auth_sessions SET aal = :aal, amr = CAST(:amr AS text[]), "
    "authenticated_at = :at, idp_session_id = :idp, "
    "factor_verified_at = coalesce(:factor, factor_verified_at) WHERE id = :id AND revoked_at IS NULL"
)
_ORG_MFA = text(
    "SELECT step_up_minutes, mfa_trusted_device_days FROM shasmi.org_settings WHERE org_id = :org"
)
_REVOKE = text("UPDATE shasmi_priv.auth_sessions SET revoked_at = :now WHERE id = :id AND revoked_at IS NULL")
_REVOKE_USER = text(
    "UPDATE shasmi_priv.auth_sessions SET revoked_at = :now "
    "WHERE user_id = :user AND revoked_at IS NULL RETURNING id"
)


def _uuid(s: Session, stmt: TextClause, params: dict[str, Any]) -> UUID | None:
    v = s.execute(stmt, params).scalar_one_or_none()
    return UUID(str(v)) if v else None


def user_by_sub(s: Session, sub: str) -> UUID | None:
    """The user linked to a verified token subject (RLS: only the caller's own identity is visible)."""
    return _uuid(s, _BY_SUB, {"sub": sub})


def provision_user(s: Session, user_id: UUID, name: str) -> None:
    """First sign-in: create the user and identity from the bound sub and email (never an email argument)."""
    s.execute(_PROVISION, {"id": user_id, "name": name})


def member_org(s: Session, code: str) -> UUID | None:
    """The org with this company code if the bound user is an active member of it, else None (0011)."""
    return _uuid(s, _MEMBER_ORG, {"code": code})


def sign_up_company(s: Session, org: UUID, name: str, currency: str, code: str) -> str | None:
    """Create a company with this code and make the bound user its first Owner (0016); None if the code
    is taken."""
    v = s.execute(_SIGN_UP, {"id": org, "name": name, "currency": currency, "code": code}).scalar_one()
    return str(v) if v else None


def accept_invitation(s: Session, token_hash: bytes) -> str | None:
    """Join the company of an open invitation for the bound email; its company code, or None (0016)."""
    v = s.execute(_ACCEPT, {"hash": token_hash}).scalar_one()
    return str(v) if v else None


def support_grant_for(s: Session, code: str) -> dict[str, Any] | None:
    """The bound user's live support grant for the company with this code (0016), or None."""
    return first_row(s, _SUPPORT_GRANT, {"code": code})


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


def session_set_auth(s: Session, sid: UUID, identity: VerifiedIdentity, at: datetime) -> None:
    """Take a refreshed token's level, methods, proof time and Supabase session (MFA verify, unenrol)."""
    params = {"aal": identity.aal, "amr": list(identity.amr), "idp": identity.session_id,
              "factor": min(identity.factor_at, at) if identity.factor_at else None}  # fmt: skip
    s.execute(_SET_AUTH, params | {"id": sid, "at": at})


def step_up_settings(s: Session, org: UUID) -> tuple[int, int]:
    """(step_up_minutes, mfa_trusted_device_days) of the bound org; defaults when unreadable."""
    row = s.execute(_ORG_MFA, {"org": org}).first()
    return (int(row.step_up_minutes), int(row.mfa_trusted_device_days)) if row else (15, 0)
