-- 0020: company library read access (Sebin, Dec 25: "this is good", on the coordinator's proposal).
--  1. Permission library.read: use the company library (the org's MASTER project): read its resources,
--     recipes, markups and exchange rates, and copy them into projects. Held at any scope it counts
--     company-wide (the library is shared), checked in Python by grants.effective_keys (ANY_SCOPE_KEYS).
--     Editing the library stays ra.edit/markup.edit/project.edit on the MASTER project; approving a rate
--     stays library.rate.approve (CRITICAL). Internal only (external_ok false).
--  2. can_read_library(): the signed-in user holds library.read in a live internal role assignment or
--     delegation (any scope), or has org-wide access. library_project_ids(): the org's MASTER project ids when they can.
--  3. RLS: the project_member policy of projects, project_resources, complex_resource_lines,
--     markup_rules and project_fx_rates also lets such a user READ the MASTER project's rows. WITH CHECK
--     is unchanged, shasmi_app has no DELETE on these tables, and a new restrictive UPDATE policy on
--     projects keeps the old visibility, so nothing about writing the library changes.
--  4. Existing internal roles that edit build-ups (ra.edit) get library.read (the role templates default
--     it for estimating roles); admins can take it off any role.
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;

INSERT INTO permissions (key, module, description, tier, external_ok, field_class) VALUES
  ('library.read','library','Use the company library: read its resources, recipes and rates, copy them into projects','LOW',false,NULL);

CREATE FUNCTION can_read_library() RETURNS boolean LANGUAGE sql STABLE SET search_path = '' AS $$
  SELECT (SELECT shasmi.has_org_wide_access()) OR EXISTS (
    SELECT 1 FROM shasmi.role_assignments a
      JOIN shasmi.role_permissions rp ON rp.role_id = a.role_id AND rp.org_id = a.org_id
      JOIN shasmi.roles r ON r.id = a.role_id AND r.org_id = a.org_id
     WHERE a.org_id = shasmi.current_org_id() AND a.user_id = shasmi.current_user_id()
       AND rp.permission_key = 'library.read' AND r.audience = 'INTERNAL'
       AND a.revoked_at IS NULL AND a.valid_from <= now() AND (a.valid_until IS NULL OR a.valid_until > now()))
  OR EXISTS (SELECT 1 FROM shasmi.delegations d
     WHERE d.org_id = shasmi.current_org_id() AND d.to_user_id = shasmi.current_user_id()
       AND d.revoked_at IS NULL AND d.deleted_at IS NULL AND d.valid_until > now()
       AND 'library.read' = ANY(d.permission_keys)
       AND shasmi.giver_holds(d.from_user_id, d.scope_kind, d.scope_id, d.scope_project_id, d.permission_keys)) $$;

CREATE FUNCTION library_project_ids() RETURNS uuid[] LANGUAGE sql STABLE SET search_path = '' AS $$
  SELECT CASE WHEN shasmi.can_read_library() THEN coalesce(
    (SELECT array_agg(p.id) FROM shasmi.projects p
      WHERE p.org_id = shasmi.current_org_id() AND p.kind = 'MASTER' AND p.deleted_at IS NULL), '{}')
  ELSE '{}' END $$;

GRANT EXECUTE ON FUNCTION can_read_library(), library_project_ids() TO shasmi_app, shasmi_provisioner;

ALTER POLICY project_member ON projects
  USING ((CURRENT_USER = 'shasmi_provisioner'::name) OR (SELECT shasmi.has_org_wide_access())
         OR ((SELECT shasmi.visible_project_ids()) @> ARRAY[id])
         OR (kind = 'MASTER' AND (SELECT shasmi.can_read_library())));
CREATE POLICY project_member_u ON projects AS RESTRICTIVE FOR UPDATE TO shasmi_app
  USING ((CURRENT_USER = 'shasmi_provisioner'::name) OR (SELECT shasmi.has_org_wide_access())
         OR ((SELECT shasmi.visible_project_ids()) @> ARRAY[id]));

ALTER POLICY project_member ON project_resources
  USING ((project_id IS NULL) OR (SELECT shasmi.has_org_wide_access())
         OR ((SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
         OR ((SELECT shasmi.library_project_ids()) @> ARRAY[project_id]));
ALTER POLICY project_member ON complex_resource_lines
  USING ((project_id IS NULL) OR (SELECT shasmi.has_org_wide_access())
         OR ((SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
         OR ((SELECT shasmi.library_project_ids()) @> ARRAY[project_id]));
ALTER POLICY project_member ON markup_rules
  USING ((project_id IS NULL) OR (SELECT shasmi.has_org_wide_access())
         OR ((SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
         OR ((SELECT shasmi.library_project_ids()) @> ARRAY[project_id]));
ALTER POLICY project_member ON project_fx_rates
  USING ((SELECT shasmi.has_org_wide_access())
         OR ((SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])
         OR ((SELECT shasmi.library_project_ids()) @> ARRAY[project_id]));

INSERT INTO role_permissions (role_id, permission_key, org_id)
SELECT r.id, 'library.read', r.org_id FROM roles r
 WHERE r.audience = 'INTERNAL'
   AND EXISTS (SELECT 1 FROM role_permissions rp WHERE rp.role_id = r.id AND rp.permission_key = 'ra.edit')
   AND NOT EXISTS (SELECT 1 FROM role_permissions rp WHERE rp.role_id = r.id AND rp.permission_key = 'library.read');

RESET ROLE;
RESET search_path;
