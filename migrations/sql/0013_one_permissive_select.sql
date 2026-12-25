-- 0013: DB gate G05 (one permissive policy per table and command, Supabase splinter 0006) failed since
-- 0010 added provisioner_read beside the existing permissive SELECT policies on orgs and org_memberships.
-- Same access, one permissive policy per command:
--  * orgs: provisioner_read folds into org_self (the only permissive SELECT policy).
--  * org_memberships: org_isolation (FOR ALL) splits per command; only its SELECT policy also lets
--    shasmi_provisioner read (as provisioner_read did), so writes stay bound to the current org.
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;

DROP POLICY provisioner_read ON orgs;
DROP POLICY org_self ON orgs;
CREATE POLICY org_self ON orgs AS PERMISSIVE FOR SELECT TO shasmi_app
  USING (id = (SELECT shasmi.current_org_id()) OR current_user = 'shasmi_provisioner');

DROP POLICY provisioner_read ON org_memberships;
DROP POLICY org_isolation ON org_memberships;
CREATE POLICY org_isolation ON org_memberships AS PERMISSIVE FOR SELECT TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id()) OR current_user = 'shasmi_provisioner');
CREATE POLICY org_isolation_insert ON org_memberships AS PERMISSIVE FOR INSERT TO shasmi_app
  WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY org_isolation_update ON org_memberships AS PERMISSIVE FOR UPDATE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()));
CREATE POLICY org_isolation_delete ON org_memberships AS PERMISSIVE FOR DELETE TO shasmi_app
  USING (org_id = (SELECT shasmi.current_org_id()));

RESET ROLE;
RESET search_path;
