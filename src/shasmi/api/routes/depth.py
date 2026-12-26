"""Track T10 (core depth): price codes, bill pagination, crews and hour totals on a project; company cost
codes, library versions and regional price books on the org (the last three are seams).

Sprint 3 T0 contract: every route has its final shape and permission check and answers 501 until T10
builds it. Price code and crew rates are net cost, so reading them needs cost.net.read. Publishing a
library version or a price book is the library's approval key (CRITICAL), like approving a library rate.
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import Body, Query
from fastapi.responses import JSONResponse

from shasmi.api.routes._http import (
    IDEMPOTENT,
    VERSIONED,
    VERSIONED_RESPONSES,
    Cursor,
    Limit,
    not_built,
    router,
    stub,
)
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
    PriceCodeChange,
    PriceCodeCreate,
    PriceCodeList,
    PriceCodePatch,
    PrintLayout,
)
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
T10 = "T10"
PR = "project_id"


@routes.post(
    P + "/price-codes", status_code=201, openapi_extra=stub(T10, IDEMPOTENT), response_model=PriceCodeChange
)
def create_price_code(
    body: PriceCodeCreate, caller: Annotated[Caller, require("boq.rate.edit", project=PR, hold=False)]
) -> JSONResponse:
    """Add a stored rate items can take."""
    not_built("price_code.create", T10)


@routes.get(P + "/price-codes", openapi_extra=stub(T10))
def list_price_codes(
    auth: Annotated[Authorized, require("cost.net.read", project=PR)],
    limit: Limit = 200,
    cursor: Cursor = None,
) -> PriceCodeList:
    """The project's price codes and how many items use each."""
    not_built("price code list", T10)


@routes.patch(
    PC, openapi_extra=stub(T10, VERSIONED), responses=VERSIONED_RESPONSES, response_model=PriceCodeChange
)
def patch_price_code(
    price_code_id: UUID,
    body: Annotated[PriceCodePatch, Body(media_type=MERGE)],
    caller: Annotated[Caller, require("boq.rate.edit", project=PR, hold=False)],
) -> JSONResponse:
    """Change a price code; a new rate reprices every item on it."""
    not_built("price_code.update", T10)


@routes.delete(
    PC, openapi_extra=stub(T10, VERSIONED), responses=VERSIONED_RESPONSES, response_model=PriceCodeChange
)
def delete_price_code(
    price_code_id: UUID, caller: Annotated[Caller, require("boq.rate.edit", project=PR, hold=False)]
) -> JSONResponse:
    """Remove a price code no item uses."""
    not_built("price_code.delete", T10)


@routes.put(
    P + "/items/{node_id}/price-code",
    openapi_extra=stub(T10, VERSIONED),
    responses=VERSIONED_RESPONSES,
    response_model=PriceCodeChange,
)
def set_item_price_code(
    node_id: UUID,
    body: ItemPriceCode,
    caller: Annotated[Caller, require("boq.rate.edit", project=PR, hold=False)],
) -> JSONResponse:
    """Put an item on a price code, or take it off (If-Match is the item's version)."""
    not_built("price_code.assign", T10)


@routes.get(P + "/print-layout", openapi_extra=stub(T10))
def get_print_layout(auth: Annotated[Authorized, require("project.read", project=PR)]) -> PrintLayout:
    """Bill pagination for prints."""
    not_built("print layout read", T10)


@routes.put(
    P + "/print-layout",
    openapi_extra=stub(T10, VERSIONED),
    responses=VERSIONED_RESPONSES,
    response_model=PrintLayout,
)
def set_print_layout(
    body: PrintLayout, caller: Annotated[Caller, require("boq.structure.edit", project=PR, hold=False)]
) -> JSONResponse:
    """Set page breaks, page totals, collection pages and the summary page."""
    not_built("print_layout.set", T10)


@routes.post(P + "/crews", status_code=201, openapi_extra=stub(T10, IDEMPOTENT), response_model=Crew)
def create_crew(
    body: CrewCreate, caller: Annotated[Caller, require("ra.edit", project=PR, hold=False)]
) -> JSONResponse:
    """Add a crew with its output rate and members."""
    not_built("crew.create", T10)


