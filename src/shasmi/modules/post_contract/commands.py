"""Contract after award (Sprint 3 T3): freeze, rules, milestones, variations, contract sums, IPCs, the price
adjustment schedule, and the seams for subcontractor certificates and claims.

Freezing takes the awarded tender revision's snapshot as the contract BOQ (it never changes after) and the
company's default rules, or the FIDIC 2017 preset while the company has set none. Every rule is then the
contract's own and edited per contract. An IPC is valued line by line against the frozen rates, all to
date, and its certificate comes from `certificate.compute`. Certifying writes the totals once (the next
IPC's "previous certified"), the period's ledger rows and a `post_contract.ipc_certified` event (track T7
mails it); the database then locks the IPC. Prepare and certify are a separation-of-duties pair: the
person who submitted an IPC can't certify it. Certify, approve and freeze are CRITICAL keys, so the bus
asks for a recent second factor.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, fields
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from shasmi.adapters.db import post_contract_repo as repo
from shasmi.adapters.db import revision_repo
from shasmi.api.types import StrictModel
from shasmi.core.money import D, engine_context
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.engine.rounding import RoundingPolicy
from shasmi.modules import _kit
from shasmi.modules.boq.pricing import policy_of
from shasmi.modules.notifications.events import IPC_CERTIFIED, IpcCertified
from shasmi.modules.post_contract import certificate as cert
from shasmi.modules.post_contract.schemas import (
    Claim,
    ClaimCreate,
    ClaimPatch,
    ContractFreeze,
    ContractPatch,
    ContractRules,
    ContractSum,
    IndexSchedule,
    IpcCreate,
    IpcTotals,
    MaterialsIn,
    Milestones,
    SubCertificate,
    SubCertificateCreate,
    SumEntryCreate,
    Valuations,
    Variation,
    VariationCreate,
    VariationPatch,
)
from shasmi.modules.reports.commands import job_body
from shasmi.platform.authz.decide import Decision
from shasmi.platform.bus import CommandBus, CommandResult, expect_version
from shasmi.platform.envelope import Command, Event
from shasmi.platform.ids import new_id
from shasmi.platform.uow import UnitOfWork

__all__ = [
    "FIDIC_2017",
    "PrintIpc",
    "claim_body",
    "contract_body",
    "defaults_body",
    "indices_body",
    "ipc_body",
    "ipc_report_rows",
    "ipcs_body",
    "register",
    "rules_of",
    "subcert_body",
    "sum_body",
    "terms_of",
    "variation_body",
]

# The preset a company starts from until it sets its own defaults (FIDIC 2017 Red Book): retention 10%
# with half released at taking-over (14.3(iii), 14.9), advance repaid at 25% of each IPC once IPCs pass
# 10% of the contract sum (14.2.3), payment 56 days after the Statement (14.7), profit on variations 5%
# (12.3), indexation off (13.7 needs a schedule), claim notice 28 days and full claim 84 days after the
# contractor became aware (20.2.1, 20.2.4). The retention limit and the minimum IPC are contract data.
FIDIC_2017 = ContractRules(
    retention_pct=Decimal(10),
    retention_cap_pct=None,
    retention_release_at_taking_over_pct=Decimal(50),
    advance_recovery_pct=Decimal(25),
    advance_recovery_start_pct=Decimal(10),
    payment_days=56,
    min_ipc_amount=None,
    variation_profit_pct=Decimal(5),
    indexation_enabled=False,
    claim_notice_days=28,
    claim_full_days=84,
)
_RULE_KEYS = tuple(ContractRules.model_fields)
_SUM_KIND = {"PS": "PROVISIONAL", "PC": "PRIME_COST", "DAYWORK": "DAYWORK"}
_DECIDED = frozenset({"APPROVED", "REJECTED", "WITHDRAWN"})
_IPC_FIELDS = tuple(IpcTotals.model_fields)


class PrintIpc(StrictModel):
    """Print an IPC as a PDF or xlsx file."""

    format: Literal["pdf", "xlsx"] = "pdf"


def _s(v: Any) -> Any:
    return str(v) if isinstance(v, Decimal | UUID) else v.isoformat() if isinstance(v, date) else v


def _project(uow: UnitOfWork, cmd: Command) -> dict[str, Any]:
    return _kit.open_project(uow, cmd.project_id, editing=False)


def _p(uow: UnitOfWork, project: UUID, **extra: Any) -> dict[str, Any]:
    return {"org": uow.caller.org_id, "project": project} | extra


def _rev(uow: UnitOfWork, project: UUID) -> int:
    return revision_repo.current_rev(uow.session, uow.caller.org_id, project)


def _missing(what: str) -> ShasmiError:
    return ShasmiError(ProblemType.NOT_FOUND, f"{what} not found")


def _locked(title: str, detail: str | None = None) -> ShasmiError:
    return ShasmiError(ProblemType.CONFLICT_LOCKED, title, detail)


def _invalid(title: str, detail: str | None = None) -> ShasmiError:
    return ShasmiError(ProblemType.VALIDATION, title, detail)


# --- rules and terms -----------------------------------------------------------------------------
def rules_of(row: Mapping[str, Any]) -> ContractRules:
    """The rules held on a contract or company defaults row."""
    return ContractRules.model_validate({k: row[k] for k in _RULE_KEYS})


def _defaults(uow: UnitOfWork) -> tuple[ContractRules, int]:
    row = repo.row(uow.session, "defaults_get", org=uow.caller.org_id)
    return (FIDIC_2017, 1) if row is None else (rules_of(row), int(row["version"]))


def defaults_body(uow: UnitOfWork) -> dict[str, Any]:
    """The company's default contract rules (the FIDIC 2017 preset, version 1, until it sets its own)."""
    rules, version = _defaults(uow)
    return {"rules": rules.model_dump(mode="json"), "version": version}


