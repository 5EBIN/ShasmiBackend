"""A signed-in HTTP client for the /v1 routes on real Postgres (fixtures in conftest)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI
from starlette.testclient import TestClient

from shasmi.api.app import create_app
from shasmi.platform.http import HttpSettings, Platform
from shasmi.platform.sessions import SessionStore
from shasmi.platform.uow import Runtime
from shasmi.ports.protocols import VerifiedIdentity

from .conftest import World

SECRET = b"t4-integration-secret-0123456789abcdef"


def make_app(rt: Runtime) -> FastAPI:
    return create_app(platform=Platform(rt, SessionStore(rt.sessions, rt.clock), HttpSettings(SECRET)))


class Api:
    """One user's session against the app; writes carry CSRF and a fresh Idempotency-Key."""

    def __init__(self, app: FastAPI, world: World, name: str, aal: str = "aal1") -> None:
        self.org = world.org
        self.client = TestClient(app, base_url="https://testserver")
        token = f"tok.{uuid.uuid4().hex}.{name}"
        ident = VerifiedIdentity(
            f"sub-{world.users[name]}", f"{name}@it.test", "idp", aal, datetime.now(UTC) + timedelta(hours=1)
        )
        app.state.adapters.identity.issue(token, ident)
        r = self.client.post(
            "/v1/session",
            json={"access_token": token, "company": world.slug},
            headers={"Idempotency-Key": "s"},
        )
        assert r.status_code == 201, r.text
        self.csrf = r.json()["csrf_token"]

    def url(self, path: str) -> str:
        return f"/v1/orgs/{self.org}{path}"

    def _h(self, key: str | None = None, version: int | None = None) -> dict[str, str]:
        h = {"X-CSRF-Token": self.csrf, "Idempotency-Key": key or uuid.uuid4().hex}
        if version is not None:
            h["If-Match"] = f'"{version}"'
        return h

    def get(self, path: str, **params: Any) -> Any:
        return self.client.get(self.url(path), params=params)

    def post(self, path: str, body: Any = None, key: str | None = None) -> Any:
        return self.client.post(self.url(path), json=body, headers=self._h(key))

    def patch(self, path: str, body: Any, version: int | None) -> Any:
        h = self._h(version=version) | {"Content-Type": "application/merge-patch+json"}
        return self.client.patch(self.url(path), json=body, headers=h)

    def delete(self, path: str, version: int | None) -> Any:
        return self.client.delete(self.url(path), headers=self._h(version=version))


ALL_EDIT = (
    "project.read", "project.create", "project.edit", "project.archive", "boq.structure.edit", "boq.qty.edit",
    "boq.rate.edit", "ra.edit", "markup.edit", "cost.net.read", "margin.read", "estimate.prepare",
)  # fmt: skip


def estimator(world: World, name: str = "est", *perms: str) -> str:
    """A user with an ORG-wide estimator role (every edit key, no lock approval)."""
    world.user(name)
    world.role(name.upper(), *(perms or ALL_EDIT))
    world.grant(name, name.upper(), "ORG", world.org)
    return name
