-- 0022: Sprint 3 T0 contracts v3. The tables and columns tracks T1 to T10 build on, so they can run in
-- parallel. Additive: nothing here is read or written by code yet, and every money or rule value that is
-- still Sebin's call (IPC rules, profit on variations, indexation, which events send email) is a nullable
-- per-company or per-contract setting with no default.
--  1. Existing seam tables grow what the widened plan needs: package alternates and soft award, quote
--     normalising (currency, rate, discount), plugs, award kind, variation origin and time impact, IPC cap,
--     drawing revisions, more measuring tools.
--  2. contract_terms loses its fixed defaults (10% retention, 56 payment days, 5% VAT and the rest): a
--     contract's rules are set per contract from the company defaults when it is frozen, never assumed.
--  3. New tables per track, each with org_id, forced RLS, the usual four policies and tombstones.
--  4. Permission keys for the new routes (catalogue.py lists the same rows).
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;

-- 1 ---------------------------------------------------------------------------------------------
ALTER TABLE awards ADD CONSTRAINT awards_org_id_id_key UNIQUE (org_id, id);
ALTER TABLE awards
  ADD COLUMN kind TEXT NOT NULL DEFAULT 'FINAL' CHECK (kind IN ('SOFT','FINAL')),
  ADD COLUMN alternate_id UUID;
ALTER TABLE packages DROP CONSTRAINT packages_status_check;
ALTER TABLE packages
  ADD CONSTRAINT packages_status_check CHECK (status IN ('DRAFT','SENT','LEVELING','SOFT_AWARDED','AWARDED')),
  ADD COLUMN currency CHAR(3) CHECK (currency ~ '^[A-Z]{3}$');
ALTER TABLE quotes
  ADD COLUMN currency CHAR(3) CHECK (currency ~ '^[A-Z]{3}$'),
  ADD COLUMN fx_rate d_factor,
  ADD COLUMN discount_pct d_pct;
ALTER TABLE quote_lines
  ADD COLUMN plug_source TEXT CHECK (plug_source IN ('OWN_RATE','OTHER_BIDDER')),
  ADD COLUMN plug_quote_id UUID,
  ADD COLUMN alternate_id UUID,
  ADD CONSTRAINT quote_lines_plug_quote_fkey FOREIGN KEY (org_id, plug_quote_id) REFERENCES quotes(org_id, id) ON DELETE RESTRICT,
  ADD CONSTRAINT quote_lines_plug_has_source CHECK (plug_quote_id IS NULL OR plug_source = 'OTHER_BIDDER');
CREATE INDEX quote_lines_plug_quote_fkey_idx ON quote_lines (org_id, plug_quote_id);
ALTER TABLE variations DROP CONSTRAINT variations_status_check;
ALTER TABLE variations
  ADD CONSTRAINT variations_status_check
      CHECK (status IN ('NOTIFIED','PROPOSAL_REQUESTED','PENDING','SUBMITTED','APPROVED','REJECTED','WITHDRAWN')),
  ADD COLUMN origin TEXT CHECK (origin IN ('INSTRUCTION','PROPOSAL')),
  ADD COLUMN time_impact_days INT CHECK (time_impact_days >= 0),
  ADD COLUMN rate_basis TEXT CHECK (rate_basis IN ('INTERNAL','EXTERNAL')),
  ADD COLUMN profit_pct d_pct;
ALTER TABLE ipc_periods ADD COLUMN cap_amount d_amount;
ALTER TABLE drawing_sheets
  ADD COLUMN supersedes_id UUID,
  ADD COLUMN version BIGINT NOT NULL DEFAULT 1,
  ADD CONSTRAINT drawing_sheets_supersedes_fkey FOREIGN KEY (org_id, supersedes_id) REFERENCES drawing_sheets(org_id, id) ON DELETE RESTRICT;
CREATE INDEX drawing_sheets_supersedes_fkey_idx ON drawing_sheets (org_id, supersedes_id);
-- takeoff_markups had no rows and no project column; it gets one so the project policy applies.
ALTER TABLE takeoff_markups DROP CONSTRAINT takeoff_markups_geometry_check;
ALTER TABLE takeoff_markups
  ADD CONSTRAINT takeoff_markups_geometry_check
      CHECK (geometry IN ('COUNT','LINEAR','POLYLENGTH','PERIMETER','AREA','VOLUME','WALL_AREA')),
  ADD COLUMN project_id UUID NOT NULL,
  ADD COLUMN viewport_id UUID,
  ADD COLUMN label TEXT CHECK (char_length(label) <= 120),
  ADD COLUMN depth d_qty,
  ADD COLUMN height d_qty,
  ADD COLUMN review_state TEXT NOT NULL DEFAULT 'CONFIRMED' CHECK (review_state IN ('CONFIRMED','UNREVIEWED','REMATCHED')),
  ADD COLUMN version BIGINT NOT NULL DEFAULT 1,
  ADD CONSTRAINT takeoff_markups_org_id_id_key UNIQUE (org_id, id),
  ADD CONSTRAINT takeoff_markups_project_fkey FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT;
CREATE INDEX takeoff_markups_project_fkey_idx ON takeoff_markups (org_id, project_id);
CREATE POLICY project_member ON takeoff_markups AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);

