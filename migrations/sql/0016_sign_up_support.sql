-- 0016: company sign-up with an issued company code, invitation acceptance, and support desk sign-in
-- (Sprint 2 track S7). Additive. One company per sign-in stays the rule (0011): nothing here lists or
-- hints at another company.
--  1. shasmi_priv.sign_up_company(id, name, currency, code): the bound, provisioned person creates a
--     SHARED company with that code (orgs.slug) and becomes its first ACTIVE Owner, with default
--     org_settings. A taken code returns NULL (the API issues another); nothing else is revealed.
--  2. shasmi_priv.accept_invitation(token_hash): an open, unexpired invitation whose email is the bound
--     verified email becomes an ACTIVE membership with the invited tier, single use. Returns the company
--     code to sign in with, or NULL: wrong token, other email, used, withdrawn or expired look the same.
--     The invitations member_only policy and the invitations and support_access_grants SELECT policies
--     also let shasmi_provisioner through, which runs only its own definer functions (0010, 0012, 0013).
--  3. shasmi_priv.support_grant_for(code): the bound person's live support grant for that company
--     (id, org, scope, expiry), or no row. Support staff sign in to one company per session too.
--  4. auth_sessions.actor_kind (USER | SUPPORT), support_grant_id, support_reason: a support session is
--     tied to one grant and carries the staff member's own reason; every request re-checks the grant
--     (current_support_scope) and the session never outlives it.
--  5. A READ support grant still writes its own audit events: audit_events' support_read_only_i insert
--     policy now also passes rows whose actor_kind is SUPPORT (audit stays append-only for everyone).
--  6. permission key support.identity.verify: Shasmi support finishing the identity check of a lost-factor
--     reset (never a tier or a role; the handler also requires a support session with aal2).
--  Definer functions bind app.org_id and app.aal for their own transaction so the org's RLS and the
--  aal2 write policies (0014) see the company being created or joined; they are the trusted path, as
--  add_membership is.
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;

ALTER TABLE shasmi_priv.auth_sessions
  ADD COLUMN actor_kind TEXT NOT NULL DEFAULT 'USER' CHECK (actor_kind IN ('USER','SUPPORT')),
  ADD COLUMN support_grant_id UUID REFERENCES support_access_grants(id),
  ADD COLUMN support_reason TEXT CHECK (support_reason IS NULL OR length(support_reason) BETWEEN 5 AND 500),
  ADD CONSTRAINT auth_sessions_support_shape
    CHECK ((actor_kind = 'SUPPORT') = (support_grant_id IS NOT NULL AND support_reason IS NOT NULL));

INSERT INTO permissions (key, module, description, tier, external_ok, field_class) VALUES
  ('support.identity.verify','admin','Shasmi support: finish the identity check of a lost-factor reset','HIGH',false,NULL);

DROP POLICY support_read_only_i ON audit_events;
CREATE POLICY support_read_only_i ON audit_events AS RESTRICTIVE FOR INSERT TO shasmi_app
  WITH CHECK (coalesce((SELECT current_support_scope()), 'RW') <> 'READ' OR actor_kind = 'SUPPORT');

DROP POLICY member_only ON invitations;
CREATE POLICY member_only ON invitations AS RESTRICTIVE FOR ALL TO shasmi_app
  USING (current_user = 'shasmi_provisioner' OR org_id = (SELECT current_member_or_support_org_id()))
  WITH CHECK (current_user = 'shasmi_provisioner' OR org_id = (SELECT current_member_or_support_org_id()));
-- one permissive policy per command (DB gate G05, as in 0013): org_isolation (FOR ALL) splits, and only
-- its SELECT policy also lets shasmi_provisioner read, so writes stay bound to the current org.
DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['invitations','support_access_grants'] LOOP
    EXECUTE format('DROP POLICY org_isolation ON shasmi.%I', t);
    EXECUTE format('CREATE POLICY org_isolation ON shasmi.%I AS PERMISSIVE FOR SELECT TO shasmi_app '
                   'USING (org_id = (SELECT shasmi.current_org_id()) OR current_user = ''shasmi_provisioner'')', t);
    EXECUTE format('CREATE POLICY org_isolation_insert ON shasmi.%I AS PERMISSIVE FOR INSERT TO shasmi_app '
                   'WITH CHECK (org_id = (SELECT shasmi.current_org_id()))', t);
    EXECUTE format('CREATE POLICY org_isolation_update ON shasmi.%I AS PERMISSIVE FOR UPDATE TO shasmi_app '
                   'USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()))', t);
    EXECUTE format('CREATE POLICY org_isolation_delete ON shasmi.%I AS PERMISSIVE FOR DELETE TO shasmi_app '
                   'USING (org_id = (SELECT shasmi.current_org_id()))', t);
  END LOOP; END $$;