def _terms(uow: UnitOfWork, project: UUID) -> dict[str, Any]:
    row = repo.row(uow.session, "terms_get", **_p(uow, project))
    if row is None:
        raise _missing("Contract")
    return row


def contract_body(uow: UnitOfWork, project: UUID) -> dict[str, Any]:
    """The contract as the API returns it (404 before it is frozen)."""
    t = _terms(uow, project)
    milestones = repo.rows(uow.session, "milestones", **_p(uow, project))
    return {
        "project_id": str(project),
        "baseline_snapshot_id": str(t["baseline_snapshot_id"]),
        "contract_sum": _s(t["contract_sum"]),
        "advance_amount": _s(t["advance_amount"]),
        "vat_pct": _s(t["vat_pct"]),
        "rules": rules_of(t).model_dump(mode="json"),
        "milestones": [{k: _s(v) for k, v in m.items()} for m in milestones],
        "taking_over_on": _s(t["taking_over_on"]),
        "defects_expiry_on": _s(t["defects_expiry_on"]),
        "frozen_at": t["frozen_at"].isoformat(),
        "frozen_by": str(t["frozen_by"]),
        "version": int(t["version"]),
    }


def terms_of(uow: UnitOfWork, project: UUID, t: Mapping[str, Any] | None = None) -> cert.Terms:
    """The contract's terms for the certificate maths (indices included)."""
    t = t or _terms(uow, project)
    schedule = indices_body(uow, project)
    indices = tuple(
        cert.Index(
            ln["index_code"],
            Decimal(ln["weight"]),
            Decimal(ln["base_value"]),
            {m: Decimal(v) for m, v in ln["values"].items()},
        )
        for ln in schedule["lines"]
    )
    fixed = schedule["fixed_part"]
    return cert.Terms(
        contract_sum=t["contract_sum"],
        retention_pct=t["retention_pct"],
        retention_cap_pct=t["retention_cap_pct"],
        release_at_taking_over_pct=t["retention_release_at_taking_over_pct"],
        advance_amount=t["advance_amount"],
        advance_recovery_pct=t["advance_recovery_pct"],
        advance_recovery_start_pct=t["advance_recovery_start_pct"],
        vat_pct=t["vat_pct"],
        min_ipc_amount=t["min_ipc_amount"],
        indexation=bool(t["indexation_enabled"]),
        fixed_part=None if fixed is None else Decimal(fixed),
        indices=indices,
        taking_over_on=t["taking_over_on"],
        defects_expiry_on=t["defects_expiry_on"],
    )


def _rule_params(rules: ContractRules) -> dict[str, Any]:
    return {k: getattr(rules, k) for k in _RULE_KEYS}


