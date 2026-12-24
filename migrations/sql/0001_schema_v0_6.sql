-- Shasmi schema v0.6 (24 Dec 2026, folds the 8 layer audits and the RBAC audit). PostgreSQL 16/17: Supabase Postgres (cloud), AWS RDS (seam), embedded Postgres (desktop-lite).
-- Source of truth for Alembic migration 0001. Gates after upgrade (CI): review/db-gate.sql (22), layers/auth/auth_gate.py db,
-- layers/sync/sync_gate.py db, layers/ops/ops_gate.py db, Supabase splinter.
-- Run as a superuser (or Supabase `postgres`) once to create roles and extensions; everything after SET ROLE is owned by shasmi_owner.
--
-- Roles: shasmi_owner (owns schema + tables, used only by Alembic) | shasmi_app (backend login group: DML only, not owner,
--        NOBYPASSRLS, timeouts) | shasmi_provisioner (member of shasmi_app; owns the two sign-up functions in shasmi_priv) | shasmi_readonly (later,
--        with its own SELECT policies and a gate allow-list) | shasmi_worker (jobs; member of shasmi_app, 10 min timeout) |
--        shasmi_purger (member of shasmi_app; the only role that hard-deletes synced rows, after every device has acked). Supabase `postgres` and `service_role` bypass RLS: the app never uses them.
-- Tenancy: org_id on every org table; RLS ENABLE + FORCE; policies TO shasmi_app; tenant set per transaction with
--        set_config('app.org_id', <uuid>, true) (session SET banned); policies call (SELECT shasmi.current_org_id()) so Postgres
--        evaluates it once per statement, not per row. Every FK between org tables includes org_id (composite), so an FK check
--        (which bypasses RLS) can never point one org's row at another org's row.
-- Money: one domain per kind (d_amount, d_rate, d_qty, d_coeff, d_pct, d_factor, d_ratio, d_value); raw NUMERIC is banned.
--        Rounding policy is data (projects.rounding_*); the engine quantizes with decimal.localcontext. Decimals travel as JSON strings.
-- Lump sums (HK DEVB TC 41/2002, kept): the BOQ rate stands and the amount follows qty x rate; a subcontractor's exact lump sum
--        is stored on the cost side (quote_lines.lump_sum_amount) and any gap shows as a visible rounding variance.
-- History is never cascaded away: finance and history tables use ON DELETE RESTRICT; projects are archived (archived_at), not deleted.
-- Concurrency: version BIGINT on editable roots (commands send expected_version, 409 on mismatch); idempotency_keys for every
--        non-GET command; audit chain: per-org advisory lock + UNIQUE (org_id, prev_hash) fork guard.
-- Migration rules (Alembic, linted): SET lock_timeout = '5s' in every migration; CREATE INDEX CONCURRENTLY in its own
--        non-transactional migration; new FKs and CHECKs added NOT VALID then VALIDATE CONSTRAINT; NOT NULL only with a default or
--        backfill; expand -> migrate -> contract; applied migrations are never edited. Alembic never touches Supabase's auth/storage.
-- Auth: Supabase Auth. users.idp_subject = JWT sub; no FK to auth.users (keeps the RDS seam).
-- PII: audit_events stores ids, plus ip outside the hashed fields (nulled after 400 days); users are pseudonymised
--        on request (pseudonymised_at). Columns holding personal data carry COMMENT 'pii: ... retention: ...'.
-- Membership: every org table also has a RESTRICTIVE policy that needs an ACTIVE membership of the current user, so a wrong
--        or forged app.org_id returns nothing. Membership changes go through shasmi_priv functions only.
-- RBAC (review/layers/rbac/design.md): one grants table (role_assignments) scoped ORG > UNIT > PROJECT > PACKAGE > BILL, each
--        grant with expiry and reason; project visibility enforced by RESTRICTIVE policies; SoD pairs, audience and
--        built-in roles guarded by triggers; approval guard (permission, four eyes, self-approval, value limits) in the DB;
--        support grants honoured by RLS, READ blocks writes; every authz change logged by trigger; no roles in tokens
--        (orgs.authz_epoch bumps on change). All RBAC functions are SECURITY INVOKER except the change log (owned by
--        shasmi_provisioner, no BYPASSRLS), so no policy needs another role and nothing recurses.
-- Sync (ADR 0004): desktop uploads commands, not rows; the cloud re-runs each command; sync_receipts dedupe forever;
--        checkouts lease a project or subtree; human numbers start provisional offline; audit chains per (org, chain_id).
-- Partitioning (ADR later): audit_events, change_events, ledger_events by org or month past ~50M rows; PK must include the key.
-- Ids are UUIDv7 (time-ordered). Derived columns (net_unit_rate, gross_total, coefficient, line_amount, ...) are an engine cache.

-- ---- 0. Roles, schemas, extensions (superuser part) -----------------------------------------
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='shasmi_owner')       THEN CREATE ROLE shasmi_owner NOLOGIN NOBYPASSRLS; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='shasmi_app')         THEN CREATE ROLE shasmi_app NOLOGIN NOBYPASSRLS; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='shasmi_provisioner') THEN CREATE ROLE shasmi_provisioner NOLOGIN NOBYPASSRLS; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='shasmi_worker')      THEN CREATE ROLE shasmi_worker NOLOGIN NOBYPASSRLS; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='shasmi_purger')      THEN CREATE ROLE shasmi_purger NOLOGIN NOBYPASSRLS; END IF;
END $$;
GRANT shasmi_app TO shasmi_worker, shasmi_purger;
ALTER ROLE shasmi_worker SET statement_timeout = '10min';
ALTER ROLE shasmi_worker SET idle_in_transaction_session_timeout = '60s';
GRANT shasmi_app TO shasmi_provisioner;   -- so policies TO shasmi_app cover the sign-up functions
ALTER ROLE shasmi_app SET statement_timeout = '15s';
ALTER ROLE shasmi_app SET idle_in_transaction_session_timeout = '30s';
ALTER ROLE shasmi_app SET lock_timeout = '5s';
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA IF NOT EXISTS extensions;
CREATE EXTENSION IF NOT EXISTS ltree   SCHEMA extensions;
CREATE EXTENSION IF NOT EXISTS pg_trgm SCHEMA extensions;
CREATE EXTENSION IF NOT EXISTS vector  SCHEMA extensions;   -- pgvector, for AI search later
GRANT USAGE ON SCHEMA extensions TO shasmi_owner, shasmi_app, shasmi_provisioner;
CREATE SCHEMA shasmi AUTHORIZATION shasmi_owner;
CREATE SCHEMA shasmi_priv AUTHORIZATION shasmi_provisioner;
GRANT CREATE, USAGE ON SCHEMA shasmi_priv TO shasmi_owner;
REVOKE ALL ON SCHEMA shasmi, shasmi_priv FROM PUBLIC;
GRANT USAGE ON SCHEMA shasmi TO shasmi_app, shasmi_provisioner, shasmi_worker, shasmi_purger;
GRANT USAGE ON SCHEMA shasmi_priv TO shasmi_app;
-- Supabase only (skip on plain Postgres): keep shasmi out of "Exposed schemas" and run
--   REVOKE ALL ON SCHEMA shasmi FROM anon, authenticated;  ALTER DEFAULT PRIVILEGES FOR ROLE shasmi_owner IN SCHEMA shasmi REVOKE ALL ON TABLES FROM anon, authenticated;

SET ROLE shasmi_owner;
SET search_path = shasmi, extensions;

-- ---- Money and quantity domains (one precision per kind) -------------------------------------
CREATE DOMAIN d_amount AS NUMERIC(20,4);                                        -- money, signed (credits, omissions)
CREATE DOMAIN d_rate   AS NUMERIC(20,8) CHECK (VALUE >= 0);                     -- unit rates; credits use negative qty
CREATE DOMAIN d_qty    AS NUMERIC(20,6);                                        -- quantities, signed (omissions)
CREATE DOMAIN d_coeff  AS NUMERIC(24,10) CHECK (VALUE >= 0);                    -- RA coefficients
CREATE DOMAIN d_pct    AS NUMERIC(9,4)  CHECK (VALUE >= 0 AND VALUE <= 100);    -- wastage, retention, VAT, advance
CREATE DOMAIN d_factor AS NUMERIC(14,8) CHECK (VALUE > 0);                      -- indices, divisors, drawing scale
CREATE DOMAIN d_ratio  AS NUMERIC(10,8) CHECK (VALUE >= 0 AND VALUE <= 1);      -- match scores, shares
CREATE DOMAIN d_value  AS NUMERIC(20,8);                                        -- markup rule value (pct or amount), signed

-- ---- Context helpers (fixed search_path, not SECURITY DEFINER) --------------------------------
CREATE FUNCTION current_org_id()  RETURNS uuid LANGUAGE sql STABLE SET search_path = '' AS
  $$ SELECT NULLIF(pg_catalog.current_setting('app.org_id', true), '')::uuid $$;
CREATE FUNCTION current_user_id() RETURNS uuid LANGUAGE sql STABLE SET search_path = '' AS
  $$ SELECT NULLIF(pg_catalog.current_setting('app.user_id', true), '')::uuid $$;
CREATE FUNCTION current_sub()     RETURNS text LANGUAGE sql STABLE SET search_path = '' AS
  $$ SELECT NULLIF(pg_catalog.current_setting('app.sub', true), '') $$;
CREATE FUNCTION current_email()   RETURNS text LANGUAGE sql STABLE SET search_path = '' AS   -- from the verified token claim
  $$ SELECT pg_catalog.lower(NULLIF(pg_catalog.current_setting('app.email', true), '')) $$;