-- 2 ---------------------------------------------------------------------------------------------
ALTER TABLE contract_terms
  ALTER COLUMN retention_pct DROP DEFAULT, ALTER COLUMN retention_pct DROP NOT NULL,
  ALTER COLUMN advance_amount DROP DEFAULT, ALTER COLUMN advance_amount DROP NOT NULL,
  ALTER COLUMN advance_recovery_pct DROP DEFAULT, ALTER COLUMN advance_recovery_pct DROP NOT NULL,
  ALTER COLUMN payment_days DROP DEFAULT, ALTER COLUMN payment_days DROP NOT NULL,
  ALTER COLUMN vat_pct DROP DEFAULT, ALTER COLUMN vat_pct DROP NOT NULL,
  ADD COLUMN retention_release_at_taking_over_pct d_pct,
  ADD COLUMN advance_recovery_start_pct d_pct,
  ADD COLUMN min_ipc_amount d_amount,
  ADD COLUMN variation_profit_pct d_pct,
  ADD COLUMN indexation_enabled BOOLEAN,
  ADD COLUMN claim_notice_days INT CHECK (claim_notice_days > 0),
  ADD COLUMN claim_full_days INT CHECK (claim_full_days > 0),
  ADD COLUMN contract_sum d_amount,
  ADD COLUMN frozen_by UUID REFERENCES users(id),
  ADD COLUMN frozen_at TIMESTAMPTZ,
  ADD COLUMN version BIGINT NOT NULL DEFAULT 1;
CREATE INDEX contract_terms_frozen_by_fkey_idx ON contract_terms (frozen_by);

-- 3 ---------------------------------------------------------------------------------------------

-- T1: alternative estimates inside one tender, each priced from its own snapshot.
CREATE TABLE estimate_options (
  id UUID PRIMARY KEY,
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  option_no INT NOT NULL CHECK (option_no >= 1),
  name TEXT NOT NULL CHECK (char_length(name) BETWEEN 1 AND 80),
  note TEXT CHECK (char_length(note) <= 2000),
  status TEXT NOT NULL DEFAULT 'DRAFT' CHECK (status IN ('DRAFT','SELECTED','DISCARDED')),
  snapshot_id UUID,
  created_by UUID NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  UNIQUE (org_id, id),
  UNIQUE (org_id, project_id, option_no),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, snapshot_id) REFERENCES snapshots(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (created_by) REFERENCES users(id)
);
CREATE INDEX estimate_options_snapshot_id_fkey_idx ON estimate_options (org_id, snapshot_id);
CREATE INDEX estimate_options_created_by_fkey_idx ON estimate_options (created_by);
ALTER TABLE estimate_options ENABLE ROW LEVEL SECURITY;
ALTER TABLE estimate_options FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON estimate_options TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON estimate_options AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON estimate_options AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON estimate_options AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON estimate_options AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON estimate_options AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON estimate_options FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON estimate_options TO shasmi_app;
GRANT DELETE ON estimate_options TO shasmi_purger;

-- T2: a package's alternates beside its base bid.
CREATE TABLE package_alternates (
  id UUID PRIMARY KEY,
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  package_id UUID NOT NULL,
  code TEXT NOT NULL CHECK (char_length(code) BETWEEN 1 AND 20),
  description TEXT NOT NULL CHECK (char_length(description) <= 500),
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  UNIQUE (org_id, id),
  UNIQUE (org_id, package_id, code),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, package_id) REFERENCES packages(org_id, id) ON DELETE RESTRICT
);
CREATE INDEX package_alternates_project_id_fkey_idx ON package_alternates (org_id, project_id);
ALTER TABLE package_alternates ENABLE ROW LEVEL SECURITY;
ALTER TABLE package_alternates FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON package_alternates TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON package_alternates AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON package_alternates AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON package_alternates AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON package_alternates AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON package_alternates AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON package_alternates FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON package_alternates TO shasmi_app;
GRANT DELETE ON package_alternates TO shasmi_purger;

-- T2: the subcontract or purchase order an award creates.
CREATE TABLE commitments (
  id UUID PRIMARY KEY,
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  package_id UUID NOT NULL,
  vendor_id UUID NOT NULL,
  award_id UUID,
  kind TEXT NOT NULL CHECK (kind IN ('SUBCONTRACT','PURCHASE_ORDER')),
  ref TEXT NOT NULL CHECK (char_length(ref) BETWEEN 1 AND 40),
  currency CHAR(3) NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
  amount d_amount NOT NULL,
  status TEXT NOT NULL DEFAULT 'DRAFT' CHECK (status IN ('DRAFT','ISSUED','CLOSED','CANCELLED')),
  created_by UUID NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  UNIQUE (org_id, id),
  UNIQUE (org_id, project_id, ref),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, package_id) REFERENCES packages(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, vendor_id) REFERENCES vendors(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, award_id) REFERENCES awards(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (created_by) REFERENCES users(id)
);
CREATE INDEX commitments_package_id_fkey_idx ON commitments (org_id, package_id);
CREATE INDEX commitments_vendor_id_fkey_idx ON commitments (org_id, vendor_id);
CREATE INDEX commitments_award_id_fkey_idx ON commitments (org_id, award_id);
CREATE INDEX commitments_created_by_fkey_idx ON commitments (created_by);
ALTER TABLE commitments ENABLE ROW LEVEL SECURITY;
ALTER TABLE commitments FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON commitments TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON commitments AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON commitments AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON commitments AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON commitments AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON commitments AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON commitments FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON commitments TO shasmi_app;
GRANT DELETE ON commitments TO shasmi_purger;