def _freeze(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(ContractFreeze, cmd)
    project = _project(uow, cmd)
    s, org, pid = uow.session, uow.caller.org_id, project["id"]
    if repo.row(s, "terms_get", **_p(uow, pid)) is not None:
        raise _locked("This contract is already frozen")
    revision = revision_repo.revision_get(s, org, pid, p.revision_id)
    if revision is None:
        raise _missing("Revision")
    base, _ = _defaults(uow)
    given = p.rules.model_dump(exclude_unset=True) if p.rules is not None else {}
    rules = base.model_copy(update=given)
    at = uow.now()
    snapshot = revision["snapshot_id"]
    params = _p(
        uow,
        pid,
        snapshot=snapshot,
        contract_sum=p.contract_sum,
        advance_amount=p.advance_amount,
        vat_pct=p.vat_pct,
        by=uow.caller.user_id,
        at=at,
    )
    repo.run(s, "terms_insert", params | _rule_params(rules))
    for ln in repo.rows(s, "baseline_sums", org=org, snapshot=snapshot):
        repo.run(
            s,
            "sum_insert",
            _p(
                uow,
                pid,
                id=new_id(),
                kind=_SUM_KIND[ln["sum_kind"]],
                item=ln["node_id"],
                description=ln["description"][:500],
                budget=ln["gross_total"],
            ),
        )
    body = {"rev": _rev(uow, pid), "contract": contract_body(uow, pid)}
    detail = {"revision_id": str(p.revision_id), "contract_sum": str(p.contract_sum)}
    return CommandResult(body, 201, "contract", pid, detail)


def _contract_update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _kit.parse(ContractPatch, cmd)
    raw = {k: v for k, v in cmd.payload.items() if k != _kit.TARGET}
    project = _project(uow, cmd)
    pid = project["id"]
    t = _terms(uow, pid)
    lock = repo.row(uow.session, "terms_lock", **_p(uow, pid))
    expect_version(int(lock["version"] if lock else 0), cmd.expected_version)
    rules = rules_of(t).model_dump(mode="json")
    rules.update(raw.get("rules") or {})
    merged = ContractRules.model_validate(rules)
    cur = {k: t[k] for k in ("advance_amount", "vat_pct", "taking_over_on", "defects_expiry_on")}
    patch = ContractPatch.model_validate({k: v for k, v in raw.items() if k != "rules"})
    cur |= {k: getattr(patch, k) for k in patch.model_fields_set if k != "rules"}
    to, dx = cur["taking_over_on"], cur["defects_expiry_on"]
    if dx is not None and (to is None or dx < to):
        raise _invalid("The defects period ends after taking-over", "set taking_over_on first")
    repo.run(uow.session, "terms_update", _p(uow, pid, **cur) | _rule_params(merged))
    body = {"rev": _rev(uow, pid), "contract": contract_body(uow, pid)}
    return CommandResult(body, 200, "contract", pid, {"fields": sorted(raw)})


def _milestones(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(Milestones, cmd)
    project = _project(uow, cmd)
    s, pid = uow.session, project["id"]
    t = _terms(uow, pid)
    lock = repo.row(s, "terms_lock", **_p(uow, pid))
    expect_version(int(lock["version"] if lock else 0), cmd.expected_version)
    items = {
        r["node_id"]
        for r in repo.rows(s, "baseline_items", org=uow.caller.org_id, snapshot=t["baseline_snapshot_id"])
    }
    known = {m["id"] for m in repo.rows(s, "milestones", **_p(uow, pid))}
    weights: dict[UUID | None, Decimal] = {}
    for m in p.items:
        if m.boq_item_id is not None and m.boq_item_id not in items:
            raise _invalid("A milestone names an item that is not in the contract BOQ")
        if m.id is not None and m.id not in known:
            raise _missing("Milestone")
        weights[m.boq_item_id] = weights.get(m.boq_item_id, Decimal(0)) + D(m.weight_pct)
    if any(w != 100 for w in weights.values()):
        raise _invalid("The milestone weights of each item (and of the whole contract) add up to 100")
    keep = [m.id or new_id() for m in p.items]
    repo.run(s, "milestones_drop", _p(uow, pid, at=uow.now(), ids=[k for k in keep if k in known]))
    for mid, m in zip(keep, p.items, strict=True):
        repo.run(
            s,
            "milestone_upsert",
            _p(uow, pid, id=mid, item=m.boq_item_id, name=m.name, weight=m.weight_pct, due=m.due_date),
        )
    repo.run(s, "terms_bump", _p(uow, pid))
    body = {"rev": _rev(uow, pid), "contract": contract_body(uow, pid)}
    return CommandResult(body, 200, "contract", pid, {"milestones": len(p.items)})


def _defaults_update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _kit.parse(ContractRules, cmd)
    raw = {k: v for k, v in cmd.payload.items() if k != _kit.TARGET}
    s, org = uow.session, uow.caller.org_id
    current, _ = _defaults(uow)
    lock = repo.row(s, "defaults_lock", org=org)
    expect_version(int(lock["version"]) if lock else 1, cmd.expected_version)
    merged = ContractRules.model_validate(current.model_dump(mode="json") | raw)
    params = {"org": org, "by": uow.caller.user_id, "at": uow.now()} | _rule_params(merged)
    repo.run(s, "defaults_update" if lock else "defaults_insert", params)
    return CommandResult(defaults_body(uow), 200, "contract_defaults", org, {"fields": sorted(raw)})


# --- variations ---------------------------------------------------------------------------------
def variation_body(row: Mapping[str, Any]) -> dict[str, Any]:
    """A variation row as the API returns it."""
    items = [str(i) for i in row["item_ids"] or ()]
    return _kit.dump(Variation, dict(row) | {"item_ids": items})


def _variation(uow: UnitOfWork, project: UUID, vid: UUID, *, lock: bool = False) -> dict[str, Any]:
    if lock and repo.row(uow.session, "variation_lock", **_p(uow, project, id=vid)) is None:
        raise _missing("Variation")
    row = repo.row(uow.session, "variation_get", **_p(uow, project, id=vid))
    if row is None:
        raise _missing("Variation")
    return row


def _check_items(uow: UnitOfWork, project: UUID, ids: Sequence[UUID]) -> None:
    found = repo.rows(uow.session, "project_items", **_p(uow, project, ids=list(ids)))
    if len(found) != len(set(ids)):
        raise _invalid("A variation item is not an item of this project")


def _set_items(uow: UnitOfWork, vid: UUID, ids: Sequence[UUID]) -> None:
    org = uow.caller.org_id
    repo.run(
        uow.session, "variation_items_drop", {"org": org, "variation": vid, "at": uow.now(), "ids": list(ids)}
    )
    for i in dict.fromkeys(ids):
        repo.run(uow.session, "variation_item_add", {"org": org, "variation": vid, "item": i})


def _variation_raise(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(VariationCreate, cmd)
    project = _project(uow, cmd)
    pid = project["id"]
    _terms(uow, pid)
    _check_items(uow, pid, p.item_ids)
    vid = new_id()
    status = "PROPOSAL_REQUESTED" if p.origin == "PROPOSAL" else "NOTIFIED"
    params = _p(uow, pid, id=vid, at=uow.now(), status=status) | p.model_dump(exclude={"item_ids"})
    if not repo.run_unique(uow.session, "variation_insert", params):
        raise _invalid("This variation number is already used")
    _set_items(uow, vid, p.item_ids)
    body = {"rev": _rev(uow, pid), "variation": variation_body(_variation(uow, pid, vid))}
    return CommandResult(body, 201, "variation", vid, {"vo_no": p.vo_no, "origin": p.origin})


def _variation_update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(VariationPatch, cmd)
    project = _project(uow, cmd)
    pid, vid = project["id"], _kit.uuid_of(cmd, "variation_id")
    row = _variation(uow, pid, vid, lock=True)
    expect_version(int(row["version"]), cmd.expected_version)
    if row["status"] in _DECIDED:
        raise _locked("This variation is decided", "raise a new variation to change it")
    changed = p.model_fields_set - {"item_ids"}
    merged = dict(row) | {k: getattr(p, k) for k in changed}
    if merged["title"] is None or merged["status"] is None:
        raise _invalid("A variation keeps its title and status")
    repo.run(
        uow.session,
        "variation_update",
        _p(uow, pid, id=vid)
        | {
            k: merged[k]
            for k in (
                "title",
                "status",
                "claimed_amount",
                "approved_amount",
                "time_impact_days",
                "rate_basis",
                "profit_pct",
            )
        },
    )
    if "item_ids" in p.model_fields_set:
        _check_items(uow, pid, p.item_ids)
        _set_items(uow, vid, p.item_ids)
    body = {"rev": _rev(uow, pid), "variation": variation_body(_variation(uow, pid, vid))}
    return CommandResult(body, 200, "variation", vid, {"fields": sorted(p.model_fields_set)})


def _variation_approve(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    project = _project(uow, cmd)
    pid, vid = project["id"], _kit.uuid_of(cmd, "variation_id")
    t = _terms(uow, pid)
    row = _variation(uow, pid, vid, lock=True)
    if row["status"] in _DECIDED:
        raise _locked("This variation is already decided")
    if row["claimed_amount"] is None:
        raise _invalid("Price the variation first", "set claimed_amount")
    profit = row["profit_pct"] if row["profit_pct"] is not None else t["variation_profit_pct"]
    if row["rate_basis"] == "INTERNAL" and profit is None:
        raise _invalid("Set the profit on variations", "on the contract or on this variation")
    value = cert.variation_value(
        D(row["claimed_amount"]), row["rate_basis"], None if profit is None else D(profit)
    )
    approved = cert.round_amount(value, policy_of(project))
    merged = dict(row) | {
        "status": "APPROVED",
        "approved_amount": approved,
        "profit_pct": profit if row["rate_basis"] == "INTERNAL" else row["profit_pct"],
    }
    repo.run(
        uow.session,
        "variation_update",
        _p(uow, pid, id=vid)
        | {
            k: merged[k]
            for k in (
                "title",
                "status",
                "claimed_amount",
                "approved_amount",
                "time_impact_days",
                "rate_basis",
                "profit_pct",
            )
        },
    )
    body = {"rev": _rev(uow, pid), "variation": variation_body(_variation(uow, pid, vid))}
    return CommandResult(body, 200, "variation", vid, {"approved_amount": str(approved)})


def _event(uow: UnitOfWork, cmd: Command, topic: str, project: UUID, payload: dict[str, Any]) -> None:
    uow.emit(
        Event(
            topic=topic,
            org_id=uow.caller.org_id,
            project_id=project,
            caused_by=cmd.client_command_id,
            payload=payload,
        )
    )


# --- contract sums ------------------------------------------------------------------------------
def sum_body(row: Mapping[str, Any]) -> dict[str, Any]:
    """A contract sum with its spend."""
    return _kit.dump(ContractSum, row)


def _sum_record(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(SumEntryCreate, cmd)
    project = _project(uow, cmd)
    pid, sid = project["id"], _kit.uuid_of(cmd, "sum_id")
    if repo.row(uow.session, "sum_get", **_p(uow, pid, id=sid)) is None:
        raise _missing("Contract sum")
    if p.period_id is not None:
        ipc = repo.row(uow.session, "ipc_get", **_p(uow, pid, id=p.period_id))
        if ipc is None:
            raise _missing("IPC")
        if ipc["status"] != "DRAFT":
            raise _locked("That IPC is no longer a draft")
    eid, at = new_id(), uow.now()
    repo.run(
        uow.session,
        "sum_entry_insert",
        _p(
            uow,
            pid,
            id=eid,
            sum=sid,
            period=p.period_id,
            entry_date=p.entry_date,
            description=p.description,
            amount=p.amount,
            evidence=p.evidence_ids,
            by=uow.caller.user_id,
            at=at,
        ),
    )
    body = p.model_dump(mode="json") | {"id": str(eid), "sum_id": str(sid), "created_at": at.isoformat()}
    return CommandResult(body, 201, "contract_sum", sid, {"amount": str(p.amount)})


# --- IPCs ---------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class _Base:
    """What valuation lines are priced against: the frozen items, milestones, approved variations."""

    items: Mapping[UUID, Mapping[str, Any]]
    milestones: Mapping[UUID, Mapping[str, Any]]
    variations: Mapping[UUID, Decimal]
    contract_sum: Decimal


def _base(uow: UnitOfWork, project: UUID, t: Mapping[str, Any]) -> _Base:
    s, org = uow.session, uow.caller.org_id
    items = {
        r["node_id"]: r for r in repo.rows(s, "baseline_items", org=org, snapshot=t["baseline_snapshot_id"])
    }
    ms = {m["id"]: m for m in repo.rows(s, "milestones", **_p(uow, project))}
    vos = {v["id"]: v["approved_amount"] for v in repo.rows(s, "variations_approved", **_p(uow, project))}
    return _Base(items, ms, vos, t["contract_sum"])


def _value(line: Mapping[str, Any], b: _Base, policy: RoundingPolicy) -> Decimal:
    """One valuation line's amount to date against the frozen rates (rounded as valued)."""
    basis, item, vo, ms = line["basis"], line["boq_item_id"], line["variation_id"], line["milestone_id"]
    with engine_context():
        if vo is not None:
            if vo not in b.variations:
                raise _invalid("Only approved variations are valued")
            if basis != "PERCENT" or line["pct_complete"] is None or item or ms:
                raise _invalid("A variation is valued by percent complete")
            return cert.round_amount(b.variations[vo] * D(line["pct_complete"]) / 100, policy)
        if basis == "MILESTONE":
            m = b.milestones.get(ms) if ms else None
            if m is None or line["pct_complete"] is None:
                raise _invalid("A milestone line names a milestone and its percent achieved")
            target = m["boq_item_id"]
            whole = b.items[target]["gross_total"] if target is not None else b.contract_sum
            return cert.round_amount(whole * m["weight_pct"] / 100 * D(line["pct_complete"]) / 100, policy)
        row = b.items.get(item) if item else None
        if row is None:
            raise _invalid("A valuation line names an item that is not in the contract BOQ")
        if basis == "PERCENT":
            if line["pct_complete"] is None:
                raise _invalid("A percent line needs pct_complete")
            return cert.round_amount(row["gross_total"] * D(line["pct_complete"]) / 100, policy)
        qty = line["external_qty"] if line["external_qty"] is not None else line["internal_qty"]
        if qty is None:
            raise _invalid("A quantity line needs a quantity")
        return cert.round_amount(D(qty) * row["gross_unit_rate"], policy)


def _previous(uow: UnitOfWork, project: UUID, before: int) -> cert.Previous:
    last = repo.row(uow.session, "ipc_last_certified", **_p(uow, project))
    if last is None or int(last["period_no"]) >= before:
        return cert.Previous()
    return _totals_of(last["totals"]).as_previous()


def _totals_of(raw: Mapping[str, Any]) -> cert.Totals:
    out: dict[str, Any] = {}
    for f in fields(cert.Totals):
        v = raw.get(f.name)
        out[f.name] = v if isinstance(v, bool) or v is None else Decimal(str(v))
    return cert.Totals(**out)


def _compute(
    uow: UnitOfWork, project: Mapping[str, Any], ipc: Mapping[str, Any]
) -> tuple[cert.Totals, cert.Terms]:
    s, pid = uow.session, project["id"]
    t = _terms(uow, pid)
    terms = terms_of(uow, pid, t)
    lines = repo.rows(s, "lines", **_p(uow, pid, period=ipc["id"]))
    measured = sum((ln["amount"] for ln in lines if ln["variation_id"] is None), Decimal(0))
    vos = sum((ln["amount"] for ln in lines if ln["variation_id"] is not None), Decimal(0))
    sums = repo.row(s, "sums_to_date", **_p(uow, pid, cutoff=ipc["cutoff_date"]))
    mats = sum((m["amount"] for m in repo.rows(s, "materials", **_p(uow, pid, period=ipc["id"]))), Decimal(0))
    progress = cert.Progress(
        ipc["cutoff_date"], measured, vos, sums["amount"] if sums else Decimal(0), mats, ipc["cap_amount"]
    )
    prev = _previous(uow, pid, int(ipc["period_no"]))
    return cert.compute(terms, progress, prev, policy_of(project)), terms


def _totals_json(t: cert.Totals) -> dict[str, Any]:
    return {k: _s(v) for k, v in asdict(t).items()}


def ipc_body(
    uow: UnitOfWork, project: Mapping[str, Any], ipc_id: UUID, *, lines: bool = True
) -> dict[str, Any]:
    """An IPC with its lines, materials and totals (stored once certified, live before)."""
    s, pid = uow.session, project["id"]
    ipc = repo.row(s, "ipc_get", **_p(uow, pid, id=ipc_id))
    if ipc is None:
        raise _missing("IPC")
    return _ipc_json(uow, project, ipc, lines=lines)


def _ipc_json(
    uow: UnitOfWork, project: Mapping[str, Any], ipc: Mapping[str, Any], *, lines: bool
) -> dict[str, Any]:
    s, pid = uow.session, project["id"]
    raw = ipc["totals"] if ipc["totals"] is not None else _totals_json(_compute(uow, project, ipc)[0])
    out = {
        k: _s(ipc[k])
        for k in (
            "id",
            "period_no",
            "cutoff_date",
            "status",
            "cap_amount",
            "due_date",
            "prepared_by",
            "certified_by",
            "version",
        )
    }
    out["certified_at"] = ipc["certified_at"].isoformat() if ipc["certified_at"] else None
    out["totals"] = {k: raw.get(k) for k in _IPC_FIELDS}
    out["lines"] = (
        [{k: _s(v) for k, v in ln.items()} for ln in repo.rows(s, "lines", **_p(uow, pid, period=ipc["id"]))]
        if lines
        else []
    )
    out["materials"] = (
        [
            {k: _s(m[k]) for k in ("resource_id", "description", "qty", "rate")}
            | {"evidence_ids": [str(e) for e in m["evidence_ids"]]}
            for m in repo.rows(s, "materials", **_p(uow, pid, period=ipc["id"]))
        ]
        if lines
        else []
    )
    return out


def ipcs_body(uow: UnitOfWork, project: Mapping[str, Any], page: tuple[int, int]) -> list[dict[str, Any]]:
    """A page of IPCs, newest first, without lines."""
    rows = repo.rows(uow.session, "ipc_list", **_p(uow, project["id"], limit=page[0], offset=page[1]))
    return [_ipc_json(uow, project, r, lines=False) for r in rows]


def _ipc(uow: UnitOfWork, cmd: Command, *, draft: bool = True) -> tuple[dict[str, Any], dict[str, Any]]:
    project = _project(uow, cmd)
    ipc = repo.row(uow.session, "ipc_lock", **_p(uow, project["id"], id=_kit.uuid_of(cmd, "ipc_id")))
    if ipc is None:
        raise _missing("IPC")
    if draft and ipc["status"] != "DRAFT":
        raise _locked("This IPC is no longer a draft")
    return project, ipc


def _ipc_result(uow: UnitOfWork, project: Mapping[str, Any], ipc: UUID, status: int = 200) -> CommandResult:
    body = {"rev": _rev(uow, project["id"]), "ipc": ipc_body(uow, project, ipc)}
    return CommandResult(body, status, "ipc", ipc)


def _ipc_open(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(IpcCreate, cmd)
    project = _project(uow, cmd)
    pid = project["id"]
    _terms(uow, pid)
    last = repo.row(uow.session, "ipc_last", **_p(uow, pid))
    if last is not None and last["status"] not in ("CERTIFIED", "PAID"):
        raise _locked("Certify the open IPC first", f"IPC {last['period_no']} is {last['status']}")
    if last is not None and p.cutoff_date <= last["cutoff_date"]:
        raise _invalid("The cut-off is after the last IPC's")
    iid = new_id()
    no = 1 if last is None else int(last["period_no"]) + 1
    repo.run(
        uow.session,
        "ipc_insert",
        _p(uow, pid, id=iid, period_no=no, cutoff=p.cutoff_date, cap=p.cap_amount, by=uow.caller.user_id),
    )
    return _ipc_result(uow, project, iid, 201)


def _ipc_valuations(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(Valuations, cmd)
    project, ipc = _ipc(uow, cmd)
    expect_version(int(ipc["version"]), cmd.expected_version)
    pid, policy = project["id"], policy_of(project)
    b = _base(uow, pid, _terms(uow, pid))
    seen: set[tuple[Any, ...]] = set()
    priced = []
    for ln in p.lines:
        key = (ln.boq_item_id, ln.variation_id, ln.milestone_id)
        if key in seen:
            raise _invalid("Each item, variation or milestone is valued once per IPC")
        seen.add(key)
        row = ln.model_dump()
        priced.append(row | {"amount": _value(row, b, policy)})
    s = uow.session
    repo.run(s, "lines_drop", _p(uow, pid, period=ipc["id"], at=uow.now()))
    for row in priced:
        repo.run(s, "line_insert", _p(uow, pid, id=new_id(), period=ipc["id"]) | row)
    repo.run(s, "ipc_touch", _p(uow, pid, id=ipc["id"]))
    return _ipc_result(uow, project, ipc["id"])


def _ipc_materials(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(MaterialsIn, cmd)
    project, ipc = _ipc(uow, cmd)
    expect_version(int(ipc["version"]), cmd.expected_version)
    pid, policy, s = project["id"], policy_of(project), uow.session
    repo.run(s, "materials_drop", _p(uow, pid, period=ipc["id"], at=uow.now()))
    for m in p.items:
        with engine_context():
            amount = cert.round_amount(D(m.qty) * D(m.rate), policy)
        repo.run(
            s,
            "material_insert",
            _p(
                uow,
                pid,
                id=new_id(),
                period=ipc["id"],
                resource=m.resource_id,
                description=m.description,
                qty=m.qty,
                rate=m.rate,
                amount=amount,
                evidence=m.evidence_ids,
            ),
        )
    repo.run(s, "ipc_touch", _p(uow, pid, id=ipc["id"]))
    return _ipc_result(uow, project, ipc["id"])


def _ipc_submit(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    project, ipc = _ipc(uow, cmd)
    repo.run(
        uow.session, "ipc_submit", _p(uow, project["id"], id=ipc["id"], at=uow.now(), by=uow.caller.user_id)
    )
    return _ipc_result(uow, project, ipc["id"])


_LEDGER = (
    ("MEASURE_CERTIFIED", "measured_work"),
    ("VO_CERTIFIED", "variations"),
    ("MATERIALS_ON_SITE", "materials_on_site"),
    ("RETENTION", "retention"),
    ("RETENTION_RELEASE", "retention_released"),
    ("ADVANCE_RECOVERY", "advance_recovered"),
)


def _ipc_certify(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    project, ipc = _ipc(uow, cmd, draft=False)
    pid, s = project["id"], uow.session
    if ipc["status"] != "SUBMITTED":
        raise _locked("Submit the IPC before certifying it", f"it is {ipc['status']}")
    if ipc["prepared_by"] == uow.caller.user_id:
        raise _locked("Someone other than the person who submitted this IPC certifies it")
    totals, terms = _compute(uow, project, ipc)
    missing = cert.missing_rules(terms)
    if missing:
        raise _locked("Set the contract's rules first", ", ".join(missing))
    if terms.indexation and cert.price_factor(terms, ipc["cutoff_date"]) is None:
        month = cert.index_month(ipc["cutoff_date"])
        raise _locked("An index value is missing", f"enter every index for {month}")
    if totals.below_minimum:
        raise _locked("This IPC is below the contract's minimum amount", "carry the work into the next IPC")
    at = uow.now()
    days = _terms(uow, pid)["payment_days"]
    sent = ipc["submitted_at"].date() if ipc["submitted_at"] else at.date()
    due = None if days is None else sent + timedelta(days=int(days))
    raw = _totals_json(totals)
    repo.run(s, "ipc_certify", _p(uow, pid, id=ipc["id"], by=uow.caller.user_id, at=at, due=due, totals=raw))
    prev = _previous(uow, pid, int(ipc["period_no"]))
    before = {
        "measured_work": prev.measured_work,
        "retention": -prev.retention,
        "retention_released": prev.retention_released,
        "advance_recovered": -prev.advance_recovered,
    }
    for kind, key in _LEDGER:
        delta = getattr(totals, key) - before.get(key, Decimal(0))
        if delta:
            repo.run(
                s,
                "ledger_insert",
                _p(
                    uow,
                    pid,
                    period=ipc["id"],
                    kind=kind,
                    item=None,
                    variation=None,
                    qty=None,
                    amount=delta,
                    by=uow.caller.user_id,
                    at=at,
                    note=f"IPC {ipc['period_no']}",
                ),
            )
    notice = IpcCertified(
        ipc_id=ipc["id"],
        project_id=pid,
        number=int(ipc["period_no"]),
        certified_by=uow.caller.user_id,
        net_certified=str(totals.due_this_period),
        currency=str(project["currency"]),
    )
    _event(uow, cmd, IPC_CERTIFIED, pid, notice.model_dump(mode="json"))
    result = _ipc_result(uow, project, ipc["id"])
    detail = {"period_no": ipc["period_no"], "net_this_period": str(totals.net_this_period)}
    return CommandResult(result.body, 200, "ipc", ipc["id"], detail)


def ipc_report_rows(body: Mapping[str, Any]) -> list[tuple[str, str | None]]:
    """The certificate as (label, amount) rows in print order."""
    labels = {
        "measured_work": "Work executed to date",
        "variations": "Variations to date",
        "contract_sums": "Provisional sums and dayworks to date",
        "materials_on_site": "Materials on site",
        "price_adjustment": "Price adjustment to date",
        "gross_to_date": "Gross value to date",
        "retention": "Less retention",
        "retention_released": "Retention released",
        "advance_recovered": "Less advance repaid",
        "previous_certified": "Less previously certified",
        "net_this_period": "Net this period",
        "vat": "VAT",
        "due_this_period": "Due this period",
    }
    totals = body["totals"]
    return [(label, totals.get(k)) for k, label in labels.items() if totals.get(k) is not None]


def _ipc_print(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    project, ipc = _ipc(uow, cmd, draft=False)
    fmt = _kit.parse(PrintIpc, cmd).format.upper()
    job = uow.enqueue("IPC_PRINT", {"ipc_id": str(ipc["id"]), "format": fmt}, project_id=project["id"])
    return CommandResult(job_body(uow, job, "IPC_PRINT"), 202, "job", job, {"ipc_id": str(ipc["id"])})


# --- price adjustment schedule ----------------------------------------------------------------------
def indices_body(uow: UnitOfWork, project: UUID) -> dict[str, Any]:
    """The price adjustment schedule; the fixed part is what the weights leave (1 - sum of b)."""
    lines = []
    for r in repo.rows(uow.session, "indices", **_p(uow, project)):
        lines.append(
            {
                "index_code": r["index_code"],
                "description": r["description"],
                "weight": _s(r["weight"]),
                "base_value": _s(r["base_value"]),
                "source": r["source"],
                "values": dict(sorted((r["values"] or {}).items())),
            }
        )
    if not lines:
        return {"fixed_part": None, "lines": []}
    with engine_context():
        fixed = 1 - sum((Decimal(ln["weight"]) for ln in lines), Decimal(0))
    return {"fixed_part": _s(fixed), "lines": lines}


def _indices_set(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(IndexSchedule, cmd)
    project = _project(uow, cmd)
    pid, s, at = project["id"], uow.session, uow.now()
    _terms(uow, pid)
    lock = repo.row(s, "terms_lock", **_p(uow, pid))
    expect_version(int(lock["version"] if lock else 0), cmd.expected_version)
    codes = [ln.index_code for ln in p.lines]
    if len(set(codes)) != len(codes):
        raise _invalid("Each index appears once")
    with engine_context():
        weights = sum((D(ln.weight) for ln in p.lines), Decimal(0))
        if p.lines and D(p.fixed_part or 0) + weights != 1:
            raise _invalid("The fixed part and the weightings add up to 1 (FIDIC 13.7)")
    if any(D(ln.base_value) <= 0 for ln in p.lines):
        raise _invalid("A base index value is above zero")
    repo.run(s, "index_values_drop", _p(uow, pid, at=at))
    repo.run(s, "indices_drop", _p(uow, pid, at=at))
    for ln in p.lines:
        iid = new_id()
        repo.run(
            s,
            "index_insert",
            _p(
                uow,
                pid,
                id=iid,
                code=ln.index_code,
                description=ln.description,
                weight=ln.weight,
                base=ln.base_value,
                source=ln.source,
            ),
        )
        for month, value in ln.values.items():
            try:
                first = date.fromisoformat(f"{month}-01")
            except ValueError:
                raise _invalid("Index months are YYYY-MM") from None
            if D(value) <= 0:
                raise _invalid("An index value is above zero")
            repo.run(s, "index_value_insert", _p(uow, pid, id=new_id(), index=iid, month=first, value=value))
    repo.run(s, "terms_bump", _p(uow, pid))
    return CommandResult(indices_body(uow, pid), 200, "contract", pid, {"indices": len(p.lines)})


# --- subcontractor certificates (seam) ----------------------------------------------------------------
def subcert_body(row: Mapping[str, Any]) -> dict[str, Any]:
    """A subcontractor certificate."""
    return _kit.dump(SubCertificate, row)


def _subcert_open(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(SubCertificateCreate, cmd)
    project = _project(uow, cmd)
    pid, cid = project["id"], _kit.uuid_of(cmd, "commitment_id")
    if repo.row(uow.session, "commitment_get", **_p(uow, pid, id=cid)) is None:
        raise _missing("Commitment")
    sid = new_id()
    params = _p(
        uow,
        pid,
        id=sid,
        commitment=cid,
        period_no=p.period_no,
        cutoff=p.cutoff_date,
        gross=p.gross_amount,
        by=uow.caller.user_id,
    )
    if not repo.run_unique(uow.session, "subcert_insert", params):
        raise _invalid("This commitment already has a certificate with that number")
    row = repo.row(uow.session, "subcert_get", **_p(uow, pid, commitment=cid, id=sid))
    return CommandResult(subcert_body(row or {}), 201, "sub_certificate", sid)


def _subcert_certify(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    project = _project(uow, cmd)
    pid = project["id"]
    cid, sid = _kit.uuid_of(cmd, "commitment_id"), _kit.uuid_of(cmd, "certificate_id")
    row = repo.row(uow.session, "subcert_get", **_p(uow, pid, commitment=cid, id=sid))
    if row is None:
        raise _missing("Certificate")
    if row["status"] not in ("DRAFT", "SUBMITTED"):
        raise _locked("This certificate is already certified")
    if row["prepared_by"] == uow.caller.user_id:
        raise _locked("Someone other than the person who prepared this certificate certifies it")
    if row["gross_amount"] is None:
        raise _invalid("Enter the certificate's gross amount first")
    repo.run(uow.session, "subcert_certify", _p(uow, pid, id=sid, by=uow.caller.user_id, at=uow.now()))
    row = repo.row(uow.session, "subcert_get", **_p(uow, pid, commitment=cid, id=sid))
    return CommandResult(subcert_body(row or {}), 200, "sub_certificate", sid)


# --- claims (seam) ----------------------------------------------------------------------------------
def claim_body(row: Mapping[str, Any]) -> dict[str, Any]:
    """A claim with its deadlines."""
    return _kit.dump(Claim, row)


def _claim_create(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(ClaimCreate, cmd)
    project = _project(uow, cmd)
    pid = project["id"]
    if p.aware_date < p.event_date:
        raise _invalid("The contractor became aware on or after the event")
    t = repo.row(uow.session, "terms_get", **_p(uow, pid))
    notice = t["claim_notice_days"] if t else None
    full = t["claim_full_days"] if t else None
    cid = new_id()
    params = (
        _p(uow, pid, id=cid, by=uow.caller.user_id, at=uow.now())
        | p.model_dump()
        | {
            "notice_due_on": None if notice is None else p.aware_date + timedelta(days=int(notice)),
            "full_due_on": None if full is None else p.aware_date + timedelta(days=int(full)),
        }
    )
    if not repo.run_unique(uow.session, "claim_insert", params):
        raise _invalid("This claim reference is already used")
    row = repo.row(uow.session, "claim_get", **_p(uow, pid, id=cid))
    return CommandResult(claim_body(row or {}), 201, "claim", cid, {"ref": p.ref})


def _claim_update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(ClaimPatch, cmd)
    project = _project(uow, cmd)
    pid, cid = project["id"], _kit.uuid_of(cmd, "claim_id")
    row = repo.row(uow.session, "claim_lock", **_p(uow, pid, id=cid))
    if row is None:
        raise _missing("Claim")
    expect_version(int(row["version"]), cmd.expected_version)
    merged = dict(row) | {k: getattr(p, k) for k in p.model_fields_set}
    if merged["status"] is None:
        raise _invalid("A claim keeps its status")
    keys = ("notified_on", "submitted_on", "status", "amount_claimed", "days_claimed")
    repo.run(uow.session, "claim_update", _p(uow, pid, id=cid) | {k: merged[k] for k in keys})
    row = repo.row(uow.session, "claim_get", **_p(uow, pid, id=cid))
    return CommandResult(claim_body(row or {}), 200, "claim", cid, {"fields": sorted(p.model_fields_set)})


# registry-allow-duplicate: every module's register() has this shape; the commands differ
def register(bus: CommandBus) -> None:
    """Register the contract, variation, IPC, index, certificate and claim commands."""
    for type_, key, handler in (
        ("contract.freeze", "contract.lock", _freeze),
        ("contract.update", "contract.edit", _contract_update),
        ("contract.milestones.set", "contract.edit", _milestones),
        ("contract.indices.set", "contract.edit", _indices_set),
        ("variation.raise", "variation.raise", _variation_raise),
        ("variation.update", "variation.raise", _variation_update),
        ("variation.approve", "variation.approve", _variation_approve),
        ("contract.sum.record", "measurement.record", _sum_record),
        ("ipc.open", "ipc.prepare", _ipc_open),
        ("ipc.valuations.set", "ipc.prepare", _ipc_valuations),
        ("ipc.materials.set", "ipc.prepare", _ipc_materials),
        ("ipc.submit", "ipc.prepare", _ipc_submit),
        ("ipc.certify", "ipc.certify", _ipc_certify),
        ("ipc.print", "finance.read", _ipc_print),
        ("subcert.open", "ipc.prepare", _subcert_open),
        ("subcert.certify", "ipc.certify", _subcert_certify),
        ("claim.create", "claim.manage", _claim_create),
        ("claim.update", "claim.manage", _claim_update),
        ("org.contract_defaults.update", "org.policies.manage", _defaults_update),
    ):
        bus.register(type_, 1, permission=key, handler=handler)
