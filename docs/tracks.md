# Sprint 1 tracks: who writes where

Two repos side by side in one parent folder (the parent is not a git repo):
`ShasmiBackend/` (this repo: Python engine, API, migrations) and `shasmi/` (frontend: web and Electron).
The backend owns the API contract: `openapi.json` is committed here with the API version, and the
frontend's generated client records the backend commit it was built from, so the two can't drift.

Each track works in `.claude/worktrees/<track>` on `track/<id>-<topic>`, writes only its own folders,
and pushes to main when `make check` passes (rebase on `origin/main` first, fast-forward only). A
branch that can't pass yet merges within 3 commits or 1 day.

| Track | Owns (this repo) | Needs first |
|---|---|---|
| T0 Contracts | `pyproject.toml`, `src/shasmi/{core,ports,profiles}`, `src/shasmi/api/{types,app}.py`, `src/shasmi/platform/{envelope,errors}.py`, `src/shasmi/platform/authz/{__init__,catalogue}.py`, `migrations/` | nothing |
| T1 Engine | `src/shasmi/engine/` and its tests | T0 |
| T2 Platform | `src/shasmi/platform/` (not envelope, errors), `src/shasmi/adapters/{identity,tenancy,db}` | T0 |
| T3 Tooling | `tools/registry/`, `docs/registry/` | T0 |
| T4 Modules | `src/shasmi/modules/`, `src/shasmi/api/routes/`, `openapi.json` | T2 interfaces |
| T5 Sync + ML seams | `src/shasmi/{sync,ml}/`, `src/shasmi/adapters/{sync,ml}` | T2 interfaces |
| T8 CI and ops | `ops/`, deploy docs (gates and workflows go on review branches) | T0 |

T6 Web and T7 Desktop live in the `shasmi` repo. Shared contracts (number kinds, problem types,
ports, envelopes, migrations) change only through T0. Protected files never go straight to main:
`tools/gates/`, `.github/`, `tools/gate-allow.txt`, Makefile check targets, git hooks, `AGENTS.md`, `CLAUDE.md`.

## Admin area (Dec 25)

| Track | Owns | Needs first |
|---|---|---|
| A1 Admin backend | `src/shasmi/modules/admin/`, `src/shasmi/api/routes/admin.py`, `src/shasmi/adapters/db/admin_repo.py`, `src/shasmi/platform/authz/tiers.py`, migration 0012, `docs/rbac.md` | Sprint 1 on main |
| A2 Admin web | `shasmi` repo `apps/web` admin screens, from the A1 `openapi.json` | A1 contract on main |
