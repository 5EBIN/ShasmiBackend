"""Deployment profiles. The only place that picks adapters for ports."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from shasmi.adapters.files import PdfRender, SpreadsheetExport, SpreadsheetParser
from shasmi.adapters.support_desk import EnvSupportDesk
from shasmi.ports import fakes, protocols

__all__ = ["Adapters", "Profile", "build"]


class Profile(StrEnum):
    """CLOUD runs in AWS/Supabase; DESKTOP_LITE runs as the Electron sidecar; TEST uses fakes."""

    CLOUD = "cloud"
    DESKTOP_LITE = "desktop_lite"
    TEST = "test"


@dataclass(frozen=True, slots=True)
class Adapters:
    """One adapter per port."""

    identity: protocols.IdentityPort
    tenants: protocols.TenantRouterPort
    billing: protocols.BillingPort
    storage: protocols.StoragePort
    jobs: protocols.JobQueuePort
    secrets: protocols.SecretsPort
    clock: protocols.ClockPort
    telemetry: protocols.TelemetryPort
    llm: protocols.LLMPort
    embedding: protocols.EmbeddingPort
    rerank: protocols.RerankPort
    render: protocols.RenderPort
    import_parser: protocols.ImportParserPort
    notify: protocols.NotifyPort
    sync: protocols.SyncPort
    flags: protocols.FlagsPort
    export: protocols.ExportPort
    support: protocols.SupportDeskPort
    sso: protocols.SsoPort


def build(profile: Profile) -> Adapters:
    """Wire adapters for a profile. Real adapters replace fakes track by track (T2, T5)."""
    if profile is not Profile.TEST:
        # Branch by abstraction: until T2 lands real adapters, CLOUD and DESKTOP_LITE run on fakes
        # and say so on /health, so nothing half-built can be mistaken for production.
        pass
    return Adapters(
        identity=fakes.FakeIdentity(),
        tenants=fakes.FakeTenantRouter(),
        billing=fakes.FakeBilling(),
        storage=fakes.FakeStorage(),
        jobs=fakes.FakeJobQueue(),
        secrets=fakes.FakeSecrets(),
        clock=fakes.FakeClock(),
        telemetry=fakes.FakeTelemetry(),
        llm=fakes.FakeLLM(),
        embedding=fakes.FakeEmbedding(),
        rerank=fakes.FakeRerank(),
        render=PdfRender(),  # real in every profile: pure Python, no service behind it (track S3)
        import_parser=SpreadsheetParser(),
        notify=fakes.FakeNotify(),
        sync=fakes.FakeSync(),
        flags=fakes.FakeFlags(),
        export=SpreadsheetExport(),
        support=fakes.FakeSupportDesk() if profile is Profile.TEST else EnvSupportDesk(),
        sso=fakes.FakeSso(),
    )
