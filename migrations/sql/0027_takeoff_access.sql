-- 0027 (Sprint 3 T4): who may see and measure takeoff. Decided Dec 26 on Sebin's delegation ("search net
-- ... see what's best and start"), from OWASP's authorization guidance (least privilege, deny by
-- default; Authorization Cheat Sheet): measuring is for internal estimating roles, viewing for internal
-- project roles, and external users get neither.
--  1. Permission takeoff.read: see a project's drawing sheets, measurements, legend, tool sets, model
--     files and takeoff exports. Internal only (external_ok false), like takeoff.edit.
--  2. Existing internal roles that edit quantities (boq.qty.edit) get takeoff.edit; existing internal
--     roles that read projects (project.read) get takeoff.read. The role templates default the same way,
--     and admins can take either off any role (as with library.read in 0020).
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;

INSERT INTO permissions (key, module, description, tier, external_ok, field_class) VALUES
  ('takeoff.read','takeoff','See drawing sheets, measurements and the takeoff legend','LOW',false,NULL);

INSERT INTO role_permissions (role_id, permission_key, org_id)
SELECT r.id, 'takeoff.edit', r.org_id FROM roles r
 WHERE r.audience = 'INTERNAL'
   AND EXISTS (SELECT 1 FROM role_permissions rp WHERE rp.role_id = r.id AND rp.permission_key = 'boq.qty.edit')
   AND NOT EXISTS (SELECT 1 FROM role_permissions rp WHERE rp.role_id = r.id AND rp.permission_key = 'takeoff.edit');

INSERT INTO role_permissions (role_id, permission_key, org_id)
SELECT r.id, 'takeoff.read', r.org_id FROM roles r
 WHERE r.audience = 'INTERNAL'
   AND EXISTS (SELECT 1 FROM role_permissions rp WHERE rp.role_id = r.id AND rp.permission_key = 'project.read')
   AND NOT EXISTS (SELECT 1 FROM role_permissions rp WHERE rp.role_id = r.id AND rp.permission_key = 'takeoff.read');

RESET ROLE;
RESET search_path;
