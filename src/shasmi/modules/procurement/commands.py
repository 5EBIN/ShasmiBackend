"""Bid leveling commands (Sprint 3 T2): packages and alternates, quotes and their lines, soft and final award,
and the vendor directory.

A quote holds one line per package item and alternate: lines the bidder priced, plus empty NOT_STATED
lines made for every row they left out, so a plug always has a line to sit on. A new quote from the same
vendor on the same package is a new revision, and only each vendor's newest revision is levelled (a
revision that was rejected drops that vendor out). Only rows a bidder priced can be awarded to them; a
plugged row stays open for another bidder (split award by line).

The award is the second half of a recommend/approve pair: the final award needs a live soft award of
the same quote, and the person who recommended it can't award it unless the company is in SELF_APPROVE
mode and they say so with a reason (as for the estimate lock). award.approve is CRITICAL, so the bus asks
for a recent second factor before the command runs. Pushing rates prices each awarded BOQ item as a plug
(subcontract S or material M, provenance QUOTE) or sets a resource's rate, then reprices the project in
the same transaction, so a locked estimate refuses the push.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

from shasmi.adapters.db import approval_repo, procurement_repo, project_repo, revision_repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules._kit import Change
from shasmi.modules.boq.pricing import policy_of, reprice
from shasmi.modules.notifications.events import Subject, Verdict, emit_decided, emit_requested
from shasmi.modules.procurement import leveling
from shasmi.modules.procurement.schemas import (
    Alternate,
    AlternateCreate,
    AwardCreate,
    Commitment,
    Package,
    PackageCreate,
    PackageItems,
    PackagePatch,
    QuoteCreate,
    QuoteLine,
    QuoteLinePatch,
    QuotePatch,
    SoftAward,
    Vendor,
    VendorCreate,
    VendorPatch,
)
from shasmi.platform.authz.decide import Decision
from shasmi.platform.bus import CommandBus, CommandResult, expect_version
from shasmi.platform.envelope import Command
from shasmi.platform.ids import new_id
from shasmi.platform.uow import UnitOfWork

__all__ = [
    "COST_FIELDS",
    "Levelled",
    "commitment_body",
    "level_package",
    "package_body",
    "quote_body",
    "register",
    "vendor_body",
]

COST_FIELDS = {
    "quoted_rate": "NET_COST",
    "lump_sum_amount": "NET_COST",
    "gap_allowance": "NET_COST",
    "cost_impact": "NET_COST",
}
_CLOSED = frozenset({"AWARDED"})


# --- bodies -------------------------------------------------------------------------------------
def package_body(uow: UnitOfWork, project: UUID, package: UUID) -> dict[str, Any]:
    """A package with its alternates as the API returns it (404 when not in this project)."""
    s, org = uow.session, uow.caller.org_id
    row = procurement_repo.package_get(s, org, project, package)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    alts = procurement_repo.alternates_of(s, org, [package])
    return _kit.dump(Package, row | {"alternates": _kit.dump_rows(Alternate, alts)})


def packages_body(uow: UnitOfWork, rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Many packages with their alternates."""
    alts = procurement_repo.alternates_of(uow.session, uow.caller.org_id, [r["id"] for r in rows])
    by: dict[UUID, list[dict[str, Any]]] = {}
    for a in alts:
        by.setdefault(a["package_id"], []).append(a)
    return [
        _kit.dump(Package, dict(r) | {"alternates": _kit.dump_rows(Alternate, by.get(r["id"], []))})
        for r in rows
    ]


def quote_bodies(
    uow: UnitOfWork, rows: Sequence[Mapping[str, Any]], allowed: frozenset[str], *, lines: bool = True
) -> list[dict[str, Any]]:
    """Quotes with their qualifications (and lines), without cost fields the caller can't see."""
    s, org = uow.session, uow.caller.org_id
    ids = [r["id"] for r in rows]
    by_line: dict[UUID, list[dict[str, Any]]] = {}
    for ln in procurement_repo.lines_of(s, org, ids) if lines else []:
        by_line.setdefault(ln["quote_id"], []).append(_kit.dump(QuoteLine, ln, COST_FIELDS, allowed))
    by_qual: dict[UUID, list[dict[str, Any]]] = {}
    for q in procurement_repo.quals_of(s, org, ids):
        item = {"kind": q["kind"], "text": q["text"], "cost_impact": q["cost_impact"]}
        item = {k: (str(v) if isinstance(v, Decimal) else v) for k, v in item.items()}
        by_qual.setdefault(q["quote_id"], []).append(
            {k: v for k, v in item.items() if k != "cost_impact" or "NET_COST" in allowed}
        )
    return [_quote_json(r, by_line.get(r["id"], []), by_qual.get(r["id"], [])) for r in rows]


