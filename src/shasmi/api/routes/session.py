"""Sign-in, the current session and sign-out (the browser holds only the HttpOnly session cookie).

Sign-in exchanges a Supabase access token, verified once by the identity port, for a server session.
The token is never accepted again. Each session is for one company (its code in the sign-in), and
opens no other company's routes (migration 0011). These routes are org-less, so they carry no permission key:
there is nothing yet to authorise, and each handler checks the session itself.
"""

from __future__ import annotations

import hashlib
import secrets
import unicodedata
from collections.abc import Iterator
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, Request, Response
from pydantic import BeforeValidator, Field

from shasmi.api.routes._http import IDEMPOTENT, router
from shasmi.api.types import StrictModel
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform.authz import public_route
from shasmi.platform.http import (
    MFA_TRUST_COOKIE,
    SESSION_COOKIE,
    Platform,
    _platform,
    check_csrf,
    clear_session_cookie,
    csrf_token,
    set_session_cookie,
    set_trust_cookie,
)
from shasmi.platform.sessions import SessionInfo, read_trust, unsign_session_id

__all__ = [
    "InvitationAccept",
    "SessionOut",
    "SessionRefresh",
    "SignIn",
    "SignUp",
    "SignedUp",
    "SupportSignIn",
    "company_codes",
    "live_session",
    "routes",
]

routes = router("session", "none")


CompanyCode = Annotated[
    str,
    BeforeValidator(lambda v: v.lower() if isinstance(v, str) else v),
    Field(
        min_length=2,
        max_length=63,
        pattern=r"^[a-z0-9][a-z0-9-]{0,61}[a-z0-9]$",
        description="The company's code: its subdomain on the web, typed on the desktop app",
    ),
]


AccessToken = Annotated[
    str,
    Field(min_length=20, max_length=8192, pattern=r"^[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+$"),
]


class SignIn(StrictModel):
    """A Supabase access token from the sign-in the client just completed, and the one company to open.
    A person in two companies signs in to each separately; an unknown company and one you're not in get
    the same 403."""

    company: CompanyCode
    access_token: AccessToken


class SessionRefresh(StrictModel):
    """The new Supabase access token right after an MFA verify, enrol or unenrol in this same sign-in."""

    access_token: AccessToken


class SignUp(StrictModel):
    """Start a new company: the Supabase token of the person signing up (they become its first Owner)
    and the company's name and currency. Shasmi issues the company code."""

    access_token: AccessToken
    company_name: Annotated[str, Field(min_length=2, max_length=120)]
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$", description="ISO 4217 code, like AED")]


class InvitationAccept(StrictModel):
    """Join the company that invited you: your Supabase token (same email as the invitation) and the
    invitation's one-time token."""

    access_token: AccessToken
    invitation_token: Annotated[str, Field(min_length=20, max_length=200, pattern=r"^[A-Za-z0-9_\-]+$")]


class SupportSignIn(StrictModel):
    """Shasmi support signs in to one company that granted access, with the authenticator code (aal2)
    and the reason for this visit (shown in the company's audit trail)."""

    company: CompanyCode
    access_token: AccessToken
    reason: Annotated[str, Field(min_length=5, max_length=500)]


class SessionOut(StrictModel):
    """The caller's session. Send `csrf_token` back in X-CSRF-Token on every write."""

    user_id: UUID
    org_id: UUID | None = None  # the one company this session opens; every other org in a path is 404
    aal: str
    csrf_token: str
    started_at: datetime
    authenticated_at: datetime | None = None  # last password, TOTP or SSO proof (admin changes: <= 15 min)
    amr: list[str] = Field(default_factory=list)  # methods proven in this sign-in: ["password", "totp"]
    factor_verified_at: datetime | None = None  # last authenticator code (admin changes need one recently)
    mfa_trusted: bool = False  # this device is trusted for the company MFA rule, so no code at sign-in
    actor_kind: Literal["USER", "SUPPORT"] = "USER"  # SUPPORT: Shasmi support under the company's grant
    expires_at: datetime | None = None  # when this session ends at the latest (support: the grant's end)


class SignedUp(SessionOut):
    """The session for the company just created or joined, and its company code to sign in with."""

    company_code: str


def live_session(request: Request) -> SessionInfo:
    """Dependency: the caller's live session (401 when signed out or expired); no org, no CSRF."""
    p = _platform(request)
    sid = unsign_session_id(p.settings.session_secret, request.cookies.get(SESSION_COOKIE))
    return p.sessions.check(sid)


def _out(p: Platform, info: SessionInfo, token: str | None = None) -> SessionOut:
    return SessionOut(
        user_id=info.user_id,
        org_id=info.org_id,
        aal="aal2" if info.aal == "aal2" else "aal1",
        csrf_token=token or csrf_token(p.settings.session_secret, info.id),
        started_at=info.created_at,
        authenticated_at=info.authenticated_at,
        amr=list(info.amr),
        factor_verified_at=info.factor_verified_at,
        mfa_trusted=info.mfa_trusted_until is not None and p.sessions.now() < info.mfa_trusted_until,
        actor_kind="SUPPORT" if info.actor_kind == "SUPPORT" else "USER",
        expires_at=info.expires_at,
    )


def _no_cross_site(request: Request) -> None:
    if request.headers.get("sec-fetch-site", "same-origin") == "cross-site":
        raise ShasmiError(ProblemType.AUTHZ_DENIED, "Cross-site request refused")


def _base_letter(c: str) -> str:
    """The ASCII letter under an accented Latin one (É -> E), else the character, or "" if not ASCII."""
    if c.isascii():
        return c
    parts = unicodedata.decomposition(c).split()
    base = chr(int(parts[0], 16)) if parts and not parts[0].startswith("<") else ""
    return base if base.isascii() else ""


