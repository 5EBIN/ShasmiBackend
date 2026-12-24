from decimal import Decimal as D

import pytest
from engine_testkit import estimate, recipe, simple, tree, worksheet_item, ws

from shasmi.engine import (
    CalcCode,
    CalcError,
    Category,
    Flag,
    Item,
    LineType,
    MarkupKind,
    MarkupRule,
    MarkupSchedule,
    Node,
    NodeType,
    OverrideBasis,
    PricingMode,
    SumKind,
    Workbook,
    WorksheetLine,
)

M, L, P, S = Category.M, Category.L, Category.P, Category.S
RES = [
    simple("L1", L, "12", "hr"),
    simple("P1", P, "270", "hr"),
    simple("M1", M, "100", "m3"),
    recipe("C1", M, [("M1", "1.05"), ("L1", "0.5")]),
]
NODES = tree(("B1", ["B1-1", "B1-2"]), ("B2", []))


def pct(
    rule_id: str,
    label: str,
    value: str,
    scope: str | None = None,
    cat: Category | None = None,
    order: int = 0,
    compound: bool = False,
) -> MarkupRule:
    return MarkupRule(rule_id, label, MarkupKind.PERCENT, D(value), scope, cat, order, compound)


def book(items: list[Item], markups: MarkupSchedule | None = None) -> Workbook:
    return Workbook(estimate(NODES, items, RES, markups))


def test_worksheet_item_rates_and_rounding() -> None:
    # 1.1.1 excavation: 0.35 hr labour + 0.08*1.1 hr excavator
    item = worksheet_item("i1", "B1-1", "1250", ("L1", "0.35"), ("P1", "0.08*1.1"))
    wb = book([item])
    r = wb.items["i1"]
    assert r.net_rate == D("27.96") and r.gross_rate == D("27.96")
    assert r.net_amount == D("34950.00")
    assert r.split == {L: D("4.20"), P: D("23.760")}
    assert [x.amount for x in r.lines] == [D("4.20"), D("23.760")]
    assert wb.totals["B1-1"].net == wb.totals["B1"].net == wb.tender.net == D("34950.00")


def test_variables_per_line_basis_subtotals_and_divisor() -> None:
    lines = (
        WorksheetLine("v", LineType.VARIABLE, var_name="thk", formula="0.15"),
        WorksheetLine("a", LineType.RESOURCE, "M1", "1.05*THK", wastage_pct=D("5")),
        WorksheetLine("s", LineType.SUBTOTAL),
        WorksheetLine("b", LineType.RESOURCE, "L1", "25", per=D("100")),  # 25 hr per 100 m2
        WorksheetLine("c", LineType.COMMENT),
    )
    item = Item("i1", "B1-1", D("10"), PricingMode.WORKSHEET, lines=lines)
    r = book([item]).items["i1"]
    a = D("1.05") * D("0.15") * D("1.05") * 100
    assert [x.amount for x in r.lines] == [0, a, a, D(3), 0]
    item2 = Item("i2", "B1-1", D("10"), PricingMode.WORKSHEET, lines=lines, divisor=D("100"))
    assert book([item2]).items["i2"].net_rate == ((a + 3) / 100).quantize(D("0.01"))


def test_worksheet_errors_name_the_line() -> None:
    bad = Item("i1", "B1-1", D(1), PricingMode.WORKSHEET, lines=ws(("L1", "2*")))
    with pytest.raises(CalcError) as info:
        book([bad])
    assert info.value.code is CalcCode.FORMULA_SYNTAX and info.value.subject == "l0"
    missing = Item("i1", "B1-1", D(1), PricingMode.WORKSHEET, lines=ws(("NOPE", "1")))
    with pytest.raises(CalcError) as info:
        book([missing])
    assert info.value.code is CalcCode.MISSING_RESOURCE


def test_lump_sum_rate_stands_and_variance_shows() -> None:
    # 12,000 over 560 m2: printed 21.43, amount 12,000.80, the exact 12,000 stays on the cost side
    item = Item("i1", "B1-1", D(560), PricingMode.PLUG, lump_sum=D(12000))
    r = book([item]).items["i1"]
    assert r.net_rate == D("21.43") and r.net_amount == D("12000.80")
    assert r.lump_sum_variance == D("0.80")
    assert Flag.LUMP_SUM in r.flags


