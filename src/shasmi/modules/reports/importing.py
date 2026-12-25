"""Read a parsed spreadsheet as a bill: find the header row, suggest a column mapping, plan the nodes.

Pure functions, no database (the import jobs call them). Following the reference study's rules for
Shasmi: the header row is found within the first rows by column-name aliases and the user can override
the mapping; summary and total rows are split out, not imported as items; quantities and rates are read
straight to Decimal through the bounded kinds, never float; every problem is reported by sheet, row and
column without echoing the cell (a cell may hold a rate).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from shasmi.core.money import Kind, NumberError, check
from shasmi.engine import RoundingPolicy

__all__ = ["HEADER_SCAN", "MAX_NODES", "Planned", "detect_header", "header_columns", "plan", "read_number"]

HEADER_SCAN = 30
MAX_NODES = 10_000
MAX_ISSUES = 200
_ALIASES = {
    "REF": (
        "ref",
        "reference",
        "item",
        "item no",
        "item ref",
        "no",
        "s no",
        "sl no",
        "sr no",
        "code",
        "bill ref",
    ),
    "DESCRIPTION": (
        "description",
        "desc",
        "particulars",
        "item description",
        "description of work",
        "details",
    ),
    "UNIT": ("unit", "units", "uom", "unit of measure"),
    "QTY": ("qty", "quantity", "quantities", "qnty", "qty."),
    "RATE": ("rate", "unit rate", "unit price", "price"),
    "AMOUNT": ("amount", "total", "value", "total amount", "amount total"),
    "LEVEL": ("level", "depth", "indent"),
    "NOTE": ("note", "notes", "remark", "remarks", "comment", "comments"),
}
_TOTAL_ROW = re.compile(
    r"^\s*(sub[\s-]*)?total\b|^\s*(carried|brought)\s+(forward|to|from)\b|^\s*(to\s+)?collection\b|"
    r"^\s*page\s+total\b|^\s*summary\b",
    re.IGNORECASE,
)
_SPACES = re.compile(r"\s+")
_PUNCT = re.compile(r"[^\w\s]")
_CURRENCY = re.compile(r"\s*\((?:[a-z]{3}|[^)]{1,4})\)\s*$")


def _norm(header: str) -> str:
    h = _CURRENCY.sub("", header.strip().lower())
    return _SPACES.sub(" ", _PUNCT.sub(" ", h)).strip()


def _field_of(header: str) -> str | None:
    h = _norm(header)
    if not h:
        return None
    for field, names in _ALIASES.items():
        if h in names:
            return field
    for field, names in _ALIASES.items():
        if any(h.startswith(n + " ") for n in names if len(n) > 3):
            return field
    return None


def header_columns(row: Sequence[str]) -> list[str]:
    """The header row's column names: blanks named by position, repeats numbered, so each is unique."""
    out: list[str] = []
    for i, cell in enumerate(row):
        name = (cell.strip() or f"Column {i + 1}")[:60]
        base, n = name, 2
        while name in out:
            name = f"{base[:55]} ({n})"
            n += 1
        out.append(name)
    while out and out[-1].startswith("Column ") and not row[len(out) - 1].strip():
        out.pop()
    return out


def detect_header(rows: Sequence[Sequence[str]]) -> tuple[int | None, list[dict[str, str]]]:
    """(0-based header row index or None, suggested mapping). The header is the first row in the first
    HEADER_SCAN rows with the most recognised columns, at least two of them and one a description."""
    best: tuple[int, int] | None = None
    for i, row in enumerate(rows[:HEADER_SCAN]):
        found = {f for c in row if (f := _field_of(c))}
        if "DESCRIPTION" in found and len(found) >= 2 and (best is None or len(found) > best[1]):
            best = (i, len(found))
    if best is None:
        return None, []
    cols = header_columns(rows[best[0]])
    mapping, used = [], set()
    for name, cell in zip(cols, rows[best[0]], strict=False):
        field = _field_of(cell)
        if field is None or field in used:
            field = "IGNORE"
        used.add(field)
        mapping.append({"column": name, "field": field})
    return best[0], mapping


