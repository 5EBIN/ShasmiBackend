"""Takeoff geometry: exact quantities from normalised points, the page aspect and the viewport scale."""

from __future__ import annotations

from decimal import Decimal

import pytest

from shasmi.core.money import D
from shasmi.core.problems import ShasmiError
from shasmi.modules.takeoff.geometry import (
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
