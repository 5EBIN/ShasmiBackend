"""Bid leveling arithmetic (Sprint 3 T2): normalising, plugs kept apart, missing rows, alternates outside the
total, qualifications, and the modified z-score outlier rule."""

from __future__ import annotations

from decimal import Decimal as D

from shasmi.engine import RoundingPolicy
from shasmi.modules.procurement.leveling import Bid, Line, Row, factor_of, level

POLICY = RoundingPolicy()
ROWS = [Row("exc", D(100), D(20)), Row("conc", D(50), D(300)), Row("alt", None, None, alternate=True)]


def test_factor_applies_currency_then_discount() -> None:
    assert factor_of(D("3.6725"), D(5)) == D("3.488875")
    assert factor_of(D(1), None) == D(1)
    assert factor_of(None, D(5)) is None


def test_totals_plugs_and_missing_stay_apart() -> None:
    a = Bid(
        "a",
        D(1),
        D(1),
        {
            "exc": Line("INCLUDED", D(18)),
            "conc": Line("INCLUDED", D(310)),
            "alt": Line("ALTERNATE", lump_sum=D(5000)),
        },
    )
    b = Bid(
        "b",
        factor_of(D("3.6725"), D(5)),
        D("3.6725"),
        {"exc": Line("EXCLUDED", plug_source="OWN_RATE"), "conc": Line("NOT_STATED", D(80))},
        impacts=(D(100),),
    )
    c = Bid("c", D(1), D(1), {"exc": Line("NOT_STATED", D(25)), "conc": Line("NOT_STATED")})
    r = level(ROWS, [a, b, c], POLICY)
    assert r.totals == {"a": D("17300.00"), "b": D("13955.50"), "c": D("2500.00")}
    assert r.plug_totals == {"a": D("0.00"), "b": D("2000.00"), "c": D("0.00")}
    assert r.missing == {"a": 0, "b": 0, "c": 1}
    assert r.qualification_totals["b"] == D("367.25")
    b_exc = r.cells["exc"][1]
    assert (b_exc.plugged, b_exc.flags, b_exc.amount) == (True, ["EXCLUDED"], D("2000.00"))
    assert r.cells["conc"][2].flags == ["MISSING"]
    assert r.cells["alt"][0].amount == D("5000.00")  # priced, but outside every total


def test_other_bidder_plug_uses_their_normalised_rate() -> None:
    a = Bid("a", D(2), D(2), {"exc": Line("INCLUDED", D(10))})
    b = Bid("b", D(1), D(1), {"exc": Line("NOT_STATED", plug_source="OTHER_BIDDER", plug_quote="a")})
    r = level([ROWS[0]], [a, b], POLICY)
    assert (r.cells["exc"][1].rate, r.plug_totals["b"], r.totals["b"]) == (
        D("20.00"),
        D("2000.00"),
        D("0.00"),
    )


def test_included_without_price_is_covered_and_unconvertible_bid_is_missing() -> None:
    a = Bid("a", D(1), D(1), {"exc": Line("INCLUDED")})
    b = Bid("b", None, None, {"exc": Line("INCLUDED", D(5))})
    r = level([ROWS[0]], [a, b], POLICY)
    assert (r.totals, r.missing) == ({"a": D("0.00")}, {"a": 0, "b": 1})
    assert r.cells["exc"][1].flags == ["MISSING"]


def test_outlier_by_modified_z_score() -> None:
    rates = ["100", "102", "98", "101", "400"]
    bids = [Bid(str(i), D(1), D(1), {"exc": Line("INCLUDED", D(x))}) for i, x in enumerate(rates)]
    r = level([ROWS[0]], bids, POLICY)
    assert [c.flags for c in r.cells["exc"]] == [[], [], [], [], ["OUTLIER"]]