def company_codes(name: str, tries: int = 8) -> Iterator[str]:
    """Company codes to try for a new company: its name as a DNS label (a-z, 0-9, inner hyphens, at
    most 30 characters) plus 4 random characters, so a code is never chosen to probe for another."""
    ascii_name = "".join(_base_letter(c) for c in name).lower()
    words = "".join(c if c.isalnum() else "-" for c in ascii_name).split("-")
    base = "-".join(w for w in words if w)[:30].strip("-") or "company"
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"  # no 0/o or 1/l/i: codes are typed on the desktop
    for _ in range(tries):
        yield f"{base}-{''.join(secrets.choice(alphabet) for _ in range(4))}"


@routes.post("/session", status_code=201, openapi_extra=IDEMPOTENT)
@public_route("sign-in: exchanges a verified Supabase token for a session; no org data")
def sign_in(body: SignIn, request: Request, response: Response) -> SessionOut:
    """Start a session from a Supabase access token (login CSRF: cross-site requests are refused)."""
    _no_cross_site(request)
    p = _platform(request)
    identity = request.app.state.adapters.identity.verify(body.access_token)
    trust = read_trust(p.settings.session_secret, request.cookies.get(MFA_TRUST_COOKIE))
    info = p.sessions.start(identity, company=body.company, trust=trust)
    token = set_session_cookie(response, p.settings, info)
    set_trust_cookie(response, p.settings, info, p.sessions.now())
    response.headers["Cache-Control"] = "no-store"
    return _out(p, info, token)


@routes.post("/companies", status_code=201, openapi_extra=IDEMPOTENT)
@public_route("sign-up: creates a company for the verified person and opens it; no other org data")
def sign_up(body: SignUp, request: Request, response: Response) -> SignedUp:
    """Create a company (you become its Owner), get its company code and a session for it."""
    _no_cross_site(request)
    p = _platform(request)
    identity = request.app.state.adapters.identity.verify(body.access_token)
    info, code = p.sessions.sign_up(
        identity,
        name=body.company_name.strip(),
        currency=body.currency,
        codes=company_codes(body.company_name),
    )
    token = set_session_cookie(response, p.settings, info)
    response.headers["Cache-Control"] = "no-store"
    return SignedUp(**_out(p, info, token).model_dump(), company_code=code)


@routes.post("/invitations/accept", openapi_extra=IDEMPOTENT)
@public_route("joins the company of a valid invitation for the verified email; no other org data")
def accept_invitation(body: InvitationAccept, request: Request, response: Response) -> SignedUp:
    """Accept an invitation (single use, same email) and get a session for that company and its code."""
    _no_cross_site(request)
    p = _platform(request)
    identity = request.app.state.adapters.identity.verify(body.access_token)
    info, code = p.sessions.join(identity, hashlib.sha256(body.invitation_token.encode()).digest())
    token = set_session_cookie(response, p.settings, info)
    response.headers["Cache-Control"] = "no-store"
    return SignedUp(**_out(p, info, token).model_dump(), company_code=code)


@routes.post("/session/support", status_code=201, openapi_extra=IDEMPOTENT)
@public_route("support sign-in: a live grant from that company and aal2 are checked in the handler")
def support_sign_in(body: SupportSignIn, request: Request, response: Response) -> SessionOut:
    """Shasmi support: open the one company whose Owner granted access, until the grant ends."""
    _no_cross_site(request)
    p = _platform(request)
    identity = request.app.state.adapters.identity.verify(body.access_token)
    info = p.sessions.start_support(identity, company=body.company, reason=body.reason.strip())
    token = set_session_cookie(response, p.settings, info)
    response.headers["Cache-Control"] = "no-store"
    return _out(p, info, token)


@routes.get("/session")
@public_route("the caller's own session; the cookie is checked in the handler, no org data")
def current_session(
    request: Request, response: Response, info: Annotated[SessionInfo, Depends(live_session)]
) -> SessionOut:
    """The live session and its CSRF token (401 when signed out or expired)."""
    response.headers["Cache-Control"] = "no-store"
    return _out(_platform(request), info)


@routes.post("/session/refresh", openapi_extra=IDEMPOTENT)
@public_route("updates the caller's own session from a newer token of the same sign-in; no org data")
def refresh_session(
    body: SessionRefresh,
    request: Request,
    response: Response,
    info: Annotated[SessionInfo, Depends(live_session)],
) -> SessionOut:
    """Take the second factor's new token (aal2 after verify, aal1 after an unenrol). The token must be for
    the same person and the same Supabase sign-in, or the answer is 401."""
    _no_cross_site(request)
    p = _platform(request)
    check_csrf(request, p.settings.session_secret, info.id)
    identity = request.app.state.adapters.identity.verify(body.access_token)
    response.headers["Cache-Control"] = "no-store"
    fresh = p.sessions.refresh(info.id, identity)
    if identity.factor_at is not None:  # a code was just entered on this device
        set_trust_cookie(response, p.settings, fresh, p.sessions.now())
    return _out(p, fresh)


class SignedOut(StrictModel):
    """Sign-out result."""

    signed_out: bool


@routes.post("/session/sign-out", openapi_extra=IDEMPOTENT)
@public_route("ends the caller's own session; cookie and CSRF token are checked in the handler")
def sign_out(
    request: Request, response: Response, info: Annotated[SessionInfo, Depends(live_session)]
) -> SignedOut:
    """End this session (safe to repeat)."""
    p = _platform(request)
    check_csrf(request, p.settings.session_secret, info.id)
    p.sessions.end(info.id)
    clear_session_cookie(response)
    return SignedOut(signed_out=True)
