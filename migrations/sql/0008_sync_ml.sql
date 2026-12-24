-- 0008: what track T5 (sync and ML seams) needs. Additive.
--  1. suggestions: model proposals that a person accepts or dismisses (models only propose; the accepted
--     command runs through the command bus with the person's own permissions).
--  2. permission keys sync.checkout and suggestion.accept (scope PROJECT, tier LOW, internal only).
--     No built-in role templates are stored in the database yet, so no role gets them here; the code that
--     seeds an org's roles grants them to the roles holding boq.rate.edit or ra.edit (0007).
--  3. devices.last_package_sha256: the cloud checks each upload's prev_package_sha256 against it (B3).
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;

-- 1 ---------------------------------------------------------------------------------------------
CREATE TABLE suggestions (
  id           UUID PRIMARY KEY,
  org_id       UUID NOT NULL REFERENCES orgs(id),
  project_id   UUID,
  kind         TEXT NOT NULL CHECK (kind IN ('RATE_MATCH','CLASSIFY_ITEM','EXTRACT_ROWS')),
  subject_id   UUID,                              -- the item or node it is about
  proposal     JSONB NOT NULL                     -- the Command a person would run; decimals as strings
               CHECK (jsonb_typeof(proposal) = 'object'
                      AND NOT jsonb_path_exists(proposal, '$.** ? (@.type() == "number" && @ != @.floor())')),
  explanation  TEXT NOT NULL CHECK (length(explanation) <= 2000),
  model        TEXT NOT NULL CHECK (length(model) <= 80),   -- model id and version, for the audit trail
  score        d_ratio,
  status       TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN','ACCEPTED','DISMISSED')),
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  decided_by   UUID REFERENCES users(id),
  decided_at   TIMESTAMPTZ,
  command_id   UUID,                              -- client_command_id of the accepted command
  version      BIGINT NOT NULL DEFAULT 1,
  deleted_at   TIMESTAMPTZ,
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE CASCADE,
  CHECK ((status = 'OPEN') = (decided_by IS NULL)),
  CHECK ((status = 'OPEN') = (decided_at IS NULL)),
  CHECK ((status = 'ACCEPTED') = (command_id IS NOT NULL))
);
CREATE INDEX suggestions_org_id_fkey_idx ON suggestions (org_id);
CREATE INDEX suggestions_project_id_fkey_idx ON suggestions (org_id, project_id);
CREATE INDEX suggestions_decided_by_fkey_idx ON suggestions (decided_by);
CREATE INDEX suggestions_open ON suggestions (org_id, project_id, subject_id) WHERE status = 'OPEN' AND deleted_at IS NULL;
ALTER TABLE suggestions ENABLE ROW LEVEL SECURITY;
ALTER TABLE suggestions FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON suggestions TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY member_only ON suggestions AS RESTRICTIVE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))
  WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()));
CREATE POLICY project_member ON suggestions AS RESTRICTIVE TO shasmi_app
  USING (project_id IS NULL OR (SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
  WITH CHECK (project_id IS NULL OR (SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]);
CREATE POLICY support_read_only_i ON suggestions AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_u ON suggestions AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
CREATE POLICY support_read_only_d ON suggestions AS RESTRICTIVE FOR DELETE TO shasmi_app
  USING (COALESCE((SELECT shasmi.current_support_scope()), 'RW') <> 'READ');
REVOKE ALL ON suggestions FROM shasmi_app;            -- default privileges grant more; tombstones only
GRANT SELECT, INSERT, UPDATE ON suggestions TO shasmi_app;
GRANT DELETE ON suggestions TO shasmi_purger;

-- 3 ---------------------------------------------------------------------------------------------
ALTER TABLE devices ADD COLUMN last_package_sha256 TEXT CHECK (last_package_sha256 ~ '^[0-9a-f]{64}$');

-- 2 ---------------------------------------------------------------------------------------------
INSERT INTO permissions (key, module, description, tier, external_ok, field_class) VALUES
  ('sync.checkout','sync','Check out part of a project to work on it offline','LOW',false,NULL),
  ('suggestion.accept','ml','Accept or dismiss a model suggestion; the change itself needs its own key','LOW',false,NULL);

RESET ROLE;
RESET search_path;

