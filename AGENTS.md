# AGENTS.md — Shasmi

Shasmi is a local-first construction estimating app (BOQ, rate analysis, resource library).
TypeScript monorepo: apps/web (React+Vite), apps/desktop (Electron), apps/api (Hono),
apps/ml (FastAPI, later), packages/{engine,contracts,db,print,io}. Postgres 17 / PGlite.

## Hard invariants (CI enforces; never work around them)
1. Money, quantities, rates, percentages: decimal.js in TS, Decimal in Python, NUMERIC in SQL.
   Never `number` arithmetic or float/double for these. Use `D()` from packages/engine.
2. Formulas are parsed by packages/engine/parser into an AST. Never eval/new Function.
   Units are checked; circular complex resources are rejected on save.
3. LLMs (apps/ml) may parse text, extract attributes, classify changes, explain matches.
   They never compute rates, totals, divisor conversions or rollups.
4. Every write is a command (packages/contracts/commands). The API applies it with the
   engine and writes inputs, changed outputs and one change_events row in ONE transaction.
   Return only changed rows. No direct UPDATEs from routes.
5. Derived columns (net_unit_rate, gross_total, coefficient, line_amount, ...) are written
   only by the engine. Rounding comes from the project's rounding policy, nowhere else.
6. Normal print, advanced print, resource summary and xlsx export reconcile to the last
   decimal. Normal print never shows worksheet lines.
7. change_events and ledger_events are append-only. Migrations are append-only.
8. Electron-ready at every commit: UI is a static build (base './', hash routes), the API
   base URL and token come from runtime config, files/print/dialogs go through
   apps/web/src/platform (never window.print, fs or ipcRenderer in components), the back end
   starts headless with --port 0 --data-dir --token and serves GET /health. The packaged
   Electron smoke test must pass before merge.

## Before you write a function or component
- Read docs/registry/CODE_REGISTRY.md or run `pnpm registry:find "<words>"`.
- Reuse or extend what exists. If you add a near-duplicate, the check will fail and name
  the existing symbol; reuse it or add `// registry-allow-duplicate: <reason>`.
- Every exported symbol has a one-line doc comment (lint rule).

## Commands
- Install: `pnpm i`
- One package, watch: `pnpm --filter @shasmi/engine test --watch`
- One file: `pnpm vitest run packages/engine/src/parser.test.ts`
- Property tests with a fixed seed: `pnpm test:prop --seed 42`
- Integration on PGlite (no Docker): `pnpm test:int:pglite`
- Integration on real Postgres (needs Docker): `pnpm test:int:pg`
- Registry: `pnpm registry` (write) / `pnpm registry --check` (CI)
- Everything before you say done: `pnpm check`
  (tsc --strict, eslint, unit, property, differential, golden, integration on PGlite,
   contract, permissions, registry --check, duplicate scan, dependency rules)
- apps/ml only: `uv run ruff check . && uv run mypy app && uv run pytest`

## Boundaries
- packages/engine imports only decimal.js. No DB, UI, Date.now(), randomness.
- packages/db is the only place with SQL. apps/web never imports packages/db.
- Generated files: docs/registry/*, packages/db/schema.generated.*. Edit their sources.
- Applied migrations in packages/db/migrations are never edited.
- Adding a dependency needs a line in the PR saying why, its licence, and that it is not
  AGPL/GPL (see docs/LICENCES.md).

## Workflow (roles are separate sessions)
- Architect: read-only. Writes docs/specs/<feature>.md with: registry symbols to reuse,
  files to touch, schema/API/command changes, failing tests to write first, stop condition.
  Stops for approval.
- Test author / Implementer: red first (show the failing run), then the smallest change
  inside the approved file list. No silent catches. No unapproved dependencies.
- Verifier: fresh context. Reviews the diff against the spec, this file and the registry
  for duplicated logic, float or eval, invented imports/APIs, untested branches,
  out-of-scope edits. Outputs PASS or a numbered file:line list. Skips style.
- Done = `pnpm check` green + last 20 lines of its output pasted in the PR.

## Where things live
- Spec per feature: docs/specs/   Decisions: docs/adr/   Overview: docs/ARCHITECTURE.md
- Golden tenders and expected totals: fixtures/golden/

## Override (decided 21 Dec 2026): Python core, cloud first
Commands: `make check` (ruff, mypy --strict, pytest both profiles, vitest, tsc, `python scripts/gen_registry.py --check`). Ignore pnpm/TS-core lines above.
- Profile code only in `shasmi/profiles/`; everything else depends on adapter interfaces.
- Every org table: org_id + RLS; set tenant per transaction; never connect as table owner or Supabase service_role.
- DB access only via SQLAlchemy + DSN (RDS seam); no supabase-py data calls in business logic. Alembic: Shasmi schemas only, never auth/storage.
- Auth: verify Supabase JWT via cached JWKS; desktop-lite server does no auth management.
- Every route: `authz.require(...)`; every write: audit event in the same transaction.
- Money and quantities: `Decimal` only; the front end never calculates totals.

## Clean-room rule for scratch/ (21 Dec 2026)
- `scratch/` holds read-only shallow clones of other estimating apps (several AGPL/GPL/LGPL). Gitignored.
- Read them for ideas only. Never copy, paste, translate or adapt their code, schemas or tests into Shasmi.
- Never install, build or run anything from `scratch/`.
- Work from `docs/reference-study.md` (behaviour in our own words + file paths), then write and test our own code.

## Commits and PRs
- Commit as the repo's configured identity (Sebin Shaiju <sebinshaiju77@gmail.com>). No Co-Authored-By, "Generated with" or any AI/Claude attribution in commits, PR titles or PR bodies. No AI accounts or apps added as collaborators.
