"""FastAPI app factory. Routes live under /v1; errors are RFC 9457 problem documents."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.routing import APIRoute

from shasmi import __version__
from shasmi.platform.authz import public_route
from shasmi.platform.errors import PROBLEM_JSON, install_problem_handlers
from shasmi.profiles import Profile, build

__all__ = ["create_app"]

PROBLEM_SCHEMA = {
    "type": "object",
    "required": ["type", "title", "status"],
    "properties": {
        "type": {"type": "string", "format": "uri"},
        "title": {"type": "string"},
        "status": {"type": "integer"},
        "detail": {"type": "string"},
        "instance": {"type": "string"},
        "errors": {"type": "array", "items": {"type": "object", "additionalProperties": {"type": "string"}}},
    },
}
ERROR_RESPONSES: dict[int | str, dict[str, object]] = {
    "default": {"description": "Error (RFC 9457)", "content": {PROBLEM_JSON: {"schema": PROBLEM_SCHEMA}}}
}


def operation_id(route: APIRoute) -> str:
    """Stable client method names: `<tag>_<function>`; renaming a function is a breaking change."""
    return f"{route.tags[0]}_{route.name}" if route.tags else route.name


def create_app(profile: Profile = Profile.TEST) -> FastAPI:
    """Build the app for a profile."""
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
    app.state.adapters = build(profile)
    install_problem_handlers(app)

    @app.middleware("http")
    async def request_id(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        request.state.request_id = str(uuid.uuid4())
        response = await call_next(request)
        response.headers["X-Request-Id"] = request.state.request_id
        return response

    @app.get("/health", tags=["ops"])
    @public_route("unversioned liveness probe; Electron polls it at start-up")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__, "profile": profile.value, "adapters": "fakes"}

    return app
