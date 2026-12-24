"""The project rounding policy: the only place the engine rounds.

Fields match `projects.rounding_*` in schema v0.6. Exact values flow through the engine at
ENGINE_CTX precision; rounding happens only at the policy's quantize points:
unit rates at `rate_dp`, extended amounts at `amount_dp`. With `round_rate_before_amount`
(the default, and the usual BOQ practice: the printed rate times the quantity gives the printed
amount) the amount is qty x rounded rate. Totals are sums of rounded amounts, so a printed bill
always adds up.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from shasmi.core.money import ENGINE_CTX, Kind, NumberError, RoundingMode

__all__ = ["DEFAULT_POLICY", "RoundingPolicy"]


@dataclass(frozen=True, slots=True)
class RoundingPolicy:
    """Decimal places and mode for rates and amounts (one policy per project)."""

    rate_dp: int = 2
    amount_dp: int = 2
    round_rate_before_amount: bool = True
    mode: RoundingMode = RoundingMode.HALF_UP

    def __post_init__(self) -> None:
        """Reject places outside 0..8 for rates and 0..4 for amounts (the database scales)."""
        if not 0 <= self.rate_dp <= Kind.RATE.spec.scale:
            raise NumberError("rate_dp must be 0..8")
        if not 0 <= self.amount_dp <= Kind.AMOUNT.spec.scale:
            raise NumberError("amount_dp must be 0..4")

    def rate(self, value: Decimal) -> Decimal:
        """Round a unit rate to the policy's rate places."""
        return _quantize(value, self.rate_dp, self.mode)

    def amount(self, value: Decimal) -> Decimal:
        """Round an amount to the policy's amount places."""
        return _quantize(value, self.amount_dp, self.mode)

    def extend(self, qty: Decimal, rate: Decimal) -> Decimal:
        """Amount for qty x rate; the rate is rounded first when the policy says so."""
        unit = self.rate(rate) if self.round_rate_before_amount else rate
        return self.amount(qty * unit)

    def cache(self, kind: Kind, value: Decimal) -> Decimal:
        """Round an exact engine value to a database kind's scale for a cache column."""
        return _quantize(value, kind.spec.scale, self.mode)


DEFAULT_POLICY = RoundingPolicy()

_STEPS = tuple(Decimal(1).scaleb(-places) for places in range(11))


def _quantize(value: Decimal, places: int, mode: RoundingMode) -> Decimal:
    # Not core.money.quantize: that one re-validates through D(), which refuses the 40+ decimal
    # places an exact engine division carries (12000 / 560). The mode is always explicit (BK3).
    if not value.is_finite():
        raise NumberError("NaN and infinity are not allowed")
    return value.quantize(_STEPS[places], rounding=mode.value, context=ENGINE_CTX)
