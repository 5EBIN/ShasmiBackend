# Code registry (track T3)

Goal: one always-current map of every function, class, method and route, so people and agents
search before writing new code, and a check that fails when the map is stale or logic is copied.

## Use it
- Regenerate: `python3 -I tools/registry/gen_registry.py` (writes the files below; commit them).
- Search before you write: `make registry-find q="round rate"` (ranked `file:line
  qualname(signature) doc`, with callers; lines and callers are read live from the code).
- Callers: `python3 -I tools/registry/gen_registry.py who-calls quantize` (name or qualname, live).
- Check (CI): `make registry-check` (`--check --base origin/main`).
- Rebase conflict in `docs/registry/*`: take either side, rerun the generator, commit. Conflicts
  are rare because the files change only when a symbol is added, removed, renamed, re-signed or
  re-documented: no line numbers, call edges or body hashes are committed. No union or custom
  merge driver.

Stdlib only (`ast`, `json`, `hashlib`), run with `python -I` like the gates, so it needs no venv.

## Outputs (generated, committed; never edit by hand)
- `docs/registry/registry.json`: one record per symbol, format 2 in `registry.schema.json`:
  `{id, lang, kind, name, qualname, module, file, signature, doc, exported, route?,
  allow_duplicate?}`.
- `docs/registry/CODE_REGISTRY.md`: routes table, then per module one row per symbol:
  `| symbol | file | signature | 1-line doc |`.
- Deterministic: sorted by file then qualname; no timestamps. `--check` compares bytes.
- Lines, call edges and structural hashes are computed on every run but never committed.

## What is extracted (Python, `src/`)
- Module-level functions and classes, methods of those classes, and route handlers anywhere
  (decorators `@x.get/post/put/patch/delete/head/options/api_route/websocket("/path")`).
- `exported`: no leading underscore and in `__all__` when the module defines one; methods follow
  their class. The docstring's first line becomes `doc`.
- Calls: each call in a body is resolved through the module's imports (aliases, relative imports,
  package re-exports, `self.`/`cls.` methods) to a registry id. Unresolved calls (stdlib, third
  party, dynamic) are dropped. A nested route's calls belong to the route, not its factory.

## Checks
1. STALE (error): `registry.json` or `CODE_REGISTRY.md` differs from a fresh run. The message names
   symbols added/removed and the command to rerun.
2. DUPLICATE (error): two function bodies with the same structural hash. The hash normalises the
   args and body: identifiers become positional placeholders, literals become their type,
   docstrings and annotations are dropped; attribute names and operators are kept, so
   `x.rate` vs `x.cost` or `+` vs `-` differ. Stubs and bodies under 20 AST nodes are skipped.
3. NEAR (warning, does not fail): a function new since `--base` (or since the file being
   overwritten) scores > 0.8 against an existing one on 0.5 name trigrams + 0.3 doc words +
   0.2 parameter names. Same-name methods on different classes are skipped (interface + fake).
4. Allow-list: `# registry-allow-duplicate: <reason>` on the def line or the line above it (or
   above its decorators) silences 2 and 3 for that symbol. The reason is recorded in the registry.

Every message gives the offending `file:line`, the existing symbol to reuse with its `file:line`,
and the command to rerun, e.g.

    DUPLICATE src/shasmi/io/round.py:12 shasmi.io.round.round_rate() has the same body as
      src/shasmi/engine/rounding.py:40 shasmi.engine.rounding.round_to().
      Reuse round_to() or put `# registry-allow-duplicate: <reason>` above round_rate.

Method follows standard clone detection: structural (type-2) clones found by hashing the AST with
identifiers and literals abstracted (Baxter et al., "Clone Detection Using Abstract Syntax Trees",
ICSM 1998), with a minimum size so trivial getters are not flagged, as jscpd and PMD CPD do with
their minimum token counts.

## Frontend (shasmi repo, later)
The TypeScript extractor uses ts-morph (the TS compiler API resolves each call to its declaration;
tree-sitter is syntax-only). It emits records in the same schema with `lang: "ts"` and kinds such
as `component`, and runs the same checks. The shared contract is `registry.schema.json`: keep both
repos on `format: 1` and bump it in both when a field changes.

## Not yet
- Token clones over a diff (jscpd-style, 40-token warning, 80 error).
- Tables, commands and permissions sections (from migrations and the authz catalogue).
- `make registry`, `make registry-find`, and `--check` inside `make check`: protected Makefile
  change, sent on a review branch.
