"""/v1/orgs/{org_id}/projects/{project_id}: the contract after award (track T3): freeze, rules,
variations, contract sums, IPCs, and the seams for price adjustment, subcontractor certificates and claims.

Sprint 3 T0 contract: every route has its final shape and permission check and answers 501 until T3
builds it. Freezing the contract (contract.lock), approving a variation and certifying an IPC are
CRITICAL keys: a multi-factor session at the route and a recent second factor inside the command.
Prepare and certify are a separation-of-duties pair, so one person never does both on one IPC.
No rule value is assumed: retention, advance recovery, profit on variations, indexation and claim
notice periods come from the contract, which takes them from the company defaults when it is frozen.
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import Body, Query
from fastapi.responses import JSONResponse

from shasmi.api.routes._http import (
    ACCEPTED,
    IDEMPOTENT,
    VERSIONED,
    VERSIONED_RESPONSES,
    Cursor,
    Limit,
    not_built,
    router,
    stub,
)
from shasmi.modules._jobs import Job
from shasmi.modules.approvals.schemas import Decide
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
T3 = "T3"
PR = "project_id"


@routes.post(
    C + "/freeze", status_code=201, openapi_extra=stub(T3, IDEMPOTENT), response_model=ContractChange
)
def freeze_contract(
    body: ContractFreeze, caller: Annotated[Caller, require("contract.lock", project=PR, hold=False)]
) -> JSONResponse:
    """Freeze the awarded revision as the contract BOQ and take the company's default rules."""
    not_built("contract.freeze", T3)


@routes.get(C, openapi_extra=stub(T3))
def get_contract(auth: Annotated[Authorized, require("finance.read", project=PR)]) -> Contract:
    """The contract: baseline, sum, rules and milestone plan."""
    not_built("contract read", T3)


@routes.patch(
    C, openapi_extra=stub(T3, VERSIONED), responses=VERSIONED_RESPONSES, response_model=ContractChange
)
def patch_contract(
    body: Annotated[ContractPatch, Body(media_type=MERGE)],
    caller: Annotated[Caller, require("contract.edit", project=PR, hold=False)],
) -> JSONResponse:
    """Change this contract's own rules (retention, advance, profit, indexation, notice periods)."""
    not_built("contract.update", T3)


@routes.put(
    C + "/milestones",
    openapi_extra=stub(T3, VERSIONED),
    responses=VERSIONED_RESPONSES,
    response_model=ContractChange,
)
def set_milestones(
    body: Milestones, caller: Annotated[Caller, require("contract.edit", project=PR, hold=False)]
) -> JSONResponse:
    """Replace the milestone plan used for progress by milestone."""
    not_built("contract.milestones.set", T3)


@routes.post(
    P + "/variations", status_code=201, openapi_extra=stub(T3, IDEMPOTENT), response_model=VariationChange
)
def raise_variation(
    body: VariationCreate, caller: Annotated[Caller, require("variation.raise", project=PR, hold=False)]
) -> JSONResponse:
    """Raise a variation by instruction or by request for proposal."""
    not_built("variation.raise", T3)


@routes.get(P + "/variations", openapi_extra=stub(T3))
def list_variations(
    auth: Annotated[Authorized, require("finance.read", project=PR)],
    status: Annotated[str | None, Query(max_length=20)] = None,
    limit: Limit = 50,
    cursor: Cursor = None,
) -> VariationList:
    """The contract's variations."""
    not_built("variation list", T3)


@routes.get(VO, openapi_extra=stub(T3))
def get_variation(
    variation_id: UUID, auth: Annotated[Authorized, require("finance.read", project=PR)]
) -> Variation:
    """One variation."""
    not_built("variation read", T3)


@routes.patch(
    VO, openapi_extra=stub(T3, VERSIONED), responses=VERSIONED_RESPONSES, response_model=VariationChange
)
def patch_variation(
    variation_id: UUID,
    body: Annotated[VariationPatch, Body(media_type=MERGE)],
    caller: Annotated[Caller, require("variation.raise", project=PR, hold=False)],
) -> JSONResponse:
    """Change a variation before it is decided."""
    not_built("variation.update", T3)


