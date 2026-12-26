-- 0023: what track T1 (revision compare) needs. Additive.
--  1. snapshots.detail_kept: true when the snapshot also froze the rate build-ups and project resources
--     (every snapshot from this migration on). Older snapshots compare at BOQ depth only.
--  2. snapshot_worksheet_lines: the frozen build-up lines of the snapshot's live items.
--  3. snapshot_resources: the frozen project resources (rate, unit, demand) of the snapshot.
-- Both are history: append-only for the app (SELECT and INSERT only), like snapshot_lines (0019).
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;

-- 1 ---------------------------------------------------------------------------------------------
ALTER TABLE snapshots ADD COLUMN detail_kept BOOLEAN NOT NULL DEFAULT false;

-- 2 ---------------------------------------------------------------------------------------------
CREATE TABLE snapshot_worksheet_lines (
  org_id        UUID NOT NULL REFERENCES orgs(id),
  snapshot_id   UUID NOT NULL,
  project_id    UUID NOT NULL,
  line_id       UUID NOT NULL,                              -- the live worksheet line it was copied from
  item_node_id  UUID NOT NULL,
  sort_key      TEXT NOT NULL,
  line_type     TEXT NOT NULL CHECK (line_type IN ('RESOURCE','VARIABLE','COMMENT','SUBTOTAL')),
  resource_id   UUID,
  resource_code TEXT,
  var_name      TEXT,
  label         TEXT,
  formula_expr  TEXT,
  coefficient   d_coeff NOT NULL,
  wastage_pct   d_pct NOT NULL,
  per           d_factor NOT NULL,
  line_amount   d_rate NOT NULL,
  deleted_at    TIMESTAMPTZ,                                -- sync tombstone rule (SG1); never set today
  PRIMARY KEY (org_id, snapshot_id, line_id),
  FOREIGN KEY (org_id, snapshot_id) REFERENCES snapshots(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT
);
CREATE INDEX snapshot_worksheet_lines_project_id_fkey_idx ON snapshot_worksheet_lines (org_id, project_id);
ALTER TABLE snapshot_worksheet_lines ENABLE ROW LEVEL SECURITY;
ALTER TABLE snapshot_worksheet_lines FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON snapshot_worksheet_lines TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON snapshot_worksheet_lines AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON snapshot_worksheet_lines AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON snapshot_worksheet_lines AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON snapshot_worksheet_lines AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON snapshot_worksheet_lines AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON snapshot_worksheet_lines FROM shasmi_app;          -- default privileges grant more; history is append-only
GRANT SELECT, INSERT ON snapshot_worksheet_lines TO shasmi_app;
GRANT DELETE ON snapshot_worksheet_lines TO shasmi_purger;

-- 3 ---------------------------------------------------------------------------------------------
CREATE TABLE snapshot_resources (
  org_id        UUID NOT NULL REFERENCES orgs(id),
  snapshot_id   UUID NOT NULL,
  project_id    UUID NOT NULL,
  resource_id   UUID NOT NULL,                              -- the live project resource it was copied from
  resource_code TEXT NOT NULL,
  resource_kind TEXT NOT NULL,
  category      CHAR(1) NOT NULL,
  description   TEXT NOT NULL,
  unit          TEXT NOT NULL,
  currency      CHAR(3),
  per           d_factor NOT NULL,
  base_rate     d_rate NOT NULL,
  net_qty       d_qty NOT NULL,
  deleted_at    TIMESTAMPTZ,                                -- sync tombstone rule (SG1); never set today
  PRIMARY KEY (org_id, snapshot_id, resource_id),
  FOREIGN KEY (org_id, snapshot_id) REFERENCES snapshots(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT
);
CREATE INDEX snapshot_resources_project_id_fkey_idx ON snapshot_resources (org_id, project_id);
ALTER TABLE snapshot_resources ENABLE ROW LEVEL SECURITY;
ALTER TABLE snapshot_resources FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON snapshot_resources TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON snapshot_resources AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON snapshot_resources AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON snapshot_resources AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON snapshot_resources AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON snapshot_resources AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON snapshot_resources FROM shasmi_app;          -- default privileges grant more; history is append-only
GRANT SELECT, INSERT ON snapshot_resources TO shasmi_app;
GRANT DELETE ON snapshot_resources TO shasmi_purger;

RESET ROLE;
RESET search_path;
