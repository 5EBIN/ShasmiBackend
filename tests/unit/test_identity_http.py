"""Supabase JWT verification (AU-01), cookie signing, CSRF and client IP from the trusted proxy only."""

from __future__ import annotations

import json
import time
import uuid
from ipaddress import ip_address, ip_network
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from jwt import PyJWKClient
from jwt.algorithms import ECAlgorithm
from starlette.requests import Request as R
from starlette.testclient import TestClient

from shasmi.adapters.identity.supabase import SupabaseJwtVerifier
from shasmi.core.problems import ShasmiError
from shasmi.platform.http import check_csrf, client_ip, csrf_token
from shasmi.platform.sessions import sign_session_id, unsign_session_id

ISS = "https://ref.supabase.co/auth/v1"
KEY = ec.generate_private_key(ec.SECP256R1())
OTHER = ec.generate_private_key(ec.SECP256R1())


class StaticJwks(PyJWKClient):
    def __init__(self, *keys: ec.EllipticCurvePrivateKey) -> None:
        super().__init__("https://example.invalid/jwks", cache_jwk_set=True, lifespan=600)
        self._set = {"keys": []}
        for i, k in enumerate(keys):
            jwk = json.loads(ECAlgorithm.to_jwk(k.public_key()))
            self._set["keys"].append(jwk | {"kid": f"k{i}", "alg": "ES256", "use": "sig"})

    def fetch_data(self) -> Any:
        return self._set


def token(key: Any = KEY, kid: str = "k0", alg: str = "ES256", **over: object) -> str:
    now = int(time.time())
    claims = {"sub": "u-1", "aud": "authenticated", "iss": ISS, "iat": now, "exp": now + 300,
              "session_id": "s-1", "aal": "aal1", "email": "Ann@Example.com"} | over  # fmt: skip
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm=alg, headers={"kid": kid})


@pytest.fixture
def verifier() -> Any:
    return SupabaseJwtVerifier(
        jwks_url="https://example.invalid/jwks", issuer=ISS, jwks_client=StaticJwks(KEY)
    )


def test_valid_token(verifier: Any) -> None:
    ident = verifier.verify(token())
    assert (ident.subject, ident.email, ident.session_id, ident.aal) == (
        "u-1",
        "ann@example.com",
        "s-1",
        "aal1",
    )


@pytest.mark.parametrize(
    "bad",
    [
        token(iss="https://evil.supabase.co/auth/v1"),
        token(aud="anon"),
        token(exp=int(time.time()) - 120),
        token(session_id=None),
        token(aal="aal9"),
        token(key=OTHER),  # signed by a key not in the JWKS
        token(key="a-shared-secret-of-thirty-two-bytes!!", alg="HS256"),  # symmetric: refused
        jwt.encode({"sub": "u-1"}, None, algorithm="none", headers={"kid": "k0"}),
        "not-a-jwt",
    ],
)
def test_refused_tokens(verifier: Any, bad: str) -> None:
    with pytest.raises(ShasmiError):
        verifier.verify(bad)


def test_jwks_must_be_https() -> None:
    with pytest.raises(ValueError):
        SupabaseJwtVerifier(jwks_url="http://x/jwks", issuer=ISS)


def test_session_cookie_signature() -> None:
    secret, sid = b"s" * 32, uuid.uuid4()
    value = sign_session_id(secret, sid)
    assert unsign_session_id(secret, value) == sid
    assert unsign_session_id(b"t" * 32, value) is None
    assert unsign_session_id(secret, f"{uuid.uuid4()}.{value.split('.')[1]}") is None
    assert unsign_session_id(secret, "garbage") is None and unsign_session_id(secret, None) is None


def _app() -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    proxies = (ip_network("10.0.0.0/8"),)
    secret, sid = b"s" * 32, uuid.UUID(int=7)

    @app.api_route("/x", methods=["GET", "POST"])
    def x(request: Request) -> dict[str, str]:
        check_csrf(request, secret, sid)
        return {"ip": str(client_ip(request, proxies))}

    @app.exception_handler(ShasmiError)
    def err(request: Request, exc: ShasmiError) -> Any:
        return JSONResponse({"t": exc.title}, status_code=403)

    return app


def test_csrf_rules() -> None:
    c = TestClient(_app())
    good = csrf_token(b"s" * 32, uuid.UUID(int=7))
    assert c.get("/x").status_code == 200  # safe method
    assert c.post("/x").status_code == 403  # no token
    assert c.post("/x", headers={"X-CSRF-Token": "nope"}).status_code == 403
    assert c.post("/x", headers={"X-CSRF-Token": good, "Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert c.post("/x", headers={"X-CSRF-Token": good, "Sec-Fetch-Site": "same-origin"}).status_code == 200


def test_client_ip_only_from_trusted_proxy() -> None:
    def req(peer: str, xff: str | None) -> R:
        headers = [(b"x-forwarded-for", xff.encode())] if xff else []
        return R({"type": "http", "client": (peer, 1), "headers": headers, "method": "GET", "path": "/"})

    trusted = (ip_network("10.0.0.0/8"),)
    assert client_ip(req("203.0.113.5", "1.2.3.4"), trusted) == ip_address("203.0.113.5")  # spoof ignored
    assert client_ip(req("10.0.0.2", "6.6.6.6, 198.51.100.9"), trusted) == ip_address("198.51.100.9")
    assert client_ip(req("10.0.0.2", "198.51.100.9, 10.0.0.3"), trusted) == ip_address("198.51.100.9")
    assert client_ip(req("10.0.0.2", "junk"), trusted) is None
    assert client_ip(req("10.0.0.2", None), trusted) == ip_address("10.0.0.2")
