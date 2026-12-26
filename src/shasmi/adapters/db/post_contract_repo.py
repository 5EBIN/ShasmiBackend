"""SQL for the contract after award (Sprint 3 T3): terms and company defaults, the frozen baseline's items,
contract sums and their entries, milestones, variations, IPCs with valuation lines and materials, the
price adjustment schedule, the certified ledger, subcontractor certificates and claims.

Statements are named in one table and run through `rows`, `row`, `run` and `run_unique`, so each query
is written once. Every statement filters on org_id (RLS also applies) and on the project where it has one.
Nothing is deleted: rows that a replace drops get deleted_at, and the ledger is insert-only.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import TextClause

from shasmi.adapters.db._sql import all_rows, first_row
from shasmi.adapters.db._unique import insert_unique

__all__ = ["SQL", "row", "rows", "run", "run_unique"]

_IDS = bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True)))
_EVIDENCE = bindparam("evidence", type_=ARRAY(PG_UUID(as_uuid=True)))


SQL: dict[str, TextClause] = {
    # --- terms and defaults ---------------------------------------------------------------------------
    "terms_get": text("""
SELECT project_id, baseline_snapshot_id, contract_sum, advance_amount, vat_pct, retention_pct,
       retention_cap_pct, retention_release_at_taking_over_pct, advance_recovery_pct,
       advance_recovery_start_pct, payment_days, min_ipc_amount, variation_profit_pct,
       indexation_enabled, claim_notice_days, claim_full_days, taking_over_on,
       defects_expiry_on, frozen_at, frozen_by, version
  FROM shasmi.contract_terms WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL"""),
    "terms_lock": text("""
SELECT version FROM shasmi.contract_terms
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL FOR UPDATE"""),
    "terms_insert": text("""
INSERT INTO shasmi.contract_terms (org_id, project_id, baseline_snapshot_id, contract_sum, advance_amount,
       vat_pct, retention_pct, retention_cap_pct, retention_release_at_taking_over_pct,
       advance_recovery_pct,
       advance_recovery_start_pct, payment_days, min_ipc_amount, variation_profit_pct,
       indexation_enabled, claim_notice_days, claim_full_days, frozen_by, frozen_at)
VALUES (:org, :project, :snapshot, :contract_sum, :advance_amount, :vat_pct, :retention_pct,
       :retention_cap_pct, :retention_release_at_taking_over_pct, :advance_recovery_pct,
       :advance_recovery_start_pct, :payment_days, :min_ipc_amount, :variation_profit_pct,
       :indexation_enabled, :claim_notice_days, :claim_full_days, :by, :at)"""),
    "terms_update": text("""
UPDATE shasmi.contract_terms SET advance_amount = :advance_amount, vat_pct = :vat_pct,
       retention_pct = :retention_pct, retention_cap_pct = :retention_cap_pct,
       retention_release_at_taking_over_pct = :retention_release_at_taking_over_pct,
       advance_recovery_pct = :advance_recovery_pct, advance_recovery_start_pct =
       :advance_recovery_start_pct, payment_days = :payment_days, min_ipc_amount = :min_ipc_amount,
       variation_profit_pct = :variation_profit_pct, indexation_enabled = :indexation_enabled,
       claim_notice_days = :claim_notice_days, claim_full_days = :claim_full_days,
       taking_over_on = :taking_over_on, defects_expiry_on = :defects_expiry_on, version = version + 1
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL RETURNING version"""),
    "terms_bump": text("""
UPDATE shasmi.contract_terms SET version = version + 1
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL RETURNING version"""),
    "defaults_get": text("""
SELECT retention_pct, retention_cap_pct, retention_release_at_taking_over_pct, advance_recovery_pct,
       advance_recovery_start_pct, payment_days, min_ipc_amount, variation_profit_pct,
       indexation_enabled, claim_notice_days, claim_full_days, version FROM
       shasmi.contract_defaults WHERE org_id = :org AND deleted_at IS NULL"""),
    "defaults_lock": text(
        "SELECT version FROM shasmi.contract_defaults WHERE org_id = :org AND deleted_at IS NULL FOR UPDATE"
    ),
    "defaults_insert": text("""
