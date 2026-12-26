"""The printed report as data: what RenderPort draws as PDF and ExportPort writes as xlsx or CSV.

Every number is already the printed text (fixed point at the project's places), so a PDF, an xlsx and a
CSV made from one Report show the same figures, and `reconcile()` can recompute every total from what
is printed. Text cells are untrusted (they come from users and imported files): writers pass them
through safe_cell (spreadsheets) or draw them as plain text (PDF), never as markup or formulas.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

__all__ = ["Column", "ColumnKind", "Report", "Row", "RowKind"]

ColumnKind = Literal["TEXT", "QTY", "RATE", "AMOUNT"]
RowKind = Literal["HEADING", "ITEM", "NOTE", "DETAIL", "TOTAL"]


@dataclass(frozen=True, slots=True)
class Column:
    """One column: its title, what it holds and its share of the page width."""

    title: str
    kind: ColumnKind
    width: int = 1
    places: int = 0  # decimal places printed (QTY prints as stored, up to 6)


@dataclass(frozen=True, slots=True)
class Row:
    """One printed row. `cells` line up with the report's columns; None prints blank.

    TOTAL rows name the rows they add up (`sums`, indexes into Report.rows) and the value the app shows
    (`expected`); DETAIL rows (build-up lines) are information only and are never added up.
    """

    kind: RowKind
    cells: tuple[str | None, ...]
    depth: int = 0
    sums: tuple[int, ...] = ()
    expected: str | None = None
    grand: bool = False
    page_break: bool = False  # starts a new printed page (bill pagination, T10)


@dataclass(frozen=True, slots=True)
class Report:
    """A titled table of rows, with the project's rounding facts for reconciliation."""

    title: str
    subtitle: str
    columns: tuple[Column, ...]
    rows: tuple[Row, ...]
    amount_column: int | None = None  # the column totals add up
    qty_column: int | None = None
    rate_column: int | None = None
    rate_before_amount: bool = True  # printed qty x printed rate gives the printed amount
    rounding_mode: str = "HALF_UP"
    notes: tuple[str, ...] = field(default_factory=tuple)
