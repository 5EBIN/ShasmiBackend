"""CLOUD adapters without services: storage keys, S3 storage on a stub client, SMTP on a stub server,
environment secrets, flags, the clock, settings checks, the worker loop and profile wiring."""

from __future__ import annotations

import threading
import uuid
from datetime import UTC
from email.message import EmailMessage
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from botocore.exceptions import ClientError

from shasmi.adapters.cloud import basics
from shasmi.adapters.cloud.notify import SmtpConfig, SmtpNotify
from shasmi.adapters.cloud.secrets import EnvSecrets
from shasmi.adapters.cloud.storage import S3Storage
from shasmi.api.app import create_app
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform import jobs
from shasmi.ports.fakes import FakeNotify, FakeStorage
from shasmi.ports.storage_keys import org_key
from shasmi.profiles import Profile, build
from shasmi.profiles.settings import CloudSettings, SettingsError, is_loopback

ORG = uuid.UUID("00000000-0000-7000-8000-000000000001")

BASE_ENV = {
    "SHASMI_DB_DSN": "postgresql+psycopg://shasmi_api@db.example.com:6543/postgres",
    "SHASMI_DB_POOLER": "transaction",
    "SHASMI_WORKER_DB_DSN": "postgresql+psycopg://shasmi_worker@db.example.com:5432/postgres",
    "SHASMI_SUPABASE_URL": "https://abc.supabase.co/",
    "SHASMI_STORAGE_BUCKET": "shasmi",
    "SHASMI_SMTP_HOST": "email-smtp.me-central-1.amazonaws.com",
    "SHASMI_SMTP_FROM": "Shasmi <no-reply@shasmi.example>",
    "SHASMI_DB_PASSWORD": "pw",
}


# ---- storage keys ---------------------------------------------------------------------------------
@pytest.mark.parametrize("key", ["", "/abs", "a/../b", "..", "a//b", "a\\b", "a/./b", "x\x00y", "k" * 901])
def test_org_key_refuses_keys_that_could_leave_the_org(key: str) -> None:
    with pytest.raises(ShasmiError) as e:
        org_key(ORG, key)
    assert e.value.problem_type is ProblemType.VALIDATION


def test_org_key_and_the_fake_agree() -> None:
    assert org_key(ORG, "exports/a.csv") == f"org/{ORG}/exports/a.csv"
    assert FakeStorage().put(ORG, "exports/a.csv", b"x", "text/csv") == org_key(ORG, "exports/a.csv")


# ---- S3 storage -----------------------------------------------------------------------------------
class StubS3:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], tuple[bytes, str]] = {}
        self.links: list[tuple[str, dict[str, str], int]] = []

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str) -> None:
        self.objects[(Bucket, Key)] = (Body, ContentType)

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if (Bucket, Key) not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        data = self.objects[(Bucket, Key)][0]
        return {"Body": type("B", (), {"read": lambda self: data})()}

    def generate_presigned_url(self, ClientMethod: str, Params: dict[str, str], ExpiresIn: int) -> str:
        self.links.append((ClientMethod, Params, ExpiresIn))
        return f"https://s3.example/{Params['Key']}?X-Amz-Expires={ExpiresIn}"


def test_s3_storage_keeps_objects_under_the_org() -> None:
    s3 = StubS3()
    store = S3Storage(s3, "shasmi")  # type: ignore[arg-type]
    full = store.put(ORG, "exports/a.csv", b"1,2", "text/csv")
    assert full == f"org/{ORG}/exports/a.csv"
    assert s3.objects[("shasmi", full)] == (b"1,2", "text/csv")
    assert store.get(ORG, "exports/a.csv") == b"1,2"
    with pytest.raises(ShasmiError) as e:
        store.get(uuid.uuid4(), "exports/a.csv")  # another org's prefix
    assert e.value.problem_type is ProblemType.NOT_FOUND


def test_s3_links_last_between_one_second_and_an_hour() -> None:
    s3 = StubS3()
    store = S3Storage(s3, "shasmi")  # type: ignore[arg-type]
    store.signed_url(ORG, "a", 999_999)
    store.signed_url(ORG, "a", 0)
    assert [link[2] for link in s3.links] == [3600, 1]
    assert s3.links[0][:2] == ("get_object", {"Bucket": "shasmi", "Key": f"org/{ORG}/a"})


def test_s3_other_errors_are_not_hidden_as_not_found() -> None:
    class Denied(StubS3):
        def get_object(self, **kw: Any) -> dict[str, Any]:
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")

    with pytest.raises(ClientError):
        S3Storage(Denied(), "shasmi").get(ORG, "a")  # type: ignore[arg-type]


