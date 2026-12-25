-- 0014: multi-factor sign-in (Supabase Auth TOTP) and company MFA rules. Additive.
--  1. auth_sessions keeps the token's amr methods and when the person last proved who they are
--     (authenticated_at: newest amr timestamp). Admin and approval changes need aal2 and a proof in the
--     last 15 minutes (auth audit item 10, checklist AT-9). Existing rows: authenticated_at = created_at.
--  2. mfa_policies: Off / Allowed / Required for the company, a branch, a role or one person, with
--     enrolment grace days. The most specific rule wins (person > role > branch > company), the
--     strictest on a tie. Owners, Admins and anyone holding approval keys always need MFA: that floor is
--     in Python (platform/authz/mfa.py) and no row here can lower it.
--  3. mfa_exceptions: one person excused for at most 30 days, with a reason; never for the floor.
--  4. mfa_recovery_requests: a lost factor is reset by a second Owner or a support identity check,
--     never by email alone. The factor itself is removed by the ops worker (Supabase admin API) from
--     the outbox event; the app role never holds Supabase's service key.
--  5. org_settings.mfa_factors: which factor types the company allows. Only 'totp' is available now;
--     'phone' (SMS, paid per message) and 'webauthn' (passkeys, not in Supabase MFA yet) are seams.
--  6. app.aal is bound per transaction (shasmi.current_aal()), and admin tables refuse writes from an
--     aal1 transaction (restrictive policies), under the Python check. Company creation, invitations
--     and membership changes run as shasmi_provisioner functions, which these policies don't cover.
--  New members get grace from org_memberships.joined_at; ACTIVE rows without one start their grace now.
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;

CREATE FUNCTION current_aal() RETURNS text LANGUAGE sql STABLE SET search_path = '' AS
  $$ SELECT coalesce(NULLIF(pg_catalog.current_setting('app.aal', true), ''), 'aal1') $$;
GRANT EXECUTE ON FUNCTION current_aal() TO shasmi_app, shasmi_provisioner;

-- 2 ---------------------------------------------------------------------------------------------
CREATE TABLE mfa_policies (
  id           UUID PRIMARY KEY,
  org_id       UUID NOT NULL REFERENCES orgs(id),
  target_kind  TEXT NOT NULL CHECK (target_kind IN ('ORG','UNIT','ROLE','USER')),
  target_id    UUID NOT NULL,                     -- the org, branch (org_units), role or user
  setting      TEXT NOT NULL CHECK (setting IN ('OFF','ALLOWED','REQUIRED')),
  grace_days   INT NOT NULL DEFAULT 7 CHECK (grace_days BETWEEN 0 AND 90),
  created_by   UUID NOT NULL REFERENCES users(id),
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  version      BIGINT NOT NULL DEFAULT 1,
  deleted_at   TIMESTAMPTZ,
  UNIQUE (org_id, id),
  CHECK (target_kind <> 'ORG' OR target_id = org_id)
);
CREATE UNIQUE INDEX mfa_policies_one_per_target ON mfa_policies (org_id, target_kind, target_id)
  WHERE deleted_at IS NULL;
CREATE INDEX mfa_policies_created_by_fkey_idx ON mfa_policies (created_by);

-- 3 ---------------------------------------------------------------------------------------------
CREATE TABLE mfa_exceptions (
  id          UUID PRIMARY KEY,
  org_id      UUID NOT NULL REFERENCES orgs(id),
  user_id     UUID NOT NULL REFERENCES users(id),
  reason      TEXT NOT NULL CHECK (char_length(btrim(reason)) BETWEEN 3 AND 500),
  granted_by  UUID NOT NULL REFERENCES users(id),
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  expires_at  TIMESTAMPTZ NOT NULL,
  revoked_at  TIMESTAMPTZ,
  revoked_by  UUID REFERENCES users(id),
  version     BIGINT NOT NULL DEFAULT 1,
  deleted_at  TIMESTAMPTZ,                         -- tombstones only (sync SG1); revoke ends one early
  UNIQUE (org_id, id),
  CHECK (expires_at > created_at AND expires_at <= created_at + interval '30 days'),
  CHECK (granted_by <> user_id),
  CHECK ((revoked_at IS NULL) = (revoked_by IS NULL))
);
CREATE INDEX mfa_exceptions_live ON mfa_exceptions (org_id, user_id) WHERE revoked_at IS NULL AND deleted_at IS NULL;
CREATE INDEX mfa_exceptions_user_id_fkey_idx ON mfa_exceptions (user_id);
CREATE INDEX mfa_exceptions_granted_by_fkey_idx ON mfa_exceptions (granted_by);
CREATE INDEX mfa_exceptions_revoked_by_fkey_idx ON mfa_exceptions (revoked_by);