def read_number(text: str, kind: Kind) -> Decimal | None:
    """A cell's number as an exact Decimal of `kind`, or None when blank. Thousands separators,
    a decimal comma and accounting negatives "(12.50)" are read; anything else raises NumberError."""
    t = text.strip().replace("\u00a0", "").replace(" ", "")
    if not t or t in {"-", "\u2013"}:
        return None
    negative = t.startswith("(") and t.endswith(")")
    t = t.strip("()")
    if "," in t and "." in t:
        t = t.replace(".", "").replace(",", ".") if t.rfind(",") > t.rfind(".") else t.replace(",", "")
    elif "," in t:
        head, _, tail = t.rpartition(",")
        t = t.replace(",", "") if len(tail) == 3 and head.replace(",", "").isdigit() else head + "." + tail
    value = check(kind, ("-" + t) if negative else t)
    return value


@dataclass(frozen=True, slots=True)
class Planned:
    """One node to create: its type, how deep under the bill, its wording and numbers, its sheet row."""

    node_type: str
    depth: int
    description: str
    row: int
    ref_code: str | None = None
    unit: str | None = None
    qty: Decimal | None = None
    rate: Decimal | None = None


def _issue(sheet: str, row: int, column: str | None, message: str) -> dict[str, Any]:
    return {"sheet": sheet, "row": row, "column": column, "message": message}


class _Row:
    def __init__(self, cells: Sequence[str], index: Mapping[str, int], cols: Mapping[str, str]) -> None:
        self.cells, self.index, self.cols = cells, index, cols

    def text(self, field: str, limit: int) -> str | None:
        i = self.index.get(field)
        if i is None or i >= len(self.cells):
            return None
        value = self.cells[i].strip()
        return value[:limit] or None


def plan(
    sheet: str,
    rows: Sequence[Sequence[str]],
    header: int,
    mapping: Sequence[Mapping[str, str]],
    policy: RoundingPolicy,
) -> tuple[list[Planned], list[dict[str, Any]]]:
    """The nodes to create from the data rows under `header`, and the issues found."""
    cols = header_columns(rows[header])
    index = {m["field"]: cols.index(m["column"]) for m in mapping if m["field"] != "IGNORE"}
    names = {m["field"]: m["column"] for m in mapping}
    out: list[Planned] = []
    issues: list[dict[str, Any]] = []
    levels = 0

    def note(row: int, field: str | None, message: str) -> None:
        if len(issues) < MAX_ISSUES:
            issues.append(_issue(sheet, row, names.get(field) if field else None, message))

    def number(r: _Row, field: str, kind: Kind, at: int) -> Decimal | None:
        raw = r.text(field, 64)
        try:
            return None if raw is None else read_number(raw, kind)
        except NumberError:
            note(at, field, "Not a number this field can hold, left out")
            return None

    for n, cells in enumerate(rows[header + 1 :], start=header + 2):
        r = _Row(cells, index, names)
        desc, ref = r.text("DESCRIPTION", 4000), r.text("REF", 40)
        qty, rate = number(r, "QTY", Kind.QTY, n), number(r, "RATE", Kind.RATE, n)
        amount = number(r, "AMOUNT", Kind.AMOUNT, n)
        level_text, unit, extra = r.text("LEVEL", 10), r.text("UNIT", 20), r.text("NOTE", 4000)
        if not any((desc, ref, qty, rate, amount, unit, extra)):
            continue
        if desc is None:
            note(n, "DESCRIPTION", "No description, row left out")
            continue
        if qty is None and rate is None and _TOTAL_ROW.search(desc):
            note(n, None, "Total or summary row, not imported")
            continue
        if len(out) >= MAX_NODES:
            note(n, None, f"More than {MAX_NODES} rows: the rest were left out")
            break
        if qty is None and rate is None and unit is None:
            depth = _level(level_text) if level_text else (1 if ref else 0)
            if depth:
                levels = min(depth, levels + 1)
                out.append(Planned("LEVEL" if levels == 1 else "SUBLEVEL", levels, desc, n, ref))
            else:
                out.append(Planned("NOTE", levels + 1, desc, n, ref))
            continue
        if amount is not None and qty is not None and rate is not None and policy.extend(qty, rate) != amount:
            note(n, "AMOUNT", "Amount differs from quantity times rate: the rate was kept")
        elif amount is not None and rate is None:
            note(n, "AMOUNT", "Amount without a rate: not imported, price the item in Shasmi")
        out.append(Planned("ITEM", levels + 1, desc, n, ref, unit, qty, rate))
        if extra:
            out.append(Planned("NOTE", levels + 1, extra, n))
    return out, issues


def _level(text: str) -> int:
    t = text.strip()
    return max(1, min(int(t), 20)) if t.isdigit() else 1
