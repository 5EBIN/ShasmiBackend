"""/v1/orgs/{org_id}/projects/{project_id}: the contract after award (track T3): freeze, rules,
variations, contract sums, IPCs, and the seams for price adjustment, subcontractor certificates and claims.

Built in Sprint 3 T3 (shasmi.modules.post_contract). Freezing the contract (contract.lock), approving a
variation and certifying an IPC are CRITICAL keys: a multi-factor session at the route and a recent second
factor inside the command. Prepare and certify are a separation-of-duties pair, so one person never does
both on one IPC. The contract's rules come from the company defaults (the FIDIC 2017 preset until the
company sets its own) when it is frozen, and are then edited per contract.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Body, Query, Request
from fastapi.responses import JSONResponse

from shasmi.adapters.db import post_contract_repo as repo
from shasmi.adapters.db import project_repo
from shasmi.api.routes._http import (
    ACCEPTED,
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
from shasmi.modules._jobs import Job
from shasmi.modules.approvals.schemas import Decide
from shasmi.modules.post_contract import commands as pc
from shasmi.modules.post_contract.schemas import (
    Claim,
    ClaimCreate,
    ClaimList,
    ClaimPatch,
    Contract,
    ContractChange,
    ContractFreeze,
    ContractPatch,
    ContractSumList,
    IndexSchedule,
    Ipc,
    IpcChange,
    IpcCreate,
    IpcList,
    MaterialsIn,
    Milestones,
    SubCertificate,
    SubCertificateCreate,
    SubCertificateList,
    SumEntry,
    SumEntryCreate,
    Valuations,
    Variation,
    VariationChange,
    VariationCreate,
    VariationList,
    VariationPatch,
)
from shasmi.platform.http import Authorized, require
from shasmi.platform.uow import Caller

MERGE = "application/merge-patch+json"
__all__ = ["routes"]

routes = router("post_contract", "project")
P = "/orgs/{org_id}/projects/{project_id}"
C = P + "/contract"
VO = P + "/variations/{variation_id}"
IPC = P + "/ipcs/{ipc_id}"
SUBCERT = P + "/commitments/{commitment_id}/certificates"
PR = "project_id"


def _of(key: str) -> Any:
    """The ETag field of a response that wraps one row under `key`."""
    return lambda body: body.get(key, {}).get("version") if isinstance(body, dict) else None


def _version(body: Any) -> Any:
    return body.get("version") if isinstance(body, dict) else None


def _project(auth: Authorized) -> dict[str, Any]:
    uow = auth.uow
    found = project_repo.project_get(uow.session, uow.caller.org_id, project_of(auth))
    if found is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Project not found")
    return found


def _page(items: list[Any], offset: int, limit: int) -> dict[str, Any]:
    return {"items": items, "next_cursor": next_cursor(offset, limit, len(items))}


@routes.post(C + "/freeze", status_code=201, openapi_extra=IDEMPOTENT, response_model=ContractChange)
def freeze_contract(
    project_id: UUID,
    request: Request,
    body: ContractFreeze,
    caller: Annotated[Caller, require("contract.lock", project=PR, hold=False)],
) -> JSONResponse:
    """Freeze the awarded revision as the contract BOQ and take the company's default rules."""
    return dispatch(request, caller, "contract.freeze", body, On(project_id, etag=_of("contract")))


