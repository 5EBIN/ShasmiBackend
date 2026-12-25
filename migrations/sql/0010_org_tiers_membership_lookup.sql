-- 0010: how a signed-in person reaches their company (Sebin's call: all three ways, chosen by the org's tier).
--  1. orgs.tier: SHARED (shared database, row security), SUBDOMAIN (shared, plus its own address
--     <slug>.<app domain>), DEDICATED (its own database: tenant_routes holds the SILO route, the platform's
--     tenant router already resolves it; default stays the shared pool). orgs.slug names the subdomain.
--  2. orgs.single_membership: a person in such an org can't belong to any other org, enforced by triggers
--     (so sign-in goes straight in with no picker).
--  3. shasmi_priv.my_orgs(): the caller's own ACTIVE memberships across orgs, for sign-in before an org is
--     chosen. SECURITY DEFINER owned by shasmi_provisioner (no BYPASSRLS, search_path pinned); the only
--     new read it gets is a SELECT policy that matches when current_user is shasmi_provisioner, which only
--     its functions run as. EXECUTE for shasmi_app only.
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;

ALTER TABLE orgs
  ADD COLUMN tier TEXT NOT NULL DEFAULT 'SHARED' CHECK (tier IN ('SHARED','SUBDOMAIN','DEDICATED')),
  ADD COLUMN slug TEXT UNIQUE
    CHECK (slug ~ '^[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?$'
           AND slug NOT IN ('www','api','app','admin','auth','static','status','mail','docs','support')),
  ADD COLUMN single_membership BOOLEAN NOT NULL DEFAULT false,
  ADD CONSTRAINT orgs_subdomain_needs_slug CHECK (tier = 'SHARED' OR slug IS NOT NULL);

CREATE POLICY provisioner_read ON orgs AS PERMISSIVE FOR SELECT TO shasmi_app
  USING (current_user = 'shasmi_provisioner');
CREATE POLICY provisioner_read ON org_memberships AS PERMISSIVE FOR SELECT TO shasmi_app
  USING (current_user = 'shasmi_provisioner');

SET LOCAL ROLE shasmi_provisioner;
CREATE FUNCTION shasmi_priv.my_orgs()
  RETURNS TABLE (org_id uuid, name text, slug text, tier text, org_role text)
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
  SELECT o.id, o.name, o.slug, o.tier, m.org_role
    FROM shasmi.org_memberships m JOIN shasmi.orgs o ON o.id = m.org_id
   WHERE m.user_id = shasmi.current_user_id() AND m.status = 'ACTIVE'
   ORDER BY o.name, o.id
$$;
REVOKE ALL ON FUNCTION shasmi_priv.my_orgs() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION shasmi_priv.my_orgs() TO shasmi_app;

CREATE FUNCTION shasmi_priv.guard_single_membership() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
  IF NEW.status = 'SUSPENDED' THEN RETURN NEW; END IF;
  PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('membership:' || NEW.user_id::text, 0));
  IF EXISTS (SELECT 1 FROM shasmi.org_memberships m JOIN shasmi.orgs o ON o.id = m.org_id
              WHERE m.user_id = NEW.user_id AND m.org_id <> NEW.org_id AND m.status <> 'SUSPENDED'
                AND (o.single_membership OR (SELECT n.single_membership FROM shasmi.orgs n WHERE n.id = NEW.org_id)))
  THEN RAISE EXCEPTION 'this person can belong to only one organisation' USING ERRCODE = '23514'; END IF;
  RETURN NEW; END $$;

CREATE FUNCTION shasmi_priv.guard_single_membership_switch() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
  IF NEW.single_membership AND NOT OLD.single_membership AND EXISTS (
       SELECT 1 FROM shasmi.org_memberships m JOIN shasmi.org_memberships other ON other.user_id = m.user_id
        WHERE m.org_id = NEW.id AND m.status <> 'SUSPENDED'
          AND other.org_id <> NEW.id AND other.status <> 'SUSPENDED')
  THEN RAISE EXCEPTION 'members of this organisation also belong to another one' USING ERRCODE = '23514'; END IF;
  RETURN NEW; END $$;

SET LOCAL ROLE shasmi_owner;
CREATE TRIGGER single_membership_guard BEFORE INSERT OR UPDATE OF status, org_id, user_id ON org_memberships
  FOR EACH ROW EXECUTE FUNCTION shasmi_priv.guard_single_membership();
CREATE TRIGGER single_membership_switch BEFORE UPDATE OF single_membership ON orgs
  FOR EACH ROW EXECUTE FUNCTION shasmi_priv.guard_single_membership_switch();
RESET ROLE;
RESET search_path;
