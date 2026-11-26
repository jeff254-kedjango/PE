# twin/inventory — M4 county-wide building inventory

Batch pipeline (DuckDB over GeoParquet, ADR-0001) that turns the acquired footprint sources into a
traceable, multi-source **candidate** inventory for Nairobi, Nakuru and Mombasa counties, plus the
05 §6.1 quality assessor. It writes files only — no database server, no permanent identity (M5).

Design, schemas, contracts, evidence: `docs/insar-city-digital-twin/10-m4-building-inventory.md`.

| Module | Purpose |
|---|---|
| `config.py` | counties, source registry (source id, catalogue ref, licence record), parameters — all PROVISIONAL / PROPOSED |
| `raw.py` | read-only view of the acquisition: snapshot, manifest checksums, independent OSM / boundary evidence, PBF header, quadkeys |
| `ingest.py` | boundaries and processing extent (ADR-0012 union), per-source staging, geometry normalisation, county membership, accounting |
| `matching.py` | cross-source pairs and features (04 §3.3), rule-based confidence, duplicate / merge / conflict flags, run-scoped candidates, H3 frame |
| `reports.py` | accounting, coverage (three dimensions kept apart), geometry validation, matching diagnostics, licensing, performance |
| `quality.py` | reference-data contract `pe-m4-reference-sample/1`, the §6.1 metrics and statuses, the reviewers' sample design |
| `assignment.py` | exact one-to-one candidate–reference assignment for the assessment (R2): maximum cardinality, then total IoU, then total distance, then ids |
| `pipeline.py` | stages, resume, deterministic exports, run manifest, run comparison |

## Environment

The twin virtualenv (`ci/constraints/twin.txt`, which pins `duckdb`). DuckDB's `spatial` and `h3`
extensions are fetched from DuckDB's extension repository on first use and cached per user; their
versions are part of every run's identity.

```bash
source ci/lib.sh && pe_setup_venv twin        # once: creates .ci-work/venvs/twin from the lock
```

## Commands (from the repository root)

`PE` must be importable, as for every twin tool: `PYTHONPATH=..` works when the checkout directory is
named `PE`.

```bash
PY=.ci-work/venvs/twin/bin/python; export PYTHONPATH=..
OUT=~/.local/share/pe-m4-derived-<your-unique-suffix>        # never inside the raw acquisition

$PY -m PE.twin.inventory verify-sources [--gzip]              # recalculate and compare raw checksums (read-only)
$PY -m PE.twin.inventory run --out-root "$OUT"                # full three-county run → prints RUN_DIR=…
$PY -m PE.twin.inventory run --out-root "$OUT" --resume RUN_DIR   # continue a failed execution
$PY -m PE.twin.inventory summary RUN_DIR [--county nairobi | --report coverage]
$PY -m PE.twin.inventory sample-design RUN_DIR --seed SEED    # H3 res-9 cells for the reviewers
$PY -m PE.twin.inventory assess RUN_DIR [--reference REF_DIR] # 05 §6.1; without --reference → NOT_VERIFIED
$PY -m PE.twin.inventory compare RUN_DIR_A RUN_DIR_B          # reproducibility of two executions
```

Raw data: `$PE_M4_DATA_ROOT` or `~/.local/share/pe-m4-building-inventory` (never written to; a run
fails if any raw file differs after it). Cross-check boundary: the M3 OCHA COD-AB acquisition when
present (`--no-crosscheck-boundary` to run on geoBoundaries alone, recorded as a limitation).

## Rules the code enforces

- Every input record is `included`, `excluded` with a reason, outside the extent, a counted exact
  duplicate, or a counted same-key variant; a run with one unaccounted record fails — checked twice,
  from the bucket counts and from the per-occurrence table.
- A file whose SHA-256 differs from the acquisition manifest is never ingested.
- Source geometry is kept verbatim next to the normalised geometry; unknown values stay NULL.
- Nothing is merged: candidates are run-scoped groupings of source footprints, and anything short of
  an unambiguous one-per-source agreement is labelled for review.