@routes.get(P + "/crews", openapi_extra=stub(T10))
def list_crews(
    auth: Annotated[Authorized, require("cost.net.read", project=PR)],
    limit: Limit = 200,
    cursor: Cursor = None,
) -> CrewList:
    """The project's crews."""
    not_built("crew list", T10)


@routes.patch(CREW, openapi_extra=stub(T10, VERSIONED), responses=VERSIONED_RESPONSES, response_model=Crew)
def patch_crew(
    crew_id: UUID,
    body: Annotated[CrewPatch, Body(media_type=MERGE)],
    caller: Annotated[Caller, require("ra.edit", project=PR, hold=False)],
) -> JSONResponse:
    """Change a crew; build-ups using it recompute their hours."""
    not_built("crew.update", T10)


@routes.get(P + "/hours", openapi_extra=stub(T10))
def get_hours(
    auth: Annotated[Authorized, require("project.read", project=PR)],
    by: Annotated[Literal["ITEM", "RESOURCE"], Query()] = "ITEM",
    limit: Limit = 200,
    cursor: Cursor = None,
) -> HourTotals:
    """Labour and plant hours and durations, by item or by resource."""
    not_built("hour totals", T10)


@routes.put(
    P + "/cost-code-links",
    openapi_extra=stub(T10, VERSIONED),
    responses=VERSIONED_RESPONSES,
    response_model=CostCodeLinks,
)
def set_cost_code_links(
    body: CostCodeLinks, caller: Annotated[Caller, require("boq.structure.edit", project=PR, hold=False)]
) -> JSONResponse:
    """Replace the cost codes on the project's items and resources (seam)."""
    not_built("costcode.links.set", T10)


@org_routes.post(
    "/orgs/{org_id}/cost-codes", status_code=201, openapi_extra=stub(T10, IDEMPOTENT), response_model=CostCode
)
def create_cost_code(
    body: CostCodeCreate, caller: Annotated[Caller, require("costcode.manage", hold=False)]
) -> JSONResponse:
    """Add a company cost code (seam)."""
    not_built("costcode.create", T10)


@org_routes.get("/orgs/{org_id}/cost-codes", openapi_extra=stub(T10))
def list_cost_codes(
    auth: Annotated[Authorized, require("library.read")],
    scheme: Annotated[Literal["ACTIVITY", "PHASE", "DISCIPLINE", "OTHER"] | None, Query()] = None,
    limit: Limit = 200,
    cursor: Cursor = None,
) -> CostCodeList:
    """The company's cost codes (seam)."""
    not_built("cost code list", T10)


@org_routes.post(
    LIB + "/versions", status_code=201, openapi_extra=stub(T10, IDEMPOTENT), response_model=LibraryVersion
)
def publish_library_version(
    body: LibraryVersionCreate, caller: Annotated[Caller, require("library.rate.approve", hold=False)]
) -> JSONResponse:
    """Publish the company library as it is now (seam)."""
    not_built("library.version.publish", T10)


@org_routes.get(LIB + "/versions", openapi_extra=stub(T10))
def list_library_versions(
    auth: Annotated[Authorized, require("library.read")], limit: Limit = 50, cursor: Cursor = None
) -> LibraryVersionList:
    """Published library versions, newest first (seam)."""
    not_built("library version list", T10)


@org_routes.post(
    LIB + "/price-books", status_code=201, openapi_extra=stub(T10, IDEMPOTENT), response_model=PriceBook
)
def create_price_book(
    body: PriceBookCreate, caller: Annotated[Caller, require("library.rate.approve", hold=False)]
) -> JSONResponse:
    """Add a regional price book (seam)."""
    not_built("library.price_book.create", T10)


@org_routes.get(LIB + "/price-books", openapi_extra=stub(T10))
def list_price_books(
    auth: Annotated[Authorized, require("library.read")], limit: Limit = 50, cursor: Cursor = None
) -> PriceBookList:
    """The company's price books (seam)."""
    not_built("price book list", T10)
