"""Exact, iterative evaluation of parsed formulas, and variable solving with cycle detection."""

from __future__ import annotations

import decimal
from collections import deque
from collections.abc import Mapping
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal

from shasmi.engine.errors import CalcCode, CalcError, guarded
from shasmi.engine.formula.parser import LIMITS, Formula, Op, Step

__all__ = ["evaluate", "solve_variables"]

_HUNDRED = Decimal(100)
_ONE = Decimal(1)
_MAX = Decimal(10) ** LIMITS.max_magnitude


def evaluate(formula: Formula, env: Mapping[str, Decimal] | None = None) -> Decimal:
    """Evaluate under ENGINE_CTX. Names are looked up in `env` (upper-case keys)."""
    constant = formula.constant
    if constant is not None:
        return constant
    scope = env or {}
    stack: list[Decimal] = []
    with guarded():
        for step in formula.program:
            try:
                stack.append(_apply(step, stack, scope))
            except CalcError:
                raise
            except decimal.DivisionByZero as exc:
                raise CalcError(CalcCode.DIVISION_BY_ZERO, "division by zero", position=step.pos) from exc
            except (decimal.Overflow, decimal.InvalidOperation) as exc:
                raise CalcError(CalcCode.OVERFLOW, "number out of range", position=step.pos) from exc
            if not stack[-1].is_finite() or abs(stack[-1]) >= _MAX:
                raise CalcError(CalcCode.OVERFLOW, "number out of range", position=step.pos)
    assert len(stack) == 1
    return stack[0]


_BINOPS = {
    Op.ADD: Decimal.__add__,
    Op.SUB: Decimal.__sub__,
    Op.MUL: Decimal.__mul__,
    Op.DIV: Decimal.__truediv__,
}


def _apply(step: Step, stack: list[Decimal], env: Mapping[str, Decimal]) -> Decimal:
    op = step.op
    if op is Op.NUM or op is Op.VAR:
        return _load(step, env)
    if op is Op.NEG:
        return -stack.pop()
    if op is Op.PCT:
        return stack.pop() / _HUNDRED
    if op is Op.CALL:
        args = stack[-step.argc :]
        del stack[-step.argc :]
        return _call(step, args)
    right = stack.pop()
    left = stack.pop()
    binop = _BINOPS.get(op)
    if binop is not None:
        return binop(left, right)
    # POW: integer exponent only, bounded
    if right != right.to_integral_value() or abs(right) > LIMITS.max_exponent:
        raise CalcError(
            CalcCode.FORMULA_LIMIT,
            f"exponent must be a whole number from -{LIMITS.max_exponent} to {LIMITS.max_exponent}",
            position=step.pos,
        )
    if left == 0 and right < 0:
        raise CalcError(CalcCode.DIVISION_BY_ZERO, "division by zero", position=step.pos)
    return left ** int(right)


def _load(step: Step, env: Mapping[str, Decimal]) -> Decimal:
    if isinstance(step.value, Decimal):
        return step.value
    assert isinstance(step.value, str)
    try:
        return env[step.value]
    except KeyError:
        raise CalcError(CalcCode.UNKNOWN_NAME, f"unknown name {step.value}", position=step.pos) from None


def _call(step: Step, args: list[Decimal]) -> Decimal:
    name = step.value
    if name == "MIN":
        return min(args)
    if name == "MAX":
        return max(args)
    if name == "ABS":
        return abs(args[0])
    if name == "CEIL":
        return args[0].to_integral_value(rounding=ROUND_CEILING)
    if name == "FLOOR":
        return args[0].to_integral_value(rounding=ROUND_FLOOR)
    # ROUND(x[, places]): half away from zero, like Excel's ROUND
    places = args[1] if len(args) == 2 else Decimal(0)
    if places != places.to_integral_value() or not 0 <= places <= 10:
        raise CalcError(
            CalcCode.FORMULA_LIMIT, "ROUND places must be a whole number 0..10", position=step.pos
        )
    return args[0].quantize(_ONE.scaleb(-int(places)), rounding=ROUND_HALF_UP)


def solve_variables(
    definitions: Mapping[str, Formula], given: Mapping[str, Decimal] | None = None
) -> dict[str, Decimal]:
    """Evaluate named formulas that may read each other (and `given` values).

    Order is an iterative topological sort (Kahn); a cycle raises CalcError naming its members.
    """
    known: dict[str, Decimal] = dict(given or {})
    pending: dict[str, set[str]] = {}
    readers: dict[str, list[str]] = {}
    for name, formula in definitions.items():
        needs = {dep for dep in formula.names if dep in definitions and dep not in known}
        pending[name] = needs
        for dep in needs:
            readers.setdefault(dep, []).append(name)
    ready = deque(name for name, needs in pending.items() if not needs)
    while ready:
        name = ready.popleft()
        try:
            known[name] = evaluate(definitions[name], known)
        except CalcError as exc:
            exc.subject = exc.subject or name
            raise
        for reader in readers.get(name, ()):
            needs = pending[reader]
            needs.discard(name)
            if not needs:
                ready.append(reader)
    stuck = sorted(name for name, needs in pending.items() if needs)
    if stuck:
        raise CalcError(CalcCode.CYCLE, "variables depend on each other: " + ", ".join(stuck))
    return {name: known[name] for name in definitions}
