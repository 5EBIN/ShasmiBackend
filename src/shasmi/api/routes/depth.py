"""Track T10 (core depth): price codes, bill pagination, crews and hour totals on a project; company cost
codes, library versions and regional price books on the org (the last three are seams).

Price code and crew rates are net cost, so reading them needs cost.net.read. Publishing a library version
or a price book is the library's approval key (CRITICAL), like approving a library rate. The print layout
and the cost code links are one document per project: their version is the ETag (1 before the first set).
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Body, Query, Request
from fastapi.responses import JSONResponse

from shasmi.adapters.db import depth_repo, estimate_repo, project_repo
from shasmi.api.routes._http import (
    IDEMPOTENT,
    VERSIONED,
    VERSIONED_RESPONSES,
    Cursor,
    Limit,
    On,
    dispatch,
    if_match,
    next_cursor,
    offset_of,
    project_of,
    router,
)
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.engine import Workbook
from shasmi.modules import _kit
from shasmi.modules.boq.crews import crew_rows
from shasmi.modules.boq.depth import (
    CostCode,
    CostCodeCreate,
    CostCodeLinks,
    CostCodeList,
    Crew,
    CrewCreate,
    CrewList,
    CrewPatch,
    HourTotals,
    ItemPriceCode,
    PriceCode,
    PriceCodeChange,
    PriceCodeCreate,
    PriceCodeList,
    PriceCodePatch,
    PrintLayout,
)
from shasmi.modules.boq.hours import hours_of
from shasmi.modules.boq.layout import VERSION_KEY, layout_body
from shasmi.modules.boq.pricing import estimate_of
from shasmi.modules.library.versions import (
    LibraryVersion,
    LibraryVersionCreate,
    LibraryVersionList,
    PriceBook,
    PriceBookCreate,
    PriceBookList,
)
from shasmi.platform.http import Authorized, require
from shasmi.platform.uow import Caller

MERGE = "application/merge-patch+json"
__all__ = ["org_routes", "routes"]

routes = router("core_depth", "project")
org_routes = router("core_depth", "org")
P = "/orgs/{org_id}/projects/{project_id}"
PC = P + "/price-codes/{price_code_id}"
CREW = P + "/crews/{crew_id}"
LIB = "/orgs/{org_id}/library"
PR = "project_id"


HoursPerDay = Annotated[str | None, Query(pattern=r"^(1?[0-9]|2[0-4])(\.[0-9]{1,2})?$")]


def _pc_etag(body: Any) -> Any:
    return body["price_code"]["version"] if body.get("price_code") else None


def _version(body: Any) -> Any:
    return body.get("version")


def _etag_from_body(reply: JSONResponse) -> JSONResponse:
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


@routes.post(P + "/price-codes", status_code=201, openapi_extra=IDEMPOTENT, response_model=PriceCodeChange)
def create_price_code(
    project_id: UUID,
    body: PriceCodeCreate,
    request: Request,
    caller: Annotated[Caller, require("boq.rate.edit", project=PR, hold=False)],
) -> JSONResponse:
    """Add a stored rate items can take."""
    return dispatch(request, caller, "price_code.create", body, On(project_id, etag=_pc_etag))


@routes.get(P + "/price-codes")
def list_price_codes(
    auth: Annotated[Authorized, require("cost.net.read", project=PR)],
    limit: Limit = 200,
    cursor: Cursor = None,
) -> PriceCodeList:
    """The project's price codes and how many items use each."""
    off = offset_of(cursor)
    rows = depth_repo.price_code_list(auth.uow.session, auth.uow.caller.org_id, project_of(auth), limit, off)
    items = _kit.dump_rows(PriceCode, rows)
    return PriceCodeList.model_validate({"items": items, "next_cursor": next_cursor(off, limit, len(rows))})


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.patch(PC, openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=PriceCodeChange)
def patch_price_code(
    project_id: UUID,
    price_code_id: UUID,
    request: Request,
    body: Annotated[PriceCodePatch, Body(media_type=MERGE)],
    caller: Annotated[Caller, require("boq.rate.edit", project=PR, hold=False)],
) -> JSONResponse:
    """Change a price code; a new rate reprices every item on it."""
    on = On(project_id, {"price_code_id": price_code_id}, if_match(request), _pc_etag)
    return dispatch(request, caller, "price_code.update", body, on)


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.delete(PC, openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=PriceCodeChange)
def delete_price_code(
    project_id: UUID,
    price_code_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("boq.rate.edit", project=PR, hold=False)],
) -> JSONResponse:
    """Remove a price code no item uses."""
    on = On(project_id, {"price_code_id": price_code_id}, if_match(request))
    return dispatch(request, caller, "price_code.delete", None, on)