INSERT INTO shasmi.contract_defaults (org_id, retention_pct, retention_cap_pct,
       retention_release_at_taking_over_pct, advance_recovery_pct,
       advance_recovery_start_pct, payment_days, min_ipc_amount, variation_profit_pct,
       indexation_enabled, claim_notice_days, claim_full_days, updated_by, updated_at, version)
VALUES (:org, :retention_pct, :retention_cap_pct, :retention_release_at_taking_over_pct,
       :advance_recovery_pct,
       :advance_recovery_start_pct, :payment_days, :min_ipc_amount, :variation_profit_pct,
       :indexation_enabled, :claim_notice_days, :claim_full_days, :by, :at, 2) RETURNING version"""),
    "defaults_update": text("""
UPDATE shasmi.contract_defaults SET retention_pct = :retention_pct, retention_cap_pct = :retention_cap_pct,
       retention_release_at_taking_over_pct = :retention_release_at_taking_over_pct,
       advance_recovery_pct = :advance_recovery_pct, advance_recovery_start_pct =
       :advance_recovery_start_pct, payment_days = :payment_days, min_ipc_amount = :min_ipc_amount,
       variation_profit_pct = :variation_profit_pct, indexation_enabled = :indexation_enabled,
       claim_notice_days = :claim_notice_days, claim_full_days = :claim_full_days, updated_by =
       :by, updated_at = :at, version = version + 1
 WHERE org_id = :org AND deleted_at IS NULL RETURNING version"""),
    # --- the frozen baseline ---------------------------------------------------------------------------
    "baseline_items": text("""
SELECT l.node_id, l.ref_code, l.description, l.unit, l.qty, l.gross_unit_rate, l.gross_total
  FROM shasmi.snapshot_lines l
 WHERE l.org_id = :org AND l.snapshot_id = :snapshot AND l.node_type = 'ITEM' AND l.status = 'ACTIVE'
 ORDER BY l.seq"""),
    "baseline_sums": text("""
SELECT l.node_id, l.description, l.gross_total, n.sum_kind
  FROM shasmi.snapshot_lines l
  JOIN shasmi.boq_nodes n ON n.org_id = l.org_id AND n.id = l.node_id
 WHERE l.org_id = :org AND l.snapshot_id = :snapshot AND l.node_type = 'ITEM' AND l.status = 'ACTIVE'
   AND n.sum_kind IS NOT NULL ORDER BY l.seq"""),
    "project_items": text("""
SELECT id FROM shasmi.boq_nodes
 WHERE org_id = :org AND project_id = :project AND node_type = 'ITEM' AND deleted_at IS NULL AND id
       = ANY(:ids)
""").bindparams(_IDS),
    "commitment_get": text("""
SELECT id FROM shasmi.commitments WHERE org_id = :org AND project_id = :project AND id = :id
   AND deleted_at IS NULL"""),
    # --- contract sums ---------------------------------------------------------------------------------
    "sum_insert": text("""
INSERT INTO shasmi.contract_sums (id, org_id, project_id, kind, boq_item_id, description, budget_amount)
VALUES (:id, :org, :project, :kind, :item, :description, :budget)"""),
    "sum_list": text("""
SELECT s.id, s.kind, s.boq_item_id, s.description, s.budget_amount, s.version,
       coalesce((SELECT sum(e.amount) FROM shasmi.contract_sum_entries e
                  WHERE e.org_id = s.org_id AND e.sum_id = s.id AND e.deleted_at IS NULL), 0) AS
       spent_amount
  FROM shasmi.contract_sums s
 WHERE s.org_id = :org AND s.project_id = :project AND s.deleted_at IS NULL ORDER BY s.kind,
 s.description, s.id LIMIT :limit OFFSET :offset"""),
    "sum_get": text("""
