# Production, Dispatch and Stock Reconciliation — Implementation Plan

**Status:** Proposal for owner review; no application implementation has been made.  
**Date / baseline:** 2026-12-09; branch `arena/f278e8ef-hydrocarbon-accounting-otms`, based on `f04b89674e36183187e85f91008255934ac27193`.  
**Request:** Reconcile captured production, dispatch and asset stock at daily through yearly stages, use signed-off values for accounting, correct draining in material balance, and protect existing operations. No pytest or GitHub checks.

## 1. Executive recommendation

Build **one additive reconciliation domain**, with Production, Dispatch and Stock views, rather than three unrelated ledgers or modifications to approved operation tickets. A preview reads approved operational evidence through explicit source adapters. A separate immutable sign-off records the captured and accepted/entered values, approver, period/boundary, policy and evidence. A shared accounting resolver uses an effective signed-off value where it can be applied without double counting; otherwise it returns captured values with an explicit coverage/status indicator. Operational values remain available unchanged.

Correct draining using **observed free-water volume before minus after**, reported in a separately labeled water-volume unit. Do not silently substitute water barrels for hydrocarbon NSV/GSV or mass. Whether water affects a specific book-closing formula is a policy decision, not a conversion the system can infer.

**Important boundary:** `CLAUDE.md` records an owner constraint freezing backend and database changes unless explicitly authorized. This deliverable is planning only. Implementation requires explicit authorization for backend/database changes and the decisions in §14. The plan changes no operational data, source code, schema or permissions.

## 2. Evidence from this checkout

This assessment is based on source inspection, not a live production database or the contents of `pre_v11.dump`. Actual source coverage, missing payloads and site-specific semantics must be established with read-only discovery before implementation. Paths below refer to current code.

| Area | Current behavior / implication |
|---|---|
| Capture | `backend/app/models.py:1191` and `:109` hold `OperationTransaction` headers and JSON-capable `OperationTransactionValue` rows. Templates and fields are configurable (`models.py:1006`, `routers/operation_templates.py`); layouts include Tank Gauging, Meter Reading, Stock Movement, Vessel Cycle, Multi-Tank, Tanker, Shuttle and FSO. Do not assume every transaction represents stock or a movement. |
| Approval / ledger | `routers/operation_transactions.py:606,805,1920` implements states and creates tank/vessel ledgers on approval. Tank gauging goes through `routers/reports.py:2737`; multi-tank entries are not tank-ledger entries. A missing tank payload can be silently skipped by the wrapper. Ledger existence is not proof all approved tickets were captured. |
| Tank operations | `models.py:863` stores location-specific operation code, category and sign. `services/material_balance_helpers.py` canonicalizes free-text codes with `normalize_operation_code`; reuse that normalization and reject collisions at a location. Category alone cannot establish whether a receipt is local production. |
| Material balance | `/reports/material-balance-report` in `routers/reports.py:1472` selects the newest active location template, reads tank ledger rows, calculates daily tank rows, consolidates by location and returns coverage. `routers/tank_stock_ledger.py:825,1058` implements the actual dynamic calculations. Template columns map operation codes/direction and control book-closing eligibility (`models.py:1284`; `routers/material_balance_templates.py`). |
| Stock | Dynamic material balance selects the latest explicit OPENING for a day if present, otherwise previous closing; it prefers an explicit CLOSING on that day even if a later non-closing gauging exists, otherwise uses the last row. On inactive days it carries a previous value. A period currently consists of daily rows, not an independently signed-off period. This is not necessarily the requested latest closing entry. |
| Snapshot hazards | `tank_stock_ledger.py:398` treats GSV and NSV both zero as a reason to fall back to running balances. Ledger creation in `reports.py:2737` rejects both-zero calculated stock; rebuild (`:2509`) can similarly fall back to running values. A new reader must distinguish valid zero from missing evidence without implicitly changing the legacy path. |
| Dates / history | `services/operation_datetime.py` resolves payload date/time and location accounting-day settings. `tank_stock_ledger.py:70` hydrates ORM ledger objects from live payload/settings before filtering; rebuild can change metadata and movement deltas. Snapshot values and date/config fingerprints must be saved at sign-off; live recomputation alone does not guarantee historical reproducibility. |
| Flowmeter | `routers/flowmeter_configs_records.py:515` derives records from **approved Meter Reading transactions and payloads**, not primarily the `flowmeter_records` table; direct creation is blocked. The endpoint caps transactions at 2,000 and filters header dates before payload interpretation. `frontend/src/components/operationLayouts/FlowmeterReadingLayout.jsx:264` stores meter rows and stream GSV/NSV in `flowmeter_payload_v2`. There is no inherent production/dispatch classification. Build a complete backend adapter rather than summing the capped UI endpoint or assuming the legacy table is authoritative. |
| Other asset types | `models.py:1756` / `routers/vessel_stock_ledger.py` hold approved Stock Movement/Vessel Cycle figures; other layouts store different payloads/values. They need explicitly validated adapters and inclusion rules, not a generic sum of JSON numbers. Government/Book Data (`routers/book_stock*.py`, `models.py:2443`) is a separate manually entered accounting hierarchy and must not be repurposed or auto-updated. |
| Draining root cause | `frontend/src/utils/tankQuantityEngine.js:456` interpolates `freeWaterBbl` from water dip, calculates GOV = TOV − free water and hydrocarbon GSV/NSV using API/VCF/BS&W. `TankGaugingLayout.jsx:312` saves a single snapshot including `calculated.freeWaterBbl`. `reports.py:2397` and `:2509` derive OUT movement from hydrocarbon stock snapshots, not free water. Material balance reads `movement_gsv_bbl`, `movement_nsv_bbl`, `movement_lt`, `movement_mt`; draining is not a separate water quantity. Existing out-turn helpers also label draining in hydrocarbon measures. Historical completeness must be checked. |
| Reports / analytics | A second `/tank-stock-ledger/material-balance-report` is in `tank_stock_ledger.py:1526`; `services/analytics_engine.py:1881` also calls shared material-balance functions. Report Builder discovers ORM tables via `services/report_catalog.py` and applies generic scope in `report_engine.py`. Changing only one endpoint creates inconsistent results; new tables may be discoverable unless explicitly protected. |
| Access / audit | `dependencies/permissions.py` distinguishes own-location scope from cross-location ticket party visibility. `utils/default_permissions.py` supplies the permission catalog; `services/audit_service.py` writes audit rows in the caller's transaction. `routers/correction_requests.py` holds/reverses/restores tank ledger rows and rebuilds. Operation approval is not reconciliation sign-off. |
| Conventions | `main.py` uses `Base.metadata.create_all`, idempotent helpers in `utils/db_migrations.py`, and router registration. Frontend route guards are in `frontend/src/App.jsx`, top navigation in `data/navigationItems.js`; list filtering/export/pagination/print patterns are used by `pages/MaterialBalanceReport.jsx`. Backup and restore paths need impact review. |