- An execution never overwrites another; equal inputs + versions give the same `processing_run_id`
  and the same rows.
- Quality statuses are PASS / FAIL only on a sufficient, independent, approved reference sample.
  No reference → NOT_VERIFIED; contract violation → BLOCKED; artificial fixture → NOT_VERIFIED.

## Remediation R1 (pipeline 1.1.0, `pe-m4-inventory/2`, `pe-m4-quality-assessment/2`)

R1 strengthens the 1.0.0 baseline without changing its candidate-grouping logic (full-clique safeguard,
conservative labelling, run-scoped `candidate_id`), its thresholds, or any licensing statement. Every
threshold introduced below is **PROPOSED**; nothing here is an owner decision.

### A. Source occurrences and attribute conflicts (`ingest.py`)

- **Occurrence = one accepted input row.** Every Google CSV row / Microsoft GeoJSON line / OSM element
  that passes the bbox prefilter is kept in `inventory/source_occurrences/source=<s>/occurrences.parquet`
  with `source_file`, `source_file_sha256` (of *its own* file), `source_tile_id`, a locator
  (`csv_data_row:<n>` — 1-based data row, header excluded; `geojsonl_line:<n>` — 1-based physical line,
  blank lines numbered but not records; `osm_element:way/<id>` | `relation/<id>`), `record_sha256`
  (Google: SHA-256 of the JSON array of the six raw fields; Microsoft: of the raw line), its own parsed
  attribute values, `occurrence_role` and the `record_disposition` of the record it belongs to. Locators
  come from DuckDB's `WITH ORDINALITY`, verified exact under multi-threaded scans of plain and gzip CSV.
- **Footprint key** (unchanged, so `footprint_id`s are reproducible): Google = full plus code + WKT (the
  plus code is an attribute, never a key by itself — records sharing one with different geometry are
  separate footprints, `source_native_id_unique = false`); Microsoft = GeoJSON geometry (unparseable
  lines: the whole line); OSM = the element.
- **Roles** (ordered by `source_file`, then locator — deterministic): `primary` (its file is the
  footprint's `source_file`), `exact_duplicate_in_source` (same `record_sha256` as an earlier occurrence;
  `duplicate_of` names the first one, in the same or another file), `variant_of_footprint_in_source`
  (same key, not byte-identical).
- **No arbitrary choice.** `any_value` is gone from ingestion. A footprint attribute
  (`source_confidence`, `source_area_m2`, `source_height_m`) is the value *all* occurrences agree on
  (NULL counts as a value); otherwise it is NULL on the footprint, the attribute is listed in
  `source_attribute_conflicts`, every distinct value is in `source_attribute_values` (JSON), the footprint
  gets the QA flag `source_attribute_conflict` and its candidate the review reason
  `source_attribute_conflict` (`review_required`). Provider centroid (Google lat/lon) and Microsoft
  `properties` are compared too. Each value stays on its occurrence row.
- **Cross-file duplicates** keep every contributing file: `source_files`, `source_file_count`, QA flag
  `occurs_in_multiple_source_files`, and one occurrence row per file.
- **Accounting.** `rows_read = outside_processing_extent + exact_duplicate_in_source +
  variant_of_footprint_in_source + excluded_with_reason + included`, per file; the surplus copy is
  counted to *its own* file. `reconcile()` recomputes every bucket from the occurrence table and fails
  the run on any difference (`by_file[].occurrence_reconciliation`).

### B. OSM multipolygon relations (`ingest.stage_osm`, `_assemble_relations`)

