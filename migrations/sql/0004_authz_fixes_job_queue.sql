-- 0004: fixes to the v0.6 roles design found by track T2, plus job discovery for workers. Additive.
--  1. log_authz_change bumps orgs.authz_epoch even when app.org_id isn't bound (ops SQL), so caches
--     never stay stale for the 30 s TTL after an out-of-band grant change.
--  2. visible_project_ids() and has_org_wide_access() honour live delegations, with the same rule as
--     the Python loader: a delegation counts only where its giver holds at least one lent key on a
--     grant covering the delegated node (adapters/db/authz_repo.load_grants, platform/authz/grants.Grant.covers).
--  3. Workers can find which (org, requester) pairs have claimable jobs without reading other orgs' jobs.

-- 1 ---------------------------------------------------------------------------------------------
SET LOCAL ROLE shasmi_provisioner;          -- owner of the trigger function
CREATE OR REPLACE FUNCTION shasmi_priv.log_authz_change() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE o uuid := CASE WHEN TG_OP = 'DELETE' THEN OLD.org_id ELSE NEW.org_id END;
        prev text := pg_catalog.current_setting('app.org_id', true);
BEGIN
  INSERT INTO shasmi.authz_change_log (org_id, actor_user_id, tbl, op, old_row, new_row)
  VALUES (o, shasmi.current_user_id(), TG_TABLE_NAME, TG_OP,
          CASE WHEN TG_OP <> 'INSERT' THEN to_jsonb(OLD) END, CASE WHEN TG_OP <> 'DELETE' THEN to_jsonb(NEW) END);
  -- bind the changed row's org for this one statement only, then put the caller's binding back
  PERFORM pg_catalog.set_config('app.org_id', o::text, true);
  UPDATE shasmi.orgs SET authz_epoch = authz_epoch + 1 WHERE id = o;
  PERFORM pg_catalog.set_config('app.org_id', coalesce(prev, ''), true);
  RETURN coalesce(NEW, OLD); END $$;

-- 2 ---------------------------------------------------------------------------------------------
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;

ALTER TABLE delegations ADD COLUMN scope_project_id UUID;     -- PROJECT, PACKAGE, BILL: the project (as role_assignments)
CREATE FUNCTION guard_delegation_scope() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
  NEW.scope_project_id := CASE NEW.scope_kind
    WHEN 'PROJECT' THEN NEW.scope_id
    WHEN 'PACKAGE' THEN (SELECT k.project_id FROM shasmi.packages k WHERE k.id = NEW.scope_id)
    WHEN 'BILL'    THEN (SELECT n.project_id FROM shasmi.boq_nodes n WHERE n.id = NEW.scope_id)
    ELSE NULL END;
  RETURN NEW; END $$;
CREATE TRIGGER delegation_scope BEFORE INSERT OR UPDATE OF scope_kind, scope_id ON delegations
  FOR EACH ROW EXECUTE FUNCTION guard_delegation_scope();

-- Does p_giver hold one of p_keys on a live grant covering the node (kind, scope, project)?
-- Mirrors Grant.covers: ORG covers all; UNIT covers a UNIT node at or under its path; PROJECT covers the
-- project and its packages and bills; PACKAGE and BILL cover only themselves.
CREATE FUNCTION giver_holds(p_giver uuid, p_kind text, p_scope uuid, p_project uuid, p_keys text[])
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
            OR (a.scope_kind = 'PROJECT' AND p_kind IN ('PROJECT','PACKAGE','BILL') AND a.scope_id = p_project)
            OR (a.scope_kind = p_kind AND p_kind IN ('PACKAGE','BILL') AND a.scope_id = p_scope))) $$;

-- Live delegations to the current user whose giver still holds a lent key there.
CREATE FUNCTION live_delegations() RETURNS TABLE (scope_kind text, scope_id uuid, scope_project_id uuid)
  LANGUAGE sql STABLE SET search_path = '' AS $$
  SELECT d.scope_kind, d.scope_id, d.scope_project_id FROM shasmi.delegations d
   WHERE d.org_id = shasmi.current_org_id() AND d.to_user_id = shasmi.current_user_id()
     AND d.revoked_at IS NULL AND d.deleted_at IS NULL AND d.valid_until > now()
     AND shasmi.giver_holds(d.from_user_id, d.scope_kind, d.scope_id, d.scope_project_id, d.permission_keys) $$;

