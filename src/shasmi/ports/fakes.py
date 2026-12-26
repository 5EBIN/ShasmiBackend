"""In-memory fakes for every port. Tracks code against these until real adapters land."""

from __future__ import annotations

import csv
import io
import uuid
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.ports.documents import Report
from shasmi.ports.protocols import TenantRoute, VerifiedIdentity
from shasmi.ports.safe_cell import safe_cell
from shasmi.ports.storage_keys import org_key

__all__ = [
    "FakeBilling",
    "FakeClock",
    "FakeEmbedding",
    "FakeExport",
    "FakeFlags",
    "FakeIdentity",
    "FakeImportParser",
    "FakeJobQueue",
    "FakeLLM",
    "FakeNotify",
    "FakeRender",
    "FakeRerank",
    "FakeSecrets",
    "FakeSso",
    "FakeStorage",
    "FakeSupportDesk",
    "FakeSync",
    "FakeTelemetry",
    "FakeTenantRouter",
]


class FakeIdentity:
    """Accepts tokens registered with `issue`."""

    def __init__(self) -> None:
        self._tokens: dict[str, VerifiedIdentity] = {}

    def issue(self, token: str, identity: VerifiedIdentity) -> None:
        """Register a token for tests."""
        self._tokens[token] = identity

    def verify(self, token: str) -> VerifiedIdentity:
        """Return the identity for a registered, unexpired token."""
        identity = self._tokens.get(token)
        if identity is None or identity.expires_at <= datetime.now(UTC):
            raise ShasmiError(ProblemType.AUTHN_REQUIRED, "Sign-in required")
        return identity


class FakeTenantRouter:
    """Every org on the shared pool."""

    def route(self, org_id: UUID) -> TenantRoute:
        """Return the pool route."""
        return TenantRoute(org_id, "POOL", "local")


class FakeBilling:
    """Unlimited seats."""

    def seats_available(self, org_id: UUID) -> int:
        """Always plenty."""
        return 1_000


class FakeStorage:
    """Bytes in a dict, keyed under org/{org_id}/."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def _key(self, org_id: UUID, key: str) -> str:
        return org_key(org_id, key)

    def put(self, org_id: UUID, key: str, data: bytes, content_type: str) -> str:
        """Store bytes."""
        full = self._key(org_id, key)
        self.objects[full] = data
        return full

    def get(self, org_id: UUID, key: str) -> bytes:
        """Read bytes."""
        try:
            return self.objects[self._key(org_id, key)]
        except KeyError as exc:
            raise ShasmiError(ProblemType.NOT_FOUND, "Not found") from exc

    def signed_url(self, org_id: UUID, key: str, seconds: int) -> str:
        """A fake link that names the expiry."""
        return f"fake://{self._key(org_id, key)}?expires={seconds}"


class FakeJobQueue:
    """Records jobs in order."""

    def __init__(self) -> None:
        self.jobs: list[tuple[UUID, UUID, str, Mapping[str, object], UUID]] = []

    def enqueue(self, org_id: UUID, kind: str, payload: Mapping[str, object], requested_by: UUID) -> UUID:
        """Queue a job."""
        job_id = uuid.uuid4()
        self.jobs.append((job_id, org_id, kind, dict(payload), requested_by))
        return job_id


class FakeSecrets:
    """Secrets from a dict."""

    def __init__(self, values: Mapping[str, str] | None = None) -> None:
        self._values = dict(values or {})

    def get(self, name: str) -> str:
        """Return a secret."""
        try:
            return self._values[name]
        except KeyError as exc:
            raise ShasmiError(ProblemType.INTERNAL, "Missing secret") from exc


class FakeClock:
    """A clock tests can move."""

    def __init__(self, at: datetime | None = None) -> None:
        self._at = at or datetime(2026, 12, 24, 8, 0, tzinfo=UTC)

    def advance(self, delta: timedelta) -> None:
        """Move time forward."""
        self._at += delta

    def now(self) -> datetime:
        """Current fake time."""
        return self._at

    def business_today(self, time_zone: str) -> date:
        """Date in a time zone."""
        return self._at.astimezone(ZoneInfo(time_zone)).date()


class FakeTelemetry:
    """Keeps events in a list."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, str | int | bool]]] = []

    def event(self, name: str, attributes: Mapping[str, str | int | bool]) -> None:
        """Record an event."""
        self.events.append((name, dict(attributes)))


