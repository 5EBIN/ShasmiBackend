"""FastAPI app factory. Routes live under /v1; errors are RFC 9457 problem documents."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.routing import APIRoute

from shasmi import __version__
from shasmi.api.contract import ERROR_RESPONSES, PROBLEM_SCHEMA
from shasmi.api.routes import include_routes
from shasmi.platform.authz import public_route
from shasmi.platform.errors import install_problem_handlers
from shasmi.platform.http import Platform, install
from shasmi.profiles import Adapters, Profile, build

__all__ = ["ERROR_RESPONSES", "PROBLEM_SCHEMA", "create_app"]


def operation_id(route: APIRoute) -> str:
    """Stable client method names: `<tag>_<function>`; renaming a function is a breaking change."""
    return f"{route.tags[0]}_{route.name}" if route.tags else route.name


def create_app(
    profile: Profile = Profile.TEST, platform: Platform | None = None, adapters: Adapters | None = None
) -> FastAPI:
    """Build the app for a profile; `platform` (database, sessions) is installed when given, and `adapters`
    replace the profile's own (CLOUD always passes its real ones from `shasmi.profiles.cloud`)."""
    app = FastAPI(
        title="Shasmi API",
        version=__version__,
        openapi_url="/v1/openapi.json",
        docs_url=None,
        redoc_url=None,
        responses=ERROR_RESPONSES,
        generate_unique_id_function=operation_id,
    )
    app.state.profile = profile
    app.state.adapters = adapters or build(profile)
    kind = "real" if adapters is not None and profile is Profile.CLOUD else "fakes"
    install_problem_handlers(app)
    if platform is not None:
        install(app, platform)

    @app.middleware("http")
    async def request_id(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        request.state.request_id = str(uuid.uuid4())
        response = await call_next(request)
        response.headers["X-Request-Id"] = request.state.request_id
        return response

    @app.get("/health", tags=["ops"])
    @public_route("unversioned liveness probe; Electron polls it at start-up")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__, "profile": profile.value, "adapters": kind}

    include_routes(app)
    return app
