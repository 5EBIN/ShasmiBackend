# CLOUD profile: settings and the local Supabase stack

The CLOUD profile runs on real services; fakes are for tests only (`shasmi.profiles.cloud`). Everything
is read from the environment at start-up and checked by `shasmi.profiles.settings` (twelve-factor
config, https://12factor.net/config). No hosted Supabase project is needed until the first deploy:
development and tests run on the local stack from `supabase/config.jsonc`.

| Port | CLOUD adapter | Supabase now | AWS later (same code) |
|---|---|---|---|
| Database | DSN only (`platform/db/engine.py`) | Supavisor, `SHASMI_DB_POOLER=transaction` on 6543 | RDS, `direct` |
| Identity | `SupabaseJwtVerifier` (JWKS, ES256/RS256) | `<url>/auth/v1/.well-known/jwks.json` | Supabase Auth stays |
| Storage | `S3Storage` (S3 API, keys under `org/{id}/`) | Storage's S3 endpoint | S3, task role, no keys |
| Email | `SmtpNotify` | any SMTP relay | SES SMTP interface |
| Secrets | `EnvSecrets` (`NAME` or `NAME_FILE`) | Docker/K8s secret files | ECS task `secrets` from Secrets Manager |
| Jobs | `jobs` table, `shasmi worker` | same | same (ECS service) |
| Events | outbox table, `shasmi relay` (one per database) | same | same (ECS service, one task) |
| Off for now | LLM, embeddings, rerank, SSO, billing limits | | |

## Variables

Required: `SHASMI_DB_DSN` (app login, a member of `shasmi_app`, no password in the DSN),
`SHASMI_SUPABASE_URL`, `SHASMI_STORAGE_BUCKET`, `SHASMI_SMTP_HOST`, `SHASMI_SMTP_FROM`,
`SHASMI_SESSION_SECRET` (secret, at least 32 bytes). Worker: `SHASMI_WORKER_DB_DSN` (a member of
`shasmi_worker`). Optional: `SHASMI_DB_POOLER`, `SHASMI_DB_POOL_SIZE`, `SHASMI_STORAGE_ENDPOINT`,
`SHASMI_STORAGE_REGION` (default me-central-1), `SHASMI_STORAGE_ACCESS_KEY_ID`, `SHASMI_SMTP_PORT`,
`SHASMI_SMTP_TLS` (`ssl`, `starttls`, `none` on loopback only), `SHASMI_SMTP_USER`,
`SHASMI_TRUSTED_PROXIES`, `SHASMI_FLAGS`, `SHASMI_APP_URL` (the web app, for links in email notices). Secrets (each also as `NAME_FILE`): `SHASMI_SESSION_SECRET`,
`SHASMI_DB_PASSWORD`, `SHASMI_WORKER_DB_PASSWORD`, `SHASMI_STORAGE_SECRET_ACCESS_KEY`,
`SHASMI_SMTP_PASSWORD`. Plain http and SMTP without TLS are refused except on a loopback host.

## Local stack

1. Install the Supabase CLI and Docker. Once per clone: `cd supabase && supabase gen signing-key
   --algorithm ES256` (writes the gitignored `supabase/signing_keys.json`, so Auth signs with ES256
   and publishes a JWKS, as hosted projects do).
2. `SHASMI_TURNSTILE_SECRET=1x0000000000000000000000000000000AA supabase start -x vector,logflare,imgproxy,postgres-meta,supavisor,realtime,studio,edge-runtime`
   (database, Auth, Storage with the private `shasmi` bucket, Mailpit on 54324, SMTP on 54325). Auth asks
   for a Cloudflare Turnstile token on sign-up and password sign-in (Sprint 3 T7); the secret above is
   Cloudflare's always-pass test secret, and the web app uses the matching test site key
   (`turnstileSiteKey` in config.json). Where the machine can't reach Cloudflare, add
   `SUPABASE_AUTH_CAPTCHA_ENABLED=false` (Supabase CLI config override). A hosted project sets its real
   Turnstile secret in the dashboard (Authentication > Attack Protection) and keeps Supabase's rate limits.
   Mail from `shasmi relay` (approval requests and decisions, IPC certified) lands in Mailpit too.
3. Migrate a database on it. Supabase's `postgres` login has CREATEROLE but is not a superuser, so on
   Postgres 16+ it needs `createrole_self_grant` to use the roles migration 0001 creates:
   `PGOPTIONS="-c createrole_self_grant=set,inherit" SHASMI_MIGRATE_DSN=... alembic upgrade head`.
4. Create login roles in `shasmi_app` and `shasmi_worker`, export the variables above with the values
   `supabase status -o env` prints (API_URL, STORAGE_S3_URL, S3_PROTOCOL_*), then
   `shasmi serve --profile cloud` (`/health` says `"adapters": "real"`) and `shasmi worker`.

Tests: `tests/integration/test_local_supabase.py` (JWKS, storage, mail) and `test_cloud_jobs.py` (an
export through the worker into Storage) skip unless the stack is running. The whole integration suite
also runs on the stack's Postgres 17: `PGOPTIONS="-c createrole_self_grant=set,inherit"
SHASMI_TEST_DSN=postgres:postgres@127.0.0.1:54322/postgres`.

## Outbox relay

Commands write events to `shasmi.outbox` in their own transaction; `shasmi relay` is the polling
publisher (https://microservices.io/patterns/data/polling-publisher.html). It takes one event at a time,
oldest first, through `shasmi_priv.outbox_take` (migration 0021: owned by the NOLOGIN role shasmi_relay,
EXECUTE for shasmi_worker only), hands it to its topic's handler in `modules/event_registry.py`, and
commits the "published" mark only after the handler returns. A failing handler rolls the mark back and
the relay retries with backoff, so later events wait and order holds. Delivery is at least once: handlers
dedupe on the event id. Topics with no handler are never taken and stay queued. No handlers are
registered yet; which events send email is still to be decided.

## End-to-end stack (Sprint 2 S8)

`tools/e2e_stack.py` runs the stack the frontend's browser suite (`shasmi` repo, `apps/e2e`) talks to: the
local Supabase stack, a fresh `shasmi_e2e` database migrated to head, and `shasmi serve --profile cloud`,
`shasmi worker` and `shasmi relay` on it (logs in `.e2e/`). Passwords are random per run; keys come from
`supabase status`. `up` prints the variables the suite reads, `seed-perf` adds a member and a priced
10,000-line BOQ for the grid budgets, `restore-drill` backs up the suite's database with `ops/db/dbops.py`,
restores it into a fresh PG17 + pgvector container, runs dbops' checks plus project totals and the audit
chain, and (`--log`) appends the row to `docs/runbooks/drill-log.md`; `down` stops the processes. From the
frontend repo: `pnpm e2e` (flows) or `pnpm e2e:all` (flows, grid budgets, restore drill).
