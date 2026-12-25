"""Server-side sessions (auth checklist AU-23, AT-2, AT-3; stack fix: HttpOnly cookie, server session check).

The browser holds only an opaque, signed session id in a `__Host-` HttpOnly cookie; the Supabase token
is verified once at sign-in and never accepted by the API afterwards. Every request checks the row:
revoked, idle expiry or absolute expiry each end the session on the next request.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.orm import Session, sessionmaker

from shasmi.adapters.db import session_repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform import audit
from shasmi.platform.audit import AuditEntry
from shasmi.platform.db.tenancy import bind_identity, bind_tenant
from shasmi.platform.envelope import ActorKind
from shasmi.platform.ids import new_id
from shasmi.ports.protocols import ClockPort, VerifiedIdentity

__all__ = [
    "SessionInfo",
    "SessionPolicy",
    "SessionStore",
    "TrustClaim",
    "read_trust",
    "sign_session_id",
    "sign_trust",
    "unsign_session_id",
]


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
    factor_verified_at: datetime | None = None  # last second-factor code: the recent check uses only this
    mfa_trusted_until: datetime | None = None  # signed in on a device trusted for the company MFA rule
    trust_days: int = 0  # the company's trusted-device days (start/refresh only; 0 = off)
    actor_kind: str = "USER"  # SUPPORT: Shasmi support staff under a grant, never a member (0016)
    support_grant_id: UUID | None = None
    support_reason: str | None = None  # the staff member's own reason, given at support sign-in
    expires_at: datetime | None = None  # absolute expiry (a support session never outlives its grant)


@dataclass(frozen=True, slots=True)
class TrustClaim:
    """A verified trust cookie: this person verified a code on this device for this company at `issued`."""

    user_id: UUID
    org_id: UUID
    issued: datetime


def sign_trust(secret: bytes, user: UUID, org: UUID, issued: datetime) -> str:
    """Trust cookie value: user, org and issue time with an HMAC (holds no secret)."""
    body = f"{user}.{org}.{int(issued.timestamp())}"
    mac = hmac.new(secret, b"mfa-trust:" + body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{mac}"


def read_trust(secret: bytes, value: str | None) -> TrustClaim | None:
    """The claim if the cookie's HMAC is valid, else None."""
    parts = (value or "").split(".")
    if len(parts) != 4:
        return None
    body = ".".join(parts[:3])
    good = hmac.new(secret, b"mfa-trust:" + body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(good, parts[3]):
        return None
    try:
        return TrustClaim(UUID(parts[0]), UUID(parts[1]), datetime.fromtimestamp(int(parts[2]), UTC))
    except ValueError:
        return None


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


@dataclass(frozen=True, slots=True)
class Opening:
    """How a session is opened: the device, a trust cookie, or a support grant (id, reason, its end)."""

    device_id: UUID | None = None
    trust: TrustClaim | None = None
    support: tuple[UUID, str, datetime] | None = None


class SessionStore:
    """Start, check and end sessions. Each call runs in its own short transaction."""

    def __init__(
        self, sessions: sessionmaker[Session], clock: ClockPort, policy: SessionPolicy | None = None
    ) -> None:
        self._sessions, self._clock, self._policy = sessions, clock, policy or SessionPolicy()

    def now(self) -> datetime:
        """The session clock (trust windows are compared with it)."""
        return self._clock.now()

    def start(
        self,
        identity: VerifiedIdentity,
        *,
        company: str | None = None,
        device_id: UUID | None = None,
        trust: TrustClaim | None = None,
    ) -> SessionInfo:
        """After the BFF verified the Supabase token: find or provision the user by `sub`, open a session
        for the one company named by its code (0011). Not a member of it, or no such company: 403, the
        same answer either way. Without a company the session opens no org route."""
        with self._sessions.begin() as s:
            user = self._user(s, identity)
            org = None
            if company is not None:
                bind_tenant(s, org_id=None, user_id=user, sub=identity.subject, email=identity.email)
                org = session_repo.member_org(s, company)
                if org is None:
                    raise ShasmiError(ProblemType.AUTHZ_DENIED, "You can't sign in to this company")
            return self._open(s, identity, user, org, Opening(device_id, trust))

    def sign_up(
        self, identity: VerifiedIdentity, *, name: str, currency: str, codes: Iterable[str]
    ) -> tuple[SessionInfo, str]:
        """Create a company for the verified person (its first Owner) with the first free code from
        `codes`, write its first audit event and open a session for it (0016)."""
        with self._sessions.begin() as s:
            user = self._user(s, identity)
            bind_tenant(s, org_id=None, user_id=user, sub=identity.subject, email=identity.email)
            org = new_id()
            for candidate in codes:
                code = session_repo.sign_up_company(s, org, name, currency, candidate)
                if code is not None:
                    break
            else:
                raise ShasmiError(ProblemType.CONFLICT_LOCKED, "Couldn't issue a company code; try again")
            self._audit(
                s, org, AuditEntry("org.created", ActorKind.USER, user, "org", org, {"company_code": code})
            )
            return self._open(s, identity, user, org), code

    def join(self, identity: VerifiedIdentity, token_hash: bytes) -> tuple[SessionInfo, str]:
        """Accept an invitation for the verified email and open a session for that company (0016). A wrong,
        used, withdrawn or expired invitation, or one for another email: the same 403."""
        with self._sessions.begin() as s:
            user = self._user(s, identity)
            bind_tenant(s, org_id=None, user_id=user, sub=identity.subject, email=identity.email)
            code = session_repo.accept_invitation(s, token_hash)
            org = session_repo.member_org(s, code) if code else None
            if code is None or org is None:
                raise ShasmiError(ProblemType.AUTHZ_DENIED, "This invitation can't be used")
            self._audit(s, org, AuditEntry("org.members.joined", ActorKind.USER, user, "member", user))
            return self._open(s, identity, user, org), code

    def start_support(self, identity: VerifiedIdentity, *, company: str, reason: str) -> SessionInfo:
        """Support staff sign in to the one company that granted them access (0016): the authenticator
        code is required, the session ends when the grant does, and the staff member's reason is logged
        in that company's audit trail. No live grant, or no such company: the same 403."""
        if identity.aal != "aal2":
            raise ShasmiError(ProblemType.AUTHZ_STEP_UP, "Support sign-in needs your authenticator code")
        with self._sessions.begin() as s:
            user = self._user(s, identity)
            bind_tenant(s, org_id=None, user_id=user, sub=identity.subject, email=identity.email)
            grant = session_repo.support_grant_for(s, company)
            if grant is None:
                raise ShasmiError(ProblemType.AUTHZ_DENIED, "You can't sign in to this company")
            org, gid = grant["org_id"], grant["grant_id"]
            info = self._open(s, identity, user, org, Opening(support=(gid, reason, grant["expires_at"])))
            detail = {"scope": grant["scope"], "reason": reason}
            entry = AuditEntry("support.session.start", ActorKind.SUPPORT, user, "support_grant", gid, detail)
            self._audit(s, org, entry)
            return info

    def _user(self, s: Session, identity: VerifiedIdentity) -> UUID:
        """The user for this verified `sub`, provisioned on first sign-in."""
        bind_identity(s, sub=identity.subject, email=identity.email)
        user = session_repo.user_by_sub(s, identity.subject)
        if user is None:
            user = new_id()
            session_repo.provision_user(s, user, identity.email.split("@", 1)[0][:80] or "user")
        return user

    def _audit(self, s: Session, org: UUID, entry: AuditEntry) -> None:
        """One audit event in the org being signed up to, joined or supported (bound as that person)."""
        bind_tenant(s, org_id=org, user_id=entry.actor_user_id)
        audit.append(s, org, entry, self._clock.now())

    def _open(
        self,
        s: Session,
        identity: VerifiedIdentity,
        user: UUID,
        org: UUID | None,
        opening: Opening | None = None,
    ) -> SessionInfo:
        """Insert the session row and return it."""
        o = opening or Opening()
        device_id, trust, support = o.device_id, o.trust, o.support
        now = self._clock.now()
        days = 0 if support else self._trust_days(s, identity, user, org)
        trusted = _trusted_until(trust, user, org, days, now)
        sid = UUIDv4()
        absolute = now + self._policy.absolute
        if support is not None:
            absolute = min(absolute, support[2])
        proved, factor = _proved(identity, now), _factor(identity, now)
        kind = "SUPPORT" if support else "USER"
        idle = min(now + self._policy.idle, absolute)
        session_repo.session_insert(
            s,
            {"id": sid, "user_id": user, "org_id": org, "idp_session_id": identity.session_id,
             "aal": identity.aal, "device_id": device_id, "now": now, "idle": idle,
             "absolute": absolute, "amr": list(identity.amr), "authenticated_at": proved,
             "factor_verified_at": factor, "mfa_trusted_until": trusted, "actor_kind": kind,
             "support_grant_id": support[0] if support else None,
             "support_reason": support[1] if support else None},
        )  # fmt: skip
        return SessionInfo(
            sid, user, identity.aal, device_id, now, org, proved, identity.amr, factor, trusted, days,
            kind, support[0] if support else None, support[1] if support else None, absolute,
        )  # fmt: skip

    def _trust_days(self, s: Session, identity: VerifiedIdentity, user: UUID, org: UUID | None) -> int:
        """The company's trusted-device days (bound as the member to read its settings under RLS)."""
        if org is None:
            return 0
        bind_tenant(s, org_id=org, user_id=user, sub=identity.subject, email=identity.email)
        return session_repo.step_up_settings(s, org)[1]

    def refresh(self, sid: UUID | None, identity: VerifiedIdentity) -> SessionInfo:
        """After an MFA verify, enrol or unenrol, or a fresh sign-in to confirm it's you: take the new
        token's aal, amr and proof time (auth audit item 10: the BFF refreshes right after factor changes,
        so aal drops at once after an unenrol). The token must be for the same person; otherwise 401. A
        new Supabase sign-in (password again) replaces the linked Supabase session id."""
        info = self.check(sid)
        now = self._clock.now()
        with self._sessions.begin() as s:
            bind_identity(s, sub=identity.subject, email=identity.email)
            if session_repo.user_by_sub(s, identity.subject) != info.user_id:
                raise _unauthenticated()
            proved, factor = _proved(identity, now), _factor(identity, now)
            session_repo.session_set_auth(s, info.id, identity, proved)
            days = self._trust_days(s, identity, info.user_id, info.org_id)
        return replace(
            info,
            aal=identity.aal,
            authenticated_at=proved,
            amr=identity.amr,
            factor_verified_at=factor or info.factor_verified_at,
            trust_days=days,
        )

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
            row["authenticated_at"], tuple(row["amr"] or ()), row["factor_verified_at"],
            row["mfa_trusted_until"], 0, row["actor_kind"], row["support_grant_id"], row["support_reason"],
            row["absolute_expires_at"],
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


def _factor(identity: VerifiedIdentity, now: datetime) -> datetime | None:
    """When the token says they last entered a second-factor code; never later than now."""
    return min(identity.factor_at, now) if identity.factor_at else None


def _trusted_until(
    trust: TrustClaim | None, user: UUID, org: UUID | None, days: int, now: datetime
) -> datetime | None:
    """Until when this device counts as trusted: the cookie is this person's for this company and the
    company's current days (it may have lowered them) haven't run out since the code was entered."""
    if trust is None or org is None or days <= 0 or (trust.user_id, trust.org_id) != (user, org):
        return None
    until = trust.issued + timedelta(days=days)
    return until if trust.issued <= now < until else None


def UUIDv4() -> UUID:
    """122 random bits: session ids are bearer secrets, so not time-ordered UUIDv7 (OWASP: >= 64 bits)."""
    return UUID(bytes=secrets.token_bytes(16), version=4)
