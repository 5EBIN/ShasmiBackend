"""Performance budgets (design doc Sprint 1 T1; ADR 0001 benchmark shape: 400,000 worksheet lines
over 40,000 items, and a ripple that reaches 400 items).

Budgets are wall-clock ceilings set well above the measured time on the build container so that a
slower CI runner doesn't flake; a regression of several times still fails. Measured 24 Dec 2026:
full 5.1 s (3.4 s without GC), ripple of 380 items 25 ms.

The ripple is timed with the loaded workbook frozen out of the garbage collector (`gc.freeze()`),
as a long-lived service should do after loading: otherwise a full collection walking millions of
long-lived objects can land inside any small update (1.5 s here). Python docs: gc.freeze.
"""

import gc
import time
from decimal import Decimal as D

from engine_testkit import estimate, recipe, simple

from shasmi.engine import (
    Category,
    Item,
    LineType,
    MarkupBasis,
    MarkupKind,
    MarkupRule,
    MarkupSchedule,
    Node,
    NodeType,
    PricingMode,
    Workbook,
    WorksheetLine,
)

CATS = list(Category)
FULL_BUDGET_S = 12.0
RIPPLE_BUDGET_S = 0.25


def _big(items_n: int = 40_000, lines_per: int = 10) -> tuple[Workbook, float]:
    resources = [simple(f"R{i}", CATS[i % 5], f"{(i % 97) + 1}.{i % 100:02d}") for i in range(2000)]
    resources += [recipe(f"X{i}", CATS[i % 5], [(f"R{i}", "0.4"), (f"R{i + 1}", "1.05")]) for i in range(200)]
    nodes = {}
    for b in range(10):
        nodes[f"B{b}"] = Node(f"B{b}", NodeType.BILL)
        for lv in range(10):
            nodes[f"B{b}-{lv}"] = Node(f"B{b}-{lv}", NodeType.LEVEL, f"B{b}")
    items = []
    for n in range(items_n):
        lines = tuple(
            WorksheetLine(
                f"{n}.{k}",
                LineType.RESOURCE,
                f"X{(n + k) % 200}" if k == 0 else f"R{(n * 7 + k * 13) % 2000}",
                "0.35" if k % 3 else "0.08*1.1",
            )
            for k in range(lines_per)
        )
        items.append(
            Item(f"i{n}", f"B{n % 10}-{(n // 10) % 10}", D(n % 900 + 1), PricingMode.WORKSHEET, lines=lines)
        )
    sched = MarkupSchedule(
        MarkupBasis.COMPOUND,
        (
            MarkupRule("oh", "OH", MarkupKind.PERCENT, D("7.5")),
            MarkupRule("pr", "Profit", MarkupKind.PERCENT, D("5")),
            MarkupRule("rk", "Risk", MarkupKind.PERCENT, D("2"), scope="B3", category=Category.S),
        ),
    )
    est = estimate(nodes, items, resources, sched)
    start = time.perf_counter()
    wb = Workbook(est)
    return wb, time.perf_counter() - start


def test_budgets() -> None:
    wb, full = _big()
    assert len(wb.items) == 40_000
    assert full < FULL_BUDGET_S, f"full recompute {full:.2f}s"
    # X0 is line 0 of items 0, 200, 400, ...: a recipe change reaches 200 items; R0 adds more via X0
    gc.collect()
    gc.freeze()
    try:
        start = time.perf_counter()
        changes = wb.update(resources={"R0": simple("R0", Category.M, "2.00")})
        ripple = time.perf_counter() - start
    finally:
        gc.unfreeze()
    assert 300 <= len(changes.items) <= 600
    assert ripple < RIPPLE_BUDGET_S, f"ripple {ripple * 1000:.1f}ms over {len(changes.items)} items"
    print(f"full {full:.2f}s, ripple {ripple * 1000:.1f}ms over {len(changes.items)} items")
