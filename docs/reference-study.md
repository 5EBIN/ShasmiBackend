# Reference study: open-source estimating apps (21 Dec 2026)

> **Clean-room rule.** Several projects below are AGPL-3.0, GPL-3.0 or LGPL-3.0. These notes describe
> ideas and observed behaviour in our own words and point to file paths so a reader can see where an
> idea came from. Never copy, paste, translate or adapt their code, schemas or tests into Shasmi, and
> never let an agent read a scratch file and then write the same function. Design from the behaviour
> described here, then write and test our own. BinaaCost is Apache-2.0 (reuse is legally possible with
> attribution) but we follow the same rule for one consistent process.
> Clones live in `scratch/` (gitignored). Nothing in them was installed or run; read only.

## What is in scratch/

| Folder | Upstream | Licence | Stack | Clone |
|---|---|---|---|---|
| OpenConstructionERP-core | datadrivenconstruction/OpenConstructionERP | AGPL-3.0 | FastAPI + SQLAlchemy/Alembic, React/Vite, Tauri | Full repo ~1 GB checked out; copied only backend core + boq/costs/assemblies/resources/markups/norm_pricing/variations/estimate_rollup + frontend/src/app (.py/.ts/.tsx). See SOURCE.txt |
| open-calc-studio | OpenAEC-Foundation/open-calc-studio | LGPL-3.0 | React/TS, Tauri desktop, Node server | depth 1, 86 MB |
| opentakeoff | Kentucky-ai/opentakeoff | AGPL-3.0 (+CLA, paid features gated) | FastAPI (Py 3.12), React/Vite, Tauri | depth 1, ~234 MB |
| bidwright | braedonsaunders/bidwright | AGPL-3.0 | Next.js, Fastify, Prisma/Postgres, pgvector | depth 1, ~233 MB |
| BinaaCost | Alfrahi/BinaaCost | Apache-2.0 | React/TS/Vite, PocketBase (SQLite), decimal.js, PWA | depth 1, 7 MB |
| ifcopenshell | IfcOpenShell/IfcOpenShell | LGPL-3.0 | Python | sparse: `src/ifc5d`, `ifcopenshell/api/cost` |
| erpnext | frappe/erpnext | GPL-3.0 | Frappe (Python/JS) | sparse: manufacturing BOM, projects. Note: no construction BOQ doctype exists; the research notes overstated this |
| construction-estimation-toolkit | Sreeyameg/construction-estimation-toolkit | none stated | README only (no sheets in repo) | depth 1, nothing to learn |

Skipped: **ESTIMATE (Wanhive)** is on SourceForge as a Java WAR, not a git repo. Grist, Calcpad,
Formualizer, HyperFormula are spreadsheet tools, not estimating apps; not cloned.

## Per project

### OpenConstructionERP (closest Candy rival, AGPL)
- **BOQ model** (`backend/app/modules/boq/models.py`): `BOQ` → `Position` tree via `parent_id`; sections
  are positions with no unit. Position carries quantity, net_quantity + quantity_factor (waste/factor kept
  separate from priced qty), unit_rate, total, and three-tier pricing net_cost → target → sale rate.
  Also confidence and a per-line risk dispersion used for margin-at-risk.
- **Money as strings** in the DB, Decimal in the service (`_to_decimal`, `_quantize_money`,
  `_round_currency` in `boq/service.py`). Reason given: SQLite Numeric degrades to REAL and JS JSON loses
  digits. Shasmi uses Postgres NUMERIC, but the JSON point stands: send money as strings to the UI.
- **Resources inside position metadata JSON** (`_stamp_resource_breakdown`, `_leaf_total_base_with_resources`),
  per-resource currency with FX factor to base (`resource_fx_factor`, `_detect_resource_fx_warnings`).
- **Markups** (`BOQMarkup`): type percentage|fixed, category (overhead/profit/tax/contingency),
  `apply_to` base, `sort_order`, `scope_position_id` (section-scoped markup), `overrides_id`.
