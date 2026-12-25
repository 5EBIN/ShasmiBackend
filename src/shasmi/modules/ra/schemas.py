"""Wire models for item worksheet lines (the rate build-up)."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from shasmi.api.types import Coeff, Factor, Pct, Rate, StrictModel
from shasmi.modules.boq.schemas import Changes
from shasmi.modules.library.schemas import Formula

__all__ = ["Line", "LineChange", "LineCreate", "LinePatch", "Worksheet"]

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
