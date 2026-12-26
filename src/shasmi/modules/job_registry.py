"""Every module's job handlers by job kind (for the worker process and desktop-lite's in-process runner)."""

from __future__ import annotations

from typing import Any

from shasmi.modules.boq import recalc
from shasmi.modules.library import template
from shasmi.modules.post_contract import jobs as post_contract_jobs
from shasmi.modules.reports import jobs as report_jobs
from shasmi.modules.revisions import alternatives
from shasmi.modules.takeoff import jobs as takeoff_jobs
from shasmi.platform.jobs import JobHandler

__all__ = ["job_handlers"]


def _reports(adapters: Any) -> dict[str, JobHandler]:
    out = report_jobs.handlers(adapters)
    out["EXPORT"] = alternatives.with_compare(out["EXPORT"], adapters)  # T1: the compare variance report
    return out


def job_handlers(adapters: Any) -> dict[str, JobHandler]:
    """One handler per job kind, wired to the profile's adapters (reports need storage, parser, render)."""
    handlers: dict[str, JobHandler] = {}
    for module in (
        recalc.JOB_HANDLERS,
        template.JOBS,
        _reports(adapters),
        takeoff_jobs.handlers(adapters),
        post_contract_jobs.handlers(adapters),
    ):
        if handlers.keys() & module.keys():
            raise ValueError(f"two modules claim job kinds {sorted(handlers.keys() & module.keys())}")
        handlers |= module
    return handlers