Additional current limitations: the material-balance continuity query ignores its `product_name` parameter and groups by location/tank, with product treated as reference data; consolidation recomputes book closing from display columns while the per-tank calculation deduplicates ledger IDs. Duplicate mappings can therefore diverge between the two. Do not use a consolidated template column or its frontend totals as an authoritative transaction-level source. Product labels do not establish product-separated accounting.

## 3. Scope and invariants

### In scope

1. Location-specific classification of approved tank receipt/production/dispatch operations and meter streams, with ticket evidence and drill-through.
2. Captured, entered and signed-off production/dispatch values, and asset-level opening/closing stock, for daily, weekly, monthly, quarterly and yearly reconciliation.
3. One accounting-value resolver, an explicitly labeled reconciled accounting view, and controlled adoption in material balance and analytics.
4. Correct observed-water draining quantity and display, with missing/inconsistent data visible.
5. Permissions, audit, provenance, historical versions, concurrency and operationally safe deployment.

### Not in scope without a later decision

- Rewriting/deleting operations, payloads, stock-ledger movements, historical books or Book Stock records; creating operation tickets from reconciliations.
- Inferring production from labels, all receipts, or every meter reading; combining tank and meter evidence merely because both exist.
- Distributing a period override into days or tanks without user-approved allocation; automatically posting to an ERP or changing unrelated FSO/vessel/tracking/Book Data reports.
- Assigning water density, mass, GSV, NSV or API/VCF to pure drained water.

### Hard invariants

- Source operations remain separately visible and governed by their existing workflows. Reconciliation changes no source value or status and never invokes ledger rebuild.
- Only **effective signed-off** records affect accounting; drafts, rejected or withdrawn records do not. With no applicable sign-off, show captured as provisional. Preserve a signed-off **zero**; `null` means unavailable.
- Key results by location, accounting identity/stream, product policy, metric and measure/unit; stock also has an asset and boundary. Do not mix products, measures, locations or streams.
- An inbound receipt is classified as production **or** other receipt for accounting. Production can also be shown as an informational subset of total receipts, but is not added a second time. Transfers are separate.
- A source row has at most one authoritative contribution to a given accounting metric, period and scope. Comparisons are evidence, not extra movements.
- Do not use capped lists, frontend rounding, missing-as-zero defaults or uncontrolled cross-location reads to finalize accounting.

## 4. Accounting identities and classification

### 4.1 Explicit location policy

Introduce an effective-dated, versioned **Reconciliation Source Mapping** master. A mapping selects location, source family (`TANK_LEDGER`, `METER_TICKET`, later explicitly supported `VESSEL_STOCK`, etc.), operation type/template, tank operation code + sign or flowmeter asset/stream, and optional product/asset restrictions. It assigns:

- accounting role: `PRODUCTION`, `OTHER_RECEIPT`, `DISPATCH`, `INTERNAL_TRANSFER`, `DRAIN_WATER`, `STOCK_SNAPSHOT`, or `EXCLUDED`;
- accounting stream/measurement point, product identity, measure, and source relationship/authority;
- effective accounting dates, status, reason and version. Signed-off snapshots retain the exact version.

Where all receipt codes are production, an administrator can select **all current receipt operations** and create explicit rules for each, not a hidden wildcard silently classifying future codes. At a mixed location, for example, `WELL-RECEIPT` → PRODUCTION and `PIPELINE-RECEIPT` → OTHER_RECEIPT. A new code stays unclassified with a coverage warning until deliberately configured. Tank master category/sign is evidence and validation, not the sole classification. Require `IN` for production/receipt and `OUT` for dispatch/water drain unless a documented exception is approved.

Flowmeter rules match operation template/type + origin location + flowmeter asset and saved `inputs.stream_name`/meter identity as available. Map selected streams to production or dispatch; count a stream total once, not stream total plus individual meters. Reject normalized ambiguities, overlapping effective rules, unknown/inactive references for new configuration, incompatible signs, invalid product/measure or competing authoritative sources. Show historical rule references even when a master is later deactivated/renamed. Reuse `normalize_operation_code`, retaining raw code and mapping version.

### 4.2 Duplicate measurement protection

A tank movement and a flowmeter may measure the same physical event; a sender and receiver can describe the same transfer. Configure a **measurement group** and authoritative source (tank **or** meter) per metric/period/scope, optionally associating other rows as comparison evidence through existing ticket references or explicit auditable grouping. Never deduplicate merely by equal quantity/date or sum both by default. If grouping is unresolved, preview both separately and block affected sign-off until a permitted user resolves it. Internal transfers stay out of location-level net movement unless policy explicitly says otherwise. No implicit posting to `MovementMapping`.

### 4.3 Product and measures

There is no universal product master for operations (`OperationTransaction.product_name` is optional free text). Require an explicit effective-dated product mapping or an approved **unsegregated/unknown** accounting stream. Never claim `product_name` is a stable product ID. A tank with mixed/changed product must be reviewed or intentionally assigned to an unsegregated stream; never guess a stock split. Combine products only with an approved compatible aggregation.

Use measure codes `NSV_BBL`, `GSV_BBL`, `LT`, `MT`, `WATER_OBSERVED_BBL`, not a generic unit. Meter `calculated.nsv_bbl` / `gsv_bbl` are available; do not invent meter LT/MT. If evidence lacks the selected measure, show unavailable and require a supported measure or an explicitly entered value with reason and permission. No cross-measure conversion of a signed-off figure using today's calibration. Store new accounting quantities as decimal/Numeric with defined precision/scale (propose 20,6 internally, 3 displayed); convert source floats carefully using decimal string representations and acknowledge source precision is already limited. Round at the defined reporting/sign-off boundary, not each aggregation step. Require finite non-negative movement/stock values; signed adjustment is separate future scope.

