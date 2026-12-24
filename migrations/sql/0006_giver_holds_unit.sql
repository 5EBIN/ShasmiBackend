-- 0006: a UNIT grant covers the PROJECT, PACKAGE and BILL nodes of projects in that unit or below (the
-- scope-tree rule: a grant covers everything below it). 0004 matched UNIT grants only against UNIT nodes.
-- Same rule as the Python loader after T2's fix (main e2416fc). SQL from T2 (project files
-- shasmi/t2/giver_holds_unit_fix.sql); visible_project_ids() goes through giver_holds(), so it needs no change.
SET LOCAL ROLE shasmi_owner;
CREATE OR REPLACE FUNCTION shasmi.giver_holds(p_giver uuid, p_kind text, p_scope uuid, p_project uuid, p_keys text[])
  RETURNS boolean LANGUAGE sql STABLE SET search_path = '' AS $$
  SELECT EXISTS (
    SELECT 1 FROM shasmi.role_assignments a
      JOIN shasmi.role_permissions rp ON rp.role_id = a.role_id AND rp.permission_key = ANY (p_keys)
      LEFT JOIN shasmi.org_units gu ON a.scope_kind = 'UNIT' AND gu.id = a.scope_id AND gu.org_id = a.org_id
      LEFT JOIN shasmi.org_units du ON p_kind = 'UNIT' AND du.id = p_scope AND du.org_id = a.org_id
     WHERE a.org_id = shasmi.current_org_id() AND a.user_id = p_giver
       AND a.revoked_at IS NULL AND a.deleted_at IS NULL
       AND a.valid_from <= now() AND (a.valid_until IS NULL OR a.valid_until > now())
       AND (a.scope_kind = 'ORG'
            OR (a.scope_kind = 'UNIT' AND p_kind = 'UNIT' AND du.path OPERATOR(extensions.<@) gu.path)
            OR (a.scope_kind = 'UNIT' AND p_kind IN ('PROJECT','PACKAGE','BILL') AND EXISTS (
                  SELECT 1 FROM shasmi.unit_projects up
                    JOIN shasmi.org_units pu ON pu.id = up.unit_id AND pu.org_id = up.org_id
                   WHERE up.org_id = a.org_id AND up.member_project = p_project
                     AND pu.path OPERATOR(extensions.<@) gu.path))
            OR (a.scope_kind = 'PROJECT' AND p_kind IN ('PROJECT','PACKAGE','BILL') AND a.scope_id = p_project)
            OR (a.scope_kind = p_kind AND p_kind IN ('PACKAGE','BILL') AND a.scope_id = p_scope))) $$;
RESET ROLE;
