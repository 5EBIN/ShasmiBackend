"""The CLOUD job path on real services: an export queued over HTTP runs in the worker with Supabase
Storage behind StoragePort, and the API serves the file back from the bucket; jobs queued outside a
command bind the requester (membership and RLS apply); notices find the person's own address.
Needs SHASMI_TEST_DSN and the local Supabase stack."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import Engine, text

from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules.job_registry import job_handlers
from shasmi.platform import jobs
from shasmi.platform.db.engine import make_sessions
from shasmi.platform.jobs import TransactionalJobQueue
from shasmi.platform.uow import Runtime
from shasmi.ports.fakes import FakeClock
from shasmi.profiles.cloud import _recipient

from .api_kit import make_app
from .conftest import World
from .local_supabase import Local, local_supabase
from .test_api_reports import _ask, _file, _project


@pytest.fixture
def local() -> Local:
    return local_supabase()


@pytest.fixture
def app(rt: Runtime, local: Local) -> FastAPI:
    a = make_app(rt)
    a.state.adapters = dataclasses.replace(a.state.adapters, storage=local.storage())
    return a


def test_export_runs_in_the_worker_and_lands_in_supabase_storage(
    world: World, app: FastAPI, worker_engine: Engine, clock: FakeClock, local: Local
) -> None:
    b, _ = _project(world, app)
    job = _ask(b, "exports", {"report": "PRICED_BOQ", "format": "CSV"})
    worker = Runtime(make_sessions(worker_engine), clock)
    assert jobs.run_due(worker, job_handlers(app.state.adapters)).get("DONE", 0) >= 1  # other tests' jobs too
    with world.admin.connect() as c:
        status, key = c.execute(
            text("SELECT status, result_key FROM shasmi.jobs WHERE id = :i"), {"i": job}
        ).one()
    assert status == "DONE"
    stored = local.storage().get(world.org, key)  # the object sits under org/{org_id}/ in the bucket
    got = _file(b, job)
    assert got.status_code == 200 and got.content == stored and b"Total carried" in stored


def test_jobs_queued_outside_a_command_bind_the_requester(world: World, rt: Runtime) -> None:
    est, gone = world.user("est"), world.user("gone", status="SUSPENDED")
    jid = TransactionalJobQueue(rt).enqueue(world.org, "EXPORT", {"x": 1}, est)
    with world.admin.connect() as c:
        row: Any = c.execute(text("SELECT requested_by, status, org_id FROM shasmi.jobs WHERE id = :i"),
                             {"i": jid}).one()  # fmt: skip
    assert (row.requested_by, row.status, row.org_id) == (est, "QUEUED", world.org)
    with pytest.raises(ShasmiError) as e:
        TransactionalJobQueue(rt).enqueue(world.org, "EXPORT", {}, gone)
    assert e.value.problem_type is ProblemType.AUTHZ_DENIED


def test_notice_address_is_the_persons_own(world: World, rt: Runtime) -> None:
    est = world.user("est")
    assert _recipient(rt)(world.org, est) == "est@it.test"
    world.sql("UPDATE users SET is_active = false WHERE id = :u", u=est)
    assert _recipient(rt)(world.org, est) is None
