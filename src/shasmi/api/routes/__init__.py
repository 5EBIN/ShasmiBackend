"""The /v1 routers (track T4). `include_routes` mounts them all on the app."""

from __future__ import annotations

from fastapi import FastAPI

from shasmi.api.routes import (
    admin,
    approvals,
    boq,
    library,
    projects,
    ra,
    reports,
    session,
    suggestions,
    sync,
)

__all__ = ["include_routes"]


def include_routes(app: FastAPI) -> None:
    """Mount every /v1 router."""
    for r in (
        session.routes, projects.routes, projects.one, boq.routes, library.routes, library.org_routes,
        ra.routes, reports.routes,
        approvals.routes, admin.me, admin.routes, admin.projects,
        sync.projects, sync.routes, suggestions.projects, suggestions.routes,
    ):  # fmt: skip
        app.include_router(r)
