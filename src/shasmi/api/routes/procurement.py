"""/v1/orgs/{org_id}/projects/{project_id}: bid leveling (track T2); /v1/orgs/{org_id}/vendors: the
company directory of subcontractors and suppliers.

Built in Sprint 3 T2 (shasmi.modules.procurement). Quotes and the levelled grid are cost side
(cost.net.read). The award is the CRITICAL half of the recommend/approve pair (separation of duties),
so it needs a multi-factor session and, inside the command, a recent second factor. The bidder portal
routes stay a seam answering 501: the outside bidder's own sign-in and the invitation email come later,
and submitting checks quote.submit, the one external key.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Body, Query, Request
from fastapi.responses import JSONResponse

from shasmi.adapters.db import procurement_repo, project_repo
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
    not_built,
    offset_of,
    project_of,
    router,
    stub,
)
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules.procurement import commands as proc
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
from shasmi.platform.uow import Caller, UnitOfWork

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


def _version(body: Any) -> Any:
    return body.get("version") if isinstance(body, dict) else None


def _project(auth: Authorized) -> dict[str, Any]:
    row = project_repo.project_get(auth.uow.session, auth.uow.caller.org_id, project_of(auth))
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return row


def _in_project(uow: UnitOfWork, project: UUID, package: UUID) -> None:
    if procurement_repo.package_get(uow.session, uow.caller.org_id, project, package) is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")


@routes.post(P + "/packages", status_code=201, openapi_extra=IDEMPOTENT, response_model=Package)
def create_package(
    project_id: UUID,
    body: PackageCreate,
    request: Request,
    caller: Annotated[Caller, require(EDIT, project="project_id", hold=False)],
) -> JSONResponse:
    """Make a subcontract or material package from BOQ items."""
    return dispatch(request, caller, "package.create", body, On(project_id, etag=_version))


@routes.get(P + "/packages")
def list_packages(
    auth: Annotated[Authorized, require("project.read", project="project_id")],
    category: Annotated[Literal["S", "M"] | None, Query()] = None,
    limit: Limit = 50,
    cursor: Cursor = None,
) -> PackageList:
    """The project's packages."""
    offset, uow = offset_of(cursor), auth.uow
    rows = procurement_repo.package_list(
        uow.session, uow.caller.org_id, project_of(auth), category, (limit, offset)
    )
    items = proc.packages_body(uow, rows)
    return PackageList.model_validate({"items": items, "next_cursor": next_cursor(offset, limit, len(rows))})


@routes.get(PKG)
def get_package(
    package_id: UUID, auth: Annotated[Authorized, require("project.read", project="project_id")]
) -> Package:
    """One package with its alternates."""
    return Package.model_validate(proc.package_body(auth.uow, project_of(auth), package_id))


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.patch(PKG, openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=Package)
def patch_package(
    project_id: UUID,
    package_id: UUID,
    request: Request,
    body: Annotated[PackagePatch, Body(media_type=MERGE)],
    caller: Annotated[Caller, require(EDIT, project="project_id", hold=False)],
) -> JSONResponse:
    """Change a package's name, currency, due date or status."""
    on = On(project_id, {"package_id": package_id}, if_match(request), _version)
    return dispatch(request, caller, "package.update", body, on)


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.put(PKG + "/items", openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=Package)
def set_package_items(
    project_id: UUID,
    package_id: UUID,
    request: Request,
    body: PackageItems,
    caller: Annotated[Caller, require(EDIT, project="project_id", hold=False)],
) -> JSONResponse:
    """Replace the BOQ items and resources in a package."""
    on = On(project_id, {"package_id": package_id}, if_match(request), _version)
    return dispatch(request, caller, "package.items.set", body, on)


