"""Sprint 2 S0 planned routes on real Postgres: a caller with the route's key gets 501 problem+json (the
contract is live, the handler is not), and a caller without it gets 403 before any 501."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi import FastAPI

from shasmi.platform.uow import Runtime

from .api_kit import ALL_EDIT, Api, estimator, make_app
from .conftest import World
from .test_api_boq import Boq

X = str(uuid.uuid4())
NOT_BUILT = "https://shasmi.app/errors/not-implemented"


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


def _calls(b: Boq, item: str) -> list[tuple[str, str, Any, dict[str, str]]]:
    """(method, path, json body, query) for every planned route."""
    x, p, ws = X, b.p, f"{b.p}/items/{item}/worksheet"
    mapping = [{"column": "A", "field": "REF"}]
    return [
        ("post", f"{p}/revisions", {"label": "Rev 1"}, {}),
        ("get", f"{p}/revisions", None, {}),
        ("get", f"{p}/revisions/{x}", None, {}),
        ("get", f"{p}/revisions/{x}/diff", None, {"against": x}),
        ("post", f"{p}/recalculations", {}, {}),
        ("get", f"{p}/jobs/{x}", None, {}),
        ("post", f"{p}/template/apply", {}, {}),
        ("post", "/library/promotions", {"project_id": b.pid, "resource_id": x}, {}),
        ("get", "/library/promotions", None, {}),
        ("get", f"/library/promotions/{x}", None, {}),
        ("post", f"/library/promotions/{x}/approve", {}, {}),
        ("post", f"/library/promotions/{x}/reject", {"reason": "rate too low"}, {}),
        ("post", f"{ws}/simulate", {"lines": []}, {}),
        ("post", f"{ws}/copy", {"from_node_id": x}, {}),
        ("get", f"{p}/rate-analyses", None, {}),
        ("post", f"{p}/imports", b"PK", {"file_name": "boq.xlsx"}),
        ("get", f"{p}/imports/{x}", None, {}),
        ("post", f"{p}/imports/{x}/apply", {"sheet": "Bill 1", "mapping": mapping}, {}),
        ("post", f"{p}/exports", {"report": "BOQ", "format": "XLSX"}, {}),
        ("post", f"{p}/prints", {"report": "BOQ"}, {}),
        ("get", f"{p}/jobs/{x}/file", None, {}),
    ]


def _viewer_ok(method: str, path: str) -> bool:
    """Routes that need only project.read: revision, job and file reads, exports and prints."""
    reads = method == "get" and not any(k in path for k in ("rate-analyses", "imports", "promotions"))
    return reads or path.endswith(("/exports", "/prints"))


def _send(api: Api, method: str, path: str, body: Any, query: dict[str, str]) -> Any:
    if method == "get":
        return api.get(path, **query)
    h = api._h()
    if isinstance(body, bytes):
        h |= {"Content-Type": "application/octet-stream"}
        return api.client.post(api.url(path), content=body, params=query, headers=h)
    return api.client.post(api.url(path), json=body, params=query, headers=h)


def test_planned_routes_answer_501_after_their_check(world: World, app: FastAPI) -> None:
    estimator(world, "est", *ALL_EDIT, "library.rate.propose")
    for name, role, key in (("viewer", "VIEW", "project.read"), ("lib", "LIBRARY", "library.rate.approve")):
        world.user(name)
        world.role(role, key)
        world.grant(name, role, "ORG", world.org)
    b = Boq(Api(app, world, "est"))
    approver = Api(app, world, "lib", aal="aal2")
    item = b.child(b.bill()["id"])["id"]
    viewer = Api(app, world, "viewer")
    calls = _calls(b, item)
    assert len(calls) == 21
    for method, path, body, query in calls:
        r = _send(approver if path.endswith(("/approve", "/reject")) else b.api, method, path, body, query)
        assert r.status_code == 501, (method, path, r.text)
        assert r.headers["content-type"].startswith("application/problem+json")
        assert r.json()["type"] == NOT_BUILT
        if not _viewer_ok(method, path):
            denied = _send(viewer, method, path, body, query)
            assert denied.status_code == 403, (method, path, denied.text)
