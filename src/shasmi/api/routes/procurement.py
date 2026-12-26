"""/v1/orgs/{org_id}/projects/{project_id}: bid leveling (track T2); /v1/orgs/{org_id}/vendors: the
company directory of subcontractors and suppliers.

Sprint 3 T0 contract: every route has its final shape and permission check and answers 501 until T2
builds it. Quotes and the levelled grid are cost side (cost.net.read). The award is the CRITICAL half
of the recommend/approve pair (separation of duties), so it needs a multi-factor session and, inside
the command, a recent second factor. The bidder portal routes are a seam: the outside bidder's own
sign-in comes later, and submitting checks quote.submit, the one external key.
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
from shasmi.modules.procurement.schemas import (
    Alternate,
    AlternateCreate,
    Award,
    AwardCreate,
    BidSubmit,
    Commitment,
    CommitmentList,
    InvitationCreate,
    InvitationList,
    Leveling,
    Package,
    PackageCreate,
    PackageItems,
    PackageList,
    PackagePatch,
    Quote,
    QuoteCreate,
    QuoteLine,
    QuoteLinePatch,
    QuoteList,
    QuotePatch,
    SoftAward,
    Vendor,
    VendorCreate,
    VendorList,
    VendorPatch,
)
from shasmi.platform.http import Authorized, require
from shasmi.platform.uow import Caller

MERGE = "application/merge-patch+json"
__all__ = ["org_routes", "routes"]

routes = router("procurement", "project")
org_routes = router("procurement", "org")
P = "/orgs/{org_id}/projects/{project_id}"
PKG = P + "/packages/{package_id}"
QUOTE = P + "/quotes/{quote_id}"
VENDOR = "/orgs/{org_id}/vendors/{vendor_id}"
EDIT = "procurement.edit"
T2 = "T2"


@routes.post(P + "/packages", status_code=201, openapi_extra=stub(T2, IDEMPOTENT), response_model=Package)
def create_package(
    body: PackageCreate, caller: Annotated[Caller, require(EDIT, project="project_id", hold=False)]
) -> JSONResponse:
    """Make a subcontract or material package from BOQ items."""
    not_built("package.create", T2)


@routes.get(P + "/packages", openapi_extra=stub(T2))
def list_packages(
    auth: Annotated[Authorized, require("project.read", project="project_id")],
    category: Annotated[Literal["S", "M"] | None, Query()] = None,
    limit: Limit = 50,
    cursor: Cursor = None,
) -> PackageList:
    """The project's packages."""
    not_built("package list", T2)


@routes.get(PKG, openapi_extra=stub(T2))
def get_package(
    package_id: UUID, auth: Annotated[Authorized, require("project.read", project="project_id")]
) -> Package:
    """One package with its alternates."""
    not_built("package read", T2)


@routes.patch(PKG, openapi_extra=stub(T2, VERSIONED), responses=VERSIONED_RESPONSES, response_model=Package)
def patch_package(
    package_id: UUID,
    body: Annotated[PackagePatch, Body(media_type=MERGE)],
    caller: Annotated[Caller, require(EDIT, project="project_id", hold=False)],
) -> JSONResponse:
    """Change a package's name, currency, due date or status."""
    not_built("package.update", T2)


@routes.put(
    PKG + "/items", openapi_extra=stub(T2, VERSIONED), responses=VERSIONED_RESPONSES, response_model=Package
)
def set_package_items(
    package_id: UUID,
    body: PackageItems,
    caller: Annotated[Caller, require(EDIT, project="project_id", hold=False)],
) -> JSONResponse:
    """Replace the BOQ items and resources in a package."""
    not_built("package.items.set", T2)


@routes.post(
    PKG + "/alternates", status_code=201, openapi_extra=stub(T2, IDEMPOTENT), response_model=Alternate
)
def create_alternate(
    package_id: UUID,
    body: AlternateCreate,
    caller: Annotated[Caller, require(EDIT, project="project_id", hold=False)],
) -> JSONResponse:
    """Add an alternate beside the base bid."""
    not_built("package.alternate.create", T2)


@routes.post(PKG + "/quotes", status_code=201, openapi_extra=stub(T2, IDEMPOTENT), response_model=Quote)
def create_quote(
    package_id: UUID,
    body: QuoteCreate,
    caller: Annotated[Caller, require(EDIT, project="project_id", hold=False)],
) -> JSONResponse:
    """Enter a quote from a directory vendor (lines, inclusions, exclusions, qualifications)."""
    not_built("quote.create", T2)


@routes.get(PKG + "/quotes", openapi_extra=stub(T2))
def list_quotes(
    package_id: UUID,
    auth: Annotated[Authorized, require("cost.net.read", project="project_id")],
    limit: Limit = 50,
    cursor: Cursor = None,
) -> QuoteList:
    """A package's quotes."""
    not_built("quote list", T2)


@routes.get(QUOTE, openapi_extra=stub(T2))
def get_quote(
    quote_id: UUID, auth: Annotated[Authorized, require("cost.net.read", project="project_id")]
) -> Quote:
    """One quote with its lines and qualifications."""
    not_built("quote read", T2)


