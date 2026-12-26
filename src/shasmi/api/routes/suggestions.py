"""/v1 model suggestions (track T5's shasmi.ml.suggestions): list, accept, dismiss; matching an item to
past rate analyses (track S9's shasmi.ml.matching), which needs ra.edit on the item's bill like the copy
it proposes, and only finds past items in projects where the caller can read net cost.

Accepting runs the proposed command as the person accepting it, so it needs suggestion.accept and the
command's own permission; a proposal made stale by a later edit fails with 409 like any command.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import Field

from shasmi.api.routes._http import IDEMPOTENT, once, requires, router
from shasmi.api.types import StrictModel
from shasmi.ml import matching, suggestions
from shasmi.ml.suggestions import AcceptSuggestion, Suggestion
from shasmi.modules.registry import BUS
from shasmi.platform.http import current_caller, require
from shasmi.platform.ids import new_id
from shasmi.platform.uow import Caller

__all__ = ["projects", "routes"]

routes = router("suggestions")
projects = router("suggestions", "project")

ONE = "/orgs/{org_id}/suggestions/{suggestion_id}"


class SuggestionList(StrictModel):
    suggestions: Annotated[list[Suggestion], Field(max_length=500)]


class Decided(StrictModel):
    status: Literal["ACCEPTED", "DISMISSED"]
    result: dict[str, Any] | None = None


@projects.get("/orgs/{org_id}/projects/{project_id}/suggestions")
def list_suggestions(
    project_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("project.read", project="project_id", hold=False)],
    subject_id: Annotated[UUID | None, Query()] = None,
) -> SuggestionList:
    """Open suggestions for the project, or for one item, best first."""
    rt = request.app.state.platform.runtime
    return SuggestionList(suggestions=suggestions.open_for(rt, caller, project_id, subject_id))


@projects.post(
    "/orgs/{org_id}/projects/{project_id}/items/{node_id}/rate-matches",
    openapi_extra=IDEMPOTENT,
    response_model=SuggestionList,
    status_code=201,
)
def match_past_rates(
    project_id: UUID,
    node_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("ra.edit", bill="node_id", hold=False)],
) -> JSONResponse:
    """Find build-ups of similar past items for this item; returns its open rate-match suggestions."""
    rt, adapters = request.app.state.platform.runtime, request.app.state.adapters

    def work() -> tuple[int, Any]:
        ports = matching.MatchPorts(adapters.flags, adapters.rerank)
        found = matching.suggest_rate_matches(rt, caller, project_id, node_id, ports)
        return 201, SuggestionList(suggestions=found).model_dump(mode="json")

    return once(request, caller, {}, work)


class AcceptChoice(StrictModel):
    """Optional body: which of the suggestion's options to accept (none: as proposed). A rate match offers
    `accept_rate`, which also prices the item by the copied build-up."""

    option: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")] | None = None


@routes.post(ONE + "/accept", openapi_extra=IDEMPOTENT, response_model=Decided)
@requires("suggestion.accept", per="suggestion")
def accept_suggestion(
    suggestion_id: UUID,
    request: Request,
    caller: Annotated[Caller, Depends(current_caller)],
    body: AcceptChoice | None = None,
) -> JSONResponse:
    """Accept: the proposed command (or a chosen option of it) runs as you; the suggestion is marked
    accepted with it."""
    rt = request.app.state.platform.runtime
    option = body.option if body else None
    req = AcceptSuggestion(suggestion_id=suggestion_id, client_command_id=new_id(), option=option)

    def work() -> tuple[int, Any]:
        out = suggestions.accept(rt, caller, BUS, req)
        return out.status_code, {"status": "ACCEPTED", "result": out.body}

    return once(request, caller, {"option": option}, work)


@routes.post(ONE + "/dismiss", openapi_extra=IDEMPOTENT, response_model=Decided)
@requires("suggestion.accept", per="suggestion")
def dismiss_suggestion(
    suggestion_id: UUID, request: Request, caller: Annotated[Caller, Depends(current_caller)]
) -> JSONResponse:
    """Dismiss: nothing changes in the project."""
    rt = request.app.state.platform.runtime

    def work() -> tuple[int, Any]:
        suggestions.dismiss(rt, caller, suggestion_id)
        return 200, {"status": "DISMISSED"}

    return once(request, caller, {}, work)