def _quote_json(
    row: Mapping[str, Any], lines: list[dict[str, Any]], quals: list[dict[str, Any]]
) -> dict[str, Any]:
    keys = (
        "id",
        "package_id",
        "vendor_id",
        "vendor_name",
        "revision",
        "status",
        "currency",
        "fx_rate",
        "discount_pct",
        "received_at",
        "valid_until",
        "version",
    )
    out: dict[str, Any] = {}
    for k in keys:
        v = row[k]
        out[k] = str(v) if isinstance(v, UUID | Decimal) else v.isoformat() if hasattr(v, "isoformat") else v
    return out | {"lines": lines, "qualifications": quals}


def quote_body(uow: UnitOfWork, project: UUID, quote: UUID, allowed: frozenset[str]) -> dict[str, Any]:
    """One quote with its lines and qualifications (404 when not in this project)."""
    row = procurement_repo.quote_get(uow.session, uow.caller.org_id, project, quote)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return quote_bodies(uow, [row], allowed)[0]


def commitment_body(row: Mapping[str, Any]) -> dict[str, Any]:
    """A commitment row as the API returns it."""
    return _kit.dump(Commitment, row)


def vendor_body(row: Mapping[str, Any]) -> dict[str, Any]:
    """A directory row as the API returns it."""
    return _kit.dump(Vendor, dict(row) | {"trades": list(row["trades"] or [])})


# --- leveling -----------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Levelled:
    """A package levelled: its rows (API shape), the bids levelled and the arithmetic's result."""

    package: Mapping[str, Any]
    currency: str
    rows: list[dict[str, Any]]
    keys: dict[str, str]  # row key -> ITEM, RESOURCE or ALTERNATE
    quotes: dict[str, Mapping[str, Any]]
    lines: dict[tuple[str, str], Mapping[str, Any]]  # (quote id, row key) -> line
    result: leveling.Result


def _factor(
    q: Mapping[str, Any], currency: str, project: Mapping[str, Any], fx: Mapping[str, Decimal]
) -> Decimal | None:
    rate: Decimal | None
    if q["currency"] == currency:
        rate = Decimal(1)
    elif q["fx_rate"] is not None:
        rate = q["fx_rate"]
    elif currency == project["currency"]:
        rate = fx.get(q["currency"])
    else:
        rate = None
    return rate


def _line_key(ln: Mapping[str, Any]) -> str | None:
    if ln["match_status"] == "UNMATCHED":
        return None
    ref = ln["alternate_id"] or ln["boq_item_id"] or ln["resource_id"]
    return None if ref is None else str(ref)


def level_package(uow: UnitOfWork, project: Mapping[str, Any], package: UUID) -> Levelled:
    """Level a package's newest live quote per vendor (404 when the package is not in this project)."""
    s, org = uow.session, uow.caller.org_id
    pkg = procurement_repo.package_get(s, org, project["id"], package)
    if pkg is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    currency = str(pkg["currency"] or project["currency"])
    rows, keys, lrows = [], {}, []
    for r in procurement_repo.level_rows(s, org, package):
        key = str(r["boq_item_id"] or r["resource_id"])
        keys[key] = "ITEM" if r["boq_item_id"] else "RESOURCE"
        rows.append(
            {k: r[k] for k in ("boq_item_id", "resource_id", "ref", "description", "unit", "qty")}
            | {"own_rate": r["own_rate"]}
        )
        lrows.append(leveling.Row(key, r["qty"], r["own_rate"]))
    for a in procurement_repo.alternates_of(s, org, [package]):
        keys[str(a["id"])] = "ALTERNATE"
        rows.append({"alternate_id": a["id"], "ref": a["code"], "description": a["description"]})
        lrows.append(leveling.Row(str(a["id"]), None, None, alternate=True))
    newest: dict[UUID, Mapping[str, Any]] = {}
    for q in procurement_repo.quote_list(s, org, package):
        newest.setdefault(q["vendor_id"], q)
    quotes = {str(q["id"]): q for q in newest.values() if q["status"] != "REJECTED"}
    ids = [q["id"] for q in quotes.values()]
    by_quote: dict[str, dict[str, leveling.Line]] = {k: {} for k in quotes}
    lines: dict[tuple[str, str], Mapping[str, Any]] = {}
    for ln in procurement_repo.lines_of(s, org, ids):
        lkey = _line_key(ln)
        if lkey is None or lkey not in keys:
            continue
        key, qid = lkey, str(ln["quote_id"])
        lines[(qid, key)] = ln
        by_quote[qid][key] = leveling.Line(
            ln["scope_state"],
            ln["quoted_rate"],
            ln["lump_sum_amount"],
            ln["plug_source"],
            str(ln["plug_quote_id"]) if ln["plug_quote_id"] else None,
            ln["gap_allowance"],
        )
    impacts: dict[str, list[Decimal]] = {k: [] for k in quotes}
    for ql in procurement_repo.quals_of(s, org, ids):
        if ql["cost_impact"] is not None:
            impacts[str(ql["quote_id"])].append(ql["cost_impact"])
    fx = {r["currency"]: r["rate"] for r in project_repo.fx_list(s, org, project["id"])}
    bids = []
    for qid, quote in quotes.items():
        rate = _factor(quote, currency, project, fx)
        bids.append(
            leveling.Bid(
                qid, leveling.factor_of(rate, quote["discount_pct"]), rate, by_quote[qid], impacts[qid]
            )
        )
    result = leveling.level(lrows, bids, policy_of(project))
    return Levelled(pkg, currency, rows, keys, quotes, lines, result)