# ---- SMTP -----------------------------------------------------------------------------------------
class StubSmtp:
    sent: list[EmailMessage] = []  # noqa: RUF012
    calls: list[str] = []  # noqa: RUF012

    def __init__(self, host: str, port: int, timeout: float = 0, context: Any = None) -> None:
        StubSmtp.calls.append(f"connect {host}:{port} ssl={context is not None}")

    def __enter__(self) -> StubSmtp:
        return self

    def __exit__(self, *a: object) -> None:
        StubSmtp.calls.append("quit")

    def starttls(self, context: Any) -> None:
        StubSmtp.calls.append("starttls")

    def login(self, user: str, password: str) -> None:
        StubSmtp.calls.append(f"login {user}")

    def send_message(self, msg: EmailMessage) -> None:
        StubSmtp.sent.append(msg)


@pytest.fixture(autouse=True)
def _reset_smtp() -> None:
    StubSmtp.sent, StubSmtp.calls = [], []


def _notify(tls: str = "starttls", to: str | None = "sara@example.com") -> SmtpNotify:
    cfg = SmtpConfig("smtp.example", 587, "Shasmi <no-reply@shasmi.example>", tls, "user", "pw")  # type: ignore[arg-type]
    return SmtpNotify(cfg, lambda org, user: to, smtp=StubSmtp, smtp_ssl=StubSmtp)  # type: ignore[arg-type]


def test_smtp_sends_a_filled_template_over_starttls_with_login() -> None:
    _notify().send(ORG, uuid.uuid4(), "job.done", {"what": "export", "project": "Tower A"})
    assert StubSmtp.calls == ["connect smtp.example:587 ssl=False", "starttls", "login user", "quit"]
    (msg,) = StubSmtp.sent
    assert (msg["To"], msg["Subject"]) == ("sara@example.com", "Your export is ready")
    assert "Tower A" in msg.get_content()


def test_smtp_notice_templates_and_a_stable_message_id_for_resends() -> None:
    StubSmtp.sent.clear()
    data = {"who": "Sara", "what": "the estimate lock for Tower A", "project": "Tower A", "link": "L"}
    for _ in range(2):  # the relay resent the same event
        _notify().send(ORG, uuid.uuid4(), "approval.requested", data, dedupe="e1.u1")
    a, b = StubSmtp.sent
    assert a["Message-ID"] == b["Message-ID"] == "<e1.u1@shasmi.example>"
    assert a["Subject"] == "Sara asks you to approve the estimate lock for Tower A"
    _notify().send(ORG, uuid.uuid4(), "job.done", {"what": "export", "project": "Tower A"})
    assert StubSmtp.sent[-1]["Message-ID"] is None  # no dedupe key, no Message-ID from us
    StubSmtp.sent.clear()


def test_smtp_implicit_tls_and_no_recipient_sends_nothing() -> None:
    _notify("ssl").send(ORG, uuid.uuid4(), "job.done", {"what": "print"})
    assert StubSmtp.calls[0] == "connect smtp.example:587 ssl=True"
    StubSmtp.sent.clear()
    _notify(to=None).send(ORG, uuid.uuid4(), "job.done", {})
    assert StubSmtp.sent == []


def test_smtp_refuses_unknown_templates_and_header_injection() -> None:
    with pytest.raises(ShasmiError):
        _notify().send(ORG, uuid.uuid4(), "nope", {})
    with pytest.raises(ValueError):
        _notify().send(ORG, uuid.uuid4(), "job.done", {"what": "x\r\nBcc: evil@example.com"})
    assert StubSmtp.sent == []


# ---- secrets, flags, clock, pool --------------------------------------------------------------------
def test_env_secrets_read_the_variable_or_its_file(tmp_path: Path) -> None:
    f = tmp_path / "s"
    f.write_text("from-file\n", encoding="utf-8")
    s = EnvSecrets({"A": "plain", "B_FILE": str(f), "C": ""})
    assert (s.get("A"), s.get("B"), s.find("C")) == ("plain", "from-file", None)
    with pytest.raises(ShasmiError) as e:
        s.get("C")
    assert "C is not set" in (e.value.detail or "")


def test_env_flags_clock_pool() -> None:
    other = uuid.uuid4()
    flags = basics.EnvFlags(f"ml.suggest, takeoff:{ORG}")
    assert flags.enabled("ml.suggest", other) and flags.enabled("takeoff", ORG)
    assert not flags.enabled("takeoff", other) and not flags.enabled("x", ORG)
    assert basics.SystemClock().now().tzinfo is UTC
    assert basics.PoolTenantRouter("SHASMI_DB_DSN").route(ORG).tier == "POOL"
    with pytest.raises(ShasmiError) as e:
        basics.OffLLM().extract("t", {})
    assert e.value.problem_type is ProblemType.NOT_IMPLEMENTED


