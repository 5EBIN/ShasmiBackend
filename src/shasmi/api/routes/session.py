"""Sign-in, the current session and sign-out (the browser holds only the HttpOnly session cookie).

Sign-in exchanges a Supabase access token, verified once by the identity port, for a server session.
The token is never accepted again. Each session is for one company (its code in the sign-in), and
opens no other company's routes (migration 0011). These routes are org-less, so they carry no permission key:
there is nothing yet to authorise, and each handler checks the session itself.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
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

__all__ = ["SessionOut", "SessionRefresh", "SignIn", "live_session", "routes"]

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
    )


@routes.post("/session", status_code=201, openapi_extra=IDEMPOTENT)
@public_route("sign-in: exchanges a verified Supabase token for a session; no org data")
def sign_in(body: SignIn, request: Request, response: Response) -> SessionOut:
    """Start a session from a Supabase access token (login CSRF: cross-site requests are refused)."""
    if request.headers.get("sec-fetch-site", "same-origin") == "cross-site":
        raise ShasmiError(ProblemType.AUTHZ_DENIED, "Cross-site request refused")
    p = _platform(request)
    identity = request.app.state.adapters.identity.verify(body.access_token)
    trust = read_trust(p.settings.session_secret, request.cookies.get(MFA_TRUST_COOKIE))
    info = p.sessions.start(identity, company=body.company, trust=trust)
    token = set_session_cookie(response, p.settings, info)
    set_trust_cookie(response, p.settings, info, p.sessions.now())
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
    if request.headers.get("sec-fetch-site", "same-origin") == "cross-site":
        raise ShasmiError(ProblemType.AUTHZ_DENIED, "Cross-site request refused")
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
