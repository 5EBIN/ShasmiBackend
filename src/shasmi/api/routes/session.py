"""Sign-in, the current session and sign-out (the browser holds only the HttpOnly session cookie).

Sign-in exchanges a Supabase access token, verified once by the identity port, for a server session.
The token is never accepted again. These routes are org-less, so they carry no permission key:
there is nothing yet to authorise, and each handler checks the session itself.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request, Response
from pydantic import Field

from shasmi.api.routes._http import IDEMPOTENT, router
from shasmi.api.types import StrictModel
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform.authz import public_route
from shasmi.platform.http import (
    SESSION_COOKIE,
    Platform,
    _platform,
    check_csrf,
    clear_session_cookie,
    csrf_token,
    set_session_cookie,
)
from shasmi.platform.sessions import SessionInfo, unsign_session_id

__all__ = ["SessionOut", "SignIn", "live_session", "routes"]

routes = router("session", "none")


class SignIn(StrictModel):
    """A Supabase access token from the sign-in the client just completed."""

    access_token: Annotated[
        str,
        Field(min_length=20, max_length=8192, pattern=r"^[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+$"),
    ]


class SessionOut(StrictModel):
    """The caller's session. Send `csrf_token` back in X-CSRF-Token on every write."""

    user_id: UUID
    aal: str
    csrf_token: str
    started_at: datetime


def live_session(request: Request) -> SessionInfo:
    """Dependency: the caller's live session (401 when signed out or expired); no org, no CSRF."""
    p = _platform(request)
    sid = unsign_session_id(p.settings.session_secret, request.cookies.get(SESSION_COOKIE))
    return p.sessions.check(sid)


def _out(p: Platform, info: SessionInfo, token: str | None = None) -> SessionOut:
    return SessionOut(
        user_id=info.user_id,
        aal="aal2" if info.aal == "aal2" else "aal1",
        csrf_token=token or csrf_token(p.settings.session_secret, info.id),
        started_at=info.created_at,
    )


@routes.post("/session", status_code=201, openapi_extra=IDEMPOTENT)
@public_route("sign-in: exchanges a verified Supabase token for a session; no org data")
def sign_in(body: SignIn, request: Request, response: Response) -> SessionOut:
    """Start a session from a Supabase access token (login CSRF: cross-site requests are refused)."""
    if request.headers.get("sec-fetch-site", "same-origin") == "cross-site":
        raise ShasmiError(ProblemType.AUTHZ_DENIED, "Cross-site request refused")
    p = _platform(request)
    identity = request.app.state.adapters.identity.verify(body.access_token)
    info = p.sessions.start(identity)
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
