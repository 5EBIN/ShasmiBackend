"""The estimate as one in-memory workbook: full recompute, ripple, rollup and the tender sum.

`Workbook(estimate)` prices everything. `update(resources=..., items=...)` applies changes and
recomputes only what they reach (the ripple): changed resources and every recipe above them,
the items that use any of those, items whose lump-sum markup share moved, and the bill/level
totals above changed items (updated by exact deltas). It returns the ids whose values changed,
which is what a command writes back (AGENTS.md invariant 4) and what /simulate shows.

`update` is all-or-nothing: if any calculation fails, the workbook is left as it was.
Changes to the tree, the markup schedule, FX or the rounding policy rebuild the workbook.

Totals are sums of rounded item amounts, so every printed bill adds up; the tender sum is the sum
of the priced bills (never a separate figure that can drift from them). `gross_exact` keeps the
unrounded total so the rounding difference is visible, not hidden. Printed totals (net, gross)
are exact under any sequence of updates; `gross_exact` and the category split are display values
kept by deltas at 50 digits, so they can differ from a fresh sum in the last few of those digits.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from types import MappingProxyType

from shasmi.engine.boq import Flag, Item, NetPrice, Node, NodeType, PricingMode, price_net
from shasmi.engine.errors import CalcCode, CalcError, guarded
from shasmi.engine.markup import MarkupRule, MarkupSchedule
from shasmi.engine.rates import Category, FxTable, Resource, ResourceRate, Split, resolve_rates
from shasmi.engine.rounding import DEFAULT_POLICY, RoundingPolicy
from shasmi.engine.worksheet import LineResult

__all__ = ["Changes", "Estimate", "ItemResult", "NodeTotal", "Workbook"]

_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class Estimate:
    """Everything one project's prices depend on."""

    nodes: Mapping[str, Node]
    items: Mapping[str, Item]
    resources: Mapping[str, Resource]
    fx: FxTable
    markups: MarkupSchedule
    policy: RoundingPolicy = DEFAULT_POLICY


@dataclass(frozen=True, slots=True)
class ItemResult:
    """Priced item: printed (rounded) rates and amounts, exact values and facts for the UI."""

    item_id: str
    net_rate: Decimal | None
    gross_rate: Decimal | None
    net_amount: Decimal
    gross_amount: Decimal
    gross_exact: Decimal
    split: Split
    flags: frozenset[Flag]
    split_amount: Split = field(default_factory=dict)  # exact qty x split, for bill bars
    buildup_rate: Decimal | None = None
    lump_sum_variance: Decimal | None = None
    lines: tuple[LineResult, ...] = ()


@dataclass(frozen=True, slots=True)
class NodeTotal:
    """Totals of a bill, level or the whole tender: sums of item amounts."""

    net: Decimal = _ZERO
    gross: Decimal = _ZERO
    gross_exact: Decimal = _ZERO
    split: Mapping[Category, Decimal] = field(default_factory=dict)
    unpriced: int = 0


@dataclass(frozen=True, slots=True)
class Changes:
    """Ids whose computed values changed in one update."""

    items: frozenset[str]
    nodes: frozenset[str]
    resources: frozenset[str]
    removed_items: frozenset[str] = frozenset()


_EMPTY = NodeTotal()


class _Overlay(Mapping[str, Resource]):
    """Resources with pending changes on top (None = removed)."""

    def __init__(self, base: Mapping[str, Resource], changes: Mapping[str, Resource | None]) -> None:
        self.base = base
        self.changes = changes

    def __getitem__(self, code: str) -> Resource:
        if code in self.changes:
            res = self.changes[code]
            if res is None:
                raise KeyError(code)
            return res
        return self.base[code]

    def __iter__(self) -> Iterator[str]:
        yield from (c for c in self.base if c not in self.changes)
        yield from (c for c, r in self.changes.items() if r is not None)

    def __len__(self) -> int:
        return sum(1 for _ in self)


