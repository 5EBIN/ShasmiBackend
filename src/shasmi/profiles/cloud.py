"""The CLOUD profile on real services: Supabase Auth (JWKS), Postgres by DSN (Supabase now, RDS later),
object storage over the S3 API, SMTP email and secrets from the environment. Fakes are for tests only.

`cloud_platform(env)` gives the API's Platform and Adapters; `worker_runtime(...)` the worker's database
login (a member of shasmi_worker). Settings and their checks are in `shasmi.profiles.settings`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import UUID

from jwt import PyJWKClient

from shasmi.adapters.cloud.basics import (
    EnvFlags,
    LogTelemetry,
    OffEmbedding,
    OffLLM,
    OffRerank,
    OffSso,
    OffSync,
    PoolTenantRouter,
    SystemClock,
    UnmeteredBilling,
)
from shasmi.adapters.cloud.notify import SmtpNotify
from shasmi.adapters.cloud.secrets import EnvSecrets
from shasmi.adapters.cloud.storage import S3Storage, make_s3_client
from shasmi.adapters.db import user_repo
from shasmi.adapters.files import PdfRender, SpreadsheetExport, SpreadsheetParser
from shasmi.adapters.identity.supabase import JWKS_CACHE_SECONDS, SupabaseJwtVerifier
from shasmi.adapters.support_desk import EnvSupportDesk
from shasmi.platform.db.engine import make_engine, make_sessions
from shasmi.platform.envelope import ActorKind
from shasmi.platform.http import HttpSettings, Platform
from shasmi.platform.jobs import TransactionalJobQueue
from shasmi.platform.sessions import SessionStore
from shasmi.platform.uow import Caller, PrincipalCache, Runtime, transaction
from shasmi.profiles import Adapters
from shasmi.profiles.settings import CloudSettings, SettingsError, is_loopback

__all__ = ["Cloud", "cloud", "cloud_adapters", "cloud_platform", "worker_runtime"]


@dataclass(frozen=True, slots=True)
class Cloud:
    """What a CLOUD process needs: settings, secrets, the API runtime and the adapters."""

    settings: CloudSettings
    secrets: EnvSecrets
    runtime: Runtime
    adapters: Adapters


def _identity(s: CloudSettings) -> SupabaseJwtVerifier:
    # The verifier insists on https; the local Supabase stack serves JWKS over http on loopback only, so
    # for that one case the same cached client is built here (settings already refused http elsewhere).
    url = urlsplit(s.jwks_url)
    client = None
    if url.scheme == "http" and is_loopback(url.hostname):
        client = PyJWKClient(s.jwks_url, cache_jwk_set=True, lifespan=JWKS_CACHE_SECONDS, timeout=5)
    return SupabaseJwtVerifier(jwks_url=s.jwks_url, issuer=s.issuer, jwks_client=client)


def _recipient(rt: Runtime) -> Callable[[UUID, UUID], str | None]:
    def look(org: UUID, user: UUID) -> str | None:
        caller = Caller(org, user, kind=ActorKind.WORKER)  # bound as the person: RLS shows their own row
        return transaction(rt, caller, lambda u: user_repo.notice_email(u.session, user))

    return look


def cloud_adapters(s: CloudSettings, secrets: EnvSecrets, rt: Runtime) -> Adapters:
    """One real adapter per port; ports whose feature isn't decided yet are explicitly off."""
    s3 = make_s3_client(
        region=s.storage_region,
        endpoint=s.storage_endpoint,
        access_key_id=s.storage_access_key_id,
        secret_access_key=secrets.find("SHASMI_STORAGE_SECRET_ACCESS_KEY"),
    )
    return Adapters(
        identity=_identity(s),
        tenants=PoolTenantRouter("SHASMI_DB_DSN"),
        billing=UnmeteredBilling(),
        storage=S3Storage(s3, s.storage_bucket),
        jobs=TransactionalJobQueue(rt),
        secrets=secrets,
        clock=rt.clock,
        telemetry=LogTelemetry(),
        llm=OffLLM(),
        embedding=OffEmbedding(),
        rerank=OffRerank(),
        render=PdfRender(),
        import_parser=SpreadsheetParser(),
        notify=SmtpNotify(s.smtp, _recipient(rt)),
        sync=OffSync(),
        flags=EnvFlags(s.flags),
        export=SpreadsheetExport(),
        support=EnvSupportDesk(),
        sso=OffSso(),
    )


def cloud(env: Mapping[str, str]) -> Cloud:
    """Settings, secrets, the API runtime and adapters from the environment."""
    secrets = EnvSecrets(env)
    s = CloudSettings.from_env(env, secrets)
    rt = Runtime(make_sessions(make_engine(s.db)), SystemClock(), PrincipalCache())
    return Cloud(s, secrets, rt, cloud_adapters(s, secrets, rt))


def cloud_platform(c: Cloud) -> Platform:
    """The API's Platform: database runtime, session store and HTTP settings."""
    secret = c.secrets.get("SHASMI_SESSION_SECRET").encode()
    return Platform(c.runtime, SessionStore(c.runtime.sessions, c.runtime.clock),
                    HttpSettings(secret, c.settings.trusted_proxies))  # fmt: skip


def worker_runtime(c: Cloud) -> Runtime:
    """The worker's database runtime (SHASMI_WORKER_DB_DSN, a member of shasmi_worker)."""
    if c.settings.worker_db is None:
        raise SettingsError("SHASMI_WORKER_DB_DSN is required for the worker")
    return Runtime(make_sessions(make_engine(c.settings.worker_db)), c.runtime.clock, PrincipalCache())