SELECT s.id, s.kind, s.boq_item_id, s.description, s.budget_amount, s.version,
       coalesce((SELECT sum(e.amount) FROM shasmi.contract_sum_entries e
                  WHERE e.org_id = s.org_id AND e.sum_id = s.id AND e.deleted_at IS NULL), 0) AS
       spent_amount
  FROM shasmi.contract_sums s
 WHERE s.org_id = :org AND s.project_id = :project AND s.deleted_at IS NULL AND s.id = :id"""),
    "sum_entry_insert": text("""
INSERT INTO shasmi.contract_sum_entries (id, org_id, project_id, sum_id, period_id, entry_date, description,
       amount, evidence_ids, created_by, created_at)
VALUES (:id, :org, :project, :sum, :period, :entry_date, :description, :amount, :evidence, :by, :at)
""").bindparams(_EVIDENCE),
    "sums_to_date": text("""
SELECT coalesce(sum(amount), 0) AS amount FROM shasmi.contract_sum_entries
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL AND entry_date <= :cutoff"""),
    # --- milestones ------------------------------------------------------------------------------------
    "milestones": text("""
SELECT id, boq_item_id, name, weight_pct, due_date FROM shasmi.progress_milestones
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL ORDER BY due_date NULLS LAST,
       name, id"""),
    "milestones_drop": text("""
UPDATE shasmi.progress_milestones SET deleted_at = :at
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL AND NOT (id = ANY(:ids))
""").bindparams(_IDS),
    "milestone_upsert": text("""
INSERT INTO shasmi.progress_milestones (id, org_id, project_id, boq_item_id, name, weight_pct, due_date)
VALUES (:id, :org, :project, :item, :name, :weight, :due)
ON CONFLICT (id) DO UPDATE SET boq_item_id = EXCLUDED.boq_item_id, name = EXCLUDED.name,
       weight_pct = EXCLUDED.weight_pct, due_date = EXCLUDED.due_date, version =
       progress_milestones.version + 1
 WHERE progress_milestones.org_id = EXCLUDED.org_id AND progress_milestones.project_id = EXCLUDED.project_id
   AND progress_milestones.deleted_at IS NULL"""),
    # --- variations ------------------------------------------------------------------------------------
    "variation_insert": text("""
INSERT INTO shasmi.variations (id, org_id, project_id, vo_no, title, origin, instruction_ref, status,
       claimed_amount, time_impact_days, rate_basis, profit_pct, created_at)
VALUES (:id, :org, :project, :vo_no, :title, :origin, :instruction_ref, :status, :claimed_amount,
        :time_impact_days, :rate_basis, :profit_pct, :at)"""),
    "variation_get": text("""
SELECT v.id, v.vo_no, v.title, v.origin, v.instruction_ref, v.status, v.claimed_amount,
 v.approved_amount,
       v.time_impact_days, v.rate_basis, v.profit_pct, v.created_at, v.version,
       coalesce((SELECT array_agg(i.boq_item_id ORDER BY i.boq_item_id) FROM
 shasmi.variation_items i
                  WHERE i.org_id = v.org_id AND i.variation_id = v.id AND i.deleted_at IS NULL),
       '{}') AS item_ids
  FROM shasmi.variations v
 WHERE v.org_id = :org AND v.project_id = :project AND v.deleted_at IS NULL AND v.id = :id"""),
    "variation_lock": text("""
SELECT id FROM shasmi.variations WHERE org_id = :org AND project_id = :project AND id = :id
   AND deleted_at IS NULL FOR UPDATE"""),
    "variation_list": text("""
