"""Every Sprint 1 module exists, and each facade names only catalogue keys."""

from __future__ import annotations

import importlib

from shasmi.platform.authz.catalogue import PERMISSIONS

BUILT = ("projects", "boq", "library", "ra", "approvals", "revisions")
FACADES = ("procurement", "post_contract", "takeoff", "schedule", "reports", "admin")


def test_modules_and_facade_keys() -> None:
    for name in BUILT:
        assert hasattr(importlib.import_module(f"shasmi.modules.{name}.commands"), "register")
    for name in FACADES:
        facade = importlib.import_module(f"shasmi.modules.{name}").FACADE
        assert facade.summary and set(facade.keys) <= set(PERMISSIONS), name