class Workbook:
    """A priced estimate that can ripple changes."""

    def __init__(self, estimate: Estimate) -> None:
        """Validate the tree and price everything."""
        self._est = estimate
        self._policy = estimate.policy
        self._markups = estimate.markups
        self._nodes = dict(estimate.nodes)
        self._chains = _chains(self._nodes)
        self._own_rules = estimate.markups.scoped_at()
        self._lump_rules = estimate.markups.lump_rules
        self._resources: dict[str, Resource] = {}
        self._rates: dict[str, ResourceRate] = {}
        self._parents: dict[str, set[str]] = {}  # resource -> complex resources using it
        self._users: dict[str, set[str]] = {}  # resource -> items whose worksheet uses it
        self._items: dict[str, Item] = {}
        self._net: dict[str, NetPrice] = {}
        self._results: dict[str, ItemResult] = {}
        self._weights: dict[str, dict[str, Decimal]] = {r.rule_id: {} for r in self._lump_rules}
        self._weight_total: dict[str, Decimal] = {r.rule_id: _ZERO for r in self._lump_rules}
        self._totals: dict[str, NodeTotal] = {}
        self._tender = _EMPTY
        self._factor_cache: dict[tuple[str, Category], Decimal] = {}
        self.update(resources=dict(estimate.resources), items=dict(estimate.items))

    # ---- read side ---------------------------------------------------------------------------

    @property
    def policy(self) -> RoundingPolicy:
        """The rounding policy in use."""
        return self._policy

    @property
    def items(self) -> Mapping[str, ItemResult]:
        """Priced items by id (read-only view)."""
        return MappingProxyType(self._results)

    @property
    def totals(self) -> Mapping[str, NodeTotal]:
        """Bill and level totals by node id (read-only view)."""
        return MappingProxyType(self._totals)

    @property
    def rates(self) -> Mapping[str, ResourceRate]:
        """Exact resource rates by code (read-only view)."""
        return MappingProxyType(self._rates)

    @property
    def tender(self) -> NodeTotal:
        """The tender total: the sum of the bills. `tender.gross` is the tender sum."""
        return self._tender

    def lump_unallocated(self) -> dict[str, Decimal]:
        """Lump-sum markups with nothing in scope to carry them (shown, not lost)."""
        return {r.rule_id: r.value for r in self._lump_rules if not self._weight_total[r.rule_id]}

    def estimate(self) -> Estimate:
        """The current inputs as an Estimate (for snapshots and /simulate copies)."""
        return Estimate(
            dict(self._nodes),
            dict(self._items),
            dict(self._resources),
            self._est.fx,
            self._markups,
            self._policy,
        )

    # ---- write side --------------------------------------------------------------------------

    def update(
        self,
        *,
        resources: Mapping[str, Resource | None] | None = None,
        items: Mapping[str, Item | None] | None = None,
    ) -> Changes:
        """Apply changed resources and items (None removes one) and ripple. All or nothing."""
        res_changes = dict(resources or {})
        item_changes = dict(items or {})
        for code, res in res_changes.items():
            if res is not None and res.code != code:
                raise CalcError(CalcCode.BAD_INPUT, "resource key and code differ", subject=code)
        for item_id, item in item_changes.items():
            if item is not None:
                self._check_item(item_id, item)
        with guarded():
            staged = self._stage(res_changes, item_changes)
            return self._commit(res_changes, item_changes, staged)

    def _check_item(self, item_id: str, item: Item) -> None:
        if item.item_id != item_id:
            raise CalcError(CalcCode.BAD_INPUT, "item key and id differ", subject=item_id)
        if item_id in self._nodes:
            raise CalcError(CalcCode.BAD_INPUT, "an item id is also a node id", subject=item_id)
        parent = self._nodes.get(item.parent_id)
        if parent is None or parent.node_type is NodeType.NOTE:
            raise CalcError(CalcCode.BAD_INPUT, "an item must sit under a bill or level", subject=item_id)

    def _stage(
        self, res_changes: Mapping[str, Resource | None], item_changes: Mapping[str, Item | None]
    ) -> _Staged:
        overlay = _Overlay(self._resources, res_changes)
        affected = self._affected_resources(res_changes)
        live = [c for c in affected if c in overlay]
        still_valid = _RateView({}, self._rates, affected)
        new_rates = resolve_rates(overlay, self._est.fx, only=live, known=still_valid)
        rates_view = _RateView(new_rates, self._rates, affected)
        touched: set[str] = set(item_changes)
        for code in affected:
            touched |= self._users.get(code, set())
        new_net: dict[str, NetPrice] = {}
        for item_id in touched:
            item = item_changes[item_id] if item_id in item_changes else self._items.get(item_id)
            if item is not None:
                new_net[item_id] = price_net(item, rates_view)
        new_items = {i: (item_changes[i] if i in item_changes else self._items.get(i)) for i in touched}
        weights, weight_totals, moved_rules = self._stage_weights(new_items, new_net)
        refinish = set(new_net)
        for rule in self._lump_rules:
            if rule.rule_id in moved_rules:
                refinish |= {i for i in weights[rule.rule_id] if i in self._items or i in new_net}
        refinish -= {i for i, it in new_items.items() if it is None}
        results: dict[str, ItemResult] = {}
        for item_id in refinish:
            item = new_items.get(item_id) or self._items[item_id]
            net = new_net.get(item_id) or self._net[item_id]
            lump = self._lump_amount(item_id, weights, weight_totals)
            results[item_id] = self._finish(item, net, lump)
        return _Staged(new_rates, new_net, results, weights, weight_totals)

    def _affected_resources(self, res_changes: Mapping[str, Resource | None]) -> set[str]:
        affected: set[str] = set()
        todo = list(res_changes)
        while todo:
            code = todo.pop()
            if code in affected:
                continue
            affected.add(code)
            todo.extend(self._parents.get(code, ()))
        return affected

    def _stage_weights(
        self, new_items: Mapping[str, Item | None], new_net: Mapping[str, NetPrice]
    ) -> tuple[dict[str, dict[str, Decimal]], dict[str, Decimal], set[str]]:
        weights = self._weights
        totals = self._weight_total
        moved: set[str] = set()
        if not self._lump_rules or not new_items:
            return weights, totals, moved
        weights = {rid: dict(w) for rid, w in weights.items()}
        totals = dict(totals)
        for rule in self._lump_rules:
            rid = rule.rule_id
            for item_id, item in new_items.items():
                old = weights[rid].pop(item_id, _ZERO)
                new = _ZERO
                if item is not None and self._in_scope(rule, item):
                    new = _weight(rule, item, new_net[item_id])
                    weights[rid][item_id] = new
                if new != old:
                    moved.add(rid)
            if rid in moved:
                # summed in a fixed order, so a ripple and a full price agree to the last digit
                table = weights[rid]
                totals[rid] = sum((table[k] for k in sorted(table)), _ZERO)
        return weights, totals, moved

    def _in_scope(self, rule: MarkupRule, item: Item) -> bool:
        return rule.scope is None or rule.scope == item.item_id or rule.scope in self._chains[item.parent_id]

    def _lump_amount(
        self, item_id: str, weights: Mapping[str, Mapping[str, Decimal]], totals: Mapping[str, Decimal]
    ) -> Decimal:
        amount = _ZERO
        for rule in self._lump_rules:
            w = weights[rule.rule_id].get(item_id)
            total = totals[rule.rule_id]
            if w and total:
                amount += rule.value * w / total
        return amount

    def _factor(self, item: Item, category: Category) -> Decimal:
        if item.item_id in self._own_rules:
            return self._markups.factor((item.item_id, *self._chains[item.parent_id]), category)
        key = (item.parent_id, category)
        found = self._factor_cache.get(key)
        if found is None:
            found = self._markups.factor(self._chains[item.parent_id], category)
            self._factor_cache[key] = found
        return found

    def _finish(self, item: Item, net: NetPrice, lump: Decimal) -> ItemResult:
        p = self._policy
        if net.rate is None:  # provisional sum
            assert net.fixed_net is not None and net.fixed_gross is not None
            live = not item.omitted
            return ItemResult(
                item.item_id,
                None,
                None,
                p.amount(net.fixed_net) if live else _ZERO,
                p.amount(net.fixed_gross) if live else _ZERO,
                net.fixed_gross if live else _ZERO,
                {},
                net.flags,
            )
        if net.gross_override is not None:
            gross_unit = net.gross_override
        else:
            gross_unit = sum((v * self._factor(item, cat) for cat, v in net.split.items()), _ZERO)
            if lump and item.qty:
                gross_unit += lump / item.qty
        qty = item.qty if _extended(item) else None
        net_amount = p.extend(qty, net.rate) if qty is not None else _ZERO
        variance = None
        if Flag.LUMP_SUM in net.flags and qty is not None and item.lump_sum is not None:
            variance = net_amount - item.lump_sum
        return ItemResult(
            item.item_id,
            p.rate(net.rate),
            p.rate(gross_unit),
            net_amount,
            p.extend(qty, gross_unit) if qty is not None else _ZERO,
            qty * gross_unit if qty is not None else _ZERO,
            net.split,
            net.flags,
            {cat: qty * v for cat, v in net.split.items()} if qty is not None else {},
            net.buildup.rate if net.buildup is not None and Flag.OVERRIDE in net.flags else None,
            variance,
            net.lines,
        )

    def _commit(
        self, res_changes: Mapping[str, Resource | None], item_changes: Mapping[str, Item | None], st: _Staged
    ) -> Changes:
        changed_res = {c for c, r in st.rates.items() if self._rates.get(c) != r}
        changed_res |= {c for c, r in res_changes.items() if r is None and c in self._resources}
        self._commit_resources(res_changes, st)
        changed_nodes: set[str] = set()
        removed: set[str] = set()
        for item_id, item in item_changes.items():
            old_item = self._items.get(item_id)
            if old_item is not None:
                for code in old_item.resources():
                    self._users.get(code, set()).discard(item_id)
                if item is None or old_item.parent_id != item.parent_id:
                    changed_nodes |= self._apply_delta(old_item.parent_id, self._results.pop(item_id), None)
            if item is None:
                if old_item is not None:
                    removed.add(item_id)
                self._items.pop(item_id, None)
                self._net.pop(item_id, None)
                continue
            self._items[item_id] = item
            for code in item.resources():
                self._users.setdefault(code, set()).add(item_id)
        self._net.update(st.net)
        self._weights, self._weight_total = st.weights, st.weight_totals
        changed_items: set[str] = set()
        acc: dict[str, _Acc] = {}
        for item_id, result in st.results.items():
            old_result = self._results.get(item_id)
            if old_result == result:
                continue
            changed_items.add(item_id)
            parent = self._items[item_id].parent_id
            node_acc = acc.get(parent)
            if node_acc is None:
                node_acc = acc[parent] = _Acc()
            node_acc.add(result, 1)
            if old_result is not None:
                node_acc.add(old_result, -1)
            self._results[item_id] = result
        for parent, node_acc in acc.items():
            changed_nodes |= self._add_total(parent, node_acc.total())
        return Changes(
            frozenset(changed_items), frozenset(changed_nodes), frozenset(changed_res), frozenset(removed)
        )

    def _commit_resources(self, res_changes: Mapping[str, Resource | None], st: _Staged) -> None:
        for code, res in res_changes.items():
            old = self._resources.get(code)
            if old is not None:
                for line in old.lines:
                    self._parents.get(line.child, set()).discard(code)
            if res is None:
                self._resources.pop(code, None)
                self._rates.pop(code, None)
                continue
            self._resources[code] = res
            for line in res.lines:
                self._parents.setdefault(line.child, set()).add(code)
        self._rates.update(st.rates)

    def _apply_delta(self, parent: str, old: ItemResult | None, new: ItemResult | None) -> set[str]:
        delta = _contribution(new)
        if old is not None:
            delta = _combine(delta, _contribution(old), -1)
        return self._add_total(parent, delta)

    def _add_total(self, parent: str, delta: NodeTotal) -> set[str]:
        chain = self._chains[parent]
        for node_id in chain:
            self._totals[node_id] = _combine(self._totals.get(node_id, _EMPTY), delta, 1)
        self._tender = _combine(self._tender, delta, 1)
        return set(chain)


