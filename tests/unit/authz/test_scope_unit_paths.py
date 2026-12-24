"""Grants on projects carry their project's unit path, so UNIT grants above them are seen to cover them."""

import uuid

import pytest

from shasmi.core.problems import ShasmiError
from shasmi.platform.authz.admin import check_grantable, check_sod, overlaps, scope_resource
from shasmi.platform.authz.grants import Grant

ORG, P, PKG = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


def g(
    kind: str, sid: uuid.UUID, *keys: str, path: str | None = None, project: uuid.UUID | None = None
) -> Grant:
    return Grant(ORG, kind, sid, frozenset(keys), unit_path=path, scope_project_id=project)  # type: ignore[arg-type]


def test_scope_resource_keeps_the_unit_path() -> None:
    r = scope_resource(g("PACKAGE", PKG, "x", path="uae.dxb", project=P))
    assert (r.project_id, r.package_id, r.unit_path) == (P, PKG, "uae.dxb")


def test_unit_grantor_can_grant_on_a_project_below_it_only() -> None:
    head = [g("UNIT", uuid.uuid4(), "variation.raise", path="uae.dxb")]
    check_grantable(head, g("PROJECT", P, "variation.raise", path="uae.dxb.mep"))
    with pytest.raises(ShasmiError):
        check_grantable(head, g("PROJECT", P, "variation.raise", path="uae.auh"))
    with pytest.raises(ShasmiError):
        check_grantable(head, g("PROJECT", P, "variation.raise"))  # unknown unit: not covered


def test_overlap_uses_unit_paths_and_stays_conservative_without_them() -> None:
    unit = g("UNIT", uuid.uuid4(), "ipc.prepare", path="uae.dxb")
    assert overlaps(unit, g("PROJECT", P, "ipc.certify", path="uae.dxb"))
    assert not overlaps(unit, g("PROJECT", P, "ipc.certify", path="uae.auh"))
    assert overlaps(unit, g("PROJECT", P, "ipc.certify"))  # path unknown: assume overlap (SoD)
    with pytest.raises(ShasmiError):
        check_sod([unit], g("PROJECT", P, "ipc.certify", path="uae.dxb.mep"))
    check_sod([unit], g("PROJECT", P, "ipc.certify", path="uae.auh"))
