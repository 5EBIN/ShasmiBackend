"""Whole-command retry on serialization failure and deadlock; ids are UUIDv7."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy.exc import DBAPIError

from shasmi.platform import uow as uow_mod
from shasmi.platform.ids import new_id
from shasmi.platform.uow import Caller, Runtime, transaction
from shasmi.ports.fakes import FakeClock


class _Orig(Exception):
    def __init__(self, sqlstate: str) -> None:
        super().__init__(sqlstate)
        self.sqlstate = sqlstate


class _FakeUoW:
    def __init__(self, rt: Any, caller: Any) -> None: ...
    def __enter__(self) -> _FakeUoW:
        return self

    def __exit__(self, *a: object) -> None: ...


@pytest.mark.parametrize(
    ("state", "calls", "raises"), [("40001", 3, True), ("40P01", 3, True), ("23505", 1, True)]
)
def test_retries_only_serialization_and_deadlock(
    monkeypatch: pytest.MonkeyPatch, state: str, calls: int, raises: bool
) -> None:
    monkeypatch.setattr(uow_mod, "UnitOfWork", _FakeUoW)
    monkeypatch.setattr(uow_mod, "_sleep", lambda s: None)
    n = {"calls": 0}

    def fn(u: Any) -> None:
        n["calls"] += 1
        raise DBAPIError("stmt", {}, _Orig(state))

    rt = Runtime(sessions=None, clock=FakeClock())  # type: ignore[arg-type]
    with pytest.raises(DBAPIError):
        transaction(rt, Caller(uuid.uuid4(), uuid.uuid4()), fn)
    assert n["calls"] == calls


def test_retry_then_success(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(uow_mod, "UnitOfWork", _FakeUoW)
    monkeypatch.setattr(uow_mod, "_sleep", lambda s: None)
    n = {"calls": 0}

    def fn(u: Any) -> str:
        n["calls"] += 1
        if n["calls"] < 2:
            raise DBAPIError("stmt", {}, _Orig("40001"))
        return "ok"

    rt = Runtime(sessions=None, clock=FakeClock())  # type: ignore[arg-type]
    assert transaction(rt, Caller(uuid.uuid4(), uuid.uuid4()), fn) == "ok"


def test_new_id_is_v7_and_time_ordered() -> None:
    a, b = new_id(1_000), new_id(2_000)
    assert a.version == 7 and a.variant == uuid.RFC_4122
    assert a < b and (a.int >> 80) == 1_000