## 5. Periods, stock boundaries and effective value resolution

### 5.1 Period rules

Use location accounting dates, not UTC calendar dates or ticket-creation time. Proposed standard periods: one accounting date; Monday–Sunday week (ISO week-year); calendar month; calendar quarter; calendar year. Store `[start_date, end_exclusive_date)` plus label/type, time-zone/day-setting version and boundary evidence. Display an inclusive end date. With a day start of 06:01, an event at 06:00 belongs to the previous accounting date and an event at 06:01 to the current date. Reuse the payload-first resolver, while identifying missing event time, missing setting and fallback behavior. Do not silently treat an unknown time as an assured boundary. Clarify custom/fiscal periods and partial current periods before coding; proposed initial release permits standard periods and clearly marked partial previews, not officially complete sign-off before period end unless authorized.

`timezone_name` exists, but the current day-window helper works with local naive date/time and start time; it does not itself establish a timezone-aware UTC/DST contract. Treat saved operation time as location-local under today's behavior. Snapshot resolved settings and boundaries; specify DST ambiguity and setting-effective-date transitions before supporting sites where they matter. Never silently change operation timestamps as part of this feature.

### 5.2 Asset stock selection

For each configured stock-bearing asset and product/measure identity, retain source payload operation datetime, accounting date, status, stock values and ID. Do not aggregate first. Proposed semantics:

- **Opening at start boundary:** use the asset's effective signed-off stock at the immediately preceding accounting-day boundary if present; otherwise the latest eligible approved closing-stock entry strictly before the start boundary, ordered by operation datetime then stable source ID. An explicit opening snapshot on the first day is a separate candidate; do not silently replace the previous closing. Show the difference and require a policy/user decision.
- **Closing at end boundary:** latest eligible **closing-category** stock entry for that asset on or before the period's final accounting date / before the end boundary. If none exists in the period, an earlier eligible closing may be carried forward, visibly marked `carried` with date/age. An optional non-closing-gauging fallback must be a named location policy and visibly marked; do not present it as a closing entry.
- Only approved/not-on-hold sources are eligible. Latest is per asset, not the last ticket at the location. Break equal timestamps by stable ID and flag uncertain order. Missing is `null`, not zero; a real zero stays zero. Expected assets come from an effective-dated configured accounting asset set, not merely current `Asset.status`/location. Inactive or transferred assets must not disappear from history; discover historical assignment validity first.
- Sum only after each asset has a valid compatible snapshot. If an expected asset is missing, mark totals incomplete. Opening is the first boundary and closing the final boundary; **do not sum daily stock snapshots**.
- Reconcile stock as a **boundary observation** for asset/measure, not independent contradictory opening and closing overrides. One effective stock sign-off for boundary B is closing for the period ending at B and opening for the next period starting at B. Direct opening declarations, acquisitions and first-ever stock need an exception/carry policy. Entered stock changes the accounting view, never the operational ledger.

### 5.3 Multiple reconciliation stages without double counting

A movement override is a period total and cannot safely be spread over constituent days. Recommended initial rule: permit records for any supported stage and retain all history, but maintain an **effective non-overlapping set per exact accounting identity + metric + measure**. On signing off an interval overlapping an effective sign-off for the same key:

1. Show all conflicts, covered dates, values, actors and downstream impacts; never silently pick one.
2. A separately authorized user may atomically **replace/supersede all overlapping effective records** with the new interval, with reason and links. Otherwise reject sign-off. Existing versions remain immutable and visible. Adjacent intervals may coexist.
3. When a query fully contains effective intervals, use each signed-off total exactly once and captured totals for uncovered dates. Mark `mixed/provisional` where any day is uncovered; expose the breakdown.
4. When a query cuts through an effective aggregate (e.g. daily inside an effective monthly total), **do not allocate or present the day as final**. Show captured/provisional evidence, identify the covering sign-off, and return `unallocatable_period`. The whole-month query returns the signed-off total. Daily finalized values beneath a monthly override require a separately designed explicit, sum-validated and signed-off allocation.
5. A new daily sign-off inside an effective month must explicitly supersede the entire monthly interval. Other days revert to captured/provisional unless independently signed off; warn before confirmation. A monthly sign-off can replace daily sign-offs, which remain auditable but are not simultaneously added. This permits reconciliation at any stage with explicit consequences.

Example: daily days 1–7 total 700. A weekly entered 710 requires superseding those seven records; week result is 710, not 1,410. Day 3 is provisional, not 101.43 or the old daily sign-off. Signing day 3 later requires replacing the week, and days 1–2 and 4–7 become provisional. Crossing intervals are similarly replaced, not partially overwritten. Different metrics, assets and measures have independent keys.

A location total is derived from configured leaf accounting identities. Allow sign-off at an explicitly configured leaf (stream or asset); do not layer a second location aggregate override over the same leaves without a separately modeled replacement workflow. Stocks use unique **boundary points** rather than interval overlap. Define expected leaves and product policy effective dates before calling a location total final.

### 5.4 Resolving final versus captured

Implement one service returning `{captured, effective, value_source, coverage, evidence, warnings}`. For movements use interval coverage; for stock use the matching effective boundary sign-off, otherwise the operational boundary snapshot. Preview always shows captured baseline separately. An entered value, including zero, becomes effective only upon sign-off. Reports expose source, sign-off reference, scope and status; incomplete input/mapping is not labeled fully final.

**Source changes after sign-off:** retain the signed-off value and frozen evidence as the recorded final decision, but label it `stale — review required` if an eligible source, predecessor snapshot, mapping, day setting, asset/product policy or calculation version changes. Show the changes and effect; never silently overwrite the decision or pretend it reflects the new source. Allow authorized replacement/revocation with reason. A fresh version can be signed off; history remains available. Reports display stale/incomplete flags and may refuse certified export subject to owner policy. Do not block operational corrections because a reconciliation exists.

Fingerprint the **complete eligible source set**, IDs, values/statuses, boundaries and relevant predecessor/snapshot evidence, not just selected IDs (late inserts otherwise go undetected). Include policy and calculation versions. Re-evaluate at sign-off and when serving accounting results, or use reliable invalidation plus verification. Initially compute on read within bounded indexed scopes; caching is safe only if invalidation covers inserts, corrections, reversals, rebuilds and configuration changes. No existing transaction-write hooks are assumed.