Role-aware assembly in DuckDB spatial (GEOS; no new dependency): the way members of each role are
joined into rings (`ST_LineMerge`, so an outer split over several ways works); every inner ring becomes
a hole of the **smallest** outer ring that covers it; one outer → `POLYGON`, several → `MULTIPOLYGON`.
The assembled geometry must be valid **as built** — it is never repaired, because repairing would
re-interpret the rings. Every member way of a relation near the extent is fetched with all its nodes.
Exclusion reasons, first applicable wins (`ingest.OSM_RELATION_REASONS`):
`osm_relation_type_unsupported`, `osm_relation_member_type_unsupported` (node / relation member),
`osm_relation_member_role_unsupported` (anything but `outer`/`inner`, **including the empty role** — no
guess), `osm_relation_member_missing` (way absent from the extract), `osm_missing_nodes`,
`osm_relation_no_outer_member`, `osm_relation_ring_not_closed`, `osm_relation_inner_ring_outside_outer`,
`osm_relation_geometry_invalid` (e.g. a nested ring tagged `outer`, which an even-odd build would have
turned into a hole), `osm_relation_unbuildable`. Outputs: `diagnostics/osm_relations.parquet` (status,
ring / polygon / hole counts), `diagnostics/osm_relation_members.parquet` (every member: type, ref, role,
node counts, status), `source_members` (JSON) on the footprint or rejected record, relation tags incl.
`type`, and a summary in `reports/geometry-validation.json → osm_relations`. Element accounting is
re-read from the PBF by a separate query and every member of every staged relation must have exactly
one status row (stage result `reconciliation`); the test suite additionally reconciles against the
fixture's own element list. Limitation: both counts use the same reader (`ST_ReadOSM`).

### C. Reference quality measurement (`quality.py`)

- **Matching** (`MATCHING_STRATEGY` in every report): pairs with IoU ≥ 0.5 are eligible; R1 used a greedy
  one-to-one assignment taking them in the order IoU ↓ (rounded 1e-9), centroid distance ↑ (rounded
  1e-6 m), `reference_building_id` ↑, `candidate_id` ↑, accepting a pair only if neither end is used.
  **Superseded by R2 (below)**: greedy is deterministic but not a maximum-cardinality assignment. The
  definitions are unchanged: precision = one-to-one matched candidates ÷ candidates; recall = matched
  references ÷ references; the accepted pairs are listed in `one_to_one_matches`;
  `candidates_eligible_but_not_assigned` and `references_with_several_eligible_candidates` show competition.
- **Duplicate rate**: a candidate pair counts only when its IoU ≥ 0.5 **and** both candidates have
  IoU ≥ 0.5 with the *same* reference building (05 §6.1 "representing one structure"). Overlapping
  pairs without a shared reference are reported (`overlapping_pairs_without_shared_reference`), not
  counted.
- **Statistics**: medians (centroid offset, IoU) are the conventional median (mean of the two middle
  values for an even count); P90 stays nearest-rank (⌈0.9·n⌉-th value). Thresholds, Wilson intervals,
  status rules, approval and SHA-256 checks are unchanged.

### D. Reference-cell validation against the frame

The frame lookup keeps county, `stratum_provisional` and eligibility (`centre_in_baseline`) per cell.
A declared county or stratum that differs from the frame's is a **contract problem → BLOCKED** (never
re-labelled). A cell unknown to the frame, or known but not eligible, is listed in `unusable_cells` and
not measured. *Compatibility:* reference datasets that declared a stratum other than the frame's were
accepted before and are BLOCKED now; three existing tests that did so were corrected to declare the
frame's stratum.

### E. Shared-origin diagnostic (`matching.build_shared_origin`)

Cross-source pairs with IoU ≥ `shared_origin_min_iou` (0.98) and Hausdorff ≤
`shared_origin_max_hausdorff_m` (0.5 m) — both **PROPOSED**, set in `config.Params` or with
`run --shared-origin-min-iou / --shared-origin-max-hausdorff-m` — are written to
`diagnostics/shared_origin_pairs.parquet` with both records' ids, files and locators, IoU, Hausdorff,
vertex counts and whether the normalised geometries are identical. This is *geometric similarity only*:
it neither proves copying nor establishes lineage. Nothing is merged, deleted or regrouped; candidates
holding such a pair carry `source_corroboration = 'multi_source_qualified_suspected_shared_origin'`
(else `single_source` / `multi_source_no_shared_origin_signal`) and `shared_origin_links`, so they are
not read as independent corroboration without qualification. The thresholds are not matching or
quality thresholds.

