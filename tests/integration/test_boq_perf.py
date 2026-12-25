"""Sprint 2 S1 done-when: a 10,000-line BOQ edits and recalculates within the performance budget, on real
Postgres through the HTTP routes and the job worker (the engine-only budgets are in tests/engine).

Shape: one bill, 100 levels, 10,000 worksheet items with 2 resource lines each over 200 resources. Budgets
are wall-clock ceilings set well above the time measured on the build container (noted by BUDGET_S), so a
slower runner doesn't flake; a regression of several times still fails.
"""

from __future__ import annotations

import hashlib
import time
import uuid

import pytest
from fastapi import FastAPI
from sqlalchemy import Engine

from shasmi.modules.job_registry import job_handlers
from shasmi.platform import jobs
from shasmi.platform.db.engine import make_sessions
from shasmi.platform.uow import Runtime

from .api_kit import Api, estimator, make_app
from .conftest import World
from .test_api_boq import Boq

ITEMS = 10_000
BUDGET_S = {"recalc_job": 15.0, "edit": 5.0, "snapshot": 3.0, "diff": 1.0}
# Measured 25 Dec 2026: recalc job 2.8-3.6 s (every cache moves), edit 1.4 s, snapshot 0.4 s, diff 0.05 s.
# Before the set-based cache writes the recalc job took 103 s (one UPDATE per row).

_SEED = """
WITH lv AS (
  INSERT INTO boq_nodes (id, org_id, project_id, parent_id, path, sort_key, node_type, description)
  SELECT md5(:p || 'L' || g)::uuid, :o, CAST(:p AS uuid), CAST(:bill AS uuid),
         text2ltree(:bill_path || '.' || md5(:p || 'L' || g)),
         lpad(g::text, 4, '0'), 'LEVEL', 'Level ' || g
    FROM generate_series(1, 100) g RETURNING 1
), res AS (
  INSERT INTO project_resources (id, org_id, project_id, resource_code, resource_kind, category, description,
         unit, base_rate)
  SELECT md5(:p || 'R' || g)::uuid, :o, CAST(:p AS uuid), 'R' || g, 'SIMPLE',
         (ARRAY['M','L','P','S','O'])[1 + g % 5],
         'Resource ' || g, 'nr', ((g % 97) + 1 + (g % 100) / 100.0)::numeric
    FROM generate_series(1, 200) g RETURNING 1
)
SELECT (SELECT count(*) FROM lv) + (SELECT count(*) FROM res)
"""
_ITEMS = """
INSERT INTO boq_nodes (id, org_id, project_id, parent_id, path, sort_key, node_type, ref_code, description,
       unit, qty, pricing_mode)
SELECT md5(:p || 'I' || g)::uuid, :o, CAST(:p AS uuid), md5(:p || 'L' || (1 + g % 100))::uuid,
       text2ltree(:bill_path || '.' || md5(:p || 'L' || (1 + g % 100)) || '.' || md5(:p || 'I' || g)),
       lpad(g::text, 6, '0'), 'ITEM', 'I-' || g, 'Item ' || g, 'm3', ((g % 900) + 1)::numeric, 'WORKSHEET'
  FROM generate_series(1, :n) g
"""
_LINES = """
INSERT INTO boq_worksheet_lines (id, org_id, project_id, boq_item_id, sort_key, line_type, resource_id,
       formula_expr)
SELECT md5(:p || 'W' || g || '.' || k)::uuid, :o, CAST(:p AS uuid), md5(:p || 'I' || g)::uuid, k::text,
       'RESOURCE',
       md5(:p || 'R' || (1 + (g * 7 + k * 13) % 200))::uuid, CASE k WHEN 1 THEN '0.35' ELSE '0.08*1.1' END
  FROM generate_series(1, :n) g, generate_series(1, 2) k
"""


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


def _timed(times: dict[str, float], name: str, fn: object) -> object:
    start = time.perf_counter()
    out = fn()  # type: ignore[operator]
    times[name] = time.perf_counter() - start
    return out


def test_ten_thousand_lines_edit_and_recalculate(
    world: World, app: FastAPI, rt: Runtime, worker_engine: Engine
) -> None:
    estimator(world)
    b = Boq(Api(app, world, "est"))
    bill = b.bill()
    path = bill["id"].replace("-", "")
    args = {"o": world.org, "p": b.pid, "bill": bill["id"], "bill_path": path}
    world.sql(_SEED, **args)
    world.sql(_ITEMS, **args, n=ITEMS)
    world.sql(_LINES, **args, n=ITEMS)
    world.sql("ANALYZE boq_nodes, boq_worksheet_lines, project_resources")  # as autovacuum would
    times: dict[str, float] = {}

    queued = b.api.post(f"{b.p}/recalculations", {"reason": "IMPORT"}).json()
    worker = Runtime(make_sessions(worker_engine), rt.clock)
    _timed(
        times, "recalc_job", lambda: jobs.run_due(worker, job_handlers(app.state.adapters))
    )  # other tests' jobs may run too
    assert b.api.get(f"{b.p}/jobs/{queued['id']}").json()["status"] == "DONE"
    priced = b.project()["gross_total"]
    assert priced != "0.0000"

    item = b.node(str(uuid.UUID(hashlib.md5(f"{b.pid}I1".encode()).hexdigest())))
    edit = _timed(
        times,
        "edit",
        lambda: b.api.patch(f"{b.p}/items/{item['id']}/quantity", {"qty": "5"}, item["version"]),
    )
    assert edit.status_code == 200, edit.text  # type: ignore[attr-defined]
    rev1 = _timed(times, "snapshot", lambda: b.api.post(f"{b.p}/revisions", {"label": "Rev 1"}))
    assert rev1.status_code == 201  # type: ignore[attr-defined]
    rev0 = b.api.post(f"{b.p}/revisions", {"label": "Rev 2"}).json()["revision"]
    diff = _timed(
        times,
        "diff",
        lambda: b.api.get(
            f"{b.p}/revisions/{rev0['id']}/diff",
            against=rev1.json()["revision"]["id"],  # type: ignore[attr-defined]
        ),
    )
    assert diff.json()["items"] == []  # type: ignore[attr-defined]
    print({k: round(v, 2) for k, v in times.items()})
    for name, limit in BUDGET_S.items():
        assert times[name] < limit, f"{name} {times[name]:.2f}s over {limit}s"
