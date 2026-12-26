"""Ports: the seams every adapter implements. Only `shasmi.profiles` chooses the adapters.

Rules: ports take and return plain values or StrictModels, never framework objects; nothing here
does I/O; every port has a fake in `shasmi.ports.fakes` and a contract test.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol, runtime_checkable
from uuid import UUID

from shasmi.ports.documents import Report

__all__ = [
    "BillingPort",
    "ClockPort",
    "EmbeddingPort",
    "ExportPort",
    "FlagsPort",
    "IdentityPort",
    "ImportParserPort",
    "JobQueuePort",
    "LLMPort",
    "NotifyPort",
    "RenderPort",
    "RerankPort",
    "SecretsPort",
    "SsoPort",
    "StoragePort",
    "SupportDeskPort",
    "SyncPort",
    "TelemetryPort",
    "TenantRoute",
    "TenantRouterPort",
    "VerifiedIdentity",
]


@dataclass(frozen=True, slots=True)
class VerifiedIdentity:
    """What a verified sign-in token proves. Roles never come from the token."""

    subject: str
    email: str
    session_id: str
    aal: str  # "aal1" | "aal2"
    expires_at: datetime
    amr: tuple[str, ...] = ()  # methods proven in this Supabase session: "password", "totp", "sso/saml"
    authenticated_at: datetime | None = None  # the newest amr timestamp: when they last proved who they are
    factor_at: datetime | None = None  # the newest amr timestamp of a second factor (totp, phone, webauthn)


@dataclass(frozen=True, slots=True)
class TenantRoute:
    """Where an org's data lives."""

    org_id: UUID
    tier: str  # "POOL" | "SILO"
    dsn_secret_ref: str


@runtime_checkable
class IdentityPort(Protocol):
    """Verifies sign-in tokens (Supabase JWT via cached JWKS; pinned iss, aud, algorithms)."""

    def verify(self, token: str) -> VerifiedIdentity:
        """Return the identity or raise ShasmiError(AUTHN_REQUIRED)."""
        ...


@runtime_checkable
class TenantRouterPort(Protocol):
    """Maps an org to its database."""

    def route(self, org_id: UUID) -> TenantRoute:
        """Return the route for an org."""
        ...


@runtime_checkable
class BillingPort(Protocol):
    """Plan and seat checks; a no-op in desktop-lite."""

    def seats_available(self, org_id: UUID) -> int:
        """Seats left on the org's plan."""
        ...


@runtime_checkable
class StoragePort(Protocol):
    """Object storage, always under org/{org_id}/."""

    def put(self, org_id: UUID, key: str, data: bytes, content_type: str) -> str:
        """Store bytes and return the full storage key."""
        ...

    def get(self, org_id: UUID, key: str) -> bytes:
        """Read bytes stored under the org."""
        ...

    def signed_url(self, org_id: UUID, key: str, seconds: int) -> str:
        """Short-lived download link."""
        ...


@runtime_checkable
class JobQueuePort(Protocol):
    """Background jobs (recalcs, imports, prints)."""

    def enqueue(self, org_id: UUID, kind: str, payload: Mapping[str, object], requested_by: UUID) -> UUID:
        """Queue a job and return its id."""
        ...


@runtime_checkable
class SecretsPort(Protocol):
    """Secrets manager or OS keychain."""

    def get(self, name: str) -> str:
        """Return a secret value by name."""
        ...


@runtime_checkable
class ClockPort(Protocol):
    """Time. Business dates are DATE in the project's time zone."""

    def now(self) -> datetime:
        """Current time, timezone-aware."""
        ...

    def business_today(self, time_zone: str) -> date:
        """Today's date in the given IANA time zone."""
        ...


@runtime_checkable
class TelemetryPort(Protocol):
    """Structured events; never rates or personal data."""

    def event(self, name: str, attributes: Mapping[str, str | int | bool]) -> None:
        """Record one event."""
        ...


@runtime_checkable
class LLMPort(Protocol):
    """Language model for parsing and explaining only. It never computes rates or totals."""

    def extract(self, text: str, json_schema: Mapping[str, object]) -> Mapping[str, object]:
        """Return JSON matching the schema."""
        ...


@runtime_checkable
class EmbeddingPort(Protocol):
    """Text embeddings for matching past rate analyses."""

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """One vector per text (vectors are not money; floats are fine here)."""
        ...


@runtime_checkable
class RerankPort(Protocol):
    """Reranks retrieval candidates."""

    def rerank(self, query: str, candidates: Sequence[str]) -> list[int]:
        """Candidate indexes, best first."""
        ...


@runtime_checkable
class RenderPort(Protocol):
    """Prints and PDFs."""

    def render_pdf(self, template: str, context: Mapping[str, object]) -> bytes:
        """Render a template to PDF bytes."""
        ...


@runtime_checkable
class ImportParserPort(Protocol):
    """Parses uploaded spreadsheets server-side (never in the browser)."""

    def rows(self, data: bytes, sheet: str | None) -> Iterator[list[str]]:
        """Cells as text; numbers are parsed later through the bounded types."""
        ...

    def sheets(self, data: bytes) -> list[str]:
        """The visible sheet names, in workbook order (one name for a CSV file)."""
        ...


@runtime_checkable
class NotifyPort(Protocol):
    """Email and in-app notices."""

    def send(
        self,
        org_id: UUID,
        to_user: UUID,
        template: str,
        data: Mapping[str, str],
        *,
        dedupe: str | None = None,
    ) -> None:
        """Send one notice; `dedupe` (when given) is the same for every resend of the same notice."""
        ...


@runtime_checkable
class SyncPort(Protocol):
    """Desktop-to-cloud transport of command logs (ADR 0004)."""

    def upload(self, package: bytes) -> Mapping[str, object]:
        """Upload a signed .shasmi package and return the receipts."""
        ...


@runtime_checkable
class FlagsPort(Protocol):
    """Feature flags per org, to keep half-built modules off."""

    def enabled(self, key: str, org_id: UUID) -> bool:
        """Whether a flag is on for an org."""
        ...


@runtime_checkable
class ExportPort(Protocol):
    """Spreadsheet and CSV writers. Every cell goes through safe_cell."""

    def write_rows(self, header: Sequence[str], rows: Sequence[Sequence[str]]) -> bytes:
        """Write rows and return the file bytes."""
        ...

    def write_xlsx(self, report: Report) -> bytes:
        """Write a report as an xlsx workbook: numbers as numbers, text through safe_cell."""
        ...


@runtime_checkable
class SupportDeskPort(Protocol):
    """Who on Shasmi's support team takes a break-glass grant (seam: no support desk yet)."""

    def on_duty_user(self, org_id: UUID) -> UUID | None:
        """The support account a new grant goes to, or None when support isn't set up."""
        ...


@runtime_checkable
class SsoPort(Protocol):
    """Company single sign-on set-up in the identity provider (seam: SAML/OIDC set-up comes later)."""

    def available(self) -> bool:
        """Whether this deployment can set up SSO at all."""
        ...