-- T2 seam: invitations to the outside bidder portal (only a token hash is kept).
CREATE TABLE bidder_invitations (
  id UUID PRIMARY KEY,
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  package_id UUID NOT NULL,
  vendor_id UUID NOT NULL,
  token_sha256 TEXT NOT NULL CHECK (token_sha256 ~ '^[0-9a-f]{64}$'),
  status TEXT NOT NULL DEFAULT 'INVITED' CHECK (status IN ('INVITED','OPENED','SUBMITTED','DECLINED','WITHDRAWN')),
  expires_at TIMESTAMPTZ NOT NULL,
  invited_by UUID NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  UNIQUE (org_id, id),
  UNIQUE (token_sha256),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, package_id) REFERENCES packages(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, vendor_id) REFERENCES vendors(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (invited_by) REFERENCES users(id)
);
CREATE INDEX bidder_invitations_project_id_fkey_idx ON bidder_invitations (org_id, project_id);
CREATE INDEX bidder_invitations_package_id_fkey_idx ON bidder_invitations (org_id, package_id);
CREATE INDEX bidder_invitations_vendor_id_fkey_idx ON bidder_invitations (org_id, vendor_id);
CREATE INDEX bidder_invitations_invited_by_fkey_idx ON bidder_invitations (invited_by);
ALTER TABLE bidder_invitations ENABLE ROW LEVEL SECURITY;
ALTER TABLE bidder_invitations FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON bidder_invitations TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON bidder_invitations AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON bidder_invitations AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON bidder_invitations AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON bidder_invitations AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON bidder_invitations AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON bidder_invitations FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON bidder_invitations TO shasmi_app;
GRANT DELETE ON bidder_invitations TO shasmi_purger;

-- T3: company defaults for new contracts. Every value is NULL until the company sets it.
CREATE TABLE contract_defaults (
  org_id UUID NOT NULL REFERENCES orgs(id),
  retention_pct d_pct,
  retention_cap_pct d_pct,
  retention_release_at_taking_over_pct d_pct,
  advance_recovery_pct d_pct,
  advance_recovery_start_pct d_pct,
  payment_days INT CHECK (payment_days >= 0),
  min_ipc_amount d_amount,
  variation_profit_pct d_pct,
  indexation_enabled BOOLEAN,
  claim_notice_days INT CHECK (claim_notice_days > 0),
  claim_full_days INT CHECK (claim_full_days > 0),
  updated_by UUID,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  PRIMARY KEY (org_id),
  FOREIGN KEY (updated_by) REFERENCES users(id)
);
CREATE INDEX contract_defaults_updated_by_fkey_idx ON contract_defaults (updated_by);
ALTER TABLE contract_defaults ENABLE ROW LEVEL SECURITY;
ALTER TABLE contract_defaults FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON contract_defaults TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON contract_defaults AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY support_read_only_i ON contract_defaults AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON contract_defaults AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON contract_defaults AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON contract_defaults FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON contract_defaults TO shasmi_app;
GRANT DELETE ON contract_defaults TO shasmi_purger;

-- T7: which events send email. No rows means no event emails yet (the company picks).
CREATE TABLE notification_settings (
  org_id UUID NOT NULL REFERENCES orgs(id),
  event_key TEXT NOT NULL CHECK (event_key ~ '^[a-z][a-z0-9_.]{2,60}$'),
  mail_enabled BOOLEAN NOT NULL,
  updated_by UUID,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  PRIMARY KEY (org_id, event_key),
  FOREIGN KEY (updated_by) REFERENCES users(id)
);
CREATE INDEX notification_settings_updated_by_fkey_idx ON notification_settings (updated_by);
ALTER TABLE notification_settings ENABLE ROW LEVEL SECURITY;
ALTER TABLE notification_settings FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON notification_settings TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON notification_settings AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY support_read_only_i ON notification_settings AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON notification_settings AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON notification_settings AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON notification_settings FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON notification_settings TO shasmi_app;
GRANT DELETE ON notification_settings TO shasmi_purger;

-- T3: provisional sums, prime cost sums and dayworks schedules of the frozen contract.
CREATE TABLE contract_sums (
  id UUID PRIMARY KEY,
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('PROVISIONAL','PRIME_COST','DAYWORK')),
  boq_item_id UUID,
  description TEXT NOT NULL CHECK (char_length(description) <= 500),
  budget_amount d_amount NOT NULL,
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, boq_item_id) REFERENCES boq_nodes(org_id, id) ON DELETE RESTRICT
);
CREATE INDEX contract_sums_project_id_fkey_idx ON contract_sums (org_id, project_id);
CREATE INDEX contract_sums_boq_item_id_fkey_idx ON contract_sums (org_id, boq_item_id);
ALTER TABLE contract_sums ENABLE ROW LEVEL SECURITY;
ALTER TABLE contract_sums FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON contract_sums TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON contract_sums AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON contract_sums AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON contract_sums AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON contract_sums AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON contract_sums AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON contract_sums FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON contract_sums TO shasmi_app;
GRANT DELETE ON contract_sums TO shasmi_purger;

