"""Takeoff geometry: exact quantities from normalised points, the page aspect and the viewport scale."""

from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from shasmi.core.money import D, Kind
from shasmi.core.problems import ShasmiError
from shasmi.modules.takeoff.geometry import (
    QTY_PLACES,
    Calibration,
    Scale,
    Shape,
    measure,
    scale_from_calibration,
    scale_from_ratio,
)

SQ = [(D("0"), D("0")), (D("0.5"), D("0")), (D("0.5"), D("1")), (D("0"), D("1"))]
HALF = D("0.5")


def _q(
    shape: Shape, scale: str | None = "20", unit: str = "m", aspect: Decimal = HALF
) -> tuple[Decimal | None, str | None]:
    got = measure(shape, Scale(None if scale is None else D(scale), unit, aspect))
    return got.qty, got.unit


def test_lengths_areas_volumes_and_walls() -> None:
    # 0.5 of the width is 10 m; the full height is 1 x 0.5 x 20 = 10 m
    assert _q(Shape("LINEAR", SQ[:2])) == (D("10.000000"), "m")
    assert _q(Shape("POLYLENGTH", SQ[:3])) == (D("20.000000"), "m")
    assert _q(Shape("PERIMETER", SQ)) == (D("40.000000"), "m")
    hole = [(D("0"), D("0")), (D("0.25"), D("0")), (D("0.25"), D("0.5")), (D("0"), D("0.5"))]
    assert _q(Shape("AREA", SQ, [hole])) == (D("75.000000"), "m2")
    assert _q(Shape("VOLUME", SQ, depth=D("0.15"))) == (D("15.000000"), "m3")
    assert _q(Shape("WALL_AREA", SQ[:2], [hole], height=D("3"))) == (D("5.000000"), "m2")
    assert _q(Shape("COUNT", SQ), scale=None) == (D(4), "nr")
    assert _q(Shape("AREA", SQ), scale=None) == (None, "m2")  # not calibrated yet


def test_diagonal_uses_the_aspect() -> None:
    diag = [(D("0"), D("0")), (D("0.3"), D("0.8"))]  # 6 m across, 0.8 x 0.5 x 20 = 8 m down
    assert _q(Shape("LINEAR", diag)) == (D("10.000000"), "m")


def test_bad_shapes_are_refused() -> None:
    for shape in (
        Shape("AREA", SQ[:2]),
        Shape("VOLUME", SQ),
        Shape("WALL_AREA", SQ[:2]),
        Shape("LINEAR", SQ[:2], [SQ]),
        Shape("AREA", SQ[:3], [SQ]),
    ):
        with pytest.raises(ShasmiError):
            _q(shape)


def test_scales_from_calibration_and_ratio() -> None:
    cal = Calibration((D("0.1"), D("0.2")), (D("0.1"), D("0.6")), D("4"))  # 0.4 x 0.5 of the width
    assert scale_from_calibration(cal, HALF) == D("20.00000000")
    assert scale_from_ratio(D("100"), "m", D("1190.551")) == D("41.99999361")  # A3 landscape at 1:100
    with pytest.raises(ShasmiError):
        scale_from_ratio(D("100"), "yd", D("1000"))
    with pytest.raises(ShasmiError):
        scale_from_calibration(Calibration(cal.a, cal.a, D("1")), HALF)


# Points as the viewer sends them: a click divided by the page size, so up to 17 significant digits that
# rarely divide evenly. Square roots and quotients of such points run past the engine's 50 digits.
_CLICK = st.decimals(min_value=D("0"), max_value=D("1"), places=17, allow_nan=False, allow_infinity=False)
_PT = st.tuples(_CLICK, _CLICK)


@settings(max_examples=200, deadline=None)
@given(
    a=_PT, b=_PT, length=st.sampled_from(["10", "7.25", "3"]), aspect=st.sampled_from(["0.7075", "0.5", "1"])
)
def test_screen_clicks_calibrate_and_measure(
    a: tuple[Decimal, Decimal], b: tuple[Decimal, Decimal], length: str, aspect: str
) -> None:
    assume(a != b)
    scale = scale_from_calibration(Calibration(a, b, D(length)), D(aspect))
    assert scale > 0 and scale.as_tuple().exponent == -8
    got = measure(Shape("LINEAR", [a, b]), Scale(scale, "m", D(aspect))).qty
    assert got is not None and got.as_tuple().exponent == -6
    # The calibrated pair measures back to its known length, within the scale's 8 decimal places.
    assert abs(got - D(length)) <= D("0.0001") * max(D(1), D(length))


def test_rounding_of_long_quotients_is_one_step_half_up() -> None:
    assert QTY_PLACES == Kind.QTY.spec.scale  # quantities round to the d_qty column's scale
    a, b = (
        (D("0.08403361344537815"), D("0.1187648456057007")),
        (D("0.9159663865546218"), D("0.1187648456057007")),
    )
    assert scale_from_calibration(Calibration(a, b, D("10")), D("0.7075")) == D("12.02020202")
    got = measure(Shape("LINEAR", [a, (D("0.5"), D("0.3"))]), Scale(D("12.02020202"), "m", D("0.7075"))).qty
    assert got is not None and got.as_tuple().exponent == -6