### Output / schema changes (all additive except where noted)

| Where | Change |
|---|---|
| `source_footprints` | + `source_locator`, `source_record_sha256`, `source_files`, `source_file_count`, `exact_duplicate_occurrences`, `variant_occurrences`, `source_attribute_conflicts`, `source_attribute_values`, `source_members`; QA flag `exact_duplicate_rows_in_source` now means byte-identical copies only (+ `non_identical_rows_share_footprint_key`, `source_attribute_conflict`, `occurs_in_multiple_source_files`); a conflicting attribute is now NULL instead of an arbitrary value |
| `building_candidates` | + `shared_origin_links`, `source_corroboration`; review reason `source_attribute_conflict` |
| `rejected_records` | + `source_locator`, `source_files`, `source_attribute_conflicts`, `source_attribute_values`, `source_members` |
| new datasets | `inventory/source_occurrences/…`, `diagnostics/shared_origin_pairs.parquet`, `diagnostics/osm_relations.parquet`, `diagnostics/osm_relation_members.parquet` |
| accounting | new bucket `variant_of_footprint_in_source` (**breaking** for a consumer that checks the old 4-bucket rule → `pe-m4-inventory/2`) |
| OSM | relations formerly built by even-odd `ST_BuildArea` are now role-aware; relations with unsupported/empty roles, node members or invalid assemblies are excluded with a reason instead of built |
| assessment | one-to-one precision/recall, reference-aware duplicate rate, conventional medians (values not comparable with `/1`); stratum/county mismatches BLOCKED |
| identity | `footprint_id` formula unchanged except for Microsoft lines without parseable geometry (keyed by the whole line, not its first 300 characters); every `processing_run_id` changes (code + parameters) |

## Remediation R2 (pipeline 1.2.0, `pe-m4-inventory/2`, `pe-m4-quality-assessment/3`)

Two changes on top of R1 (`6fb9604`); every R1 guarantee above is kept. Nothing here is an owner decision
or an acceptance of M4: real-data reference QA and sign-off remain open.

### A. Exact reference matching (`assignment.py`, used by `quality.py`)

**Why greedy was insufficient.** Taking the best pair first can block two others:

| candidate | reference | IoU | centroid distance |
|---|---|---:|---:|
| C1 | R1 | 0.95 | 1.0 m |
| C1 | R2 | 0.90 | 2.0 m |
| C2 | R1 | 0.94 | 1.5 m |

Greedy accepts C1–R1 and must then refuse both other pairs: **one** match, C2 and R2 left over, although
C1–R2 + C2–R1 matches everything. Precision and recall were under-counted whenever this shape occurred.

**Objective.** Let E be the eligible pairs (IoU ≥ 0.5 — unchanged, `quality.MATCH_IOU`) between loaded
candidates and reference buildings, and let a *matching* M ⊆ E use every candidate and every reference at
most once. The selected M is the unique optimum of, in this order:

1. maximise |M| (cardinality);
2. maximise Σ IoU over M;
3. minimise Σ centroid distance over M;
4. identifiers: take the candidates in ascending `candidate_id` (string order, as in R1); of two tied
   matchings, the one that gives the first candidate at which they differ the lower
   `reference_building_id` wins, and matched beats unmatched.

A match is never given up for a better IoU elsewhere, and IoU is never given up for distance.

**Numeric policy.** Objectives 2 and 3 are **integer** sums: IoU in units of 1e-9 and distance in units of
1e-6 m (the resolutions of the R1 ordering), quantised with `round()` — round-half-even on the stored
double. Two totals are equal exactly when their integer sums are equal; there is no further tolerance, and
no floating-point sum is ever compared (`0.1 + 0.2 ≠ 0.3` cannot flip a decision). The reported IoU and
distance of a selected pair are the unquantised values.