-- T3: spend against a contract sum (a daywork sheet, an instructed provisional sum).
CREATE TABLE contract_sum_entries (
  id UUID PRIMARY KEY,
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  sum_id UUID NOT NULL,
  period_id UUID,
  entry_date DATE NOT NULL,
  description TEXT NOT NULL CHECK (char_length(description) <= 500),
  amount d_amount NOT NULL,
  evidence_ids UUID[] NOT NULL DEFAULT '{}',
  created_by UUID NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, sum_id) REFERENCES contract_sums(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, period_id) REFERENCES ipc_periods(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (created_by) REFERENCES users(id)
);
CREATE INDEX contract_sum_entries_project_id_fkey_idx ON contract_sum_entries (org_id, project_id);
CREATE INDEX contract_sum_entries_sum_id_fkey_idx ON contract_sum_entries (org_id, sum_id);
CREATE INDEX contract_sum_entries_period_id_fkey_idx ON contract_sum_entries (org_id, period_id);
CREATE INDEX contract_sum_entries_created_by_fkey_idx ON contract_sum_entries (created_by);
ALTER TABLE contract_sum_entries ENABLE ROW LEVEL SECURITY;
ALTER TABLE contract_sum_entries FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON contract_sum_entries TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON contract_sum_entries AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON contract_sum_entries AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON contract_sum_entries AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON contract_sum_entries AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON contract_sum_entries AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON contract_sum_entries FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON contract_sum_entries TO shasmi_app;
GRANT DELETE ON contract_sum_entries TO shasmi_purger;

-- T3: the milestone plan for progress by milestone.
CREATE TABLE progress_milestones (
  id UUID PRIMARY KEY,
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  boq_item_id UUID,
  name TEXT NOT NULL CHECK (char_length(name) BETWEEN 1 AND 120),
  weight_pct d_pct NOT NULL,
  due_date DATE,
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, boq_item_id) REFERENCES boq_nodes(org_id, id) ON DELETE RESTRICT
);
CREATE INDEX progress_milestones_project_id_fkey_idx ON progress_milestones (org_id, project_id);
CREATE INDEX progress_milestones_boq_item_id_fkey_idx ON progress_milestones (org_id, boq_item_id);
ALTER TABLE progress_milestones ENABLE ROW LEVEL SECURITY;
ALTER TABLE progress_milestones FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON progress_milestones TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON progress_milestones AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON progress_milestones AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON progress_milestones AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON progress_milestones AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON progress_milestones AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON progress_milestones FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON progress_milestones TO shasmi_app;
GRANT DELETE ON progress_milestones TO shasmi_purger;

-- T3: one line of an IPC valuation, internal and external quantities side by side.
CREATE TABLE ipc_valuation_lines (
  id UUID PRIMARY KEY,
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  period_id UUID NOT NULL,
  boq_item_id UUID,
  variation_id UUID,
  milestone_id UUID,
  basis TEXT NOT NULL CHECK (basis IN ('QTY','PERCENT','MILESTONE')),
  internal_qty d_qty,
  external_qty d_qty,
  pct_complete d_pct,
  amount d_amount,
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, period_id) REFERENCES ipc_periods(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, boq_item_id) REFERENCES boq_nodes(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, variation_id) REFERENCES variations(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, milestone_id) REFERENCES progress_milestones(org_id, id) ON DELETE RESTRICT,
  CHECK (boq_item_id IS NOT NULL OR variation_id IS NOT NULL OR milestone_id IS NOT NULL)
);
CREATE INDEX ipc_valuation_lines_project_id_fkey_idx ON ipc_valuation_lines (org_id, project_id);
CREATE INDEX ipc_valuation_lines_period_id_fkey_idx ON ipc_valuation_lines (org_id, period_id);
CREATE INDEX ipc_valuation_lines_boq_item_id_fkey_idx ON ipc_valuation_lines (org_id, boq_item_id);
CREATE INDEX ipc_valuation_lines_variation_id_fkey_idx ON ipc_valuation_lines (org_id, variation_id);
CREATE INDEX ipc_valuation_lines_milestone_id_fkey_idx ON ipc_valuation_lines (org_id, milestone_id);
ALTER TABLE ipc_valuation_lines ENABLE ROW LEVEL SECURITY;
ALTER TABLE ipc_valuation_lines FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON ipc_valuation_lines TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON ipc_valuation_lines AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON ipc_valuation_lines AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON ipc_valuation_lines AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON ipc_valuation_lines AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON ipc_valuation_lines AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON ipc_valuation_lines FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON ipc_valuation_lines TO shasmi_app;
GRANT DELETE ON ipc_valuation_lines TO shasmi_purger;

-- T3: materials delivered but not built in, valued on an IPC.
CREATE TABLE materials_on_site (
  id UUID PRIMARY KEY,
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  period_id UUID NOT NULL,
  resource_id UUID,
  description TEXT NOT NULL CHECK (char_length(description) <= 500),
  qty d_qty NOT NULL,
  rate d_rate NOT NULL,
  amount d_amount NOT NULL,
  evidence_ids UUID[] NOT NULL DEFAULT '{}',
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, period_id) REFERENCES ipc_periods(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, resource_id) REFERENCES project_resources(org_id, id) ON DELETE RESTRICT
);
CREATE INDEX materials_on_site_project_id_fkey_idx ON materials_on_site (org_id, project_id);
CREATE INDEX materials_on_site_period_id_fkey_idx ON materials_on_site (org_id, period_id);
CREATE INDEX materials_on_site_resource_id_fkey_idx ON materials_on_site (org_id, resource_id);
ALTER TABLE materials_on_site ENABLE ROW LEVEL SECURITY;
ALTER TABLE materials_on_site FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON materials_on_site TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON materials_on_site AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON materials_on_site AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON materials_on_site AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON materials_on_site AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON materials_on_site AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON materials_on_site FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON materials_on_site TO shasmi_app;
GRANT DELETE ON materials_on_site TO shasmi_purger;

