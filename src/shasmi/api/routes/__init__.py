"""The /v1 routers (track T4). `include_routes` mounts them all on the app."""

from __future__ import annotations

from fastapi import FastAPI

from shasmi.api.routes import (
    admin,
    approvals,
    boq,
    cashflow,
    depth,
    estimates,
    library,
    post_contract,
    procurement,
    projects,
    ra,
    reports,
    session,
    settings,
    suggestions,
    sync,
    takeoff,
)

__all__ = ["include_routes"]


def include_routes(app: FastAPI) -> None:
    """Mount every /v1 router."""
    for r in (
        session.routes, projects.routes, projects.one, boq.routes, library.routes, library.org_routes,
        ra.routes, reports.routes,
        approvals.routes, admin.me, admin.routes, admin.projects,
        sync.projects, sync.routes, suggestions.projects, suggestions.routes,
        estimates.routes, procurement.routes, procurement.org_routes, post_contract.routes, settings.routes,
        takeoff.routes, cashflow.routes, depth.routes, depth.org_routes,
    ):  # fmt: skip
        app.include_router(r)
