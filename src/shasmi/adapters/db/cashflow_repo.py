"""SQL for the cash flow (Sprint 3 T9): its assumptions, the monthly plan and the certified IPCs
it reads.

Statements are named in one table; callers run them with `_sql.all_rows` and `first_row`. Every
statement filters on org_id and the project (RLS also applies). Plan months a replace drops get
deleted_at; a month set again comes back with its version bumped.
"""

from __future__ import annotations

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY, DATE
from sqlalchemy.sql.elements import TextClause

__all__ = ["SQL"]

SQL: dict[str, TextClause] = {
    "settings_get": text("""
SELECT payment_delay_days, start_month, version FROM shasmi.cashflow_settings
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL"""),
    "settings_lock": text("""
SELECT payment_delay_days, start_month, version FROM shasmi.cashflow_settings
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL FOR UPDATE"""),
    "settings_insert": text("""
INSERT INTO shasmi.cashflow_settings (org_id, project_id, payment_delay_days, start_month, updated_by,
       updated_at, version)
VALUES (:org, :project, :delay, :start, :by, :at, 2)"""),
    "settings_update": text("""
UPDATE shasmi.cashflow_settings SET payment_delay_days = :delay, start_month = :start, updated_by = :by,
       updated_at = :at, version = version + 1
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL"""),
    "plan": text("""
SELECT month, planned_value FROM shasmi.cashflow_plan
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL ORDER BY month"""),
    "plan_drop": text("""
UPDATE shasmi.cashflow_plan SET deleted_at = :at
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL AND NOT (month = ANY(:keep))
""").bindparams(bindparam("keep", type_=ARRAY(DATE))),
    "plan_upsert": text("""
INSERT INTO shasmi.cashflow_plan (org_id, project_id, month, planned_value)
VALUES (:org, :project, :month, :value)
ON CONFLICT (org_id, project_id, month) DO UPDATE
   SET planned_value = EXCLUDED.planned_value, deleted_at = NULL, version = cashflow_plan.version + 1
 WHERE cashflow_plan.deleted_at IS NOT NULL OR cashflow_plan.planned_value <> EXCLUDED.planned_value"""),
    "certified": text("""
SELECT cutoff_date, paid_at, totals FROM shasmi.ipc_periods
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL AND status IN ('CERTIFIED','PAID')
   AND totals IS NOT NULL ORDER BY period_no"""),
}