@routes.put(
    P + "/items/{node_id}/price-code",
    openapi_extra=VERSIONED,
    responses=VERSIONED_RESPONSES,
    response_model=PriceCodeChange,
)
def set_item_price_code(
    project_id: UUID,
    node_id: UUID,
    request: Request,
    body: ItemPriceCode,
    caller: Annotated[Caller, require("boq.rate.edit", project=PR, hold=False)],
) -> JSONResponse:
    """Put an item on a price code, or take it off (If-Match is the item's version)."""
    on = On(project_id, {"node_id": node_id}, if_match(request))
    return dispatch(request, caller, "price_code.assign", body, on)


@routes.get(P + "/print-layout", response_model=PrintLayout)
def get_print_layout(auth: Annotated[Authorized, require("project.read", project=PR)]) -> JSONResponse:
    """Bill pagination for prints (the ETag is its version, "1" before one is set)."""
    body, version = layout_body(auth.uow, project_of(auth))
    return JSONResponse(body, headers={"ETag": f'"{version}"', "Cache-Control": "no-store"})


@routes.put(
    P + "/print-layout", openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=PrintLayout
)
def set_print_layout(
    project_id: UUID,
    request: Request,
    body: PrintLayout,
    caller: Annotated[Caller, require("boq.structure.edit", project=PR, hold=False)],
) -> JSONResponse:
    """Set page breaks, page totals, collection pages and the summary page."""
    on = On(project_id, expected_version=if_match(request))
    return _etag_from_body(dispatch(request, caller, "print_layout.set", body, on))


@routes.post(P + "/crews", status_code=201, openapi_extra=IDEMPOTENT, response_model=Crew)
def create_crew(
    project_id: UUID,
    body: CrewCreate,
    request: Request,
    caller: Annotated[Caller, require("ra.edit", project=PR, hold=False)],
) -> JSONResponse:
    """Add a crew with its output rate and members."""
    return dispatch(request, caller, "crew.create", body, On(project_id, etag=_version))


@routes.get(P + "/crews")
def list_crews(
    auth: Annotated[Authorized, require("cost.net.read", project=PR)],
    limit: Limit = 200,
    cursor: Cursor = None,
) -> CrewList:
    """The project's crews."""
    off = offset_of(cursor)
    rows = depth_repo.crew_list(auth.uow.session, auth.uow.caller.org_id, project_of(auth), limit, off)
    items = crew_rows(auth.uow, rows)
    return CrewList.model_validate({"items": items, "next_cursor": next_cursor(off, limit, len(rows))})


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.patch(CREW, openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=Crew)
def patch_crew(
    project_id: UUID,
    crew_id: UUID,
    request: Request,
    body: Annotated[CrewPatch, Body(media_type=MERGE)],
    caller: Annotated[Caller, require("ra.edit", project=PR, hold=False)],
) -> JSONResponse:
    """Change a crew; build-ups using it recompute their hours."""
    on = On(project_id, {"crew_id": crew_id}, if_match(request), _version)
    return dispatch(request, caller, "crew.update", body, on)