CREATE OR REPLACE FUNCTION visible_project_ids() RETURNS uuid[] LANGUAGE sql STABLE SET search_path = '' AS $$
  SELECT coalesce(array_agg(DISTINCT x), '{}') FROM (
    SELECT CASE a.scope_kind WHEN 'PROJECT' THEN a.scope_id ELSE a.scope_project_id END AS x
      FROM shasmi.role_assignments a
     WHERE a.org_id = shasmi.current_org_id() AND a.user_id = shasmi.current_user_id()
       AND a.scope_kind IN ('PROJECT','PACKAGE','BILL')
       AND a.revoked_at IS NULL AND a.valid_from <= now() AND (a.valid_until IS NULL OR a.valid_until > now())
    UNION ALL
    SELECT up.member_project FROM shasmi.role_assignments a
      JOIN shasmi.org_units au ON au.id = a.scope_id
      JOIN shasmi.org_units pu ON pu.org_id = au.org_id AND pu.path OPERATOR(extensions.<@) au.path
      JOIN shasmi.unit_projects up ON up.unit_id = pu.id
     WHERE a.org_id = shasmi.current_org_id() AND a.user_id = shasmi.current_user_id() AND a.scope_kind = 'UNIT'
       AND a.revoked_at IS NULL AND a.valid_from <= now() AND (a.valid_until IS NULL OR a.valid_until > now())
    UNION ALL
    SELECT d.scope_project_id FROM shasmi.live_delegations() d WHERE d.scope_kind IN ('PROJECT','PACKAGE','BILL')
    UNION ALL
    SELECT up.member_project FROM shasmi.live_delegations() d
      JOIN shasmi.org_units au ON au.id = d.scope_id
      JOIN shasmi.org_units pu ON pu.org_id = au.org_id AND pu.path OPERATOR(extensions.<@) au.path
      JOIN shasmi.unit_projects up ON up.unit_id = pu.id
     WHERE d.scope_kind = 'UNIT') v WHERE x IS NOT NULL $$;

CREATE OR REPLACE FUNCTION has_org_wide_access() RETURNS boolean LANGUAGE sql STABLE SET search_path = '' AS $$
  SELECT shasmi.current_support_scope() IS NOT NULL OR EXISTS (SELECT 1 FROM shasmi.role_assignments a
    WHERE a.org_id = shasmi.current_org_id() AND a.user_id = shasmi.current_user_id() AND a.scope_kind = 'ORG'
      AND a.revoked_at IS NULL AND a.valid_from <= now() AND (a.valid_until IS NULL OR a.valid_until > now()))
    OR EXISTS (SELECT 1 FROM shasmi.live_delegations() d WHERE d.scope_kind = 'ORG') $$;

-- 3 ---------------------------------------------------------------------------------------------
-- Scheduling facts only (no payload), kept by trigger; nothing in the app can read it.
CREATE TABLE shasmi_priv.job_queue (
  job_id        UUID PRIMARY KEY,
  org_id        UUID NOT NULL,
  requested_by  UUID NOT NULL,
  status        TEXT NOT NULL,
  run_after     TIMESTAMPTZ NOT NULL,
  locked_until  TIMESTAMPTZ,
  attempts      INT NOT NULL,
  max_attempts  INT NOT NULL
);
CREATE INDEX job_queue_ready ON shasmi_priv.job_queue (run_after);
REVOKE ALL ON shasmi_priv.job_queue FROM PUBLIC, shasmi_app;

CREATE FUNCTION shasmi_priv.mirror_job() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    DELETE FROM shasmi_priv.job_queue WHERE job_id = OLD.id;
  ELSIF NEW.deleted_at IS NOT NULL OR NEW.status IN ('DONE','FAILED','CANCELLED') THEN
    DELETE FROM shasmi_priv.job_queue WHERE job_id = NEW.id;
  ELSE
    INSERT INTO shasmi_priv.job_queue (job_id, org_id, requested_by, status, run_after, locked_until, attempts, max_attempts)
    VALUES (NEW.id, NEW.org_id, NEW.requested_by, NEW.status, NEW.run_after, NEW.locked_until, NEW.attempts, NEW.max_attempts)
    ON CONFLICT (job_id) DO UPDATE SET status = EXCLUDED.status, run_after = EXCLUDED.run_after,
      locked_until = EXCLUDED.locked_until, attempts = EXCLUDED.attempts, max_attempts = EXCLUDED.max_attempts;
  END IF;
  RETURN NULL; END $$;
REVOKE ALL ON FUNCTION shasmi_priv.mirror_job() FROM PUBLIC;
CREATE TRIGGER job_queue_mirror AFTER INSERT OR UPDATE OR DELETE ON jobs
  FOR EACH ROW EXECUTE FUNCTION shasmi_priv.mirror_job();

-- The (org, requester) pairs a worker binds before calling claim(), oldest first.
CREATE FUNCTION shasmi_priv.claimable_job_owners(p_now timestamptz, p_limit int)
  RETURNS TABLE (org_id uuid, requested_by uuid)
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
  SELECT q.org_id, q.requested_by FROM shasmi_priv.job_queue q
   WHERE q.attempts < q.max_attempts
     AND ((q.status = 'QUEUED' AND q.run_after <= p_now) OR (q.status = 'RUNNING' AND q.locked_until < p_now))
   GROUP BY q.org_id, q.requested_by ORDER BY min(q.run_after) LIMIT least(greatest(p_limit, 1), 100) $$;
REVOKE ALL ON FUNCTION shasmi_priv.claimable_job_owners(timestamptz, int) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION shasmi_priv.claimable_job_owners(timestamptz, int) TO shasmi_worker;

RESET ROLE;
RESET search_path;
-- Jobs queued before this migration (run as the migrating superuser, which RLS doesn't filter).
INSERT INTO shasmi_priv.job_queue (job_id, org_id, requested_by, status, run_after, locked_until, attempts, max_attempts)
SELECT id, org_id, requested_by, status, run_after, locked_until, attempts, max_attempts FROM shasmi.jobs
 WHERE deleted_at IS NULL AND status IN ('QUEUED','RUNNING')
ON CONFLICT (job_id) DO NOTHING;