**Algorithm.** The graph is split into connected components (the optimum of the whole is the union of the
optima of the parts). A pair whose ends have no other eligible pair is selected directly; a star (one
candidate or one reference) is decided by the same objectives directly. Any other component is a
minimum-cost maximum-flow problem solved by successive shortest augmenting paths (Dijkstra with node
potentials) over sparse adjacency lists — no candidate × reference matrix exists anywhere. All four
objectives are packed into one integer cost per pair by exact scaling (`assignment._edge_costs`: IoU
quanta × a factor larger than any possible distance total, minus distance quanta, then a mixed-radix
identifier term below everything). Python integers are unbounded, so the arithmetic is exact, and because
no two matchings have the same total cost **the optimum is unique**: input order, heap order and path
choices cannot change it. No dependency was added (the twin lock has no SciPy / NetworkX; neither is needed).
Complexity per component with C candidates, R references, E pairs, K = |M| ≤ min(C, R):
O(K · E · log(C + R)) integer operations, memory O(C + R + E).

**How the metrics use it** (definitions unchanged; `quality.DEFINITIONS`):

- *precision* = candidates in sampled cells that are in M ÷ candidates in sampled cells; *false-positive
  rate* = 1 − precision; *recall* = reference buildings in sampled cells that are in M ÷ reference
  buildings in sampled cells; Wilson intervals as before.
- *centroid offset* median / P90 and *IoU* median are taken over the pairs of M whose reference is in a
  sampled cell — conventional median, nearest-rank P90, unchanged.
- `candidates_eligible_but_not_assigned` = candidates with at least one eligible pair that are not in M;
  `references_with_several_eligible_candidates` counts references with ≥ 2 eligible pairs.
- **Eligible ≠ selected ≠ overlapping ≠ duplicate.** *Duplicate rate* still counts candidate pairs with
  IoU ≥ 0.5 between them **and** an eligible pair each with the *same* reference building; it is computed
  from eligibility and never from M. *Merge error* is coverage-based (≥ 50 % of ≥ 2 references) and equally
  independent of M. Overlapping candidates without a shared reference stay reported, not counted.
- The assignment is an assessment device: it never merges, deletes, regroups or identifies a candidate.
- Scope and reference-cell rules are unchanged: all loaded candidates (sampled cells + H3 ring-2) and all
  reference buildings take part; each end is attributed to the cell holding its centroid.

**Report.** `matching_strategy` (id `max-cardinality/max-total-iou/min-total-distance/ids@1`, objectives,
numeric policy), `matching_summary` (eligible pairs, components and their sizes, selected pairs, the
integer objective totals, and `greedy_r1_selected_pairs` — what R1 would have selected on the same pairs),
and a *Matching* section in the Markdown report.

**Compatibility.** `pe-m4-quality-assessment/3`: same fields plus `matching_summary` and new keys in
`matching_strategy`. Values of precision, recall and the matched-pair statistics can differ from `/2`
wherever greedy fell short (they never show fewer matches); every other field keeps its meaning.
`quality.one_to_one` now returns the exact assignment ordered by candidate id; the R1 function is kept
unchanged as `quality.greedy_one_to_one` for comparison.

### B. OSM multipolygon ring topology and area conservation (`ingest._assemble_relations`)

The R1 role-aware assembly is unchanged (members, order, roles, per-member status, smallest covering outer,
validity as built, PBF reconciliation). R2 adds three refusals and the evidence for them.

**Area-conservation invariant.** With every area planar m² in EPSG:32737 (`ST_Transform` of the same
vertices, `ST_Area`):

    | area(assembled) − (Σ area(outer rings) − Σ area(inner rings)) |  ≤  1e-9 × Σ area(outer rings)

