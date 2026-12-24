-- Shasmi DB gate: each query returns violations (0 rows = pass).
-- Run after `alembic upgrade head` on a plain Postgres, as a superuser:
--   psql -v app_schema=public -v app_role=shasmi_app -f db-gate.sql
-- Set app_schema=shasmi once the 24 Dec ADR addendum lands in migrations.
-- Pair with Supabase splinter (https://github.com/supabase/splinter) at level WARN+.
\set ON_ERROR_STOP on
\pset footer off
\set s '\'' :app_schema '\''
\set r '\'' :app_role '\''

\echo G01 table without RLS enabled and forced
SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
WHERE n.nspname=:s AND c.relkind IN ('r','p')
  AND NOT (c.relrowsecurity AND c.relforcerowsecurity)
  AND c.relname NOT IN ('permissions','tenant_routes');   -- allow-list: control plane, app has no grant

\echo G02 RLS table with no policy
SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
WHERE n.nspname=:s AND c.relrowsecurity
  AND NOT EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid=c.oid);

\echo G03 policy not scoped TO the app role (applies to PUBLIC, anon, authenticated)
SELECT tablename, policyname, roles FROM pg_policies
WHERE schemaname=:s AND NOT (roles = ARRAY[:r]::name[]);

\echo G04 policy calls current_setting() per row (wrap in (SELECT ...), splinter 0003)
SELECT tablename, policyname FROM pg_policies
WHERE schemaname=:s AND (qual ~ 'current_setting\(' AND qual !~* 'select current_setting');

\echo G05 more than one permissive policy per table and command (splinter 0006)
SELECT tablename, a.cmd, count(*) FROM pg_policies p
CROSS JOIN (VALUES ('SELECT'),('INSERT'),('UPDATE'),('DELETE')) a(cmd)
WHERE schemaname=:s AND permissive='PERMISSIVE' AND p.cmd IN (a.cmd,'ALL')
GROUP BY 1,2 HAVING count(*)>1;

\echo G06 org table whose FK to another org table does not include org_id (cross-tenant reference)
SELECT con.conrelid::regclass AS child, con.conname, con.confrelid::regclass AS parent
FROM pg_constraint con
JOIN pg_attribute ca ON ca.attrelid=con.conrelid  AND ca.attname='org_id'
JOIN pg_attribute pa ON pa.attrelid=con.confrelid AND pa.attname='org_id'
WHERE con.contype='f' AND con.connamespace=:s::regnamespace
  AND NOT (ca.attnum = ANY(con.conkey));

\echo G07 org table without an index led by org_id
SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
JOIN pg_attribute a ON a.attrelid=c.oid AND a.attname='org_id'
WHERE n.nspname=:s AND c.relkind='r'
  AND NOT EXISTS (SELECT 1 FROM pg_index i WHERE i.indrelid=c.oid AND i.indkey[0]=a.attnum);

\echo G08 foreign key without a covering index (splinter 0001)
SELECT con.conrelid::regclass, con.conname FROM pg_constraint con
WHERE con.contype='f' AND con.connamespace=:s::regnamespace
  AND NOT EXISTS (SELECT 1 FROM pg_index i WHERE i.indrelid=con.conrelid
     AND (i.indkey::int2[])[0:array_length(con.conkey,1)-1] @> con.conkey
     AND (i.indkey::int2[])[0:array_length(con.conkey,1)-1] <@ con.conkey);

\echo G09 table without primary key (splinter 0004)
SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
WHERE n.nspname=:s AND c.relkind='r'
  AND NOT EXISTS (SELECT 1 FROM pg_constraint k WHERE k.conrelid=c.oid AND k.contype='p');

\echo G10 ON DELETE CASCADE into a financial or history table
SELECT conrelid::regclass, confrelid::regclass FROM pg_constraint
WHERE contype='f' AND confdeltype='c' AND connamespace=:s::regnamespace
  AND conrelid::regclass::text ~ '(ledger_events|ipc_periods|variations|variation_items|awards|change_events|snapshots|boq_revisions|boq_revision_deltas|approval_requests|audit_events|quotes|quote_lines)$';