-- T3 seam: the contract's price adjustment schedule (cost indices and weightings).
CREATE TABLE contract_indices (
  id UUID PRIMARY KEY,
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  index_code TEXT NOT NULL CHECK (char_length(index_code) BETWEEN 1 AND 40),
  description TEXT NOT NULL CHECK (char_length(description) <= 200),
  weight d_ratio NOT NULL,
  base_value d_factor NOT NULL,
  source TEXT CHECK (char_length(source) <= 200),
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  UNIQUE (org_id, id),
  UNIQUE (org_id, project_id, index_code),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT
);
ALTER TABLE contract_indices ENABLE ROW LEVEL SECURITY;
ALTER TABLE contract_indices FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON contract_indices TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON contract_indices AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON contract_indices AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON contract_indices AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON contract_indices AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON contract_indices AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON contract_indices FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON contract_indices TO shasmi_app;
GRANT DELETE ON contract_indices TO shasmi_purger;

-- T3 seam: published values of a contract index by month.
CREATE TABLE contract_index_values (
  id UUID PRIMARY KEY,
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  index_id UUID NOT NULL,
  month DATE NOT NULL CHECK (extract(day FROM month) = 1),
  value d_factor NOT NULL,
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  UNIQUE (org_id, id),
  UNIQUE (org_id, index_id, month),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, index_id) REFERENCES contract_indices(org_id, id) ON DELETE RESTRICT
);
CREATE INDEX contract_index_values_project_id_fkey_idx ON contract_index_values (org_id, project_id);
ALTER TABLE contract_index_values ENABLE ROW LEVEL SECURITY;
ALTER TABLE contract_index_values FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON contract_index_values TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON contract_index_values AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON contract_index_values AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON contract_index_values AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON contract_index_values AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON contract_index_values AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON contract_index_values FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON contract_index_values TO shasmi_app;
GRANT DELETE ON contract_index_values TO shasmi_purger;

-- T3 seam: payment certificates to subcontractors, against their commitment.
CREATE TABLE sub_certificates (
  id UUID PRIMARY KEY,
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  commitment_id UUID NOT NULL,
  period_no INT NOT NULL CHECK (period_no >= 1),
  cutoff_date DATE NOT NULL,
  status TEXT NOT NULL DEFAULT 'DRAFT' CHECK (status IN ('DRAFT','SUBMITTED','CERTIFIED','PAID')),
  gross_amount d_amount,
  prepared_by UUID,
  certified_by UUID,
  certified_at TIMESTAMPTZ,
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  UNIQUE (org_id, id),
  UNIQUE (org_id, commitment_id, period_no),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, commitment_id) REFERENCES commitments(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (prepared_by) REFERENCES users(id),
  FOREIGN KEY (certified_by) REFERENCES users(id),
  CHECK (certified_by IS NULL OR certified_by <> prepared_by)
);
CREATE INDEX sub_certificates_project_id_fkey_idx ON sub_certificates (org_id, project_id);
CREATE INDEX sub_certificates_prepared_by_fkey_idx ON sub_certificates (prepared_by);
CREATE INDEX sub_certificates_certified_by_fkey_idx ON sub_certificates (certified_by);
ALTER TABLE sub_certificates ENABLE ROW LEVEL SECURITY;
ALTER TABLE sub_certificates FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON sub_certificates TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON sub_certificates AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON sub_certificates AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON sub_certificates AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON sub_certificates AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON sub_certificates AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON sub_certificates FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON sub_certificates TO shasmi_app;
GRANT DELETE ON sub_certificates TO shasmi_purger;

-- T3 seam: the claims register; notice and full-claim dates come from the contract's settings.
CREATE TABLE claims (
  id UUID PRIMARY KEY,
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  ref TEXT NOT NULL CHECK (char_length(ref) BETWEEN 1 AND 40),
  title TEXT NOT NULL CHECK (char_length(title) BETWEEN 1 AND 200),
  event_date DATE NOT NULL,
  aware_date DATE NOT NULL,
  notice_due_on DATE,
  full_due_on DATE,
  notified_on DATE,
  submitted_on DATE,
  status TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN','NOTIFIED','SUBMITTED','AGREED','REJECTED','WITHDRAWN')),
  amount_claimed d_amount,
  days_claimed INT CHECK (days_claimed >= 0),
  created_by UUID NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  UNIQUE (org_id, id),
  UNIQUE (org_id, project_id, ref),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (created_by) REFERENCES users(id)
);
CREATE INDEX claims_created_by_fkey_idx ON claims (created_by);
ALTER TABLE claims ENABLE ROW LEVEL SECURITY;
ALTER TABLE claims FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON claims TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON claims AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON claims AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON claims AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON claims AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON claims AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON claims FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON claims TO shasmi_app;
GRANT DELETE ON claims TO shasmi_purger;

-- T4: a scaled area of a drawing sheet (several per sheet).
CREATE TABLE sheet_viewports (
  id UUID PRIMARY KEY,
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  sheet_id UUID NOT NULL,
  name TEXT NOT NULL CHECK (char_length(name) BETWEEN 1 AND 60),
  bbox JSONB NOT NULL CHECK (jsonb_typeof(bbox) = 'array'),
  scale d_factor,
  unit TEXT CHECK (char_length(unit) <= 10),
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, sheet_id) REFERENCES drawing_sheets(org_id, id) ON DELETE RESTRICT
);
CREATE INDEX sheet_viewports_project_id_fkey_idx ON sheet_viewports (org_id, project_id);
CREATE INDEX sheet_viewports_sheet_id_fkey_idx ON sheet_viewports (org_id, sheet_id);
ALTER TABLE sheet_viewports ENABLE ROW LEVEL SECURITY;
ALTER TABLE sheet_viewports FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON sheet_viewports TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON sheet_viewports AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON sheet_viewports AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON sheet_viewports AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON sheet_viewports AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON sheet_viewports AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON sheet_viewports FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON sheet_viewports TO shasmi_app;
GRANT DELETE ON sheet_viewports TO shasmi_purger;

