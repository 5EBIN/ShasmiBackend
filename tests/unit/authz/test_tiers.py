"""Org tiers and the grant hierarchy (Sebin, Dec 25): Owner any role, Admin no approval keys they lack,
everyone else only keys they hold there."""

import uuid

import pytest

from shasmi.core.problems import ShasmiError
from shasmi.platform.authz.admin import SOD_PAIRS, check_grantable
from shasmi.platform.authz.catalogue import PERMISSIONS
from shasmi.platform.authz.grants import Grant
from shasmi.platform.authz.tiers import TIER_KEYS, can_manage_tier, grants_anything, tier_audience, tier_grant

ORG, P = uuid.uuid4(), uuid.uuid4()


def test_tier_grants_are_org_wide_admin_keys() -> None:
    owner = tier_grant(ORG, "OWNER")
    assert owner is not None and owner.scope_kind == "ORG" and "support.grant" in owner.permissions
    admin = tier_grant(ORG, "ADMIN")
    assert admin is not None and not admin.permissions & {"support.grant", "org.billing"}
    assert tier_grant(ORG, "MEMBER") is None and tier_grant(ORG, "EXTERNAL") is None
    for keys in TIER_KEYS.values():
        assert keys <= set(PERMISSIONS)
        assert not any(k.endswith((".approve", ".certify", ".lock")) for k in keys)  # no approvals by default


def test_only_owners_touch_owners() -> None:
    assert can_manage_tier("OWNER", "OWNER") and not can_manage_tier("ADMIN", "OWNER")
    assert can_manage_tier("ADMIN", "MEMBER") and grants_anything("OWNER") and not grants_anything("ADMIN")
    assert tier_audience("EXTERNAL") == "EXTERNAL" and tier_audience(None) == "INTERNAL"


def test_grant_hierarchy() -> None:
    new = Grant(ORG, "PROJECT", P, frozenset({"ipc.certify"}), scope_project_id=P)
    check_grantable([], new, top=True)  # Owner
    with pytest.raises(ShasmiError):
        check_grantable([], new, manages_members=True)  # Admin lacks the approval key
    mine = [Grant(ORG, "PROJECT", P, frozenset({"boq.qty.edit"}))]
    check_grantable(mine, Grant(ORG, "PROJECT", P, frozenset({"boq.qty.edit"})))
    with pytest.raises(ShasmiError):
        check_grantable(mine, Grant(ORG, "PROJECT", P, frozenset({"boq.rate.edit"})))  # project admin


def test_estimate_pair_matches_the_seed() -> None:
    assert ("estimate.prepare", "estimate.lock") in SOD_PAIRS
