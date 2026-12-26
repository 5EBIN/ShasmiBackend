"""Quantities from measurement geometry, in exact decimals.

Points are normalised to the sheet (0 to 1 on each axis). A viewport's scale is drawing units per page
width, so a y distance is first multiplied by the page's height/width (its aspect). Square roots and
products run in the engine's decimal context; the result is stored at the quantity column's 6 places.

COUNT is the number of points. LINEAR and POLYLENGTH add the segments; PERIMETER closes the ring.
AREA is the shoelace area less its cutouts; VOLUME is that area times depth. WALL_AREA is the run
length times height less its cutouts (openings drawn in the same viewport).
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from shasmi.core.money import D, Kind, engine_context, quantize
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.engine.rounding import DEFAULT_POLICY

__all__ = [
    "QTY_PLACES",
    "Calibration",
    "Measured",
    "Scale",
    "Shape",
    "measure",
    "scale_from_calibration",
    "scale_from_ratio",
]

QTY_PLACES = 6
Pt = tuple[Decimal, Decimal]
_LENGTHS = {"LINEAR", "POLYLENGTH", "PERIMETER"}
# Paper is in PDF points (1/72 inch); a 1:N drawing's real width is paper width x N in the viewport unit.
_PER_POINT = {
    "m": D("0.0254") / 72,
    "mm": D("25.4") / 72,
    "cm": D("2.54") / 72,
    "ft": D(1) / 864,
    "in": D(1) / 72,
}


@dataclass(frozen=True, slots=True)
class Measured:
    """A computed quantity and its unit (None when the viewport has no scale yet)."""

    qty: Decimal | None
    unit: str | None


@dataclass(frozen=True, slots=True)
class Shape:
    """What was drawn: the geometry kind, its points, cutouts, and depth or height where they apply."""

    geometry: str
    points: Sequence[Pt]
    cutouts: Sequence[Sequence[Pt]] = ()
    depth: Decimal | None = None
    height: Decimal | None = None


@dataclass(frozen=True, slots=True)
class Scale:
    """The viewport's scale (units per page width, None until calibrated), its unit and the page aspect."""

    scale: Decimal | None
    unit: str | None
    aspect: Decimal


@dataclass(frozen=True, slots=True)
class Calibration:
    """Two points a known distance apart, in the viewport's unit."""

    a: Pt
    b: Pt
    length: Decimal


def _bad(msg: str) -> ShasmiError:
    return ShasmiError(ProblemType.VALIDATION, msg)


def _dist(p: Pt, q: Pt, aspect: Decimal) -> Decimal:
    dx, dy = q[0] - p[0], (q[1] - p[1]) * aspect
    return (dx * dx + dy * dy).sqrt()


def _run(points: Sequence[Pt], aspect: Decimal, closed: bool) -> Decimal:
    ring = [*points, points[0]] if closed else list(points)
    return sum((_dist(a, b, aspect) for a, b in itertools.pairwise(ring)), D(0))


def _area(points: Sequence[Pt], aspect: Decimal) -> Decimal:
    if len(points) < 3:
        raise _bad("An area needs at least three points")
    ring = [*points, points[0]]
    twice = sum((a[0] * b[1] - b[0] * a[1] for a, b in itertools.pairwise(ring)), D(0))
    return abs(twice) / 2 * aspect


def scale_from_calibration(cal: Calibration, aspect: Decimal) -> Decimal:
    """Drawing units per page width from two points a known length apart."""
    with engine_context():
        d = _dist(cal.a, cal.b, aspect)
        if d == 0 or cal.length <= 0:
            raise _bad("Calibrate with two different points and a length above zero")
        # Not core.money.quantize: a quotient of click positions carries the engine's 50 digits, which
        # D() refuses; the engine's own cache rounding takes it in one HALF_UP step (d_factor, 8 places).
        return DEFAULT_POLICY.cache(Kind.FACTOR, cal.length / d)


def scale_from_ratio(ratio: Decimal, unit: str, page_width_pt: Decimal) -> Decimal:
    """Drawing units per page width for a 1:ratio drawing printed at its true paper size."""
    per = _PER_POINT.get(unit)
    if per is None:
        raise _bad("A drawing ratio needs a unit of m, cm, mm, ft or in")
    with engine_context():
        return quantize(page_width_pt * per * ratio, 8)


def _unit(geometry: str, unit: str | None) -> str | None:
    if geometry == "COUNT":
        return "nr"
    if unit is None:
        return None
    suffix = "3" if geometry == "VOLUME" else "2" if geometry in {"AREA", "WALL_AREA"} else ""
    return f"{unit}{suffix}"[:10]


def measure(shape: Shape, sc: Scale) -> Measured:
    """The measurement's quantity in the viewport's unit (length, its square or cube; nr for counts)."""
    geometry, points, cutouts, depth, height = (
        shape.geometry,
        shape.points,
        shape.cutouts,
        shape.depth,
        shape.height,
    )
    scale, unit, aspect = sc.scale, sc.unit, sc.aspect
    if geometry == "COUNT":
        return Measured(D(len(points)), "nr")
    need = 2 if geometry in {"LINEAR", "POLYLENGTH", "WALL_AREA"} else 3
    if len(points) < need:
        raise _bad(f"A {geometry.lower().replace('_', ' ')} needs at least {need} points")
    if geometry == "VOLUME" and depth is None:
        raise _bad("A volume needs a depth")
    if geometry == "WALL_AREA" and height is None:
        raise _bad("A wall area needs a height")
    if cutouts and geometry not in {"AREA", "VOLUME", "WALL_AREA"}:
        raise _bad("Only areas, volumes and wall areas take cutouts")
    if scale is None:
        return Measured(None, _unit(geometry, unit))
    with engine_context():
        holes = sum((_area(c, aspect) for c in cutouts), D(0))
        if geometry in _LENGTHS:
            raw = _run(points, aspect, geometry == "PERIMETER") * scale
        elif geometry == "WALL_AREA":
            assert height is not None
            raw = _run(points, aspect, False) * scale * height - holes * scale * scale
        else:
            raw = (_area(points, aspect) - holes) * scale * scale
            if geometry == "VOLUME":
                assert depth is not None
                raw *= depth
        if raw < 0:
            raise _bad("The cutouts are larger than the area")
        return Measured(DEFAULT_POLICY.cache(Kind.QTY, raw), _unit(geometry, unit))  # d_qty: QTY_PLACES
