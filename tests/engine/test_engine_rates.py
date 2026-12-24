from decimal import Decimal as D

import pytest
from engine_testkit import recipe, simple

from shasmi.engine import CalcCode, CalcError, Category, FxTable, Resource, resolve_rates

M, L, P = Category.M, Category.L, Category.P
FX = FxTable("AED", {"USD": D("3.6725")})


def test_simple_rates_and_fx() -> None:
    res = {r.code: r for r in [simple("M1", M, "10"), simple("M2", M, "100", currency="USD")]}
    out = resolve_rates(res, FX)
    assert out["M1"].rate == 10
    assert out["M2"].rate == D("367.25")
    assert out["M2"].split == {M: D("367.25")}
    with pytest.raises(CalcError) as info:
        resolve_rates({"X": simple("X", M, "1", currency="EUR")}, FX)
    assert info.value.code is CalcCode.MISSING_FX


def test_recipe_gang_and_leaf_split() -> None:
    # gang-hour: foreman + 4 labourers; concrete m3: cement, pump hire, placing by the gang
    res = {
        r.code: r
        for r in [
            simple("L-FOR", L, "30", "hr"),
            simple("L-LAB", L, "12", "hr"),
            simple("P-PUMP", P, "270", "hr"),
            simple("M-CEM", M, "400", "t"),
            recipe("G-CONC", L, [("L-FOR", "1"), ("L-LAB", "4")]),
            recipe("C-CONC", M, [("M-CEM", "0.35"), ("P-PUMP", "1/20"), ("G-CONC", "1/6")], wastage="5"),
        ]
    }
    out = resolve_rates(res, FX)
    assert out["G-CONC"].rate == 78
    assert out["G-CONC"].level == 1
    c = out["C-CONC"]
    assert c.level == 2
    # cement and pump stay M and P; gang labour stays L (deep review A10)
    assert c.split[M] == D("400") * D("0.35") * D("1.05")
    assert c.split[P] == D(270) / 20 * D("1.05")
    assert c.split[L] == D(78) / 6 * D("1.05")
    assert c.rate == sum(c.split.values())


def test_per_divides_the_recipe() -> None:
    res = {r.code: r for r in [simple("M1", M, "50"), recipe("F100", M, [("M1", "10")], per="100")]}
    assert resolve_rates(res, FX)["F100"].rate == 5


@pytest.mark.parametrize(
    ("resources", "code"),
    [
        ([recipe("A", M, [("B", "1")]), recipe("B", M, [("A", "1")])], CalcCode.CYCLE),
        (
            [recipe("A", M, [("B", "1")]), recipe("B", M, [("C", "1")]), recipe("C", M, [("A", "2")])],
            CalcCode.CYCLE,
        ),
        ([recipe("A", M, [("A", "1")])], CalcCode.CYCLE),
        ([recipe("A", M, [("NOPE", "1")])], CalcCode.MISSING_RESOURCE),
        ([simple("B", M, "1"), recipe("A", M, [("B", "-1")])], CalcCode.BAD_INPUT),
        ([simple("B", M, "1"), recipe("A", M, [("B", "1/0")])], CalcCode.DIVISION_BY_ZERO),
        ([simple("B", M, "-1")], CalcCode.BAD_INPUT),
        ([simple("B", M, "1"), recipe("A", M, [("B", "1")], per="0")], CalcCode.BAD_INPUT),
    ],
)
def test_refused(resources: list[Resource], code: CalcCode) -> None:
    with pytest.raises(CalcError) as info:
        resolve_rates({r.code: r for r in resources}, FX)
    assert info.value.code is code


def test_only_and_known_recompute_a_subset() -> None:
    res = {r.code: r for r in [simple("M1", M, "10"), recipe("A", M, [("M1", "2")]), simple("Z", M, "5")]}
    full = resolve_rates(res, FX)
    res["M1"] = simple("M1", M, "11")
    part = resolve_rates(res, FX, only=["M1", "A"], known=full)
    assert set(part) == {"M1", "A"}
    assert part["A"].rate == 22
