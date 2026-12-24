"""Builders for engine tests."""

from decimal import Decimal

from shasmi.engine import (
    Category,
    ComponentLine,
    Estimate,
    FxTable,
    Item,
    LineType,
    MarkupBasis,
    MarkupSchedule,
    Node,
    NodeType,
    PricingMode,
    Resource,
    WorksheetLine,
)

D = Decimal


def simple(code: str, cat: Category, rate: str, unit: str = "nr", currency: str | None = None) -> Resource:
    return Resource(code, cat, unit, D(rate), currency)


def recipe(
    code: str, cat: Category, parts: list[tuple[str, str]], per: str = "1", wastage: str = "0"
) -> Resource:
    lines = tuple(ComponentLine(child, f, D(wastage)) for child, f in parts)
    return Resource(code, cat, "nr", lines=lines, per=D(per))


def ws(*parts: tuple[str, str] | tuple[str, str, str]) -> tuple[WorksheetLine, ...]:
    """Resource lines: (resource, formula) or (resource, formula, per)."""
    out = []
    for i, part in enumerate(parts):
        per = D(part[2]) if len(part) == 3 else D(1)
        out.append(WorksheetLine(f"l{i}", LineType.RESOURCE, part[0], part[1], per=per))
    return tuple(out)


def worksheet_item(item_id: str, parent: str, qty: str | None, *parts: tuple[str, str]) -> Item:
    return Item(item_id, parent, D(qty) if qty is not None else None, PricingMode.WORKSHEET, lines=ws(*parts))


def tree(*bills: tuple[str, list[str]]) -> dict[str, Node]:
    nodes: dict[str, Node] = {}
    for bill, levels in bills:
        nodes[bill] = Node(bill, NodeType.BILL)
        for level in levels:
            nodes[level] = Node(level, NodeType.LEVEL, bill)
    return nodes


def estimate(
    nodes: dict[str, Node],
    items: list[Item],
    resources: list[Resource],
    markups: MarkupSchedule | None = None,
    fx: FxTable | None = None,
) -> Estimate:
    return Estimate(
        nodes,
        {i.item_id: i for i in items},
        {r.code: r for r in resources},
        fx or FxTable("AED", {"USD": D("3.6725")}),
        markups or MarkupSchedule(MarkupBasis.FLAT),
    )