@routes.post(VO + "/approve", openapi_extra=stub(T3, IDEMPOTENT), response_model=VariationChange)
def approve_variation(
    variation_id: UUID,
    body: Decide,
    caller: Annotated[Caller, require("variation.approve", project=PR, hold=False)],
) -> JSONResponse:
    """Approve a variation at its valued amount."""
    not_built("variation.approve", T3)


@routes.get(C + "/sums", openapi_extra=stub(T3))
def list_contract_sums(
    auth: Annotated[Authorized, require("finance.read", project=PR)],
    limit: Limit = 200,
    cursor: Cursor = None,
) -> ContractSumList:
    """Provisional sums, prime cost sums and dayworks schedules, with what is spent against each."""
    not_built("contract sum list", T3)


@routes.post(
    C + "/sums/{sum_id}/entries", status_code=201, openapi_extra=stub(T3, IDEMPOTENT), response_model=SumEntry
)
def record_sum_entry(
    sum_id: UUID,
    body: SumEntryCreate,
    caller: Annotated[Caller, require("measurement.record", project=PR, hold=False)],
) -> JSONResponse:
    """Record spend against a contract sum (a daywork sheet, an instructed provisional sum)."""
    not_built("contract.sum.record", T3)


@routes.post(P + "/ipcs", status_code=201, openapi_extra=stub(T3, IDEMPOTENT), response_model=IpcChange)
def open_ipc(
    body: IpcCreate, caller: Annotated[Caller, require("ipc.prepare", project=PR, hold=False)]
) -> JSONResponse:
    """Open the next IPC period."""
    not_built("ipc.open", T3)


@routes.get(P + "/ipcs", openapi_extra=stub(T3))
def list_ipcs(
    auth: Annotated[Authorized, require("finance.read", project=PR)], limit: Limit = 50, cursor: Cursor = None
) -> IpcList:
    """IPCs, newest first."""
    not_built("ipc list", T3)


@routes.get(IPC, openapi_extra=stub(T3))
def get_ipc(ipc_id: UUID, auth: Annotated[Authorized, require("finance.read", project=PR)]) -> Ipc:
    """One IPC: valuation lines (ours beside theirs), materials on site and totals."""
    not_built("ipc read", T3)


@routes.put(
    IPC + "/valuations",
    openapi_extra=stub(T3, VERSIONED),
    responses=VERSIONED_RESPONSES,
    response_model=IpcChange,
)
def set_valuations(
    ipc_id: UUID, body: Valuations, caller: Annotated[Caller, require("ipc.prepare", project=PR, hold=False)]
) -> JSONResponse:
    """Replace the IPC's valuation lines (by quantity, percent complete or milestone)."""
    not_built("ipc.valuations.set", T3)


@routes.put(
    IPC + "/materials",
    openapi_extra=stub(T3, VERSIONED),
    responses=VERSIONED_RESPONSES,
    response_model=IpcChange,
)
def set_materials(
    ipc_id: UUID, body: MaterialsIn, caller: Annotated[Caller, require("ipc.prepare", project=PR, hold=False)]
) -> JSONResponse:
    """Replace the IPC's materials on site."""
    not_built("ipc.materials.set", T3)


@routes.post(IPC + "/submit", openapi_extra=stub(T3, IDEMPOTENT), response_model=IpcChange)
def submit_ipc(
    ipc_id: UUID, caller: Annotated[Caller, require("ipc.prepare", project=PR, hold=False)]
) -> JSONResponse:
    """Submit the IPC for certification."""
    not_built("ipc.submit", T3)


@routes.post(IPC + "/certify", openapi_extra=stub(T3, IDEMPOTENT), response_model=IpcChange)
def certify_ipc(
    ipc_id: UUID, body: Decide, caller: Annotated[Caller, require("ipc.certify", project=PR, hold=False)]
) -> JSONResponse:
    """Certify and lock the IPC (never by the person who prepared it)."""
    not_built("ipc.certify", T3)


