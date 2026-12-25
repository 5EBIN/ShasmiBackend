# ShasmiBackend checks. `make check` must pass before every push to main (AGENTS.md).
# Protected file: changes go on a review branch, never straight to main.
PY := .venv/bin/python
GATES := tools/gates
ALLOW := tools/gate-allow.txt

.PHONY: check lint types test contract oasdiff gates gates-db install-hooks registry registry-check registry-find

check: lint types test contract registry-check gates

lint:
	.venv/bin/ruff check .
	.venv/bin/ruff format --check .

types:
	.venv/bin/mypy

test:
	$(PY) -m pytest

# Breaking-change check (C22): openapi.json against the spec committed on API_BASE and every released spec
# in specs/released/ (one per desktop build still supported). oasdiff is pinned: `make oasdiff` installs it
# into .venv/bin (needs Go). Without it api_gate runs its smaller built-in diff and says so.
API_BASE ?= origin/main
OASDIFF_VERSION := v1.46.0
OASDIFF := $(firstword $(wildcard .venv/bin/oasdiff) $(shell command -v oasdiff 2>/dev/null))

contract:
	PYTHONPATH=src $(PY) tools/export_openapi.py --check
	python3 -I $(GATES)/api_gate.py openapi.json --allow $(ALLOW) --baseline specs/released \
		--baseline-ref $(API_BASE) $(if $(OASDIFF),--oasdiff $(OASDIFF),)

oasdiff:
	GOBIN=$(CURDIR)/.venv/bin go install github.com/oasdiff/oasdiff@$(OASDIFF_VERSION)

REGISTRY := python3 -I tools/registry/gen_registry.py

# Code registry (docs/registry/REGISTRY-spec.md): regenerate after any change under src/.
registry:
	$(REGISTRY)

# Fails if docs/registry/* is stale or two function bodies are structural duplicates.
registry-check:
	$(REGISTRY) --check --base origin/main

registry-find:
	$(REGISTRY) find "$(q)"

gates:
	python3 -I $(GATES)/stack_gate.py . --layer=api,ci,supply
	python3 -I $(GATES)/backend_gate.py . --src src/shasmi
	python3 -I $(GATES)/auth_gate.py static src
	python3 -I $(GATES)/rbac_gate.py static src
	python3 -I $(GATES)/ops_gate.py static .
	python3 -I $(GATES)/ci_gate.py .
	python3 -I $(GATES)/allow_expiry.py .
	python3 -I $(GATES)/run_db_gate.py --selftest
	python3 -I $(GATES)/allow_expiry.py --selftest
	python3 -I $(GATES)/stack_gate.py --selftest
	python3 -I $(GATES)/ci_gate.py --selftest

# Needs SHASMI_TEST_DSN (libpq conninfo, superuser on a throwaway Postgres 16 with pgvector).
# CI runs it in the db job; locally point it at a scratch cluster, never at a real database.
gates-db:
	SHASMI_MIGRATE_DSN="postgresql+psycopg://$(SHASMI_TEST_DSN)" .venv/bin/alembic -c alembic.ini upgrade head
	python3 -I $(GATES)/run_db_gate.py "postgresql://$(SHASMI_TEST_DSN)" --schema shasmi --role shasmi_app
	python3 -I $(GATES)/auth_gate.py db "postgresql://$(SHASMI_TEST_DSN)"
	python3 -I $(GATES)/sync_gate.py db --dsn "postgresql://$(SHASMI_TEST_DSN)"
	python3 -I $(GATES)/rbac_gate.py db "postgresql://$(SHASMI_TEST_DSN)"
	python3 -I $(GATES)/ops_gate.py db "postgresql://$(SHASMI_TEST_DSN)" --head $$(ls migrations/versions | grep -E "^[0-9]{4}_" | sort | tail -1 | cut -c1-4)

install-hooks:
	git config core.hooksPath .githooks
