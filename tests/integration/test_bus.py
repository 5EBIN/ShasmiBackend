"""Command bus on real Postgres: one transaction, audit chain, idempotency, outbox, jobs."""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from shasmi.adapters.db import audit_repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform import audit, jobs
from shasmi.platform.audit import CLOUD_CHAIN, ChainBreak
from shasmi.platform.authz.decide import Decision
from shasmi.platform.bus import (
    CommandBus,
    CommandResult,
    DispatchOptions,
    IdempotentRequest,
    Outcome,
    expect_version,
)
from shasmi.platform.db.engine import make_sessions
from shasmi.platform.envelope import Command, Event
from shasmi.platform.idempotency import request_hash
from shasmi.platform.uow import Runtime, UnitOfWork, transaction
from shasmi.ports.fakes import FakeClock

from .conftest import World, caller


def rename(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    row = uow.session.execute(
        text("SELECT version FROM shasmi.projects WHERE id = :p FOR UPDATE"), {"p": cmd.project_id}
    ).one()
    expect_version(row.version, cmd.expected_version)
    uow.session.execute(
        text("UPDATE shasmi.projects SET name = :n, version = version + 1 WHERE id = :p"),
        {"n": cmd.payload["name"], "p": cmd.project_id},
    )
    uow.emit(
        Event(
            topic="project.renamed",
            org_id=cmd.org_id,
            project_id=cmd.project_id,
            caused_by=cmd.client_command_id,
            payload={"name": cmd.payload["name"]},
        )
    )
    if cmd.payload.get("fail"):
        raise ShasmiError(ProblemType.VALIDATION, "boom")
    return CommandResult(
        {"id": str(cmd.project_id), "version": row.version + 1},
        subject_type="project",
        subject_id=cmd.project_id,
    )


BUS = CommandBus()
BUS.register("project.rename", 1, permission="variation.raise", handler=rename)


@pytest.fixture
def setup(world: World) -> tuple[World, uuid.UUID]:
    world.user("qs")
    world.role("RAISE", "variation.raise")
    p = world.project("B1")
    world.grant("qs", "RAISE", "PROJECT", p)
    return world, p


def cmd(world: World, p: uuid.UUID, version: int = 1, **payload: object) -> Command:
    return Command(
        type="project.rename",
        version=1,
        client_command_id=uuid.uuid4(),
        org_id=world.org,
        project_id=p,
        expected_version=version,
        issued_at=datetime.now(UTC),
        payload={"name": "New"} | payload,
    )


def count(admin: Engine, table: str, org: uuid.UUID) -> int:
    with admin.connect() as c:
        return int(
            c.execute(text(f"SELECT count(*) FROM shasmi.{table} WHERE org_id = :o"), {"o": org}).scalar()
            or 0
        )


def test_dispatch_writes_change_audit_and_outbox_in_one_transaction(
    setup: tuple[World, uuid.UUID], rt: Runtime
) -> None:
    world, p = setup
    out = BUS.dispatch(rt, caller(world, "qs"), cmd(world, p))
    assert out.body == {"id": str(p), "version": 2}
    assert count(world.admin, "audit_events", world.org) == 1
    assert count(world.admin, "outbox", world.org) == 1
    with pytest.raises(ShasmiError) as e:  # stale version: nothing written
        BUS.dispatch(rt, caller(world, "qs"), cmd(world, p, version=1))
    assert e.value.problem_type is ProblemType.CONFLICT_STALE_VERSION
    with pytest.raises(ShasmiError):  # handler failure after emit: rolled back, outbox untouched
        BUS.dispatch(rt, caller(world, "qs"), cmd(world, p, version=2, fail=True))
    assert count(world.admin, "outbox", world.org) == 1
    assert count(world.admin, "audit_events", world.org) == 1


def test_permission_checked_before_handler(setup: tuple[World, uuid.UUID], rt: Runtime) -> None:
    world, p = setup
    world.user("viewer")
    with pytest.raises(ShasmiError) as e:
        BUS.dispatch(rt, caller(world, "viewer"), cmd(world, p))
    assert e.value.problem_type is ProblemType.NOT_FOUND  # no grant: the project is invisible
    assert count(world.admin, "audit_events", world.org) == 0


def test_idempotency_replay_mismatch_and_in_progress(setup: tuple[World, uuid.UUID], rt: Runtime) -> None:
    world, p = setup
    c = cmd(world, p)
    body = c.model_dump(mode="json")
    idem = IdempotentRequest("k-1", request_hash("POST", "/v1/x", body))
    first = BUS.dispatch(rt, caller(world, "qs"), c, idem)
    again = BUS.dispatch(rt, caller(world, "qs"), c, idem)
    assert again.replayed and again.body == first.body and again.status_code == 200
    assert count(world.admin, "audit_events", world.org) == 1  # nothing applied twice
    other = IdempotentRequest("k-1", request_hash("POST", "/v1/x", body | {"payload": {"name": "Other"}}))
    with pytest.raises(ShasmiError) as e:
        BUS.dispatch(rt, caller(world, "qs"), c, other)
    assert e.value.problem_type is ProblemType.IDEMPOTENCY_MISMATCH

    hold, release = threading.Event(), threading.Event()

    def slow(uow: UnitOfWork, cm: Command, d: Decision) -> CommandResult:
        hold.set()
        release.wait(5)
        return CommandResult({})

    bus = CommandBus()
    bus.register("project.rename", 1, permission="variation.raise", handler=slow)
    c2 = cmd(world, p, version=2)
    idem2 = IdempotentRequest("k-2", b"h")
    t = threading.Thread(target=bus.dispatch, args=(rt, caller(world, "qs"), c2, idem2))
    t.start()
    assert hold.wait(5)
    with pytest.raises(ShasmiError) as e:
        bus.dispatch(rt, caller(world, "qs"), c2, idem2)
    assert e.value.problem_type is ProblemType.IDEMPOTENCY_IN_PROGRESS
    release.set()
    t.join()


def test_idempotency_keys_expire_and_never_cross_users(
    setup: tuple[World, uuid.UUID], rt: Runtime, clock: FakeClock
) -> None:
    world, p = setup
    world.user("qs2")
    world.grant("qs2", "RAISE", "PROJECT", p)
    idem = IdempotentRequest("shared", b"same")
    BUS.dispatch(rt, caller(world, "qs"), cmd(world, p, 1), idem)
    assert not BUS.dispatch(rt, caller(world, "qs2"), cmd(world, p, 2), idem).replayed  # another user's key
    clock.advance(timedelta(hours=25))
    assert not BUS.dispatch(rt, caller(world, "qs"), cmd(world, p, 3), idem).replayed  # expired


def test_audit_chain_verifies_and_detects_tampering(setup: tuple[World, uuid.UUID], rt: Runtime) -> None:
    world, p = setup
    for v in range(1, 5):
        BUS.dispatch(rt, caller(world, "qs"), cmd(world, p, v))
    with world.admin.begin() as c:
        s = Session(bind=c)
        rows = audit_repo.audit_rows(s, world.org, CLOUD_CHAIN)
        assert audit.verify(rows) == 4
        c.execute(
            text(
                "UPDATE shasmi.audit_events SET detail = detail || CAST(:x AS jsonb) "
                "WHERE org_id = :o "
                "AND prev_hash IS NULL"
            ),
            {"o": world.org, "x": '{"x": 1}'},
        )
        with pytest.raises(ChainBreak):
            audit.verify(audit_repo.audit_rows(s, world.org, CLOUD_CHAIN))
        c.rollback()


def test_audit_appends_are_serialised(setup: tuple[World, uuid.UUID], rt: Runtime) -> None:
    """Parallel commands never fork the chain (advisory lock + fork guard)."""
    world, _ = setup
    errors: list[BaseException] = []

    def one() -> None:
        def note(uow: UnitOfWork) -> None:
            uow.audit(audit.AuditEntry("system.note", caller(world, "qs").kind, world.users["qs"]))
            uow.commit()

        try:
            transaction(rt, caller(world, "qs"), note)
        except BaseException as e:
            errors.append(e)

    ts = [threading.Thread(target=one) for _ in range(6)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors
    with world.admin.connect() as c:
        assert audit.verify(audit_repo.audit_rows(Session(bind=c), world.org, CLOUD_CHAIN)) == 6


def test_outbox_relay_publishes_once(setup: tuple[World, uuid.UUID], rt: Runtime) -> None:
    world, p = setup
    BUS.dispatch(rt, caller(world, "qs"), cmd(world, p, 1))
    BUS.dispatch(rt, caller(world, "qs"), cmd(world, p, 2))
    seen: list[str] = []

    def relay(uow: UnitOfWork) -> int:
        n = jobs.publish_outbox(uow, lambda topic, payload: seen.append(topic))
        uow.commit()
        return n

    assert transaction(rt, caller(world, "qs"), relay) == 2
    assert transaction(rt, caller(world, "qs"), relay) == 0
    assert seen == ["project.renamed", "project.renamed"]


def test_jobs_run_only_after_commit_and_recheck_permission(
    setup: tuple[World, uuid.UUID], rt: Runtime
) -> None:
    world, p = setup

    def queue(uow: UnitOfWork, commit: bool) -> None:
        uow.enqueue("recalc", {"x": 1}, project_id=p)
        if commit:
            uow.commit()

    transaction(rt, caller(world, "qs"), lambda u: queue(u, False))
    assert count(world.admin, "jobs", world.org) == 0
    transaction(rt, caller(world, "qs"), lambda u: queue(u, True))
    transaction(rt, caller(world, "qs"), lambda u: queue(u, True))

    def work(uow: UnitOfWork) -> str:
        job = jobs.claim(uow)
        assert job is not None and job.kind == "recalc" and job.payload == {"x": 1}
        status = jobs.run_claimed(uow, job, "variation.raise", lambda u, j: "org/x/result.csv")
        uow.commit()
        return status

    assert transaction(rt, caller(world, "qs"), work) == "DONE"
    world.sql("UPDATE role_assignments SET revoked_at = now() WHERE user_id = :u", u=world.users["qs"])
    world.role("SEE", "cost.net.read")
    world.grant("qs", "SEE", "PROJECT", p)  # still sees the project, lost the key
    assert transaction(rt, caller(world, "qs"), work) == "FAILED"
    with world.admin.connect() as c:
        rows = c.execute(
            text("SELECT status, last_error FROM shasmi.jobs WHERE org_id = :o ORDER BY status"),
            {"o": world.org},
        ).all()
    assert [r.status for r in rows] == ["DONE", "FAILED"]


def test_worker_pass_finds_jobs_across_orgs_and_skips_departed_members(
    admin_engine: Engine, worker_engine: Engine, rt: Runtime, clock: FakeClock
) -> None:
    worlds = []
    for _ in range(2):
        w = World(admin_engine)
        w.sql("INSERT INTO orgs (id, name, currency) VALUES (:o, 'w', 'AED')", o=w.org)
        w.sql("INSERT INTO org_settings (org_id) VALUES (:o)", o=w.org)
        w.user("qs")
        w.user("gone")
        w.role("RAISE", "variation.raise")
        p = w.project("J1")
        w.grant("qs", "RAISE", "PROJECT", p)
        w.grant("gone", "RAISE", "PROJECT", p)
        for name, kind in (("qs", "recalc"), ("qs", "mystery"), ("gone", "recalc")):
            transaction(
                rt, caller(w, name), lambda u, k=kind, pp=p: u.enqueue(k, {}, project_id=pp), commit=True
            )
        w.sql("UPDATE org_memberships SET status = 'SUSPENDED' WHERE user_id = :u", u=w.users["gone"])
        worlds.append(w)

    worker = Runtime(make_sessions(worker_engine), clock)
    handlers = {"recalc": jobs.JobHandler("variation.raise", lambda u, j: None)}
    first = jobs.run_due(worker, handlers)
    assert first.get("DONE", 0) + first.get("FAILED", 0) >= 2 and first.get("SKIPPED", 0) == 2
    second = jobs.run_due(worker, handlers)
    with admin_engine.connect() as c:
        rows = c.execute(
            text("SELECT j.org_id, j.kind, j.status FROM shasmi.jobs j WHERE j.org_id = ANY(:o)"),
            {"o": [w.org for w in worlds]},
        ).all()
    done = sorted((r.kind, r.status) for r in rows)
    assert done.count(("recalc", "DONE")) == 2 and done.count(("mystery", "FAILED")) == 2
    assert done.count(("recalc", "QUEUED")) == 2  # departed members' jobs wait for an admin
    assert second.get("SKIPPED", 0) == 2


def test_after_hook_commits_with_the_command_or_not_at_all(
    setup: tuple[World, uuid.UUID], rt: Runtime
) -> None:
    """The crash window T5 worried about: a receipt written after commit could be lost, letting a
    retry without expected_version apply twice. The hook runs inside the command's transaction, so
    the receipt and the command commit together, or neither does."""
    world, p = setup
    seen: list[int] = []

    def receipt(uow: UnitOfWork, out: Outcome) -> None:
        seen.append(out.status_code)
        uow.audit(audit.AuditEntry("sync.receipt", caller(world, "qs").kind, world.users["qs"]))

    def crash(uow: UnitOfWork, out: Outcome) -> None:
        raise RuntimeError("process died before the receipt")

    c1 = cmd(world, p, 1)
    with pytest.raises(RuntimeError):
        BUS.dispatch_with(rt, caller(world, "qs"), c1, DispatchOptions(IdempotentRequest("r-1", b"h"), crash))
    assert count(world.admin, "audit_events", world.org) == 0  # nothing applied, nothing to replay
    with world.admin.connect() as c:
        assert c.execute(text("SELECT version FROM shasmi.projects WHERE id = :p"), {"p": p}).scalar() == 1

    out = BUS.dispatch_with(
        rt, caller(world, "qs"), c1, DispatchOptions(IdempotentRequest("r-1", b"h"), receipt)
    )
    assert out.status_code == 200 and seen == [200]
    assert count(world.admin, "audit_events", world.org) == 2  # command + receipt, one transaction
    again = BUS.dispatch_with(
        rt, caller(world, "qs"), c1, DispatchOptions(IdempotentRequest("r-1", b"h"), receipt)
    )
    assert again.replayed and seen == [200]  # replay applies nothing and writes no second receipt