## 6. Draining: water volume without contaminating hydrocarbon accounting

### 6.1 Calculation and pairing

For a tank `DRAINING` / `OUT` event with usable saved evidence:

```
water_drained_observed_bbl = water_before_observed_bbl - water_after_observed_bbl
```

Use the saved `tank_gauging_payload.calculated.freeWaterBbl` after draining and the appropriate **immediately preceding eligible gauging for the same location and tank** for before. Preserve both ticket/ledger IDs, local timestamps, accounting dates, raw water volumes, calibration metadata where available, calculation version and units. Compare chronological evidence even when the predecessor is on an earlier accounting day; attribute drain to the after ticket's accounting date. If explicit before/after evidence is introduced, define and validate its priority rather than silently pairing both forms.

- A water dip in cm is **not** a volume; use saved calibrated free-water volume or specifically validated calibration interpolation recording chart/version. Do not retroactively recalculate with today's chart without explicit, auditable review.
- Require both values finite, present and compatible; actual zero is valid. If after > before, timestamps are ambiguous, source is missing/on hold, or an intervening operation makes attribution uncertain, return exception / `null`, not absolute value or silently clamped zero. Explain the predecessor. A first reading cannot create a defensible before value.
- Multiple drains pair sequentially, including the immediately previous non-drain snapshot when appropriate. Delayed approval, revoked source or rebuilt ledger can change predecessor selection: include it in the stale fingerprint.
- Tank payload captures `freeWaterBbl` only when gauging calculations succeeded; inspect actual legacy rows for reliability. If historical before/after water is unavailable, do not manufacture a result. An optional authorized, separate audited exception/entered observed-water quantity needs reason and evidence and must not overwrite the ticket.
- **Future water-only capture:** the existing Tank Gauging layout validates hydrocarbon inputs and the tank-ledger creation path rejects missing/zero hydrocarbon stock. For sites that record only draining, add an opt-in dedicated water-drain operation layout/payload with tank, location, before/after water volumes (or dips with saved calibration provenance), measurement times, unit and operation code. It must not require API, VCF, GSV, NSV, temperature or hydrocarbon mass. Save and approve it through the existing transaction workflow, but explicitly route this new layout away from hydrocarbon tank-ledger creation; consume its approved payload through a separate water adapter. Never create a fake zero-hydrocarbon snapshot. Ensure an explicitly paired drain ticket and any paired-gauging interpretation of the same physical drain are mutually exclusive in accounting. Rejected/held tickets are excluded. Existing layouts and approval behavior remain unchanged. This needs owner approval and coordinated template, entry UI, validation, approval-routing, adapter and report changes; existing historical tickets are not rewritten.

### 6.2 Material-balance semantics

Add an explicitly identified water column/measure (`Water drained, observed bbl`, or m³ with a documented volume-only factor). It may sit beside NSV/GSV/LT/MT hydrocarbon columns but needs its **own unit in every UI header, API column metadata, print/export and analytics visual**. Current dynamic responses assume one unit, so expand schemas/frontend mapping additively or serve a versioned endpoint. Pure water volume is not NSV/GSV and has no LT/MT without approved water-density policy. No API, VCF, GSV, NSV, Table 11 or BS&W calculation is applied to the drain itself.

Default: water drain is **informational in hydrocarbon NSV/GSV book balance**, because current GOV already excludes free water. Subtracting water again can create a false hydrocarbon loss. If the owner wants a total-liquid observed-volume balance, implement a separately labeled balance with compatible TOV/opening/closing and water flows; never subtract water BBL from hydrocarbon mass. Keep existing hydrocarbon movement columns labeled as such and expose corrected water beside them, rather than relabeling water as `draining_nsv_bbl`. Existing numbers remain in raw/legacy mode; corrected water must be visible in the requested material-balance experience after rollout.

Example: before free water 125.000 bbl, after 92.000 bbl → **33.000 observed bbl drained** even if NSV is unchanged. If after is 130.000, show an exception, not `-5`, `5`, or `0`. Water is not automatically a 33-bbl NSV dispatch.

## 7. Proposed additive data model

Names are illustrative; use migrations reviewed for actual PostgreSQL deployment. Keep source foreign keys restrictive or nullable with immutable source identifiers/snapshots as appropriate; do not cascade-delete signed-off history. Include `location_code` on any reportable child or deny generic reporting and join through a scoped parent.

| Entity | Purpose / key fields |
|---|---|
| `reconciliation_source_policies` + versioned mapping rows | Location, effective range, source family, operation/template/asset/stream selectors, accounting identity, role, product/measure, measurement group/authority, excluded/internal flags; lifecycle and author. Freeze version/hash at sign-off. Constraints/locks must prevent active effective-date overlap for a selector and reject canonical-code collisions. |
| `reconciliation_runs` | ID, location, period type/start/end-exclusive, requested scope, policy version, captured fingerprint, status (`DRAFT`, `SUBMITTED`, `SIGNED_OFF`, `REJECTED`, `WITHDRAWN`, `SUPERSEDED` as applicable), revision, creator/updater/timestamps and comments. A run is a workflow container; its state alone does not imply every line is signed off. |
| `reconciliation_lines` | Run + accounting leaf + product identity + metric + measure + interval or stock boundary; captured quantity/availability, decision (`ACCEPT_CAPTURED` or `ENTER_VALUE`), entered quantity, final quantity, reason, completeness flags and source fingerprint. Separate captured/entered/effective fields; never select via truthiness. Stock line refers to one asset/boundary. |
| `reconciliation_evidence` | Source family, transaction/ledger/value IDs, sub-identity (meter stream or tank), captured values/metadata, predecessor for snapshots/drains, role, inclusion/exclusion reason, source version/hash and relevant payload/calibration references. Snapshot minimally necessary information, not every sensitive payload. Retain evidence after source correction. |
| `reconciliation_decisions` / events | Append-only transitions, decision/actor/user ID + display, UTC timestamp, reason, old/new value, evidence fingerprint, approval and replacement links. Also record `AuditLog` in the same transaction. |
| `reconciliation_effective_coverage` | Current pointer/index for non-overlapping signed-off movement intervals or unique stock boundary values; points to immutable decision/line. PostgreSQL exclusion constraint or equivalent transactional locking for intervals and unique stock-boundary constraint. Normalize identity into non-null key; PostgreSQL NULL uniqueness must not admit duplicates. |