\echo G11 raw numeric/float column not using a money/qty domain
SELECT c.table_name, c.column_name, c.data_type FROM information_schema.columns c
WHERE c.table_schema=:s AND c.data_type IN ('numeric','real','double precision','money')
  AND c.domain_name IS NULL;

\echo G12 timestamp without time zone
SELECT table_name, column_name FROM information_schema.columns
WHERE table_schema=:s AND data_type='timestamp without time zone';

\echo G13 app role can bypass RLS, owns objects, or holds TRUNCATE/REFERENCES/TRIGGER
SELECT rolname, 'bypassrls/superuser' FROM pg_roles WHERE rolname=:r AND (rolbypassrls OR rolsuper)
UNION ALL SELECT c.relname, 'owned by app role' FROM pg_class c JOIN pg_roles o ON o.oid=c.relowner WHERE o.rolname=:r
UNION ALL SELECT table_name, privilege_type FROM information_schema.role_table_grants
  WHERE grantee=:r AND table_schema=:s AND privilege_type IN ('TRUNCATE','REFERENCES','TRIGGER');

\echo G14 app role can write a global/control table or change audit rows
SELECT table_name, privilege_type FROM information_schema.role_table_grants
WHERE grantee=:r AND table_schema=:s
  AND ((table_name IN ('orgs','users','permissions','tenant_routes') AND privilege_type IN ('INSERT','UPDATE','DELETE'))
    OR (table_name='audit_events' AND privilege_type IN ('UPDATE','DELETE')));

\echo G15 Supabase API roles hold any privilege in the app schema (skip on plain Postgres)
SELECT grantee, table_name, privilege_type FROM information_schema.role_table_grants
WHERE table_schema=:s AND grantee IN ('anon','authenticated');

\echo G16 view without security_invoker (splinter 0010)
SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
WHERE n.nspname=:s AND c.relkind IN ('v','m')
  AND NOT coalesce(c.reloptions @> ARRAY['security_invoker=true'], false);

\echo G17 SECURITY DEFINER function or function without fixed search_path (splinter 0011)
SELECT p.proname, p.prosecdef FROM pg_proc p
WHERE p.pronamespace=:s::regnamespace
  AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid='pg_proc'::regclass AND d.objid=p.oid AND d.deptype='e')
  AND (p.prosecdef OR NOT coalesce(array_to_string(p.proconfig,',') ~ 'search_path=', false));

\echo G18 extension installed in the app or public schema (splinter 0014)
SELECT e.extname, n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace
WHERE n.nspname IN ('public', :s) AND e.extname <> 'plpgsql';

\echo G19 app role has no statement/idle-in-transaction timeout
SELECT :r WHERE NOT EXISTS (SELECT 1 FROM pg_db_role_setting s JOIN pg_roles r ON r.oid=s.setrole
  WHERE r.rolname=:r AND array_to_string(s.setconfig,',') ~ 'statement_timeout'
    AND array_to_string(s.setconfig,',') ~ 'idle_in_transaction_session_timeout');

\echo G20 anyone but the owner may CREATE in the app schema or public
SELECT nspname FROM pg_namespace
WHERE nspname IN ('public', :s) AND has_schema_privilege('public', nspname, 'CREATE');

\echo G21 mutable aggregate roots without a version column
SELECT t FROM unnest(ARRAY['projects','project_resources','complex_resource_lines','boq_nodes','boq_worksheet_lines',
  'markup_rules','packages','quotes','quote_lines','awards','variations','ipc_periods','approval_requests']) t
WHERE NOT EXISTS (SELECT 1 FROM information_schema.columns
  WHERE table_schema=:s AND table_name=t AND column_name='version');

\echo G22 audit chain has no fork guard (unique prev_hash per org)
SELECT 'audit_events' WHERE NOT EXISTS (
  SELECT 1 FROM pg_index i JOIN pg_class c ON c.oid=i.indrelid
  WHERE c.relname='audit_events' AND i.indisunique AND pg_get_indexdef(i.indexrelid) ~ 'prev_hash');