@routes.get(P + "/hours")
def get_hours(
    auth: Annotated[Authorized, require("project.read", project=PR)],
    by: Annotated[Literal["ITEM", "RESOURCE"], Query()] = "ITEM",
    hours_per_day: HoursPerDay = None,
    limit: Limit = 200,
    cursor: Cursor = None,
) -> HourTotals:
    """Labour and plant hours and durations, by item or by resource. Day-rated resources and crews per hour
    convert with the company's working day (settings, default 8 hours) unless `hours_per_day` is given."""
    s, org, pid = auth.uow.session, auth.uow.caller.org_id, project_of(auth)
    project = project_repo.project_get(s, org, pid)
    if project is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    rows = estimate_repo.load_estimate(s, org, pid)
    hpd = depth_repo.working_day_hours(s, org) if hours_per_day is None else Decimal(hours_per_day)
    if hpd is not None and hpd <= 0:
        raise ShasmiError(ProblemType.VALIDATION, "hours_per_day must be above zero")
    h = hours_of(Workbook(estimate_of(project, rows)), rows, depth_repo.crew_resources(s, org, pid), hpd)
    if by == "ITEM":
        out: list[dict[str, Any]] = [
            {"node_id": k, "labour_hours": a, "plant_hours": b, "duration_days": c}
            for k, (a, b, c) in sorted(h.items.items())
        ]
    else:
        ids = {str(r["resource_code"]): r["id"] for r in rows.resources}
        out = [
            {"resource_id": ids[k], "labour_hours": a, "plant_hours": b}
            for k, (a, b) in sorted(h.resources.items())
        ]
    off = offset_of(cursor)
    page = out[off : off + limit]
    return HourTotals.model_validate(
        {"labour_hours": h.labour, "plant_hours": h.plant, "rows": page,
         "next_cursor": next_cursor(off, limit, len(page))}
    )  # fmt: skip


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.put(
    P + "/cost-code-links",
    openapi_extra=VERSIONED,
    responses=VERSIONED_RESPONSES,
    response_model=CostCodeLinks,
)
def set_cost_code_links(
    project_id: UUID,
    request: Request,
    body: CostCodeLinks,
    caller: Annotated[Caller, require("boq.structure.edit", project=PR, hold=False)],
) -> JSONResponse:
    """Replace the cost codes on the project's items and resources (seam; If-Match "1" before the first)."""
    on = On(project_id, expected_version=if_match(request))
    return _etag_from_body(dispatch(request, caller, "costcode.links.set", body, on))


@org_routes.post(
    "/orgs/{org_id}/cost-codes", status_code=201, openapi_extra=IDEMPOTENT, response_model=CostCode
)
def create_cost_code(
    body: CostCodeCreate, request: Request, caller: Annotated[Caller, require("costcode.manage", hold=False)]
) -> JSONResponse:
    """Add a company cost code (seam)."""
    return dispatch(request, caller, "costcode.create", body, On(etag=_version))


@org_routes.get("/orgs/{org_id}/cost-codes")
def list_cost_codes(
    auth: Annotated[Authorized, require("library.read")],
    scheme: Annotated[Literal["ACTIVITY", "PHASE", "DISCIPLINE", "OTHER"] | None, Query()] = None,
    limit: Limit = 200,
    cursor: Cursor = None,
) -> CostCodeList:
    """The company's cost codes (seam)."""
    off = offset_of(cursor)
    rows = depth_repo.cost_code_list(auth.uow.session, auth.uow.caller.org_id, scheme, limit, off)
    items = _kit.dump_rows(CostCode, rows)
    return CostCodeList.model_validate({"items": items, "next_cursor": next_cursor(off, limit, len(rows))})


@org_routes.post(LIB + "/versions", status_code=201, openapi_extra=IDEMPOTENT, response_model=LibraryVersion)
def publish_library_version(
    body: LibraryVersionCreate,
    request: Request,
    caller: Annotated[Caller, require("library.rate.approve", hold=False)],
) -> JSONResponse:
    """Publish the company library as it is now (seam)."""
    return dispatch(request, caller, "library.version.publish", body)


@org_routes.get(LIB + "/versions")
def list_library_versions(
    auth: Annotated[Authorized, require("library.read")], limit: Limit = 50, cursor: Cursor = None
) -> LibraryVersionList:
    """Published library versions, newest first (seam)."""
    off = offset_of(cursor)
    rows = depth_repo.library_version_list(auth.uow.session, auth.uow.caller.org_id, limit, off)
    items = _kit.dump_rows(LibraryVersion, rows)
    return LibraryVersionList.model_validate(
        {"items": items, "next_cursor": next_cursor(off, limit, len(rows))}
    )


@org_routes.post(LIB + "/price-books", status_code=201, openapi_extra=IDEMPOTENT, response_model=PriceBook)
def create_price_book(
    body: PriceBookCreate,
    request: Request,
    caller: Annotated[Caller, require("library.rate.approve", hold=False)],
) -> JSONResponse:
    """Add a regional price book (seam)."""
    return dispatch(request, caller, "library.price_book.create", body, On(etag=_version))


@org_routes.get(LIB + "/price-books")
def list_price_books(
    auth: Annotated[Authorized, require("library.read")], limit: Limit = 50, cursor: Cursor = None
) -> PriceBookList:
    """The company's price books (seam)."""
    off = offset_of(cursor)
    rows = depth_repo.price_book_list(auth.uow.session, auth.uow.caller.org_id, limit, off)
    items = _kit.dump_rows(PriceBook, rows)
    return PriceBookList.model_validate({"items": items, "next_cursor": next_cursor(off, limit, len(rows))})
