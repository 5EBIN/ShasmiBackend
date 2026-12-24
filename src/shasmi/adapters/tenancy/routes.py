"""Where an org's data lives. POOL = the shared database (RLS); SILO = a dedicated database (paid tier).

`tenant_routes` is control-plane data: shasmi_app has no access to it, so the router reads it through
its own engine (a platform login), never through a request's unit of work.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import Engine, text

from shasmi.ports.protocols import TenantRoute

__all__ = ["ControlPlaneTenantRouter", "SingleDatabaseRouter"]

_ROUTE = text("SELECT tier, dsn_secret_ref FROM shasmi.tenant_routes WHERE org_id = :org")


class SingleDatabaseRouter:
    """Every org on one database: desktop-lite ('local') and the cloud pool before any silo exists."""

    def __init__(self, dsn_secret_ref: str) -> None:
        self._ref = dsn_secret_ref

    def route(self, org_id: UUID) -> TenantRoute:
        """The one database."""
        return TenantRoute(org_id, "POOL", self._ref)


class ControlPlaneTenantRouter:
    """Reads tenant_routes; orgs without a row live on the pool."""

    def __init__(self, control_plane: Engine, pool_ref: str) -> None:
        self._engine, self._pool = control_plane, pool_ref

    def route(self, org_id: UUID) -> TenantRoute:
        """The org's route, or the pool."""
        with self._engine.connect() as c:
            row = c.execute(_ROUTE, {"org": org_id}).first()
        if row is None:
            return TenantRoute(org_id, "POOL", self._pool)
        return TenantRoute(org_id, str(row.tier), str(row.dsn_secret_ref))