@routes.get(C)
def get_contract(auth: Annotated[Authorized, require("finance.read", project=PR)]) -> Contract:
    """The contract: baseline, sum, rules and milestone plan."""
    return Contract.model_validate(pc.contract_body(auth.uow, project_of(auth)))


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.patch(C, openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=ContractChange)
def patch_contract(
    project_id: UUID,
    request: Request,
    body: Annotated[ContractPatch, Body(media_type=MERGE)],
    caller: Annotated[Caller, require("contract.edit", project=PR, hold=False)],
) -> JSONResponse:
    """Change this contract's own rules (retention, advance, profit, indexation, notice periods)."""
    on = On(project_id, {}, if_match(request), _of("contract"))
    return dispatch(request, caller, "contract.update", body, on)


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.put(
    C + "/milestones", openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=ContractChange
)
def set_milestones(
    project_id: UUID,
    request: Request,
    body: Milestones,
    caller: Annotated[Caller, require("contract.edit", project=PR, hold=False)],
) -> JSONResponse:
    """Replace the milestone plan used for progress by milestone."""
    on = On(project_id, {}, if_match(request), _of("contract"))
    return dispatch(request, caller, "contract.milestones.set", body, on)


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.post(P + "/variations", status_code=201, openapi_extra=IDEMPOTENT, response_model=VariationChange)
def raise_variation(
    project_id: UUID,
    request: Request,
    body: VariationCreate,
    caller: Annotated[Caller, require("variation.raise", project=PR, hold=False)],
) -> JSONResponse:
    """Raise a variation by instruction or by request for proposal."""
    return dispatch(request, caller, "variation.raise", body, On(project_id, etag=_of("variation")))


@routes.get(P + "/variations")
def list_variations(
    auth: Annotated[Authorized, require("finance.read", project=PR)],
    status: Annotated[str | None, Query(max_length=20)] = None,
    limit: Limit = 50,
    cursor: Cursor = None,
) -> VariationList:
    """The contract's variations."""
    offset, uow = offset_of(cursor), auth.uow
    rows = repo.rows(
        uow.session,
        "variation_list",
        org=uow.caller.org_id,
        project=project_of(auth),
        status=status,
        limit=limit,
        offset=offset,
    )
    return VariationList.model_validate(_page([pc.variation_body(r) for r in rows], offset, limit))


@routes.get(VO)
def get_variation(
    variation_id: UUID, auth: Annotated[Authorized, require("finance.read", project=PR)]
) -> Variation:
    """One variation."""
    uow = auth.uow
    row = repo.row(
        uow.session, "variation_get", org=uow.caller.org_id, project=project_of(auth), id=variation_id
    )
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Variation not found")
    return Variation.model_validate(pc.variation_body(row))


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.patch(VO, openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=VariationChange)
def patch_variation(
    project_id: UUID,
    variation_id: UUID,
    request: Request,
    body: Annotated[VariationPatch, Body(media_type=MERGE)],
    caller: Annotated[Caller, require("variation.raise", project=PR, hold=False)],
) -> JSONResponse:
    """Change a variation before it is decided."""
    on = On(project_id, {"variation_id": variation_id}, if_match(request), _of("variation"))
    return dispatch(request, caller, "variation.update", body, on)


@routes.post(VO + "/approve", openapi_extra=IDEMPOTENT, response_model=VariationChange)
def approve_variation(
    project_id: UUID,
    variation_id: UUID,
    request: Request,
    body: Decide,
    caller: Annotated[Caller, require("variation.approve", project=PR, hold=False)],
) -> JSONResponse:
    """Approve a variation at its valued amount."""
    on = On(project_id, {"variation_id": variation_id}, etag=_of("variation"))
    return dispatch(request, caller, "variation.approve", body, on)


@routes.get(C + "/sums")
def list_contract_sums(
    auth: Annotated[Authorized, require("finance.read", project=PR)],
    limit: Limit = 200,
    cursor: Cursor = None,
) -> ContractSumList:
    """Provisional sums, prime cost sums and dayworks schedules, with what is spent against each."""
    offset, uow = offset_of(cursor), auth.uow
    rows = repo.rows(
        uow.session, "sum_list", org=uow.caller.org_id, project=project_of(auth), limit=limit, offset=offset
    )
    return ContractSumList.model_validate(_page([pc.sum_body(r) for r in rows], offset, limit))


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.post(C + "/sums/{sum_id}/entries", status_code=201, openapi_extra=IDEMPOTENT, response_model=SumEntry)
def record_sum_entry(
    project_id: UUID,
    sum_id: UUID,
    request: Request,
    body: SumEntryCreate,
    caller: Annotated[Caller, require("measurement.record", project=PR, hold=False)],
) -> JSONResponse:
    """Record spend against a contract sum (a daywork sheet, an instructed provisional sum)."""
    target = {"sum_id": sum_id}
    return dispatch(request, caller, "contract.sum.record", body, On(project_id, target, etag=_version))


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.post(P + "/ipcs", status_code=201, openapi_extra=IDEMPOTENT, response_model=IpcChange)
def open_ipc(
    project_id: UUID,
    request: Request,
    body: IpcCreate,
    caller: Annotated[Caller, require("ipc.prepare", project=PR, hold=False)],
) -> JSONResponse:
    """Open the next IPC period."""
    return dispatch(request, caller, "ipc.open", body, On(project_id, etag=_of("ipc")))


