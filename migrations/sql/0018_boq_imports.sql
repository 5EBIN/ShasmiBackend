-- 0018: spreadsheet import into the BOQ (Sprint 2 track S3). Additive.
-- boq_imports: one uploaded xlsx or CSV bill and what its parse found. The file itself and the parsed
-- rows live in object storage under org/{org_id}/imports/{id}/ (StoragePort); this row keeps the keys,
-- the file's SHA-256, the sheets and suggested column mapping, and the issues (never cell values that
-- hold rates). Status moves PARSING -> READY | FAILED -> APPLIED. Tombstones only, like every org table.
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;

CREATE TABLE boq_imports (
  id              UUID PRIMARY KEY,
  org_id          UUID NOT NULL REFERENCES orgs(id),
  project_id      UUID NOT NULL,
  file_name       TEXT NOT NULL CHECK (length(file_name) BETWEEN 1 AND 200),
  size_bytes      BIGINT NOT NULL CHECK (size_bytes BETWEEN 1 AND 26214400),
  sha256          TEXT NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  source_key      TEXT NOT NULL CHECK (length(source_key) <= 300),
  parsed_key      TEXT CHECK (length(parsed_key) <= 300),
  status          TEXT NOT NULL DEFAULT 'PARSING' CHECK (status IN ('PARSING','READY','FAILED','APPLIED')),
  sheets          JSONB NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(sheets) = 'array'),
  mapping         JSONB NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(mapping) = 'array'),
  issues          JSONB NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(issues) = 'array'),
  applied_bill_id UUID,
  requested_by    UUID NOT NULL REFERENCES users(id),
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  version         BIGINT NOT NULL DEFAULT 1,
  deleted_at      TIMESTAMPTZ,
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE CASCADE,
  CHECK ((status = 'APPLIED') = (applied_bill_id IS NOT NULL)),
  CHECK (status IN ('PARSING','FAILED') OR parsed_key IS NOT NULL)
);
CREATE INDEX boq_imports_org_id_fkey_idx ON boq_imports (org_id);
CREATE INDEX boq_imports_project_id_fkey_idx ON boq_imports (org_id, project_id);
CREATE INDEX boq_imports_requested_by_fkey_idx ON boq_imports (requested_by);
ALTER TABLE boq_imports ENABLE ROW LEVEL SECURITY;
ALTER TABLE boq_imports FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON boq_imports TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON boq_imports AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON boq_imports AS RESTRICTIVE TO shasmi_app
  USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON boq_imports AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON boq_imports AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON boq_imports AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON boq_imports FROM shasmi_app;            -- default privileges grant more; tombstones only
GRANT SELECT, INSERT, UPDATE ON boq_imports TO shasmi_app;
GRANT DELETE ON boq_imports TO shasmi_purger;

RESET ROLE;
RESET search_path;
