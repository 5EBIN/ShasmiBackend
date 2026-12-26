"""Cash flow commands and reads (Sprint 3 T9): the forecast's assumptions, the monthly plan, the series.

The forecast needs the frozen contract (its sum and IPC rules); before that every read and write answers
404 "Contract not found". The payment delay is the cash flow's own setting and, until someone sets it, the
contract's payment period (FIDIC 2017 14.7: 56 days on the preset). Settings and plan share one version
(the settings row), so the screen's If-Match covers both. Earned value is a seam: planned value to date
against the work certified to date (measured work, variations and contract sums at contract rates);
actual cost waits for cost capture.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from shasmi.adapters.db import post_contract_repo as pc_repo
from shasmi.adapters.db import project_repo
from shasmi.adapters.db._sql import all_rows, first_row
from shasmi.adapters.db.cashflow_repo import SQL
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules.boq.pricing import policy_of
from shasmi.modules.post_contract import commands as pc
from shasmi.modules.schedule import cashflow as cf
from shasmi.modules.schedule.schemas import CashflowPlan, CashflowSettings
from shasmi.platform.authz.decide import Decision
from shasmi.platform.bus import CommandBus, CommandResult, expect_version
from shasmi.platform.envelope import Command
from shasmi.platform.uow import UnitOfWork

__all__ = ["cashflow_body", "earned_value_body", "project_row", "register"]


def _p(uow: UnitOfWork, project: UUID, **extra: Any) -> dict[str, Any]:
    return {"org": uow.caller.org_id, "project": project} | extra


def _month(d: date | None) -> str | None:
    return None if d is None else f"{d.year:04d}-{d.month:02d}"


def _first(m: str | None) -> date | None:
    return None if m is None else date(int(m[:4]), int(m[5:7]), 1)


def _amt(v: Decimal | None) -> str | None:
    return None if v is None else str(v)


def project_row(uow: UnitOfWork, project: UUID) -> dict[str, Any]:
    """The project row for a read (404 when hidden); commands lock it through `_kit.open_project`."""
    found = project_repo.project_get(uow.session, uow.caller.org_id, project)
    if found is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Project not found")
    return found


def _actuals(uow: UnitOfWork, project: UUID) -> list[cf.Actual]:
    out = []
    for r in all_rows(uow.session, SQL["certified"], _p(uow, project)):
        t = r["totals"]
        out.append(
            cf.Actual(
                r["cutoff_date"], Decimal(t["gross_to_date"]), Decimal(t["net_this_period"]), r["paid_at"]
            )
        )
    return out


def _plan(uow: UnitOfWork, project: UUID) -> dict[date, Decimal]:
    return {r["month"]: r["planned_value"] for r in all_rows(uow.session, SQL["plan"], _p(uow, project))}


def cashflow_body(uow: UnitOfWork, project: Mapping[str, Any]) -> dict[str, Any]:
    """The cash flow as the API returns it (404 before the contract is frozen)."""
    pid = project["id"]
    terms_row = pc_repo.row(uow.session, "terms_get", **_p(uow, pid))
    if terms_row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Contract not found")
    terms = pc.terms_of(uow, pid, terms_row)
    s = first_row(uow.session, SQL["settings_get"], _p(uow, pid)) or {}
    delay, start = s.get("payment_delay_days"), s.get("start_month")
    as_of = uow.now().date()
    plan = cf.Plan(_plan(uow, pid), int(terms_row["payment_days"] if delay is None else delay), start)
    months = cf.forecast(terms, plan, cf.Record(as_of, _actuals(uow, pid)), policy_of(project))
    return {
        "project_id": str(pid),
        "settings": {"payment_delay_days": delay, "start_month": _month(start)},
        "months": [
            {
                "month": _month(m.month),
                "planned_value": str(m.planned_value),
                "certified_value": _amt(m.certified_value),
                "cash_in_forecast": str(m.cash_in_forecast),
                "cash_in_actual": _amt(m.cash_in_actual),
                "retention_held": str(m.retention_held),
                "advance_recovered": str(m.advance_recovered),
                "cumulative_forecast": str(m.cumulative_forecast),
                "cumulative_actual": _amt(m.cumulative_actual),
            }
            for m in months
        ],
        "as_of": as_of.isoformat(),
        "version": int(s.get("version", 1)),
    }


def earned_value_body(uow: UnitOfWork, project: Mapping[str, Any]) -> dict[str, Any]:
    """Planned value to date against the work certified to date (actual cost not captured yet)."""
    pid = project["id"]
    if pc_repo.row(uow.session, "terms_get", **_p(uow, pid)) is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Contract not found")
    as_of = uow.now().date()
    work = Decimal(0)
    for r in all_rows(uow.session, SQL["certified"], _p(uow, pid)):
        if r["cutoff_date"] <= as_of:
            t = r["totals"]
            work = sum((Decimal(t[k]) for k in ("measured_work", "variations", "contract_sums")), Decimal(0))
    pv, ev = cf.earned_value(_plan(uow, pid), work, as_of)
    return {
        "as_of": as_of.isoformat(),
        "planned_value": str(pv),
        "earned_value": str(ev),
        "actual_cost": None,
    }


def _open(uow: UnitOfWork, cmd: Command) -> tuple[dict[str, Any], dict[str, Any] | None]:
    project = _kit.open_project(uow, cmd.project_id, editing=False)
    pid = project["id"]
    if pc_repo.row(uow.session, "terms_get", **_p(uow, pid)) is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Contract not found")
    lock = first_row(uow.session, SQL["settings_lock"], _p(uow, pid))
    expect_version(int(lock["version"]) if lock else 1, cmd.expected_version)
    return project, lock


def _save_settings(
    uow: UnitOfWork, pid: UUID, lock: Mapping[str, Any] | None, delay: Any, start: Any
) -> None:
    params = _p(uow, pid, delay=delay, start=start, by=uow.caller.user_id, at=uow.now())
    uow.session.execute(SQL["settings_update" if lock else "settings_insert"], params)


def _settings_update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    patch = _kit.parse(CashflowSettings, cmd)
    project, lock = _open(uow, cmd)
    cur = dict(lock or {"payment_delay_days": None, "start_month": None})
    if "payment_delay_days" in patch.model_fields_set:
        cur["payment_delay_days"] = patch.payment_delay_days
    if "start_month" in patch.model_fields_set:
        cur["start_month"] = _first(patch.start_month)
    _save_settings(uow, project["id"], lock, cur["payment_delay_days"], cur["start_month"])
    fields = sorted(patch.model_fields_set)
    return CommandResult(cashflow_body(uow, project), 200, "cashflow", project["id"], {"fields": fields})


def _plan_set(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(CashflowPlan, cmd)
    months = [_first(m.month) for m in p.months]
    if len(set(months)) != len(months):
        raise ShasmiError(ProblemType.VALIDATION, "Each month appears once in the plan")
    if any(Decimal(m.planned_value) < 0 for m in p.months):
        raise ShasmiError(ProblemType.VALIDATION, "A month's planned value is not negative")
    project, lock = _open(uow, cmd)
    pid, s = project["id"], uow.session
    s.execute(SQL["plan_drop"], _p(uow, pid, at=uow.now(), keep=months))
    for m, pm in zip(months, p.months, strict=True):
        s.execute(SQL["plan_upsert"], _p(uow, pid, month=m, value=Decimal(pm.planned_value)))
    old = lock or {"payment_delay_days": None, "start_month": None}
    _save_settings(uow, pid, lock, old["payment_delay_days"], old["start_month"])
    return CommandResult(cashflow_body(uow, project), 200, "cashflow", pid, {"months": len(months)})


# registry-allow-duplicate: every module's register() has this shape; the commands differ
def register(bus: CommandBus) -> None:
    """Register the cash flow commands."""
    for type_, handler in (("cashflow.settings.update", _settings_update), ("cashflow.plan.set", _plan_set)):
        bus.register(type_, 1, permission="cashflow.edit", handler=handler)
