"""Every port has a fake that satisfies its Protocol; profiles wire all of them."""

import uuid

import pytest

from shasmi.core.problems import ShasmiError
from shasmi.ports import fakes, protocols
from shasmi.ports.safe_cell import safe_cell
from shasmi.profiles import Profile, build

PAIRS = [
    (protocols.IdentityPort, fakes.FakeIdentity),
    (protocols.TenantRouterPort, fakes.FakeTenantRouter),
    (protocols.BillingPort, fakes.FakeBilling),
    (protocols.StoragePort, fakes.FakeStorage),
    (protocols.JobQueuePort, fakes.FakeJobQueue),
    (protocols.SecretsPort, fakes.FakeSecrets),
    (protocols.ClockPort, fakes.FakeClock),
    (protocols.TelemetryPort, fakes.FakeTelemetry),
    (protocols.LLMPort, fakes.FakeLLM),
    (protocols.EmbeddingPort, fakes.FakeEmbedding),
    (protocols.RerankPort, fakes.FakeRerank),
    (protocols.RenderPort, fakes.FakeRender),
    (protocols.ImportParserPort, fakes.FakeImportParser),
    (protocols.NotifyPort, fakes.FakeNotify),
    (protocols.SyncPort, fakes.FakeSync),
    (protocols.FlagsPort, fakes.FakeFlags),
    (protocols.ExportPort, fakes.FakeExport),
    (protocols.SupportDeskPort, fakes.FakeSupportDesk),
    (protocols.SsoPort, fakes.FakeSso),
]


@pytest.mark.parametrize(("port", "fake"), PAIRS)
def test_fake_satisfies_port(port: type, fake: type) -> None:
    assert isinstance(fake(), port)


def test_every_port_has_a_fake() -> None:
    ports = {n for n in protocols.__all__ if n.endswith("Port")}
    assert ports == {p.__name__ for p, _ in PAIRS}


CLOUD_ENV = {
    "SHASMI_DB_DSN": "postgresql+psycopg://shasmi_api@db.example.com:6543/postgres",
    "SHASMI_SUPABASE_URL": "https://abc.supabase.co",
    "SHASMI_STORAGE_BUCKET": "shasmi",
    "SHASMI_SMTP_HOST": "smtp.example.com",
    "SHASMI_SMTP_FROM": "no-reply@shasmi.example",
}


@pytest.mark.parametrize("profile", list(Profile))
def test_profiles_wire_all_ports(profile: Profile) -> None:
    if profile is Profile.CLOUD:
        from shasmi.profiles.cloud import cloud  # noqa: PLC0415

        adapters = cloud(CLOUD_ENV).adapters  # real adapters only; nothing connects until first use
        assert not any(type(getattr(adapters, f)).__module__ == fakes.__name__ for f in adapters.__slots__)
    else:
        adapters = build(profile)
    assert all(getattr(adapters, f) is not None for f in adapters.__slots__)
    for port, _ in PAIRS:
        assert any(isinstance(getattr(adapters, f), port) for f in adapters.__slots__), port.__name__


def test_storage_is_org_scoped() -> None:
    store, org = fakes.FakeStorage(), uuid.uuid4()
    assert store.put(org, "a.pdf", b"x", "application/pdf") == f"org/{org}/a.pdf"
    with pytest.raises(ShasmiError):
        store.put(org, "../other/a.pdf", b"x", "application/pdf")


@pytest.mark.parametrize(
    ("raw", "safe"),
    [
        ("=SUM(A1)", "'=SUM(A1)"),
        ("@x", "'@x"),
        ("-12.5", "-12.5"),
        ("+1", "+1"),
        ("-1+2", "'-1+2"),
        ("\uff1d1", "'\uff1d1"),
        ("ok", "ok"),
    ],
)
def test_safe_cell(raw: str, safe: str) -> None:
    assert safe_cell(raw) == safe
