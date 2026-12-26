"""Build a printed report from a project, and check it adds up.

Figures come from the engine, priced in memory from the same inputs the app's caches were written from,
and are checked against those caches first: if any item, bill or the tender total differs, the job fails
("prices are out of date") instead of printing something the app doesn't show. Then `reconcile()`
recomputes every total from the printed text, so what is printed adds up to the last decimal.

What the caller can't read stays out: net cost columns and reports (resource summary, rate analysis,
advanced build-ups) need NET_COST, margin needs MARGIN (RT-07, same field classes as the API).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

from shasmi.adapters.db import boq_repo, depth_repo, estimate_repo, report_repo
from shasmi.core.money import Kind, RoundingMode
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.engine import Flag, ItemResult, LineType, RoundingPolicy, Workbook
from shasmi.modules.boq.hours import hours_of
from shasmi.modules.boq.pricing import estimate_of, policy_of
from shasmi.modules.reports.paging import Layout, Printed, paginate
from shasmi.platform.uow import UnitOfWork
from shasmi.ports.documents import Column, Report, Row

__all__ = ["NEEDS_NET_COST", "ReconcileError", "Selection", "build_report", "reconcile"]

NEEDS_NET_COST = frozenset({"RESOURCE_SUMMARY", "RATE_ANALYSIS"})
_TITLES = {
    "BOQ": "Bill of quantities",
    "PRICED_BOQ": "Priced bill of quantities",
    "RESOURCE_SUMMARY": "Resource summary (net cost)",
    "RATE_ANALYSIS": "Rate analysis (net cost)",
    "TENDER_SUMMARY": "Tender summary",
}
_PAGE = 1000
_ZERO = Decimal(0)


class ReconcileError(ShasmiError):
    """A printed total doesn't equal the sum of its printed rows (or the app's figure)."""

    def __init__(self, detail: str) -> None:
        """Internal: the report would not add up, so nothing is printed."""
        super().__init__(ProblemType.INTERNAL, "The report doesn't add up", detail)


@dataclass(frozen=True, slots=True)
class Selection:
    """What to print: the report, its layout and the bills (empty: all)."""

    report: str
    layout: str = "NORMAL"
    bill_ids: tuple[UUID, ...] = ()


def _qty_text(v: Decimal) -> str:
    text = format(v, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


class _Fmt:
    def __init__(self, policy: RoundingPolicy) -> None:
        self.p = policy

    def amt(self, v: Decimal | None) -> str | None:
        return None if v is None else format(self.p.amount(v), "f")

    def rate(self, v: Decimal | None) -> str | None:
        return None if v is None else format(self.p.rate(v), "f")

    def qty(self, v: Decimal | None) -> str | None:
        return None if v is None else _qty_text(self.p.cache(Kind.QTY, v))


def _tree(uow: UnitOfWork, project: UUID) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    while True:
        page = boq_repo.node_tree(uow.session, uow.caller.org_id, project, limit=_PAGE, offset=len(out))
        out += page
        if len(page) < _PAGE:
            return out


def _check_caches(wb: Workbook, project: Mapping[str, Any], nodes: Sequence[Mapping[str, Any]]) -> None:
    p = wb.policy
    stale = project["gross_total"] != p.cache(Kind.AMOUNT, wb.tender.gross)
    for n in nodes:
        key = str(n["id"])
        if n["node_type"] == "ITEM":
            r = wb.items.get(key)
            stale |= r is None or n["gross_total"] != p.cache(Kind.AMOUNT, r.gross_amount)
        elif n["node_type"] != "NOTE":
            t = wb.totals.get(key)
            stale |= n["gross_total"] != p.cache(Kind.AMOUNT, t.gross if t else _ZERO)
    if stale:
        raise ShasmiError(
            ProblemType.CONFLICT_STALE_VERSION,
            "Prices are out of date",
            "recalculate the project, then print again",
        )


class _Builder:
    def __init__(
        self, uow: UnitOfWork, project: Mapping[str, Any], sel: Selection, allowed: frozenset[str]
    ) -> None:
        self.uow, self.project, self.sel = uow, project, sel
        self.net, self.margin = "NET_COST" in allowed, "MARGIN" in allowed
        if (sel.report in NEEDS_NET_COST or sel.layout == "ADVANCED") and not self.net:
            raise ShasmiError(
                ProblemType.AUTHZ_DENIED, "This report shows net cost", "it needs cost.net.read"
            )
        self.rows_in = estimate_repo.load_estimate(uow.session, uow.caller.org_id, project["id"])
        self.wb = Workbook(estimate_of(project, self.rows_in))
        self.nodes = _tree(uow, project["id"])
        _check_caches(self.wb, project, self.nodes)
        self.f = _Fmt(self.wb.policy)
        self.children: dict[str | None, list[dict[str, Any]]] = {}
        for n in self.nodes:
            self.children.setdefault(str(n["parent_id"]) if n["parent_id"] else None, []).append(n)
        bills = self.children.get(None, [])
        live = {n["id"] for n in bills}
        if any(b not in live for b in sel.bill_ids):
            raise ShasmiError(ProblemType.VALIDATION, "A bill to print is not a live bill of this project")
        self.bills = [b for b in bills if not sel.bill_ids or b["id"] in sel.bill_ids]
        self.wanted = self._subtrees()
        self.est = self.wb.estimate().items
        self.lines = {str(w["id"]): w for w in self.rows_in.worksheet_lines}
        self._names: dict[str, tuple[str, str]] | None = None
        self.out: list[Row] = []
        self.origin: dict[int, Any] = {}  # printed row -> the BOQ node it shows (page breaks, T10)
        self.spans: list[tuple[int, int | None]] = []  # per printed bill: its first row and its total row

    def _subtrees(self) -> set[Any]:
        under: set[Any] = set()
        stack = [b["id"] for b in self.bills]
        while stack:
            kids = self.children.get(str(stack.pop()), [])
            under |= {k["id"] for k in kids}
            stack += [k["id"] for k in kids]
        return under

    def names(self) -> dict[str, tuple[str, str]]:
        """Resource code -> (description, unit), read once."""
        if self._names is None:
            self._names = report_repo.resource_names(
                self.uow.session, self.uow.caller.org_id, self.project["id"]
            )
        return self._names

    # ---- shared -------------------------------------------------------------------------------
    def _add(self, row: Row) -> int:
        self.out.append(row)
        return len(self.out) - 1

    def _grand(self, label: str, sums: list[int], width: int, at: int) -> None:
        total = sum(
            (self.wb.totals[str(b["id"])].gross for b in self.bills if str(b["id"]) in self.wb.totals), _ZERO
        )
        if not self.sel.bill_ids:
            total = self.wb.tender.gross
        cells: list[str | None] = [None] * width
        cells[1], cells[at] = label, self.f.amt(total)
        self._add(Row("TOTAL", tuple(cells), sums=tuple(sums), expected=self.f.amt(total), grand=True))

    def report(self) -> Report:
        kind = self.sel.report
        if kind in {"BOQ", "PRICED_BOQ"}:
            cols, amount = self._bills(priced=kind == "PRICED_BOQ")
        elif kind == "TENDER_SUMMARY":
            cols, amount = self._summary()
        elif kind == "RESOURCE_SUMMARY":
            cols, amount = self._resources()
        else:
            cols, amount = self._rate_analysis()
        p = self.wb.policy
        names = [c.title for c in cols]
        return Report(
            title=_TITLES[kind] + (" (with build-ups)" if self.sel.layout == "ADVANCED" else ""),
            subtitle=f"{self.project['code']} {self.project['name']} ({self.project['currency']})",
            columns=tuple(cols),
            rows=tuple(self.out),
            amount_column=amount,
            qty_column=names.index("Qty") if "Qty" in names else None,
            rate_column=names.index("Rate") if "Rate" in names else None,
            rate_before_amount=p.round_rate_before_amount,
            rounding_mode=p.mode.name,
        )

    # ---- bills --------------------------------------------------------------------------------
    def _bill_columns(self, priced: bool) -> list[Column]:
        p = self.wb.policy
        cols = [Column("Ref", "TEXT", 1), Column("Description", "TEXT", 5), Column("Unit", "TEXT", 1),
                Column("Qty", "QTY", 1)]  # fmt: skip
        if priced:
            cols += [Column("Rate", "RATE", 1, p.rate_dp), Column("Amount", "AMOUNT", 2, p.amount_dp)]
        return cols

    def _bills(self, priced: bool) -> tuple[list[Column], int | None]:
        cols = self._bill_columns(priced)
        width = len(cols)
        tops = []
        for b in self.bills:
            start = len(self.out)
            tops.append(self._node(b, 0, priced, width))
            self.spans.append((start, tops[-1]))
        if priced:
            self._grand("Total carried to tender summary", [t for t in tops if t is not None], width, 5)
        return cols, 5 if priced else None

    def _node(self, n: Mapping[str, Any], depth: int, priced: bool, width: int) -> int | None:
        """Print a node; returns the row index its parent adds up (an item row or a total row)."""
        key, kind = str(n["id"]), n["node_type"]
        text = [n["ref_code"], n["description"]]
        self.origin[len(self.out)] = n["id"]
        if kind == "NOTE":
            self._add(Row("NOTE", (*text, *([None] * (width - 2))), depth))
            return None
        if kind == "ITEM":
            return self._item(n, depth, priced, width)
        self._add(Row("HEADING", (*text, *([None] * (width - 2))), depth))
        sums = [
            i
            for c in self.children.get(key, [])
            if (i := self._node(c, depth + 1, priced, width)) is not None
        ]
        if not priced:
            return None
        total = self.wb.totals.get(key)
        value = self.f.amt(total.gross if total else _ZERO)
        label = f"Total {n['ref_code'] or n['description']}"[:120]
        return self._add(Row("TOTAL", (None, label, None, None, None, value), depth, tuple(sums), value))

    def _item(self, n: Mapping[str, Any], depth: int, priced: bool, width: int) -> int | None:
        r = self.wb.items[str(n["id"])]
        desc = n["description"] + _suffix(r)
        qty = self.f.qty(n["qty"])
        if not priced:
            self._add(Row("ITEM", (n["ref_code"], desc, n["unit"], qty), depth))
            return None
        rate, amount = self._priced(r)
        at = self._add(Row("ITEM", (n["ref_code"], desc, n["unit"], qty, rate, amount), depth))
        if self.sel.layout == "ADVANCED":
            self._details(n, r, depth + 1, width)
        return at

    def _priced(self, r: ItemResult) -> tuple[str | None, str | None]:
        flags = r.flags
        if flags & {Flag.UNPRICED, Flag.INCLUDED}:
            return None, None
        if Flag.OMITTED in flags or Flag.PROVISIONAL in flags:
            return None, self.f.amt(r.gross_amount)
        if Flag.RATE_ONLY in flags or Flag.NO_QUANTITY in flags:
            return self.f.rate(r.gross_rate), None
        return self.f.rate(r.gross_rate), self.f.amt(r.gross_amount)

    # ---- build-ups (net cost) -----------------------------------------------------------------
    def _details(self, n: Mapping[str, Any], r: ItemResult, depth: int, width: int) -> None:
        if not r.lines or Flag.OVERRIDE in r.flags:
            return
        names, lines, divisor = self.names(), self.lines, self.est[str(n["id"])].divisor
        for lr in r.lines:
            w = lines.get(lr.line_id)
            if w is None or w["line_type"] != LineType.RESOURCE.value:
                continue
            code = w["resource_code"]
            desc, unit = names.get(code, (code, None))
            per_unit = lr.quantity / w["per"] / divisor
            rate = self.wb.rates[code].rate if code in self.wb.rates else None
            cells = [
                code,
                desc,
                unit,
                self.f.qty(per_unit),
                self.f.rate(rate),
                self.f.rate(lr.amount / divisor),
            ]
            self._add(Row("DETAIL", tuple(cells[:width]), depth))

    def _rate_analysis(self) -> tuple[list[Column], int | None]:
        cols = self._bill_columns(priced=True)
        cols[5] = Column("Amount per unit", "RATE", 2, self.wb.policy.rate_dp)
        for n in self.nodes:
            if n["node_type"] != "ITEM" or n["id"] not in self.wanted:
                continue
            r = self.wb.items[str(n["id"])]
            if not r.lines:
                continue
            self._add(Row("HEADING", (n["ref_code"], n["description"], n["unit"], None, None, None)))
            self._details(n, r, 1, 6)
            rate = self.f.rate(r.net_rate)
            self._add(Row("NOTE", (None, "Net unit rate" + _suffix(r), None, None, rate, None), 1))
        return cols, None

    # ---- summaries ----------------------------------------------------------------------------
    def _summary(self) -> tuple[list[Column], int | None]:
        p = self.wb.policy
        cols = [
            Column("Ref", "TEXT", 1),
            Column("Bill", "TEXT", 5),
            Column("Amount", "AMOUNT", 2, p.amount_dp),
        ]
        if self.net:
            cols.append(Column("Net cost", "AMOUNT", 2, p.amount_dp))
        if self.net and self.margin:
            cols.append(Column("Margin", "AMOUNT", 2, p.amount_dp))
        sums = []
        for b in self.bills:
            t = self.wb.totals.get(str(b["id"]))
            gross, net = (t.gross, t.net) if t else (_ZERO, _ZERO)
            cells = [b["ref_code"], b["description"], self.f.amt(gross)]
            cells += [self.f.amt(net)] if self.net else []
            cells += [self.f.amt(gross - net)] if self.net and self.margin else []
            sums.append(self._add(Row("ITEM", tuple(cells))))
        self._grand("Tender total", sums, len(cols), 2)
        return cols, 2

    def _resources(self) -> tuple[list[Column], int | None]:
        p, f = self.wb.policy, self.f
        lines, items, est, wanted = self.lines, self.wb.items, self.est, self.wanted
        qty: dict[str, Decimal] = {}
        for n in self.nodes:
            key = str(n["id"])
            item = est.get(key)
            r = items.get(key)
            if n["id"] not in wanted or item is None or r is None or item.qty is None or item.omitted:
                continue
            if not r.lines or Flag.OVERRIDE in r.flags:
                continue
            for lr in r.lines:
                w = lines.get(lr.line_id)
                if w is not None and w["line_type"] == LineType.RESOURCE.value:
                    code = w["resource_code"]
                    qty[code] = qty.get(code, _ZERO) + item.qty * lr.quantity / w["per"] / item.divisor
        names = self.names()
        cols = self._bill_columns(priced=True)
        cols[0] = Column("Code", "TEXT", 1)
        sums = []
        for code in sorted(qty):
            q = p.cache(Kind.QTY, qty[code])
            rate = self.wb.rates[code].rate
            desc, unit = names.get(code, (code, ""))
            cells = (code, desc, unit, f.qty(q), f.rate(rate), f.amt(p.extend(q, rate)))
            sums.append(self._add(Row("ITEM", cells)))
        total = sum((p.extend(p.cache(Kind.QTY, q), self.wb.rates[c].rate) for c, q in qty.items()), _ZERO)
        cells_t = (None, "Total net resource cost", None, None, None, f.amt(total))
        self._add(Row("TOTAL", cells_t, sums=tuple(sums), expected=f.amt(total), grand=True))
        crews = depth_repo.crew_resources(self.uow.session, self.uow.caller.org_id, self.project["id"])
        day = depth_repo.working_day_hours(self.uow.session, self.uow.caller.org_id)
        hrs = hours_of(self.wb, self.rows_in, crews, day, frozenset(str(i) for i in wanted))
        for label, value in (("Labour hours", hrs.labour), ("Plant hours", hrs.plant)):
            if value:  # T10: hour totals from the build-ups (resources measured in hours)
                self._add(Row("NOTE", (None, label, "hr", f.qty(value), None, None)))
        return cols, 5


def _suffix(r: ItemResult) -> str:
    for flag, word in (
        (Flag.OMITTED, "omitted"),
        (Flag.INCLUDED, "included"),
        (Flag.PROVISIONAL, "provisional"),
    ):
        if flag in r.flags:
            return f" ({word})"
    return " (rate only)" if Flag.RATE_ONLY in r.flags else ""


def build_report(
    uow: UnitOfWork, project: Mapping[str, Any], sel: Selection, allowed: frozenset[str]
) -> Report:
    """The report as printed text, checked against the app's caches and reconciled."""
    b = _Builder(uow, project, sel, allowed)
    report = b.report()
    if sel.report in {"BOQ", "PRICED_BOQ"}:
        printed = Printed(b.spans, b.origin, b.f.amt, sel.report == "PRICED_BOQ")
        report = paginate(report, printed, _layout(uow, project))
    reconcile(report, policy_of(project))
    return report