-- 4 ---------------------------------------------------------------------------------------------
CREATE TABLE mfa_recovery_requests (
  id            UUID PRIMARY KEY,
  org_id        UUID NOT NULL REFERENCES orgs(id),
  user_id       UUID NOT NULL REFERENCES users(id),     -- the person who lost their factor
  method        TEXT NOT NULL CHECK (method IN ('SECOND_OWNER','SUPPORT_CHECK')),   -- never email alone
  reason        TEXT NOT NULL CHECK (char_length(btrim(reason)) BETWEEN 3 AND 500),
  evidence_ref  TEXT CHECK (char_length(evidence_ref) <= 200),  -- support ticket of the identity check
  status        TEXT NOT NULL CHECK (status IN ('PENDING','APPROVED','CANCELLED','DONE')),
  requested_by  UUID NOT NULL REFERENCES users(id),
  approved_by   UUID REFERENCES users(id),
  approved_at   TIMESTAMPTZ,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  version       BIGINT NOT NULL DEFAULT 1,
  deleted_at    TIMESTAMPTZ,                       -- tombstones only (sync SG1)
  UNIQUE (org_id, id),
  CHECK (requested_by <> user_id),
  CHECK (approved_by IS NULL OR approved_by <> user_id),
  CHECK ((approved_by IS NULL) = (approved_at IS NULL)),
  CHECK (status NOT IN ('APPROVED','DONE') OR approved_by IS NOT NULL),
  CHECK (method <> 'SUPPORT_CHECK' OR evidence_ref IS NOT NULL OR status IN ('PENDING','CANCELLED'))
);
CREATE INDEX mfa_recovery_org_user ON mfa_recovery_requests (org_id, user_id);
CREATE INDEX mfa_recovery_user_id_fkey_idx ON mfa_recovery_requests (user_id);
CREATE INDEX mfa_recovery_requested_by_fkey_idx ON mfa_recovery_requests (requested_by);
CREATE INDEX mfa_recovery_approved_by_fkey_idx ON mfa_recovery_requests (approved_by);

DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['mfa_policies','mfa_exceptions','mfa_recovery_requests'] LOOP
    EXECUTE format('ALTER TABLE shasmi.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE shasmi.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY org_isolation ON shasmi.%I TO shasmi_app USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()))', t);
    EXECUTE format('CREATE POLICY member_only ON shasmi.%I AS RESTRICTIVE TO shasmi_app USING (org_id = (SELECT shasmi.current_member_or_support_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()))', t);
    EXECUTE format('REVOKE ALL ON shasmi.%I FROM shasmi_app', t);
    EXECUTE format('GRANT SELECT, INSERT, UPDATE ON shasmi.%I TO shasmi_app', t);   -- tombstones, no deletes
  END LOOP; END $$;
CREATE TRIGGER authz_change AFTER INSERT OR UPDATE OR DELETE ON mfa_policies
  FOR EACH ROW EXECUTE FUNCTION shasmi_priv.log_authz_change();
CREATE TRIGGER authz_change AFTER INSERT OR UPDATE OR DELETE ON mfa_exceptions
  FOR EACH ROW EXECUTE FUNCTION shasmi_priv.log_authz_change();

-- 5 ---------------------------------------------------------------------------------------------
ALTER TABLE org_settings ADD COLUMN mfa_factors TEXT[] NOT NULL DEFAULT '{totp}'
  CHECK (mfa_factors <@ ARRAY['totp','phone','webauthn']::text[] AND cardinality(mfa_factors) >= 1);

-- 6 ---------------------------------------------------------------------------------------------
DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['roles','role_permissions','role_assignments','org_memberships','org_units',
                           'support_access_grants','access_policies','delegations','approval_limits',
                           'org_settings','identity_providers','sso_domains','mfa_policies','mfa_exceptions',
                           'mfa_recovery_requests'] LOOP
    EXECUTE format('CREATE POLICY needs_aal2_i ON shasmi.%I AS RESTRICTIVE FOR INSERT TO shasmi_app WITH CHECK ((SELECT shasmi.current_aal()) = %L)', t, 'aal2');
    EXECUTE format('CREATE POLICY needs_aal2_u ON shasmi.%I AS RESTRICTIVE FOR UPDATE TO shasmi_app USING ((SELECT shasmi.current_aal()) = %L)', t, 'aal2');
    EXECUTE format('CREATE POLICY needs_aal2_d ON shasmi.%I AS RESTRICTIVE FOR DELETE TO shasmi_app USING ((SELECT shasmi.current_aal()) = %L)', t, 'aal2');
  END LOOP; END $$;

-- 1 ---------------------------------------------------------------------------------------------
ALTER TABLE shasmi_priv.auth_sessions
  ADD COLUMN amr TEXT[] NOT NULL DEFAULT '{}',
  ADD COLUMN authenticated_at TIMESTAMPTZ;
UPDATE shasmi_priv.auth_sessions SET authenticated_at = created_at WHERE authenticated_at IS NULL;
ALTER TABLE shasmi_priv.auth_sessions ALTER COLUMN authenticated_at SET NOT NULL;

UPDATE org_memberships SET joined_at = now() WHERE status = 'ACTIVE' AND joined_at IS NULL;

RESET ROLE;
RESET search_path;

