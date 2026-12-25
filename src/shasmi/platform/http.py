"""FastAPI glue for the platform: caller from the session cookie, CSRF, client IP, and require().

Routes (T4) use:
    auth: Authorized = require("ipc.certify", project="project_id")      # reads, in one transaction
    caller: Caller = require("variation.raise", project="project_id", hold=False)  # writes: then bus.dispatch
The org always comes from the `{org_id}` path parameter (AU-05), never from a header or the body.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network, ip_address
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, FastAPI, Request, Response

from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform.authz.decide import Decision
from shasmi.platform.authz.grants import Resource
from shasmi.platform.envelope import ActorKind
from shasmi.platform.sessions import SessionInfo, SessionStore, sign_session_id, sign_trust, unsign_session_id
from shasmi.platform.uow import Caller, Runtime, UnitOfWork

__all__ = [
    "CSRF_HEADER",
    "MFA_TRUST_COOKIE",
    "SESSION_COOKIE",
    "Authorized",
    "HttpSettings",
    "Platform",
    "check_csrf",
    "clear_session_cookie",
    "client_ip",
    "csrf_token",
    "current_caller",
    "install",
    "require",
    "set_session_cookie",
    "set_trust_cookie",
]

SESSION_COOKIE = "__Host-shasmi_session"  # __Host-: Secure, Path=/, no Domain (RFC 6265bis)
CSRF_HEADER = "X-CSRF-Token"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
Network = IPv4Network | IPv6Network


@dataclass(frozen=True, slots=True)
class HttpSettings:
    """Deployment settings. `trusted_proxies`: the load balancer subnets; empty on the desktop sidecar."""

    session_secret: bytes
    trusted_proxies: tuple[Network, ...] = ()
    session_max_age: int = 12 * 3600


@dataclass(frozen=True, slots=True)
class Platform:
    """What the app keeps in `app.state.platform`."""

    runtime: Runtime
    sessions: SessionStore
    settings: HttpSettings


def install(app: FastAPI, platform: Platform) -> None:
    """Attach the platform to an app (the app factory calls this once)."""
    if len(platform.settings.session_secret) < 32:
        raise ValueError("session_secret must be at least 32 bytes")
    app.state.platform = platform


def _platform(request: Request) -> Platform:
    p = getattr(request.app.state, "platform", None)
    if not isinstance(p, Platform):
        raise RuntimeError("platform not installed on this app")
    return p


def client_ip(request: Request, trusted: Sequence[Network]) -> IPv4Address | IPv6Address | None:
    """The client address: X-Forwarded-For is read only when the direct peer is a trusted proxy, and then
    the right-most hop that isn't one of ours wins (a client can prepend anything; MDN X-Forwarded-For)."""
    peer = request.client.host if request.client else None
    try:
        addr = ip_address(peer) if peer else None
    except ValueError:
        return None
    if addr is None or not any(addr in n for n in trusted):
        return addr
    hops = [h.strip() for h in request.headers.get("x-forwarded-for", "").split(",") if h.strip()]
    for hop in reversed(hops):
        try:
            a = ip_address(hop)
        except ValueError:
            return None
        if not any(a in n for n in trusted):
            return a
    return addr


def csrf_token(secret: bytes, sid: UUID) -> str:
    """Per-session CSRF token (synchronizer pattern, derived): the web app sends it back in X-CSRF-Token."""
    return hmac.new(secret, b"csrf:" + sid.bytes, hashlib.sha256).hexdigest()


def check_csrf(request: Request, secret: bytes, sid: UUID) -> None:
    """Unsafe methods need the session's token and must not come from another site (OWASP CSRF)."""
    if request.method in SAFE_METHODS:
        return
    if request.headers.get("sec-fetch-site", "same-origin") == "cross-site":
        raise ShasmiError(ProblemType.AUTHZ_DENIED, "Cross-site request refused")
    sent = request.headers.get(CSRF_HEADER, "")
    if not hmac.compare_digest(sent, csrf_token(secret, sid)):
        raise ShasmiError(ProblemType.AUTHZ_DENIED, "Missing or wrong CSRF token")


def set_session_cookie(response: Response, settings: HttpSettings, info: SessionInfo) -> str:
    """Set the session cookie after sign-in; returns the CSRF token for the client."""
    response.set_cookie(
        key="__Host-shasmi_session",  # literal: the auth gate reads the cookie name (equals SESSION_COOKIE)
        value=sign_session_id(settings.session_secret, info.id),
        max_age=settings.session_max_age,
        path="/",
        httponly=True,
        secure=True,
        samesite="lax",
    )
    return csrf_token(settings.session_secret, info.id)


