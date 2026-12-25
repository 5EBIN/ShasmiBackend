"""MFA rules (0014): resolution order, the floor, grace, exceptions, 15-minute proofs, amr parsing."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address

import pytest

from shasmi.adapters.identity.supabase import _amr
from shasmi.core.problems import ShasmiError
from shasmi.platform.authz.decide import MFA_REQUIRED, RECENT_NEEDED, Principal, decide
from shasmi.platform.authz.grants import Grant, Resource
from shasmi.platform.authz.mfa import (
    MfaException,
    MfaOrg,
    MfaRule,
    MfaSubject,
    check_factors,
    proof_is_recent,
    resolve,
    subject_from_grants,
)
from shasmi.platform.authz.policies import AccessContext
from shasmi.platform.envelope import ActorKind

ORG, USER, ROLE, OTHER_ROLE = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
UAE, DXB = uuid.uuid4(), uuid.uuid4()
NOW = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)


def subject(**kw: object) -> MfaSubject:
    base: dict[str, object] = {
        "user_id": USER,
        "tier": "MEMBER",
        "role_ids": frozenset({ROLE}),
        "unit_paths": frozenset({"uae.dubai"}),
        "approver": False,
        "joined_at": NOW - timedelta(days=30),
    }
    return MfaSubject(**(base | kw))  # type: ignore[arg-type]


def rule(kind: str, target: uuid.UUID, setting: str, grace: int = 7, path: str | None = None) -> MfaRule:
    return MfaRule(uuid.uuid4(), kind, target, setting, grace, path)  # type: ignore[arg-type]


def res(rules: list[MfaRule], s: MfaSubject | None = None, exc: tuple[MfaException, ...] = (), **kw: bool):  # type: ignore[no-untyped-def]
    return resolve(rules, exc, s or subject(), MfaOrg(ORG, kw.get("org_required", False)))


def test_default_follows_the_company_switch() -> None:
    assert res([]).setting == "ALLOWED" and res([]).source == "default"
    assert res([], org_required=True).setting == "REQUIRED"


def test_most_specific_rule_wins_person_role_branch_company() -> None:
    company = rule("ORG", ORG, "REQUIRED")
    branch = rule("UNIT", UAE, "OFF", path="uae")
    role = rule("ROLE", ROLE, "ALLOWED")
    person = rule("USER", USER, "REQUIRED")
    assert res([company]).source == "ORG"
    assert res([company, branch]).setting == "OFF"
    assert res([company, branch, role]).setting == "ALLOWED"
    r = res([company, branch, role, person])
    assert (r.setting, r.source, r.rule_id) == ("REQUIRED", "USER", person.id)


def test_deeper_branch_beats_parent_and_ties_take_the_strictest() -> None:
    parent = rule("UNIT", UAE, "REQUIRED", path="uae")
    child = rule("UNIT", DXB, "ALLOWED", path="uae.dubai")
    assert res([parent, child]).setting == "ALLOWED"
    two_roles = subject(role_ids=frozenset({ROLE, OTHER_ROLE}))
    rules = [rule("ROLE", ROLE, "OFF"), rule("ROLE", OTHER_ROLE, "REQUIRED")]
    assert res(rules, two_roles).setting == "REQUIRED"


def test_rules_that_do_not_target_the_person_are_ignored() -> None:
    elsewhere = rule("UNIT", uuid.uuid4(), "REQUIRED", path="ksa")
    assert res([elsewhere, rule("USER", uuid.uuid4(), "REQUIRED")]).setting == "ALLOWED"


@pytest.mark.parametrize("who", [{"tier": "OWNER"}, {"tier": "ADMIN"}, {"approver": True}])
def test_floor_is_always_required_and_ignores_off_and_exceptions(who: dict[str, object]) -> None:
    s = subject(**who)
    exc = (MfaException(uuid.uuid4(), USER, NOW + timedelta(days=5), "travel"),)
    r = res([rule("USER", USER, "OFF")], s, exc)
    assert (r.setting, r.source, r.floor, r.exception_id) == ("REQUIRED", "floor", True, None)
    assert r.enforced(NOW)


def test_grace_counts_from_joining_and_missing_join_date_means_none() -> None:
    new = subject(joined_at=NOW - timedelta(days=2))
    r = res([rule("ORG", ORG, "REQUIRED", grace=7)], new)
    assert r.grace_until == NOW + timedelta(days=5) and not r.enforced(NOW)
    assert r.enforced(NOW + timedelta(days=5))
    assert res([rule("ORG", ORG, "REQUIRED")], subject(joined_at=None)).enforced(NOW)


def test_exception_lifts_until_it_expires_and_only_for_its_person() -> None:
    end = NOW + timedelta(days=3)
    mine = MfaException(uuid.uuid4(), USER, end, "phone lost")
    theirs = MfaException(uuid.uuid4(), uuid.uuid4(), NOW + timedelta(days=9), "x")
    r = res([rule("ORG", ORG, "REQUIRED", grace=0)], exc=(theirs, mine))
    assert r.exception_id == mine.id and not r.enforced(NOW) and r.enforced(end)


def test_subject_from_grants_marks_approvers_and_branches() -> None:
    g = Grant(ORG, "PROJECT", uuid.uuid4(), frozenset({"ipc.certify"}), role_id=ROLE, unit_path="uae.dubai")
    s = subject_from_grants(USER, "MEMBER", [g], NOW)
    assert s.approver and s.unit_paths == {"uae.dubai"} and s.role_ids == {ROLE}
    plain = Grant(ORG, "ORG", ORG, frozenset({"project.read"}), role_id=ROLE)
    assert not subject_from_grants(USER, "MEMBER", [plain], NOW).approver


def test_recent_proof_is_fifteen_minutes_and_never_from_the_future() -> None:
    assert proof_is_recent(NOW - timedelta(minutes=15), NOW)
    assert not proof_is_recent(NOW - timedelta(minutes=16), NOW)
    assert not proof_is_recent(NOW + timedelta(minutes=1), NOW)
    assert not proof_is_recent(None, NOW)


def test_only_totp_ships() -> None:
    check_factors(["totp"])
    with pytest.raises(ShasmiError):
        check_factors(["totp", "webauthn"])


# ---- decide() --------------------------------------------------------------------------------------
def principal(
    aal: str, proved: datetime | None = NOW, *keys: str, mfa_rules: list[MfaRule] | None = None
) -> Principal:
    g = Grant(ORG, "ORG", ORG, frozenset(keys or ("project.read", "org.members.manage")), role_id=ROLE)
    ctx = AccessContext(ip_address("10.0.0.5"), aal, True, False, NOW, factor_verified_at=proved)
    req = res(mfa_rules or []) if mfa_rules is not None else None
    return Principal(ORG, USER, ActorKind.USER, (g,), ctx, mfa=req)


def test_company_rule_blocks_every_key_at_aal1_once_enforced() -> None:
    required, proj = [rule("ORG", ORG, "REQUIRED", grace=0)], Resource(ORG, uuid.uuid4())
    d = decide(principal("aal1", NOW, "project.read", mfa_rules=required), "project.read", proj)
    assert not d.allowed and d.step_up and d.reason == MFA_REQUIRED
    assert decide(principal("aal2", NOW, "project.read", mfa_rules=required), "project.read", proj).allowed
    allowed = decide(principal("aal1", NOW, "project.read", mfa_rules=[]), "project.read", proj)
    assert allowed.allowed


def test_admin_changes_need_aal2_and_a_proof_in_the_last_15_minutes() -> None:
    key, org = "org.members.manage", Resource(ORG)
    assert decide(principal("aal1"), key, org).step_up  # CRITICAL: aal2 even to read
    assert decide(principal("aal2", NOW - timedelta(hours=2)), key, org).allowed  # reads: no 15-minute check
    stale = decide(principal("aal2", NOW - timedelta(minutes=20)), key, org, write=True)
    assert stale.step_up and stale.reason == RECENT_NEEDED
    assert decide(principal("aal2", NOW - timedelta(minutes=5)), key, org, write=True).allowed


def test_project_role_changes_need_a_second_factor() -> None:
    p = principal("aal1", NOW, "project.members.manage")
    r = Resource(ORG, uuid.uuid4())
    assert decide(p, "project.members.manage", r).allowed  # reading the members list
    assert decide(p, "project.members.manage", r, write=True).step_up


# ---- Supabase amr claim ----------------------------------------------------------------------------
def test_amr_methods_and_newest_timestamp_capped_at_iat() -> None:
    iat = int(NOW.timestamp())
    methods, at, factor = _amr(
        [{"method": "totp", "timestamp": iat - 3600}, {"method": "password", "timestamp": iat - 60}], iat
    )
    assert methods == ("totp", "password") and at == NOW - timedelta(seconds=60)
    assert factor == NOW - timedelta(seconds=3600)  # the code's time, not the newer password's
    assert _amr([{"method": "totp", "timestamp": iat + 999}], iat)[2] == NOW  # future stamp: capped
    assert _amr([{"method": "password", "timestamp": iat}], iat)[2] is None  # a password is no factor
    assert _amr("junk", iat) == ((), NOW, None)


def test_password_alone_never_counts_and_the_window_is_the_companys() -> None:
    key, org = "org.members.manage", Resource(ORG)
    no_code = decide(principal("aal2", None), key, org, write=True)  # aal2 but no code entered
    assert no_code.step_up and no_code.reason == RECENT_NEEDED
    p = principal("aal2", NOW - timedelta(minutes=20))
    thirty = replace(p, mfa=resolve([], (), subject(), MfaOrg(ORG, step_up_minutes=30)))
    assert decide(thirty, key, org, write=True).allowed
    five = replace(p, mfa=resolve([], (), subject(), MfaOrg(ORG, step_up_minutes=1)))  # clamped to 5
    assert five.mfa is not None and five.mfa.step_up_window == timedelta(minutes=5)
    assert decide(five, key, org, write=True).step_up


def test_trusted_device_lifts_the_company_rule_but_not_admin_or_approvals() -> None:
    required = [rule("ORG", ORG, "REQUIRED", grace=0)]
    p = principal("aal1", None, "project.read", "org.members.manage", mfa_rules=required)
    trusted = replace(p, context=replace(p.context, mfa_trusted=True))
    proj = Resource(ORG, uuid.uuid4())
    assert not decide(p, "project.read", proj).allowed
    assert decide(trusted, "project.read", proj).allowed
    assert decide(trusted, "org.members.manage", Resource(ORG)).step_up
