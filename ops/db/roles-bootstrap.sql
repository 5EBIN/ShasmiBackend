-- Shasmi roles bootstrap: step 0 of every restore, drill and new cluster.
-- pg_dump never carries roles, role memberships or role settings (they are cluster globals), so a restore
-- without this file "succeeds" with every row present, 0 RLS policies, 0 app grants and tables owned by the
-- restoring superuser (probe p3, ops audit 24 Dec 2026). Run as a superuser (or Supabase `postgres`) on the
-- TARGET before pg_restore. Idempotent. Must match section 0 of migrations/sql/0001_schema_v0_6.sql:
-- tests/ops/test_roles_bootstrap.py fails if the two drift.
-- Login roles and their passwords are not here: ops/db/restore.py creates them from Secrets Manager values
-- passed in the environment, never from a file.
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='shasmi_owner')       THEN CREATE ROLE shasmi_owner NOLOGIN NOBYPASSRLS; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='shasmi_app')         THEN CREATE ROLE shasmi_app NOLOGIN NOBYPASSRLS; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='shasmi_provisioner') THEN CREATE ROLE shasmi_provisioner NOLOGIN NOBYPASSRLS; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='shasmi_worker')      THEN CREATE ROLE shasmi_worker NOLOGIN NOBYPASSRLS; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='shasmi_purger')      THEN CREATE ROLE shasmi_purger NOLOGIN NOBYPASSRLS; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='shasmi_relay')       THEN CREATE ROLE shasmi_relay NOLOGIN NOBYPASSRLS; END IF;
END $$;
GRANT shasmi_app TO shasmi_worker, shasmi_purger;
ALTER ROLE shasmi_worker SET statement_timeout = '10min';
ALTER ROLE shasmi_worker SET idle_in_transaction_session_timeout = '60s';
GRANT shasmi_app TO shasmi_provisioner;
GRANT shasmi_app TO shasmi_relay;  -- owns shasmi_priv.outbox_take (migration 0021)
ALTER ROLE shasmi_app SET statement_timeout = '15s';
ALTER ROLE shasmi_app SET idle_in_transaction_session_timeout = '30s';
ALTER ROLE shasmi_app SET lock_timeout = '5s';
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
-- Extensions live in their own schema, which the dump leaves out (on Supabase it is shared with Supabase's
-- own extensions), so they are created here before the restore needs their types.
CREATE SCHEMA IF NOT EXISTS extensions;
CREATE EXTENSION IF NOT EXISTS ltree   SCHEMA extensions;
CREATE EXTENSION IF NOT EXISTS pg_trgm SCHEMA extensions;
CREATE EXTENSION IF NOT EXISTS vector  SCHEMA extensions;
GRANT USAGE ON SCHEMA extensions TO shasmi_owner, shasmi_app, shasmi_provisioner;