- **Ordering**: dotted ordinals; `_ordinal_between` picks a number between two siblings, else renumber.
- Snapshots and branches of a BOQ (`BOQSnapshot`, `BOQBranch`, `branch_diff.py`), quantity links to takeoff
  (`QuantityLink`, `measurement_link.py`), GAEB import/export (`gaeb_x31.py`, `gaeb_x89.py`), templates.
- Separate modules worth a look: `assemblies/formula_engine.py` + `parametric.py`, `costs/models.py`
  (`CostItem`, `ResourcePrice`, `RegionalIndex`, `CostItemUsage`), `variations/models.py` (`Notice`,
  `VariationRequest`).
- **Routing** (`frontend/src/app/App.tsx`, ~400 routes): `/projects/:projectId/boq`, `/boq/:boqId`,
  `/boq/:boqId/offer`, `/costs`, `/costs/import`, `/catalog`, `/assemblies`, `/assemblies/:assemblyId`,
  `/resource-summary`, `/tenders`, `/projects/:projectId/cvr`. Mixes project-scoped and global routes;
  `ProjectRouteGate.tsx` guards project context.
- **Bugs and fixes from CHANGELOG.md** (worth building tests for):
  - Money sent as text was concatenated instead of added in Excel/PDF exports (line ~4608).
  - Fixed-amount markups were added as text in totals (~4448).
  - Editing a custom column silently re-derived total/unit_rate from resources (~10842); fix: re-derive only
    when quantity or resources change.
  - GAEB surcharge re-derived from % against the whole bill instead of kept as stated (~4684).
  - Section-scoped markups and a fixed markup charged more than once (~76).
  - Rename of a resource reverted because two updates read the same stale cache (~8408).
  - Unit allowlist rejected real units like `100 EA`; switched to normalise, not reject (~8341, ~8455).
  - Alembic version table too short for long revision ids on Postgres (~5068).
  - PO number race with MAX()+insert; fix by unique constraint + retry (~7543).
  - Tuple-shape mismatch at 4 call sites of one repository function (~7717): a typed return would have caught it.
- **Adopt**: quantity vs factor split; cost/target/sale tiers; section-scoped markups with explicit base;
  string money in JSON; snapshot + branch diff. **Avoid**: resources in JSON blobs (Shasmi has real
  rate-analysis tables), 400 flat routes, module sprawl.

### Open Calc Studio (LGPL, Dutch QS desktop)
- Core in `src/services/calculation/calculator.ts`: `recalculateItems` (full recompute), `markupBlocks.ts`
  (markup rows called "staart", in or out of cost price), `labourHours.ts` (norm hours vs direct hour lines,
  hour-unit detection), `tariefChoice.ts` (labour rate groups A/B/C), `priceRounding.ts`
  (per-level rounding: line, unit price, total; `roundHalfUp` with epsilon guard on floats).
- Review Center `src/services/review/budgetReview.ts`, revisions `src/services/revisions/`, price libraries
  with column mappings and update commands `src/services/pricing/`.
- UI is a tabbed desktop workspace (budget, offer, PDF, spreadsheet, review), not URL routes.
- **knownbugs.md** (Dutch, numbered, B=confirmed/S=suspected) is the best bug source found. Highlights:
  - #227 every edit recalculates the whole estimate (~10-15 ms at 20k lines); proposal: recompute only the
    changed item and its parents.
  - #278 importers silently read unreadable amounts as 0; fix was a `readNumber` that reports them.
  - #208 `1,250` vs `1.250` ambiguity read silently by locale; proposal: show the parsed number before save.
  - #77 GAEB provisional/alternative items counted in totals; needs a "not in total" flag on a line.
  - #265 linked total keeps its old value after the last measurement is removed.
  - #262 cannot paste from Excel into the grid.
  - #137/#56 destructive actions with no undo/confirm.
- **Adopt**: explicit rounding policy per level stored on the estimate; "not in total" flag; importers that
  list unreadable cells; incremental recompute; a knownbugs.md of our own. **Avoid**: floats + epsilon hacks.

