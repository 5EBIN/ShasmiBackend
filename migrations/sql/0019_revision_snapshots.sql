-- 0019: what track S1 (BOQ core) needs for tender revisions. Additive.
--  1. snapshot_lines: the frozen BOQ of a snapshot, one row per node in tree order, so a revision diff is a
--     query and needs no object storage (desktop-lite has none). Append-only: no UPDATE or DELETE for the app.
--  2. snapshots.storage_key becomes optional: the .shasmi package in object storage is written when the
--     storage adapter lands (S4); until then the lines above are the snapshot. payload_sha256 still covers them.
--  3. boq_revisions: who froze it, an optional note, and a list index (newest first per project).
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;

-- 1 ---------------------------------------------------------------------------------------------
CREATE TABLE snapshot_lines (
  org_id          UUID NOT NULL REFERENCES orgs(id),
  snapshot_id     UUID NOT NULL,
  project_id      UUID NOT NULL,
  seq             INT NOT NULL CHECK (seq >= 1),             -- tree order (depth first, siblings by key)
  node_id         UUID NOT NULL,                              -- the live node it was copied from
  parent_id       UUID,
  node_type       TEXT NOT NULL CHECK (node_type IN ('BILL','LEVEL','SUBLEVEL','ITEM','NOTE')),
  ref_code        TEXT,
  description     TEXT NOT NULL,
  unit            TEXT,
  qty             d_qty,
  status          TEXT NOT NULL CHECK (status IN ('ACTIVE','OMITTED')),
  pricing_mode    TEXT NOT NULL,
  net_unit_rate   d_rate NOT NULL,
  gross_unit_rate d_rate NOT NULL,
  net_total       d_amount NOT NULL,
  gross_total     d_amount NOT NULL,
  deleted_at      TIMESTAMPTZ,                                -- sync tombstone rule (SG1); never set today
  PRIMARY KEY (org_id, snapshot_id, seq),
  UNIQUE (org_id, snapshot_id, node_id),
  FOREIGN KEY (org_id, snapshot_id) REFERENCES snapshots(org_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE RESTRICT
);
CREATE INDEX snapshot_lines_project_id_fkey_idx ON snapshot_lines (org_id, project_id);
ALTER TABLE snapshot_lines ENABLE ROW LEVEL SECURITY;
ALTER TABLE snapshot_lines FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON snapshot_lines TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON snapshot_lines AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON snapshot_lines AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON snapshot_lines AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON snapshot_lines AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON snapshot_lines AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON snapshot_lines FROM shasmi_app;          -- default privileges grant more; history is append-only
GRANT SELECT, INSERT ON snapshot_lines TO shasmi_app;
GRANT DELETE ON snapshot_lines TO shasmi_purger;

-- 2 ---------------------------------------------------------------------------------------------
ALTER TABLE snapshots ALTER COLUMN storage_key DROP NOT NULL;

-- 3 ---------------------------------------------------------------------------------------------
ALTER TABLE boq_revisions ADD COLUMN created_by UUID REFERENCES users(id);
ALTER TABLE boq_revisions ADD COLUMN note TEXT CHECK (length(note) <= 2000);
CREATE INDEX boq_revisions_created_by_fkey_idx ON boq_revisions (created_by);
CREATE INDEX boq_revisions_newest ON boq_revisions (org_id, project_id, created_at DESC, id DESC);

RESET ROLE;
RESET search_path;
