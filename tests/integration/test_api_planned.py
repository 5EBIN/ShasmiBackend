"""Planned routes on real Postgres (Sprint 2 S0, Sprint 3 T0): a caller holding exactly the route's key gets
501 problem+json (the contract is live, the handler is not), and a project viewer without it gets 403
before any 501. CRITICAL keys need a multi-factor session. Routes and bodies come from the OpenAPI
document itself, so every new x-shasmi-stub operation is covered without listing it here.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable, Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute

from shasmi.platform.authz.catalogue import PERMISSIONS
from shasmi.platform.uow import Runtime

from .api_kit import Api, make_app
from .conftest import World

NOT_BUILT = "https://shasmi.app/errors/not-implemented"
_STRINGS = {  # a valid value for each constrained string pattern used in request bodies and queries
    r"^[A-Z]{3}$": "AED",
    r"^\d{4}-(0[1-9]|1[0-2])$": "2027-01",
    r"^#[0-9a-fA-F]{6}$": "#336699",
    r"^[a-z][a-z0-9_.]{2,60}$": "ipc.certified",
    r"^[^/\\]+\.pdf$": "plan.pdf",
    r"^[^/\\]+\.(dwg|ifc)$": "model.ifc",
}


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


def _routes(routes: Iterable[Any]) -> Iterator[Any]:
    for r in routes:
        inner = getattr(r, "original_router", None)
        yield from _routes(inner.routes) if inner is not None else (r,)


def _keys(app: FastAPI) -> dict[tuple[str, str], str]:
    """(method, path) -> the catalogue key the route checks."""
    out = {}
    for route in _routes(app.routes):
        if not isinstance(route, APIRoute):
            continue
        for dep in route.dependant.dependencies:
            key = getattr(dep.call, "__shasmi_permission__", None)
            if key:
                out |= {(m.lower(), route.path): str(key) for m in route.methods}
    return out


def _example(schema: dict[str, Any], defs: dict[str, Any]) -> Any:
    """The smallest value that validates against `schema` (enough for these request models)."""
    if "$ref" in schema:
        return _example(defs[schema["$ref"].rsplit("/", 1)[1]], defs)
    if "anyOf" in schema:
        return _example(next(s for s in schema["anyOf"] if s.get("type") != "null"), defs)
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "object":
        props = schema.get("properties", {})
        return {k: _example(props[k], defs) for k in schema.get("required", [])}
    if kind == "array":
        return [_example(schema["items"], defs) for _ in range(schema.get("minItems", 0))]
    if kind == "integer":
        return max(schema.get("minimum", 1), 1)
    if kind == "boolean":
        return False
    fmt = schema.get("format")
    if fmt == "uuid":
        return str(uuid.uuid4())
    if fmt == "date":
        return "2027-01-31"
    if fmt == "decimal":
        return "1"
    if "pattern" in schema:
        return _STRINGS[schema["pattern"]]
    return "x" * max(schema.get("minLength", 1), 1)


def _planned(app: FastAPI) -> Iterator[tuple[str, str, dict[str, Any]]]:
    for path, ops in app.openapi()["paths"].items():
        for method, op in ops.items():
            if "x-shasmi-stub" in op:
                yield method, path, op


def _send(api: Api, method: str, path: str, op: dict[str, Any], defs: dict[str, Any], pid: str) -> Any:
    url = re.sub(r"\{[a-z_]+\}", lambda m: pid if m.group() == "{project_id}" else str(uuid.uuid4()), path)
    url = url.split("/orgs/", 1)[1].split("/", 1)[1]  # Api.url adds /v1/orgs/{org}
    query = {
        p["name"]: _example(p["schema"], defs)
        for p in op.get("parameters", [])
        if p["in"] == "query" and p.get("required")
    }
    content = op.get("requestBody", {}).get("content", {})
    h = api._h(version=1)
    if "application/octet-stream" in content:
        h |= {"Content-Type": "application/octet-stream"}
        return api.client.request(method, api.url("/" + url), content=b"%PDF-1.7 x", params=query, headers=h)
    body = None
    if content:
        body = _example(next(iter(content.values()))["schema"], defs)
    if method == "patch":
        h |= {"Content-Type": "application/merge-patch+json"}
    if method == "get":
        return api.client.get(api.url("/" + url), params=query)
    return api.client.request(method, api.url("/" + url), json=body, params=query, headers=h)


def test_planned_routes_answer_501_after_their_check(world: World, app: FastAPI) -> None:
    pid = str(world.project("P-1"))
    world.user("viewer")
    world.role("VIEW", "project.read")
    world.grant("viewer", "VIEW", "ORG", world.org)
    viewer = Api(app, world, "viewer")
    defs = app.openapi()["components"]["schemas"]
    keys = _keys(app)
    callers: dict[str, Api] = {}
    planned = list(_planned(app))
    assert (
        len(planned) == 35
    )  # Sprint 3 T0 made 97; T1 built 5, T10 18, T2 20, T4 17, T7 2; each takes its own off
    for method, path, op in planned:
        key = keys[(method, path)]
        if key not in callers:
            name = "k_" + key.replace(".", "_")
            world.user(name)
            world.role(name.upper(), key)
            world.grant(name, name.upper(), "ORG", world.org)
            callers[key] = Api(app, world, name, "aal2" if PERMISSIONS[key].tier == "CRITICAL" else "aal1")
        r = _send(callers[key], method, path, op, defs, pid)
        assert r.status_code == 501, (method, path, r.text)
        assert r.headers["content-type"].startswith("application/problem+json")
        assert r.json()["type"] == NOT_BUILT
        if key != "project.read":
            denied = _send(viewer, method, path, op, defs, pid)
            assert denied.status_code == 403, (method, path, denied.text)
