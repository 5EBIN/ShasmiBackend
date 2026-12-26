"""Wire models for item worksheet lines (the rate build-up), previews, copies and the rate-analysis list."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from shasmi.api.types import Amount, Coeff, Factor, Pct, Rate, StrictModel
from shasmi.modules.boq.schemas import Changes
from shasmi.modules.library.schemas import Formula

__all__ = [
    "Line",
    "LineChange",
    "LineCreate",
    "LinePatch",
    "RateAnalysis",
    "RateAnalysisList",
    "SimLine",
    "Simulate",
    "Simulation",
    "Worksheet",
    "WorksheetChange",
    "WorksheetCopy",
]

VarName = Annotated[str, Field(min_length=1, max_length=32, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")]
Label = Annotated[str, Field(max_length=200)]


class LineCreate(StrictModel):
    """A worksheet line. RESOURCE: `resource_id` and `formula_expr` (the quantity per unit of item);
    VARIABLE: `var_name` and `formula_expr` (THK = 0.15); COMMENT and SUBTOTAL: `label`.
    `per` is the line's own basis (rate per 100 m2: per = 100). After `after_id`, first, or last."""

    line_type: Literal["RESOURCE", "VARIABLE", "COMMENT", "SUBTOTAL"]
    resource_id: UUID | None = None
    var_name: VarName | None = None
    label: Label | None = None
    formula_expr: Formula | None = None
    wastage_pct: Pct | None = None
    per: Factor | None = None
    after_id: UUID | None = None
    first: bool = False


class LinePatch(StrictModel):
    """Merge patch of a worksheet line (the type can't change)."""

    resource_id: UUID | None = None
    var_name: VarName | None = None
    label: Label | None = None
    formula_expr: Formula | None = None
    wastage_pct: Pct | None = None
    per: Factor | None = None


class Line(StrictModel):
    """A worksheet line with its computed coefficient and amount."""

    id: UUID
    sort_key: str
    line_type: str
    resource_id: UUID | None
    resource_code: str | None
    var_name: str | None
    label: str | None
    formula_expr: str | None
    wastage_pct: Pct
    per: Factor
    coefficient: Coeff
    line_amount: Rate
    version: int


class Worksheet(StrictModel):
    """An item's rate build-up (net cost: needs cost.net.read)."""

    lines: list[Line]


class LineChange(StrictModel):
    """Response of a worksheet command: the line (null once removed), the whole worksheet, price changes."""

    rev: int
    line: Line | None
    lines: list[Line]
    changes: Changes


class Simulate(StrictModel):
    """Price a proposed worksheet without saving it (the drawer preview): the whole set of lines as the
    user has them, in order. Nothing is written; the engine on the server does the maths."""

    lines: Annotated[list[LineCreate], Field(max_length=500)]


class SimLine(StrictModel):
    """A previewed line's computed coefficient and amount, by its position in the request."""

    index: int
    coefficient: Coeff
    line_amount: Rate


class Simulation(StrictModel):
    """The preview: each line, the build-up rate and the item's rates and total it would give."""

    lines: list[SimLine]
    buildup_rate: Rate
    net_unit_rate: Rate | None = None
    gross_unit_rate: Rate | None = None
    gross_total: Amount | None = None


class WorksheetCopy(StrictModel):
    """Copy another item's build-up (in this project or another the caller can read) into this item.
    `price_by_worksheet`: also switch the item to WORKSHEET pricing in the same command (needs
    boq.rate.edit as well); otherwise its pricing stays as it is."""

    from_project_id: UUID | None = None
    from_node_id: UUID
    mode: Literal["REPLACE", "APPEND"] = "REPLACE"
    price_by_worksheet: bool = False


class WorksheetChange(StrictModel):
    """Response of a whole-worksheet command: the change log rev, the worksheet, the price changes."""

    rev: int
    lines: list[Line]
    changes: Changes


class RateAnalysis(StrictModel):
    """An item that has a build-up: its reference, wording, unit, line count and build-up rate."""

    node_id: UUID
    ref: str | None
    description: str
    unit: str | None
    line_count: int
    buildup_rate: Rate


class RateAnalysisList(StrictModel):
    """A page of the project's rate analyses, in tree order."""

    items: list[RateAnalysis]
    next_cursor: str | None