The effective pointer can instead be rigorously constrained line status, but the invariant must hold across workers. A PostgreSQL `daterange(start,end,'[)')` exclusion constraint keyed by normalized identity/metric/measure with `&&` is one option; verify extension/privileges and migration strategy rather than assuming `btree_gist` exists. Alternatively use a locked parent-key row plus overlap check and DB-enforced serialization, including races for a first key. Stock boundary needs a distinct unique key. Normalize case/whitespace without conflating distinct raw source identities.

Migration is additive/idempotent; new constraints/indexes need a versioned upgrade path in addition to `create_all` (which does not alter existing tables). No startup backfill or existing-ledger/payload modification. Seed new permissions without automatically granting ordinary roles. Initially add new domain tables to Report Builder's deny list, including relationships and JSON discovery, until explicit scoped reporting and permission checks exist. Review backup/restore validation allowlist (`routers/backup_restore.py:521`) and include new tables after adoption.

## 8. Source adapters and API design

### 8.1 Read-only adapter contract

Implement `backend/app/services/reconciliation_sources/` (or equivalent) returning immutable normalized evidence, not mutating SQLAlchemy ledger objects:

```
source_key, transaction_id, ledger_id/subkey, location, asset, product,
operation_datetime_local, accounting_date, source_status,
role_candidates, measures {measure_code: Decimal | null},
source_payload_version, data_quality_flags, source_fingerprint
```

- **Tank adapter:** read approved, active, non-held tank ledger rows and approved transaction/payload; reuse operation datetime/day resolver and code normalization without the ORM-mutating hydration path. Capture predecessors as evidence. Detect approved tank tickets lacking a ledger or payload and report coverage gaps, not zero. Preserve established non-drain movement amounts and snapshot-delta provenance; do not recalculate in place.
- **Flowmeter adapter:** read approved `Meter Reading` tickets and `OperationTransactionValue` with batched queries, using saved payload and payload-first accounting date/time. Support documented v2 and validated legacy `flowmeter_payload`/`meter_payload` variants, `calculated.gsv_bbl` / `nsv_bbl` and meter drill-through. Validate missing/invalid payload/measure, stream identity, negative deltas, rollovers, overlapping reading intervals and duplicate meters; no `max(...,0)` concealment. Examine historical payloads before promising legacy support. The existing records endpoint does not necessarily exclude correction holds, so check status and holds explicitly. No 2,000-row truncation.
- **Other assets:** inventory Stock Movement/Vessel Cycle, multi-tank and FSO/Shuttle payload schemas. Add an adapter only after proving that the source is a stock snapshot or eligible movement with reliable time/product/measure and approved classification. Show unsupported layouts as coverage gaps. Do not force multi-tank vessel entries into the tank ledger; avoid depending on unverified fields in the multi-tank vessel branch of `operation_transactions.py`.
- Correction-hold, reversed or cancelled sources are not eligible. Revalidate underlying transactions even if derived ledger status appears active. Use own-location scope for accounting writes/results and existing party rule only for cross-location ticket links; party status does not grant another location's sign-off authority. Redact out-of-scope drill-through details.
- Query every eligible source in scope, batch payloads, index `(location, asset, accounting_date/operation_date, status)` where appropriate, seek predecessor per asset, and paginate **display only**, never calculations. Large intervals should return an explicit error/background job, never a silently truncated total. Keep reads consistent and validate bounded inputs.

### 8.2 API contract (proposed)

Under `/reconciliations`:

- `GET /reference-data` / `/policies` and scoped `POST/PUT` for versioned policy; `GET /coverage` reports eligible, unmapped, ambiguous, unsupported and missing evidence.
- `POST /preview`: period, location, metrics, leaf scope, measure; returns boundaries, captured quantities, completeness, eligible/excluded evidence, overlap conflicts, current coverage and fingerprint. No operational writes; display pagination does not change totals.
- `POST /runs`, `GET /runs`, `GET /runs/{id}`, `PUT /runs/{id}/lines`: create/view/update draft using optimistic revision and `ACCEPT_CAPTURED` / `ENTER_VALUE` (zero allowed; override reason mandatory). Batch updates atomic or per-line errors without partial sign-off.
- `POST /runs/{id}/submit`, `/sign-off`, `/reject`, `/withdraw`, and `/supersede` (or explicit replace-and-sign-off). Backend checks permission, own-location scope, transition, evidence completeness, overlapping coverage, fingerprint/revision and comments. Response includes old/new coverage effects. Idempotency key prevents duplicate submission; changed revision/baseline returns 409 with refreshed comparison.
- `GET /accounting-values`: location, identity, metric/measure and interval/boundary; returns captured/effective breakdown, coverage, source references, stale/unallocatable flags. Common contract for new consumers; mode explicitly `captured` or `accounting`.

Create sign-off/coverage and audit records in one DB transaction, lock affected normalized keys in deterministic order, and write immutable decision + effective pointer atomically. Recheck the complete eligible evidence set under a consistent snapshot before commit. Legacy operation writes do not acquire reconciliation locks: a source can still change immediately after the snapshot. Detect stale fingerprints on read (or implement proven invalidation). Do not claim locking reconciliation rows freezes operations. Never fail/block existing operation approval as a side effect of a reconciliation notification.

### 8.3 RBAC and workflow

Add explicit catalog permissions such as `View Reconciliation`, `Create Reconciliation`, `Edit Reconciliation`, `Submit Reconciliation`, `Sign Off Reconciliation`, `Reject Reconciliation`, `Withdraw Reconciliation`, `Replace Reconciliation`, `View Reconciliation Policy`, `Edit Reconciliation Policy`, and `View Reconciled Accounting Report`. Sign-off/replace differ from editing and operation approval. The owner must decide maker/checker separation and whether assignment via `OperationTask`/`OperationWorkflowPolicy` is needed. The existing task model is transaction-oriented; do not attach a fake transaction ID or reuse transaction approvals unmodified. Start with a separate reconciliation workflow/events; add real task integration later if needed.