@dataclass(frozen=True, slots=True)
class _Staged:
    rates: dict[str, ResourceRate]
    net: dict[str, NetPrice]
    results: dict[str, ItemResult]
    weights: dict[str, dict[str, Decimal]]
    weight_totals: dict[str, Decimal]


class _RateView(Mapping[str, ResourceRate]):
    """New rates first, then old ones that the change didn't reach."""

    def __init__(
        self, new: Mapping[str, ResourceRate], old: Mapping[str, ResourceRate], stale: set[str]
    ) -> None:
        self.new = new
        self.old = old
        self.stale = stale

    def __getitem__(self, code: str) -> ResourceRate:
        found = self.new.get(code)
        if found is not None:
            return found
        if code in self.stale:
            raise KeyError(code)
        return self.old[code]

    def __iter__(self) -> Iterator[str]:
        yield from self.new
        yield from (c for c in self.old if c not in self.new and c not in self.stale)

    def __len__(self) -> int:
        return sum(1 for _ in self)


def _chains(nodes: Mapping[str, Node]) -> dict[str, tuple[str, ...]]:
    """Each node's chain up to its bill (itself first). Roots must be bills; no cycles."""
    chains: dict[str, tuple[str, ...]] = {}
    for start in nodes:
        path: list[str] = []
        seen: set[str] = set()
        cur: str | None = start
        while cur is not None and cur not in chains:
            if cur in seen:
                raise CalcError(CalcCode.CYCLE, "the BOQ tree has a loop", subject=cur)
            node = nodes.get(cur)
            if node is None:
                raise CalcError(
                    CalcCode.BAD_INPUT, f"unknown parent node {cur}", subject=path[-1] if path else cur
                )
            if node.parent_id is None and node.node_type is not NodeType.BILL:
                raise CalcError(CalcCode.BAD_INPUT, "a top-level node must be a bill", subject=cur)
            seen.add(cur)
            path.append(cur)
            cur = node.parent_id
        tail = chains[cur] if cur is not None else ()
        for node_id in reversed(path):
            tail = (node_id, *tail)
            chains[node_id] = tail
    return chains


