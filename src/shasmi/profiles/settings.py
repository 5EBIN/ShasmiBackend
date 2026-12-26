"""CLOUD settings from the environment (twelve-factor config). Secrets are read through SecretsPort.

Every remote address must be https/TLS; plain http or no TLS is accepted only on a loopback host (the
local Supabase stack). A DSN must not carry a password: it comes from SHASMI_DB_PASSWORD (a secret),
PGPASSWORD or a pgpass file. Supabase: SHASMI_DB_POOLER=transaction for Supavisor on port 6543, which
turns psycopg's prepared statements off.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from ipaddress import IPv4Network, IPv6Network, ip_address, ip_network
from typing import cast
from urllib.parse import urlsplit

from sqlalchemy.engine import make_url

from shasmi.adapters.cloud.notify import SmtpConfig, TlsMode
from shasmi.adapters.cloud.secrets import EnvSecrets
from shasmi.platform.db.engine import DbConfig

__all__ = ["CloudSettings", "SettingsError", "is_loopback"]


class SettingsError(ValueError):
    """A missing or unsafe setting; the message names the variable."""


def is_loopback(host: str | None) -> bool:
    """localhost, 127.0.0.0/8 or ::1."""
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _need(env: Mapping[str, str], name: str) -> str:
    value = env.get(name, "").strip()
    if not value:
        raise SettingsError(f"{name} is required")
    return value


def _url(env: Mapping[str, str], name: str, *, required: bool = True) -> str | None:
    raw = _need(env, name) if required else env.get(name, "").strip()
    if not raw:
        return None
    parts = urlsplit(raw)
    if parts.scheme != "https" and not (parts.scheme == "http" and is_loopback(parts.hostname)):
        raise SettingsError(f"{name} must be https (http only on a loopback host)")
    return raw.rstrip("/")


def _db(env: Mapping[str, str], prefix: str, secrets: EnvSecrets, app: str) -> DbConfig | None:
    dsn = env.get(f"{prefix}_DSN", "").strip()
    if not dsn:
        return None
    url = make_url(dsn)
    if url.password is not None:
        raise SettingsError(f"{prefix}_DSN must not carry a password; use {prefix}_PASSWORD or PGPASSWORD")
    pooler = env.get(f"{prefix}_POOLER", "direct")
    if pooler not in ("direct", "transaction"):
        raise SettingsError(f"{prefix}_POOLER must be direct or transaction")
    password = secrets.find(f"{prefix}_PASSWORD")
    return DbConfig(
        dsn=dsn,
        pooler=pooler,  # type: ignore[arg-type]
        pool_size=int(env.get(f"{prefix}_POOL_SIZE", "10")),
        application_name=app,
        password=password,
    )


@dataclass(frozen=True, slots=True)
class CloudSettings:
    """Everything the CLOUD profile reads at start-up."""

    db: DbConfig
    worker_db: DbConfig | None
    supabase_url: str
    storage_bucket: str
    storage_region: str
    storage_endpoint: str | None
    storage_access_key_id: str | None
    smtp: SmtpConfig
    trusted_proxies: tuple[IPv4Network | IPv6Network, ...] = ()
    flags: str = ""
    app_url: str | None = None  # the web app's address, for links in email notices

    @property
    def jwks_url(self) -> str:
        """Supabase Auth's JWKS endpoint."""
        return f"{self.supabase_url}/auth/v1/.well-known/jwks.json"

    @property
    def issuer(self) -> str:
        """The `iss` Supabase Auth signs into access tokens."""
        return f"{self.supabase_url}/auth/v1"

    @classmethod
    def from_env(cls, env: Mapping[str, str], secrets: EnvSecrets) -> CloudSettings:
        """Read and check the settings; raises SettingsError naming the first bad variable."""
        db = _db(env, "SHASMI_DB", secrets, "shasmi-api")
        if db is None:
            raise SettingsError("SHASMI_DB_DSN is required")
        smtp_host = _need(env, "SHASMI_SMTP_HOST")
        tls = env.get("SHASMI_SMTP_TLS", "starttls")
        if tls not in ("ssl", "starttls", "none"):
            raise SettingsError("SHASMI_SMTP_TLS must be ssl, starttls or none")
        if tls == "none" and not is_loopback(smtp_host):
            raise SettingsError("SHASMI_SMTP_TLS=none is allowed only on a loopback host")
        smtp = SmtpConfig(
            host=smtp_host,
            port=int(env.get("SHASMI_SMTP_PORT", "465" if tls == "ssl" else "587")),
            sender=_need(env, "SHASMI_SMTP_FROM"),
            tls=cast(TlsMode, tls),
            username=env.get("SHASMI_SMTP_USER") or None,
            password=secrets.find("SHASMI_SMTP_PASSWORD"),
        )
        proxies = tuple(
            ip_network(p.strip()) for p in env.get("SHASMI_TRUSTED_PROXIES", "").split(",") if p.strip()
        )
        supabase = _url(env, "SHASMI_SUPABASE_URL")
        assert supabase is not None  # required above
        return cls(
            db=db,
            worker_db=_db(env, "SHASMI_WORKER_DB", secrets, "shasmi-worker"),
            supabase_url=supabase,
            storage_bucket=_need(env, "SHASMI_STORAGE_BUCKET"),
            storage_region=env.get("SHASMI_STORAGE_REGION", "me-central-1"),
            storage_endpoint=_url(env, "SHASMI_STORAGE_ENDPOINT", required=False),
            storage_access_key_id=env.get("SHASMI_STORAGE_ACCESS_KEY_ID") or None,
            smtp=smtp,
            trusted_proxies=proxies,
            flags=env.get("SHASMI_FLAGS", ""),
            app_url=_url(env, "SHASMI_APP_URL", required=False),
        )
