-- 0011: every sign-in is for one company (Sebin's decision, Dec 25): a person working for two companies
-- signs in to each through that company's own address or company code, and nothing lists their other
-- companies. So the cross-org list from 0010 goes, and a session carries the one org it was opened for.
--  1. DROP shasmi_priv.my_orgs() (unused; never exposed by a route).
--  2. shasmi_priv.member_org(code): the id of the org with that company code (orgs.slug) if the bound
--     user is an ACTIVE member of it, else NULL, so an unknown company and a company you're not in look
--     the same. SECURITY DEFINER owned by shasmi_provisioner, search_path pinned, EXECUTE for shasmi_app.
--  3. auth_sessions.org_id: the session's org. A NULL org (sign-up, later) opens no org route.
--  4. The company code (orgs.slug) is a DNS label of 2-63 characters: a-z, 0-9 and inner hyphens, not one
--     of the platform's own host names (RFC 1035 2.3.1 label rules; the web and desktop apps check the same).
SET LOCAL ROLE shasmi_provisioner;
DROP FUNCTION shasmi_priv.my_orgs();
CREATE FUNCTION shasmi_priv.member_org(p_code text) RETURNS uuid
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
  SELECT o.id FROM shasmi.orgs o JOIN shasmi.org_memberships m ON m.org_id = o.id
   WHERE o.slug = pg_catalog.lower(p_code) AND m.user_id = shasmi.current_user_id() AND m.status = 'ACTIVE'
$$;
REVOKE ALL ON FUNCTION shasmi_priv.member_org(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION shasmi_priv.member_org(text) TO shasmi_app;

SET LOCAL ROLE shasmi_owner;
ALTER TABLE shasmi.orgs DROP CONSTRAINT orgs_slug_check,
  ADD CONSTRAINT orgs_slug_check CHECK (slug ~ '^[a-z0-9][a-z0-9-]{0,61}[a-z0-9]$'
    AND slug NOT IN ('www','app','api','auth','admin','static','cdn','mail','status','docs','support'));
ALTER TABLE shasmi_priv.auth_sessions ADD COLUMN org_id UUID REFERENCES shasmi.orgs(id);
RESET ROLE;