@routes.post(
    IPC + "/prints",
    status_code=202,
    openapi_extra=stub(T3, IDEMPOTENT),
    responses=ACCEPTED,
    response_model=Job,
)
def print_ipc(
    ipc_id: UUID,
    caller: Annotated[Caller, require("finance.read", project=PR, hold=False)],
    format: Annotated[Literal["pdf", "xlsx"], Query()] = "pdf",
) -> JSONResponse:
    """Queue the payment certificate as a PDF or xlsx file."""
    not_built("ipc.print", T3)


@routes.get(C + "/indices", openapi_extra=stub(T3))
def get_indices(auth: Annotated[Authorized, require("finance.read", project=PR)]) -> IndexSchedule:
    """The price adjustment schedule (seam; used only where the contract switches indexation on)."""
    not_built("contract indices read", T3)


@routes.put(
    C + "/indices",
    openapi_extra=stub(T3, VERSIONED),
    responses=VERSIONED_RESPONSES,
    response_model=IndexSchedule,
)
def set_indices(
    body: IndexSchedule, caller: Annotated[Caller, require("contract.edit", project=PR, hold=False)]
) -> JSONResponse:
    """Replace the price adjustment schedule and its published index values (seam)."""
    not_built("contract.indices.set", T3)


@routes.post(SUBCERT, status_code=201, openapi_extra=stub(T3, IDEMPOTENT), response_model=SubCertificate)
def open_sub_certificate(
    commitment_id: UUID,
    body: SubCertificateCreate,
    caller: Annotated[Caller, require("ipc.prepare", project=PR, hold=False)],
) -> JSONResponse:
    """Open a payment certificate to a subcontractor (seam)."""
    not_built("subcert.open", T3)


@routes.get(SUBCERT, openapi_extra=stub(T3))
def list_sub_certificates(
    commitment_id: UUID,
    auth: Annotated[Authorized, require("finance.read", project=PR)],
    limit: Limit = 50,
    cursor: Cursor = None,
) -> SubCertificateList:
    """A commitment's payment certificates (seam)."""
    not_built("subcert list", T3)


@routes.post(
    SUBCERT + "/{certificate_id}/certify", openapi_extra=stub(T3, IDEMPOTENT), response_model=SubCertificate
)
def certify_sub_certificate(
    commitment_id: UUID,
    certificate_id: UUID,
    body: Decide,
    caller: Annotated[Caller, require("ipc.certify", project=PR, hold=False)],
) -> JSONResponse:
    """Certify a subcontractor's payment certificate (seam)."""
    not_built("subcert.certify", T3)


@routes.post(P + "/claims", status_code=201, openapi_extra=stub(T3, IDEMPOTENT), response_model=Claim)
def log_claim(
    body: ClaimCreate, caller: Annotated[Caller, require("claim.manage", project=PR, hold=False)]
) -> JSONResponse:
    """Log a claim event; its notice and full-claim dates follow the contract's notice periods (seam)."""
    not_built("claim.create", T3)


@routes.get(P + "/claims", openapi_extra=stub(T3))
def list_claims(
    auth: Annotated[Authorized, require("claim.manage", project=PR)], limit: Limit = 50, cursor: Cursor = None
) -> ClaimList:
    """The claims register, nearest deadline first (seam)."""
    not_built("claim list", T3)


@routes.patch(
    P + "/claims/{claim_id}",
    openapi_extra=stub(T3, VERSIONED),
    responses=VERSIONED_RESPONSES,
    response_model=Claim,
)
def patch_claim(
    claim_id: UUID,
    body: Annotated[ClaimPatch, Body(media_type=MERGE)],
    caller: Annotated[Caller, require("claim.manage", project=PR, hold=False)],
) -> JSONResponse:
    """Record a claim's notice, submission or outcome (seam)."""
    not_built("claim.update", T3)