SELECT v.id, v.vo_no, v.title, v.origin, v.instruction_ref, v.status, v.claimed_amount,
 v.approved_amount,
       v.time_impact_days, v.rate_basis, v.profit_pct, v.created_at, v.version,
       coalesce((SELECT array_agg(i.boq_item_id ORDER BY i.boq_item_id) FROM
 shasmi.variation_items i
                  WHERE i.org_id = v.org_id AND i.variation_id = v.id AND i.deleted_at IS NULL),
       '{}') AS item_ids
  FROM shasmi.variations v
 WHERE v.org_id = :org AND v.project_id = :project AND v.deleted_at IS NULL AND (CAST(:status
 AS text) IS NULL OR v.status = :status) ORDER BY v.created_at, v.id LIMIT :limit OFFSET :offset"""),
    "variation_update": text("""
UPDATE shasmi.variations SET title = :title, status = :status, claimed_amount = :claimed_amount,
       approved_amount = :approved_amount, time_impact_days = :time_impact_days, rate_basis = :rate_basis,
       profit_pct = :profit_pct, version = version + 1
 WHERE org_id = :org AND project_id = :project AND id = :id AND deleted_at IS NULL"""),
    "variation_items_drop": text("""
UPDATE shasmi.variation_items SET deleted_at = :at
 WHERE org_id = :org AND variation_id = :variation AND deleted_at IS NULL AND NOT (boq_item_id = ANY(:ids))
""").bindparams(_IDS),
    "variation_item_add": text("""
INSERT INTO shasmi.variation_items (variation_id, boq_item_id, org_id) VALUES (:variation, :item, :org)
ON CONFLICT (variation_id, boq_item_id) DO UPDATE SET deleted_at = NULL"""),
    "variations_approved": text("""
SELECT id, approved_amount FROM shasmi.variations
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL AND status = 'APPROVED'"""),
    # --- IPCs --------------------------------------------------------------------------------------
    "ipc_insert": text("""
INSERT INTO shasmi.ipc_periods (id, org_id, project_id, period_no, cutoff_date, status, cap_amount,
       prepared_by)
VALUES (:id, :org, :project, :period_no, :cutoff, 'DRAFT', :cap, :by)"""),
    "ipc_get": text("""
SELECT id, period_no, cutoff_date, status, cap_amount, due_date, prepared_by, certified_by,
 certified_at,
       submitted_at, totals, version
  FROM shasmi.ipc_periods
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL AND id = :id"""),
    "ipc_lock": text("""
SELECT id, period_no, cutoff_date, status, cap_amount, due_date, prepared_by, certified_by,
 certified_at,
       submitted_at, totals, version
  FROM shasmi.ipc_periods
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL AND id = :id FOR UPDATE"""),
    "ipc_list": text("""
SELECT id, period_no, cutoff_date, status, cap_amount, due_date, prepared_by, certified_by,
 certified_at,
       submitted_at, totals, version
  FROM shasmi.ipc_periods
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL ORDER BY period_no DESC
 LIMIT :limit OFFSET :offset"""),
    "ipc_last": text("""
SELECT id, period_no, cutoff_date, status, cap_amount, due_date, prepared_by, certified_by,
 certified_at,
       submitted_at, totals, version
  FROM shasmi.ipc_periods
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL ORDER BY period_no DESC
 LIMIT 1"""),
    "ipc_last_certified": text("""
SELECT id, period_no, cutoff_date, status, cap_amount, due_date, prepared_by, certified_by,
 certified_at,
       submitted_at, totals, version
  FROM shasmi.ipc_periods
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL AND status IN
 ('CERTIFIED','PAID') ORDER BY period_no DESC LIMIT 1"""),
    "ipc_touch": text("""
UPDATE shasmi.ipc_periods SET version = version + 1
 WHERE org_id = :org AND project_id = :project AND id = :id"""),
    "ipc_submit": text("""
UPDATE shasmi.ipc_periods SET status = 'SUBMITTED', submitted_at = :at, prepared_by = :by,
       version = version + 1
 WHERE org_id = :org AND project_id = :project AND id = :id AND status = 'DRAFT'"""),
    "ipc_certify": text("""
