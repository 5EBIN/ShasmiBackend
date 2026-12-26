"""Role templates default takeoff access (0027): internal roles that edit quantities measure, internal
roles that read projects see takeoff, external roles get neither."""

from __future__ import annotations

from shasmi.modules.admin.templates import TEMPLATES

BY_KEY = {t.key: set(t.permissions) for t in TEMPLATES}


def test_estimating_roles_measure_and_see() -> None:
    for key in ("ESTIMATION_MANAGER", "ESTIMATOR", "QS"):
        assert {"takeoff.edit", "takeoff.read"} <= BY_KEY[key], key


def test_other_internal_project_roles_only_see() -> None:
    for key in ("DIRECTOR", "COMMERCIAL_MANAGER", "PROCUREMENT", "PLANNER", "SITE_QS", "VIEWER", "FINANCE"):
        assert "takeoff.read" in BY_KEY[key] and "takeoff.edit" not in BY_KEY[key], key


def test_external_roles_get_no_takeoff() -> None:
    for t in TEMPLATES:
        if t.audience == "EXTERNAL":
            assert not {"takeoff.edit", "takeoff.read"} & set(t.permissions), t.key