def leveling_body(lv: Levelled) -> dict[str, Any]:
    """The levelled grid as the API returns it."""

    def s(v: Decimal | None) -> str | None:
        return None if v is None else str(v)

    out_rows = []
    for row, key in zip(lv.rows, lv.keys, strict=True):
        cells = [
            {
                "quote_id": c.quote_id,
                "rate": s(c.rate),
                "amount": s(c.amount),
                "scope_state": c.scope,
                "plugged": c.plugged,
                "flags": c.flags,
            }
            for c in lv.result.cells[key]
        ]
        out_rows.append(
            {k: (str(v) if isinstance(v, UUID | Decimal) else v) for k, v in row.items() if v is not None}
            | {"cells": cells}
        )
    r = lv.result
    return {
        "package_id": str(lv.package["id"]),
        "currency": lv.currency,
        "rows": out_rows,
        "totals": {k: str(v) for k, v in r.totals.items()},
        "plug_totals": {k: str(v) for k, v in r.plug_totals.items()},
        "qualification_totals": {k: str(v) for k, v in r.qualification_totals.items()},
        "missing": dict(r.missing),
    }


# --- packages -----------------------------------------------------------------------------------
def _package(
    uow: UnitOfWork, cmd: Command, *, editing: bool = False
) -> tuple[dict[str, Any], dict[str, Any]]:
    project = _kit.open_project(uow, cmd.project_id, editing=editing)
    pkg = procurement_repo.package_get(
        uow.session, uow.caller.org_id, project["id"], _kit.uuid_of(cmd, "package_id"), lock=True
    )
    if pkg is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return project, pkg


def _open(pkg: Mapping[str, Any]) -> None:
    if pkg["status"] in _CLOSED:
        raise ShasmiError(ProblemType.CONFLICT_LOCKED, "This package is awarded")


def _check_items(uow: UnitOfWork, project: UUID, items: Sequence[UUID], resources: Sequence[UUID]) -> None:
    s, org = uow.session, uow.caller.org_id
    if len(set(items)) != len(items) or len(set(resources)) != len(resources):
        raise ShasmiError(ProblemType.VALIDATION, "An item or resource is listed twice")
    if items and procurement_repo.boq_items_live(s, org, project, items) != set(items):
        raise ShasmiError(ProblemType.VALIDATION, "Every item must be a live BOQ item of this project")
    if resources and procurement_repo.resources_live(s, org, project, resources) != set(resources):
        raise ShasmiError(
            ProblemType.VALIDATION, "Every resource must be a live simple resource of this project"
        )


def _set_items(uow: UnitOfWork, package: UUID, items: Sequence[UUID], resources: Sequence[UUID]) -> None:
    """Make the package hold exactly these BOQ items and resources (kept rows keep their ids)."""
    s, org = uow.session, uow.caller.org_id
    want = {("boq_item_id", i) for i in items} | {("resource_id", r) for r in resources}
    have = {
        (("boq_item_id", r["boq_item_id"]) if r["boq_item_id"] else ("resource_id", r["resource_id"])): r[
            "id"
        ]
        for r in procurement_repo.items_live(s, org, package)
    }
    procurement_repo.items_tombstone(s, org, [rid for k, rid in have.items() if k not in want], uow.now())
    new = sorted(want - have.keys(), key=lambda k: (k[0], str(k[1])))
    procurement_repo.items_insert(s, org, package, [{"id": new_id(), col: ref} for col, ref in new])


def _pkg_result(uow: UnitOfWork, project: UUID, package: UUID, status: int = 200) -> CommandResult:
    return CommandResult(package_body(uow, project, package), status, "package", package)