Server checks every endpoint and location, including exports and drill-through; frontend hides and guards actions via `PermissionGuard` / `usePermissions`. Separate permissions for entered override and accepting captured are optional. Audit policy changes, drafts, sign-off, rejection, replacement, withdrawal and export with IDs, old/new decision, scope, actor, reason and fingerprint. Store history and audit transactionally; browser logging is not the authoritative audit.

## 9. Reporting and frontend integration

### 9.1 User experience

Add top-navigation entries for **Reconciliation Configuration**, **Production Reconciliation**, **Dispatch Reconciliation**, **Stock Reconciliation** and **Accounting Summary**, sharing components/tabs where useful. Guard routes. User chooses location, period, product/accounting identity, measure and optionally asset; display inclusive dates and location cutoff.

Each movement page shows captured total, eligible ticket count, tank-code/meter-stream breakdown, comparison/mapping coverage, current effective value, variance, `Accept captured` and `Enter reconciled value`, reason, status and history. Link to existing transaction register when authorized. Show duplicate-source/unmapped warnings before sign-off. Stock shows one row per expected asset with previous closing/opening, selected latest closing, source/date, carry/staleness, captured vs entered, variance and missing evidence; derive location total from complete compatible assets. Explicitly show when weekly/monthly coverage prevents a daily final value.

Provide draft, submit/reject/sign-off and replace confirmation dialogs; no outside-click close. Follow `frontend/DESIGN_SYSTEM.md`: tokenized light/dark UI, top navigation, 20/50/100 pagination, quick/advanced filters, separate date/date-range controls, inline feedback, server + UI audit, CSV/XLSX/PDF export, Company Report Profile selection before print. Bulk upload only for safely validated drafts/configuration where meaningful; never sign off implicitly. Read-only summaries export only. Totals cover complete scope, not merely visible page/filter unless labeled.

### 9.2 Existing report compatibility

- Keep operational Material Balance default and response fields stable until an owner-approved switch. Add explicit `Captured` / `Accounting` selector or versioned accounting endpoint behind a location feature flag defaulting **off**. In accounting mode resolve at leaf level before aggregation. Show signed-off/captured/provisional/stale coverage and per-column measure; no silent historical-number switch.
- If production corresponds to some but not all receipt codes in a dynamic column, a column-level override is ambiguous. Extend accounting projection with explicit column-to-role/leaf mapping and contributing source IDs; reject or show a non-final warning when a split cannot be established. Never apply an entire production sign-off to all receipts or count it again as receipt. Retain raw template view unchanged.
- Update both `/reports/material-balance-report` and `/tank-stock-ledger/material-balance-report`, plus `analytics_engine.py` material-balance source, to use a shared versioned projection when accounting mode is enabled. Do not change FSO Material Balance or other reports automatically. Snapshot first/last stock per asset; sum only non-overlapping movement intervals. Avoid existing double-mapped-column consolidation; check formula eligibility once per source.
- Add water metadata/column via additive `schemas.py:1537` response or new endpoint, and update `frontend/src/api/materialBalanceReportApi.js`, page exports, print and Analytics metadata. Legacy unit remains unchanged; water is independently labeled.
- Offer a dedicated secured accounting dataset after explicit scope/permission enforcement. Generic Report Builder tables remain labeled raw/operational, not final accounting. Prevent `report_catalog` auto-discovery of policy/evidence/history until access is modeled. Document report-location versus operational-location scope for each endpoint; never widen either.

## 10. Phased implementation and file-level map

**Gate 0 — owner approval and read-only discovery**
- Approve backend/schema exception and business decisions (§14). Inventory real location settings, tank operation codes and normalized collisions, templates/mappings, stock assets and historical assignments, tank water payload coverage/predecessor gaps, meter schemas/streams, missing ledgers, correction holds, duplicate measurement points, products and reports. Use read-only queries with location scope, aggregate counts and sanitized examples. Inspect `pre_v11.dump` only in an isolated environment if authorized; never restore over an application database. Record representative material-balance outputs and approved transaction/ledger counts. No data repair.

**Phase 1 — model and policy foundation (feature off)**
- `backend/app/models.py`, `utils/db_migrations.py`, `main.py`: additive policy, workflow, evidence, coverage and event tables/constraints/indexes; explicit upgrade helpers and router registration. No edits to existing columns or startup backfill.
- `backend/app/schemas.py`: typed requests/responses with decimal strings and measure/coverage flags; reject invalid periods/unknown identities.
- New policy/source/period services + router; `utils/default_permissions.py` and seed path for permissions; deny unsafe generic catalog discovery in `services/report_catalog.py`.
- UI policy page, API client, guarded route/navigation and help. Flags prevent accounting substitution.

**Phase 2 — read-only evidence and draining preview**
- Tank and meter adapters, stock/boundary selector, mapping validation, completeness diagnostics and water pair calculation. Reuse date/code primitives without ledger rebuild or persisting hydrated ORM mutations. Preview and drill-through retain raw and derived amounts.
- If approved, introduce the opt-in water-only operation layout/payload, approval routing and separate water adapter described in §6.1; update `routers/operation_templates.py`, `routers/operation_entries.py`, `routers/operation_transactions.py`, relevant schemas, `frontend/src/pages/OperationEntry.jsx` and a dedicated layout component. Keep the existing gauging path unchanged and prevent duplicate drain capture.
- Update/introduce versioned material-balance response for explicitly labeled observed-water column; integrate both material-balance endpoints and analytics in a coordinated release. Keep hydrocarbon movement data unchanged. Missing historical water is unavailable, not zero. Document changed presentation/export/formula policy.

**Phase 3 — reconciliation workflow and resolver**
- Workflow, permissions, atomic sign-off, immutable events/evidence, effective non-overlap/stock-boundary pointer and stale detection. Production, dispatch and stock UIs use preview/run APIs. Captured-only and accounting modes remain separate. Accept captured and entered override (including zero) for supported metrics.
- Interval coverage/conflict handling, partial-period warnings and shared accounting resolver. Enforce policy/evidence checks server-side. Record revision IDs and fingerprints.

**Phase 4 — accounting reporting and controlled adoption**
- Accounting Summary and explicit accounting mode for material balance; resolve stock per asset, apply signed-off movement values per leaf once, propagate provenance/coverage to UI, export, print and analytics. Report-builder access deliberately scoped rather than automatically exposed. Book Data and raw reports remain unchanged.
- Side-by-side comparison with captured reports and operator-maintained records at a pilot location. Enable per location only after business sign-off; log activation and publish compatibility notes.