### OpenTakeoff (AGPL, takeoff to bid)
- `backend/money.py`: Decimal only for ledgers, bounds check (finite, ≤1e12, non-negative where required),
  ROUND_HALF_UP to cents; but the legacy price model is still float, so two number systems coexist.
- `backend/bid_freeze.py`: submitted bid stored as an immutable ledger separate from the working estimate,
  with a content hash ("seal") to detect edits. `bid_snapshots.py`, `bid_gate.py`.
- `backend/estimate_diff.py`: line ids were sequential, so diff keys on scope+label+role+unit; inserting a
  line must not look like a substitution. Lesson: stable UUIDs per line from day one.
- `backend/waste_rules.py`: precedence ladder for waste % (layout > condition > estimator default > company).
- `backend/project_lock.py`, `costbook_lock.py`: write locks around read-modify-write of JSON files.
- `backend/pricing.py`: prices joined at runtime with unit conversion (`convert_rate`), never persisted.
- Routes (`frontend/src/main.jsx`): `/`, `/bids`, `/dashboard`, `/projects`, `/projects/new`, `/projects/:id`,
  `/projects/:id/canvas`.
- **Adopt**: immutable submitted-bid ledger with hash; precedence ladder pattern for defaults (waste,
  markup, rate); stable line ids. **Avoid**: float/Decimal mix; file-based JSON state with locks.

### Bidwright (AGPL, AI-native estimating)
- Prisma schema `packages/db/prisma/schema.prisma`: `Quote` → `QuoteRevision` → `Worksheet` →
  `WorksheetItem`; `RateSchedule`/`RateScheduleTier`/`RateScheduleItem`, `Assembly`/`AssemblyParameter`/
  `AssemblyComponent`/`AssemblyInstance`, `Modifier`, `Adjustment`, `SummaryRow`, `EffectiveCost`,
  `PriceObservation`. Money is Float.
- `WorksheetItem.costSnapshot` + `rateResolution` + `derivation` JSON: each line records where its price
  came from at pricing time and a formula/inputs ledger with status draft|verified|reviewed|stale.
- `packages/domain/src/money.ts`: branded types PerUnitCost vs LineTotal vs MarkupRatio to stop mixing
  unit and extended values (still floats underneath).
- `assembly-expansion.ts`: own recursive-descent `evalExpression` (no eval), `findAssemblyCycles`.
- `revision-compare.ts` `compareQuoteRevisions`: per-line change kinds quantity|rate|cost|markup|hours.
- `rate-book-pricing.ts` `resolveRateBookLine`, `quote-engine.ts` `calculateTotals`, `computeSummaryRows`.
- Routes (Next app dir): `/projects/[projectId]`, `/quotes/[quoteId]`, `/rates`, `/items`, `/library`,
  `/clients/[clientId]`, `/intake`, `/admin/*`, `/settings`.
- **Adopt**: price provenance snapshot per line; typed unit-vs-total distinction (Python NewType);
  revision diff with change kinds; safe parser + cycle check for formulas. **Avoid**: Float money; a
  2,000-line quote-engine module.

### BinaaCost (Apache-2.0, light self-hosted)
- `src/shared/lib/math.ts`: decimal.js wrappers, but every op rounds to 0 dp and converts back to a JS
  number. Integer cents via migration `pocketbase/pb_migrations/1727020000_financial_cents_migration.js`.
  Lesson: rounding each intermediate step drifts totals; round once at defined levels.
- `src/shared/logic/versionCosts.ts`: `computeVersionCostSummary`, `computeVersionDelta`,
  `computeVersionComparison` over project snapshots; `risk.ts` probability-weighted contingency.
- Optimistic concurrency: `1700000034_occ_versioning.js` adds `version` column + DB trigger forcing +1;
  `client_mutation_id` for idempotent offline writes (`1700000012`, `1700000022`); finalized versions
  undeletable (`1700000029`). Fixes visible in migration names: CSV leading apostrophe stripped (`0014`),
  wrong KRW rate (`0013`), cascade delete of users (`0032`).
