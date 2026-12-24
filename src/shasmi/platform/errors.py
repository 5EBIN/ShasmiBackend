"""The one RFC 9457 error mapper. Every error source returns application/problem+json.

Only this module reads Pydantic's `.errors()`, and it drops each error's `input`, so a submitted rate
or personal detail is never echoed back.
"""

from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from shasmi.core.problems import Problem, ProblemType, ShasmiError

__all__ = ["PROBLEM_JSON", "install_problem_handlers"]

PROBLEM_JSON = "application/problem+json"
_BY_STATUS = {
    401: ProblemType.AUTHN_REQUIRED,
    403: ProblemType.AUTHZ_DENIED,
    404: ProblemType.NOT_FOUND,
    429: ProblemType.RATE_LIMITED,
    501: ProblemType.NOT_IMPLEMENTED,
}


def _rid(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def _send(problem: Problem, status: int | None = None) -> JSONResponse:
    return JSONResponse(
        problem.to_json() | ({"status": status} if status else {}),
        status_code=status or problem.type.status,
        media_type=PROBLEM_JSON,
    )


def install_problem_handlers(app: FastAPI) -> None:
    """Register handlers for service errors, validation errors, HTTP errors and anything unexpected."""

    @app.exception_handler(ShasmiError)
    async def shasmi_error(request: Request, exc: ShasmiError) -> JSONResponse:
        return _send(exc.problem(_rid(request)))

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            {"field": ".".join(str(p) for p in e.get("loc", ())[1:]), "message": str(e.get("msg", ""))}
            for e in exc.errors()
        ]  # 'input' deliberately dropped
        return _send(Problem(ProblemType.VALIDATION, "Request is not valid", None, _rid(request), errors))

    async def http_error(request: Request, exc: Exception) -> JSONResponse:
        status = getattr(exc, "status_code", 500)
        kind = _BY_STATUS.get(status, ProblemType.INTERNAL)
        title = "Not found" if kind is ProblemType.NOT_FOUND else "Request failed"
        return _send(Problem(kind, title, None, _rid(request)), status if status >= 400 else None)

    app.add_exception_handler(HTTPException, http_error)
    app.add_exception_handler(StarletteHTTPException, http_error)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception) -> JSONResponse:
        # Never leak internals: the request id is the only link to the server log.
        return _send(Problem(ProblemType.INTERNAL, "Something went wrong", None, _rid(request)))
