"""Exact numbers for money, rates and quantities.

One kind per database domain (schema v0.6): the same precision, scale and bounds are enforced in
Python, in the API types and in Postgres. Floats are never accepted.
"""

from __future__ import annotations

import decimal
from contextlib import AbstractContextManager
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal
from enum import StrEnum

__all__ = ["ENGINE_CTX", "D", "Kind", "NumberError", "RoundingMode", "check", "engine_context", "quantize"]

# One pinned context for every engine entry point: high precision, traps on, bounded exponent.
ENGINE_CTX = decimal.Context(
    prec=50,
    rounding=ROUND_HALF_UP,
    Emax=40,
    Emin=-40,
    traps=[decimal.InvalidOperation, decimal.DivisionByZero, decimal.Overflow],
)


def engine_context() -> AbstractContextManager[decimal.Context]:
    """Return a context manager that runs a block under ENGINE_CTX."""
    return decimal.localcontext(ENGINE_CTX)


class NumberError(ValueError):
    """A value is not a valid exact number for its kind."""


class RoundingMode(StrEnum):
    """Rounding modes a project's rounding policy may name."""

    HALF_UP = ROUND_HALF_UP
    HALF_EVEN = ROUND_HALF_EVEN


@dataclass(frozen=True, slots=True)
class _Spec:
    precision: int
    scale: int
    min_value: Decimal | None
    max_value: Decimal | None
    min_exclusive: bool = False


class Kind(StrEnum):
    """Number kinds, each matching one database domain."""

    AMOUNT = "d_amount"  # money, signed
    RATE = "d_rate"  # unit rates, >= 0
    QTY = "d_qty"  # quantities, signed (omissions)
    COEFF = "d_coeff"  # rate-analysis coefficients, >= 0
    PCT = "d_pct"  # 0..100
    FACTOR = "d_factor"  # > 0
    RATIO = "d_ratio"  # 0..1
    VALUE = "d_value"  # markup rule value, signed
    SIGNED_PCT = "d_signed_pct"  # PC/daywork addition, may be negative, above -100

    @property
    def spec(self) -> _Spec:
        """Precision, scale and bounds of this kind."""
        return _SPECS[self]


_Z, _ONE, _HUNDRED = Decimal(0), Decimal(1), Decimal(100)
_SPECS: dict[Kind, _Spec] = {
    Kind.AMOUNT: _Spec(20, 4, None, None),
    Kind.RATE: _Spec(20, 8, _Z, None),
    Kind.QTY: _Spec(20, 6, None, None),
    Kind.COEFF: _Spec(24, 10, _Z, None),
    Kind.PCT: _Spec(9, 4, _Z, _HUNDRED),
    Kind.FACTOR: _Spec(14, 8, _Z, None, min_exclusive=True),
    Kind.RATIO: _Spec(10, 8, _Z, _ONE),
    Kind.VALUE: _Spec(20, 8, None, None),
    Kind.SIGNED_PCT: _Spec(9, 4, Decimal(-100), None, min_exclusive=True),
}

_MAX_TEXT = 64  # longer input is rejected before parsing


def D(value: str | int | Decimal) -> Decimal:
    """Convert text, an int or a Decimal to a finite Decimal. Floats and bools are refused."""
    if isinstance(value, bool) or isinstance(value, float):
        raise NumberError("floats and booleans are not exact numbers; pass a string")
    if isinstance(value, str):
        text = value.strip()
        if not text or len(text) > _MAX_TEXT:
            raise NumberError("number text is empty or too long")
        try:
            result = Decimal(text)
        except decimal.InvalidOperation as exc:
            raise NumberError(f"not a number: {text!r}") from exc
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, Decimal):
        result = value
    else:
        raise NumberError(f"unsupported type {type(value).__name__}")
    if not result.is_finite():
        raise NumberError("NaN and infinity are not allowed")
    exponent = result.as_tuple().exponent
    if not isinstance(exponent, int) or abs(exponent) > 40:
        raise NumberError("exponent out of range")
    return result


def check(kind: Kind, value: str | int | Decimal) -> Decimal:
    """Return the value as a Decimal if it fits the kind's precision, scale and bounds."""
    number = D(value)
    spec = kind.spec
    sign, digits, exponent = number.as_tuple()
    assert isinstance(exponent, int)
    scale = max(0, -exponent)
    if scale > spec.scale:
        raise NumberError(f"{kind.value}: more than {spec.scale} decimal places")
    integer_digits = max(0, len(digits) + exponent) if number != 0 else 0
    if integer_digits > spec.precision - spec.scale:
        raise NumberError(f"{kind.value}: more than {spec.precision - spec.scale} digits before the point")
    if spec.min_value is not None:
        below = number <= spec.min_value if spec.min_exclusive else number < spec.min_value
        if below:
            raise NumberError(f"{kind.value}: below the minimum")
    if spec.max_value is not None and number > spec.max_value:
        raise NumberError(f"{kind.value}: above the maximum")
    del sign
    return number


def quantize(value: Decimal, places: int, mode: RoundingMode = RoundingMode.HALF_UP) -> Decimal:
    """Round to a number of decimal places with an explicit mode, inside ENGINE_CTX."""
    if not 0 <= places <= 10:
        raise NumberError("decimal places must be 0..10")
    with engine_context():
        return D(value).quantize(Decimal(1).scaleb(-places), rounding=mode.value)