- Routes (`src/App.tsx`): `/`, `/projects/new`, `/projects/:id`, `/projects/:id/edit`, `/cost-library`,
  `/analytics`, `/settings`, `/admin/{users,projects,settings,app-settings,audit-logs}`, `/public-share/:token`;
  old routes redirect to new ones.
- **Adopt**: version column + idempotency key for desktop-lite offline sync; locked final versions.
  **Avoid**: per-op rounding.

### IfcOpenShell ifc5d / cost API (LGPL)
- `ifcopenshell/api/cost/calculate_cost_item_resource_value.py`: a cost item's value = sum of assigned
  resources' base costs; if a resource has a quantity, base cost is a unit rate × quantity (volume for
  material, duration for labour). Mirrors IfcCostSchedule/IfcCostItem/IfcCostValue.
- `src/ifc5d/qto.py`, `csv2ifc.py`, `ifc5Dspreadsheet.py`: quantity rules from IFC Qto sets, CSV round trip.
- **Adopt**: keep our resource/cost-item vocabulary mappable to IFC cost entities for later 5D export.

### ERPNext BOM (GPL)
- `erpnext/manufacturing/doctype/bom/bom.py`: `check_recursion` (no BOM includes itself), `traverse_tree`,
  `update_exploded_items` (flatten nested BOMs), `calculate_rm_cost` + `calculate_op_cost`, `update_cost`.
- **Adopt**: the same three checks for nested rate analyses: recursion guard, exploded (flattened) resource
  view, and a deliberate "update cost from library" action instead of silent repricing.

## Cross-cutting lessons for Shasmi

1. **Money**: Postgres NUMERIC, Python Decimal, strings over JSON. Round only at defined levels (resource
   line, rate, item total, bill total) set per estimate. Every project above that used floats added fixes later.
2. **Stable UUID per line** plus a separate display ordinal; renumber ordinals freely.
3. **Quantity = net × factor**, keep both; "not in total" flag for provisional/alternative items.
4. **Markups**: ordered list, each with type, base (`apply_to`) and optional section scope; test that a
   fixed markup is charged once and a section markup only on its section.
5. **Recompute only what changed**: dirty item → its parents → bill total; resource price change → items using
   it (via a resource-usage index, cf. OCE `CostItemUsage`).
6. **Provenance**: each priced line stores which library resource/version priced it; repricing is an
   explicit action with a diff.
7. **Revisions**: immutable submitted snapshot with a content hash; diff by line UUID with change kinds.
8. **Importers**: never read bad cells as 0; return a list of unreadable cells; show ambiguous decimal
   separators before save; normalise units instead of rejecting.
9. **Formulas**: own safe parser, cycle detection, no eval.
10. **Concurrency**: version column (optimistic locking) + idempotency key for desktop-lite sync; unique
    constraints instead of MAX()+1 numbering.
11. Keep a numbered `knownbugs.md` like Open Calc Studio.

## Page and routing pattern to use

Project-scoped routes for estimate work, global routes for libraries (all four web apps converge on this):

- `/projects`, `/projects/new`, `/projects/:projectId` (overview)
- `/projects/:projectId/estimates/:estimateId` (BOQ grid) with tabs `/boq`, `/rates`, `/resources`,
  `/markups`, `/summary`, `/revisions`, `/revisions/:a/compare/:b`
- `/projects/:projectId/bids` (bid leveling), `/projects/:projectId/variations`, `/projects/:projectId/ipc`
- `/library/resources`, `/library/rates`, `/library/assemblies`, `/library/imports`
- `/settings`, `/admin/{users,roles,audit}`
- A project route guard (like OCE `ProjectRouteGate`) that loads project context and permissions once;
  redirects for renamed routes (like BinaaCost).

## Excel import/export: how the references do it (added 2026-12-22)

Finding: every reference and Candy keep the bill in their own store. Excel is only an exchange format at the edges, never the engine. Ideas only, clean-room: no code copied.