MFA_TRUST_COOKIE = "__Host-shasmi_mfa_trust"  # a device where this person entered a code (0015)


def set_trust_cookie(response: Response, settings: HttpSettings, info: SessionInfo, issued: datetime) -> None:
    """After a code on a company that trusts devices: remember this device for its days (HttpOnly, signed)."""
    if info.org_id is None or info.trust_days <= 0 or info.aal != "aal2":
        return
    response.set_cookie(
        key="__Host-shasmi_mfa_trust",  # literal, like the session cookie (equals MFA_TRUST_COOKIE)
        value=sign_trust(settings.session_secret, info.user_id, info.org_id, issued),
        max_age=info.trust_days * 86400,
        path="/",
        httponly=True,
        secure=True,
        samesite="lax",
    )


def clear_session_cookie(response: Response) -> None:
    """Remove the session cookie on sign-out."""
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, secure=True, samesite="lax")


def _org_from_path(request: Request) -> UUID:
    raw = request.path_params.get("org_id")
    try:
        return UUID(str(raw))
    except ValueError:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found") from None


def current_caller(request: Request) -> Caller:
    """Dependency: verified session -> CSRF -> Caller for the org in the path. A session opens only the
    org it was signed in for (0011): any other org in the path is 404, as if it didn't exist. Membership
    is checked again when the unit of work opens; nothing here trusts the client for the org or role."""
    p = _platform(request)
    secret = p.settings.session_secret
    sid = unsign_session_id(secret, request.cookies.get(SESSION_COOKIE))
    info = p.sessions.check(sid)
    org = _org_from_path(request)
    if info.org_id is None or org != info.org_id:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    check_csrf(request, secret, info.id)
    support = info.actor_kind == "SUPPORT"
    if support and info.aal != "aal2":  # support staff work only with their authenticator code (0016)
        raise ShasmiError(ProblemType.AUTHZ_STEP_UP, "Support access needs your authenticator code")
    return Caller(
        org_id=org,
        user_id=info.user_id,
        kind=ActorKind.SUPPORT if support else ActorKind.USER,
        aal="aal2" if info.aal == "aal2" else "aal1",
        session_id=info.id,
        device_id=info.device_id,
        device_registered=info.device_id is not None,
        client_ip=client_ip(request, p.settings.trusted_proxies),
        request_id=getattr(request.state, "request_id", None),
        factor_verified_at=info.factor_verified_at,
        mfa_trusted=info.mfa_trusted_until is not None and p.sessions.now() < info.mfa_trusted_until,
    )


@dataclass(frozen=True, slots=True)
class Authorized:
    """A passed check: the open unit of work (reads), the decision (field classes) and the resource."""

    uow: UnitOfWork
    decision: Decision
    resource: Resource
    extra: dict[str, Any] = field(default_factory=dict)


def _path_uuid(request: Request, name: str) -> UUID:
    try:
        return UUID(str(request.path_params[name]))
    except (KeyError, ValueError):
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found") from None


def _resource(
    uow: UnitOfWork, request: Request, project: str | None, package: str | None, bill: str | None
) -> Resource:
    if package:
        return uow.package(_path_uuid(request, package))
    if bill:
        return uow.bill(_path_uuid(request, bill))
    if project:
        return uow.project(_path_uuid(request, project))
    return Resource(uow.caller.org_id)


def require(
    key: str,
    *,
    project: str | None = None,
    package: str | None = None,
    bill: str | None = None,
    hold: bool = True,
) -> Any:
    """Route dependency checking `key` on the resource named by a path parameter (RB-01, RB-06).

    hold=True yields `Authorized` with the transaction open for the route's reads (rolled back and
    closed afterwards; reads never commit). hold=False checks, closes, and yields the `Caller` for a
    command, which `CommandBus.dispatch` checks again inside its own transaction.
    """

    def dependency(
        request: Request, caller: Annotated[Caller, Depends(current_caller)]
    ) -> Iterator[Authorized | Caller]:
        rt = _platform(request).runtime
        with UnitOfWork(rt, caller) as uow:
            resource = _resource(uow, request, project, package, bill)
            decision = uow.require(key, resource)
            if hold:
                yield Authorized(uow, decision, resource)
                return
        yield caller

    dependency.__shasmi_permission__ = key  # type: ignore[attr-defined]  # read by contract tests / registry
    return Depends(dependency)