def _package_create(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(PackageCreate, cmd)
    project = _kit.open_project(uow, cmd.project_id, editing=False)
    _check_items(uow, project["id"], p.item_ids, [])
    pid, s, org = new_id(), uow.session, uow.caller.org_id
    procurement_repo.package_insert(
        s,
        {
            "id": pid,
            "org": org,
            "project": project["id"],
            "name": p.name,
            "category": p.category,
            "due_date": p.due_date,
            "currency": p.currency,
        },
    )
    _set_items(uow, pid, p.item_ids, [])
    return _pkg_result(uow, project["id"], pid, 201)


def _package_update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    patch = _kit.parse(PackagePatch, cmd)
    project, pkg = _package(uow, cmd)
    expect_version(int(pkg["version"]), cmd.expected_version)
    _open(pkg)
    changed = patch.model_dump(exclude_unset=True)
    for k in ("name", "status"):
        if k in changed and changed[k] is None:
            raise ShasmiError(ProblemType.VALIDATION, f"{k} can't be cleared")
    if pkg["status"] == "SOFT_AWARDED" and "status" in changed:
        raise ShasmiError(ProblemType.CONFLICT_LOCKED, "Withdraw the soft award by recommending again")
    procurement_repo.package_update(uow.session, uow.caller.org_id, pkg["id"], pkg | changed)
    return _pkg_result(uow, project["id"], pkg["id"])


def _package_items(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(PackageItems, cmd)
    project, pkg = _package(uow, cmd)
    expect_version(int(pkg["version"]), cmd.expected_version)
    _open(pkg)
    if p.resource_ids and pkg["category"] != "M":
        raise ShasmiError(ProblemType.VALIDATION, "Only material packages hold resources")
    _check_items(uow, project["id"], p.item_ids, p.resource_ids)
    s, org = uow.session, uow.caller.org_id
    _set_items(uow, pkg["id"], p.item_ids, p.resource_ids)
    procurement_repo.package_set_status(s, org, pkg["id"], pkg["status"])  # bump the version
    return _pkg_result(uow, project["id"], pkg["id"])


def _alternate_create(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(AlternateCreate, cmd)
    project, pkg = _package(uow, cmd)
    _open(pkg)
    aid, s, org = new_id(), uow.session, uow.caller.org_id
    row = {
        "id": aid,
        "org": org,
        "project": project["id"],
        "package": pkg["id"],
        "code": p.code,
        "description": p.description,
    }
    if not procurement_repo.alternate_insert(s, row):
        raise ShasmiError(ProblemType.VALIDATION, "This alternate code is already used in the package")
    body = _kit.dump(Alternate, {"id": aid, "code": p.code, "description": p.description, "version": 1})
    return CommandResult(body, 201, "package_alternate", aid)


# --- quotes -------------------------------------------------------------------------------------
def _rows_of(uow: UnitOfWork, package: UUID) -> dict[str, str]:
    """Row key -> ITEM, RESOURCE or ALTERNATE for a package."""
    s, org = uow.session, uow.caller.org_id
    keys = {
        str(r["boq_item_id"] or r["resource_id"]): "ITEM" if r["boq_item_id"] else "RESOURCE"
        for r in procurement_repo.level_rows(s, org, package)
    }
    return keys | {str(a["id"]): "ALTERNATE" for a in procurement_repo.alternates_of(s, org, [package])}


def _line_in(ln: Mapping[str, Any], rows: Mapping[str, str]) -> tuple[str | None, dict[str, Any]]:
    refs = [ln.get("alternate_id"), ln.get("boq_item_id"), ln.get("resource_id")]
    given = [r for r in refs if r is not None]
    if len(given) > 1:
        raise ShasmiError(ProblemType.VALIDATION, "A quoted line maps to one item, resource or alternate")
    key = str(given[0]) if given else None
    if key is not None and key not in rows:
        raise ShasmiError(ProblemType.VALIDATION, "A quoted line maps to something outside this package")
    if ln.get("quoted_rate") is not None and ln.get("lump_sum_amount") is not None:
        raise ShasmiError(ProblemType.VALIDATION, "A quoted line has a rate or a lump sum, not both")
    return key, dict(ln) | {"id": new_id(), "match_status": "CONFIRMED" if key else "UNMATCHED"}


def _placeholder(key: str, kind: str) -> dict[str, Any]:
    ref = UUID(key)
    return {
        "id": new_id(),
        "boq_item_id": ref if kind == "ITEM" else None,
        "resource_id": ref if kind == "RESOURCE" else None,
        "alternate_id": ref if kind == "ALTERNATE" else None,
        "scope_state": "NOT_STATED",
        "match_status": "CONFIRMED",
    }


def _quals(uow: UnitOfWork, quote: UUID, quals: Sequence[Any]) -> None:
    rows = [q.model_dump(mode="python") | {"id": new_id()} for q in quals]
    procurement_repo.quals_replace(uow.session, uow.caller.org_id, quote, rows, uow.now())


def _quote_create(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(QuoteCreate, cmd)
    project, pkg = _package(uow, cmd)
    _open(pkg)
    s, org = uow.session, uow.caller.org_id
    vendor = procurement_repo.vendor_get(s, org, p.vendor_id)
    if vendor is None:
        raise ShasmiError(ProblemType.VALIDATION, "The vendor isn't in the directory")
    if not vendor["active"]:
        raise ShasmiError(ProblemType.CONFLICT_LOCKED, "This vendor is marked inactive")
    rows = _rows_of(uow, pkg["id"])
    lines, seen = [], set()
    for ln in p.lines:
        key, row = _line_in(ln.model_dump(mode="python"), rows)
        if key is not None and key in seen:
            raise ShasmiError(ProblemType.VALIDATION, "Two quoted lines map to the same item")
        seen.add(key) if key else None
        lines.append(row)
    lines += [_placeholder(k, kind) for k, kind in rows.items() if k not in seen]
    qid = new_id()
    procurement_repo.quote_insert(
        s,
        {
            "id": qid,
            "org": org,
            "package": pkg["id"],
            "vendor": p.vendor_id,
            "revision": procurement_repo.quote_revision_next(s, org, pkg["id"], p.vendor_id),
            "received_at": p.received_at,
            "valid_until": p.valid_until,
            "payment_terms": p.payment_terms,
            "lead_time_days": p.lead_time_days,
            "currency": p.currency,
            "fx_rate": p.fx_rate,
            "discount_pct": p.discount_pct,
        },
    )
    procurement_repo.lines_insert(s, org, qid, lines)
    _quals(uow, qid, p.qualifications)
    if pkg["status"] in ("DRAFT", "SENT"):
        procurement_repo.package_set_status(s, org, pkg["id"], "LEVELING")
    return CommandResult(quote_body(uow, project["id"], qid, d.field_classes), 201, "quote", qid)


def _quote(uow: UnitOfWork, cmd: Command) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    project = _kit.open_project(uow, cmd.project_id, editing=False)
    s, org = uow.session, uow.caller.org_id
    q = procurement_repo.quote_get(s, org, project["id"], _kit.uuid_of(cmd, "quote_id"), lock=True)
    if q is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    pkg = procurement_repo.package_get(s, org, project["id"], q["package_id"], lock=True)
    if pkg is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    _open(pkg)
    if q["status"] == "AWARDED":
        raise ShasmiError(ProblemType.CONFLICT_LOCKED, "This quote is awarded")
    return project, pkg, q


def _quote_update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    patch = _kit.parse(QuotePatch, cmd)
    project, pkg, q = _quote(uow, cmd)
    expect_version(int(q["version"]), cmd.expected_version)
    changed = patch.model_dump(exclude_unset=True, mode="python")
    if "status" in changed and changed["status"] is None:
        raise ShasmiError(ProblemType.VALIDATION, "status can't be cleared")
    quals = changed.pop("qualifications", None)
    procurement_repo.quote_update(uow.session, uow.caller.org_id, q["id"], q | changed)
    if quals is not None:
        _quals(uow, q["id"], patch.qualifications)
    if "status" in changed:  # a rejected bidder leaves the soft award too
        soft = procurement_repo.soft_award_live(uow.session, uow.caller.org_id, pkg["id"])
        if soft is not None and soft["quote_id"] == q["id"] and changed["status"] == "REJECTED":
            raise ShasmiError(
                ProblemType.CONFLICT_LOCKED, "This quote is recommended; recommend another first"
            )
    return CommandResult(quote_body(uow, project["id"], q["id"], d.field_classes), 200, "quote", q["id"])


def _line_update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    patch = _kit.parse(QuoteLinePatch, cmd)
    project, pkg, q = _quote(uow, cmd)
    s, org = uow.session, uow.caller.org_id
    line = procurement_repo.line_get(s, org, q["id"], _kit.uuid_of(cmd, "line_id"))
    if line is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    expect_version(int(line["version"]), cmd.expected_version)
    changed = patch.model_dump(exclude_unset=True, mode="python")
    for k in ("scope_state", "match_status"):
        if k in changed and changed[k] is None:
            raise ShasmiError(ProblemType.VALIDATION, f"{k} can't be cleared")
    merged = line | changed
    if "plug_source" in changed and merged["plug_source"] != "OTHER_BIDDER":
        merged["plug_quote_id"] = None
    if merged["plug_quote_id"] is not None:
        other = procurement_repo.quote_get(s, org, project["id"], merged["plug_quote_id"])
        if other is None or other["package_id"] != pkg["id"] or other["id"] == q["id"]:
            raise ShasmiError(ProblemType.VALIDATION, "A plug comes from another quote on this package")
        merged["plug_source"] = "OTHER_BIDDER"
    elif merged["plug_source"] == "OTHER_BIDDER":
        raise ShasmiError(ProblemType.VALIDATION, "Name the quote to plug from (plug_quote_id)")
    if "boq_item_id" in changed or "alternate_id" in changed:
        _remap(uow, q, line, merged)
    procurement_repo.line_update(s, org, line["id"], merged)
    row = procurement_repo.line_get(s, org, q["id"], line["id"])
    body = _kit.dump(QuoteLine, row or merged, COST_FIELDS, d.field_classes)
    return CommandResult(body, 200, "quote_line", line["id"])


def _remap(uow: UnitOfWork, q: Mapping[str, Any], line: Mapping[str, Any], merged: dict[str, Any]) -> None:
    """Point a line at another row; an empty placeholder already there gives way, a priced line doesn't."""
    if merged["boq_item_id"] is not None and merged["alternate_id"] is not None:
        raise ShasmiError(ProblemType.VALIDATION, "A quoted line maps to one item or alternate")
    target = merged["alternate_id"] or merged["boq_item_id"]
    if target is None:
        merged["match_status"] = "UNMATCHED"
        return
    s, org = uow.session, uow.caller.org_id
    if str(target) not in _rows_of(uow, q["package_id"]):
        raise ShasmiError(ProblemType.VALIDATION, "A quoted line maps to something outside this package")
    for other in procurement_repo.lines_of(s, org, [q["id"]]):
        if other["id"] == line["id"] or (other["alternate_id"] or other["boq_item_id"]) != target:
            continue
        if other["quoted_rate"] is not None or other["lump_sum_amount"] is not None or other["vendor_desc"]:
            raise ShasmiError(ProblemType.VALIDATION, "Another line of this quote is on that item")
        procurement_repo.line_tombstone(s, org, other["id"], uow.now())
    merged["resource_id"] = None
    merged.setdefault("match_status", "CONFIRMED")
    if merged["match_status"] == "UNMATCHED":
        merged["match_status"] = "CONFIRMED"


# --- awards -------------------------------------------------------------------------------------
def _bidder(lv: Levelled, quote: UUID) -> str:
    qid = str(quote)
    if qid not in lv.quotes:
        raise ShasmiError(
            ProblemType.CONFLICT_LOCKED, "Only a bidder's newest quote that isn't rejected can be awarded"
        )
    if qid not in lv.result.totals:
        raise ShasmiError(ProblemType.CONFLICT_LOCKED, "Set this quote's exchange rate first")
    return qid


def _priced(lv: Levelled, qid: str, key: str) -> leveling.Cell | None:
    cell = next(c for c in lv.result.cells[key] if c.quote_id == qid)
    return None if cell.amount is None or cell.plugged or "EXCLUDED" in cell.flags else cell


def _rate(lv: Levelled, qid: str, key: str) -> Decimal | None:
    cell = _priced(lv, qid, key)
    return None if cell is None else cell.rate


def _soft_award(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(SoftAward, cmd)
    project, pkg = _package(uow, cmd)
    _open(pkg)
    lv = level_package(uow, project, pkg["id"])
    qid = _bidder(lv, p.quote_id)
    if lv.result.missing[qid]:
        raise ShasmiError(
            ProblemType.CONFLICT_LOCKED,
            "This bid doesn't cover every item",
            f"{lv.result.missing[qid]} items are neither priced nor plugged",
        )
    valid = lv.quotes[qid]["valid_until"]
    if valid is not None and valid < uow.now().date():
        raise ShasmiError(ProblemType.CONFLICT_LOCKED, f"This quote expired on {valid.isoformat()}")
    for a in p.alternate_ids:
        if lv.keys.get(str(a)) != "ALTERNATE" or _priced(lv, qid, str(a)) is None:
            raise ShasmiError(ProblemType.VALIDATION, "Each alternate must be one this bidder priced")
    s, org, at = uow.session, uow.caller.org_id, uow.now()
    procurement_repo.soft_award_retire(s, org, pkg["id"], at)
    aid = new_id()
    base = {
        "org": org,
        "package": pkg["id"],
        "quote": p.quote_id,
        "kind": "SOFT",
        "at": at,
        "recommended_by": uow.caller.user_id,
        "note": p.note,
    }
    procurement_repo.award_insert(s, base | {"id": aid})
    for a in dict.fromkeys(p.alternate_ids):
        procurement_repo.award_insert(s, base | {"id": new_id(), "alternate_id": a})
    procurement_repo.package_set_status(s, org, pkg["id"], "SOFT_AWARDED")
    award = Subject("AWARD", pkg["id"], project["id"], str(pkg["name"]))
    emit_requested(uow, cmd, award, "award.approve")
    body = {
        "rev": revision_repo.current_rev(uow.session, uow.caller.org_id, project["id"]),
        "award_id": str(aid),
        "kind": "SOFT",
        "commitment_id": None,
        "repriced_items": 0,
    }
    return CommandResult(body, 200, "award", aid, {"quote_id": str(p.quote_id), "kind": "SOFT"})


def _separation(uow: UnitOfWork, soft: Mapping[str, Any], p: AwardCreate) -> bool:
    """True when the recommender is self-approving (allowed only in SELF_APPROVE mode, with a reason)."""
    if soft["recommended_by"] != uow.caller.user_id:
        return False
    if approval_repo.sod_mode(uow.session, uow.caller.org_id) != "SELF_APPROVE":
        raise ShasmiError(
            ProblemType.AUTHZ_DENIED, "You recommended this bid", "ask someone else to award it"
        )
    if not p.self_approve or p.reason is None:
        raise ShasmiError(
            ProblemType.AUTHZ_DENIED, "You recommended this bid", "award it with self_approve and a reason"
        )
    return True


def _chosen(lv: Levelled, qid: str, p: AwardCreate, soft: Mapping[str, Any], done: set[UUID]) -> list[str]:
    alts = [str(a) for a in (p.alternate_ids or sorted(soft["alternate_ids"], key=str))]
    if p.item_ids:
        keys = [str(i) for i in dict.fromkeys(p.item_ids)]
        for k in keys:
            if lv.keys.get(k) not in ("ITEM", "RESOURCE") or UUID(k) in done or _priced(lv, qid, k) is None:
                raise ShasmiError(
                    ProblemType.CONFLICT_LOCKED, "Each item must be one this bidder priced and still open"
                )
    else:
        keys = [
            k
            for k, kind in lv.keys.items()
            if kind != "ALTERNATE" and UUID(k) not in done and _priced(lv, qid, k)
        ]
    for a in alts:
        if lv.keys.get(a) != "ALTERNATE" or UUID(a) in done or _priced(lv, qid, a) is None:
            raise ShasmiError(
                ProblemType.VALIDATION, "Each alternate must be one this bidder priced and still open"
            )
    if not keys and not alts:
        raise ShasmiError(ProblemType.CONFLICT_LOCKED, "Nothing left that this bidder priced")
    return keys + alts


def _push(
    uow: UnitOfWork, cmd: Command, ctx: tuple[Mapping[str, Any], Levelled, str, UUID], keys: Sequence[str]
) -> int:
    project, lv, qid, award = ctx
    s, org = uow.session, uow.caller.org_id
    items = {UUID(k): _priced(lv, qid, k) for k in keys if lv.keys[k] == "ITEM"}
    res = {UUID(k): _priced(lv, qid, k) for k in keys if lv.keys[k] == "RESOURCE"}
    ref = {"award_id": str(award), "quote_id": qid}
    before = procurement_repo.boq_push(
        s,
        org,
        {k: c.rate for k, c in items.items() if c and c.rate is not None},
        str(lv.package["category"]),
        ref,
    )
    lines = {k: lv.lines[(qid, str(k))]["id"] for k in res}
    before_res = procurement_repo.resource_push(
        s, org, {k: (c.rate, lines[k]) for k, c in res.items() if c and c.rate is not None}
    )
    change = Change(
        f"Awarded {lv.package['name']} to {lv.quotes[qid]['vendor_name']}"[:200],
        {"op": "award", "award_id": str(award), "nodes": before, "resources": before_res},
        tuple(items),
        tuple(res),
    )
    rev = _kit.record_change(uow, cmd, project["id"], change)
    reprice(uow, project)
    return rev


def _award(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(AwardCreate, cmd)
    project, pkg = _package(uow, cmd, editing=p.push_rates)
    _open(pkg)
    s, org, at = uow.session, uow.caller.org_id, uow.now()
    soft = procurement_repo.soft_award_live(s, org, pkg["id"])
    if soft is None or soft["quote_id"] != p.quote_id:
        raise ShasmiError(ProblemType.CONFLICT_LOCKED, "Recommend this quote first (soft award)")
    selfish = _separation(uow, soft, p)
    lv = level_package(uow, project, pkg["id"])
    if p.push_rates and lv.currency != project["currency"]:
        raise ShasmiError(
            ProblemType.CONFLICT_LOCKED,
            "Rates go into the BOQ in the project currency",
            "award without push_rates, or level this package in the project currency",
        )
    qid = _bidder(lv, p.quote_id)
    done = procurement_repo.awarded_keys(s, org, pkg["id"])
    keys = _chosen(lv, qid, p, soft, done)
    aid, q = new_id(), lv.quotes[qid]
    base = {
        "org": org,
        "package": pkg["id"],
        "quote": p.quote_id,
        "kind": "FINAL",
        "at": at,
        "recommended_by": soft["recommended_by"],
        "approved_by": uow.caller.user_id,
        "approved_at": at,
        "self_approved": selfish,
        "note": p.reason,
    }
    rev = (
        _push(uow, cmd, (project, lv, qid, aid), keys)
        if p.push_rates
        else revision_repo.current_rev(uow.session, uow.caller.org_id, project["id"])
    )
    procurement_repo.award_insert(s, base | {"id": aid, "pushed_event_rev": rev if p.push_rates else None})
    amount = Decimal(0)
    for k in keys:
        cell = _priced(lv, qid, k)
        amount += cell.amount if cell and cell.amount is not None else Decimal(0)
        kind = lv.keys[k]
        col = {"ITEM": "boq_item_id", "RESOURCE": "resource_id", "ALTERNATE": "alternate_id"}[kind]
        procurement_repo.award_insert(
            s, base | {"id": new_id(), col: UUID(k), "awarded_rate": cell.rate if cell else None}
        )
    cid = new_id()
    ok = procurement_repo.commitment_insert(
        s,
        {
            "id": cid,
            "org": org,
            "project": project["id"],
            "package": pkg["id"],
            "vendor": q["vendor_id"],
            "award": aid,
            "kind": p.kind,
            "ref": p.commitment_ref,
            "currency": lv.currency,
            "amount": amount,
            "by": uow.caller.user_id,
            "at": at,
        },
    )
    if not ok:
        raise ShasmiError(ProblemType.VALIDATION, "This commitment reference is already used")
    procurement_repo.quote_update(s, org, q["id"], dict(q) | {"status": "AWARDED"})
    procurement_repo.soft_award_retire(s, org, pkg["id"], at)
    base_keys = {k for k, kind in lv.keys.items() if kind != "ALTERNATE"}
    all_done = base_keys <= {str(k) for k in done} | set(keys)
    procurement_repo.package_set_status(s, org, pkg["id"], "AWARDED" if all_done else "LEVELING")
    award = Subject("AWARD", pkg["id"], project["id"], str(pkg["name"]))
    emit_decided(uow, cmd, award, Verdict(soft["recommended_by"], True, p.reason if selfish else None))
    pushed = sum(1 for k in keys if lv.keys[k] != "ALTERNATE" and _rate(lv, qid, k) is not None)
    pushed = pushed if p.push_rates else 0
    body = {
        "rev": rev,
        "award_id": str(aid),
        "kind": "FINAL",
        "commitment_id": str(cid),
        "repriced_items": pushed,
    }
    detail = {
        "quote_id": qid,
        "commitment_ref": p.commitment_ref,
        "amount": str(amount),
        "self_approved": selfish,
        "reason": p.reason,
    }
    return CommandResult(body, 200, "award", aid, detail)


# --- vendors ------------------------------------------------------------------------------------
def _vendor_create(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(VendorCreate, cmd)
    vid, s, org = new_id(), uow.session, uow.caller.org_id
    v = p.model_dump(mode="python") | {"name": p.name.strip()}
    if not procurement_repo.vendor_insert(s, org, vid, v):
        raise ShasmiError(ProblemType.VALIDATION, "The directory already has a firm with this name")
    row = procurement_repo.vendor_get(s, org, vid)
    return CommandResult(vendor_body(row or {}), 201, "vendor", vid)


def _vendor_update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    patch = _kit.parse(VendorPatch, cmd)
    s, org = uow.session, uow.caller.org_id
    row = procurement_repo.vendor_get(s, org, _kit.uuid_of(cmd, "vendor_id"), lock=True)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    expect_version(int(row["version"]), cmd.expected_version)
    changed = patch.model_dump(exclude_unset=True, mode="python")
    for k in ("name", "kind", "active", "trades"):
        if k in changed and changed[k] is None:
            raise ShasmiError(ProblemType.VALIDATION, f"{k} can't be cleared")
    if "name" in changed:
        changed["name"] = changed["name"].strip()
    if not procurement_repo.vendor_update(s, org, row["id"], row | changed):
        raise ShasmiError(ProblemType.VALIDATION, "The directory already has a firm with this name")
    out = procurement_repo.vendor_get(s, org, row["id"])
    return CommandResult(vendor_body(out or {}), 200, "vendor", row["id"])


def register(bus: CommandBus) -> None:
    """Bid leveling and directory commands."""
    edit = "procurement.edit"
    for type_, handler in (
        ("package.create", _package_create),
        ("package.update", _package_update),
        ("package.items.set", _package_items),
        ("package.alternate.create", _alternate_create),
        ("quote.create", _quote_create),
        ("quote.update", _quote_update),
        ("quote.line.update", _line_update),
    ):
        bus.register(type_, 1, permission=edit, handler=handler)
    bus.register("award.recommend", 1, permission="award.recommend", handler=_soft_award)
    bus.register("award.approve", 1, permission="award.approve", handler=_award)
    bus.register("vendor.create", 1, permission="vendor.manage", handler=_vendor_create)
    bus.register("vendor.update", 1, permission="vendor.manage", handler=_vendor_update)
