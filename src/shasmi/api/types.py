"""API wire types: strict models and exact numbers as JSON strings.

Money, rates and quantities travel as decimal strings (OpenAPI `type: string, format: decimal`), never
as JSON numbers, so no client can turn them into floats. Out-of-range input is a 422, not a 500.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, PlainSerializer, WithJsonSchema

from shasmi.core.money import Kind, NumberError, check

__all__ = ["Amount", "Coeff", "Factor", "Pct", "Qty", "Rate", "Ratio", "SignedPct", "StrictModel", "Value"]


class StrictModel(BaseModel):
    """Base for every request and response model: unknown fields are rejected, models are frozen."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


def _parse(kind: Kind) -> Any:
    def parse(raw: object) -> Decimal:
        if isinstance(raw, bool) or not isinstance(raw, str | Decimal):
            raise ValueError(f"{kind.value} must be a decimal string")  # numbers on the wire are refused
        try:
            return check(kind, raw)
        except NumberError as exc:
            raise ValueError(str(exc)) from exc

    return parse


def _exact(kind: Kind) -> Any:
    spec = kind.spec
    pattern = r"^-?\d+(\.\d+)?$"
    return Annotated[
        Decimal,
        BeforeValidator(_parse(kind)),
        PlainSerializer(lambda v: format(v, "f"), return_type=str, when_used="always"),
        WithJsonSchema(
            {
                "type": "string",
                "format": "decimal",
                "pattern": pattern,
                "x-precision": spec.precision,
                "x-scale": spec.scale,
                "x-kind": kind.value,
            }
        ),
    ]


Amount = _exact(Kind.AMOUNT)
Rate = _exact(Kind.RATE)
Qty = _exact(Kind.QTY)
Coeff = _exact(Kind.COEFF)
Pct = _exact(Kind.PCT)
Factor = _exact(Kind.FACTOR)
Ratio = _exact(Kind.RATIO)
Value = _exact(Kind.VALUE)
SignedPct = _exact(Kind.SIGNED_PCT)
