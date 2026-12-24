"""Item rate build-up from worksheet lines (`boq_worksheet_lines`).

Line types: VARIABLE (`THK = 0.15`, readable by later formulas), RESOURCE, COMMENT, SUBTOTAL.
A resource line costs

    quantity = coefficient x (1 + wastage% / 100)
    amount   = quantity x resource rate / per

`per` is the line's own basis (rate per 100 m2 of formwork: per = 100), so lines of one item may
each have their own basis (wireframe decision: no item-level divisor needed). The item rate is
the sum of line amounts divided by the item's `divisor` (schema `boq_nodes.ra_divisor`, default 1,
kept for imports that price a whole worksheet per 100 or per 1000). Exact values; no rounding.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from shasmi.engine.errors import CalcCode, CalcError, guarded
from shasmi.engine.formula import compile_formula, evaluate, solve_variables
from shasmi.engine.rates import ResourceRate, Split

__all__ = ["BuildUp", "LineResult", "LineType", "WorksheetLine", "build_up"]

_ZERO = Decimal(0)
_ONE = Decimal(1)
_HUNDRED = Decimal(100)


class LineType(StrEnum):
    """Worksheet line types (schema CHECK on boq_worksheet_lines.line_type)."""

    RESOURCE = "RESOURCE"
    VARIABLE = "VARIABLE"
    COMMENT = "COMMENT"
    SUBTOTAL = "SUBTOTAL"


@dataclass(frozen=True, slots=True)
class WorksheetLine:
    """One worksheet line."""

    line_id: str
    line_type: LineType
    resource: str | None = None
    formula: str | None = None
    var_name: str | None = None
    wastage_pct: Decimal = _ZERO
    per: Decimal = _ONE


@dataclass(frozen=True, slots=True)
class LineResult:
    """Computed values for one line (`coefficient` and `line_amount` caches)."""

    line_id: str
    coefficient: Decimal
    quantity: Decimal
    amount: Decimal


@dataclass(frozen=True, slots=True)
class BuildUp:
    """An item's exact net unit rate from its worksheet, split by category."""

    rate: Decimal
    split: Split
    lines: tuple[LineResult, ...]


def build_up(
    lines: tuple[WorksheetLine, ...],
    rates: Mapping[str, ResourceRate],
    divisor: Decimal = _ONE,
    subject: str | None = None,
) -> BuildUp:
    """Cost a worksheet. Raises CalcError naming the line on any bad formula or resource."""
    if divisor <= 0:
        raise CalcError(CalcCode.BAD_INPUT, "divisor must be above zero", subject=subject)
    with guarded(subject):
        variables = _variables(lines, subject)
        results: list[LineResult] = []
        split: Split = {}
        running = _ZERO
        for line in lines:
            if line.line_type is LineType.RESOURCE:
                result, res_rate = _resource_line(line, rates, variables)
                factor = result.quantity if line.per == _ONE else result.quantity / line.per
                for cat, value in res_rate.split.items():
                    split[cat] = split.get(cat, _ZERO) + value * factor
                running += result.amount
            elif line.line_type is LineType.SUBTOTAL:
                result = LineResult(line.line_id, _ZERO, _ZERO, running)
                running = _ZERO
            elif line.line_type is LineType.VARIABLE:
                assert line.var_name is not None
                value = variables[line.var_name.upper()]
                result = LineResult(line.line_id, value, value, _ZERO)
            else:
                result = LineResult(line.line_id, _ZERO, _ZERO, _ZERO)
            results.append(result)
        if divisor != _ONE:
            split = {cat: value / divisor for cat, value in split.items()}
        return BuildUp(sum(split.values(), _ZERO), split, tuple(results))


def _variables(lines: tuple[WorksheetLine, ...], subject: str | None) -> dict[str, Decimal]:
    defs = {}
    for line in lines:
        if line.line_type is LineType.VARIABLE:
            if not line.var_name or not line.formula:
                raise CalcError(
                    CalcCode.BAD_INPUT, "a variable line needs a name and a formula", subject=line.line_id
                )
            name = line.var_name.upper()
            if name in defs:
                raise CalcError(CalcCode.BAD_INPUT, f"variable {name} is defined twice", subject=line.line_id)
            defs[name] = compile_formula(line.formula)
    if not defs:
        return {}
    try:
        return solve_variables(defs)
    except CalcError as exc:
        exc.subject = f"{subject}/{exc.subject}" if subject and exc.subject else exc.subject or subject
        raise


def _resource_line(
    line: WorksheetLine,
    rates: Mapping[str, ResourceRate],
    variables: Mapping[str, Decimal],
) -> tuple[LineResult, ResourceRate]:
    if not line.resource or not line.formula:
        raise CalcError(
            CalcCode.BAD_INPUT, "a resource line needs a resource and a formula", subject=line.line_id
        )
    res_rate = rates.get(line.resource)
    if res_rate is None:
        raise CalcError(CalcCode.MISSING_RESOURCE, f"unknown resource {line.resource}", subject=line.line_id)
    if line.per <= 0 or line.wastage_pct < 0:
        raise CalcError(
            CalcCode.BAD_INPUT, "per must be above zero and wastage not negative", subject=line.line_id
        )
    try:
        formula = compile_formula(line.formula)
        coefficient = formula.constant
        if coefficient is None:
            coefficient = evaluate(formula, variables)
    except CalcError as exc:
        exc.subject = line.line_id
        raise
    if coefficient < 0:
        raise CalcError(CalcCode.BAD_INPUT, "coefficients must not be negative", subject=line.line_id)
    quantity = coefficient if not line.wastage_pct else coefficient * (_ONE + line.wastage_pct / _HUNDRED)
    amount = quantity * res_rate.rate
    return LineResult(
        line.line_id, coefficient, quantity, amount if line.per == _ONE else amount / line.per
    ), res_rate