class FakeLLM:
    """Returns a canned answer."""

    def __init__(self, answer: Mapping[str, object] | None = None) -> None:
        self._answer = dict(answer or {})

    def extract(self, text: str, json_schema: Mapping[str, object]) -> Mapping[str, object]:
        """Return the canned answer."""
        return self._answer


class FakeEmbedding:
    """Deterministic toy vectors."""

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Vector of (length, vowels) per text."""
        return [[float(len(t)), float(sum(c in "aeiou" for c in t.lower()))] for t in texts]


class FakeRerank:
    """Keeps input order."""

    def rerank(self, query: str, candidates: Sequence[str]) -> list[int]:
        """Identity order."""
        return list(range(len(candidates)))


class FakeRender:
    """Returns a tiny marker instead of a PDF."""

    def render_pdf(self, template: str, context: Mapping[str, object]) -> bytes:
        """Fake PDF bytes."""
        return f"%PDF-fake {template}".encode()


class FakeImportParser:
    """Parses CSV text."""

    def rows(self, data: bytes, sheet: str | None) -> Iterator[list[str]]:
        """Rows of cells as text."""
        yield from csv.reader(io.StringIO(data.decode("utf-8")))

    def sheets(self, data: bytes) -> list[str]:
        """A CSV file is one sheet."""
        return ["CSV"]


class FakeNotify:
    """Keeps sent notices."""

    def __init__(self) -> None:
        self.sent: list[tuple[UUID, UUID, str, dict[str, str]]] = []
        self.keys: list[str | None] = []

    def send(
        self,
        org_id: UUID,
        to_user: UUID,
        template: str,
        data: Mapping[str, str],
        *,
        dedupe: str | None = None,
    ) -> None:
        """Record a notice (and its dedupe key in `keys`)."""
        self.sent.append((org_id, to_user, template, dict(data)))
        self.keys.append(dedupe)


class FakeSync:
    """Accepts uploads and returns no receipts."""

    def upload(self, package: bytes) -> Mapping[str, object]:
        """Empty receipts."""
        return {"receipts": [], "bytes": len(package)}


class FakeFlags:
    """Flags from a set of (key, org) pairs."""

    def __init__(self, on: set[tuple[str, UUID]] | None = None) -> None:
        self._on = set(on or set())

    def enabled(self, key: str, org_id: UUID) -> bool:
        """Whether a flag is on."""
        return (key, org_id) in self._on


class FakeExport:
    """CSV writer that applies safe_cell to every cell."""

    def write_rows(self, header: Sequence[str], rows: Sequence[Sequence[str]]) -> bytes:
        """CSV bytes."""
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow([safe_cell(h) for h in header])
        for row in rows:
            writer.writerow([safe_cell(c) for c in row])
        return buffer.getvalue().encode("utf-8")

    def write_xlsx(self, report: Report) -> bytes:
        """Not a workbook: the report's cells as CSV, enough for tests of the calling code."""
        return self.write_rows(
            [c.title for c in report.columns], [[c or "" for c in r.cells] for r in report.rows]
        )


class FakeSupportDesk:
    """No support desk unless a test names the on-duty account."""

    def __init__(self, user: UUID | None = None) -> None:
        self.user = user

    def on_duty_user(self, org_id: UUID) -> UUID | None:
        """The configured account, or None."""
        return self.user


class FakeSso:
    """SSO set-up is not available yet."""

    def available(self) -> bool:
        """Never, until the identity adapter can create SAML providers."""
        return False
