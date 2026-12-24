"""Supabase Auth JWT verification via the project's JWKS (asymmetric keys).

Pinned: algorithms (ES256, RS256; never HS* or none, never from the token header), issuer
(https://<ref>.supabase.co/auth/v1) and audience ("authenticated"). Required claims: exp, iat, sub,
session_id, aal, email. JWKS are cached at most 10 minutes (auth checklist: JWKS cache <= 10 min,
old keys stay published until every cache has expired). Roles and permissions are never read from
the token (RB-07): grants load per request.
"""

from __future__ import annotations

from datetime import UTC, datetime

import jwt
from jwt import PyJWKClient

from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.ports.protocols import VerifiedIdentity

__all__ = ["ALLOWED_ALGORITHMS", "SupabaseJwtVerifier"]

ALLOWED_ALGORITHMS = ["ES256", "RS256"]
REQUIRED_CLAIMS = ["exp", "iat", "sub", "aud", "iss", "session_id", "aal", "email"]
JWKS_CACHE_SECONDS = 600


class SupabaseJwtVerifier:
    """IdentityPort for Supabase: verify(token) -> VerifiedIdentity or 401."""

    def __init__(
        self, *, jwks_url: str, issuer: str, audience: str = "authenticated", leeway_seconds: int = 30,
        jwks_client: PyJWKClient | None = None,
    ) -> None:  # fmt: skip
        if not jwks_url.startswith("https://") and jwks_client is None:
            raise ValueError("JWKS must be fetched over https")
        self._issuer, self._audience, self._leeway = issuer, audience, leeway_seconds
        self._jwks = jwks_client or PyJWKClient(
            jwks_url, cache_jwk_set=True, lifespan=JWKS_CACHE_SECONDS, timeout=5
        )

    def verify(self, token: str) -> VerifiedIdentity:
        """Verify signature, issuer, audience and expiry; return what the token proves."""
        try:
            key = self._jwks.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                key.key,
                algorithms=ALLOWED_ALGORITHMS,
                issuer=self._issuer,
                audience=self._audience,
                leeway=self._leeway,
                options={"require": REQUIRED_CLAIMS},
            )
        except jwt.PyJWTError as exc:
            raise ShasmiError(ProblemType.AUTHN_REQUIRED, "Sign-in required") from exc
        aal = claims.get("aal")
        sub, sid, email = claims.get("sub"), claims.get("session_id"), claims.get("email")
        if aal not in ("aal1", "aal2") or not all(isinstance(v, str) and v for v in (sub, sid, email)):
            raise ShasmiError(ProblemType.AUTHN_REQUIRED, "Sign-in required")
        return VerifiedIdentity(
            subject=str(sub),
            email=str(email).lower(),
            session_id=str(sid),
            aal=str(aal),
            expires_at=datetime.fromtimestamp(int(claims["exp"]), UTC),
        )