**Phase 5 — operating model and later adapters**
- Expand asset families only after sample-data validation, mapping and end-to-end review. Allocation, maker/checker task integration, fiscal/custom calendars, alerts or ERP/Book Stock integration require separate approval. Monitor performance, exceptions, stale sign-offs and unresolved mappings.

## 11. Verification plan — no pytest or GitHub checks

The request prohibits pytest and GitHub checks; do not run them. The following are **planned acceptance checks**, not results from this study. After approval, use isolated throwaway database scripts, targeted API/manual walkthroughs and relevant non-pytest frontend scripts where safe; never run destructive probes on production.

| Scenario | Expected result |
|---|---|
| Mixed receipts | WELL=100 production, pipeline=40 other receipt. Production 100, other receipt 40, total inbound 140, never 240. All-receipt-as-production works; a new unmapped receipt warns. |
| Tank/meter same movement | Tank 100 and meter 101 for one measurement group: one authority contributes; other is comparison, not total 201. Ambiguity blocks sign-off. |
| Sign-off choices | Accept captured 100 → final 100; enter 105 → captured 100, final 105, variance +5 and reason; enter 0 → final 0, not fallback 100. Draft/rejected → captured/provisional only. |
| Weekly/monthly overlap | Seven signed days total 700; weekly 710 only after explicit supersession. Whole week 710; day 3 receives no invented allocation; subsequent daily replacement warns remaining days are provisional. Check crossing/adjacent ranges, idempotency and concurrent approvers. |
| Two assets / no recent reading | Tank A closing 300 and B 200 at different times/dates → location 500, with each source. No B close in period → previous close flagged carried; genuinely missing B → incomplete total, not zero. Check same-time tie, zero stock, explicit opening disagreement, deactivated/transferred assets and product change. |
| Accounting day | 06:00 and 06:01 around cutoff, week/year boundary, month/quarter/year end, missing time/setting, policy transitions and local timezone/DST examples. Evidence and boundaries are reproducible. |
| Water drain | Free water 125 → 92 gives 33 observed bbl with both sources; missing predecessor or after > before → unavailable exception. Multi-drain and cross-day predecessor; no API/VCF/mass applied, no water subtraction from NSV by default. Correct unit in API/UI/CSV/XLSX/PDF/print/analytics. |
| Source lifecycle | Late ticket, correction hold, revocation, reapproval, ledger rebuild, changed day setting, source mapping/version or previous stock changes fingerprint and flags affected decision stale without altering it or blocking operations. Include newly inserted source not present in saved evidence. |
| Security | Creator without sign-off permission cannot sign off; unauthorized location cannot preview, drill, export or replace; party visibility does not grant reconciliation authority; generic catalog/joins do not expose evidence/history. Every action audited; transaction rolls back on failure. |
| Compatibility | Feature disabled: existing operations/approval, tank/vessel ledgers, both material-balance endpoints, raw reports, FSO, tracking and Book Data match baseline. Enabled: mode explicitly labeled and original ledger/payload rows unchanged. Repeated migration/startup and backup/restore work. |
| Scale / data quality | More than 2,000 meter tickets, many assets, multi-year ranges and concurrent workers: no truncation/double count; indexes/bounded jobs meet agreed latency; errors identify incomplete data. |

Useful non-pytest checks after implementation include focused Python scripts exercising pure adapter/resolver functions with synthetic fixtures, transaction-level PostgreSQL concurrency probes on an isolated database, frontend lint/build or focused existing `frontend/scripts/*.mjs`, and manual API/UI review. These are not a substitute for site-operator data reconciliation.

## 12. Deployment, rollback and operational safety

1. Take a verified backup using the existing workflow and validate restore on an isolated database. Confirm migration privileges, index build duration, storage and exclusion-constraint safety. Capture baseline reports and source counts.
2. Deploy additive schema/backend/UI with reconciliation and accounting mode disabled. Seed only new catalog permissions; administrators assign explicitly. No automatic source rewrite, rebuild or historical reconciliation/backfill.
3. Enable policy/preview at one location; validate mappings/exceptions against physical flows. Compare captured and prospective accounting totals side by side; inspect missing water and duplicated tank/meter sources. Resolve unexplained differences before sign-off.
4. Enable sign-off for authorized pilot users. Exercise a full daily, weekly and monthly lifecycle and verify supersession is auditable. Verify stale indicators after a controlled staging correction. Switch accounting consumers only with explicit owner approval.
5. Expand location by location with monitoring. Never call a provisional/stale/partially covered number certified final. Document stale reviews, lost source access, late corrections and missing data.
6. Rollback by disabling accounting projection/sign-off flags; existing operational transactions continue on untouched tables. Preserve reconciliation tables/history for audit. Restore prior code only after checking routes/permissions/backups; never delete sign-offs or evidence as a shortcut. Water-column rollout can be disabled independently; communicate that legacy draining hydrocarbon values do not represent observed water.

## 13. Risks and mitigations

- **False precision / historical payload gaps:** floats and missing water values. Preserve originals, use decimal in new calculations, show missing evidence; never infer volume from dip without auditable calibration.
- **Source/product ambiguity:** codes and free-text products change. Version effective policies, classify streams explicitly, block ambiguous sign-off, validate actual site data.
- **Changing history:** live hydration/rebuild use current data/settings. Freeze evidence and versions; compare the complete current set, including predecessors and late arrivals. Preserve decisions.
- **Overlapping overrides:** DB-level uniqueness/locking and explicit replacement protect concurrent sign-off; no implicit disaggregation or double count. Stock is a boundary, not a sum of observations.
- **Water/hydrocarbon mixing:** separate measures/formulas; require owner decision for total-liquid balance. No density/VCF without supported policy.
- **Leakage / inconsistent consumers:** deny auto-discovery until scoped; share resolver across both routes, analytics and exports. Generic report tables remain raw unless explicitly mapped.
- **Performance / races:** no capped API aggregation; batch reads, index scopes, bound workloads, stable order and transactional checks. Read-time stale detection is needed because source writes remain independent.
- **Legacy edge cases:** zero-as-missing, closing preference, duplicate mappings, ignored product filter, missing tank ledger on approval and multi-tank vessel handling are existing behavior. Treat as discovery/compatibility risks; do not silently repair or expand behavior under reconciliation.

