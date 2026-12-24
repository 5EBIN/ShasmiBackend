"""Engine errors and the guard that maps Decimal traps to them.

Every engine entry point runs inside `guarded()`: the pinned ENGINE_CTX from `shasmi.core.money`
(prec 50, traps on) and a mapping from Decimal traps to `CalcError`, so a division by zero or an
overflow becomes a 422 problem, never a 500.
"""

from __future__ import annotations

import decimal
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from enum import StrEnum

from shasmi.core.money import ENGINE_CTX, NumberError, engine_context
from shasmi.core.problems import ProblemType, ShasmiError

__all__ = ["CalcCode", "CalcError", "engine_ctx", "guarded"]


class CalcCode(StrEnum):
    """Why a calculation failed. Stable values; the API puts them in the problem's `errors`."""

    FORMULA_SYNTAX = "calc/formula-syntax"
    FORMULA_LIMIT = "calc/formula-limit"
    UNKNOWN_NAME = "calc/unknown-name"
    UNKNOWN_FUNCTION = "calc/unknown-function"
    CYCLE = "calc/cycle"
    DIVISION_BY_ZERO = "calc/division-by-zero"
    OVERFLOW = "calc/overflow"
    INVALID = "calc/invalid"
    MISSING_RESOURCE = "calc/missing-resource"
    MISSING_FX = "calc/missing-exchange-rate"
    BAD_INPUT = "calc/bad-input"


class CalcError(ShasmiError):
    """A calculation failed. `position` is the 0-based character offset in a formula, if any."""

    def __init__(
        self, code: CalcCode, detail: str, *, position: int | None = None, subject: str | None = None
    ) -> None:
        super().__init__(ProblemType.VALIDATION, "Calculation failed", detail)
        self.code = code
        self.position = position
        self.subject = subject  # the line, resource or item the error belongs to


_TRAPS = (decimal.InvalidOperation, decimal.DivisionByZero, decimal.Overflow)


def _inside() -> bool:
    ctx = decimal.getcontext()
    if ctx.prec != ENGINE_CTX.prec or ctx.Emax != ENGINE_CTX.Emax or ctx.Emin != ENGINE_CTX.Emin:
        return False
    traps = ctx.traps
    return bool(traps[_TRAPS[0]] and traps[_TRAPS[1]] and traps[_TRAPS[2]])


def engine_ctx() -> AbstractContextManager[object]:
    """ENGINE_CTX for a block; a no-op when the caller is already inside it (nested entry points)."""
    return nullcontext() if _inside() else engine_context()


@contextmanager
def guarded(subject: str | None = None) -> Iterator[None]:
    """Run a block under ENGINE_CTX and turn Decimal traps into CalcError."""
    try:
        with engine_ctx():
            yield
    except CalcError:
        raise
    except decimal.DivisionByZero as exc:
        raise CalcError(CalcCode.DIVISION_BY_ZERO, "division by zero", subject=subject) from exc
    except decimal.Overflow as exc:
        raise CalcError(CalcCode.OVERFLOW, "number too large", subject=subject) from exc
    except (decimal.InvalidOperation, NumberError) as exc:
        raise CalcError(CalcCode.INVALID, str(exc) or "invalid operation", subject=subject) from exc