-- T4: saved measuring tools (name, kind, colour, depth) reused across a project's sheets.
CREATE TABLE takeoff_tool_sets (
  id UUID PRIMARY KEY,
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  name TEXT NOT NULL CHECK (char_length(name) BETWEEN 1 AND 60),
  tools JSONB NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(tools) = 'array'),
  created_by UUID NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (created_by) REFERENCES users(id)
);
CREATE INDEX takeoff_tool_sets_project_id_fkey_idx ON takeoff_tool_sets (org_id, project_id);
CREATE INDEX takeoff_tool_sets_created_by_fkey_idx ON takeoff_tool_sets (created_by);
ALTER TABLE takeoff_tool_sets ENABLE ROW LEVEL SECURITY;
ALTER TABLE takeoff_tool_sets FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON takeoff_tool_sets TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON takeoff_tool_sets AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON takeoff_tool_sets AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON takeoff_tool_sets AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON takeoff_tool_sets AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON takeoff_tool_sets AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON takeoff_tool_sets FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON takeoff_tool_sets TO shasmi_app;
GRANT DELETE ON takeoff_tool_sets TO shasmi_purger;

-- T4 seam: DWG and BIM model files (kept, not read yet).
CREATE TABLE model_files (
  id UUID PRIMARY KEY,
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('DWG','IFC')),
  file_name TEXT NOT NULL CHECK (char_length(file_name) BETWEEN 1 AND 200),
  storage_key TEXT NOT NULL CHECK (char_length(storage_key) <= 300),
  sha256 TEXT NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  size_bytes BIGINT NOT NULL CHECK (size_bytes >= 1),
  status TEXT NOT NULL DEFAULT 'STORED' CHECK (status IN ('STORED','PROCESSING','READY','FAILED')),
  uploaded_by UUID NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (uploaded_by) REFERENCES users(id)
);
CREATE INDEX model_files_project_id_fkey_idx ON model_files (org_id, project_id);
CREATE INDEX model_files_uploaded_by_fkey_idx ON model_files (uploaded_by);
ALTER TABLE model_files ENABLE ROW LEVEL SECURITY;
ALTER TABLE model_files FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON model_files TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON model_files AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON model_files AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON model_files AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON model_files AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON model_files AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON model_files FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON model_files TO shasmi_app;
GRANT DELETE ON model_files TO shasmi_purger;

-- T9: cash flow assumptions per contract. NULL until someone sets them.
CREATE TABLE cashflow_settings (
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  payment_delay_days INT CHECK (payment_delay_days >= 0),
  start_month DATE CHECK (extract(day FROM start_month) = 1),
  updated_by UUID,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  PRIMARY KEY (org_id, project_id),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (updated_by) REFERENCES users(id)
);
CREATE INDEX cashflow_settings_updated_by_fkey_idx ON cashflow_settings (updated_by);
ALTER TABLE cashflow_settings ENABLE ROW LEVEL SECURITY;
ALTER TABLE cashflow_settings FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON cashflow_settings TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON cashflow_settings AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON cashflow_settings AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON cashflow_settings AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON cashflow_settings AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON cashflow_settings AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON cashflow_settings FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON cashflow_settings TO shasmi_app;
GRANT DELETE ON cashflow_settings TO shasmi_purger;

-- T9: planned value per month, the forecast the S-curve compares with certified IPCs.
CREATE TABLE cashflow_plan (
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  month DATE NOT NULL CHECK (extract(day FROM month) = 1),
  planned_value d_amount NOT NULL,
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  PRIMARY KEY (org_id, project_id, month),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT
);
ALTER TABLE cashflow_plan ENABLE ROW LEVEL SECURITY;
ALTER TABLE cashflow_plan FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON cashflow_plan TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON cashflow_plan AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON cashflow_plan AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON cashflow_plan AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON cashflow_plan AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON cashflow_plan AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON cashflow_plan FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON cashflow_plan TO shasmi_app;
GRANT DELETE ON cashflow_plan TO shasmi_purger;

-- T10: one stored rate used on many items; changing it reprices them all.
CREATE TABLE price_codes (
  id UUID PRIMARY KEY,
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  code TEXT NOT NULL CHECK (char_length(code) BETWEEN 1 AND 40),
  description TEXT NOT NULL CHECK (char_length(description) <= 500),
  unit TEXT CHECK (char_length(unit) <= 20),
  rate d_rate NOT NULL,
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  UNIQUE (org_id, id),
  UNIQUE (org_id, project_id, code),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT
);
ALTER TABLE price_codes ENABLE ROW LEVEL SECURITY;
ALTER TABLE price_codes FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON price_codes TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON price_codes AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON price_codes AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON price_codes AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON price_codes AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON price_codes AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON price_codes FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON price_codes TO shasmi_app;
GRANT DELETE ON price_codes TO shasmi_purger;

