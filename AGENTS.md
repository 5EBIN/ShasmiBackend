# AGENTS.md — ShasmiBackend

ShasmiBackend is the back end of Shasmi, a construction estimating app (BOQ, rate analysis,
resource library). Python 3.13 + FastAPI, exact `Decimal` engine, SQLAlchemy 2.1 / psycopg 3 on
Postgres (Supabase now, RDS later), Alembic for Shasmi's own schemas. One codebase, two profiles:
CLOUD and DESKTOP_LITE (the Electron app in the `shasmi` repo starts `shasmi serve` as its sidecar).

The frontend (React web app and Electron desktop) lives in the sibling repo `shasmi`. This repo owns
the API contract: `openapi.json` is committed here, and the frontend generates its client from it.

## Hard invariants (CI enforces; never work around them)
1. Money, quantities, rates, percentages: `Decimal` via `shasmi.core.money` (`D()`, `check()`,
   `quantize()`), `NUMERIC` domains in SQL, decimal strings on the wire. Never float.
2. Formulas are parsed into an AST by the engine. Never `eval`/`exec`. Units are checked; circular
   resources are rejected on save.
3. LLMs (behind `LLMPort`) may parse text, extract, classify and explain. They never compute rates,
   totals, divisor conversions or rollups.
4. Every write is a `Command` (`shasmi.platform.envelope`). The service applies it with the engine
   and writes inputs, changed outputs, one audit event and outbox events in ONE transaction.
5. Derived columns are written only by the engine. Rounding comes from the project's rounding policy.
6. Prints and exports reconcile to the last decimal. Every exported cell goes through `safe_cell`.
7. Audit and change logs are append-only. Applied migrations are never edited: write a new one.
8. Every route uses `require(...)` or `@public_route("reason")`; permission keys live only in
   `shasmi.platform.authz.catalogue` and must match the database seed.
9. Every org table has `org_id` + forced RLS; the tenant is set per transaction; the app never
   connects as table owner or Supabase `service_role`. DB access only through SQLAlchemy + DSN
   (the RDS seam); no supabase-py data calls. Alembic touches only `shasmi`, `shasmi_priv` and
   `shasmi_migrations`, never Supabase's schemas.
10. Auth: verify Supabase JWTs via cached JWKS with pinned iss, aud and algorithms; roles come from
    grants loaded per request, never from token claims. Desktop-lite does no auth management.
11. Errors are RFC 9457 `application/problem+json` from the one mapper in `platform/errors.py`.
12. Profile-specific code only in `shasmi/profiles/`; everything else depends on ports.

## Before you write a function
- Read `docs/registry/CODE_REGISTRY.md` or run `make registry-find q="words"`.
- Reuse or extend what exists. A copied body fails `make registry-check`; a near-duplicate warns.
  If the copy is deliberate, put `# registry-allow-duplicate: <reason>` above the def.
- After changing `src/`, run `make registry` and commit `docs/registry/*` (CI fails if stale).
- Every public symbol has a one-line docstring.

## Commands
- Set up: `uv sync` then `make install-hooks`
- Everything before you push: `make check` (ruff, format, mypy --strict, pytest, openapi.json
  staleness and breaking-change diff against origin/main, API/stack/backend/auth/RBAC/ops/CI gates)
- Once per clone: `make oasdiff` (pinned oasdiff into .venv/bin, needs Go) for the full breaking-change
  diff; without it the gate runs a smaller built-in diff and says so
- Database gates on a throwaway Postgres 16 + pgvector: `make gates-db SHASMI_TEST_DSN=...`
- One test: `.venv/bin/python -m pytest tests/unit/test_money.py -k bounds`
- After an API change: `PYTHONPATH=src .venv/bin/python tools/export_openapi.py` and commit
  `openapi.json` in the same commit.

## Git workflow (trunk-based)
- Small commits, one logical change each, with tests.
- When `make check` passes: `git fetch && git rebase origin/main`, rerun, push to main
  (fast-forward only, no merge commits).
- Otherwise work on `track/<id>-<topic>`; rebase on main at least daily; merge back within
  3 commits or 1 day; hide unfinished work behind a flag or a port fake.
- One git worktree per track: `.claude/worktrees/<track>` (gitignored); never share a branch.
- Each track writes only its folders (`docs/tracks.md`). Shared contracts change only through T0.
- Protected files never go straight to main; they go on `review/<topic>` for Sebin's review:
  `tools/gates/`, `tools/gate-allow.txt`, `.github/`, `Makefile` check targets, `.githooks/`,
  `.claude/settings.json`, `AGENTS.md`, `CLAUDE.md`. No agent loosens its own checks.
- API changes land here first; the `shasmi` repo then regenerates its client.

## Boundaries
- `shasmi.core` and `shasmi.engine` import only the standard library and `shasmi.core`: no DB,
  web framework, clock or randomness.
- SQL lives in migrations and in `shasmi.adapters.db` only.
- New dependency: say why, its licence, and that it is not AGPL/GPL (licence table in the design doc).

## Roles (separate sessions)
- Architect: read-only; writes `docs/specs/<feature>.md` (registry symbols to reuse, files,
  schema/API/command changes, failing tests first, stop condition); stops for approval.
- Implementer: red first, then the smallest change inside the approved files.
- Verifier: fresh context; reviews the diff against the spec, this file and the registry; PASS or
  a numbered file:line list.

## Clean-room rule for scratch/
- `scratch/` holds read-only clones of other estimating apps (several AGPL/GPL/LGPL). Gitignored.
- Read for ideas only. Never copy, translate or adapt their code, schemas or tests. Never install,
  build or run anything from `scratch/`. Work from `docs/reference-study.md`.

## Commits and PRs
- Commit as the repo's configured identity (Sebin Shaiju <sebinshaiju77@gmail.com>). No
  Co-Authored-By, "Generated with" or any AI/Claude attribution in commits, PR titles or PR bodies.
  No AI accounts or apps added as collaborators.
