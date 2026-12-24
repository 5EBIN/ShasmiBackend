"""FastAPI app factory. Routes live under /v1; errors are RFC 9457 problem documents."""

from __future__ import annotations

import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from shasmi import __version__
from shasmi.core.problems import Problem, ProblemType, ShasmiError
from shasmi.profiles import Profile, build

__all__ = ["create_app"]

PROBLEM_JSON = "application/problem+json"


def _problem(problem: Problem) -> JSONResponse:
    return JSONResponse(problem.to_json(), status_code=problem.type.status, media_type=PROBLEM_JSON)


def create_app(profile: Profile = Profile.TEST) -> FastAPI:
    """Build the app for a profile."""
    app = FastAPI(title="Shasmi API", version=__version__, openapi_url="/v1/openapi.json", docs_url=None)
    app.state.profile = profile
    app.state.adapters = build(profile)

    @app.middleware("http")
    async def request_id(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.request_id = str(uuid.uuid4())
        response = await call_next(request)
        response.headers["X-Request-Id"] = request.state.request_id
        return response

    @app.exception_handler(ShasmiError)
    async def shasmi_error(request: Request, exc: ShasmiError) -> JSONResponse:
        return _problem(exc.problem(getattr(request.state, "request_id", None)))

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            {"field": ".".join(str(p) for p in e.get("loc", ())[1:]), "message": str(e.get("msg", ""))}
            for e in exc.errors()
        ]
        problem = Problem(
            ProblemType.VALIDATION,
            "Request is not valid",
            None,
            getattr(request.state, "request_id", None),
            errors,
        )
        return _problem(problem)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        kind = ProblemType.NOT_FOUND if exc.status_code == 404 else ProblemType.INTERNAL
        return _problem(
            Problem(
                kind,
                "Not found" if exc.status_code == 404 else "Request failed",
                None,
                getattr(request.state, "request_id", None),
            )
        )

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception) -> JSONResponse:
        # Never leak internals: the request id is the only link to the server log.
        return _problem(
            Problem(
                ProblemType.INTERNAL, "Something went wrong", None, getattr(request.state, "request_id", None)
            )
        )

    @app.get("/v1/health", tags=["ops"])
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__, "profile": profile.value, "adapters": "fakes"}

    return app