-- T10: which BOQ items take their rate from a price code (one code per item).
CREATE TABLE price_code_items (
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  price_code_id UUID NOT NULL,
  node_id UUID NOT NULL,
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  PRIMARY KEY (org_id, node_id),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, price_code_id) REFERENCES price_codes(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, node_id) REFERENCES boq_nodes(org_id, id) ON DELETE RESTRICT
);
CREATE INDEX price_code_items_project_id_fkey_idx ON price_code_items (org_id, project_id);
CREATE INDEX price_code_items_price_code_id_fkey_idx ON price_code_items (org_id, price_code_id);
ALTER TABLE price_code_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE price_code_items FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON price_code_items TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON price_code_items AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON price_code_items AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON price_code_items AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON price_code_items AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON price_code_items AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON price_code_items FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON price_code_items TO shasmi_app;
GRANT DELETE ON price_code_items TO shasmi_purger;

-- T10: bill pagination for prints (page breaks, page totals, collection and summary pages).
CREATE TABLE print_layouts (
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  settings JSONB NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(settings) = 'object'),
  page_breaks UUID[] NOT NULL DEFAULT '{}',
  updated_by UUID,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  PRIMARY KEY (org_id, project_id),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (updated_by) REFERENCES users(id)
);
CREATE INDEX print_layouts_updated_by_fkey_idx ON print_layouts (updated_by);
ALTER TABLE print_layouts ENABLE ROW LEVEL SECURITY;
ALTER TABLE print_layouts FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON print_layouts TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON print_layouts AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON print_layouts AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON print_layouts AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON print_layouts AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON print_layouts AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON print_layouts FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON print_layouts TO shasmi_app;
GRANT DELETE ON print_layouts TO shasmi_purger;

-- T10: a crew with an output rate, so hours and durations come out of the build-up.
CREATE TABLE crews (
  id UUID PRIMARY KEY,
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  code TEXT NOT NULL CHECK (char_length(code) BETWEEN 1 AND 40),
  name TEXT NOT NULL CHECK (char_length(name) BETWEEN 1 AND 120),
  output_qty d_qty NOT NULL,
  output_unit TEXT NOT NULL CHECK (char_length(output_unit) <= 20),
  per TEXT NOT NULL CHECK (per IN ('HOUR','DAY')),
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  UNIQUE (org_id, id),
  UNIQUE (org_id, project_id, code),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT
);
ALTER TABLE crews ENABLE ROW LEVEL SECURITY;
ALTER TABLE crews FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON crews TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON crews AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON crews AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON crews AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON crews AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON crews AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON crews FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON crews TO shasmi_app;
GRANT DELETE ON crews TO shasmi_purger;

-- T10: the labour and plant resources in a crew.
CREATE TABLE crew_members (
  id UUID PRIMARY KEY,
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  crew_id UUID NOT NULL,
  resource_id UUID NOT NULL,
  count d_qty NOT NULL,
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  UNIQUE (org_id, id),
  UNIQUE (org_id, crew_id, resource_id),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, crew_id) REFERENCES crews(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, resource_id) REFERENCES project_resources(org_id, id) ON DELETE RESTRICT
);
CREATE INDEX crew_members_project_id_fkey_idx ON crew_members (org_id, project_id);
CREATE INDEX crew_members_resource_id_fkey_idx ON crew_members (org_id, resource_id);
ALTER TABLE crew_members ENABLE ROW LEVEL SECURITY;
ALTER TABLE crew_members FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON crew_members TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON crew_members AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON crew_members AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON crew_members AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON crew_members AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON crew_members AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON crew_members FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON crew_members TO shasmi_app;
GRANT DELETE ON crew_members TO shasmi_purger;

-- T10 seam: company cost codes by activity, phase or discipline.
CREATE TABLE cost_codes (
  id UUID PRIMARY KEY,
  org_id UUID NOT NULL REFERENCES orgs(id),
  scheme TEXT NOT NULL CHECK (scheme IN ('ACTIVITY','PHASE','DISCIPLINE','OTHER')),
  code TEXT NOT NULL CHECK (char_length(code) BETWEEN 1 AND 40),
  name TEXT NOT NULL CHECK (char_length(name) BETWEEN 1 AND 120),
  parent_id UUID,
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  UNIQUE (org_id, id),
  UNIQUE (org_id, scheme, code),
  FOREIGN KEY (org_id, parent_id) REFERENCES cost_codes(org_id, id) ON DELETE RESTRICT
);
CREATE INDEX cost_codes_parent_id_fkey_idx ON cost_codes (org_id, parent_id);
ALTER TABLE cost_codes ENABLE ROW LEVEL SECURITY;
ALTER TABLE cost_codes FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON cost_codes TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON cost_codes AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY support_read_only_i ON cost_codes AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON cost_codes AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON cost_codes AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON cost_codes FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON cost_codes TO shasmi_app;
GRANT DELETE ON cost_codes TO shasmi_purger;

