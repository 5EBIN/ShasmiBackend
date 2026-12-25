"""CLOUD adapters against the local Supabase stack: Auth's JWKS (ES256), Storage over its S3 protocol,
and email through the stack's Mailpit. Skips when no local stack is running."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import httpx
import pytest

from shasmi.adapters.cloud.notify import SmtpConfig, SmtpNotify
from shasmi.adapters.cloud.secrets import EnvSecrets
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.profiles.cloud import _identity
from shasmi.profiles.settings import CloudSettings

from .local_supabase import Local, local_supabase


@pytest.fixture(scope="module")
def local() -> Local:
    return local_supabase()


@pytest.fixture(scope="module")
def http() -> Iterator[httpx.Client]:
    with httpx.Client(timeout=10) as c:  # test client for the loopback stack only
        yield c


def _settings(local: Local) -> CloudSettings:
    env = {
        "SHASMI_DB_DSN": "postgresql+psycopg://shasmi_api@127.0.0.1:54322/postgres",
        "SHASMI_SUPABASE_URL": local.api_url,
        "SHASMI_STORAGE_BUCKET": "shasmi",
        "SHASMI_STORAGE_ENDPOINT": local.s3_url,
        "SHASMI_SMTP_HOST": "127.0.0.1",
        "SHASMI_SMTP_TLS": "none",
        "SHASMI_SMTP_FROM": "Shasmi <no-reply@shasmi.test>",
    }
    return CloudSettings.from_env(env, EnvSecrets(env))


def _sign_up(http: httpx.Client, local: Local, email: str) -> str:
    body = {"email": email, "password": "it-" + uuid.uuid4().hex}
    r = http.post(f"{local.api_url}/auth/v1/signup", json=body, headers={"apikey": local.publishable_key})
    assert r.status_code == 200, r.text
    return str(r.json()["access_token"])


def test_a_real_supabase_token_verifies_through_jwks(local: Local, http: httpx.Client) -> None:
    email = f"jwks-{uuid.uuid4().hex[:8]}@it.test"
    token = _sign_up(http, local, email)
    who = _identity(_settings(local)).verify(token)
    assert (who.email, who.aal, who.amr) == (email, "aal1", ("password",))
    head, body, sig = token.split(".")
    forged = f"{head}.{body}.{sig[:-4]}AAAA"
    with pytest.raises(ShasmiError) as e:
        _identity(_settings(local)).verify(forged)
    assert e.value.problem_type is ProblemType.AUTHN_REQUIRED


def test_storage_round_trip_signed_link_and_org_isolation(local: Local, http: httpx.Client) -> None:
    store, org = local.storage(), uuid.uuid4()
    key = f"exports/{uuid.uuid4()}.csv"
    assert store.put(org, key, b"a,b\n1,2\n", "text/csv") == f"org/{org}/{key}"
    assert store.get(org, key) == b"a,b\n1,2\n"
    link = store.signed_url(org, key, 60)
    assert http.get(link).content == b"a,b\n1,2\n"
    assert http.get(link.replace("X-Amz-Signature=", "X-Amz-Signature=0")).status_code in (
        400,
        403,
    )
    with pytest.raises(ShasmiError) as e:
        store.get(uuid.uuid4(), key)
    assert e.value.problem_type is ProblemType.NOT_FOUND


def test_email_notice_reaches_mailpit(local: Local, http: httpx.Client) -> None:
    to = f"notice-{uuid.uuid4().hex[:8]}@it.test"
    cfg = SmtpConfig("127.0.0.1", local.smtp_port, "Shasmi <no-reply@shasmi.test>", "none")
    SmtpNotify(cfg, lambda org, user: to).send(uuid.uuid4(), uuid.uuid4(), "job.done",
                                                {"what": "print", "project": "Tower A"})  # fmt: skip
    found = http.get(f"{local.mailpit_url}/api/v1/search", params={"query": f"to:{to}"}).json()
    assert [m["Subject"] for m in found["messages"]] == ["Your print is ready"]