def _extended(item: Item) -> bool:
    return not item.omitted and item.qty is not None and item.mode is not PricingMode.RATE_ONLY


def _weight(rule: MarkupRule, item: Item, net: NetPrice) -> Decimal:
    if not _extended(item) or net.rate is None or net.gross_override is not None:
        return _ZERO
    assert item.qty is not None
    base = net.split.get(rule.category, _ZERO) if rule.category is not None else net.rate
    return item.qty * base


class _Acc:
    """Sums item contributions for one parent before they are added up the chain once."""

    __slots__ = ("gross", "gross_exact", "net", "split", "unpriced")

    def __init__(self) -> None:
        self.net = self.gross = self.gross_exact = _ZERO
        self.split: Split = {}
        self.unpriced = 0

    def add(self, r: ItemResult, sign: int) -> None:
        if sign > 0:
            self.net += r.net_amount
            self.gross += r.gross_amount
            self.gross_exact += r.gross_exact
        else:
            self.net -= r.net_amount
            self.gross -= r.gross_amount
            self.gross_exact -= r.gross_exact
        for cat, value in r.split_amount.items():
            self.split[cat] = self.split.get(cat, _ZERO) + (value if sign > 0 else -value)
        if Flag.UNPRICED in r.flags and Flag.OMITTED not in r.flags:
            self.unpriced += sign

    def total(self) -> NodeTotal:
        return NodeTotal(self.net, self.gross, self.gross_exact, self.split, self.unpriced)


def _contribution(result: ItemResult | None) -> NodeTotal:
    if result is None:
        return _EMPTY
    unpriced = 1 if Flag.UNPRICED in result.flags and Flag.OMITTED not in result.flags else 0
    return NodeTotal(
        result.net_amount, result.gross_amount, result.gross_exact, result.split_amount, unpriced
    )


def _combine(a: NodeTotal, b: NodeTotal, sign: int) -> NodeTotal:
    split = dict(a.split)
    for cat, value in b.split.items():
        split[cat] = split.get(cat, _ZERO) + sign * value
    return NodeTotal(
        a.net + sign * b.net,
        a.gross + sign * b.gross,
        a.gross_exact + sign * b.gross_exact,
        {cat: v for cat, v in split.items() if v},
        a.unpriced + sign * b.unpriced,
    )