-- T10 seam: cost codes on BOQ items and resources.
CREATE TABLE cost_code_links (
  id UUID PRIMARY KEY,
  org_id UUID NOT NULL REFERENCES orgs(id),
  project_id UUID NOT NULL,
  cost_code_id UUID NOT NULL,
  node_id UUID,
  resource_id UUID,
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, cost_code_id) REFERENCES cost_codes(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, node_id) REFERENCES boq_nodes(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, resource_id) REFERENCES project_resources(org_id, id) ON DELETE RESTRICT,
  CHECK ((node_id IS NULL) <> (resource_id IS NULL))
);
CREATE INDEX cost_code_links_project_id_fkey_idx ON cost_code_links (org_id, project_id);
CREATE INDEX cost_code_links_cost_code_id_fkey_idx ON cost_code_links (org_id, cost_code_id);
CREATE INDEX cost_code_links_node_id_fkey_idx ON cost_code_links (org_id, node_id);
CREATE INDEX cost_code_links_resource_id_fkey_idx ON cost_code_links (org_id, resource_id);
ALTER TABLE cost_code_links ENABLE ROW LEVEL SECURITY;
ALTER TABLE cost_code_links FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON cost_code_links TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON cost_code_links AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON cost_code_links AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON cost_code_links AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON cost_code_links AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON cost_code_links AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON cost_code_links FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON cost_code_links TO shasmi_app;
GRANT DELETE ON cost_code_links TO shasmi_purger;

-- T10 seam: published versions of the company library (append-only).
CREATE TABLE library_versions (
  id UUID PRIMARY KEY,
  org_id UUID NOT NULL REFERENCES orgs(id),
  label TEXT NOT NULL CHECK (char_length(label) BETWEEN 1 AND 60),
  note TEXT CHECK (char_length(note) <= 2000),
  snapshot_id UUID,
  published_by UUID NOT NULL,
  published_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  deleted_at TIMESTAMPTZ,
  UNIQUE (org_id, id),
  UNIQUE (org_id, label),
  FOREIGN KEY (org_id, snapshot_id) REFERENCES snapshots(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (published_by) REFERENCES users(id)
);
CREATE INDEX library_versions_snapshot_id_fkey_idx ON library_versions (org_id, snapshot_id);
CREATE INDEX library_versions_published_by_fkey_idx ON library_versions (published_by);
ALTER TABLE library_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE library_versions FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON library_versions TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON library_versions AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY support_read_only_i ON library_versions AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON library_versions AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON library_versions AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON library_versions FROM shasmi_app;
GRANT SELECT, INSERT ON library_versions TO shasmi_app;
GRANT DELETE ON library_versions TO shasmi_purger;

-- T10 seam: regional price books built on a library version.
CREATE TABLE price_books (
  id UUID PRIMARY KEY,
  org_id UUID NOT NULL REFERENCES orgs(id),
  name TEXT NOT NULL CHECK (char_length(name) BETWEEN 1 AND 80),
  region TEXT CHECK (char_length(region) <= 60),
  currency CHAR(3) NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
  library_version_id UUID,
  version BIGINT NOT NULL DEFAULT 1,
  deleted_at TIMESTAMPTZ,
  UNIQUE (org_id, id),
  UNIQUE (org_id, name),
  FOREIGN KEY (org_id, library_version_id) REFERENCES library_versions(org_id, id) ON DELETE RESTRICT
);
CREATE INDEX price_books_library_version_id_fkey_idx ON price_books (org_id, library_version_id);
ALTER TABLE price_books ENABLE ROW LEVEL SECURITY;
ALTER TABLE price_books FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON price_books TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON price_books AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY support_read_only_i ON price_books AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON price_books AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON price_books AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON price_books FROM shasmi_app;
GRANT SELECT, INSERT, UPDATE ON price_books TO shasmi_app;
GRANT DELETE ON price_books TO shasmi_purger;

-- Columns added above that point at the new tables.
ALTER TABLE awards ADD CONSTRAINT awards_alternate_fkey
  FOREIGN KEY (org_id, alternate_id) REFERENCES package_alternates(org_id, id) ON DELETE RESTRICT;
CREATE INDEX awards_alternate_fkey_idx ON awards (org_id, alternate_id);
ALTER TABLE quote_lines ADD CONSTRAINT quote_lines_alternate_fkey
  FOREIGN KEY (org_id, alternate_id) REFERENCES package_alternates(org_id, id) ON DELETE RESTRICT;
CREATE INDEX quote_lines_alternate_fkey_idx ON quote_lines (org_id, alternate_id);
ALTER TABLE takeoff_markups ADD CONSTRAINT takeoff_markups_viewport_fkey
  FOREIGN KEY (org_id, viewport_id) REFERENCES sheet_viewports(org_id, id) ON DELETE RESTRICT;
CREATE INDEX takeoff_markups_viewport_fkey_idx ON takeoff_markups (org_id, viewport_id);

-- 4 ---------------------------------------------------------------------------------------------
INSERT INTO permissions (key, module, description, tier, external_ok, field_class) VALUES
  ('procurement.edit','procurement','Set up packages, enter and level quotes','LOW',false,NULL),
  ('vendor.manage','procurement','Keep the subcontractor and supplier directory','LOW',false,NULL),
  ('contract.edit','post_contract','Edit the contract terms, schedules and milestone plan','HIGH',false,NULL),
  ('contract.lock','post_contract','Freeze the contract BOQ at award','CRITICAL',false,NULL),
  ('measurement.record','post_contract','Record measured work, dayworks and spend against contract sums','LOW',false,NULL),
  ('claim.manage','post_contract','Keep the claims register','HIGH',false,NULL),
  ('takeoff.edit','takeoff','Upload drawings and measure on them','LOW',false,NULL),
  ('cashflow.edit','schedule','Set cash flow assumptions and the monthly plan','HIGH',false,NULL),
  ('costcode.manage','boq','Keep the company cost codes','LOW',false,NULL);

RESET ROLE;
RESET search_path;
