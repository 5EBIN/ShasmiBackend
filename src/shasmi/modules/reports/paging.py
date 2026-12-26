"""Bill pagination for printed bills of quantities (track T10).

The usual layout of a priced bill (RICS NRM2 bill format; Candy's paged bills): every bill starts on a new
page; each page ends with its page total "carried to collection"; the bill ends with a collection page
that lists its page totals and adds them up to the bill total; a summary page lists the bills and adds
them up to the tender total. Pages break before nodes the estimator chose, and after `rows_per_page`
printed rows when that is set.

Every added figure is a TOTAL row naming the rows it adds, so `reconcile()` checks the whole chain from
what is printed: items -> page total -> collection line -> bill total (= the app's bill total) -> summary
line (= the app's bill total) -> tender total (= the app's). Level subtotals inside a page stay as they
were and are not added again. An unpriced bill only takes the page breaks.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any

from shasmi.ports.documents import Report, Row

__all__ = ["Layout", "Printed", "paginate"]

_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class Layout:
    """A project's print layout (stored by the print_layout.set command)."""

    page_breaks: frozenset[Any] = frozenset()
    page_totals: bool = False
    collection_pages: bool = False
    summary_page: bool = False
    rows_per_page: int | None = None

    @property
    def active(self) -> bool:
        """Whether the layout changes a print at all."""
        return bool(
            self.page_breaks
            or self.page_totals
            or self.collection_pages
            or self.summary_page
            or self.rows_per_page
        )


class _Pager:
    def __init__(self, report: Report, layout: Layout, amt: Callable[[Decimal], str | None]) -> None:
        self.src, self.layout, self.amt = report, layout, amt
        self.width = len(report.columns)
        self.a = report.amount_column
        self.out: list[Row] = []
        self.moved: dict[int, int] = {}  # source row index -> new index

    def cells(self, label: str, value: str | None, ref: str | None = None) -> tuple[str | None, ...]:
        cells: list[str | None] = [None] * self.width
        cells[0], cells[1] = ref, label
        if self.a is not None:
            cells[self.a] = value
        return tuple(cells)

    def add(self, row: Row, src: int | None = None) -> int:
        self.out.append(row)
        if src is not None:
            self.moved[src] = len(self.out) - 1
        return len(self.out) - 1

    def page_total(self, items: list[int], page: int) -> int:
        assert self.a is not None
        value = sum((Decimal(self.out[i].cells[self.a] or "0") for i in items), _ZERO)
        label = f"Page {page} carried to collection"
        return self.add(Row("TOTAL", self.cells(label, self.amt(value)), sums=tuple(items)))

    def bill(self, start: int, total: int | None, origin: Mapping[int, Any], priced: bool) -> int | None:
        """Copy one bill's rows with its pages; returns the new index of its total row."""
        lay, rows = self.layout, self.src.rows
        end = total if total is not None else self._bill_end(start)
        totals = priced and lay.page_totals and self.a is not None
        pages: list[int] = []
        on_page: list[int] = []
        count = 0
        for i in range(start, end):
            row = rows[i]
            if row.sums:
                row = replace(row, sums=tuple(self.moved[j] for j in row.sums))
            brk = i == start and bool(self.out)
            if i != start and (
                origin.get(i) in lay.page_breaks or (lay.rows_per_page and count >= lay.rows_per_page)
            ):
                if totals:
                    pages.append(self.page_total(on_page, len(pages) + 1))
                on_page, count, brk = [], 0, True
            at = self.add(replace(row, page_break=brk) if brk else row, i)
            count += 1
            if totals and row.kind == "ITEM" and self.a is not None and row.cells[self.a] is not None:
                on_page.append(at)
        if total is None:
            return None
        if totals:
            pages.append(self.page_total(on_page, len(pages) + 1))
        bill_total = rows[total]
        if totals and lay.collection_pages:
            head = rows[start]
            label = f"Collection: {head.cells[1] or ''}"[:120]
            self.add(Row("HEADING", self.cells(label, None, head.cells[0]), page_break=True))
            a = self.a
            assert a is not None
            lines = [
                self.add(Row("TOTAL", self.cells(f"Page {n}", self.out[p].cells[a]), 1, (p,)))
                for n, p in enumerate(pages, start=1)
            ]
            return self.add(replace(bill_total, sums=tuple(lines)), total)
        return self.add(replace(bill_total, sums=tuple(self.moved[j] for j in bill_total.sums)), total)

    def _bill_end(self, start: int) -> int:
        rows = self.src.rows
        j = start + 1
        while j < len(rows) and not (rows[j].kind == "HEADING" and rows[j].depth == 0):
            j += 1
        return j


@dataclass(frozen=True, slots=True)
class Printed:
    """What the report builder knows about its rows: each bill's first and total row, the node each row
    shows, the amount formatter, and whether the bill is priced."""

    spans: Sequence[tuple[int, int | None]]
    origin: Mapping[int, Any]
    amt: Callable[[Decimal], str | None]
    priced: bool


def paginate(report: Report, printed: Printed, layout: Layout) -> Report:
    """The report laid out in pages, or the report itself when the layout changes nothing."""
    spans, origin, amt, priced = printed.spans, printed.origin, printed.amt, printed.priced
    if not layout.active or not spans:
        return report
    pg = _Pager(report, layout, amt)
    bill_totals: list[tuple[int, int]] = []  # (new total index, source bill heading)
    for start, total in spans:
        new = pg.bill(start, total, origin, priced)
        if new is not None:
            bill_totals.append((new, start))
    rows = report.rows
    last = spans[-1][1] if spans[-1][1] is not None else pg._bill_end(spans[-1][0]) - 1
    for i in range(last + 1, len(rows)):
        row = rows[i]
        if row.grand and priced and layout.summary_page and pg.a is not None:
            pg.add(Row("HEADING", pg.cells("Summary", None), page_break=True))
            lines = []
            for new, start in bill_totals:
                head, tot = rows[start], pg.out[new]
                cells = pg.cells(head.cells[1] or "", tot.cells[pg.a], head.cells[0])
                lines.append(pg.add(Row("TOTAL", cells, 1, (new,), tot.expected)))
            pg.add(replace(row, sums=tuple(lines)), i)
        else:
            pg.add(replace(row, sums=tuple(pg.moved[j] for j in row.sums)), i)
    return replace(report, rows=tuple(pg.out))