@routes.post(PKG + "/alternates", status_code=201, openapi_extra=IDEMPOTENT, response_model=Alternate)
def create_alternate(
    project_id: UUID,
    package_id: UUID,
    request: Request,
    body: AlternateCreate,
    caller: Annotated[Caller, require(EDIT, project="project_id", hold=False)],
) -> JSONResponse:
    """Add an alternate beside the base bid."""
    on = On(project_id, {"package_id": package_id}, etag=_version)
    return dispatch(request, caller, "package.alternate.create", body, on)


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.post(PKG + "/quotes", status_code=201, openapi_extra=IDEMPOTENT, response_model=Quote)
def create_quote(
    project_id: UUID,
    package_id: UUID,
    request: Request,
    body: QuoteCreate,
    caller: Annotated[Caller, require(EDIT, project="project_id", hold=False)],
) -> JSONResponse:
    """Enter a quote from a directory vendor (lines, inclusions, exclusions, qualifications)."""
    on = On(project_id, {"package_id": package_id}, etag=_version)
    return dispatch(request, caller, "quote.create", body, on)


@routes.get(PKG + "/quotes")
def list_quotes(
    package_id: UUID,
    auth: Annotated[Authorized, require("cost.net.read", project="project_id")],
    limit: Limit = 50,
    cursor: Cursor = None,
) -> QuoteList:
    """A package's quotes."""
    offset, uow = offset_of(cursor), auth.uow
    _in_project(uow, project_of(auth), package_id)
    rows = procurement_repo.quote_list(uow.session, uow.caller.org_id, package_id, limit=limit, offset=offset)
    items = proc.quote_bodies(uow, rows, auth.decision.field_classes, lines=False)
    return QuoteList.model_validate({"items": items, "next_cursor": next_cursor(offset, limit, len(rows))})


@routes.get(QUOTE)
def get_quote(
    quote_id: UUID, auth: Annotated[Authorized, require("cost.net.read", project="project_id")]
) -> Quote:
    """One quote with its lines and qualifications."""
    body = proc.quote_body(auth.uow, project_of(auth), quote_id, auth.decision.field_classes)
    return Quote.model_validate(body)


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.patch(QUOTE, openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=Quote)
def patch_quote(
    project_id: UUID,
    quote_id: UUID,
    request: Request,
    body: Annotated[QuotePatch, Body(media_type=MERGE)],
    caller: Annotated[Caller, require(EDIT, project="project_id", hold=False)],
) -> JSONResponse:
    """Normalise a quote (currency rate, discount) or reject it."""
    on = On(project_id, {"quote_id": quote_id}, if_match(request), _version)
    return dispatch(request, caller, "quote.update", body, on)


@routes.patch(
    QUOTE + "/lines/{line_id}",
    openapi_extra=VERSIONED,
    responses=VERSIONED_RESPONSES,
    response_model=QuoteLine,
)
def patch_quote_line(
    quote_id: UUID,
    line_id: UUID,
    request: Request,
    body: Annotated[QuoteLinePatch, Body(media_type=MERGE)],
    caller: Annotated[Caller, require(EDIT, project="project_id", hold=False)],
) -> JSONResponse:
    """Map a quoted line, set its scope, or plug a missing price (own rate or another bidder's)."""
    project_id = UUID(str(request.path_params["project_id"]))  # checked by require() above
    on = On(project_id, {"quote_id": quote_id, "line_id": line_id}, if_match(request), _version)
    return dispatch(request, caller, "quote.line.update", body, on)


@routes.get(PKG + "/leveling")
def get_leveling(
    package_id: UUID, auth: Annotated[Authorized, require("cost.net.read", project="project_id")]
) -> Leveling:
    """The levelled grid: every item across every bidder, normalised, with plugs and flags."""
    lv = proc.level_package(auth.uow, _project(auth), package_id)
    return Leveling.model_validate(proc.leveling_body(lv))


