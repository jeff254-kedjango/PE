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

(*The hardening pass below adds a perimeter term to this tolerance and applies the invariant a second time,
after the coordinate-grid normalisation.*) `ingest.OSM_AREA_REL_TOLERANCE = 1e-9`, the value Trajectory A's R1 used. *That file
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
no area threshold in R2 (*the hardening pass below measures the shared area against the smaller ring*). An **island** (an outer ring inside a *hole* of another outer) is legitimate and is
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

### Performance of R2 as committed (`4891bdc`) — superseded by the hardening pass below

*These are the R2 numbers as first measured, kept for the record. `dev/bench/results/m4-r2/` now holds the
baseline-R2-against-hardened run described in the next section.* Same machine, process and input objects for both sides; 3 warm-up + 20 measured repetitions; median and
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
  (*After the hardening pass: 0.93 s and 53 MB for the same component, against 8.0 s for R2 in the same session.*)
- Identifier order is string order (`c10` before `c9`), inherited from R1.
- The area invariant cannot detect overlapping outer rings by itself (see above) and adds no protection
  against a wrong *source* ring — it checks the assembly, not OSM.
- Both element counts of the OSM reconciliation still use the same reader (`ST_ReadOSM`) — R1 limitation.
- `docs/insar-city-digital-twin/10-m4-building-inventory.md`, referenced at the top of this file, is not
  in the repository; this README is the M4 methodology document until it exists.