`ingest.OSM_AREA_REL_TOLERANCE = 1e-9`, the value Trajectory A's R1 used. *That file
(`…/3781f3d9/A/.ci-work/m4-r1/PE/twin/inventory/ingest.py`) is not readable from this trajectory's
sandbox, so the check was designed from the stated invariant and validated here rather than ported.* The
tolerance was assessed for this assembly: both sides come from identical coordinates, so they differ only
by the rounding of a few double-precision sums — measured relative residual 0 on every built fixture
relation, ≤ 1.5e-16 on the excluded ones and ≤ 2.8e-16 over the 2 000 benchmark relations — while a lost,
doubled, unioned or clipped ring changes the area by its own size. 1e-9 leaves ≥ 6 orders of magnitude on either side, so it was not adjusted. An area
that cannot be computed (non-finite) counts as not conserved.

**What the invariant can and cannot see — stated plainly.** In *this* assembly every ring is used once, in
its role, unrepaired; a geometry that is valid as built therefore always conserves area, and no input file
can make the invariant fail on its own. Conversely, overlapping outer rings are *not* visible to the
invariant (the unrepaired parts still sum to Σ outer) — which is why overlap has its own exact test. The
invariant guards the step between rings and geometry: an assembly that returns a valid, plausible polygon
that is not the member rings (a dropped hole, a lost island, overlapping outers unioned by a "repair") is
refused. The test suite demonstrates exactly that by fault injection into `_build_relation_parts`.
`stage_osm` additionally fails the run if any relation is `built` without `area_conserved`.

**Exclusion reasons** (first applicable wins; R2 additions in bold; `ingest.OSM_RELATION_REASONS`):
`osm_relation_type_unsupported`, `osm_relation_member_type_unsupported`,
`osm_relation_member_role_unsupported`, `osm_relation_member_missing`, `osm_missing_nodes`,
`osm_relation_no_outer_member`, `osm_relation_ring_not_closed`, `osm_relation_inner_ring_outside_outer`
(outside every outer ring, or crossing one), **`osm_relation_inner_rings_overlap`** (two inner rings of
one outer share interior area: overlapping, nested, coincident), **`osm_relation_outer_rings_overlap`**
(two outer rings share interior area after their holes are removed: overlapping, coincident, or nested
without a hole between them), `osm_relation_geometry_invalid` (any other invalidity: self-intersecting
ring, hole coinciding with or running along its shell), **`osm_relation_area_not_conserved`**,
`osm_relation_unbuildable`. "Share interior area" is the exact predicate *intersects and not touches* —
no area threshold. An **island** (an outer ring inside a *hole* of another outer) is legitimate and is
built: outer rings are compared as assembled parts, holes removed, so an island never counts as overlap;
an inner ring inside the island goes to the island (smallest covering outer).

Nothing is repaired and nothing is deleted: an excluded relation stays in `rejected_records` (reason,
locator, `source_members` with every member's type, ref, role and status), in `source_occurrences` (its
tags), in `diagnostics/osm_relations.parquet` and `osm_relation_members.parquet`, and in the accounting.

**Outputs (additive).** `diagnostics/osm_relations.parquet` gains `outer_rings_area_m2`,
`inner_rings_area_m2`, `assembled_area_m2`, `area_conservation_residual_m2`, `area_conserved` (NULL for a
relation refused before ring assembly); `reports/geometry-validation.json → osm_relations.area_conservation`
and the `ingest:osm` stage result summarise them. `OUTPUT_SCHEMA` stays `pe-m4-inventory/2` (columns and
reason values added, none changed). **One reason value changed**: a ring nested in another and tagged
`outer` (R1 fixture relation 51) was `osm_relation_geometry_invalid` and is now
`osm_relation_outer_rings_overlap` — excluded in both. `PIPELINE_VERSION` 1.2.0 changes every
`processing_run_id`, as any code change must.

### Performance (measured; `dev/bench/m4_r2_bench.py`, results in `dev/bench/results/m4-r2/`)

Same machine, process and input objects for both sides; 3 warm-up + 20 measured repetitions; median and
nearest-rank P95; peak memory = tracemalloc peak of the call (matching) / subprocess `ru_maxrss` (OSM).
Inputs are seeded synthetic graphs — no real reference sample exists yet. Full table and raw numbers:
`dev/bench/results/m4-r2/m4-r2-benchmark.md` / `.json` (regenerated by the command in the script). The run
recorded there (2026-11-26, i7-8665U laptop under WSL2 — a noisy machine; repeat runs moved the dense rows
by up to ±40 %):