GRANT SELECT, UPDATE (accepted_at, accepted_by) ON invitations TO shasmi_provisioner;
GRANT SELECT ON support_access_grants TO shasmi_provisioner;
GRANT INSERT ON org_settings TO shasmi_provisioner;

SET LOCAL ROLE shasmi_provisioner;
CREATE FUNCTION shasmi_priv.sign_up_company(p_id uuid, p_name text, p_currency text, p_code text)
  RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE me uuid := shasmi.current_user_id();
BEGIN
  IF me IS NULL OR shasmi.current_sub() IS NULL THEN RAISE EXCEPTION 'no verified identity'; END IF;
  BEGIN
    INSERT INTO shasmi.orgs (id, name, currency, created_by, slug, tier)
    VALUES (p_id, p_name, p_currency, me, pg_catalog.lower(p_code), 'SHARED');
  EXCEPTION WHEN unique_violation THEN RETURN NULL;
  END;
  PERFORM pg_catalog.set_config('app.org_id', p_id::text, true);
  PERFORM pg_catalog.set_config('app.aal', 'aal2', true);   -- the trusted creation path (see header)
  INSERT INTO shasmi.org_memberships (org_id, user_id, org_role, status, invited_by, joined_at)
  VALUES (p_id, me, 'OWNER', 'ACTIVE', me, pg_catalog.now());
  INSERT INTO shasmi.org_settings (org_id) VALUES (p_id);
  RETURN pg_catalog.lower(p_code);
END $$;

CREATE FUNCTION shasmi_priv.accept_invitation(p_hash bytea) RETURNS text
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE me uuid := shasmi.current_user_id();
        inv record;
        code text;
BEGIN
  IF me IS NULL OR shasmi.current_email() IS NULL THEN RETURN NULL; END IF;
  SELECT i.id, i.org_id, i.org_role, i.invited_by INTO inv FROM shasmi.invitations i
   WHERE i.token_hash = p_hash AND i.accepted_at IS NULL AND i.deleted_at IS NULL
     AND i.expires_at > pg_catalog.now() AND i.email = pg_catalog.lower(shasmi.current_email());
  IF inv.id IS NULL THEN RETURN NULL; END IF;
  IF EXISTS (SELECT 1 FROM shasmi.org_memberships m WHERE m.org_id = inv.org_id AND m.user_id = me) THEN
    RETURN NULL;   -- already in (or suspended from) this company: an invitation never reactivates
  END IF;
  PERFORM pg_catalog.set_config('app.org_id', inv.org_id::text, true);
  PERFORM pg_catalog.set_config('app.aal', 'aal2', true);   -- the trusted join path (see header)
  UPDATE shasmi.invitations SET accepted_at = pg_catalog.now(), accepted_by = me
   WHERE id = inv.id AND accepted_at IS NULL AND deleted_at IS NULL;   -- the row lock makes it single use
  IF NOT FOUND THEN RETURN NULL; END IF;
  INSERT INTO shasmi.org_memberships (org_id, user_id, org_role, status, invited_by, joined_at)
  VALUES (inv.org_id, me, inv.org_role, 'ACTIVE', inv.invited_by, pg_catalog.now());
  SELECT o.slug INTO code FROM shasmi.orgs o WHERE o.id = inv.org_id;
  RETURN code;
END $$;

CREATE FUNCTION shasmi_priv.support_grant_for(p_code text)
  RETURNS TABLE (grant_id uuid, org_id uuid, scope text, expires_at timestamptz)
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
  SELECT g.id, g.org_id, g.scope, g.expires_at
    FROM shasmi.support_access_grants g JOIN shasmi.orgs o ON o.id = g.org_id
   WHERE o.slug = pg_catalog.lower(p_code) AND g.support_user_id = shasmi.current_user_id()
     AND g.revoked_at IS NULL AND g.expires_at > pg_catalog.now()
   ORDER BY g.expires_at DESC LIMIT 1
$$;

REVOKE ALL ON FUNCTION shasmi_priv.sign_up_company(uuid, text, text, text),
                       shasmi_priv.accept_invitation(bytea), shasmi_priv.support_grant_for(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION shasmi_priv.sign_up_company(uuid, text, text, text),
                          shasmi_priv.accept_invitation(bytea), shasmi_priv.support_grant_for(text) TO shasmi_app;
RESET ROLE;
RESET search_path;