UPDATE shasmi.ipc_periods SET status = 'CERTIFIED', certified_by = :by, certified_at = :at, due_date = :due,
       totals = :totals, version = version + 1
 WHERE org_id = :org AND project_id = :project AND id = :id AND status = 'SUBMITTED'
""").bindparams(bindparam("totals", type_=JSONB)),
    "lines": text("""
SELECT id, boq_item_id, variation_id, milestone_id, basis, internal_qty, external_qty, pct_complete, amount,
       version
  FROM shasmi.ipc_valuation_lines
 WHERE org_id = :org AND project_id = :project AND period_id = :period AND deleted_at IS NULL
 ORDER BY boq_item_id NULLS LAST, variation_id NULLS LAST, milestone_id NULLS LAST, id"""),
    "lines_drop": text("""
UPDATE shasmi.ipc_valuation_lines SET deleted_at = :at
 WHERE org_id = :org AND project_id = :project AND period_id = :period AND deleted_at IS NULL"""),
    "line_insert": text("""
INSERT INTO shasmi.ipc_valuation_lines (id, org_id, project_id, period_id, boq_item_id, variation_id,
       milestone_id, basis, internal_qty, external_qty, pct_complete, amount)
VALUES (:id, :org, :project, :period, :boq_item_id, :variation_id, :milestone_id, :basis, :internal_qty,
        :external_qty, :pct_complete, :amount)"""),
    "materials": text("""
SELECT id, resource_id, description, qty, rate, amount, evidence_ids
  FROM shasmi.materials_on_site
 WHERE org_id = :org AND project_id = :project AND period_id = :period AND deleted_at IS NULL
 ORDER BY description, id"""),
    "materials_drop": text("""
UPDATE shasmi.materials_on_site SET deleted_at = :at
 WHERE org_id = :org AND project_id = :project AND period_id = :period AND deleted_at IS NULL"""),
    "material_insert": text("""
INSERT INTO shasmi.materials_on_site (id, org_id, project_id, period_id, resource_id, description,
       qty, rate,
       amount, evidence_ids)
VALUES (:id, :org, :project, :period, :resource, :description, :qty, :rate, :amount, :evidence)
""").bindparams(_EVIDENCE),
    "ledger_insert": text("""
INSERT INTO shasmi.ledger_events (org_id, project_id, period_id, kind, boq_item_id, variation_id, qty_delta,
       amount_delta, user_id, at, note)
VALUES (:org, :project, :period, :kind, :item, :variation, :qty, :amount, :by, :at, :note)"""),
    # --- price adjustment ----------------------------------------------------------------------------
    "indices": text("""
SELECT i.id, i.index_code, i.description, i.weight, i.base_value, i.source,
       coalesce((SELECT jsonb_object_agg(to_char(v.month, 'YYYY-MM'), v.value::text)
                   FROM shasmi.contract_index_values v
                  WHERE v.org_id = i.org_id AND v.index_id = i.id AND v.deleted_at IS NULL), '{}') AS values
  FROM shasmi.contract_indices i
 WHERE i.org_id = :org AND i.project_id = :project AND i.deleted_at IS NULL ORDER BY i.index_code"""),
    "indices_drop": text("""
UPDATE shasmi.contract_indices SET deleted_at = :at, index_code = left(index_code, 3) || '~' || id::text
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL"""),
    "index_values_drop": text("""
UPDATE shasmi.contract_index_values SET deleted_at = :at
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL"""),
    "index_insert": text("""
INSERT INTO shasmi.contract_indices (id, org_id, project_id, index_code, description, weight,
       base_value, source)
VALUES (:id, :org, :project, :code, :description, :weight, :base, :source)"""),
    "index_value_insert": text("""
