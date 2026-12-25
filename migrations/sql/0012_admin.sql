-- 0012: what the company admin area needs that 0001-0011 don't have yet. Additive only.
--  1. Permission keys for the admin area (RBAC design section 4: org.members.manage, org.roles.manage,
--     org.policies.manage, org.sso.manage, support.grant, org.billing are CRITICAL), plus
--     org.units.manage (the branch tree decides who sees what, so CRITICAL too), org.audit.read and
--     project.move (design section 2: moving a project changes who sees it).
--  2. devices.approved_by / approved_at / name: an Admin approves a laptop before it counts as a
--     registered device (design section 3, workspace binding).
--     Sebin's three extra roles (Dec 25) need project.members.manage (project administrator: grants on
--     one project, only keys they hold), finance.read + payment.record (finance/accounts) and
--     tender.docs.issue (document controller).
--  3. version on the admin roots edited with If-Match (roles, access_policies, org_units,
--     approval_limits, org_settings).
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;

INSERT INTO permissions (key, module, description, tier, external_ok, field_class) VALUES
  ('org.members.manage','admin','Invite, suspend and remove members; give and take back roles','CRITICAL',false,NULL),
  ('org.roles.manage','admin','Create and change custom roles and approval limits','CRITICAL',false,NULL),
  ('org.units.manage','admin','Create, rename and remove branches, divisions and regions','CRITICAL',false,NULL),
  ('org.policies.manage','admin','Set access rules, approve devices and change security settings','CRITICAL',false,NULL),
  ('org.sso.manage','admin','Set up company single sign-on','CRITICAL',false,NULL),
  ('support.grant','admin','Let Shasmi support into the company for up to 72 hours','CRITICAL',false,NULL),
  ('org.billing','admin','See and change the plan and billing','CRITICAL',false,NULL),
  ('org.audit.read','admin','Read the permission change log and the access review','HIGH',false,NULL),
  ('project.move','project','Move a project to another branch (changes who sees it)','HIGH',false,NULL),
  ('project.members.manage','project','Give and take back roles on this project (project administrator)','HIGH',false,NULL),
  ('finance.read','post_contract','See IPCs, retention and cash flow','HIGH',false,NULL),
  ('payment.record','post_contract','Record payments received','HIGH',false,NULL),
  ('tender.docs.issue','procurement','Issue tender documents and addenda','HIGH',false,NULL);

ALTER TABLE devices
  ADD COLUMN name        TEXT CHECK (char_length(name) <= 120),
  ADD COLUMN approved_by UUID REFERENCES users(id),
  ADD COLUMN approved_at TIMESTAMPTZ,
  ADD CONSTRAINT devices_approval_pair CHECK ((approved_at IS NULL) = (approved_by IS NULL));
CREATE INDEX devices_approved_by_idx ON devices (approved_by);

ALTER TABLE roles           ADD COLUMN version BIGINT NOT NULL DEFAULT 1;
ALTER TABLE access_policies ADD COLUMN version BIGINT NOT NULL DEFAULT 1;
ALTER TABLE org_units       ADD COLUMN version BIGINT NOT NULL DEFAULT 1;
ALTER TABLE approval_limits ADD COLUMN version BIGINT NOT NULL DEFAULT 1;
ALTER TABLE org_settings    ADD COLUMN version BIGINT NOT NULL DEFAULT 1;

-- 4. Owners and Admins see every project's id, code, name and branch (no BOQ, no cost) so they can
--    give project roles (Sebin, Dec 25). The list comes from a SECURITY DEFINER function owned by
--    shasmi_provisioner that checks the caller is an ACTIVE Owner or Admin of the bound org; the
--    projects visibility policy lets only shasmi_provisioner (which runs only its own functions,
--    search_path pinned) past the project grant check. Org isolation and membership still apply.
DROP POLICY project_member ON projects;
CREATE POLICY project_member ON projects AS RESTRICTIVE FOR ALL TO shasmi_app
  USING (current_user = 'shasmi_provisioner' OR (SELECT has_org_wide_access())
         OR (SELECT visible_project_ids()) @> ARRAY[id])
  WITH CHECK (true);

SET LOCAL ROLE shasmi_provisioner;
CREATE FUNCTION shasmi_priv.project_directory()
  RETURNS TABLE (id uuid, code text, name text, unit_id uuid, archived_at timestamptz, version bigint)
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
  SELECT p.id, p.code, p.name, p.unit_id, p.archived_at, p.version FROM shasmi.projects p
   WHERE p.org_id = shasmi.current_org_id() AND p.deleted_at IS NULL
     AND EXISTS (SELECT 1 FROM shasmi.org_memberships m WHERE m.org_id = shasmi.current_org_id()
                  AND m.user_id = shasmi.current_user_id() AND m.status = 'ACTIVE' AND m.org_role IN ('OWNER','ADMIN'))
   ORDER BY p.code, p.id
$$;
REVOKE ALL ON FUNCTION shasmi_priv.project_directory() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION shasmi_priv.project_directory() TO shasmi_app;

RESET ROLE;
RESET search_path;
