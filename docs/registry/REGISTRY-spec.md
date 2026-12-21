# Code registry generator (scripts/registry)

Goal: one always-current map of every exported function, command, route, permission,
table and module, so humans and agents search before writing new code.

## Inputs
- TypeScript: ts-morph (TS compiler API) over packages/* and apps/* using tsconfig paths.
- Python (apps/ml): stdlib `ast` via `python -I scripts/registry_py.py`.
- Why ts-morph and not tree-sitter + NetworkX for TS: tree-sitter is syntax-only, so a call
  to `round()` can't be told apart from another `round()`; ts-morph resolves each call to its
  declaration through the type checker. The graph is plain JSON; no NetworkX needed.
- Drizzle schema objects (tables, columns, FKs).
- Command registry (packages/contracts/commands/index.ts) and permission map.
- dependency-cruiser JSON for module-level imports.

## Outputs (committed, regenerated in CI; CI fails if they differ)
- docs/registry/registry.json — one record per symbol:
  { id, kind: function|class|command|route|table|job|component, name, file, line,
    signature, doc, exported, package, calls[], calledBy[], astHash, tokens }
- docs/registry/CODE_REGISTRY.md — per package, one row per symbol:
  | symbol | path:line | signature | 1-line responsibility | callers | callees |
- docs/registry/graph.json — call graph + import graph (nodes, edges) for tools.
- docs/registry/MODULES.md — Mermaid diagram of packages and allowed dependency direction.
- docs/registry/TABLES.md, COMMANDS.md, PERMISSIONS.md, ROUTES.md.

## Instruction-bearing errors
Every failure prints: the offending file:line, the existing symbol to reuse (with its path:line),
and the exact command to re-run, e.g.
  DUPLICATE packages/io/src/round.ts:12 roundRate() matches packages/engine/src/rounding.ts:40 roundTo().
  Reuse roundTo() or add `// registry-allow-duplicate: <reason>`. Re-run: pnpm registry --check

## Duplicate detection (pnpm registry --check)
1. Structural: normalise each function body's AST (rename identifiers to positional
   placeholders, abstract literals, drop comments/types), hash it. Same hash in two places = error.
2. Token clones: jscpd over the diff with a 40-token minimum = warning, 80+ = error.
3. Near-duplicates by intent: trigram + token-set similarity on name + doc + parameter
   types against the registry; score > 0.8 = warning in the PR with the candidate's file:line.
4. Allow-list: `// registry-allow-duplicate: <reason>` on the second copy.

## CLI
- `pnpm registry` — regenerate everything. `pnpm registry --check` — fail if stale or duplicated.
- `pnpm registry:find "round rate"` — ranked matches with file:line and callers.
- `pnpm registry:who-calls <symbol>` / `registry:impact <symbol>` — callers and downstream from graph.json.