def test_modes() -> None:
    items = [
        Item("plug", "B1-1", D(10), PricingMode.PLUG, plug_rate=D("5.555")),
        Item("split", "B1-1", D(2), PricingMode.SPLIT_PLUG, split_plug={M: D(3), L: D(1)}),
        Item("rate_only", "B1-1", D(1), PricingMode.RATE_ONLY, plug_rate=D(99)),
        Item("incl", "B1-1", D(5), PricingMode.INCLUDED),
        Item("unpriced", "B1-1", D(5)),
        Item("omitted", "B1-1", D(5), PricingMode.PLUG, plug_rate=D(7), omitted=True),
        Item("noqty", "B1-1", None, PricingMode.PLUG, plug_rate=D(7)),
        Item("neg", "B1-1", D(-3), PricingMode.PLUG, plug_rate=D(7)),  # omission in a variation
    ]
    wb = book(items)
    got = {k: (v.net_rate, v.net_amount) for k, v in wb.items.items()}
    assert got["plug"] == (D("5.56"), D("55.60"))
    assert got["split"] == (D("4.00"), D("8.00"))
    assert got["rate_only"] == (D("99.00"), D(0))
    assert got["incl"] == (D("0.00"), D("0.00"))
    assert got["omitted"] == (D("7.00"), D(0))
    assert got["noqty"] == (D("7.00"), D(0))
    assert got["neg"] == (D("7.00"), D("-21.00"))
    assert wb.items["split"].split == {M: 3, L: 1}
    assert wb.items["plug"].split == {S: D("5.555")}
    assert Flag.UNPRICED in wb.items["unpriced"].flags and Flag.INCLUDED in wb.items["incl"].flags
    assert wb.tender.unpriced == 1
    assert wb.tender.net == D("55.60") + 8 - 21


def test_typed_rate_keeps_the_build_up() -> None:
    base = worksheet_item("i1", "B1-1", "10", ("L1", "1"), ("M1", "1"))  # 112
    net = Item(**{**_fields(base), "rate_override": D(140), "rate_override_basis": OverrideBasis.NET})
    sched = MarkupSchedule((pct("p", "Profit", "10"),))
    r = book([net], sched).items["i1"]
    assert r.net_rate == 140 and r.gross_rate == D(154) and r.buildup_rate == 112
    assert len(r.lines) == 2  # the worksheet is still there
    assert r.split == {L: D(140) * 12 / 112, M: D(140) * 100 / 112}
    gross = Item(
        **{**_fields(base), "rate_override": D("150.00"), "rate_override_basis": OverrideBasis.GROSS}
    )
    r2 = book([gross], sched).items["i1"]
    assert r2.net_rate == 112 and r2.gross_rate == 150 and r2.gross_amount == 1500


def _fields(item: Item) -> dict[str, object]:
    return {f: getattr(item, f) for f in item.__dataclass_fields__}


def test_typed_rate_needs_both_fields() -> None:
    with pytest.raises(CalcError):
        book([Item("i1", "B1-1", D(1), PricingMode.PLUG, plug_rate=D(1), rate_override=D(2))])


def test_provisional_and_prime_cost_sums() -> None:
    sched = MarkupSchedule((pct("p", "Profit", "10"),))
    items = [
        Item("ps", "B2", None, PricingMode.PROVISIONAL, sum_kind=SumKind.PS, sum_amount=D(50000)),
        Item(
            "pc",
            "B2",
            None,
            PricingMode.PROVISIONAL,
            sum_kind=SumKind.PC,
            sum_amount=D(20000),
            addition_pct=D(5),
        ),
        Item(
            "dw",
            "B2",
            None,
            PricingMode.PROVISIONAL,
            sum_kind=SumKind.DAYWORK,
            sum_amount=D(1000),
            addition_pct=D(-2),
        ),
    ]
    wb = book(items, sched)
    assert (wb.items["ps"].net_amount, wb.items["ps"].gross_amount) == (50000, 50000)  # no markup on a PS
    assert wb.items["pc"].gross_amount == 21000
    assert wb.items["dw"].gross_amount == 980
    assert wb.totals["B2"].gross == 71_980
    with pytest.raises(CalcError):
        book(
            [
                Item(
                    "x",
                    "B2",
                    None,
                    PricingMode.PROVISIONAL,
                    sum_kind=SumKind.PS,
                    sum_amount=D(1),
                    addition_pct=D(1),
                )
            ]
        )
    with pytest.raises(CalcError):
        book([Item("x", "B2", None, PricingMode.PROVISIONAL)])


def test_markup_flat_compound_and_overrides() -> None:
    item = Item("i1", "B1-1", D(1), PricingMode.SPLIT_PLUG, split_plug={M: D(100), L: D(100)})
    other = Item("i2", "B1-2", D(1), PricingMode.PLUG, plug_rate=D(100))
    rules = (pct("oh", "Overheads", "6", order=1), pct("pr", "Profit", "5", order=2))
    flat = book([item], MarkupSchedule(rules)).items["i1"]
    assert flat.gross_rate == D("222.00")
    comp_rules = (pct("oh", "Overheads", "6", order=1), pct("pr", "Profit", "5", order=2, compound=True))
    comp = book([item], MarkupSchedule(comp_rules)).items["i1"]
    assert comp.gross_rate == D("222.60")
    # a compound rule takes only the markups above it: risk on cost, then profit on cost + OH + risk
    three = (
        pct("oh", "Overheads", "6", order=1),
        pct("rk", "Risk", "2", order=2),
        pct("pr", "Profit", "5", order=3, compound=True),
    )
    assert book([item], MarkupSchedule(three)).items["i1"].gross_rate == D(200) * (1 + D("0.08") * 1) * D(
        "1.05"
    )
    first = (pct("pr", "Profit", "5", order=1, compound=True), pct("oh", "Overheads", "6", order=2))
    assert book([item], MarkupSchedule(first)).items["i1"].gross_rate == D("222.00")
    # bill overrides project profit; level overrides bill; category rule beats "all" at the same scope
    more = (
        *rules,
        pct("pb", "Profit", "8", scope="B1"),
        pct("pl", "Profit", "2", scope="B1-1"),
        pct("pm", "Profit", "0", scope="B1-1", cat=M),
        pct("risk", "Risk", "3", scope="i1"),
    )
    wb = book([item, other], MarkupSchedule(more))
    assert wb.items["i1"].gross_rate == D(100) * D("1.09") + D(100) * D("1.11")
    assert wb.items["i2"].gross_rate == D(114)


