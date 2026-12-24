"""Migration 0008 on real Postgres: suggestions keep floats out, follow project visibility and keep
their decision consistent; devices take a package hash."""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from .conftest import World, as_app

PROPOSAL = {"type": "boq.line.update", "version": 1, "payload": {"rate": "12.50"}}


def _suggest(world: World, project: uuid.UUID, proposal: dict[str, object], **cols: object) -> uuid.UUID:
    sid = uuid.uuid4()
    world.sql(
        "INSERT INTO suggestions (id, org_id, project_id, kind, proposal, explanation, model, status, "
        "decided_by, decided_at, command_id) "
        "VALUES (:id, :o, :p, 'RATE_MATCH', CAST(:j AS jsonb), 'similar', "
        "'m-1', :st, :by, :at, :cmd)",
        id=sid,
        o=world.org,
        p=project,
        j=json.dumps(proposal),
        st=cols.get("status", "OPEN"),
        by=cols.get("decided_by"),
        at=cols.get("decided_at"),
        cmd=cols.get("command_id"),
    )
    return sid


def test_floats_are_refused(world: World) -> None:
    p = world.project("P1")
    _suggest(world, p, PROPOSAL)
    with pytest.raises(DBAPIError):
        _suggest(world, p, {"type": "boq.line.update", "version": 1, "payload": {"rate": 12.5}})


def test_decision_fields_go_together(world: World) -> None:
    p = world.project("P1")
    with pytest.raises(DBAPIError):
        _suggest(world, p, PROPOSAL, status="ACCEPTED")  # no decider, no command


def test_suggestions_follow_project_visibility(world: World, app_engine: Engine) -> None:
    world.user("est")
    world.role("pm", "suggestion.accept")
    p1, p2 = world.project("P1"), world.project("P2")
    world.grant("est", "pm", "PROJECT", p1)
    s1, _ = _suggest(world, p1, PROPOSAL), _suggest(world, p2, PROPOSAL)
    with app_engine.begin() as c:
        as_app(c, world.org, world.users["est"])
        assert {r[0] for r in c.execute(text("SELECT id FROM shasmi.suggestions"))} == {s1}
        with pytest.raises(DBAPIError):
            c.execute(text("DELETE FROM shasmi.suggestions"))  # tombstones only


def test_device_package_hash_is_hex(world: World) -> None:
    u = world.user("est")
    ok, bad = "a" * 64, "not-a-hash"
    for h, fails in ((ok, False), (bad, True)):
        stmt = (
            "INSERT INTO devices (id, org_id, user_id, public_key, last_online_at, grace_until, "
            "last_package_sha256) VALUES (:id, :o, :u, '\\x00', now(), now(), :h)"
        )
        if fails:
            with pytest.raises(DBAPIError):
                world.sql(stmt, id=uuid.uuid4(), o=world.org, u=u, h=h)
        else:
            world.sql(stmt, id=uuid.uuid4(), o=world.org, u=u, h=h)
