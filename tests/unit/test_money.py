from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from shasmi.core.money import ENGINE_CTX, D, Kind, NumberError, RoundingMode, check, quantize


def test_floats_and_bools_refused() -> None:
    with pytest.raises(NumberError):
        D(0.1)  # type: ignore[arg-type]
    with pytest.raises(NumberError):
        D(True)


@pytest.mark.parametrize("bad", ["NaN", "inf", "-Infinity", "", "1e999", "x", "1" * 65])
def test_bad_text_refused(bad: str) -> None:
    with pytest.raises(NumberError):
        D(bad)


def test_amount_bounds() -> None:
    assert check(Kind.AMOUNT, "9999999999999999.9999") == Decimal("9999999999999999.9999")
    with pytest.raises(NumberError):
        check(Kind.AMOUNT, "99999999999999999")
    with pytest.raises(NumberError):
        check(Kind.AMOUNT, "1.00001")


def test_kind_minimums() -> None:
    with pytest.raises(NumberError):
        check(Kind.RATE, "-1")
    with pytest.raises(NumberError):
        check(Kind.FACTOR, "0")
    with pytest.raises(NumberError):
        check(Kind.PCT, "100.0001")
    assert check(Kind.QTY, "-3.5") == Decimal("-3.5")


def test_quantize_modes() -> None:
    assert quantize(Decimal("2.345"), 2) == Decimal("2.35")
    assert quantize(Decimal("2.345"), 2, RoundingMode.HALF_EVEN) == Decimal("2.34")


def test_engine_context_traps() -> None:
    assert ENGINE_CTX.traps[__import__("decimal").DivisionByZero]


@given(st.decimals(min_value=-(10**12), max_value=10**12, places=4, allow_nan=False, allow_infinity=False))
def test_amount_roundtrip(value: Decimal) -> None:
    assert check(Kind.AMOUNT, format(value, "f")) == value


def test_signed_pct() -> None:
    assert check(Kind.SIGNED_PCT, "-12.5") == Decimal("-12.5")
    with pytest.raises(NumberError):
        check(Kind.SIGNED_PCT, "-100")