def test_lump_sum_markup_lands_in_the_bills() -> None:
    items = [
        Item("a", "B1-1", D(3), PricingMode.PLUG, plug_rate=D(100), plug_category=M),
        Item("b", "B1-2", D(7), PricingMode.PLUG, plug_rate=D(100), plug_category=L),
        Item("c", "B2", D(1), PricingMode.PLUG, plug_rate=D(100)),
    ]
    lump = MarkupRule("risk", "Risk", MarkupKind.LUMP_SUM, D(1000), scope="B1")
    wb = book(items, MarkupSchedule((lump,)))
    assert wb.items["a"].gross_amount == D(300) + D(300)
    assert wb.items["b"].gross_amount == D(700) + D(700)
    assert wb.items["c"].gross_amount == 100
    assert wb.tender.gross == wb.totals["B1"].gross + wb.totals["B2"].gross == 2100
    nothing = MarkupRule("x", "Risk", MarkupKind.LUMP_SUM, D(50), scope="B1", category=P)
    assert book(items, MarkupSchedule((nothing,))).lump_unallocated() == {"x": D(50)}


def test_tender_sum_is_the_sum_of_priced_bills() -> None:
    items = [
        worksheet_item("a", "B1-1", "860", ("C1", "1"), ("P1", "0.033")),
        worksheet_item("b", "B1-2", "3.333", ("L1", "1/3")),
        Item("c", "B2", D("1"), PricingMode.PLUG, plug_rate=D("0.005")),
    ]
    sched = MarkupSchedule(
        (pct("oh", "OH", "7.5"), pct("pr", "Profit", "5", scope="b", order=1, compound=True))
    )
    wb = book(items, sched)
    bills = wb.totals["B1"].gross + wb.totals["B2"].gross
    assert wb.tender.gross == bills == sum(r.gross_amount for r in wb.items.values())
    assert wb.totals["B1"].gross == wb.totals["B1-1"].gross + wb.totals["B1-2"].gross
    for r in wb.items.values():
        assert r.gross_amount == r.gross_amount.quantize(D("0.01"))


def test_tree_and_item_checks() -> None:
    with pytest.raises(CalcError):
        book([Item("i1", "nowhere", D(1))])
    with pytest.raises(CalcError):
        Workbook(estimate({"L": tree(("B", ["L"]))["L"]}, [], RES))  # level with a missing bill
    nodes = tree(("B", ["L"]))
    nodes["B"] = Node("B", NodeType.BILL, "L")
    with pytest.raises(CalcError) as info:
        Workbook(estimate(nodes, [], RES))
    assert info.value.code in (CalcCode.CYCLE, CalcCode.BAD_INPUT)


def test_update_is_atomic() -> None:
    wb = book([worksheet_item("i1", "B1-1", "10", ("C1", "1"))])
    before = (dict(wb.items), dict(wb.totals), dict(wb.rates), wb.tender)
    with pytest.raises(CalcError):
        wb.update(resources={"M1": None})  # C1 still needs M1
    with pytest.raises(CalcError):
        wb.update(items={"i1": worksheet_item("i1", "B1-1", "10", ("C1", "1/0"))})
    assert (dict(wb.items), dict(wb.totals), dict(wb.rates), wb.tender) == before


def test_ripple_reports_what_changed() -> None:
    items = [
        worksheet_item("a", "B1-1", "10", ("C1", "1")),
        worksheet_item("b", "B1-2", "10", ("P1", "1")),
        Item("c", "B2", D(1), PricingMode.PLUG, plug_rate=D(5)),
    ]
    wb = book(items)
    ch = wb.update(resources={"M1": simple("M1", M, "110", "m3")})
    assert ch.resources == {"M1", "C1"} and ch.items == {"a"} and ch.nodes == {"B1-1", "B1"}
    assert wb.items["a"].net_rate == D("121.50")
    ch = wb.update(items={"c": None})
    assert ch.removed_items == {"c"} and wb.totals["B2"].net == 0 and "c" not in wb.items
    ch = wb.update(items={"b": worksheet_item("b", "B2", "10", ("P1", "1"))})  # moved to another bill
    assert wb.totals["B1-2"].net == 0 and wb.totals["B2"].net == 2700
    assert wb.tender.net == wb.totals["B1"].net + wb.totals["B2"].net
