from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from shasmi.core.money import Kind, NumberError, RoundingMode
from shasmi.engine.rounding import DEFAULT_POLICY, RoundingPolicy


def test_golden_half_up_and_half_even() -> None:
    # backend audit E2: 2.665 at 2 dp
    assert DEFAULT_POLICY.amount(Decimal("2.665")) == Decimal("2.67")
    assert DEFAULT_POLICY.amount(Decimal("-2.665")) == Decimal("-2.67")
    even = RoundingPolicy(mode=RoundingMode.HALF_EVEN)
    assert even.amount(Decimal("2.665")) == Decimal("2.66")
    assert even.amount(Decimal("-2.665")) == Decimal("-2.66")


def test_extend_rounds_the_rate_first_by_default() -> None:
    # 12,000 over 560 m2 = 21.428571..., printed 21.43, amount 12,000.80 (review pass 4)
    rate = Decimal(12000) / Decimal(560)
    assert DEFAULT_POLICY.extend(Decimal(560), rate) == Decimal("12000.80")
    exact = RoundingPolicy(round_rate_before_amount=False)
    assert exact.extend(Decimal(560), rate) == Decimal("12000.00")


def test_bad_places_refused() -> None:
    with pytest.raises(NumberError):
        RoundingPolicy(rate_dp=9)
    with pytest.raises(NumberError):
        RoundingPolicy(amount_dp=5)


def test_cache_fits_the_kind() -> None:
    assert DEFAULT_POLICY.cache(Kind.COEFF, Decimal(1) / Decimal(3)) == Decimal("0.3333333333")


@given(
    st.decimals(min_value=-(10**6), max_value=10**6, places=3),
    st.decimals(min_value=0, max_value=10**5, places=6),
)
def test_printed_rate_times_qty_is_printed_amount(qty: Decimal, rate: Decimal) -> None:
    amount = DEFAULT_POLICY.extend(qty, rate)
    assert amount == DEFAULT_POLICY.amount(qty * DEFAULT_POLICY.rate(rate))
    assert amount.as_tuple().exponent == -2
