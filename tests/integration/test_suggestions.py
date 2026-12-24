"""Suggestions on real Postgres: stored, accepted through the bus in one transaction, dismissed."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import text

from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.ml.suggestions import (
    PERMISSION,
    AcceptSuggestion,
    Status,
    Suggestion,
    accept,
    dismiss,
    open_for,
    propose,
)
from shasmi.platform.uow import Runtime

from .conftest import World, caller
from .test_sync import BUS, PERM, project


@pytest.fixture
def env(world: World) -> tuple[World, uuid.UUID]:
    for name in ("qs", "editor", "viewer"):
        world.user(name)
    world.role("QS", PERM, PERMISSION)
    world.role("EDIT", PERM)
    p = world.project("M1")
    world.grant("qs", "QS", "PROJECT", p)
    world.grant("editor", "EDIT", "PROJECT", p)
    return world, p


def put(rt: Runtime, w: World, p: uuid.UUID, version: int = 1) -> Suggestion:
    s = Suggestion.model_validate({
        "id": uuid.uuid4(), "org_id": w.org, "project_id": p, "kind": "CLASSIFY_ITEM", "subject_id": None,
        "explanation": "name from the drawing title", "model": "fake-1", "score": "0.8",
        "created_at": datetime.now(UTC),
        "proposal": {"type": "project.rename", "version": 1, "project_id": p, "expected_version": version,
                     "payload": {"name": "Suggested"}},
    })  # fmt: skip
    propose(rt, caller(w, "qs"), [s])
    return s


def req(s: Suggestion) -> AcceptSuggestion:
    return AcceptSuggestion(suggestion_id=s.id, client_command_id=uuid.uuid4())


def status(w: World, s: Suggestion) -> str:
    with w.admin.connect() as c:
        return str(
            c.execute(text("SELECT status FROM shasmi.suggestions WHERE id = :i"), {"i": s.id}).scalar()
        )


def test_accept_runs_the_command_once(rt: Runtime, env: tuple[World, uuid.UUID]) -> None:
    w, p = env
    s = put(rt, w, p)
    assert [x.id for x in open_for(rt, caller(w, "qs"), p)] == [s.id]
    assert accept(rt, caller(w, "qs"), BUS, req(s)).status_code == 200
    assert project(w, p) == ("Suggested", 2)
    assert status(w, s) == Status.ACCEPTED
    assert open_for(rt, caller(w, "qs"), p) == []
    with pytest.raises(ShasmiError) as e:
        accept(rt, caller(w, "qs"), BUS, req(s))
    assert e.value.problem_type is ProblemType.CONFLICT_STALE_VERSION
    assert project(w, p) == ("Suggested", 2)


def test_accept_needs_both_keys(rt: Runtime, env: tuple[World, uuid.UUID]) -> None:
    w, p = env
    s = put(rt, w, p)
    with pytest.raises(ShasmiError) as e:  # may edit, may not decide on suggestions
        accept(rt, caller(w, "editor"), BUS, req(s))
    assert e.value.problem_type is ProblemType.AUTHZ_DENIED
    with pytest.raises(ShasmiError) as e:  # no grant at all: hidden
        accept(rt, caller(w, "viewer"), BUS, req(s))
    assert e.value.problem_type is ProblemType.NOT_FOUND
    assert (status(w, s), project(w, p)) == ("OPEN", ("M1", 1))


def test_stale_proposal_rolls_back_and_stays_open(rt: Runtime, env: tuple[World, uuid.UUID]) -> None:
    w, p = env
    s = put(rt, w, p, version=7)
    with pytest.raises(ShasmiError) as e:
        accept(rt, caller(w, "qs"), BUS, req(s))
    assert e.value.problem_type is ProblemType.CONFLICT_STALE_VERSION
    assert (status(w, s), project(w, p)) == ("OPEN", ("M1", 1))


def test_dismiss(rt: Runtime, env: tuple[World, uuid.UUID]) -> None:
    w, p = env
    s = put(rt, w, p)
    dismiss(rt, caller(w, "qs"), s.id)
    assert status(w, s) == Status.DISMISSED
    with pytest.raises(ShasmiError) as e:
        accept(rt, caller(w, "qs"), BUS, req(s))
    assert e.value.problem_type is ProblemType.CONFLICT_STALE_VERSION
    assert project(w, p) == ("M1", 1)


def test_floats_never_reach_the_table(rt: Runtime, env: tuple[World, uuid.UUID]) -> None:
    w, p = env
    with pytest.raises(Exception, match=r"(?i)check|float"):
        w.sql(
            "INSERT INTO suggestions (id, org_id, project_id, kind, proposal, explanation, model) "
            "VALUES (:i, :o, :p, 'RATE_MATCH', CAST(:j AS jsonb), 'x', 'm')",
            i=uuid.uuid4(), o=w.org, p=p, j='{"payload": {"rate": 12.5}}',
        )  # fmt: skip
