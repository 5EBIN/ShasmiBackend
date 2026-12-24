"""AcceptSuggestion on real Postgres: the proposal runs through the bus as the person accepting it."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.ml.suggestions import AcceptSuggestion, InMemorySuggestionStore, Status, Suggestion, accept
from shasmi.platform.uow import Runtime

from .conftest import World, caller
from .test_sync import BUS, PERM, project


@pytest.fixture
def env(world: World) -> tuple[World, uuid.UUID, InMemorySuggestionStore]:
    world.user("qs")
    world.user("viewer")
    world.role("RAISE", PERM)
    p = world.project("M1")
    world.grant("qs", "RAISE", "PROJECT", p)
    return world, p, InMemorySuggestionStore()


def put(w: World, p: uuid.UUID, store: InMemorySuggestionStore, version: int = 1) -> Suggestion:
    s = Suggestion.model_validate({
        "id": uuid.uuid4(), "org_id": w.org, "project_id": p, "kind": "CLASSIFY_ITEM", "subject_id": None,
        "explanation": "name from the drawing title", "model": "fake-1", "created_at": datetime.now(UTC),
        "proposal": {"type": "project.rename", "version": 1, "project_id": p, "expected_version": version,
                     "payload": {"name": "Suggested"}},
    })  # fmt: skip
    store.put([s])
    return s


def test_accept_runs_the_command_once(
    rt: Runtime, env: tuple[World, uuid.UUID, InMemorySuggestionStore]
) -> None:
    w, p, store = env
    s = put(w, p, store)
    out = accept(
        rt, caller(w, "qs"), BUS, store, AcceptSuggestion(suggestion_id=s.id, client_command_id=uuid.uuid4())
    )
    assert out.status_code == 200
    assert project(w, p) == ("Suggested", 2)
    got = store.get(w.org, s.id)
    assert got is not None and got.status is Status.ACCEPTED and got.decided_by == w.users["qs"]
    with pytest.raises(ShasmiError) as e:
        accept(
            rt,
            caller(w, "qs"),
            BUS,
            store,
            AcceptSuggestion(suggestion_id=s.id, client_command_id=uuid.uuid4()),
        )
    assert e.value.problem_type is ProblemType.CONFLICT_STALE_VERSION
    assert project(w, p) == ("Suggested", 2)


def test_accept_uses_the_persons_permissions(
    rt: Runtime, env: tuple[World, uuid.UUID, InMemorySuggestionStore]
) -> None:
    w, p, store = env
    s = put(w, p, store)
    with pytest.raises(ShasmiError) as e:
        accept(
            rt,
            caller(w, "viewer"),
            BUS,
            store,
            AcceptSuggestion(suggestion_id=s.id, client_command_id=uuid.uuid4()),
        )
    assert e.value.problem_type in {ProblemType.NOT_FOUND, ProblemType.AUTHZ_DENIED}
    assert store.get(w.org, s.id).status is Status.OPEN  # type: ignore[union-attr]


def test_stale_proposal_conflicts(rt: Runtime, env: tuple[World, uuid.UUID, InMemorySuggestionStore]) -> None:
    w, p, store = env
    s = put(w, p, store, version=7)
    with pytest.raises(ShasmiError) as e:
        accept(
            rt,
            caller(w, "qs"),
            BUS,
            store,
            AcceptSuggestion(suggestion_id=s.id, client_command_id=uuid.uuid4()),
        )
    assert e.value.problem_type is ProblemType.CONFLICT_STALE_VERSION
    assert project(w, p) == ("M1", 1)
