"""require() on the scope tree, context rules and actor caps (RT-01, RT-02, RT-04, RT-06, RT-09)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, time
from ipaddress import ip_address, ip_network

import pytest
from hypothesis import given
from hypothesis import strategies as st

from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform.authz.admin import check_grantable, check_sod
from shasmi.platform.authz.decide import Principal, decide, require_decision
from shasmi.platform.authz.grants import Grant, Resource
from shasmi.platform.authz.policies import AccessContext, Policy
from shasmi.platform.envelope import ActorKind

ORG = uuid.uuid4()
P1, P2, PKG, BILL = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
ROLE = uuid.uuid4()
NOON = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)  # a Wednesday


def ctx(**kw: object) -> AccessContext:
    base: dict[str, object] = {
        "client_ip": ip_address("10.0.0.5"),
        "aal": "aal2",
        "device_registered": True,
        "offline": False,
        "local_time": NOON,
    }
    return AccessContext(**(base | kw))  # type: ignore[arg-type]


def who(*grants: Grant, kind: ActorKind = ActorKind.USER, **kw: object) -> Principal:
    c = kw.pop("context", ctx())
    return Principal(ORG, uuid.uuid4(), kind, tuple(grants), c, **kw)  # type: ignore[arg-type]


def grant(kind: str, sid: uuid.UUID, *keys: str, **kw: object) -> Grant:
    return Grant(ORG, kind, sid, frozenset(keys), role_id=ROLE, **kw)  # type: ignore[arg-type]


IN_P1 = Resource(ORG, P1, "uae.dubai")
PKG_IN_P1 = Resource(ORG, P1, "uae.dubai", package_id=PKG)
BILL_IN_P1 = Resource(ORG, P1, "uae.dubai", bill_id=BILL)
IN_P2 = Resource(ORG, P2, "uae.abudhabi")


@pytest.mark.parametrize(
    ("g", "resource", "allowed"),
    [
        (grant("ORG", ORG, "ipc.prepare"), IN_P2, True),  # above covers below
        (grant("UNIT", uuid.uuid4(), "ipc.prepare", unit_path="uae"), IN_P1, True),
        (grant("UNIT", uuid.uuid4(), "ipc.prepare", unit_path="uae.dubai"), IN_P2, False),  # sibling unit
        (
            grant("UNIT", uuid.uuid4(), "ipc.prepare", unit_path="uae.dub"),
            IN_P1,
            False,
        ),  # prefix is not a parent
        (grant("PROJECT", P1, "ipc.prepare"), IN_P1, True),
        (grant("PROJECT", P1, "ipc.prepare"), PKG_IN_P1, True),
        (grant("PROJECT", P1, "ipc.prepare"), IN_P2, False),  # sibling project
        (grant("PACKAGE", PKG, "quote.submit", scope_project_id=P1), PKG_IN_P1, True),
        (grant("PACKAGE", PKG, "ipc.prepare", scope_project_id=P1), IN_P1, False),  # below never covers above
        (grant("BILL", BILL, "ipc.prepare", scope_project_id=P1), IN_P1, False),
        (grant("BILL", BILL, "ipc.prepare", scope_project_id=P1), BILL_IN_P1, True),
    ],
)
def test_scope_tree(g: Grant, resource: Resource, allowed: bool) -> None:
    key = next(iter(g.permissions))
    assert decide(who(g), key, resource).allowed is allowed


def test_unknown_key_other_org_and_missing_project_are_denied() -> None:
    p = who(grant("ORG", ORG, "ipc.prepare"))
    assert not decide(p, "no.such.key", IN_P1).allowed
    assert not decide(p, "ipc.prepare", Resource(uuid.uuid4(), P1)).allowed
    assert not decide(p, "ipc.prepare", Resource(ORG)).allowed  # PROJECT key needs the project


paths = st.lists(st.sampled_from(["a", "b", "c"]), min_size=1, max_size=4).map(".".join)


@given(grant_paths=st.lists(paths, max_size=4), target=paths)
def test_unit_grants_flow_down_only(grant_paths: list[str], target: str) -> None:
    """RT-02: a project is covered iff some grant's unit is an ancestor-or-self of the project's unit."""
    grants = [grant("UNIT", uuid.uuid4(), "ipc.prepare", unit_path=gp) for gp in grant_paths]
    expect = any(target == gp or target.startswith(gp + ".") for gp in grant_paths)
    assert decide(who(*grants), "ipc.prepare", Resource(ORG, P1, target)).allowed is expect


def test_critical_keys_need_aal2_and_ai_never_gets_them() -> None:
    g = grant("PROJECT", P1, "ipc.certify")
    d = decide(who(g, context=ctx(aal="aal1")), "ipc.certify", IN_P1)
    assert not d.allowed and d.step_up
    assert decide(who(g), "ipc.certify", IN_P1).allowed
    assert not decide(who(g, kind=ActorKind.AI), "ipc.certify", IN_P1).allowed
    with pytest.raises(ShasmiError) as e:
        require_decision(who(g, context=ctx(aal="aal1")), "ipc.certify", IN_P1)
    assert e.value.problem_type is ProblemType.AUTHZ_STEP_UP


def test_support_scope_caps() -> None:
    read = who(kind=ActorKind.SUPPORT, support_scope="READ")
    rw = who(kind=ActorKind.SUPPORT, support_scope="READ_WRITE")
    assert decide(read, "cost.net.read", IN_P1).allowed
    assert not decide(read, "ipc.prepare", IN_P1).allowed
    assert decide(rw, "ipc.prepare", IN_P1).allowed
    assert not decide(rw, "ipc.certify", IN_P1).allowed
    assert not decide(who(kind=ActorKind.SUPPORT), "cost.net.read", IN_P1).allowed


OFFICE = Policy(uuid.uuid4(), "Office only", "READ_ONLY", allowed_cidrs=(ip_network("10.0.0.0/8"),))


@pytest.mark.parametrize(
    ("policy", "context", "key", "allowed"),
    [
        (OFFICE, ctx(), "ipc.prepare", True),
        (OFFICE, ctx(client_ip=ip_address("203.0.113.9")), "ipc.prepare", False),  # IP moved mid-session
        (OFFICE, ctx(client_ip=ip_address("203.0.113.9")), "cost.net.read", True),  # READ_ONLY keeps reads
        (OFFICE, ctx(client_ip=None), "ipc.prepare", False),  # unknown IP fails closed
        (
            Policy(uuid.uuid4(), "Hours", "DENY_ACCESS", allowed_from=time(7), allowed_to=time(11)),
            ctx(),
            "cost.net.read",
            False,
        ),
        (
            Policy(uuid.uuid4(), "Night", "DENY_ACCESS", allowed_from=time(22), allowed_to=time(13)),
            ctx(),
            "cost.net.read",
            True,
        ),
        (
            Policy(uuid.uuid4(), "Sun-Thu", "DENY_ACCESS", allowed_days=(7, 1, 2, 3, 4)),
            ctx(),
            "cost.net.read",
            True,
        ),
        (Policy(uuid.uuid4(), "Weekend", "DENY_ACCESS", allowed_days=(5, 6)), ctx(), "cost.net.read", False),
        (
            Policy(uuid.uuid4(), "Device", "DENY_ACCESS", require_registered_device=True),
            ctx(device_registered=False),
            "cost.net.read",
            False,
        ),
        (
            Policy(uuid.uuid4(), "No offline", "DENY_ACCESS", allow_offline=False),
            ctx(offline=True),
            "cost.net.read",
            False,
        ),
        (Policy(uuid.uuid4(), "MFA", "STEP_UP", require_aal2=True), ctx(aal="aal1"), "cost.net.read", False),
        (
            Policy(
                uuid.uuid4(),
                "Ext only",
                "DENY_ACCESS",
                applies_audience="EXTERNAL",
                allowed_cidrs=(ip_network("1.1.1.1/32"),),
            ),
            ctx(),
            "cost.net.read",
            True,
        ),
        (
            Policy(
                uuid.uuid4(), "Off", "DENY_ACCESS", enabled=False, allowed_cidrs=(ip_network("1.1.1.1/32"),)
            ),
            ctx(),
            "cost.net.read",
            True,
        ),
        (
            Policy(
                uuid.uuid4(),
                "Other role",
                "DENY_ACCESS",
                applies_role_id=uuid.uuid4(),
                allowed_cidrs=(ip_network("1.1.1.1/32"),),
            ),
            ctx(),
            "cost.net.read",
            True,
        ),
    ],
)
def test_context_rules(policy: Policy, context: AccessContext, key: str, allowed: bool) -> None:
    g = grant("PROJECT", P1, "ipc.prepare", "cost.net.read")
    assert decide(who(g, context=context, policies=(policy,)), key, IN_P1).allowed is allowed


def test_deny_wins_and_reason_names_the_rule() -> None:
    g = grant("PROJECT", P1, "ipc.prepare")
    bad_ip = ctx(client_ip=ip_address("203.0.113.9"))
    deny = Policy(uuid.uuid4(), "Hard stop", "DENY_SIGNIN", allowed_cidrs=(ip_network("10.0.0.0/8"),))
    d = decide(who(g, context=bad_ip, policies=(OFFICE, deny)), "ipc.prepare", IN_P1)
    assert not d.allowed and d.policy_id == deny.id and "Hard stop" in d.reason


def test_field_classes_follow_held_keys() -> None:
    g = grant("PROJECT", P1, "ipc.prepare", "cost.net.read")
    assert decide(who(g), "ipc.prepare", IN_P1).field_classes == {"NET_COST"}


def test_sod_across_roles_on_overlapping_scopes() -> None:
    prep = grant("PROJECT", P1, "ipc.prepare")
    with pytest.raises(ShasmiError):
        check_sod([prep], grant("ORG", ORG, "ipc.certify"))
    with pytest.raises(ShasmiError):
        check_sod(
            [grant("UNIT", uuid.uuid4(), "ipc.prepare", unit_path="uae")], grant("PROJECT", P1, "ipc.certify")
        )
    check_sod([prep], grant("PROJECT", P2, "ipc.certify"))  # different project: fine
    with pytest.raises(ShasmiError):
        check_sod([], grant("PROJECT", P1, "award.recommend", "award.approve"))


pairs = st.sampled_from(
    ["ipc.prepare", "ipc.certify", "variation.raise", "variation.approve", "cost.net.read"]
)
scopes = st.sampled_from([("ORG", ORG), ("PROJECT", P1), ("PROJECT", P2)])


@given(st.lists(st.tuples(scopes, st.sets(pairs, min_size=1, max_size=2)), max_size=8))
def test_no_sequence_of_grants_breaks_sod(steps: list[tuple[tuple[str, uuid.UUID], set[str]]]) -> None:
    """RT-03: whatever is accepted, no resource ends up with both halves of a pair."""
    held: list[Grant] = []
    for (kind, sid), keys in steps:
        g = grant(kind, sid, *keys)
        try:
            check_sod(held, g)
        except ShasmiError:
            continue
        held.append(g)
    for r in (IN_P1, IN_P2):
        p = who(*held)
        for a, b in (("ipc.prepare", "ipc.certify"), ("variation.raise", "variation.approve")):
            assert not (decide(p, a, r).allowed and decide(p, b, r).allowed)


def test_grantor_cannot_escalate() -> None:
    mine = [grant("PROJECT", P1, "variation.raise", "cost.net.read")]
    check_grantable(mine, grant("PROJECT", P1, "cost.net.read"))
    with pytest.raises(ShasmiError):
        check_grantable(mine, grant("PROJECT", P2, "cost.net.read"))  # not held there
    with pytest.raises(ShasmiError):
        check_grantable(mine, grant("PROJECT", P1, "margin.read"))
    check_grantable([], grant("PROJECT", P1, "margin.read"), manages_members=True)  # Admin, non-critical
    with pytest.raises(ShasmiError):
        check_grantable([], grant("PROJECT", P1, "ipc.certify"), manages_members=True)  # Admin, critical