def _layout(uow: UnitOfWork, project: Mapping[str, Any]) -> Layout:
    row = depth_repo.print_layout_get(uow.session, uow.caller.org_id, project["id"])
    if row is None:
        return Layout()
    st = dict(row["settings"])
    return Layout(
        page_breaks=frozenset(row["page_breaks"]),
        page_totals=bool(st.get("page_totals")),
        collection_pages=bool(st.get("collection_pages")),
        summary_page=bool(st.get("summary_page")),
        rows_per_page=st.get("rows_per_page"),
    )


def reconcile(report: Report, policy: RoundingPolicy | None = None) -> None:
    """Recompute from printed figures: each total is the sum of its printed rows and equals the app's
    figure; with rate-before-amount rounding, each item's printed qty x printed rate is its amount."""
    a, q, r = report.amount_column, report.qty_column, report.rate_column
    if a is None:
        return
    places = report.columns[a].places
    pol = policy or RoundingPolicy(amount_dp=places, mode=RoundingMode[report.rounding_mode])
    for i, row in enumerate(report.rows):
        cell = row.cells[a]
        if row.kind == "ITEM" and report.rate_before_amount and q is not None and r is not None:
            qty, rate = row.cells[q], row.cells[r]
            if (
                qty
                and rate
                and cell is not None
                and pol.amount(Decimal(qty) * Decimal(rate)) != Decimal(cell)
            ):
                raise ReconcileError(f"row {i + 1}: quantity times rate is not the amount")
        if row.kind == "TOTAL":
            added = sum((Decimal(report.rows[j].cells[a] or "0") for j in row.sums), _ZERO)
            if cell is None or added != Decimal(cell):
                raise ReconcileError(f"row {i + 1}: the total is not the sum of its rows")
            if row.expected is not None and Decimal(row.expected) != Decimal(cell):
                raise ReconcileError(f"row {i + 1}: the total differs from the app")