# ---- settings ---------------------------------------------------------------------------------------
def test_settings_from_env() -> None:
    s = CloudSettings.from_env(BASE_ENV, EnvSecrets(BASE_ENV))
    assert s.jwks_url == "https://abc.supabase.co/auth/v1/.well-known/jwks.json"
    assert s.issuer == "https://abc.supabase.co/auth/v1"
    assert (s.db.pooler, s.db.password, s.db.application_name) == ("transaction", "pw", "shasmi-api")
    assert s.worker_db is not None and s.worker_db.application_name == "shasmi-worker"
    assert (s.smtp.port, s.smtp.tls, s.storage_endpoint, s.storage_region) == (
        587,
        "starttls",
        None,
        "me-central-1",
    )


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"SHASMI_SUPABASE_URL": "http://abc.supabase.co"}, "SHASMI_SUPABASE_URL must be https"),
        ({"SHASMI_STORAGE_ENDPOINT": "http://10.0.0.5:9000"}, "SHASMI_STORAGE_ENDPOINT must be https"),
        ({"SHASMI_DB_DSN": "postgresql+psycopg://u:secret@h/db"}, "must not carry a password"),
        ({"SHASMI_SMTP_TLS": "none"}, "only on a loopback host"),
        ({"SHASMI_DB_POOLER": "session"}, "direct or transaction"),
        ({"SHASMI_STORAGE_BUCKET": ""}, "SHASMI_STORAGE_BUCKET is required"),
    ],
)
def test_settings_refuse_unsafe_values(change: dict[str, str], message: str) -> None:
    env = BASE_ENV | change
    with pytest.raises(SettingsError, match=message):
        CloudSettings.from_env(env, EnvSecrets(env))


def test_settings_allow_plain_http_and_smtp_only_on_loopback() -> None:
    env = BASE_ENV | {
        "SHASMI_SUPABASE_URL": "http://127.0.0.1:54321",
        "SHASMI_SMTP_HOST": "localhost",
        "SHASMI_SMTP_TLS": "none",
        "SHASMI_STORAGE_ENDPOINT": "http://[::1]:54321/storage/v1/s3",
    }
    s = CloudSettings.from_env(env, EnvSecrets(env))
    assert s.issuer == "http://127.0.0.1:54321/auth/v1" and s.smtp.tls == "none"
    assert is_loopback("127.0.0.2") and not is_loopback("localhost.example.com") and not is_loopback(None)


# ---- worker loop and wiring ------------------------------------------------------------------------
def test_worker_loop_runs_until_stopped_and_backs_off_after_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    stop, waits = threading.Event(), []
    results: list[Any] = [{"DONE": 2}, RuntimeError("db down"), RuntimeError("db down"), {}, {"FAILED": 1}]

    def fake_run_due(rt: Any, handlers: Any) -> dict[str, int]:
        r = results.pop(0)
        if not results:
            stop.set()
        if isinstance(r, Exception):
            raise r
        return dict(r)

    monkeypatch.setattr(jobs, "run_due", fake_run_due)
    monkeypatch.setattr(stop, "wait", waits.append)
    assert jobs.run_worker(None, {}, stop, idle=1.0, max_backoff=3.0) == {"DONE": 2, "FAILED": 1}  # type: ignore[arg-type]
    assert waits == [1.0, 2.0, 1.0]  # backoff doubles after errors, resets after a pass, idle when empty


def test_cloud_is_never_built_on_fakes() -> None:
    with pytest.raises(ValueError, match=r"shasmi\.profiles\.cloud"):
        build(Profile.CLOUD)
    from starlette.testclient import TestClient  # noqa: PLC0415

    assert TestClient(create_app()).get("/health").json()["adapters"] == "fakes"


def test_relay_with_no_handlers_takes_nothing_and_the_cli_has_both_loops() -> None:
    assert jobs.relay_outbox(None, {}) == {}  # type: ignore[arg-type]  # never touches the database
    from shasmi.cli import main  # noqa: PLC0415
    from shasmi.modules.event_registry import event_handlers  # noqa: PLC0415

    adapters = SimpleNamespace(notify=FakeNotify())
    mail = {"approval.requested", "approval.decided", "post_contract.ipc_certified"}
    assert set(event_handlers(adapters, None)) == mail  # type: ignore[arg-type]  # the email notices (T7)
    for command in ("worker", "relay"):
        with pytest.raises(SystemExit) as e:
            main([command, "--help"])
        assert e.value.code == 0
