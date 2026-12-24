"""Canonical encoding: one byte string per value, whatever the input spelling."""

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st

from shasmi.core.canon import CanonError, canon_decimal, canon_json
from shasmi.core.money import NumberError


@pytest.mark.parametrize(
    ("raw", "out"),
    [
        ("1.50", "1.5"),
        ("1E+2", "100"),
        ("-0", "0"),
        ("-0.000", "0"),
        ("0.0001000", "0.0001"),
        ("-2.665", "-2.665"),
    ],
)
def test_decimal_forms(raw: str, out: str) -> None:
    assert canon_decimal(Decimal(raw)) == out


@given(st.decimals(allow_nan=False, allow_infinity=False, places=6, min_value=-(10**12), max_value=10**12))
def test_equal_decimals_encode_equal(d: Decimal) -> None:
    assert canon_decimal(d) == canon_decimal(Decimal(canon_decimal(d)))
    assert canon_decimal(d * 1) == canon_decimal(d.quantize(Decimal("0.000001")))


def test_refuses_what_has_no_canonical_form() -> None:
    for bad in (1.5, float("nan"), datetime(2026, 1, 1)):  # noqa: DTZ001 - naive on purpose
        with pytest.raises(CanonError):
            canon_json({"x": bad})
    with pytest.raises(NumberError):
        canon_decimal(Decimal("NaN"))
    with pytest.raises(NumberError):
        canon_decimal(Decimal("1E+100000"))


def test_json_is_sorted_compact_and_time_zone_free() -> None:
    dubai = timezone(timedelta(hours=4))
    a = canon_json({"b": Decimal("1.0"), "a": datetime(2026, 1, 1, 4, tzinfo=dubai), "u": UUID(int=1)})
    b = canon_json({"u": UUID(int=1), "a": datetime(2026, 1, 1, tzinfo=UTC), "b": Decimal("1")})
    assert a == b
    assert a == b'{"a":"2026-01-01T00:00:00.000000Z","b":"1","u":"00000000-0000-0000-0000-000000000001"}'