@routes.get(P + "/ipcs")
def list_ipcs(
    auth: Annotated[Authorized, require("finance.read", project=PR)], limit: Limit = 50, cursor: Cursor = None
) -> IpcList:
    """IPCs, newest first, each with its totals (lines left out)."""
    offset = offset_of(cursor)
    items = pc.ipcs_body(auth.uow, _project(auth), (limit, offset))
    return IpcList.model_validate(_page(items, offset, limit))


@routes.get(IPC)
def get_ipc(ipc_id: UUID, auth: Annotated[Authorized, require("finance.read", project=PR)]) -> Ipc:
    """One IPC with its valuation lines (ours beside theirs), materials on site and totals."""
    return Ipc.model_validate(pc.ipc_body(auth.uow, _project(auth), ipc_id))


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.put(
    IPC + "/valuations", openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=IpcChange
)
def set_valuations(
    project_id: UUID,
    ipc_id: UUID,
    request: Request,
    body: Valuations,
    caller: Annotated[Caller, require("ipc.prepare", project=PR, hold=False)],
) -> JSONResponse:
    """Replace the IPC's valuation lines (by quantity, percent complete or milestone)."""
    on = On(project_id, {"ipc_id": ipc_id}, if_match(request), _of("ipc"))
    return dispatch(request, caller, "ipc.valuations.set", body, on)


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.put(
    IPC + "/materials", openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=IpcChange
)
def set_materials(
    project_id: UUID,
    ipc_id: UUID,
    request: Request,
    body: MaterialsIn,
    caller: Annotated[Caller, require("ipc.prepare", project=PR, hold=False)],
) -> JSONResponse:
    """Replace the IPC's materials on site."""
    on = On(project_id, {"ipc_id": ipc_id}, if_match(request), _of("ipc"))
    return dispatch(request, caller, "ipc.materials.set", body, on)


@routes.post(IPC + "/submit", openapi_extra=IDEMPOTENT, response_model=IpcChange)
def submit_ipc(
    project_id: UUID,
    ipc_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("ipc.prepare", project=PR, hold=False)],
) -> JSONResponse:
    """Submit the IPC for certification."""
    return dispatch(request, caller, "ipc.submit", None, On(project_id, {"ipc_id": ipc_id}, etag=_of("ipc")))


@routes.post(IPC + "/certify", openapi_extra=IDEMPOTENT, response_model=IpcChange)
def certify_ipc(
    project_id: UUID,
    ipc_id: UUID,
    request: Request,
    body: Decide,
    caller: Annotated[Caller, require("ipc.certify", project=PR, hold=False)],
) -> JSONResponse:
    """Certify and lock the IPC (never by the person who submitted it)."""
    return dispatch(request, caller, "ipc.certify", body, On(project_id, {"ipc_id": ipc_id}, etag=_of("ipc")))


@routes.post(
    IPC + "/prints", status_code=202, openapi_extra=IDEMPOTENT, responses=ACCEPTED, response_model=Job
)
def print_ipc(
    ipc_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("finance.read", project=PR, hold=False)],
    format: Annotated[Literal["pdf", "xlsx"], Query()] = "pdf",
) -> JSONResponse:
    """Queue the payment certificate as a PDF or xlsx file."""
    on = On(UUID(request.path_params[PR]), {"ipc_id": ipc_id})
    return dispatch(request, caller, "ipc.print", pc.PrintIpc(format=format), on)


