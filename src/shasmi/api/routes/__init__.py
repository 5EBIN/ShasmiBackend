"""The /v1 routers (track T4). `include_routes` mounts them all on the app."""

from __future__ import annotations

from fastapi import FastAPI

from shasmi.api.routes import boq, library, projects, session

__all__ = ["include_routes"]


def include_routes(app: FastAPI) -> None:
    """Mount every /v1 router."""
    for r in (session.routes, projects.routes, projects.one, boq.routes, library.routes):
        app.include_router(r)
