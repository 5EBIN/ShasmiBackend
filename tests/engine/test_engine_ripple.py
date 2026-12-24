"""Property: any sequence of updates leaves the workbook equal to a fresh full price."""

from decimal import Decimal as D

from engine_testkit import estimate, recipe, simple, tree
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from shasmi.engine import (
    Category,
    Item,
    LineType,
    MarkupBasis,
    MarkupKind,
    MarkupRule,
    MarkupSchedule,
    NodeTotal,
    OverrideBasis,
    PricingMode,
    Resource,
    Workbook,
    WorksheetLine,
)

CATS = list(Category)
SIMPLE = [f"R{i}" for i in range(6)]
COMPLEX = ["X0", "X1"]
PARENTS = ["B1", "B1-1", "B1-2", "B2"]
NODES = tree(("B1", ["B1-1", "B1-2"]), ("B2", []))
money = st.decimals(min_value=0, max_value=5000, places=3)
qty = st.decimals(min_value=-50, max_value=5000, places=3)


@st.composite
def resource(draw: st.DrawFn, code: str) -> Resource:
    if code in COMPLEX:
        kids = draw(st.lists(st.sampled_from(SIMPLE), min_size=1, max_size=3, unique=True))
        parts = [(k, str(draw(st.decimals(min_value=0, max_value=5, places=4)))) for k in kids]
        if code == "X1" and draw(st.booleans()):
            parts.append(("X0", "0.5"))
        return recipe(code, draw(st.sampled_from(CATS)), parts, per=draw(st.sampled_from(["1", "10", "3"])))
    return simple(code, draw(st.sampled_from(CATS)), str(draw(money)))


@st.composite
def item(draw: st.DrawFn, item_id: str) -> Item:
    mode = draw(
        st.sampled_from(
            [PricingMode.WORKSHEET, PricingMode.PLUG, PricingMode.SPLIT_PLUG, PricingMode.RATE_ONLY]
        )
    )
    parent = draw(st.sampled_from(PARENTS))
    q = draw(st.one_of(st.none(), qty)) if draw(st.integers(0, 9)) == 0 else draw(qty)
    lines = ()
    if mode in (PricingMode.WORKSHEET, PricingMode.RATE_ONLY):
        codes = draw(st.lists(st.sampled_from(SIMPLE + COMPLEX), min_size=1, max_size=4))
        lines = tuple(
            WorksheetLine(
                f"{item_id}-{i}",
                LineType.RESOURCE,
                c,
                str(draw(st.decimals(0, 9, places=3))),
                per=D(draw(st.sampled_from(["1", "100"]))),
            )
            for i, c in enumerate(codes)
        )
    override, basis = None, None
    if draw(st.integers(0, 5)) == 0:
        override, basis = draw(money), draw(st.sampled_from(list(OverrideBasis)))
    lump = draw(money) if mode is PricingMode.PLUG and q and draw(st.booleans()) else None
    return Item(
        item_id,
        parent,
        q,
        mode,
        plug_rate=draw(money),
        plug_category=draw(st.sampled_from(CATS)),
        lump_sum=lump,
        split_plug={
            c: draw(money) for c in draw(st.lists(st.sampled_from(CATS), min_size=1, max_size=3, unique=True))
        },
        lines=lines,
        rate_override=override,
        rate_override_basis=basis,
        omitted=draw(st.integers(0, 9)) == 0,
    )


@st.composite
def schedule(draw: st.DrawFn) -> MarkupSchedule:
    rules = []
    for i in range(draw(st.integers(0, 4))):
        kind = draw(st.sampled_from(list(MarkupKind)))
        value = (
            draw(st.decimals(min_value=-20, max_value=30, places=2))
            if kind is MarkupKind.PERCENT
            else draw(money)
        )
        rules.append(
            MarkupRule(
                f"m{i}",
                draw(st.sampled_from(["OH", "Profit", "Risk"])),
                kind,
                value,
                draw(st.sampled_from([None, *PARENTS, "i0", "i1"])),
                draw(st.sampled_from([None, *CATS])),
                draw(st.integers(0, 3)),
            )
        )
    return MarkupSchedule(draw(st.sampled_from(list(MarkupBasis))), tuple(rules))


@st.composite
def scenario(draw: st.DrawFn) -> tuple[Workbook, list[tuple[dict[str, Resource], dict[str, Item | None]]]]:
    resources = [draw(resource(c)) for c in SIMPLE + COMPLEX]
    items = [draw(item(f"i{n}")) for n in range(draw(st.integers(1, 8)))]
    wb = Workbook(estimate(NODES, items, resources, draw(schedule())))
    steps = []
    for _ in range(draw(st.integers(1, 5))):
        res = {
            c: draw(resource(c))
            for c in draw(st.lists(st.sampled_from(SIMPLE + COMPLEX), max_size=3, unique=True))
        }
        ids = draw(st.lists(st.sampled_from([f"i{n}" for n in range(10)]), max_size=3, unique=True))
        its: dict[str, Item | None] = {
            i: (None if draw(st.integers(0, 4)) == 0 else draw(item(i))) for i in ids
        }
        steps.append((res, its))
    return wb, steps


TINY = D("1e-30")


def _close(a: NodeTotal, b: NodeTotal) -> bool:
    """Printed totals exact; delta-kept display values (gross_exact, split) within 1e-30."""
    if (a.net, a.gross, a.unpriced) != (b.net, b.gross, b.unpriced) or abs(
        a.gross_exact - b.gross_exact
    ) > TINY:
        return False
    cats = set(a.split) | set(b.split)
    return all(abs(a.split.get(c, D(0)) - b.split.get(c, D(0))) <= TINY for c in cats)


def _same(wb: Workbook, fresh: Workbook) -> None:
    for key, value in wb.items.items():
        other = fresh.items.get(key)
        if value != other:
            for f in value.__dataclass_fields__:
                assert getattr(value, f) == getattr(other, f), (key, f)
    assert dict(wb.items) == dict(fresh.items)
    assert dict(wb.rates) == dict(fresh.rates)
    assert _close(wb.tender, fresh.tender)
    for node in NODES:
        assert _close(wb.totals.get(node, NodeTotal()), fresh.totals.get(node, NodeTotal())), node


@given(scenario())
@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])
def test_ripple_equals_full_recompute(case: tuple[Workbook, list]) -> None:
    wb, steps = case
    for res, its in steps:
        before = dict(wb.items)
        changes = wb.update(resources=res, items=its)
        fresh = Workbook(wb.estimate())
        _same(wb, fresh)
        # every item whose result moved is reported; nothing else
        moved = {i for i in wb.items if before.get(i) != wb.items[i]}
        assert moved <= changes.items
        assert changes.removed_items == {i for i in before if i not in wb.items}
        # reconciliation: the tender sum is the sum of priced bills and of item amounts
        bills = [n for n, node in NODES.items() if node.parent_id is None]
        assert wb.tender.gross == sum((wb.totals.get(b, NodeTotal()).gross for b in bills), D(0))
        assert wb.tender.gross == sum((r.gross_amount for r in wb.items.values()), D(0))