**Candy (public docs):** Bill Importer takes a pasted or loaded Excel bill. A column dialog marks item no / description / unit / qty, the bill comes in as one long page, and page breaks are set afterwards. It also takes delimited/text files and other BOQ software. Export is an "export to Excel" button on documents and reports, as values only.

**OpenConstructionERP (AGPL, ideas only)** `backend/app/modules/boq/`
- `importers/excel.py`: one pure parser with no DB. It finds the header row within the first N rows, handles two-row headers, maps columns by multilingual alias, and lets users override the mapping. It sniffs xlsx/xls/csv by file signature, not extension, and handles thousands separators per locale. It finds the item sheets and skips hidden or empty ones, splits out summary/total rows so they aren't imported as items, and infers classification (NRM / MasterFormat codes) from the codes. Errors and warnings are reported per row, with a dry-run mode.
- `exporters/source_workbook.py`: writes quantities, rates and totals back into the client's own workbook. Lines are matched by item no, and styles, merges and other sheets are kept. Cells holding formulas are never overwritten.
- `roundtrip.py`: every export carries a hidden "Position ID" column and a meta sheet. On re-import, each row is an update (its id belongs to this BOQ), a create (blank id) or flagged (foreign or duplicate id, never allowed to change data). Rows missing from the file are reported, and deleting them is opt-in.
- `exchange_fidelity.py`: a report of what was lost in an import or export (truncated text, rounded values, unmapped units, lost hierarchy, markup not representable). It's checked by reading the exported file back and diffing it.
- `core/upload_guards.py`: rejects xlsx "zip bombs" by capping the decompressed size, because openpyxl expands whole sheets in memory.

**Open Calc Studio (LGPL-3; the xlsx lib is SheetJS)** `src/services/`
- `importers/safeWorkbook.ts`: hard limits on bytes, expanded bytes, rows, columns, cells and zip entries. It detects workbooks saved without calculated formula values, where cached values are missing, and warns instead of reading zeros.
- `importers/genericTabularImporter.ts`: parse, then auto-detect the mapping from headers, then a mapping dialog, then build. There's a per-cell issue summary (Excel errors, uncalculated formulas) before commit, and the logic is pure and testable apart from the UI.
- `excel/excelLinkService.ts`: links individual cost items to Excel cells with an "update all links" action. Known bug 79: the used range doesn't always start at A1, so add the sheet origin offset to get real addresses.
- `export/inschrijfstaatExporter.ts`: exports to a fixed national tender form layout with typed rows (data / subtotal / total).

**BinaaCost:** CSV only (papaparse) for project costs and the cost library. No xlsx.

**Bidwright (AGPL, ideas only):** an xlsx viewer/editor inside its workspace, and org-level import/export. Not BOQ-centric.

### Rules for Shasmi
1. Postgres is the source of truth. Excel goes in through the import wizard, out through exporters, and never acts as a live store.
2. Import pipeline: guard (size, zip bomb, signature) → pick sheets → find the header row → auto-map columns plus user override, saved as a reusable mapping template per client → split out summary/total rows → preview with per-row and per-cell issues (formula with no cached value, Excel errors, locale numbers) → land it as a draft revision and review it in revision diff → apply. Quantities are parsed straight to Decimal, never float.
3. Exports, using openpyxl (MIT):
   a. The three prints as xlsx: Client BOQ, Advanced/RA book and Net resource list, all from the same queries and reconciling to the cent.
   b. Write back into the client's original workbook: fill qty, rate and amount by item no, keep their formulas and styles, and never overwrite a formula cell.
   c. Round-trip export with hidden row ids, so re-imported edits become updates, and foreign ids are rejected.
4. A fidelity report on every exchange: what was rounded, truncated or dropped, checked by reading the file back.
5. Schema gaps to add: `import_mappings` (saved column maps per client/template), `import_jobs` (file, status, issues JSON), `boq_items.source_ref` (sheet / row / original item no, for write-back), and an export audit record.
