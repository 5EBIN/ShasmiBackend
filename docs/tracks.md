# Sprint 1 tracks: who writes where

One main, many worktrees. Each track works in `.claude/worktrees/<track>` on `track/<id>-<topic>`, writes
only its own folders, and pushes to main when `make check` passes (rebase on `origin/main` first,
fast-forward only). A branch that can't pass yet merges within 3 commits or 1 day.

| Track | Owns | Needs first |
|---|---|---|
| T0 Contracts | `pyproject.toml`, `backend/src/shasmi/{core,ports,api/types.py,api/app.py,platform/envelope.py,platform/errors.py,profiles}`, `backend/migrations/` | nothing |
| T1 Engine | `backend/src/shasmi/engine/`, `backend/tests/**/engine*` | T0 |
| T2 Platform | `backend/src/shasmi/platform/` (not envelope, errors), `backend/src/shasmi/adapters/{identity,tenancy,db}` | T0 |
| T3 Tooling | `tools/registry/`, `docs/registry/` | T0 |
| T4 Modules | `backend/src/shasmi/modules/`, `backend/src/shasmi/api/routes/` | T2 interfaces |
| T5 Sync + ML seams | `backend/src/shasmi/{sync,ml}/`, `backend/src/shasmi/adapters/{sync,ml}` | T2 interfaces |
| T6 Web | `web/` | T4 OpenAPI spec |
| T7 Desktop | `desktop/` | T2 interfaces |
| T8 CI and ops | `ops/`, deploy docs (gates and workflows go on review branches) | T0 |

Shared contracts (number kinds, problem types, ports, envelopes, migrations) change only through T0. A
commit touching two tracks' folders is split. Protected files never go straight to main: `tools/gates/`,
`.github/`, `tools/gate-allow.txt`, Makefile check targets, git hooks, `AGENTS.md`, `CLAUDE.md`.
