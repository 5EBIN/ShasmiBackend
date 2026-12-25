"""Server-side sessions (auth checklist AU-23, AT-2, AT-3; stack fix: HttpOnly cookie, server session check).

The browser holds only an opaque, signed session id in a `__Host-` HttpOnly cookie; the Supabase token
is verified once at sign-in and never accepted by the API afterwards. Every request checks the row:
revoked, idle expiry or absolute expiry each end the session on the next request.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy.orm import Session, sessionmaker

from shasmi.adapters.db import session_repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform.db.tenancy import bind_identity, bind_tenant
from shasmi.platform.ids import new_id
from shasmi.ports.protocols import ClockPort, VerifiedIdentity

__all__ = ["SessionInfo", "SessionPolicy", "SessionStore", "sign_session_id", "unsign_session_id"]


@dataclass(frozen=True, slots=True)
class SessionPolicy:
    """Timeouts (org_settings defaults: 60 min idle, 12 h absolute; OWASP session management)."""

    idle: timedelta = timedelta(minutes=60)
    absolute: timedelta = timedelta(hours=12)


@dataclass(frozen=True, slots=True)
class SessionInfo:
    """A live session."""

    id: UUID
    user_id: UUID
    aal: str
    device_id: UUID | None
    created_at: datetime
    org_id: UUID | None = None  # the one org this session opens (None: org-less, e.g. sign-up)
    authenticated_at: datetime | None = None  # last proof of identity (password, TOTP, SSO): amr's newest
    amr: tuple[str, ...] = ()


def sign_session_id(secret: bytes, sid: UUID) -> str:
    """Cookie value: the id plus an HMAC, so a database read alone can't forge a cookie."""
    mac = hmac.new(secret, sid.bytes, hashlib.sha256).hexdigest()
    return f"{sid}.{mac}"


def unsign_session_id(secret: bytes, value: str | None) -> UUID | None:
    """The session id if the cookie's HMAC is valid, else None."""
    if not value or "." not in value:
        return None
    raw, mac = value.rsplit(".", 1)
    try:
        sid = UUID(raw)
    except ValueError:
        return None
    good = hmac.new(secret, sid.bytes, hashlib.sha256).hexdigest()
    return sid if hmac.compare_digest(good, mac) else None


def _unauthenticated() -> ShasmiError:
    return ShasmiError(ProblemType.AUTHN_REQUIRED, "Sign-in required")


class SessionStore:
    """Start, check and end sessions. Each call runs in its own short transaction."""

    def __init__(
        self, sessions: sessionmaker[Session], clock: ClockPort, policy: SessionPolicy | None = None
    ) -> None:
        self._sessions, self._clock, self._policy = sessions, clock, policy or SessionPolicy()

    def start(
        self, identity: VerifiedIdentity, *, company: str | None = None, device_id: UUID | None = None
    ) -> SessionInfo:
        """After the BFF verified the Supabase token: find or provision the user by `sub`, open a session
        for the one company named by its code (0011). Not a member of it, or no such company: 403, the
        same answer either way. Without a company the session opens no org route."""
        now = self._clock.now()
        with self._sessions.begin() as s:
            bind_identity(s, sub=identity.subject, email=identity.email)
            user = session_repo.user_by_sub(s, identity.subject)
            if user is None:
                user = new_id()
                session_repo.provision_user(s, user, identity.email.split("@", 1)[0][:80] or "user")
            org = None
            if company is not None:
                bind_tenant(s, org_id=None, user_id=user, sub=identity.subject, email=identity.email)
                org = session_repo.member_org(s, company)
                if org is None:
                    raise ShasmiError(ProblemType.AUTHZ_DENIED, "You can't sign in to this company")
            sid = UUIDv4()
            absolute = now + self._policy.absolute
            proved = _proved(identity, now)
            session_repo.session_insert(
                s,
                {"id": sid, "user_id": user, "org_id": org, "idp_session_id": identity.session_id,
                 "aal": identity.aal, "device_id": device_id, "now": now, "idle": now + self._policy.idle,
                 "absolute": absolute, "amr": list(identity.amr), "authenticated_at": proved},
            )  # fmt: skip
        return SessionInfo(sid, user, identity.aal, device_id, now, org, proved, identity.amr)

    def refresh(self, sid: UUID | None, identity: VerifiedIdentity) -> SessionInfo:
        """After an MFA verify, enrol or unenrol: take the new token's aal, amr and proof time (auth audit
        item 10: the BFF refreshes right after factor changes, so aal drops at once after an unenrol).
        The token must be for the same person and the same Supabase session; otherwise 401."""
        info = self.check(sid)
        now = self._clock.now()
        with self._sessions.begin() as s:
            bind_identity(s, sub=identity.subject, email=identity.email)
            row = session_repo.session_get(s, info.id)
            same = (
                row is not None
                and session_repo.user_by_sub(s, identity.subject) == info.user_id
                and row["idp_session_id"] == identity.session_id
            )
            if not same:
                raise _unauthenticated()
            proved = _proved(identity, now)
            session_repo.session_set_auth(s, info.id, identity.aal, list(identity.amr), proved)
        return replace(info, aal=identity.aal, authenticated_at=proved, amr=identity.amr)

    def check(self, sid: UUID | None) -> SessionInfo:
        """The live session, sliding its idle expiry; 401 if missing, revoked or expired."""
        if sid is None:
            raise _unauthenticated()
        now = self._clock.now()
        with self._sessions.begin() as s:  # the block commits on exit
            row = session_repo.session_get(s, sid)
            live = row is not None and row["revoked_at"] is None
            expired = (
                live
                and row is not None
                and (now >= row["idle_expires_at"] or now >= row["absolute_expires_at"])
            )
            if expired:
                session_repo.session_revoke(s, sid, now)
            elif live and row is not None:
                session_repo.session_touch(
                    s, sid, now, min(now + self._policy.idle, row["absolute_expires_at"])
                )
        if row is None or not live or expired:
            raise _unauthenticated()
        return SessionInfo(
            row["id"], row["user_id"], row["aal"], row["device_id"], row["created_at"], row["org_id"],
            row["authenticated_at"], tuple(row["amr"] or ()),
        )  # fmt: skip

    def end(self, sid: UUID) -> None:
        """Sign out this session."""
        with self._sessions.begin() as s:
            session_repo.session_revoke(s, sid, self._clock.now())

    def end_all(self, user_id: UUID) -> int:
        """Sign out everywhere; returns how many sessions ended."""
        with self._sessions.begin() as s:
            return session_repo.session_revoke_user(s, user_id, self._clock.now())


def _proved(identity: VerifiedIdentity, now: datetime) -> datetime:
    """When the token says they last proved who they are; never later than now."""
    at = identity.authenticated_at or now
    return min(at, now)


def UUIDv4() -> UUID:
    """122 random bits: session ids are bearer secrets, so not time-ordered UUIDv7 (OWASP: >= 64 bits)."""
    return UUID(bytes=secrets.token_bytes(16), version=4)