## 14. Decisions needed before coding

1. **Backend/database exception:** authorize the additive backend, database and narrowly scoped report changes despite the recorded freeze? This plan does not itself authorize implementation.
2. **Period conflicts:** approve explicit supersession of overlapping effective movement periods and provisional daily results beneath an unallocatable weekly/monthly total? If daily values must remain final simultaneously, specify an allocation/sign-off rule.
3. **Stock boundaries:** is “latest closing stock” strictly CLOSING-category, or may latest non-closing gauging be a fallback? Is carry-forward acceptable, and may a first-day explicit opening replace prior closing? Define expected stock assets and missing-data tolerance.
4. **Draining basis:** report free-water before − after as observed bbl separately from NSV/GSV, excluding it from hydrocarbon book closing by default? If a water/total-liquid balance is needed, specify compatible opening/closing and units.
5. **Measurement authority:** per location, which receipt codes count as production and which are transfers/other receipts? Which tank/meter streams measure the same physical movements, and which is authoritative? Any special dispatch direction or stream boundaries?
6. **Product/measure:** is accounting product-segregated, and what mapping/master replaces optional free-text `product_name`? Which measures are required, and may a user override when source measure is missing?
7. **Approval governance:** maker/checker separation, who can replace/revoke, reason/thresholds, early sign-off, stale-result certification/export and task assignment.
8. **Consumer cutover:** which reports use final accounting values and from when? Is captured default until each location is enabled? Must users see both historical “as signed off at the time” and today's effective view?
9. **Calendar:** confirm Monday–Sunday ISO weeks, calendar quarters/years, partial periods, local day settings, missing times and fiscal/DST needs.
10. **Additional asset families:** identify layouts truly representing stock/movements and provide representative approved examples so adapters can be validated without assuming every operation is a tank or meter.

## 15. Work performed for this plan

Inspected the repository structure, operational models and approval/correction paths, tank ledger and material-balance calculations, accounting-date logic, flowmeter payload/record path, stock/water calculations, vessel/Book Stock separation, reporting/analytics catalogs, permissions/audit, frontend navigation/report patterns, startup migrations and backup conventions. At the time of writing, this document was the only deliverable. Implementation followed under section 16 below; no pytest and no GitHub checks were run, as instructed.

## 16. Implementation record and owner decisions

Owner answers to section 14 (2026-12-09): (1) additive backend, database and narrowly scoped report changes authorised; (2) supersession of overlapping effective periods approved, with the sign-off rule and an adjustable sign-off timeline (days from the ticket-saved date) held in the frontend under Configurations; (3) stock closing may fall back to the latest non-closing gauging, carry-forward is acceptable, and a first-day explicit opening may replace the prior closing with a visible caution; (4) water density is always 1000, GOV = GSV = NSV for water, and observed free water is reported separately and excluded from the hydrocarbon book closing by default; (5) measurement authority is user-configurable per location; (6) accounting is product-segregated and every product input is a dropdown fed by a Configurations product master, with a user override when the source measure is missing; (7) maker/checker separation, replace/revoke authority, reasons, early sign-off, stale certification and task assignment per the recommendation; (8) users see both historical "as signed off at the time" and today's effective view under RBAC; (9) calendar dates/days but strictly accounting date and time; (10) adapters stay generic and are not limited to tank-gauging and flowmeter payloads.

Delivered (additive; existing operational tables, ledgers and payload rows are untouched):

- **Schema and startup:** `app/models_reconciliation.py` (policies, source mappings, runs, lines, evidence, decisions, coverage, sign-off events) created by `ensure_reconciliation_infrastructure()` in `app/utils/db_migrations.py`; `Product` master table; permissions `Product Master`, `Reconciliation Configuration`, `Reconciliation`, `Reconciled Accounting Report` seeded in `default_permissions.py`; both routers registered in `main.py`.
- **Adapters:** `app/services/reconciliation_sources/` with a common `SourceRow` contract and registry covering tank ledger, meter records, vessel operations and a generic payload family; new layouts are registered without changing the resolver.
- **Service layer:** `reconciliation_periods.py` (ISO week, month, quarter, year, custom half-open periods), `reconciliation_water.py` (free water before − after, density 1000, GOV = GSV = NSV, exceptions stay `null`), `reconciliation_service.py` (policy resolution, classification, duplicates, stock boundary selection with carry-forward/fallback/first-day override, fingerprint) and `reconciliation_workflow.py` (state machine, maker/checker, stale detection, overlap supersession, coverage rows, `resolve_accounting_values`).
- **API:** `/products` (`/options` for dropdowns) and `/reconciliations` (`/reference-data`, `/policies`, `/preview`, `/coverage`, `/water-drains`, `/accounting-values`, `/runs` with line update, submit, sign-off, reject, withdraw and supersede, `/effective-coverage`). Errors are `{message, code, details}` with `policy_overlap` and `overlap_conflict` returning 409.
- **Reports:** both material-balance endpoints carry a separate `water` section controlled by `include_water`; the observed-water measure is never mixed into hydrocarbon NSV/GSV/LT/MT.
- **Frontend:** Product Master and Reconciliation Configuration under Configurations (timeline presets 30–180 days), Production / Dispatch / Stock reconciliation workbenches and the Reconciled Accounting Summary under Operations/Reporting, product dropdowns on Operation Entry, bulk import defaults, Movement Mapping and the Out-Turn, Tank Operation and Tank Stock filters. The summary page shows today's effective view (line values, day-by-day coverage matrix, water) beside the signed-off history, including superseded runs and their frozen lines.

**Verification performed (no pytest, no GitHub checks):** isolated SQLite harnesses exercising adapters, water pairing and conversions, period maths, stock boundaries, classification and duplicate detection; a full transaction-level end-to-end run (preview → run → line decision → submit → maker/checker → sign-off → supersede of an overlapping week → day-2 `UNALLOCATABLE` inside the signed week → zero close preserved as `0.0 FINAL`); a flowmeter payload check; a policy-overlap check returning 409 `policy_overlap`; `npm run build` and ESLint on the new frontend files.

**Still open before pilot:** site-specific source mappings and expected stock assets per location, pilot side-by-side comparison against operator records, and performance validation on production-sized data.
