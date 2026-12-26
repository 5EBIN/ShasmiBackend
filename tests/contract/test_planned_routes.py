"""Planned routes (Sprint 2 S0, Sprint 3 T0): each is marked with the track that builds it, checks a
catalogue key, and its planned command is not registered yet (so nothing half-built can run through the
bus or sync replay)."""

from __future__ import annotations

import importlib
from collections.abc import Iterable, Iterator
from typing import Any

from fastapi.routing import APIRoute

from shasmi.api.app import create_app
from shasmi.modules.registry import BUS
from shasmi.platform.authz.catalogue import PERMISSIONS

PLANNED_IN = (
    "boq.commands", "library.commands", "ra.commands", "revisions", "reports",
    "procurement", "post_contract", "takeoff", "schedule", "_settings",
)  # fmt: skip
# Sprint 3 T0: the planned routes per track (each track removes its marks as it builds them).
PLANNED = {"T1": 5, "T2": 22, "T3": 29, "T4": 17, "T7": 2, "T9": 4, "T10": 18}


def _permission(route: APIRoute) -> str | None:
    for dep in route.dependant.dependencies:
        key = getattr(dep.call, "__shasmi_permission__", None)
        if key:
            return str(key)
    return None


def _routes(routes: Iterable[Any]) -> Iterator[Any]:
    for r in routes:
        inner = getattr(r, "original_router", None)
        yield from _routes(inner.routes) if inner is not None else (r,)


def test_stub_routes_are_marked_and_checked() -> None:
    app = create_app()
    stubs = {}
    for route in _routes(app.routes):
        if isinstance(route, APIRoute) and route.openapi_extra and "x-shasmi-stub" in route.openapi_extra:
            key = _permission(route)
            assert key in PERMISSIONS, route.path
            stubs[route.name] = route.openapi_extra["x-shasmi-stub"]
    per: dict[str, int] = {}
    for track in stubs.values():
        per[track] = per.get(track, 0) + 1
    assert per == PLANNED


def test_planned_commands_not_registered() -> None:
    registered = {t for t, _ in BUS.registered()}
    planned = [c for m in PLANNED_IN for c in importlib.import_module(f"shasmi.modules.{m}").PLANNED_COMMANDS]
    assert len(planned) == len(set(planned))  # empty once every planned command is built
    assert not registered & set(planned)
