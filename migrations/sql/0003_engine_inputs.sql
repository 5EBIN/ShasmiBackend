-- 0003: engine inputs that schema v0.6 lacked (reported by track T1). Additive only: new nullable or
-- defaulted columns, one new domain, one new table. Existing rows keep their meaning.
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;

-- Percentage addition on PC and daywork sums: may be negative (a daywork discount), never -100 or below.
CREATE DOMAIN d_signed_pct AS NUMERIC(9,4) CHECK (VALUE > -100);

-- Items: plug category, lump sum, typed rate override, provisional sums.
ALTER TABLE boq_nodes
  ADD COLUMN plug_category     CHAR(1) NOT NULL DEFAULT 'S' CHECK (plug_category IN ('M','L','P','S','O')),
  ADD COLUMN lump_sum          d_amount,                -- PLUG by lump sum: BOQ rate = lump / qty (rate stands)
  ADD COLUMN rate_override     d_rate,                  -- typed rate; the build-up is kept
  ADD COLUMN rate_override_basis TEXT CHECK (rate_override_basis IN ('NET','GROSS')),
  ADD COLUMN sum_kind          TEXT CHECK (sum_kind IN ('PS','PC','DAYWORK')),
  ADD COLUMN sum_amount        d_amount,
  ADD COLUMN addition_pct      d_signed_pct NOT NULL DEFAULT 0,
  ADD CONSTRAINT boq_nodes_override_pair CHECK ((rate_override IS NULL) = (rate_override_basis IS NULL)),
  ADD CONSTRAINT boq_nodes_provisional_sum CHECK (
        pricing_mode <> 'PROVISIONAL' OR (sum_kind IS NOT NULL AND sum_amount IS NOT NULL)),
  ADD CONSTRAINT boq_nodes_ps_no_addition CHECK (sum_kind IS DISTINCT FROM 'PS' OR addition_pct = 0),
  ADD CONSTRAINT boq_nodes_item_only_pricing CHECK (
        node_type = 'ITEM' OR (lump_sum IS NULL AND rate_override IS NULL AND sum_kind IS NULL));

-- Worksheet lines: each line has its own basis (rate per 100 m2 -> per = 100).
ALTER TABLE boq_worksheet_lines ADD COLUMN per d_factor NOT NULL DEFAULT 1;

-- Resources: own currency (NULL = project currency) and the quantity a complex recipe makes.
ALTER TABLE project_resources
  ADD COLUMN currency CHAR(3) CHECK (currency ~ '^[A-Z]{3}$'),
  ADD COLUMN per      d_factor NOT NULL DEFAULT 1;

-- Exchange rates into the project currency: 1 unit of currency = rate units of project currency.
CREATE TABLE project_fx_rates (
  id          UUID PRIMARY KEY,
  org_id      UUID NOT NULL REFERENCES orgs(id),
  project_id  UUID NOT NULL,
  currency    CHAR(3) NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
  rate        d_factor NOT NULL,
  rate_date   DATE,
  source      TEXT,
  version     BIGINT NOT NULL DEFAULT 1,
  deleted_at  TIMESTAMPTZ,
  UNIQUE (org_id, id),
  UNIQUE (project_id, currency),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE CASCADE
);
CREATE INDEX project_fx_rates_org_id_fkey_idx ON project_fx_rates (org_id);
CREATE INDEX project_fx_rates_project_id_fkey_idx ON project_fx_rates (org_id, project_id);
ALTER TABLE project_fx_rates ENABLE ROW LEVEL SECURITY;
ALTER TABLE project_fx_rates FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON project_fx_rates TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON project_fx_rates AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON project_fx_rates AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR ((SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]))
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR ((SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]));
CREATE POLICY support_read_only_i ON project_fx_rates AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON project_fx_rates AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON project_fx_rates AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON project_fx_rates FROM shasmi_app;          -- default privileges grant more; tombstones only
GRANT SELECT, INSERT, UPDATE ON project_fx_rates TO shasmi_app;
GRANT DELETE ON project_fx_rates TO shasmi_purger;

RESET ROLE;
RESET search_path;