- `ci/baselines/test-floors.json` still holds 164 for `twin`; it was not raised here (a CI baseline change
  is the owner's to make).

## R2 hardening (pipeline 1.2.1, `pe-m4-inventory/2`, `pe-m4-quality-assessment/3` — both unchanged)

A hardening pass on top of the committed R2 (`4891bdc`). The matching contract and every R1/R2 guarantee
are unchanged; nothing here is an owner decision or an acceptance of M4.

### A. OSM relations after coordinate-grid normalisation (`ingest._assemble_relations`)

**The gap.** R2 checked the geometry *as assembled*. `build_footprints` then stores its coordinate-grid
normalisation (`ST_ReducePrecision` on `Params.coord_grid_deg`), which on small or thin rings can close a
hole, drop or merge a polygon, or return nothing. That was not checked against the relation.

**The check.** For every relation that passes all earlier tests, the stage now evaluates — once — the very
expression the footprint will get (`ingest.reduce_precision_sql`, shared with `normalise_sql`) on the grid
of the run (`stage_osm(..., coord_grid_deg=cfg.params.coord_grid_deg)`), and requires that the result

1. is a non-empty POLYGON / MULTIPOLYGON and is valid,
2. has the same number of polygons and the same number of holes as the member rings, and
3. conserves area (formula below) against the member rings — or, where the grid really moved the vertices,
   against the member rings normalised one by one on the same grid (`normalised_area_reference` says which:
   `member_rings` / `member_rings_normalised`). The second comparison is only computed for the relations that
   need it: none when the source coordinates already lie on the grid, as OSM's do on the default 1e-7° grid.

A failure of 1 or 2 is the new reason **`osm_relation_normalisation_changes_topology`**; a failure of 3 is
`osm_relation_area_not_conserved` (with `area_conserved = true`, `normalised_area_conserved = false`, so the
two stages can be told apart). `stage_osm` fails the run if any relation is `built` without all three. As
before, nothing is repaired or deleted: the relation stays in `rejected_records` with its reason, locator
and `source_members`, in `source_occurrences` with its tags, in both diagnostics datasets and in the
accounting; the raw PBF is never written.

*Scope, stated plainly:* OSM PBF coordinates are stored on a 1e-7° grid, the default footprint grid. On that
grid the normalisation moves no vertex and the check finds nothing to refuse (test fixtures and the 2 000
benchmark relations: all preserved). It is a guard for a coarser `coord_grid_deg` and for extracts written
with a finer granularity; the tests exercise it by staging the same extracts on 1e-5° and 1e-4° grids.

**Area tolerance (area + perimeter).** Everything planar, in EPSG:32737, from the same vertices:

    | area(geometry) − (Σ area(outer rings) − Σ area(inner rings)) |
        ≤  1e-9 × Σ area(outer rings)  +  1e-6 m × Σ perimeter(outer and inner rings)

(`ingest.OSM_AREA_REL_TOLERANCE`, `ingest.OSM_AREA_PERIMETER_TOLERANCE_M`, `ingest.area_tolerance_m2`; used
for the geometry as assembled and for the normalised one). Why a perimeter term: what normalisation does to
a legitimate ring scales with its boundary, not its area — it re-writes each coordinate on the grid (≈ 1e-9 m)
and inserts a node where another ring touches an edge, and in the metric CRS the two halves of that edge are
not exactly its chord. Measured after normalisation on the fixtures: ≤ 5 % of the relative term for plain
rings, including a 100 m × 0.4 m ring and a 2.5 m ring; **1.8e-6 m², 1.07 × the relative term**, for an island
touching its hole at one point (fixture relation 85) — which the R2 tolerance alone would therefore have
refused, and which uses 0.7 % of the hardened one. 1e-6 m is three orders of magnitude above coordinate
rounding and four below the 1.1 cm grid; a fault-injection test shows a 0.1 µm growth of a polygon passing
and a 0.1 mm growth refused. For thin and tiny rings the perimeter term *is* the tolerance (the relative term
is < 0.1 % of it), so the smallest genuine error it admits is a boundary displaced by less than a micrometre.

**Relative ring overlap.** Two rings overlap when they share interior area (*intersects and not touches* —
the exact predicate, as in R2) **and** that area exceeds `1e-9 ×` the smaller ring's area
(`ingest.OSM_RING_OVERLAP_REL_TOLERANCE`), measured in EPSG:32737 for exactly those pairs; outer rings are
still compared as assembled parts, so an island in a hole is not an overlap, and rings that only touch (a
point or an edge) never are. A shared interior at or below the threshold is not *named* an overlap, but
the assembly is still invalid and is refused as `osm_relation_geometry_invalid`: the threshold decides the
name of a refusal, never a build. The largest shared fraction is recorded
(`inner_rings_max_shared_area_fraction`, `outer_rings_max_shared_area_fraction`; NULL when no pair shares
interior). On the default grid the smallest possible shared area is one grid cell (≈ 1.2e-4 m²), so the
threshold only matters for rings above ≈ 350 m: the fixture has 380 m rings sharing 1 × 1 grid units
(8.5e-10 → invalid) and 2 × 2 (3.4e-9 → overlap).

**Outputs (additive; `OUTPUT_SCHEMA` stays `pe-m4-inventory/2`).** `diagnostics/osm_relations.parquet` gains
`rings_perimeter_m`, `area_tolerance_m2`, `inner_rings_max_shared_area_fraction`,
`outer_rings_max_shared_area_fraction`, `normalised_n_polygons`, `normalised_n_holes`, `normalised_area_m2`,
`normalised_area_residual_m2`, `normalised_area_reference`, `normalisation_preserves_topology`,
`normalised_area_conserved` (NULL where the relation was refused earlier). Every pre-existing column, the
staged geometry, the member rows and the accounting are byte-identical to R2 on the four test and benchmark
extracts (checked against the R2 code). `reports/geometry-validation.json → osm_relations` gains
`post_normalisation`, `ring_overlap` and the perimeter tolerance; the `ingest:osm` stage result likewise.
One reason value is new (`osm_relation_normalisation_changes_topology`); none changed.
`PIPELINE_VERSION` 1.2.1 changes every `processing_run_id`, as any code change must.

### B. Matching: same contract, independently verified

`assignment.solve` returns exactly what R2 returned — the same pairs and the same summary, including on
duplicate listings, non-string identifiers and ties (compared against the R2 code on 8 000 random graphs
and on every benchmark workload). `matching_summary` still carries `greedy_r1_selected_pairs` and
`additional_pairs_over_greedy_r1` next to the exact integer totals.

Verification added to the test suite, none of it sharing code with `assignment.py`:

- **Maximum cardinality** against Kuhn's augmenting-path algorithm on plain dictionaries
  (`_kuhn_max_cardinality`): 300 small random graphs (where the verifier itself is checked against exhaustive
  enumeration), complete and half-dense 40 × 40, 60 × 25 and 25 × 60, an all-ties 40 × 40, a 300 × 300 sparse
  graph and a 40-link chain on which greedy loses matches.
- **Quantisation boundaries**: IoU and distance values either side of a half quantum, differences below one
  quantum, a one-quantum difference in a whole assignment's total, and 300 random graphs whose values sit on
  those boundaries, against `_brute_force` (which quantises with its own `round(x * 1e9)` / `round(x * 1e6)`).
- Stars, duplicate listings (alone, in a star, inside a contested component; conflicting duplicates are an
  error), mixed identifier types, generators, disconnected components, all 720 orders of a six-pair graph,
  the empty graph.

### C. Performance and memory

What was changed, and why it is faster:

- **`assignment.py`** — one pass over the input builds the adjacency as pair indices (an int for a node with
  one eligible pair, a list otherwise): no key tuple, value tuple or per-node list for the uncontested
  majority, and nothing quantised before it is needed. Isolated pairs are selected in that pass; stars are
  decided directly. The solver inserts candidates one at a time (one early-terminating Dijkstra per
  candidate) instead of searching from every unmatched candidate in every round; a matched pair is tight, so
  reference nodes never enter the heap; labels that cannot beat the best end found are neither stored nor
  pushed. "Unmatched" is a virtual private column whose penalty exceeds any possible total — that is what
  keeps cardinality first. The single exact integer cost and its unique optimum are unchanged.
- **`ingest.py`** — the member-status join named the member type in its condition and ran as a nested loop
  (relations × ways); it is now two hash joins. Ordered lists are built with `list_sort(list({key, value}))`
  instead of `list(value ORDER BY key)` (same order, several times faster in DuckDB). Ring text is produced
  only for rings that tie on their bounding-box corner. One transform per ring yields area and perimeter;
  overlap candidates are filtered by bounding box before any exact predicate; the two PBF element counts of
  the reconciliation share one scan. Against that, the new normalisation check costs ≈ 50 µs per relation.
- **`quality.py`** — the selected pairs (and the sampled cells) were handed to DuckDB with one parameterised
  INSERT per row, about 2 ms a row on the benchmark machine; `quality.insert_rows` loads them in one
  statement through an Arrow table (pyarrow is already a locked twin dependency). Same table contents.

**Measured** (`dev/bench/m4_r2_bench.py`; raw numbers and the full tables in
`dev/bench/results/m4-r2/m4-r2-benchmark.md` / `.json`). Baseline R2 = `twin/inventory` at `4891bdc`, read
from git, against the hardened working tree: same machine (i7-8665U laptop under WSL2), same process, same
seeded inputs (the same objects), 3 warm-up runs and 20 measured repetitions each, interleaved; P95
nearest-rank; peak memory = tracemalloc peak of the call (matching, load) or subprocess `ru_maxrss` (OSM).
Run of 2026-11-26; baseline → hardened:

| workload | median | change | P95 | change | peak memory | change |
|---|---:|---:|---:|---:|---:|---:|
| small_sparse (189 pairs) | 0.53 → 0.39 ms | −25.7 % | 0.64 → 0.47 ms | −26.0 % | 0.10 → 0.03 MB | −70.7 % |
| medium_sparse (5 015) | 31.53 → 23.01 ms | −27.0 % | 68.55 → 63.25 ms | −7.7 % | 2.33 → 0.61 MB | −73.7 % |
| large_sparse (100 179) | 1 185.47 → 569.07 ms | −52.0 % | 1 346.83 → 644.88 ms | −52.1 % | 53.18 → 16.80 MB | −68.4 % |
| dense_60x60 (3 600) | 50.04 → 13.44 ms | −73.1 % | 79.07 → 17.72 ms | −77.6 % | 1.85 → 1.14 MB | −38.2 % |
| dense_150x150_half (11 191) | 361.78 → 69.38 ms | −80.8 % | 408.21 → 85.80 ms | −79.0 % | 6.90 → 4.48 MB | −35.1 % |
| multi_component (18 408) | 200.82 → 148.39 ms | −26.1 % | 299.79 → 168.12 ms | −43.9 % | 7.89 → 2.76 MB | −65.0 % |
| assessment_load (500 rows into DuckDB) | 1 087.3 → 6.29 ms | −99.4 % | 2 239.0 → 14.68 ms | −99.3 % | 0.052 → 0.007 MB | −87.2 % |
| `stage_osm`, 2 000 relations — assembly step | 515.0 → 351.0 ms | −31.9 % | 598.8 → 521.7 ms | −12.9 % | 236.4 → 236.4 MB RSS | 0.0 % |
| `stage_osm`, 2 000 relations — whole stage | 775.4 → 551.5 ms | −28.9 % | 1 058.0 → 912.4 ms | −13.8 % | (same process) | |

On every one of these the hardened code is at or below baseline R2 in median, P95 and peak memory, with the
same results (asserted in the benchmark: pairs and summary for matching, table contents for the load, built
geometry and staging rows for OSM). The baseline's absolute times differ from the R2 record above because
the machine's speed varies from session to session; only same-session comparisons are meaningful.

**Where it is not faster — small OSM extracts.** The join fix removes a cost that grew with relations × ways;
the normalisation check adds ≈ 50 µs per relation. The same comparison at other sizes (assembly step,
baseline → hardened): 8 000 relations in the file (6 162 inside the prefilter box) 2 282.3 → 923.4 ms median
(−59.5 %), 2 952.0 → 1 290.9 ms P95 (−56.3 %); **400 relations 139.6 → 156.4 ms median (+12.0 %), 164.7 →
213.8 ms P95 (+29.8 %)**, whole stage 264.9 → 292.6 ms (+10.4 %). Below roughly a thousand relations the
hardened assembly is slower, by about 17 ms at 400; peak RSS is unchanged at every size.

### Known limitations (hardening)

- The post-normalisation check cannot fire on OSM data at the default grid (both are 1e-7°); it is exercised
  with coarser grids and by fault injection, not by a real extract.
- It predicts the footprint normalisation for relations only. Ways (plain polygons) are normalised by
  `build_footprints` as before and are not compared with their source ring count.
- Area conservation after normalisation compares with the member rings; when the grid moved the vertices
  the reference is the rings normalised one by one, so a change the grid makes identically to a ring and to
  the assembled geometry (for instance a sub-grid spike removed from both) is accepted.
- The 1e-6 m perimeter coefficient and the 1e-9 overlap fraction are the values given for this pass; they
  are not calibrated against real extracts.
- The independent cardinality verifier checks objective 1 only; objectives 2–4 are verified by exhaustive
  enumeration, which is feasible for small components (≤ 9 pairs in the benchmark, ≤ 6 × 6 in the tests).
- Benchmarks are synthetic and were run on a noisy laptop under WSL2; see the table for the spread.
- The R2 limitations above still apply (no real reference data; string identifier order; one OSM reader for
  both reconciliation counts; `10-m4-building-inventory.md` absent; test floor not raised).

## Tests

```bash
ci/test-backend.sh twin                                    # the whole twin suite (PostgreSQL + PostGIS needed)
ci/test-backend.sh twin tests/test_inventory.py            # the M4 tests only (artificial fixtures, no real data)
```