-- =========================================================================
-- 1. Identity and access
-- =========================================================================
CREATE TABLE orgs (
  id          UUID PRIMARY KEY,
  name        TEXT NOT NULL,
  currency    CHAR(3) NOT NULL DEFAULT 'AED',
  created_by  UUID,                               -- user who created it (bootstrap owner); no FK to keep sign-up one step
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE users (                          -- global person record; one user can belong to several orgs
  id           UUID PRIMARY KEY,
  email        TEXT NOT NULL CHECK (email = lower(email)),  -- not unique: Supabase and SSO can give one email two users
  pseudonymised_at TIMESTAMPTZ,
  name         TEXT NOT NULL,
  is_active    BOOLEAN NOT NULL DEFAULT TRUE,
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Sign-in sessions live in Supabase Auth; desktop-lite verifies the cloud token offline. Memberships and roles are in section 9.

-- =========================================================================
-- 2. Projects, members, rules
-- =========================================================================
CREATE TABLE projects (
  id                      UUID PRIMARY KEY,
  org_id                  UUID NOT NULL REFERENCES orgs(id),
  code                    TEXT NOT NULL,
  name                    TEXT NOT NULL,
  kind                    TEXT NOT NULL DEFAULT 'TENDER'
                          CHECK (kind IN ('MASTER','TENDER','HISTORICAL','SCENARIO')),
  stage                   TEXT NOT NULL DEFAULT 'PRE_TENDER'
                          CHECK (stage IN ('PRE_TENDER','SUBMITTED','AWARDED','LOST','CLOSED')),
  client_name             TEXT,
  region                  TEXT,
  project_type            TEXT,                 -- HIGHWAY, BUILDING, MEP, ...
  measurement_std         TEXT,                 -- POMI, CESMM4, NRM2, CPWD_DSR ...
  currency                CHAR(3) NOT NULL,
  base_date               DATE,                 -- price base for escalation
  cost_index              d_factor NOT NULL DEFAULT 1,
  location_factor         d_factor NOT NULL DEFAULT 1,
  rounding_rate_dp        SMALLINT NOT NULL DEFAULT 2,
  rounding_amount_dp      SMALLINT NOT NULL DEFAULT 2,
  round_rate_before_amt   BOOLEAN NOT NULL DEFAULT TRUE,
  rounding_mode           TEXT NOT NULL DEFAULT 'HALF_UP' CHECK (rounding_mode IN ('HALF_UP','HALF_EVEN')),
  forked_from_snapshot_id UUID,                 -- scenarios (v2)
  version                 BIGINT NOT NULL DEFAULT 1,  -- optimistic lock; bumped by every command
  time_zone               TEXT NOT NULL DEFAULT 'Asia/Dubai', -- business dates are DATE in this zone
  archived_at             TIMESTAMPTZ,          -- projects are archived, never deleted
  locked_at               TIMESTAMPTZ,          -- tender lock
  net_total               d_amount NOT NULL DEFAULT 0,   -- cache
  gross_total             d_amount NOT NULL DEFAULT 0,   -- cache
  created_by              UUID REFERENCES users(id),
  created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (org_id, code)
);

CREATE TABLE project_members (
  project_id  UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  user_id     UUID NOT NULL REFERENCES users(id),
  role_id     UUID NOT NULL,                    -- FK to roles(id) added in section 9
  valid_until TIMESTAMPTZ,                      -- time-boxed access for consultants and subcontractors
  PRIMARY KEY (project_id, user_id, role_id)
);

-- Markups by category / bill, with item override (Candy-style tender adjudication)
CREATE TABLE markup_rules (
  id            UUID PRIMARY KEY,
  project_id    UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  scope_node_id UUID,                          -- NULL = whole project; else a bill/level/item
  category      CHAR(1) CHECK (category IN ('M','L','P','S','O')),  -- NULL = all
  kind          TEXT NOT NULL CHECK (kind IN ('PERCENT','LUMP_SUM')),
  value         d_value NOT NULL,
  label         TEXT NOT NULL,                 -- 'Overheads', 'Profit', 'Risk'
  sort_order    INT NOT NULL DEFAULT 0
);

-- =========================================================================
-- 3. Resources (simple + complex) and the master library
-- =========================================================================
CREATE TABLE project_resources (
  id             UUID PRIMARY KEY,
  project_id     UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE, -- MASTER project = library
  resource_code  TEXT NOT NULL,                -- M1002, L1001, C-CONC-C30
  resource_kind  TEXT NOT NULL CHECK (resource_kind IN ('SIMPLE','COMPLEX')),
  category       CHAR(1) NOT NULL CHECK (category IN ('M','L','P','S','O')),
  description    TEXT NOT NULL,
  unit           TEXT NOT NULL,
  base_rate      d_rate NOT NULL DEFAULT 0,  -- input for SIMPLE, cache for COMPLEX
  rate_source    TEXT NOT NULL DEFAULT 'MANUAL'
                 CHECK (rate_source IN ('MANUAL','MASTER','QUOTE','HISTORICAL','INDEXED')),
  source_quote_line_id UUID,                   -- when rate came from an awarded quote
  variant_of_id  UUID REFERENCES project_resources(id),-- local variants (M1002-A)
  master_resource_id UUID,                     -- provenance into library
  llc            INT NOT NULL DEFAULT 0,       -- low-level code (cache)
  net_qty        d_qty NOT NULL DEFAULT 0, -- cache: total demand in project
  search_tsv     TSVECTOR GENERATED ALWAYS AS (to_tsvector('simple', resource_code || ' ' || description)) STORED,
  UNIQUE (project_id, resource_code)
);
CREATE INDEX project_resources_trgm ON project_resources USING GIN (description gin_trgm_ops);
CREATE INDEX project_resources_tsv  ON project_resources USING GIN (search_tsv);

CREATE TABLE complex_resource_lines (
  id                 UUID PRIMARY KEY,
  project_id         UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  parent_resource_id UUID NOT NULL REFERENCES project_resources(id) ON DELETE CASCADE,
  child_resource_id  UUID NOT NULL REFERENCES project_resources(id) ON DELETE RESTRICT,
  formula_expr       TEXT NOT NULL,             -- '0.4 * 1.05'
  coefficient        d_coeff NOT NULL,   -- cache of formula_expr
  wastage_pct        d_pct NOT NULL DEFAULT 0,
  sort_key           TEXT NOT NULL,
  CHECK (parent_resource_id <> child_resource_id)
);
CREATE INDEX crl_child ON complex_resource_lines (project_id, child_resource_id);

CREATE TABLE rate_history (                      -- price book over time (index, quotes)
  id           UUID PRIMARY KEY,
  resource_id  UUID NOT NULL REFERENCES project_resources(id) ON DELETE CASCADE,
  rate         d_rate NOT NULL,
  valid_from   DATE NOT NULL,
  source       TEXT NOT NULL,
  note         TEXT
);

-- =========================================================================
-- 4. BOQ tree and worksheets
-- =========================================================================
CREATE TABLE boq_nodes (
  id               UUID PRIMARY KEY,
  project_id       UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  parent_id        UUID REFERENCES boq_nodes(id) ON DELETE CASCADE,
  path             LTREE NOT NULL,              -- stable short ids, e.g. 'k3f.9az.0q1'
  sort_key         TEXT NOT NULL,               -- fractional index for order
  node_type        TEXT NOT NULL CHECK (node_type IN ('BILL','LEVEL','SUBLEVEL','ITEM','NOTE')),
  ref_code         TEXT,                        -- client numbering 'B1-02-004'
  description      TEXT NOT NULL,
  unit             TEXT,
  qty              d_qty,
  qty_source       TEXT NOT NULL DEFAULT 'CLIENT' CHECK (qty_source IN ('CLIENT','TAKEOFF','MANUAL')),
  pricing_mode     TEXT NOT NULL DEFAULT 'UNPRICED'
                   CHECK (pricing_mode IN ('UNPRICED','PLUG','SPLIT_PLUG','WORKSHEET','PROVISIONAL','RATE_ONLY','INCLUDED')),
  plug_rate        d_rate,               -- PLUG
  ra_divisor       d_factor NOT NULL DEFAULT 1,  -- worksheet basis /1 /100 /1000
  provenance       TEXT NOT NULL DEFAULT 'MANUAL'
                   CHECK (provenance IN ('MANUAL','MASTER','HISTORICAL','AI_DRAFT','QUOTE')),
  provenance_ref   JSONB,                       -- {projectId,nodeId,score}
  source_base_id   UUID REFERENCES boq_nodes(id) ON DELETE SET NULL, -- master/base item it came from
  reviewed_by      UUID REFERENCES users(id),   -- 'verified' tick
  reviewed_at      TIMESTAMPTZ,
  status           TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE','OMITTED')),
  source_sheet     TEXT,                        -- round-trip export
  source_row       INT,
  -- engine cache
  net_unit_rate    d_rate NOT NULL DEFAULT 0,
  gross_unit_rate  d_rate NOT NULL DEFAULT 0,
  net_total        d_amount NOT NULL DEFAULT 0,
  gross_total      d_amount NOT NULL DEFAULT 0,
  mlps_split       JSONB,                       -- {M:..,L:..,P:..,S:..} for sparkbars
  desc_tsv         TSVECTOR GENERATED ALWAYS AS (to_tsvector('english', coalesce(description,''))) STORED,
  desc_embedding   VECTOR(1024)                 -- v2
);
CREATE INDEX boq_path   ON boq_nodes USING GIST (path);
CREATE INDEX boq_parent ON boq_nodes (parent_id, sort_key);
CREATE INDEX boq_proj   ON boq_nodes (project_id, node_type);
CREATE INDEX boq_tsv    ON boq_nodes USING GIN (desc_tsv);
CREATE INDEX boq_trgm   ON boq_nodes USING GIN (description gin_trgm_ops);
-- v2: CREATE INDEX boq_vec ON boq_nodes USING hnsw (desc_embedding vector_cosine_ops);

CREATE TABLE split_plug_lines (                  -- SPLIT_PLUG mode
  boq_item_id  UUID NOT NULL REFERENCES boq_nodes(id) ON DELETE CASCADE,
  category     CHAR(1) NOT NULL CHECK (category IN ('M','L','P','S','O')),
  rate         d_rate NOT NULL,
  PRIMARY KEY (boq_item_id, category)
);

CREATE TABLE boq_worksheet_lines (
  id            UUID PRIMARY KEY,
  project_id    UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  boq_item_id   UUID NOT NULL REFERENCES boq_nodes(id) ON DELETE CASCADE,
  sort_key      TEXT NOT NULL,
  line_type     TEXT NOT NULL CHECK (line_type IN ('RESOURCE','VARIABLE','COMMENT','SUBTOTAL')),
  resource_id   UUID REFERENCES project_resources(id) ON DELETE RESTRICT,
  var_name      TEXT,                           -- VARIABLE lines: THK = 0.15
  label         TEXT,
  formula_expr  TEXT,                           -- '2.5 * 1.05 / THK'
  coefficient   d_coeff NOT NULL DEFAULT 0,  -- cache of formula_expr
  wastage_pct   d_pct NOT NULL DEFAULT 0,
  line_amount   d_rate NOT NULL DEFAULT 0    -- cache
);
CREATE INDEX ws_item ON boq_worksheet_lines (boq_item_id, sort_key);
CREATE INDEX ws_res  ON boq_worksheet_lines (project_id, resource_id);

-- =========================================================================
-- 5. Audit, snapshots, comments
-- =========================================================================
CREATE TABLE change_events (
  id           BIGSERIAL PRIMARY KEY,
  project_id   UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  rev          BIGINT NOT NULL,
  user_id      UUID REFERENCES users(id),
  at           TIMESTAMPTZ NOT NULL DEFAULT now(),
  command      JSONB NOT NULL,
  inverse      JSONB NOT NULL,
  summary      TEXT NOT NULL,
  node_ids     UUID[] NOT NULL DEFAULT '{}',
  resource_ids UUID[] NOT NULL DEFAULT '{}',
  prev_hash    BYTEA,
  hash         BYTEA,
  UNIQUE (project_id, rev)
);
CREATE INDEX ce_nodes ON change_events USING GIN (node_ids);
CREATE INDEX ce_res   ON change_events USING GIN (resource_ids);

CREATE TABLE snapshots (
  id          UUID PRIMARY KEY,
  project_id  UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  rev         BIGINT NOT NULL,
  kind        TEXT NOT NULL CHECK (kind IN ('MANUAL','AUTO','TENDER_REV','CONTRACT_BASELINE')),
  label       TEXT NOT NULL,
  tender_rev_no INT,
  storage_key    TEXT NOT NULL,                -- .shasmi package in object storage (resumable upload)
  payload_sha256 BYTEA NOT NULL,
  net_total   d_amount,
  gross_total d_amount,
  created_by  UUID REFERENCES users(id),
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE comments (
  id          UUID PRIMARY KEY,
  project_id  UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  target_type TEXT NOT NULL,                   -- BOQ_NODE, RESOURCE, QUOTE_LINE, IPC_LINE
  target_id   UUID NOT NULL,
  author_id   UUID REFERENCES users(id),
  body        TEXT NOT NULL,
  resolved    BOOLEAN NOT NULL DEFAULT FALSE,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE attachments (
  id          UUID PRIMARY KEY,
  project_id  UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  file_name   TEXT NOT NULL,
  mime        TEXT NOT NULL,
  sha256      BYTEA NOT NULL,
  storage_key TEXT NOT NULL,                   -- local path or object key
  uploaded_by UUID REFERENCES users(id),
  uploaded_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE import_templates (
  id          UUID PRIMARY KEY,
  org_id      UUID NOT NULL REFERENCES orgs(id),
  name        TEXT NOT NULL,                   -- 'ADNOC BOQ layout'
  mapping     JSONB NOT NULL                   -- column map + hierarchy rules
);

-- =========================================================================
-- 6. Adjacent module A: BOQ revision / addendum diff
-- =========================================================================
CREATE TABLE boq_revisions (
  id              UUID PRIMARY KEY,
  project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  base_snapshot_id UUID NOT NULL REFERENCES snapshots(id),
  incoming_file_id UUID REFERENCES attachments(id),
  label           TEXT NOT NULL,               -- 'Addendum 2'
  status          TEXT NOT NULL DEFAULT 'REVIEWING' CHECK (status IN ('REVIEWING','APPLIED','DISCARDED')),
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE boq_revision_deltas (
  id            UUID PRIMARY KEY,
  revision_id   UUID NOT NULL REFERENCES boq_revisions(id) ON DELETE CASCADE,
  node_id       UUID,                          -- existing node (NULL for ADDED)
  incoming      JSONB,                         -- parsed incoming row
  change_type   TEXT NOT NULL CHECK (change_type IN ('ADDED','DELETED','QTY','UNIT','DESC_COSMETIC',
                                                     'DESC_SCOPE','MOVED','SPLIT','MERGED','RENUMBERED')),
  match_score   d_ratio,
  old_qty       d_qty,
  new_qty       d_qty,
  amount_delta  d_amount,                 -- engine: (new-old) * current rate
  explanation   TEXT,                          -- ML / rule note
  decision      TEXT NOT NULL DEFAULT 'PENDING' CHECK (decision IN ('PENDING','ACCEPTED','REJECTED')),
  decided_by    UUID REFERENCES users(id),
  decided_at    TIMESTAMPTZ
);

-- =========================================================================
-- 7. Adjacent module B: subcontract / supplier quotes and bid leveling
-- =========================================================================
CREATE TABLE vendors (
  id         UUID PRIMARY KEY,
  org_id     UUID NOT NULL REFERENCES orgs(id),
  name       TEXT NOT NULL,
  trade      TEXT,
  contact    JSONB
);

CREATE TABLE packages (                        -- what you send out
  id          UUID PRIMARY KEY,
  project_id  UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  name        TEXT NOT NULL,                   -- 'MEP - Fire fighting'
  category    CHAR(1) NOT NULL CHECK (category IN ('M','S')),
  due_date    DATE,
  status      TEXT NOT NULL DEFAULT 'DRAFT' CHECK (status IN ('DRAFT','SENT','LEVELING','AWARDED'))
);

CREATE TABLE package_items (
  id          UUID PRIMARY KEY,
  package_id  UUID NOT NULL REFERENCES packages(id) ON DELETE CASCADE,
  boq_item_id UUID REFERENCES boq_nodes(id),
  resource_id UUID REFERENCES project_resources(id),
  required_qty d_qty,
  CHECK (boq_item_id IS NOT NULL OR resource_id IS NOT NULL)
);

CREATE TABLE quotes (
  id            UUID PRIMARY KEY,
  package_id    UUID NOT NULL REFERENCES packages(id) ON DELETE CASCADE,
  vendor_id     UUID NOT NULL REFERENCES vendors(id),
  revision      INT NOT NULL DEFAULT 1,
  received_at   DATE,
  valid_until   DATE,
  payment_terms TEXT,
  advance_pct   d_pct,
  retention_pct d_pct,
  lead_time_days INT,
  discount_rules JSONB,                        -- bundle discounts for split award
  file_id       UUID REFERENCES attachments(id),
  status        TEXT NOT NULL DEFAULT 'RECEIVED' CHECK (status IN ('RECEIVED','NORMALISED','AWARDED','REJECTED'))
);

CREATE TABLE quote_lines (
  id             UUID PRIMARY KEY,
  quote_id       UUID NOT NULL REFERENCES quotes(id) ON DELETE CASCADE,
  boq_item_id    UUID REFERENCES boq_nodes(id),
  resource_id    UUID REFERENCES project_resources(id),
  vendor_ref     TEXT,
  vendor_desc    TEXT,
  vendor_unit    TEXT,
  vendor_qty     d_qty,
  quoted_rate    d_rate,
  scope_state    TEXT NOT NULL DEFAULT 'NOT_STATED'
                 CHECK (scope_state IN ('INCLUDED','EXCLUDED','NOT_STATED','ALLOWANCE','ALTERNATE','QUALIFIED')),
  lump_sum_amount d_amount,                     -- sub's exact lump sum (cost side); BOQ rate stands
  gap_allowance  d_amount,                -- estimator plug, kept separate
  alt_brand      TEXT,
  source_excerpt TEXT,
  match_score    d_ratio,
  match_status   TEXT NOT NULL DEFAULT 'SUGGESTED' CHECK (match_status IN ('SUGGESTED','CONFIRMED','UNMATCHED'))
);

CREATE TABLE quote_qualifications (
  id        UUID PRIMARY KEY,
  quote_id  UUID NOT NULL REFERENCES quotes(id) ON DELETE CASCADE,
  kind      TEXT NOT NULL CHECK (kind IN ('EXCLUSION','INCLUSION','ASSUMPTION','COMMERCIAL')),
  text      TEXT NOT NULL,
  cost_impact d_amount
);

CREATE TABLE awards (
  id           UUID PRIMARY KEY,
  package_id   UUID NOT NULL REFERENCES packages(id) ON DELETE CASCADE,
  quote_id     UUID NOT NULL REFERENCES quotes(id),
  boq_item_id  UUID REFERENCES boq_nodes(id),  -- NULL = whole package
  awarded_rate d_rate,
  approved_by  UUID REFERENCES users(id),
  approved_at  TIMESTAMPTZ,
  pushed_event_rev BIGINT                      -- change_events.rev that pushed rate to BOQ
);

-- =========================================================================
-- 8. Adjacent module C: IPA / IPC and variations (post-award, append-only)
-- =========================================================================
CREATE TABLE contract_terms (
  project_id        UUID PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
  baseline_snapshot_id UUID NOT NULL REFERENCES snapshots(id),
  retention_pct     d_pct NOT NULL DEFAULT 10,
  retention_cap_pct d_pct,
  advance_amount    d_amount NOT NULL DEFAULT 0,
  advance_recovery_pct d_pct NOT NULL DEFAULT 0,
  payment_days      INT NOT NULL DEFAULT 56,
  vat_pct           d_pct NOT NULL DEFAULT 5
);

CREATE TABLE variations (
  id             UUID PRIMARY KEY,
  project_id     UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  vo_no          TEXT NOT NULL,
  title          TEXT NOT NULL,
  instruction_ref TEXT,
  status         TEXT NOT NULL DEFAULT 'PENDING'
                 CHECK (status IN ('NOTIFIED','PENDING','SUBMITTED','APPROVED','REJECTED')),
  claimed_amount d_amount,
  approved_amount d_amount,
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (project_id, vo_no)
);
-- VO items are boq_nodes under a BILL named 'Variations' with a link row:
CREATE TABLE variation_items (
  variation_id UUID NOT NULL REFERENCES variations(id) ON DELETE CASCADE,
  boq_item_id  UUID NOT NULL REFERENCES boq_nodes(id),
  PRIMARY KEY (variation_id, boq_item_id)
);

CREATE TABLE ipc_periods (
  id            UUID PRIMARY KEY,
  project_id    UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  period_no     INT NOT NULL,
  cutoff_date   DATE NOT NULL,
  status        TEXT NOT NULL DEFAULT 'DRAFT'
                CHECK (status IN ('DRAFT','SUBMITTED','CERTIFIED','PAID')),
  prepared_by   UUID REFERENCES users(id),
  submitted_at  TIMESTAMPTZ,
  certified_by  UUID REFERENCES users(id),
  certified_at  TIMESTAMPTZ,
  due_date      DATE,
  paid_at       DATE,
  UNIQUE (project_id, period_no),
  CHECK (certified_by IS NULL OR certified_by <> prepared_by)
);

-- Append-only ledger: every measurement, certification, deduction is an event.
CREATE TABLE ledger_events (
  id            BIGSERIAL PRIMARY KEY,
  project_id    UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  period_id     UUID NOT NULL REFERENCES ipc_periods(id),
  kind          TEXT NOT NULL CHECK (kind IN ('MEASURE_CLAIMED','MEASURE_CERTIFIED','VO_CLAIMED','VO_CERTIFIED',
                                              'MATERIALS_ON_SITE','RETENTION','RETENTION_RELEASE',
                                              'ADVANCE_RECOVERY','DEDUCTION','REVERSAL')),
  boq_item_id   UUID REFERENCES boq_nodes(id),
  variation_id  UUID REFERENCES variations(id),
  qty_delta     d_qty,
  amount_delta  d_amount,
  evidence_ids  UUID[] NOT NULL DEFAULT '{}',  -- attachments
  reverses_id   BIGINT REFERENCES ledger_events(id),
  user_id       UUID REFERENCES users(id),
  at            TIMESTAMPTZ NOT NULL DEFAULT now(),
  note          TEXT
);
CREATE INDEX le_period ON ledger_events (project_id, period_id);
CREATE INDEX le_item   ON ledger_events (project_id, boq_item_id);
-- No UPDATE/DELETE grants on ledger_events for the app role; corrections are REVERSAL rows.
-- Certified(this period) = cumulative(<= period) - cumulative(< period), computed by the engine.

-- =========================================================================
-- 9. Later hooks (v2+): planning link, takeoff
-- =========================================================================
CREATE TABLE schedule_activities (
  id          UUID PRIMARY KEY,
  project_id  UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  code        TEXT NOT NULL,
  name        TEXT NOT NULL,
  start_date  DATE,
  finish_date DATE
);
CREATE TABLE boq_activity_links (
  boq_item_id UUID NOT NULL REFERENCES boq_nodes(id) ON DELETE CASCADE,
  activity_id UUID NOT NULL REFERENCES schedule_activities(id) ON DELETE CASCADE,
  qty_share   d_ratio NOT NULL,
  PRIMARY KEY (boq_item_id, activity_id)
);

CREATE TABLE drawing_sheets (
  id         UUID PRIMARY KEY,
  project_id UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  sheet_no   TEXT NOT NULL,
  rev_no     TEXT,
  file_id    UUID NOT NULL REFERENCES attachments(id),
  page_no    INT NOT NULL DEFAULT 1,
  scale      d_factor                    -- calibrated units per normalised unit
);
CREATE TABLE takeoff_markups (
  id          UUID PRIMARY KEY,
  sheet_id    UUID NOT NULL REFERENCES drawing_sheets(id) ON DELETE CASCADE,
  boq_item_id UUID REFERENCES boq_nodes(id),
  geometry    TEXT NOT NULL CHECK (geometry IN ('COUNT','LINEAR','AREA')),
  coords      JSONB NOT NULL,                 -- normalised [0..1] sheet coordinates
  deduct      BOOLEAN NOT NULL DEFAULT FALSE,
  qty         d_qty                   -- cache, recomputed when scale changes
);

-- =========================================================================
-- 9. Tenancy, roles, approvals, audit (v0.3)
-- =========================================================================
CREATE TABLE org_settings (
  org_id        UUID PRIMARY KEY REFERENCES orgs(id),
  sod_mode      TEXT NOT NULL DEFAULT 'STRICT' CHECK (sod_mode IN ('STRICT','SELF_APPROVE')),  -- IPC is always strict
  mfa_required  BOOLEAN NOT NULL DEFAULT FALSE,     -- Owner/Admin always need MFA
  data_region   TEXT NOT NULL DEFAULT 'me-central-1',
  session_idle_minutes    INT NOT NULL DEFAULT 60  CHECK (session_idle_minutes BETWEEN 5 AND 720),
  session_absolute_hours  INT NOT NULL DEFAULT 12  CHECK (session_absolute_hours BETWEEN 1 AND 168),
  offline_grace_days      INT NOT NULL DEFAULT 7   CHECK (offline_grace_days BETWEEN 0 AND 14)
);

CREATE TABLE org_memberships (
  org_id      UUID NOT NULL REFERENCES orgs(id),
  user_id     UUID NOT NULL REFERENCES users(id),
  org_role    TEXT NOT NULL CHECK (org_role IN ('OWNER','ADMIN','BILLING','MEMBER','EXTERNAL')),
  status      TEXT NOT NULL DEFAULT 'INVITED' CHECK (status IN ('INVITED','ACTIVE','SUSPENDED')),
  invited_by  UUID REFERENCES users(id),
  joined_at   TIMESTAMPTZ,
  PRIMARY KEY (org_id, user_id)
);

CREATE TABLE identity_providers (               -- one row per company SSO (Entra ID, Google Workspace, Okta)
  id             UUID PRIMARY KEY,
  org_id         UUID NOT NULL REFERENCES orgs(id),
  protocol       TEXT NOT NULL CHECK (protocol IN ('SAML','OIDC')),
  provider_name  TEXT NOT NULL,                   -- SAML provider id in Supabase Auth
  enabled        BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE permissions (                       -- catalogue, generated from shasmi/authz/catalogue.py
  key          TEXT PRIMARY KEY,                  -- e.g. 'boq.edit', 'ipc.certify', 'library.rate.approve'
  module       TEXT NOT NULL,
  description  TEXT NOT NULL
);

CREATE TABLE roles (
  id      UUID PRIMARY KEY,
  org_id  UUID NOT NULL REFERENCES orgs(id),      -- built-in roles are seeded into each org at creation
  key     TEXT NOT NULL,                          -- ESTIMATOR, ESTIMATION_MANAGER, QS, PROCUREMENT, PLANNER,
                                                  -- COMMERCIAL_MANAGER, SITE_QS, VIEWER, SUBCONTRACTOR, or custom
  name    TEXT NOT NULL,
  UNIQUE (org_id, key)
);
ALTER TABLE project_members ADD CONSTRAINT project_members_role_fk FOREIGN KEY (role_id) REFERENCES roles(id);

CREATE TABLE role_permissions (
  role_id         UUID NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
  permission_key  TEXT NOT NULL REFERENCES permissions(key),
  PRIMARY KEY (role_id, permission_key)
);

CREATE TABLE package_access (                    -- subcontractor portal: sees only packages listed here
  package_id  UUID NOT NULL REFERENCES packages(id) ON DELETE CASCADE,
  user_id     UUID NOT NULL REFERENCES users(id),
  expires_at  TIMESTAMPTZ,
  PRIMARY KEY (package_id, user_id)
);

CREATE TABLE approval_requests (
  id                   UUID PRIMARY KEY,
  org_id               UUID NOT NULL REFERENCES orgs(id),
  project_id           UUID REFERENCES projects(id),
  subject_type         TEXT NOT NULL,             -- RATE_PROMOTION, ESTIMATE_LOCK, TENDER_PRICE, AWARD, VARIATION, IPC
  subject_id           UUID NOT NULL,
  subject_hash         TEXT NOT NULL,             -- hash of the version approved; any edit makes it STALE
  required_permission  TEXT NOT NULL REFERENCES permissions(key),
  state                TEXT NOT NULL DEFAULT 'DRAFT'
                       CHECK (state IN ('DRAFT','SUBMITTED','APPROVED','REJECTED','STALE')),
  requested_by         UUID NOT NULL REFERENCES users(id),
  requested_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  decided_by           UUID REFERENCES users(id),
  decided_at           TIMESTAMPTZ,
  reason               TEXT,
  self_approved        BOOLEAN NOT NULL DEFAULT FALSE,
  offline              BOOLEAN NOT NULL DEFAULT FALSE,   -- approved in desktop-lite before upload
  CHECK (decided_by IS NULL OR decided_by <> requested_by OR (self_approved AND reason IS NOT NULL)),
  CHECK (NOT (subject_type = 'IPC' AND self_approved))  -- preparer never certifies an IPC
);

CREATE TABLE audit_events (                      -- append-only; hash chain per org
  id             UUID PRIMARY KEY,
  org_id         UUID NOT NULL REFERENCES orgs(id),
  at             TIMESTAMPTZ NOT NULL DEFAULT now(),
  actor_user_id  UUID REFERENCES users(id),
  actor_kind     TEXT NOT NULL CHECK (actor_kind IN ('USER','WORKER','AI','SUPPORT','SYSTEM')),
  action         TEXT NOT NULL,                   -- permission key or system action
  subject_type   TEXT,
  subject_id     UUID,
  detail         JSONB NOT NULL DEFAULT '{}',
  ip             INET,                            -- not in the hash (AUDIT_HASH_FIELDS); nulled by shasmi_purger after 400 days
  chain_id       UUID NOT NULL DEFAULT '00000000-0000-0000-0000-000000000000',  -- zero = cloud chain; else a device segment
  hash_alg       SMALLINT NOT NULL DEFAULT 1,     -- canonical encoding version (RFC 8785 JCS + fixed decimal/time rules)
  prev_hash      BYTEA,
  hash           BYTEA NOT NULL
);
CREATE INDEX audit_org_at ON audit_events (org_id, at);
CREATE UNIQUE INDEX audit_chain_fork_guard ON audit_events (org_id, chain_id, prev_hash) NULLS NOT DISTINCT;  -- one child per parent; first row has NULL

CREATE TABLE support_access_grants (             -- break-glass, granted by an org Owner
  id               UUID PRIMARY KEY,
  org_id           UUID NOT NULL REFERENCES orgs(id),
  granted_by       UUID NOT NULL REFERENCES users(id),
  support_user_id  UUID NOT NULL REFERENCES users(id),
  scope            TEXT NOT NULL CHECK (scope IN ('READ','READ_WRITE')),
  reason           TEXT NOT NULL,                   -- shown to the org; checked with expires_at on every request
  expires_at       TIMESTAMPTZ NOT NULL,
  revoked_at       TIMESTAMPTZ
);

-- Control plane (lives in the shared DB; not org-scoped, no RLS; only the platform role reads it)
CREATE TABLE tenant_routes (
  org_id          UUID PRIMARY KEY REFERENCES orgs(id),
  tier            TEXT NOT NULL DEFAULT 'POOL' CHECK (tier IN ('POOL','SILO')),
  dsn_secret_ref  TEXT NOT NULL,                  -- Secrets Manager name; desktop-lite: 'local'
  kms_key_arn     TEXT                            -- SILO only
);


-- =========================================================================
-- 11. v0.5 additions from the layer audits (auth, sync, backend, API, ops)
-- =========================================================================
CREATE TABLE user_identities (                   -- one person, several sign-ins (email, Entra SSO, Google)
  idp_subject  TEXT PRIMARY KEY,                  -- JWT sub
  user_id      UUID NOT NULL REFERENCES users(id),
  provider     TEXT NOT NULL,                     -- supabase, saml:<provider id>
  linked_at    TIMESTAMPTZ NOT NULL,              -- set only after the user proves both identities
  deleted_at   TIMESTAMPTZ
);
CREATE INDEX user_identities_user ON user_identities (user_id);

CREATE TABLE invitations (                       -- token hash, expiry, single use; never matched on email alone
  id           UUID PRIMARY KEY,
  org_id       UUID NOT NULL REFERENCES orgs(id),
  email        TEXT NOT NULL CHECK (email = lower(email)),
  org_role     TEXT NOT NULL CHECK (org_role IN ('ADMIN','BILLING','MEMBER','EXTERNAL')),
  token_hash   BYTEA NOT NULL UNIQUE,
  invited_by   UUID NOT NULL REFERENCES users(id),
  expires_at   TIMESTAMPTZ NOT NULL,
  accepted_at  TIMESTAMPTZ,
  accepted_by  UUID REFERENCES users(id),
  deleted_at   TIMESTAMPTZ,
  CHECK ((accepted_at IS NULL) = (accepted_by IS NULL))
);

CREATE TABLE sso_domains (                       -- sign-in routing by domain only after proof of ownership (DNS TXT)
  id                    UUID PRIMARY KEY,
  org_id                UUID NOT NULL REFERENCES orgs(id),
  identity_provider_id  UUID NOT NULL REFERENCES identity_providers(id),
  domain                TEXT NOT NULL CHECK (domain = lower(domain)),
  verification_token_hash BYTEA NOT NULL,
  verified_at           TIMESTAMPTZ,
  deleted_at            TIMESTAMPTZ,
  UNIQUE (domain)                                 -- one org owns a domain
);

CREATE TABLE devices (                           -- desktop-lite device keys; offline grace is bound to these
  id              UUID PRIMARY KEY,
  org_id          UUID NOT NULL REFERENCES orgs(id),
  user_id         UUID NOT NULL REFERENCES users(id),
  public_key      BYTEA NOT NULL,                 -- Ed25519; private key in the OS keychain
  last_online_at  TIMESTAMPTZ NOT NULL,           -- server time of the last online check
  grace_until     TIMESTAMPTZ NOT NULL,           -- last_online_at + org offline_grace_days, signed by the cloud
  last_acked_seq  BIGINT NOT NULL DEFAULT 0,
  revoked_at      TIMESTAMPTZ
);

CREATE TABLE checkouts (                         -- lease on a project or subtree for offline work
  id              UUID PRIMARY KEY,
  org_id          UUID NOT NULL REFERENCES orgs(id),
  project_id      UUID NOT NULL REFERENCES projects(id),
  device_id       UUID NOT NULL REFERENCES devices(id),
  scope_node_id   UUID REFERENCES boq_nodes(id),
  base_rev        BIGINT NOT NULL,
  base_versions   JSONB NOT NULL,                 -- version of each root at checkout (ABA guard)
  lease_expires_at TIMESTAMPTZ NOT NULL,
  released_at     TIMESTAMPTZ
);
CREATE UNIQUE INDEX one_live_lease ON checkouts (org_id, project_id, coalesce(scope_node_id, '00000000-0000-0000-0000-000000000000'))
  WHERE released_at IS NULL;

CREATE TABLE sync_receipts (                     -- permanent dedupe of uploaded commands (idempotency keys expire)
  org_id            UUID NOT NULL REFERENCES orgs(id),
  device_id         UUID NOT NULL REFERENCES devices(id),
  client_command_id UUID NOT NULL,
  local_seq         BIGINT NOT NULL,
  outcome           TEXT NOT NULL CHECK (outcome IN ('APPLIED','CONFLICT','REJECTED')),
  cloud_rev         BIGINT,
  result            JSONB NOT NULL,
  received_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, device_id, client_command_id),
  UNIQUE (org_id, device_id, local_seq)
);

CREATE TABLE sync_quarantine (                   -- commands the cloud could not apply; shown to the user to resolve
  id                UUID PRIMARY KEY,
  org_id            UUID NOT NULL REFERENCES orgs(id),
  device_id         UUID NOT NULL REFERENCES devices(id),
  client_command_id UUID NOT NULL,
  command           JSONB NOT NULL,
  reason            TEXT NOT NULL,
  received_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
  resolved_at       TIMESTAMPTZ,
  resolved_by       UUID REFERENCES users(id)
);

CREATE TABLE jobs (                              -- recalcs, imports, prints, exports; worker uses FOR UPDATE SKIP LOCKED
  id            UUID PRIMARY KEY,
  org_id        UUID NOT NULL REFERENCES orgs(id),
  project_id    UUID REFERENCES projects(id),
  kind          TEXT NOT NULL,
  payload       JSONB NOT NULL,
  status        TEXT NOT NULL DEFAULT 'QUEUED' CHECK (status IN ('QUEUED','RUNNING','DONE','FAILED','CANCELLED')),
  requested_by  UUID NOT NULL REFERENCES users(id),
  run_after     TIMESTAMPTZ NOT NULL DEFAULT now(),
  locked_until  TIMESTAMPTZ,                      -- lease; expired leases are retried
  attempts      INT NOT NULL DEFAULT 0,
  max_attempts  INT NOT NULL DEFAULT 3,
  last_error    TEXT,                             -- no rates or personal data
  result_key    TEXT,                             -- object storage key; downloads via short-lived signed URL
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at   TIMESTAMPTZ,
  deleted_at    TIMESTAMPTZ
);
CREATE INDEX jobs_ready ON jobs (status, run_after) WHERE status = 'QUEUED';

CREATE TABLE outbox (                            -- written in the command's transaction; a relay publishes after commit
  id            UUID PRIMARY KEY,
  org_id        UUID NOT NULL REFERENCES orgs(id),
  topic         TEXT NOT NULL,
  payload       JSONB NOT NULL,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  published_at  TIMESTAMPTZ,
  deleted_at    TIMESTAMPTZ
);
CREATE INDEX outbox_unpublished ON outbox (created_at) WHERE published_at IS NULL;

-- sync columns on existing tables
ALTER TABLE change_events ADD COLUMN origin_device_id UUID, ADD COLUMN client_command_id UUID, ADD COLUMN local_seq BIGINT,
  ADD COLUMN base_rev BIGINT, ADD COLUMN received_at TIMESTAMPTZ NOT NULL DEFAULT now();   -- server time decides deadlines
ALTER TABLE approval_requests ADD COLUMN received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  ADD CONSTRAINT offline_sod_not_final CHECK (NOT (offline AND state = 'APPROVED'
      AND subject_type IN ('IPC','AWARD','TENDER_PRICE','ESTIMATE_LOCK')));
-- human numbers start provisional offline; the cloud assigns the final one on upload
ALTER TABLE variations        ADD COLUMN vo_no_provisional BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE ipc_periods       ADD COLUMN period_no_provisional BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE projects          ADD COLUMN code_provisional BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE project_resources ADD COLUMN resource_code_provisional BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE variations        DROP CONSTRAINT variations_project_id_vo_no_key;
ALTER TABLE ipc_periods       DROP CONSTRAINT ipc_periods_project_id_period_no_key;
ALTER TABLE projects          DROP CONSTRAINT projects_org_id_code_key;
ALTER TABLE project_resources DROP CONSTRAINT project_resources_project_id_resource_code_key;
CREATE UNIQUE INDEX vo_no_final      ON variations        (project_id, vo_no)         WHERE NOT vo_no_provisional;
CREATE UNIQUE INDEX period_no_final  ON ipc_periods       (project_id, period_no)     WHERE NOT period_no_provisional;
CREATE UNIQUE INDEX project_code_final ON projects        (org_id, code)              WHERE NOT code_provisional;
CREATE UNIQUE INDEX resource_code_final ON project_resources (project_id, resource_code) WHERE NOT resource_code_provisional;
-- fractional sort keys must not collide between devices
CREATE UNIQUE INDEX boq_sibling_order ON boq_nodes (parent_id, sort_key) NULLS NOT DISTINCT;
CREATE UNIQUE INDEX ws_order  ON boq_worksheet_lines (boq_item_id, sort_key);
CREATE UNIQUE INDEX crl_order ON complex_resource_lines (parent_resource_id, sort_key);

-- personal data map (ops gate): retention rules travel with the column
COMMENT ON COLUMN users.email          IS 'pii: contact; retention: account life, pseudonymised on request';
COMMENT ON COLUMN users.name           IS 'pii: name; retention: account life, pseudonymised on request';
COMMENT ON COLUMN vendors.contact      IS 'pii: business contact; retention: org life, erased on request';
COMMENT ON COLUMN invitations.email    IS 'pii: contact; retention: 30 days after expiry';
COMMENT ON COLUMN sso_domains.domain   IS 'org data; retention: org life';
COMMENT ON COLUMN audit_events.ip      IS 'pii: network; retention: 400 days (DPDP Rule 6(e) one-year log floor), then nulled';

CREATE TABLE idempotency_keys (                  -- Idempotency-Key header on every non-GET command; inserted in the command's tx
  org_id           UUID NOT NULL REFERENCES orgs(id),
  user_id          UUID NOT NULL REFERENCES users(id),   -- keys never cross users
  key              TEXT NOT NULL,
  request_hash     BYTEA NOT NULL,               -- method + path + canonical body; same key, other request -> 422
  status           TEXT NOT NULL CHECK (status IN ('IN_PROGRESS','DONE')),   -- IN_PROGRESS within lease -> 409
  locked_until     TIMESTAMPTZ NOT NULL,          -- lease, so a crashed request doesn't stick
  status_code      SMALLINT,
  response_headers JSONB,
  response         JSONB,                         -- replayed for the same key + request
  created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
  expires_at       TIMESTAMPTZ NOT NULL DEFAULT now() + interval '24 hours',
  PRIMARY KEY (org_id, user_id, key)
);


-- =========================================================================
-- 12. Roles and permissions (v0.6, RBAC audit)
-- =========================================================================
ALTER TABLE orgs ADD COLUMN authz_epoch BIGINT NOT NULL DEFAULT 0;       -- bumped on any authz change; caches key on it
CREATE TABLE org_units (                          -- branch / division / region, a tree per org
  id      UUID PRIMARY KEY,
  org_id  UUID NOT NULL REFERENCES orgs(id),
  path    ltree NOT NULL,
  name    TEXT NOT NULL,
  UNIQUE (org_id, path)
);
ALTER TABLE projects ADD COLUMN unit_id UUID REFERENCES org_units(id);
CREATE TABLE unit_projects (                      -- authz index kept by trigger, so visibility never reads projects (no recursion)
  org_id          UUID NOT NULL REFERENCES orgs(id),
  member_project  UUID NOT NULL REFERENCES projects(id),
  unit_id         UUID REFERENCES org_units(id),
  PRIMARY KEY (org_id, member_project)
);
ALTER TABLE roles ADD COLUMN audience TEXT NOT NULL DEFAULT 'INTERNAL' CHECK (audience IN ('INTERNAL','EXTERNAL')),
                  ADD COLUMN is_system BOOLEAN NOT NULL DEFAULT false;     -- built-in roles are read-only; clone to change
ALTER TABLE permissions ADD COLUMN external_ok BOOLEAN NOT NULL DEFAULT false,
                        ADD COLUMN tier TEXT NOT NULL DEFAULT 'LOW' CHECK (tier IN ('LOW','HIGH','CRITICAL')),
                        ADD COLUMN field_class TEXT;            -- e.g. NET_COST, MARGIN: hidden in reads, exports and copy without it
CREATE TABLE role_assignments (                   -- the one grants table
  id                UUID PRIMARY KEY,
  org_id            UUID NOT NULL REFERENCES orgs(id),
  user_id           UUID NOT NULL REFERENCES users(id),
  role_id           UUID NOT NULL REFERENCES roles(id),
  scope_kind        TEXT NOT NULL CHECK (scope_kind IN ('ORG','UNIT','PROJECT','PACKAGE','BILL')),
  scope_id          UUID NOT NULL,                -- org, unit, project, package or bill node id
  scope_project_id  UUID,                         -- set by trigger for PROJECT, PACKAGE, BILL
  valid_from        TIMESTAMPTZ NOT NULL DEFAULT now(),
  valid_until       TIMESTAMPTZ,                  -- required for EXTERNAL roles (<= 90 days)
  granted_by        UUID NOT NULL REFERENCES users(id),
  reason            TEXT NOT NULL,
  revoked_at        TIMESTAMPTZ,
  revoked_by        UUID REFERENCES users(id)
);
CREATE INDEX ra_live ON role_assignments (org_id, user_id) WHERE revoked_at IS NULL;
CREATE TABLE sod_rules (                          -- platform pairs no role and no person may hold on one scope
  perm_a TEXT NOT NULL REFERENCES permissions(key),
  perm_b TEXT NOT NULL REFERENCES permissions(key),
  PRIMARY KEY (perm_a, perm_b)
);
CREATE TABLE approval_contributors (              -- everyone who changed the approved subject version
  approval_id  UUID NOT NULL REFERENCES approval_requests(id),
  org_id       UUID NOT NULL REFERENCES orgs(id),
  user_id      UUID NOT NULL REFERENCES users(id),
  PRIMARY KEY (approval_id, user_id)
);
CREATE TABLE approval_limits (                    -- value limits per role and permission; amounts are Sebin's to set
  id              UUID PRIMARY KEY,
  org_id          UUID NOT NULL REFERENCES orgs(id),
  role_id         UUID NOT NULL REFERENCES roles(id),
  permission_key  TEXT NOT NULL REFERENCES permissions(key),
  max_amount      d_amount NOT NULL,
  currency        CHAR(3) NOT NULL,
  UNIQUE (org_id, role_id, permission_key)
);
ALTER TABLE approval_requests ADD COLUMN subject_amount d_amount;      -- what the limit is checked against
CREATE TABLE delegations (                        -- A lends a subset of keys on a scope to B, <= 30 days (hook; flow later)
  id              UUID PRIMARY KEY,
  org_id          UUID NOT NULL REFERENCES orgs(id),
  from_user_id    UUID NOT NULL REFERENCES users(id),
  to_user_id      UUID NOT NULL REFERENCES users(id),
  scope_kind      TEXT NOT NULL CHECK (scope_kind IN ('ORG','UNIT','PROJECT','PACKAGE','BILL')),
  scope_id        UUID NOT NULL,
  permission_keys TEXT[] NOT NULL,
  valid_until     TIMESTAMPTZ NOT NULL,
  reason          TEXT NOT NULL,
  revoked_at      TIMESTAMPTZ,
  CHECK (from_user_id <> to_user_id)
);
CREATE TABLE access_policies (                    -- context rules; only take rights away; deny wins
  id                        UUID PRIMARY KEY,
  org_id                    UUID NOT NULL REFERENCES orgs(id),
  name                      TEXT NOT NULL,
  applies_role_id           UUID REFERENCES roles(id),
  applies_audience          TEXT CHECK (applies_audience IN ('INTERNAL','EXTERNAL')),
  allowed_cidrs             CIDR[],               -- client IP only from our own proxy's hop
  require_registered_device BOOLEAN NOT NULL DEFAULT false,
  require_aal2              BOOLEAN NOT NULL DEFAULT false,
  allowed_days              SMALLINT[],
  allowed_from              TIME,                 -- in the org's time zone
  allowed_to                TIME,
  allow_offline             BOOLEAN NOT NULL DEFAULT true,
  effect                    TEXT NOT NULL CHECK (effect IN ('DENY_SIGNIN','DENY_ACCESS','READ_ONLY','STEP_UP')),
  enabled                   BOOLEAN NOT NULL DEFAULT true,
  created_by                UUID NOT NULL REFERENCES users(id),
  created_at                TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE authz_change_log (                   -- written only by trigger; the app copies rows into audit_events
  id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id         UUID NOT NULL REFERENCES orgs(id),
  at             TIMESTAMPTZ NOT NULL DEFAULT now(),
  actor_user_id  UUID,
  tbl            TEXT NOT NULL,
  op             TEXT NOT NULL,
  old_row        JSONB,
  new_row        JSONB
);
CREATE INDEX authz_change_log_at ON authz_change_log (org_id, at);
INSERT INTO permissions (key, module, description, tier, external_ok, field_class) VALUES
  ('ipc.prepare','post_contract','Prepare an interim payment certificate','HIGH',false,NULL),
  ('ipc.certify','post_contract','Certify an interim payment certificate','CRITICAL',false,NULL),
  ('library.rate.propose','library','Propose a rate for the company library','LOW',false,NULL),
  ('library.rate.approve','library','Approve a rate into the company library','HIGH',false,NULL),
  ('award.recommend','procurement','Recommend a subcontract award','HIGH',false,NULL),
  ('award.approve','procurement','Approve a subcontract award','CRITICAL',false,NULL),
  ('variation.raise','post_contract','Raise a variation','LOW',false,NULL),
  ('variation.approve','post_contract','Approve a variation','CRITICAL',false,NULL),
  ('quote.submit','procurement','Submit own quote (subcontractor portal)','LOW',true,NULL),
  ('cost.net.read','boq','See net cost build-up','HIGH',false,'NET_COST'),
  ('margin.read','boq','See markups and margin','HIGH',false,'MARGIN');
INSERT INTO sod_rules VALUES ('ipc.prepare','ipc.certify'), ('library.rate.propose','library.rate.approve'),
                             ('award.recommend','award.approve'), ('variation.raise','variation.approve');

CREATE FUNCTION current_member_org_id() RETURNS uuid LANGUAGE sql STABLE SET search_path = '' AS $$
  SELECT m.org_id FROM shasmi.org_memberships m
  WHERE m.org_id = shasmi.current_org_id() AND m.user_id = shasmi.current_user_id() AND m.status = 'ACTIVE' $$;

CREATE FUNCTION current_support_scope() RETURNS text LANGUAGE sql STABLE SET search_path = '' AS $$
  SELECT max(g.scope) FROM shasmi.support_access_grants g WHERE g.org_id = shasmi.current_org_id()
   AND g.support_user_id = shasmi.current_user_id() AND g.revoked_at IS NULL AND g.expires_at > now() $$;
CREATE FUNCTION current_member_or_support_org_id() RETURNS uuid LANGUAGE sql STABLE SET search_path = '' AS $$
  SELECT shasmi.current_org_id() WHERE shasmi.current_member_org_id() IS NOT NULL OR shasmi.current_support_scope() IS NOT NULL $$;
CREATE FUNCTION has_org_wide_access() RETURNS boolean LANGUAGE sql STABLE SET search_path = '' AS $$
  SELECT shasmi.current_support_scope() IS NOT NULL OR EXISTS (SELECT 1 FROM shasmi.role_assignments a
    WHERE a.org_id = shasmi.current_org_id() AND a.user_id = shasmi.current_user_id() AND a.scope_kind = 'ORG'
      AND a.revoked_at IS NULL AND a.valid_from <= now() AND (a.valid_until IS NULL OR a.valid_until > now())) $$;
CREATE FUNCTION visible_project_ids() RETURNS uuid[] LANGUAGE sql STABLE SET search_path = '' AS $$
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
       AND a.revoked_at IS NULL AND a.valid_from <= now() AND (a.valid_until IS NULL OR a.valid_until > now())) v $$;
CREATE FUNCTION user_has_permission(p_user uuid, p_perm text, p_project uuid) RETURNS boolean LANGUAGE sql STABLE SET search_path = '' AS $$
  SELECT EXISTS (SELECT 1 FROM shasmi.role_assignments a JOIN shasmi.role_permissions rp ON rp.role_id = a.role_id
    WHERE a.org_id = shasmi.current_org_id() AND a.user_id = p_user AND rp.permission_key = p_perm
      AND a.revoked_at IS NULL AND a.valid_from <= now() AND (a.valid_until IS NULL OR a.valid_until > now())
      AND (a.scope_kind = 'ORG'
           OR (a.scope_kind = 'PROJECT' AND a.scope_id = p_project)
           OR (a.scope_kind IN ('PACKAGE','BILL') AND a.scope_project_id = p_project)
           OR (a.scope_kind = 'UNIT' AND EXISTS (SELECT 1 FROM shasmi.unit_projects up JOIN shasmi.org_units pu ON pu.id = up.unit_id
                 JOIN shasmi.org_units au ON au.id = a.scope_id WHERE up.member_project = p_project
                 AND pu.path OPERATOR(extensions.<@) au.path)))) $$;

-- =========================================================================
-- 10. Hardening (v0.4): org_id everywhere, versions, composite FKs, RESTRICT on history,
--     FK indexes, RLS + FORCE with initplan-friendly policies TO shasmi_app, grants
-- =========================================================================
DO $$
DECLARE
  t TEXT; c RECORD; cols TEXT; refcols TEXT; act TEXT; i INT;
  global_tables  TEXT[] := ARRAY['orgs','users','permissions','tenant_routes','user_identities','sod_rules'];
  history_tables TEXT[] := ARRAY['ledger_events','ipc_periods','variations','variation_items','awards','change_events',
                                 'snapshots','boq_revisions','boq_revision_deltas','approval_requests','audit_events',
                                 'quotes','quote_lines'];
  roots TEXT[] := ARRAY['projects','project_resources','complex_resource_lines','boq_nodes','boq_worksheet_lines',
                        'markup_rules','packages','quotes','quote_lines','awards','variations','ipc_periods','approval_requests'];
BEGIN
  -- 1. org_id on every org table
  FOR t IN SELECT tablename FROM pg_tables WHERE schemaname='shasmi' LOOP
    CONTINUE WHEN t = ANY(global_tables);
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='shasmi' AND table_name=t AND column_name='org_id') THEN
      EXECUTE format('ALTER TABLE shasmi.%I ADD COLUMN org_id UUID NOT NULL REFERENCES shasmi.orgs(id)', t);
    END IF;
  END LOOP;
  -- 2. version + tombstone on editable roots
  FOREACH t IN ARRAY roots LOOP
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='shasmi' AND table_name=t AND column_name='version') THEN
      EXECUTE format('ALTER TABLE shasmi.%I ADD COLUMN version BIGINT NOT NULL DEFAULT 1', t);
    END IF;
    EXECUTE format('ALTER TABLE shasmi.%I ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ', t);
  END LOOP;
  -- 2b. tombstones on every table that leaves a device (sync SG1); append-only and cloud-only tables excluded
  FOR t IN SELECT tablename FROM pg_tables WHERE schemaname='shasmi' LOOP
    CONTINUE WHEN t = ANY(ARRAY['orgs','users','permissions','tenant_routes','idempotency_keys','support_access_grants',
      'identity_providers','org_memberships','roles','role_permissions','package_access','org_settings','audit_events',
      'change_events','sync_receipts','sync_quarantine','devices','checkouts',
      'ledger_events','rate_history','boq_revision_deltas','snapshots']);
    EXECUTE format('ALTER TABLE shasmi.%I ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ', t);
  END LOOP;
  -- 3. composite FKs between org tables: (org_id, x) -> parent (org_id, id); history never cascades
  FOR c IN
    SELECT con.conname, con.conrelid::regclass::text AS child, con.confrelid::regclass::text AS parent,
           con.conrelid AS crel, con.confrelid AS prel, con.conkey, con.confkey, con.confdeltype
    FROM pg_constraint con
    JOIN pg_attribute ca ON ca.attrelid=con.conrelid  AND ca.attname='org_id'
    JOIN pg_attribute pa ON pa.attrelid=con.confrelid AND pa.attname='org_id'
    WHERE con.contype='f' AND con.connamespace='shasmi'::regnamespace AND NOT (ca.attnum = ANY(con.conkey))
  LOOP
    SELECT string_agg(quote_ident(attname), ', ' ORDER BY k.ord) INTO cols
      FROM unnest(c.conkey) WITH ORDINALITY k(n, ord) JOIN pg_attribute a ON a.attrelid=c.crel AND a.attnum=k.n;
    SELECT string_agg(quote_ident(attname), ', ' ORDER BY k.ord) INTO refcols
      FROM unnest(c.confkey) WITH ORDINALITY k(n, ord) JOIN pg_attribute a ON a.attrelid=c.prel AND a.attnum=k.n;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint u WHERE u.conrelid=c.prel AND u.contype IN ('u','p')
                   AND pg_get_constraintdef(u.oid) = format('UNIQUE (org_id, %s)', refcols)) THEN
      EXECUTE format('ALTER TABLE %s ADD CONSTRAINT %I UNIQUE (org_id, %s)', c.parent,
                     replace(c.parent,'shasmi.','') || '_org_' || replace(refcols,', ','_') || '_key', refcols);
    END IF;
    act := CASE
      WHEN replace(c.child,'shasmi.','') = ANY(history_tables) THEN 'RESTRICT'
      WHEN c.confdeltype='c' THEN 'CASCADE'
      WHEN c.confdeltype='n' THEN format('SET NULL (%s)', cols)
      WHEN c.confdeltype='r' THEN 'RESTRICT'
      ELSE 'NO ACTION' END;
    EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I', c.child, c.conname);
    EXECUTE format('ALTER TABLE %s ADD CONSTRAINT %I FOREIGN KEY (org_id, %s) REFERENCES %s (org_id, %s) ON DELETE %s',
                   c.child, c.conname, cols, c.parent, refcols, act);
  END LOOP;
  -- 4. index every FK (covering, same column order) and an org_id-led index on every org table
  FOR c IN
    SELECT con.conrelid::regclass::text AS child, con.conrelid AS crel, con.conkey, con.conname
    FROM pg_constraint con
    WHERE con.contype='f' AND con.connamespace='shasmi'::regnamespace
      AND NOT EXISTS (SELECT 1 FROM pg_index ix WHERE ix.indrelid=con.conrelid
        AND (ix.indkey::int2[])[0:array_length(con.conkey,1)-1] @> con.conkey
        AND (ix.indkey::int2[])[0:array_length(con.conkey,1)-1] <@ con.conkey)
  LOOP
    SELECT string_agg(quote_ident(attname), ', ' ORDER BY k.ord) INTO cols
      FROM unnest(c.conkey) WITH ORDINALITY k(n, ord) JOIN pg_attribute a ON a.attrelid=c.crel AND a.attnum=k.n;
    EXECUTE format('CREATE INDEX %I ON %s (%s)', left(c.conname,55) || '_idx', c.child, cols);
  END LOOP;
  FOR t IN SELECT tablename FROM pg_tables WHERE schemaname='shasmi' LOOP
    CONTINUE WHEN t = ANY(global_tables);
    IF NOT EXISTS (SELECT 1 FROM pg_index ix JOIN pg_attribute a ON a.attrelid=ix.indrelid AND a.attname='org_id'
                   WHERE ix.indrelid=('shasmi.'||t)::regclass AND ix.indkey[0]=a.attnum) THEN
      EXECUTE format('CREATE INDEX %I ON shasmi.%I (org_id)', t || '_org_idx', t);
    END IF;
  END LOOP;
  -- 5. RLS: ENABLE + FORCE everywhere except the control plane; one policy per org table, TO shasmi_app
  FOR t IN SELECT tablename FROM pg_tables WHERE schemaname='shasmi' LOOP
    CONTINUE WHEN t IN ('permissions','tenant_routes');
    EXECUTE format('ALTER TABLE shasmi.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE shasmi.%I FORCE ROW LEVEL SECURITY', t);
    CONTINUE WHEN t = ANY(global_tables);
    IF t = 'authz_change_log' THEN         -- members read their org's log; only the trigger function (as shasmi_provisioner) writes
      EXECUTE 'CREATE POLICY org_isolation ON shasmi.authz_change_log AS PERMISSIVE FOR SELECT TO shasmi_app USING (org_id = (SELECT shasmi.current_org_id()))';
      EXECUTE 'CREATE POLICY member_only ON shasmi.authz_change_log AS RESTRICTIVE FOR SELECT TO shasmi_app USING (org_id = (SELECT shasmi.current_member_or_support_org_id()))';
      EXECUTE 'CREATE POLICY log_insert ON shasmi.authz_change_log AS PERMISSIVE FOR INSERT TO shasmi_app WITH CHECK (current_user = ''shasmi_provisioner'')';
      CONTINUE;
    END IF;
    EXECUTE format('CREATE POLICY org_isolation ON shasmi.%I AS PERMISSIVE FOR ALL TO shasmi_app '
                   'USING (org_id = (SELECT shasmi.current_org_id())) WITH CHECK (org_id = (SELECT shasmi.current_org_id()))', t);
    CONTINUE WHEN t = 'org_memberships';   -- the membership check reads this table, so it can't guard itself
    IF t = 'support_access_grants' THEN    -- the support check reads this table: members, or the support user for their own grant
      EXECUTE 'CREATE POLICY member_only ON shasmi.support_access_grants AS RESTRICTIVE FOR ALL TO shasmi_app '
              'USING (org_id = (SELECT shasmi.current_member_org_id()) OR support_user_id = (SELECT shasmi.current_user_id())) '
              'WITH CHECK (org_id = (SELECT shasmi.current_member_org_id()))';
      CONTINUE;
    END IF;
    EXECUTE format('CREATE POLICY member_only ON shasmi.%I AS RESTRICTIVE FOR ALL TO shasmi_app '
                   'USING (org_id = (SELECT shasmi.current_member_or_support_org_id())) '
                   'WITH CHECK (org_id = (SELECT shasmi.current_member_or_support_org_id()))', t);
  END LOOP;
END $$;

-- orgs: own org only. users: self (by id or by verified sub) or someone who shares the current org.
CREATE POLICY org_self ON orgs AS PERMISSIVE FOR SELECT TO shasmi_app USING (id = (SELECT current_org_id()));
CREATE POLICY user_visible ON users AS PERMISSIVE FOR SELECT TO shasmi_app USING (
  id = (SELECT current_user_id())
  OR EXISTS (SELECT 1 FROM user_identities ui WHERE ui.user_id = users.id AND ui.idp_subject = (SELECT current_sub()))
  OR EXISTS (SELECT 1 FROM org_memberships m WHERE m.user_id = users.id));   -- memberships are already org-filtered by RLS
-- Sign-up writes go through two functions in shasmi_priv (owned by shasmi_provisioner, search_path fixed).
-- shasmi_provisioner is a member of shasmi_app, so these policies (TO shasmi_app) cover it; only it holds INSERT on orgs/users.
CREATE POLICY provision_org  ON orgs  AS PERMISSIVE FOR INSERT TO shasmi_app WITH CHECK (true);
CREATE POLICY provision_user ON users AS PERMISSIVE FOR INSERT TO shasmi_app WITH CHECK (email = (SELECT current_email()));
CREATE POLICY identity_self ON user_identities AS PERMISSIVE FOR ALL TO shasmi_app
  USING (idp_subject = (SELECT current_sub()) OR user_id = (SELECT current_user_id()))
  WITH CHECK (idp_subject = (SELECT current_sub()));


-- ---- RBAC policies (v0.6) ------------------------------------------------------------------------
CREATE POLICY sod_read ON sod_rules AS PERMISSIVE FOR SELECT TO shasmi_app USING (true);
CREATE POLICY org_epoch ON orgs AS PERMISSIVE FOR UPDATE TO shasmi_app USING (id = (SELECT current_org_id()));  -- only the log trigger holds UPDATE
-- project visibility: org-wide grant or support short-circuits; otherwise the project must be in a live grant's scope
DO $$ DECLARE t text; BEGIN
  FOR t IN SELECT table_name FROM information_schema.columns WHERE table_schema='shasmi' AND column_name='project_id' LOOP
    EXECUTE format('CREATE POLICY project_member ON shasmi.%I AS RESTRICTIVE FOR ALL TO shasmi_app '
      'USING (project_id IS NULL OR (SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id]) '
      'WITH CHECK (project_id IS NULL OR (SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[project_id])', t);
  END LOOP;
  EXECUTE 'CREATE POLICY project_member ON shasmi.projects AS RESTRICTIVE FOR ALL TO shasmi_app '
          'USING ((SELECT shasmi.has_org_wide_access()) OR (SELECT shasmi.visible_project_ids()) @> ARRAY[id]) WITH CHECK (true)';
  -- support READ grants can't write anything
  FOR t IN SELECT c.relname FROM pg_class c JOIN pg_policy p ON p.polrelid = c.oid WHERE p.polname = 'member_only' LOOP
    EXECUTE format('CREATE POLICY support_read_only_u ON shasmi.%I AS RESTRICTIVE FOR UPDATE TO shasmi_app USING (coalesce((SELECT shasmi.current_support_scope()), ''RW'') <> ''READ'')', t);
    EXECUTE format('CREATE POLICY support_read_only_i ON shasmi.%I AS RESTRICTIVE FOR INSERT TO shasmi_app WITH CHECK (coalesce((SELECT shasmi.current_support_scope()), ''RW'') <> ''READ'')', t);
    EXECUTE format('CREATE POLICY support_read_only_d ON shasmi.%I AS RESTRICTIVE FOR DELETE TO shasmi_app USING (coalesce((SELECT shasmi.current_support_scope()), ''RW'') <> ''READ'')', t);
  END LOOP;
END $$;

-- ---- RBAC guards (invoker triggers: no code path can skip them) ------------------------------------
CREATE FUNCTION guard_role_permission() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM shasmi.sod_rules s JOIN shasmi.role_permissions rp ON rp.role_id = NEW.role_id
             WHERE (s.perm_a = NEW.permission_key AND rp.permission_key = s.perm_b)
                OR (s.perm_b = NEW.permission_key AND rp.permission_key = s.perm_a)) THEN
    RAISE EXCEPTION 'SoD: % conflicts with a permission already in this role', NEW.permission_key USING ERRCODE = '42501'; END IF;
  IF (SELECT audience FROM shasmi.roles WHERE id = NEW.role_id) = 'EXTERNAL'
     AND NOT (SELECT external_ok FROM shasmi.permissions WHERE key = NEW.permission_key) THEN
    RAISE EXCEPTION 'external role can''t hold %', NEW.permission_key USING ERRCODE = '42501'; END IF;
  IF (SELECT is_system FROM shasmi.roles WHERE id = NEW.role_id) AND current_user <> 'shasmi_provisioner' THEN
    RAISE EXCEPTION 'built-in roles are read-only; clone it' USING ERRCODE = '42501'; END IF;
  RETURN NEW; END $$;
CREATE TRIGGER role_permission_guard BEFORE INSERT OR UPDATE ON role_permissions FOR EACH ROW EXECUTE FUNCTION guard_role_permission();

CREATE FUNCTION guard_role_assignment() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
  IF NEW.user_id = shasmi.current_user_id() AND TG_OP = 'INSERT' THEN
    RAISE EXCEPTION 'no self-grants' USING ERRCODE = '42501'; END IF;
  IF (SELECT audience FROM shasmi.roles WHERE id = NEW.role_id) = 'EXTERNAL'
     AND (NEW.valid_until IS NULL OR NEW.valid_until > NEW.valid_from + interval '90 days') THEN
    RAISE EXCEPTION 'external grants need an expiry within 90 days' USING ERRCODE = '42501'; END IF;
  NEW.scope_project_id := CASE NEW.scope_kind
    WHEN 'PROJECT' THEN NEW.scope_id
    WHEN 'PACKAGE' THEN (SELECT k.project_id FROM shasmi.packages k WHERE k.id = NEW.scope_id)
    WHEN 'BILL'    THEN (SELECT n.project_id FROM shasmi.boq_nodes n WHERE n.id = NEW.scope_id)
    ELSE NULL END;
  RETURN NEW; END $$;
CREATE TRIGGER role_assignment_guard BEFORE INSERT OR UPDATE ON role_assignments FOR EACH ROW EXECUTE FUNCTION guard_role_assignment();

CREATE FUNCTION guard_approval() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE lim numeric;
BEGIN
  IF NEW.decided_by IS NULL OR NEW.state NOT IN ('APPROVED','REJECTED') THEN RETURN NEW; END IF;
  IF NOT shasmi.user_has_permission(NEW.decided_by, NEW.required_permission, NEW.project_id) THEN
    RAISE EXCEPTION 'decider lacks %', NEW.required_permission USING ERRCODE = '42501'; END IF;
  IF NEW.self_approved AND (SELECT sod_mode FROM shasmi.org_settings WHERE org_id = NEW.org_id) = 'STRICT' THEN
    RAISE EXCEPTION 'self-approval is off in this org' USING ERRCODE = '42501'; END IF;
  IF NOT NEW.self_approved AND EXISTS (SELECT 1 FROM shasmi.approval_contributors c
                                       WHERE c.approval_id = NEW.id AND c.user_id = NEW.decided_by) THEN
    RAISE EXCEPTION 'four eyes: the decider changed this subject' USING ERRCODE = '42501'; END IF;
  IF NEW.state = 'APPROVED' AND NEW.subject_amount IS NOT NULL THEN
    SELECT max(l.max_amount) INTO lim FROM shasmi.approval_limits l
      JOIN shasmi.role_assignments a ON a.role_id = l.role_id AND a.org_id = l.org_id
     WHERE l.org_id = NEW.org_id AND l.permission_key = NEW.required_permission AND a.user_id = NEW.decided_by
       AND a.revoked_at IS NULL AND (a.valid_until IS NULL OR a.valid_until > now());
    IF lim IS NOT NULL AND NEW.subject_amount > lim THEN
      RAISE EXCEPTION 'above the decider''s approval limit' USING ERRCODE = '42501'; END IF;
  END IF;
  RETURN NEW; END $$;
CREATE TRIGGER approval_guard BEFORE INSERT OR UPDATE ON approval_requests FOR EACH ROW EXECUTE FUNCTION guard_approval();

CREATE FUNCTION keep_unit_projects() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
  INSERT INTO shasmi.unit_projects (org_id, member_project, unit_id) VALUES (NEW.org_id, NEW.id, NEW.unit_id)
  ON CONFLICT (org_id, member_project) DO UPDATE SET unit_id = EXCLUDED.unit_id;
  RETURN NEW; END $$;
CREATE TRIGGER unit_projects_keep AFTER INSERT OR UPDATE OF unit_id ON projects FOR EACH ROW EXECUTE FUNCTION keep_unit_projects();

-- ---- Grants -----------------------------------------------------------------------------------
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA shasmi TO shasmi_app;
REVOKE INSERT, UPDATE, DELETE ON orgs, users, permissions, user_identities FROM shasmi_app;   -- global tables: read only
REVOKE INSERT, UPDATE, DELETE ON org_memberships FROM shasmi_app;              -- only through shasmi_priv.add/change_membership
REVOKE INSERT, UPDATE, DELETE ON sod_rules, authz_change_log FROM shasmi_app;  -- platform seed; trigger-written log
-- No hard deletes by the app on anything that syncs or holds history: tombstone (deleted_at) instead; shasmi_purger
-- hard-deletes after every device has acked past the row.
DO $$ DECLARE t TEXT; BEGIN
  FOR t IN SELECT tablename FROM pg_tables WHERE schemaname='shasmi' LOOP
    CONTINUE WHEN t = ANY(ARRAY['idempotency_keys','support_access_grants','package_access','role_permissions','roles',
                                'identity_providers','org_settings','checkouts']);
    EXECUTE format('REVOKE DELETE ON shasmi.%I FROM shasmi_app', t);
    EXECUTE format('GRANT DELETE ON shasmi.%I TO shasmi_purger', t);
  END LOOP;
END $$;
REVOKE DELETE ON audit_events, ledger_events, ipc_periods, change_events FROM shasmi_purger;   -- never purged
GRANT UPDATE (ip) ON audit_events TO shasmi_purger;                                         -- only to null the ip
REVOKE ALL ON tenant_routes FROM shasmi_app;                                   -- control plane: platform role only
REVOKE UPDATE, DELETE ON audit_events FROM shasmi_app;                         -- append-only
REVOKE DELETE ON projects, ledger_events, ipc_periods, variations, variation_items, awards, change_events,
                 snapshots, boq_revisions, boq_revision_deltas, approval_requests, quotes, quote_lines FROM shasmi_app;  -- archive instead
GRANT INSERT ON orgs, users, user_identities, org_memberships TO shasmi_provisioner;
GRANT UPDATE ON org_memberships TO shasmi_provisioner;
GRANT INSERT ON authz_change_log TO shasmi_provisioner;
GRANT UPDATE (authz_epoch) ON orgs TO shasmi_provisioner;
ALTER DEFAULT PRIVILEGES FOR ROLE shasmi_owner IN SCHEMA shasmi GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO shasmi_app;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA shasmi TO shasmi_app;
GRANT EXECUTE ON FUNCTION current_org_id(), current_user_id(), current_sub(), current_email(), current_member_org_id(),
  current_support_scope(), current_member_or_support_org_id(), has_org_wide_access(), visible_project_ids(),
  user_has_permission(uuid, text, uuid) TO shasmi_app, shasmi_provisioner;
-- server-side sessions (sign-out and member removal take effect on the next request)
CREATE TABLE shasmi_priv.auth_sessions (
  id                  UUID PRIMARY KEY,
  user_id             UUID NOT NULL REFERENCES shasmi.users(id),
  idp_session_id      TEXT NOT NULL,              -- Supabase session_id claim
  aal                 TEXT NOT NULL CHECK (aal IN ('aal1','aal2')),
  device_id           UUID REFERENCES shasmi.devices(id),
  created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_seen_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  idle_expires_at     TIMESTAMPTZ NOT NULL,
  absolute_expires_at TIMESTAMPTZ NOT NULL,
  revoked_at          TIMESTAMPTZ
);
CREATE INDEX auth_sessions_user ON shasmi_priv.auth_sessions (user_id) WHERE revoked_at IS NULL;
CREATE INDEX auth_sessions_device ON shasmi_priv.auth_sessions (device_id);
GRANT SELECT, INSERT, UPDATE ON shasmi_priv.auth_sessions TO shasmi_app;
RESET ROLE;

-- ---- Sign-up functions (owned by shasmi_provisioner: no BYPASSRLS, fixed search_path) ---------
SET ROLE shasmi_provisioner;
CREATE FUNCTION shasmi_priv.provision_user(p_id uuid, p_name text) RETURNS void   -- email comes from the token claim
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
  IF shasmi.current_sub() IS NULL OR shasmi.current_email() IS NULL THEN RAISE EXCEPTION 'no verified identity'; END IF;
  IF EXISTS (SELECT 1 FROM shasmi.user_identities WHERE idp_subject = shasmi.current_sub()) THEN RETURN; END IF;
  INSERT INTO shasmi.users (id, email, name) VALUES (p_id, shasmi.current_email(), p_name);
  INSERT INTO shasmi.user_identities (idp_subject, user_id, provider, linked_at)
  VALUES (shasmi.current_sub(), p_id, 'supabase', now());
END $$;   -- linking a second sign-in to an existing user happens only after the user proves both (S2 flow)
CREATE FUNCTION shasmi_priv.add_membership(p_org uuid, p_user uuid, p_role text) RETURNS void
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE caller text := (SELECT m.org_role FROM shasmi.org_memberships m
                        WHERE m.org_id = p_org AND m.user_id = shasmi.current_user_id() AND m.status = 'ACTIVE');
        bootstrap boolean := p_user = shasmi.current_user_id() AND p_role = 'OWNER'
                        AND NOT EXISTS (SELECT 1 FROM shasmi.org_memberships m WHERE m.org_id = p_org)
                        AND EXISTS (SELECT 1 FROM shasmi.orgs o WHERE o.id = p_org AND o.created_by = p_user);
BEGIN
  IF bootstrap THEN NULL;                                                   -- the creator becomes the first Owner
  ELSIF p_user = shasmi.current_user_id() THEN RAISE EXCEPTION 'no self-grants';
  ELSIF p_role = 'OWNER' AND caller IS DISTINCT FROM 'OWNER' THEN RAISE EXCEPTION 'only an Owner can make an Owner';
  ELSIF caller IS NULL OR caller NOT IN ('OWNER','ADMIN') THEN RAISE EXCEPTION 'not allowed';
  END IF;
  INSERT INTO shasmi.org_memberships (org_id, user_id, org_role, status, invited_by, joined_at)
  VALUES (p_org, p_user, p_role, 'ACTIVE', shasmi.current_user_id(), now());
END $$;
CREATE FUNCTION shasmi_priv.change_membership(p_org uuid, p_user uuid, p_role text, p_status text) RETURNS void
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE caller text := (SELECT m.org_role FROM shasmi.org_memberships m
                        WHERE m.org_id = p_org AND m.user_id = shasmi.current_user_id() AND m.status = 'ACTIVE');
        target text := (SELECT m.org_role FROM shasmi.org_memberships m WHERE m.org_id = p_org AND m.user_id = p_user);
BEGIN
  IF p_user = shasmi.current_user_id() THEN RAISE EXCEPTION 'no self-changes'; END IF;
  IF (target = 'OWNER' OR p_role = 'OWNER') AND caller IS DISTINCT FROM 'OWNER' THEN RAISE EXCEPTION 'only an Owner changes an Owner'; END IF;
  IF caller IS NULL OR caller NOT IN ('OWNER','ADMIN') THEN RAISE EXCEPTION 'not allowed'; END IF;
  UPDATE shasmi.org_memberships SET org_role = p_role, status = p_status WHERE org_id = p_org AND user_id = p_user;
  IF NOT EXISTS (SELECT 1 FROM shasmi.org_memberships WHERE org_id = p_org AND org_role = 'OWNER' AND status = 'ACTIVE') THEN
    RAISE EXCEPTION 'an org keeps at least one active Owner'; END IF;
END $$;
CREATE FUNCTION shasmi_priv.log_authz_change() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE o uuid := CASE WHEN TG_OP = 'DELETE' THEN OLD.org_id ELSE NEW.org_id END;
BEGIN
  INSERT INTO shasmi.authz_change_log (org_id, actor_user_id, tbl, op, old_row, new_row)
  VALUES (o, shasmi.current_user_id(), TG_TABLE_NAME, TG_OP,
          CASE WHEN TG_OP <> 'INSERT' THEN to_jsonb(OLD) END, CASE WHEN TG_OP <> 'DELETE' THEN to_jsonb(NEW) END);
  UPDATE shasmi.orgs SET authz_epoch = authz_epoch + 1 WHERE id = o;
  RETURN coalesce(NEW, OLD); END $$;
CREATE FUNCTION shasmi_priv.create_org(p_id uuid, p_name text, p_currency text) RETURNS uuid
  LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $$
  INSERT INTO shasmi.orgs (id, name, currency, created_by) VALUES (p_id, p_name, p_currency, shasmi.current_user_id());
  SELECT p_id $$;
REVOKE ALL ON FUNCTION shasmi_priv.provision_user(uuid, text), shasmi_priv.create_org(uuid, text, text),
                       shasmi_priv.add_membership(uuid, uuid, text), shasmi_priv.change_membership(uuid, uuid, text, text),
                       shasmi_priv.log_authz_change() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION shasmi_priv.provision_user(uuid, text), shasmi_priv.create_org(uuid, text, text),
                          shasmi_priv.add_membership(uuid, uuid, text), shasmi_priv.change_membership(uuid, uuid, text, text),
                          shasmi_priv.log_authz_change() TO shasmi_app;
GRANT EXECUTE ON FUNCTION shasmi_priv.log_authz_change() TO shasmi_owner;   -- the table owner attaches it as a trigger
RESET ROLE;
-- authz change log triggers (table owner creates them)
SET ROLE shasmi_owner;
DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['roles','role_permissions','role_assignments','org_memberships','support_access_grants',
                           'access_policies','package_access','delegations','approval_limits'] LOOP
    EXECUTE format('CREATE TRIGGER authz_change AFTER INSERT OR UPDATE OR DELETE ON shasmi.%I FOR EACH ROW EXECUTE FUNCTION shasmi_priv.log_authz_change()', t);
  END LOOP; END $$;
RESET ROLE;
-- After create_org the app sets app.org_id to the new org and inserts org_settings, seeded roles and the owner membership
-- under normal RLS. Invite responses never reveal whether an email already exists.