@routes.patch(QUOTE, openapi_extra=stub(T2, VERSIONED), responses=VERSIONED_RESPONSES, response_model=Quote)
def patch_quote(
    quote_id: UUID,
    body: Annotated[QuotePatch, Body(media_type=MERGE)],
    caller: Annotated[Caller, require(EDIT, project="project_id", hold=False)],
) -> JSONResponse:
    """Normalise a quote (currency rate, discount) or reject it."""
    not_built("quote.update", T2)


@routes.patch(
    QUOTE + "/lines/{line_id}",
    openapi_extra=stub(T2, VERSIONED),
    responses=VERSIONED_RESPONSES,
    response_model=QuoteLine,
)
def patch_quote_line(
    quote_id: UUID,
    line_id: UUID,
    body: Annotated[QuoteLinePatch, Body(media_type=MERGE)],
    caller: Annotated[Caller, require(EDIT, project="project_id", hold=False)],
) -> JSONResponse:
    """Map a quoted line, set its scope, or plug a missing price (own rate or another bidder's)."""
    not_built("quote.line.update", T2)


@routes.get(PKG + "/leveling", openapi_extra=stub(T2))
def get_leveling(
    package_id: UUID, auth: Annotated[Authorized, require("cost.net.read", project="project_id")]
) -> Leveling:
    """The levelled grid: every item across every bidder, normalised, with plugs and flags."""
    not_built("leveling read", T2)


@routes.post(PKG + "/soft-award", openapi_extra=stub(T2, IDEMPOTENT), response_model=Award)
def soft_award(
    package_id: UUID,
    body: SoftAward,
    caller: Annotated[Caller, require("award.recommend", project="project_id", hold=False)],
) -> JSONResponse:
    """Recommend a bidder (soft award) before the final award."""
    not_built("award.recommend", T2)


@routes.post(PKG + "/award", openapi_extra=stub(T2, IDEMPOTENT), response_model=Award)
def award_package(
    package_id: UUID,
    body: AwardCreate,
    caller: Annotated[Caller, require("award.approve", project="project_id", hold=False)],
) -> JSONResponse:
    """Award to a quote: make the subcontract or purchase order and push the rates into the BOQ."""
    not_built("award.approve", T2)


@routes.get(P + "/commitments", openapi_extra=stub(T2))
def list_commitments(
    auth: Annotated[Authorized, require("finance.read", project="project_id")],
    limit: Limit = 50,
    cursor: Cursor = None,
) -> CommitmentList:
    """Subcontracts and purchase orders made by awards."""
    not_built("commitment list", T2)


@routes.get(P + "/commitments/{commitment_id}", openapi_extra=stub(T2))
def get_commitment(
    commitment_id: UUID, auth: Annotated[Authorized, require("finance.read", project="project_id")]
) -> Commitment:
    """One subcontract or purchase order."""
    not_built("commitment read", T2)


@routes.post(
    PKG + "/invitations", status_code=201, openapi_extra=stub(T2, IDEMPOTENT), response_model=InvitationList
)
def invite_bidders(
    package_id: UUID,
    body: InvitationCreate,
    caller: Annotated[Caller, require(EDIT, project="project_id", hold=False)],
) -> JSONResponse:
    """Invite vendors to the outside bidder portal (seam)."""
    not_built("package.invite", T2)


@routes.post(PKG + "/bids", status_code=201, openapi_extra=stub(T2, IDEMPOTENT), response_model=Quote)
def submit_bid(
    package_id: UUID,
    body: BidSubmit,
    caller: Annotated[Caller, require("quote.submit", project="project_id", hold=False)],
) -> JSONResponse:
    """A bidder submits their own quote through the portal (seam)."""
    not_built("quote.submit", T2)


@org_routes.post(
    "/orgs/{org_id}/vendors", status_code=201, openapi_extra=stub(T2, IDEMPOTENT), response_model=Vendor
)
def create_vendor(
    body: VendorCreate, caller: Annotated[Caller, require("vendor.manage", hold=False)]
) -> JSONResponse:
    """Add a subcontractor or supplier to the directory."""
    not_built("vendor.create", T2)


@org_routes.get("/orgs/{org_id}/vendors", openapi_extra=stub(T2))
def list_vendors(
    auth: Annotated[Authorized, require("vendor.manage")],
    q: Annotated[str | None, Query(max_length=100)] = None,
    trade: Annotated[str | None, Query(max_length=60)] = None,
    limit: Limit = 50,
    cursor: Cursor = None,
) -> VendorList:
    """The directory, searchable by name and trade."""
    not_built("vendor list", T2)


@org_routes.get(VENDOR, openapi_extra=stub(T2))
def get_vendor(vendor_id: UUID, auth: Annotated[Authorized, require("vendor.manage")]) -> Vendor:
    """One directory entry."""
    not_built("vendor read", T2)


@org_routes.patch(
    VENDOR, openapi_extra=stub(T2, VERSIONED), responses=VERSIONED_RESPONSES, response_model=Vendor
)
def patch_vendor(
    vendor_id: UUID,
    body: Annotated[VendorPatch, Body(media_type=MERGE)],
    caller: Annotated[Caller, require("vendor.manage", hold=False)],
) -> JSONResponse:
    """Change a directory entry, or mark it inactive."""
    not_built("vendor.update", T2)
