"""HTTP plumbing every /v1 router shares: security scheme, Idempotency-Key, If-Match, paging, dispatch.

Writes: the route checks the permission once (require(..., hold=False)), builds a Command from the
validated body and path ids, and CommandBus.dispatch checks again inside the command's transaction.
PUT/PATCH/DELETE carry If-Match with the root's version as a strong ETag ("3"); a missing header is
428 and an older version 412 (RFC 9110 13.1.1, RFC 6585 3). Every write needs an Idempotency-Key.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, NoReturn
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Request, Security
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyCookie
from pydantic import BaseModel

from shasmi.api.contract import PROBLEM_SCHEMA
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules._kit import TARGET
from shasmi.modules.boq.layout import VERSION_KEY
from shasmi.modules.registry import BUS
from shasmi.platform import idempotency
from shasmi.platform.bus import IdempotentRequest
from shasmi.platform.envelope import Command
from shasmi.platform.errors import PROBLEM_JSON
from shasmi.platform.http import SESSION_COOKIE, Authorized, current_caller
from shasmi.platform.idempotency import request_hash
from shasmi.platform.ids import new_id
from shasmi.platform.uow import Caller, UnitOfWork, transaction

__all__ = [
    "ACCEPTED",
    "IDEMPOTENT",
    "PROBLEM_RESPONSE",
    "VERSIONED",
    "VERSIONED_RESPONSES",
    "Cursor",
    "Limit",
    "Member",
    "On",
    "dispatch",
    "etag_from_body",
    "if_match",
    "next_cursor",
    "not_built",
    "offset_of",
    "once",
    "project_of",
    "requires",
    "router",
    "stub",
]

SESSION = APIKeyCookie(name=SESSION_COOKIE, scheme_name="session", auto_error=False)
_IDEM_PARAM = {
    "name": "Idempotency-Key",
    "in": "header",
    "required": True,
    "schema": {"type": "string", "minLength": 1, "maxLength": 255},
    "description": "Unique per logical request; a retry with the same key replays the first response.",
}
_IF_MATCH_PARAM = {
    "name": "If-Match",
    "in": "header",
    "required": True,
    "schema": {"type": "string", "maxLength": 24, "pattern": r'^"\d+"$'},
    "description": 'The ETag of the version you edited, e.g. "3".',
}
IDEMPOTENT: dict[str, Any] = {"parameters": [_IDEM_PARAM]}
VERSIONED: dict[str, Any] = {"parameters": [_IDEM_PARAM, _IF_MATCH_PARAM]}
PROBLEM_RESPONSE: dict[str, Any] = {"content": {PROBLEM_JSON: {"schema": PROBLEM_SCHEMA}}}
VERSIONED_RESPONSES: dict[int | str, dict[str, Any]] = {
    412: PROBLEM_RESPONSE | {"description": "If-Match names an older version"},
    428: PROBLEM_RESPONSE | {"description": "If-Match is missing"},
}
ACCEPTED: dict[int | str, dict[str, Any]] = {
    202: {
        "description": "Queued as a job; poll the job named in Location",
        "headers": {"Location": {"schema": {"type": "string", "maxLength": 200}}},
    }
}
Limit = Annotated[int, Query(ge=1, le=200)]
Cursor = Annotated[str | None, Query(max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")]


def requires[F: Callable[..., Any]](key: str, *, per: str) -> Callable[[F], F]:
    """Mark a list route that checks `key` on each `per` it returns (no single resource to check up front)."""

    def mark(func: F) -> F:
        func.__shasmi_permission__ = key  # type: ignore[attr-defined]
        func.__shasmi_checked_per__ = per  # type: ignore[attr-defined]
        return func

    return mark


def stub(track: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """openapi_extra for a planned operation (Sprint 2 S0): its contract is final, its handler answers
    501 until `track` builds it. `x-shasmi-stub` names the track; the handler removes it when built."""
    return (extra or {}) | {"x-shasmi-stub": track}


def not_built(command: str, track: str) -> NoReturn:
    """Answer 501 for a planned operation after its permission check passed."""
    raise ShasmiError(ProblemType.NOT_IMPLEMENTED, "Not built yet", f"{command} is planned in track {track}")


def _org_path(
    org_id: Annotated[UUID, Path(description="The organisation (every org route checks membership)")],
) -> UUID:
    return org_id


def _project_path(project_id: Annotated[UUID, Path(description="The project")]) -> UUID:
    return project_id


def router(tag: str, scope: Literal["none", "org", "project"] = "org") -> APIRouter:
    """A /v1 router: operations declare the session cookie as their security scheme and, for `org` and
    `project` routers, the {org_id} (and {project_id}) path parameters, so the OpenAPI document names
    every path variable (OpenAPI 3.1 4.8.9.1) even where the handler reads it through require()."""
    deps: list[Any] = [Security(SESSION)]
    if scope != "none":
        deps.append(Depends(_org_path))
    if scope == "project":
        deps.append(Depends(_project_path))
    return APIRouter(prefix="/v1", tags=[tag], dependencies=deps)


def offset_of(cursor: str | None) -> int:
    """Decode an opaque cursor (today an offset; clients must not rely on that)."""
    if cursor is None:
        return 0
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        if raw.startswith("o") and raw[1:].isdigit() and len(raw) < 12:
            return int(raw[1:])
    except ValueError:
        pass
    raise ShasmiError(ProblemType.VALIDATION, "Bad cursor")


def next_cursor(offset: int, limit: int, got: int) -> str | None:
    """The cursor of the next page, or None after the last."""
    if got < limit:
        return None
    return base64.urlsafe_b64encode(f"o{offset + limit}".encode()).decode().rstrip("=")


def etag_from_body(reply: JSONResponse) -> JSONResponse:
    """Move the version a document command put in its body into the ETag header."""
    data = json.loads(bytes(reply.body))
    version = data.pop(VERSION_KEY, None) if isinstance(data, dict) else None
    out = JSONResponse(data, status_code=reply.status_code)
    for k, v in reply.headers.items():
        if k.lower() not in {"content-length", "content-type"}:
            out.headers[k] = v
    if version is not None and reply.status_code < 300:
        out.headers["ETag"] = f'"{version}"'
    return out


def if_match(request: Request) -> int:
    """The version in If-Match ("3"); 428 if missing, 412 for a weak or unreadable tag."""
    raw = request.headers.get("if-match")
    if raw is None:
        raise ShasmiError(
            ProblemType.PRECONDITION_REQUIRED, "If-Match is required", 'send the ETag you edited, e.g. "3"'
        )
    tag = raw.strip()
    if len(tag) > 24 or not (tag.startswith('"') and tag.endswith('"') and tag[1:-1].isdigit()):
        raise ShasmiError(ProblemType.PRECONDITION_FAILED, 'If-Match must be a strong ETag like "3"')
    version = int(tag[1:-1])
    if version < 1:  # versions start at 1, so "0" can never match (and the command envelope refuses it)
        raise ShasmiError(ProblemType.PRECONDITION_FAILED, "No version 0 exists", 'versions start at "1"')
    return version


def _idempotency(request: Request, payload: Mapping[str, Any]) -> IdempotentRequest:
    key = request.headers.get("idempotency-key")
    if not key:
        raise ShasmiError(ProblemType.VALIDATION, "Idempotency-Key header is required")
    return IdempotentRequest(key, request_hash(request.method, request.url.path, dict(payload)))


@dataclass(frozen=True, slots=True)
class On:
    """Where a command applies: its project, ids from the path, the If-Match version, the ETag field."""

    project_id: UUID | None = None
    ids: Mapping[str, UUID] = field(default_factory=dict)
    expected_version: int | None = None
    etag: Callable[[Any], Any] | None = None


def dispatch(
    request: Request, caller: Caller, type_: str, body: BaseModel | None, on: On | None = None
) -> JSONResponse:
    """Run one command through the bus and send its response (replays add Idempotent-Replayed)."""
    on = on or On()
    project_id, expected_version, etag = on.project_id, on.expected_version, on.etag
    payload: dict[str, Any] = {} if body is None else body.model_dump(mode="json", exclude_unset=True)
    if on.ids:
        payload[TARGET] = {k: str(v) for k, v in on.ids.items()}
    cmd = Command(
        type=type_,
        version=1,
        client_command_id=new_id(),
        org_id=caller.org_id,
        project_id=project_id,
        expected_version=expected_version,
        issued_at=datetime.now(UTC),
        payload=payload,
    )
    rt = request.app.state.platform.runtime
    try:
        out = BUS.dispatch(rt, caller, cmd, _idempotency(request, payload))
    except ShasmiError as exc:
        if expected_version is not None and exc.problem_type is ProblemType.CONFLICT_STALE_VERSION:
            raise ShasmiError(ProblemType.PRECONDITION_FAILED, exc.title, exc.detail) from None
        raise
    reply = _reply(out.status_code, out.body, out.replayed)
    if etag is not None and out.status_code < 300:
        version = etag(out.body)
        if version is not None:
            reply.headers["ETag"] = f'"{version}"'
    return reply


def _reply(status: int, body: Any, replayed: bool) -> JSONResponse:
    headers = {"Cache-Control": "no-store"} | ({"Idempotent-Replayed": "true"} if replayed else {})
    return JSONResponse(body, status_code=status, headers=headers)


def once(
    request: Request, caller: Caller, payload: Mapping[str, Any], work: Callable[[], tuple[int, Any]]
) -> JSONResponse:
    """Idempotency-Key for a write that runs its own transaction rather than a bus command (sync leases,
    package upload, suggestion decisions). The key is claimed in an outer transaction that holds it while
    `work` runs and stores the response after it, so a retry replays and a concurrent duplicate gets 409.
    If the outer commit fails after `work` committed, a retry runs `work` again: each of these is safe
    to repeat (a lease the device already holds is 409, uploads dedupe by receipt, a decided suggestion
    is 409)."""
    idem = _idempotency(request, payload)

    def run(uow: UnitOfWork) -> tuple[int, Any, bool]:
        replay = idempotency.begin(uow, idem.key, idem.request_hash)
        if replay is not None:
            return replay.status_code, replay.body, True
        status, body = work()
        return status, idempotency.finish(uow, idem.key, status, body), False

    rt = request.app.state.platform.runtime
    return _reply(*transaction(rt, caller, run, commit=True, attempts=1))


def project_of(auth: Authorized) -> UUID:
    """The project a passed check resolved (routes that require(..., project=...) always have one)."""
    if auth.resource.project_id is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return auth.resource.project_id


def _open(request: Request, caller: Annotated[Caller, Depends(current_caller)]) -> Iterator[UnitOfWork]:
    with UnitOfWork(request.app.state.platform.runtime, caller) as uow:
        yield uow  # read-only: never committed, rolled back on exit


Member = Annotated[UnitOfWork, Depends(_open)]
"""An open read transaction for an active member; the route must still require() what it reads."""