INSERT INTO shasmi.contract_index_values (id, org_id, project_id, index_id, month, value)
VALUES (:id, :org, :project, :index, :month, :value)"""),
    # --- subcontractor certificates -------------------------------------------------------------------
    "subcert_insert": text("""
INSERT INTO shasmi.sub_certificates (id, org_id, project_id, commitment_id, period_no, cutoff_date,
       gross_amount, prepared_by)
VALUES (:id, :org, :project, :commitment, :period_no, :cutoff, :gross, :by)"""),
    "subcert_get": text("""
SELECT id, commitment_id, period_no, cutoff_date, status, gross_amount, prepared_by, certified_by,
       certified_at,
       version
  FROM shasmi.sub_certificates
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL AND commitment_id =
 :commitment AND id = :id"""),
    "subcert_list": text("""
SELECT id, commitment_id, period_no, cutoff_date, status, gross_amount, prepared_by, certified_by,
       certified_at,
       version
  FROM shasmi.sub_certificates
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL AND commitment_id =
 :commitment ORDER BY period_no DESC LIMIT :limit OFFSET :offset"""),
    "subcert_certify": text("""
UPDATE shasmi.sub_certificates SET status = 'CERTIFIED', certified_by = :by, certified_at = :at,
       version = version + 1
 WHERE org_id = :org AND project_id = :project AND id = :id AND status IN ('DRAFT','SUBMITTED')"""),
    # --- claims ----------------------------------------------------------------------------------------
    "claim_insert": text("""
INSERT INTO shasmi.claims (id, org_id, project_id, ref, title, event_date, aware_date, notice_due_on,
       full_due_on, amount_claimed, days_claimed, created_by, created_at)
VALUES (:id, :org, :project, :ref, :title, :event_date, :aware_date, :notice_due_on, :full_due_on,
        :amount_claimed, :days_claimed, :by, :at)"""),
    "claim_get": text("""
SELECT id, ref, title, event_date, aware_date, notice_due_on, full_due_on, notified_on,
       submitted_on, status,
       amount_claimed, days_claimed, version
  FROM shasmi.claims
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL AND id = :id"""),
    "claim_lock": text("""
SELECT id, ref, title, event_date, aware_date, notice_due_on, full_due_on, notified_on,
       submitted_on, status,
       amount_claimed, days_claimed, version
  FROM shasmi.claims
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL AND id = :id FOR UPDATE"""),
    "claim_list": text("""
SELECT id, ref, title, event_date, aware_date, notice_due_on, full_due_on, notified_on,
       submitted_on, status,
       amount_claimed, days_claimed, version
  FROM shasmi.claims
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL ORDER BY CASE WHEN
 status IN ('OPEN','NOTIFIED') THEN 0 ELSE 1 END, CASE status WHEN 'OPEN' THEN notice_due_on
 WHEN 'NOTIFIED' THEN full_due_on END NULLS LAST, event_date, id LIMIT :limit OFFSET :offset"""),
    "claim_update": text("""
UPDATE shasmi.claims SET notified_on = :notified_on, submitted_on = :submitted_on, status = :status,
       amount_claimed = :amount_claimed, days_claimed = :days_claimed, version = version + 1
 WHERE org_id = :org AND project_id = :project AND id = :id AND deleted_at IS NULL"""),
}


def rows(s: Session, name: str, **params: Any) -> list[dict[str, Any]]:
    """Every row of a named statement."""
    return all_rows(s, SQL[name], params)


def row(s: Session, name: str, **params: Any) -> dict[str, Any] | None:
    """The first row of a named statement, or None."""
    return first_row(s, SQL[name], params)


def run(s: Session, name: str, params: Mapping[str, Any]) -> None:
    """Execute a named write."""
    s.execute(SQL[name], dict(params))


def run_unique(s: Session, name: str, params: Mapping[str, Any]) -> bool:
    """Execute a named insert; False when it hits a unique index."""
    return insert_unique(s, SQL[name], params)