@routes.get(C + "/indices")
def get_indices(auth: Annotated[Authorized, require("finance.read", project=PR)]) -> IndexSchedule:
    """The price adjustment schedule (used only where the contract switches indexation on)."""
    pid = project_of(auth)
    pc.contract_body(auth.uow, pid)
    return IndexSchedule.model_validate(pc.indices_body(auth.uow, pid))


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.put(
    C + "/indices", openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=IndexSchedule
)
def set_indices(
    project_id: UUID,
    request: Request,
    body: IndexSchedule,
    caller: Annotated[Caller, require("contract.edit", project=PR, hold=False)],
) -> JSONResponse:
    """Replace the price adjustment schedule and its published index values (the contract's version)."""
    return dispatch(request, caller, "contract.indices.set", body, On(project_id, {}, if_match(request)))


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.post(SUBCERT, status_code=201, openapi_extra=IDEMPOTENT, response_model=SubCertificate)
def open_sub_certificate(
    project_id: UUID,
    commitment_id: UUID,
    request: Request,
    body: SubCertificateCreate,
    caller: Annotated[Caller, require("ipc.prepare", project=PR, hold=False)],
) -> JSONResponse:
    """Open a payment certificate to a subcontractor (seam)."""
    ids = {"commitment_id": commitment_id}
    return dispatch(request, caller, "subcert.open", body, On(project_id, ids, etag=_version))


@routes.get(SUBCERT)
def list_sub_certificates(
    commitment_id: UUID,
    auth: Annotated[Authorized, require("finance.read", project=PR)],
    limit: Limit = 50,
    cursor: Cursor = None,
) -> SubCertificateList:
    """A commitment's payment certificates (seam)."""
    offset, uow = offset_of(cursor), auth.uow
    rows = repo.rows(
        uow.session,
        "subcert_list",
        org=uow.caller.org_id,
        project=project_of(auth),
        commitment=commitment_id,
        limit=limit,
        offset=offset,
    )
    return SubCertificateList.model_validate(_page([pc.subcert_body(r) for r in rows], offset, limit))


@routes.post(SUBCERT + "/{certificate_id}/certify", openapi_extra=IDEMPOTENT, response_model=SubCertificate)
def certify_sub_certificate(
    commitment_id: UUID,
    certificate_id: UUID,
    request: Request,
    body: Decide,
    caller: Annotated[Caller, require("ipc.certify", project=PR, hold=False)],
) -> JSONResponse:
    """Certify a subcontractor's payment certificate (seam)."""
    ids = {"commitment_id": commitment_id, "certificate_id": certificate_id}
    on = On(UUID(request.path_params[PR]), ids, etag=_version)
    return dispatch(request, caller, "subcert.certify", body, on)


@routes.post(P + "/claims", status_code=201, openapi_extra=IDEMPOTENT, response_model=Claim)
def log_claim(
    project_id: UUID,
    request: Request,
    body: ClaimCreate,
    caller: Annotated[Caller, require("claim.manage", project=PR, hold=False)],
) -> JSONResponse:
    """Log a claim event; its notice and full-claim dates follow the contract's notice periods (seam)."""
    return dispatch(request, caller, "claim.create", body, On(project_id, etag=_version))


@routes.get(P + "/claims")
def list_claims(
    auth: Annotated[Authorized, require("claim.manage", project=PR)], limit: Limit = 50, cursor: Cursor = None
) -> ClaimList:
    """The claims register, nearest deadline first (seam)."""
    offset, uow = offset_of(cursor), auth.uow
    rows = repo.rows(
        uow.session, "claim_list", org=uow.caller.org_id, project=project_of(auth), limit=limit, offset=offset
    )
    return ClaimList.model_validate(_page([pc.claim_body(r) for r in rows], offset, limit))


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.patch(
    P + "/claims/{claim_id}", openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=Claim
)
def patch_claim(
    project_id: UUID,
    claim_id: UUID,
    request: Request,
    body: Annotated[ClaimPatch, Body(media_type=MERGE)],
    caller: Annotated[Caller, require("claim.manage", project=PR, hold=False)],
) -> JSONResponse:
    """Record a claim's notice, submission or outcome (seam)."""
    on = On(project_id, {"claim_id": claim_id}, if_match(request), _version)
    return dispatch(request, caller, "claim.update", body, on)
