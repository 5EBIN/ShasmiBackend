"""Small CLOUD adapters: system clock, log telemetry, flags from the environment, the shared pool route,
and the ports that stay off until their feature is decided (billing plans, model providers, SSO)."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.ports.protocols import TenantRoute

__all__ = [
    "EnvFlags",
    "LogTelemetry",
    "OffEmbedding",
    "OffLLM",
    "OffRerank",
    "OffSso",
    "OffSync",
    "PoolTenantRouter",
    "SystemClock",
    "UnmeteredBilling",
]


class SystemClock:
    """The server's clock, always timezone-aware UTC."""

    def now(self) -> datetime:
        """Current time in UTC."""
        return datetime.now(UTC)

    def business_today(self, time_zone: str) -> date:
        """Today's date in the given IANA time zone."""
        return datetime.now(ZoneInfo(time_zone)).date()


class LogTelemetry:
    """One JSON log line per event on the `shasmi.telemetry` logger (shipped by the platform's log driver)."""

    def __init__(self, logger: logging.Logger | None = None) -> None:
        self._log = logger or logging.getLogger("shasmi.telemetry")

    def event(self, name: str, attributes: Mapping[str, str | int | bool]) -> None:
        """Record one event."""
        self._log.info(json.dumps({"event": name, **attributes}, sort_keys=True, default=str))


class EnvFlags:
    """Flags from SHASMI_FLAGS: comma-separated `key` (every org) or `key:org_id` (one org). Off otherwise."""

    def __init__(self, spec: str = "") -> None:
        self._all: set[str] = set()
        self._orgs: set[tuple[str, UUID]] = set()
        for item in (i.strip() for i in spec.split(",")):
            if not item:
                continue
            key, _, org = item.partition(":")
            if org:
                self._orgs.add((key, UUID(org)))
            else:
                self._all.add(key)

    def enabled(self, key: str, org_id: UUID) -> bool:
        """Whether a flag is on for an org."""
        return key in self._all or (key, org_id) in self._orgs


class PoolTenantRouter:
    """Every org on the shared pool until a dedicated install is sold (tenancy decision: plan features)."""

    def __init__(self, dsn_secret_ref: str) -> None:
        self._ref = dsn_secret_ref

    def route(self, org_id: UUID) -> TenantRoute:
        """The shared pool route."""
        return TenantRoute(org_id, "POOL", self._ref)


class UnmeteredBilling:
    """No seat limit until plans and prices are decided."""

    def seats_available(self, org_id: UUID) -> int:
        """No limit yet."""
        return 1_000_000


def _off(feature: str) -> ShasmiError:
    return ShasmiError(ProblemType.NOT_IMPLEMENTED, f"{feature} is off in this deployment")


class OffLLM:
    """Language models stay off behind a flag (design doc: no paid model service yet)."""

    def extract(self, text: str, json_schema: Mapping[str, object]) -> Mapping[str, object]:
        """Refuse."""
        raise _off("Text extraction")


class OffEmbedding:
    """Embeddings stay off; matching uses Postgres trigram and full-text search (S9)."""

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Refuse."""
        raise _off("Embeddings")


class OffRerank:
    """Reranking stays off with embeddings."""

    def rerank(self, query: str, candidates: Sequence[str]) -> list[int]:
        """Refuse."""
        raise _off("Reranking")


class OffSync:
    """The cloud receives sync packages over HTTP; it never uploads one itself."""

    def upload(self, package: bytes) -> Mapping[str, object]:
        """Refuse."""
        raise _off("Sync upload")


class OffSso:
    """Company single sign-on set-up comes later."""

    def available(self) -> bool:
        """Not yet."""
        return False