| workload | eligible pairs | matches greedy → exact | greedy median / P95 | exact median / P95 | peak memory greedy → exact |
|---|---:|---:|---:|---:|---:|
| small sparse (200 references) | 189 | 178 → 179 | 0.39 / 0.52 ms | 0.84 / 1.18 ms | 0.04 → 0.10 MB |
| medium sparse (5 000) | 5 015 | 4 511 → 4 635 | 15.3 / 19.7 ms | 35.2 / 42.7 ms | 0.72 → 2.33 MB |
| large sparse (100 000) | 100 179 | 90 196 → 92 685 | 553 / 752 ms | 1 335 / 1 559 ms | 17.6 → 53.2 MB |
| dense, one complete 60 × 60 component | 3 600 | 60 → 60 | 12.7 / 33.4 ms | 119 / 167 ms | 0.52 → 1.85 MB |
| dense, one 150 × 150 component, half the pairs | 11 191 | 149 → 150 | 30.1 / 47.3 ms | 1 025 / 2 330 ms | 1.61 → 6.90 MB |
| 3 000 disconnected mixed components | 18 408 | 6 560 → 6 786 | 74.0 / 188 ms | 371 / 666 ms | 2.65 → 7.89 MB |

Sparse graphs — the realistic shape — cost 2.2–2.4× greedy in time and ≈ 3× in memory (the adjacency lists),
1.3 s for 100 000 reference buildings. The overhead was investigated: before the isolated-pair fast path the
sparse rows were 3–3.5× (union-find over every edge); what remains is building the adjacency. Contested and
dense components cost 5–34× because each augmentation is a Dijkstra search in pure Python; that is the price
of exactness there and is not optimised further (see limitations).

OSM, 2 000 valid multipolygon relations, R1 baseline code against R2, alternating blocks: the relation-assembly
step (where all R2 checks live) 533 → 597 ms median (1.12×, ≈ +32 µs per relation), 758 → 798 ms P95; the
whole `stage_osm` 826 → 850 ms median (1.03×, within run-to-run noise — the stage is dominated by reading the
PBF); peak RSS unchanged (266 MB); built geometry byte-identical.

### Known limitations (R2)

- No real reference dataset exists: the matcher is proven on artificial fixtures, random graphs against
  exhaustive enumeration, and synthetic benchmarks. Real contested-component sizes are unmeasured.
- Maximum cardinality is taken over the whole assignment graph (sampled cells and their ring-2
  neighbourhood), as the R1 assignment was — not separately per cell or stratum.
- Dense components are slow in pure Python: one complete 300 × 300 component (90 000 pairs) took 10.5 s and
  74 MB in a one-off measurement (greedy 0.37 s). With IoU ≥ 0.5 such a component needs hundreds of
  mutually overlapping candidates and references; if one ever appears the result is still exact, only slow.
- Identifier order is string order (`c10` before `c9`), inherited from R1.
- The area invariant cannot detect overlapping outer rings by itself (see above) and adds no protection
  against a wrong *source* ring — it checks the assembly, not OSM.
- Both element counts of the OSM reconciliation still use the same reader (`ST_ReadOSM`) — R1 limitation.
- `docs/insar-city-digital-twin/10-m4-building-inventory.md`, referenced at the top of this file, is not
  in the repository; this README is the M4 methodology document until it exists.
- `ci/baselines/test-floors.json` still holds 164 for `twin`; it was not raised here (a CI baseline change
  is the owner's to make).

## Tests

```bash
ci/test-backend.sh twin                                    # the whole twin suite (PostgreSQL + PostGIS needed)
ci/test-backend.sh twin tests/test_inventory.py            # the M4 tests only (artificial fixtures, no real data)
```
