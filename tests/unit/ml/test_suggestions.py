"""ML seams without a database: proposals refuse floats, only people decide, fakes satisfy the ports."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.ml.suggestions import (
    FakeSuggester,
    InMemorySuggestionStore,
    Proposal,
    Status,
    SuggesterPort,
    Suggestion,
    SuggestionKind,
    SuggestionStorePort,
    dismiss,
)
from shasmi.platform.envelope import ActorKind
from shasmi.platform.uow import Caller

ORG, PROJECT, USER = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


def suggestion(**kw: object) -> Suggestion:
    base: dict[str, object] = {
        "id": uuid.uuid4(), "org_id": ORG, "project_id": PROJECT, "kind": SuggestionKind.RATE_MATCH,
        "subject_id": None, "explanation": "Same item on tender T-12", "model": "fake-1", "score": "0.91",
        "created_at": datetime(2026, 12, 25, tzinfo=UTC),
        "proposal": {"type": "boq.item.update", "version": 1, "payload": {"rate": Decimal("12.50")}},
    }  # fmt: skip
    return Suggestion.model_validate(base | kw)


def test_fakes_satisfy_ports() -> None:
    assert isinstance(FakeSuggester(), SuggesterPort)
    assert isinstance(InMemorySuggestionStore(), SuggestionStorePort)


def test_proposal_refuses_floats() -> None:
    with pytest.raises(ValidationError):
        Proposal(type="boq.item.update", version=1, payload={"rate": 12.5})
    with pytest.raises(ValidationError):
        Proposal(type="boq.item.update", version=1, payload={"lines": [{"qty": 0.1}]})


def test_score_is_a_decimal_string() -> None:
    assert suggestion().score == Decimal("0.91")
    with pytest.raises(ValidationError):
        suggestion(score=0.91)


def test_suggester_scopes_to_org_and_project() -> None:
    mine, other = suggestion(), suggestion(org_id=uuid.uuid4())
    assert FakeSuggester([mine, other]).suggest(ORG, PROJECT, {}) == [mine]


def test_dismiss_once_and_only_by_a_person() -> None:
    store = InMemorySuggestionStore()
    s = suggestion()
    store.put([s])
    with pytest.raises(ShasmiError) as e:
        dismiss(store, Caller(ORG, USER, kind=ActorKind.AI), s.id)
    assert e.value.problem_type is ProblemType.AUTHZ_DENIED
    assert dismiss(store, Caller(ORG, USER), s.id).status is Status.DISMISSED
    with pytest.raises(ShasmiError) as e:
        dismiss(store, Caller(ORG, USER), s.id)
    assert e.value.problem_type is ProblemType.CONFLICT_STALE_VERSION
    with pytest.raises(ShasmiError) as e:
        dismiss(store, Caller(uuid.uuid4(), USER), s.id)  # another org sees nothing
    assert e.value.problem_type is ProblemType.NOT_FOUND
