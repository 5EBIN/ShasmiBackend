"""The outbox relay on real Postgres (migration 0021): events go to their topic's handler in the order
they were written, across orgs; a failing handler rolls its mark back so the event is sent again and
later events wait; topics without a handler stay queued; only the worker login can take events."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import ProgrammingError

from shasmi.platform import jobs
from shasmi.platform.db.engine import make_sessions
from shasmi.platform.uow import Runtime
from shasmi.ports.fakes import FakeClock

from .conftest import World

T0 = datetime(2026, 12, 26, 6, 0, tzinfo=UTC)


def _emit(world: World, topic: str, n: int, at: datetime) -> uuid.UUID:
    eid = uuid.uuid4()
    sql = ("INSERT INTO outbox (id, org_id, topic, payload, created_at) "
           "VALUES (:i, :o, :t, CAST(:p AS jsonb), :a)")  # fmt: skip
    world.sql(sql, i=eid, o=world.org, t=topic, p=f'{{"n": {n}}}', a=at)
    return eid


def _pending(world: World) -> set[uuid.UUID]:
    with world.admin.connect() as c:
        rows = c.execute(text("SELECT id FROM shasmi.outbox WHERE org_id = :o AND published_at IS NULL"),
                         {"o": world.org}).all()  # fmt: skip
    return {r.id for r in rows}


@pytest.fixture
def relay_rt(worker_engine: Engine, clock: FakeClock) -> Runtime:
    return Runtime(make_sessions(worker_engine), clock)


def _other(world: World) -> World:
    w = World(world.admin)
    w.sql("INSERT INTO orgs (id, name, currency, slug) VALUES (:o, 'it org 2', 'AED', :s)", o=w.org, s=w.slug)
    return w


def test_events_go_out_in_order_across_orgs_and_unhandled_topics_stay(
    world: World, relay_rt: Runtime
) -> None:
    other = _other(world)
    a1 = _emit(world, "it.a", 1, T0)
    b1 = _emit(other, "it.a", 2, T0 + timedelta(seconds=1))
    keep = _emit(world, "it.unhandled", 3, T0 + timedelta(seconds=2))
    a2 = _emit(world, "it.a", 4, T0 + timedelta(seconds=3))
    seen: list[tuple[Any, Any, Any]] = []
    out = jobs.relay_outbox(relay_rt, {"it.a": lambda e: seen.append((e.id, e.org_id, e.payload["n"]))})
    mine = [s for s in seen if s[0] in {a1, b1, a2}]  # other tests may leave events of this topic
    assert mine == [(a1, world.org, 1), (b1, other.org, 2), (a2, world.org, 4)]
    assert out["SENT"] >= 3
    assert _pending(world) == {keep} and _pending(other) == set()
    assert jobs.relay_outbox(relay_rt, {"it.a": seen.append}) == {}  # nothing is sent twice


def test_a_failing_handler_rolls_back_and_the_event_is_sent_again(world: World, relay_rt: Runtime) -> None:
    e1 = _emit(world, "it.f", 1, T0)
    e2 = _emit(world, "it.f", 2, T0 + timedelta(seconds=1))
    e3 = _emit(world, "it.f", 3, T0 + timedelta(seconds=2))
    seen: list[uuid.UUID] = []

    def flaky(e: jobs.OutboxEvent) -> None:
        if e.id == e2 and e2 not in seen:
            seen.append(e.id)
            raise RuntimeError("smtp down")
        seen.append(e.id)

    with pytest.raises(RuntimeError):
        jobs.relay_outbox(relay_rt, {"it.f": flaky})
    assert _pending(world) >= {e2, e3} and e1 not in _pending(world)  # e3 waits behind e2: order holds
    jobs.relay_outbox(relay_rt, {"it.f": flaky})
    assert [s for s in seen if s in {e1, e2, e3}] == [e1, e2, e2, e3]  # e2 at least once, then e3
    assert not _pending(world) & {e1, e2, e3}


def test_only_the_worker_login_takes_events(world: World, app_engine: Engine, worker_engine: Engine) -> None:
    _emit(world, "it.p", 1, T0)
    with app_engine.connect() as c, pytest.raises(ProgrammingError, match="permission denied"):
        c.execute(text("SELECT * FROM shasmi_priv.outbox_take(ARRAY['it.p'], 1, now())"))
    with worker_engine.connect() as c:  # no org bound: the table itself shows the worker nothing
        assert c.execute(text("SELECT count(*) FROM shasmi.outbox")).scalar_one() == 0