@routes.post(PKG + "/soft-award", openapi_extra=IDEMPOTENT, response_model=Award)
def soft_award(
    project_id: UUID,
    package_id: UUID,
    request: Request,
    body: SoftAward,
    caller: Annotated[Caller, require("award.recommend", project="project_id", hold=False)],
) -> JSONResponse:
    """Recommend a bidder (soft award) before the final award."""
    return dispatch(request, caller, "award.recommend", body, On(project_id, {"package_id": package_id}))


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.post(PKG + "/award", openapi_extra=IDEMPOTENT, response_model=Award)
def award_package(
    project_id: UUID,
    package_id: UUID,
    request: Request,
    body: AwardCreate,
    caller: Annotated[Caller, require("award.approve", project="project_id", hold=False)],
) -> JSONResponse:
    """Award to a quote: make the subcontract or purchase order and push the rates into the BOQ."""
    return dispatch(request, caller, "award.approve", body, On(project_id, {"package_id": package_id}))


@routes.get(P + "/commitments")
def list_commitments(
    auth: Annotated[Authorized, require("finance.read", project="project_id")],
    limit: Limit = 50,
    cursor: Cursor = None,
) -> CommitmentList:
    """Subcontracts and purchase orders made by awards."""
    offset, uow = offset_of(cursor), auth.uow
    rows = procurement_repo.commitment_list(
        uow.session, uow.caller.org_id, project_of(auth), limit=limit, offset=offset
    )
    items = [proc.commitment_body(r) for r in rows]
    return CommitmentList.model_validate(
        {"items": items, "next_cursor": next_cursor(offset, limit, len(rows))}
    )


@routes.get(P + "/commitments/{commitment_id}")
def get_commitment(
    commitment_id: UUID, auth: Annotated[Authorized, require("finance.read", project="project_id")]
) -> Commitment:
    """One subcontract or purchase order."""
    uow = auth.uow
    row = procurement_repo.commitment_get(uow.session, uow.caller.org_id, project_of(auth), commitment_id)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return Commitment.model_validate(proc.commitment_body(row))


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


@org_routes.post("/orgs/{org_id}/vendors", status_code=201, openapi_extra=IDEMPOTENT, response_model=Vendor)
def create_vendor(
    body: VendorCreate, request: Request, caller: Annotated[Caller, require("vendor.manage", hold=False)]
) -> JSONResponse:
    """Add a subcontractor or supplier to the directory."""
    return dispatch(request, caller, "vendor.create", body, On(etag=_version))


@org_routes.get("/orgs/{org_id}/vendors")
def list_vendors(
    auth: Annotated[Authorized, require("vendor.manage")],
    q: Annotated[str | None, Query(max_length=100)] = None,
    trade: Annotated[str | None, Query(max_length=60)] = None,
    limit: Limit = 50,
    cursor: Cursor = None,
) -> VendorList:
    """The directory, searchable by name and trade."""
    offset, uow = offset_of(cursor), auth.uow
    rows = procurement_repo.vendor_list(
        uow.session, uow.caller.org_id, (q, trade), limit=limit, offset=offset
    )
    items = [proc.vendor_body(r) for r in rows]
    return VendorList.model_validate({"items": items, "next_cursor": next_cursor(offset, limit, len(rows))})


@org_routes.get(VENDOR)
def get_vendor(vendor_id: UUID, auth: Annotated[Authorized, require("vendor.manage")]) -> Vendor:
    """One directory entry."""
    row = procurement_repo.vendor_get(auth.uow.session, auth.uow.caller.org_id, vendor_id)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return Vendor.model_validate(proc.vendor_body(row))


@org_routes.patch(VENDOR, openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=Vendor)
def patch_vendor(
    vendor_id: UUID,
    request: Request,
    body: Annotated[VendorPatch, Body(media_type=MERGE)],
    caller: Annotated[Caller, require("vendor.manage", hold=False)],
) -> JSONResponse:
    """Change a directory entry, or mark it inactive."""
    on = On(None, {"vendor_id": vendor_id}, if_match(request), _version)
    return dispatch(request, caller, "vendor.update", body, on)
