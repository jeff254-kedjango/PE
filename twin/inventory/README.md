# twin/inventory — M4 county-wide building inventory

Batch pipeline (DuckDB over GeoParquet, ADR-0001) that turns the acquired footprint sources into a
traceable, multi-source **candidate** inventory for Nairobi, Nakuru and Mombasa counties, plus the
05 §6.1 quality assessor. It writes files only — no database server, no permanent identity (M5).

Design, schemas, contracts, evidence: **this README** (the planned `docs/insar-city-digital-twin/10-m4-building-inventory.md`
was never written; see "Known limitations (R2)"). The reference-data contract `pe-m4-reference-sample/1` is specified in
the module docstring of `quality.py`. The permanent identity built on these runs is M5: `twin/identity/README.md`.

**Real-world matching accuracy and performance evaluation are deferred until completion of the software engineering
phase. They will require independently labelled reference data and approved performance targets.** For the inventory this means completeness,
precision, recall and positional accuracy (Stage 4, `assess`), which need an independent reference sample.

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
versions are part of every run's identity. Once they are in the cache a session only loads them — it
never contacts the repository again, so the pipeline, the assessment and `compare` run without a network.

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

`run` takes `--memory-limit` and `--threads`; both default to `auto` — min(3 GB, half of physical RAM, at
least 512 MB) and min(4, logical CPUs) — so the same command fits a 2–4 GB device. Neither changes a result.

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
- An execution never overwrites another; equal inputs, parameters, engine versions and pipeline MAJOR
  version give the same `processing_run_id` and the same rows (a MINOR/PATCH release keeps the id — see
  *R2 follow-up*, B).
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
- `ci/baselines/test-floors.json` still held 164 for `twin` at this stage; it was not raised here (a CI baseline
  change is the owner's to make). It has since been raised: 571 (2026-11-30).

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
hardened assembly is slower, by about 17 ms at 400; peak RSS is unchanged at every size. (Both statements are
revised by the follow-up below: the 17 ms were a fixed cost of three extra statements, not a cost per relation,
and the RSS column showed the benchmark's parent process.)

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

## R2 follow-up (pipeline 1.2.2, `pe-m4-inventory/2`, `pe-m4-quality-assessment/3` — both unchanged; `pe-m4-run-identity/2`)

Three things left open by the hardening pass: the small-extract overhead of the OSM checks, a
`processing_run_id` that changed with every release, and readiness for small machines and weak networks.
No check, tolerance, exclusion reason, matching rule or output column changed; every value introduced here
is a **PROPOSED** scheduling or resource setting that decides how work is done, never a row.

### A. Small-extract OSM assembly (`ingest._assemble_relations`, `ingest.stage_osm`)

**What the overhead was.** Not the checks' geometry. Measured as CPU time on an extract of *two* relations,
the assembly step cost ≈ 53 ms in R2 and ≈ 68 ms after the hardening — about the 17 ms that the hardening
benchmark showed at 400 relations. The hardening had replaced one final statement by three (`rel_asm` →
`rel_norm` → `osm_relation`) with more to compute in them, and in DuckDB a statement of this size costs
2–20 ms to plan before it reads a row: at 400 relations about half of the step does not depend on the number
of relations at all. Per relation the hardened code was no dearer than R2, and cheaper as extracts grow.

**What was not done.** The normalisation is not skipped for "grid-aligned" geometry. `ST_ReducePrecision`
re-writes even aligned coordinates (last-bit differences, ring order), and snap-rounding can pull an edge
onto a vertex of another ring that lies within half a grid cell of it — the very case the check exists
for — so alignment is not evidence that nothing changes. Every relation that is still a candidate is
normalised and measured exactly as before, by the same expressions (a test asserts their presence in the
statement that writes the result, and that the three tolerances are 1e-9, 1e-6 m and 1e-9).

**What was done.**

- *One statement instead of three.* The assembly (`a`: geometry, every grid-independent refusal), the
  normalisation and its measurements (`n`) and the verdict are CTEs of the single statement that writes
  `osm_relation`; rings and their polygons are one statement instead of two. The step is nine statements,
  was twelve. The comparison with rings normalised one by one (only needed where the grid moved the
  vertices — never for OSM on the default grid) is no longer planned on every run: the statement is run
  without it, and run a second time with it only if a relation turns out to need it.
- *The work is spread over the threads.* DuckDB reads a table of fewer than ~120 000 rows on one thread,
  so the whole assembly ran on one core at any realistic size. The two GEOS-heavy steps are now cut by
  relation id into slices — branches of a `UNION ALL` in a materialised CTE, which run concurrently: the
  normalisation from 64 relations per slice (`OSM_NORMALISE_SLICE_MIN_RELATIONS`), ring building from 512
  (`OSM_RING_SLICE_MIN_RELATIONS`; its statement is long, so a slice must be worth its planning), one slice
  per thread, at most 8. One thread, or a small extract, gives the plain statement. Each slice measures the
  geometries it normalised, so no second copy of a geometry is handed on.
- *Fixed costs of the surrounding stage.* Ways are joined to their nodes in one chunk per 250 000 ways
  (`OSM_LINE_CHUNK_WAYS`) instead of always four: one statement for a small extract, more and smaller
  chunks than before for a county-scale one (a lower peak for the join's working set). The four accounting
  rows are one INSERT, the eight working tables one DROP, and two counts ride on statements that ran anyway.

**Results are the same — and for the first time the same every time.** Staged geometry, reasons, member
rows, occurrences and accounting are byte-identical to the hardened code on the test and benchmark extracts
at five grid sizes (1e-7 … 1e-3°), sliced or not, on 1 to 8 threads, chunked or not. One thing differs, by
design: `rings_perimeter_m` and `area_tolerance_m2` (and, with three or more rings of one role, the ring
area sums) were floating-point sums over rows in arrival order; with three or more rings their last bit
changed **from one execution of the hardened code to the next** (measured: 90 to 156 of 2 000 relations
differed between two runs of the same code, by ≤ 4e-16 relative), which would have made `compare` report
`diagnostics/osm_relations.parquet` as different on a real extract. The sums are now taken in ring order
(a sorted list summed in place — `sum(… ORDER BY …)` cost 20–40 µs per relation, this costs about 3). No verdict
depends on that bit.

### B. Run identity across releases (`pipeline.run_identity`, `RUN_IDENTITY = pe-m4-run-identity/2`)

`processing_run_id` used to hash the full `pipeline_version` and the SHA-256 of the code, so every release
— every edited comment — made it a new run: a failed execution could not be resumed after an update, and
two executions could not be compared across one. It is now a hash of what decides the rows:

| hashed into `processing_run_id` | on record, not hashed |
|---|---|
| pipeline name and **MAJOR** version (`pipeline_compatibility`), `OUTPUT_SCHEMA`, `MATCH_RULESET`, DuckDB / extension versions, **every parameter** (`coord_grid_deg` among them), selected sources, SHA-256 of every input file and of the cross-check boundary, both CRS | `pipeline_version` (full), `code.code_sha256`, `code.git_sha`, `build_fingerprint`, `builds` (which release started and resumed the execution), per-stage `pipeline_version` |

The contract this relies on: **a MINOR or PATCH release leaves the rows of unchanged inputs and parameters
as they were** (hardening, performance, reports, additive diagnostics); a release that changes rows raises
MAJOR, the output schema or the match ruleset, and with it the id. The contract is stated in every
manifest (`run_identity`). `build_fingerprint` (`m4build-…`) is the id of (identity, release, code): two
executions of one run by different builds are told apart without being different runs.

- **Resume** (`run --resume`): allowed when the id matches, which now includes a later MINOR/PATCH build.
  `state.json` and the manifest record every build (`builds`: start / resume, release, code hash,
  fingerprint) and the release that ran each stage; the log says when builds were mixed. A MAJOR release —
  or other parameters, inputs or engine — is refused as before, and leaves the checkpoint untouched.
- **Compare**: `footprint` and `candidate` rows carry `pipeline_version` in a column, so across releases
  their digests cannot be equal. `compare` then re-reads those datasets — only those, only when the two
  releases differ — and compares them without that column (`content_equal_ignoring_pipeline_version`,
  `datasets_equal_only_ignoring_pipeline_version`); any other difference still fails (tested by changing
  one value). Same-release comparisons are exactly as before.
- **Once**: introducing the scheme changes every `processing_run_id` one last time. An execution started
  by 1.2.1 or earlier cannot be resumed by 1.2.2 (its id was a hash of the old kind); it can be compared,
  and will report different ids.
- 04 (provenance fields) lists the code version among what `processing_run_id` stands for; the code
  version is still recorded with every run — in the manifest, not in the id's hash.

### C. Constrained devices and weak networks

The inventory is a batch job over local files: it has **no network sync path** and sends nothing anywhere.
What a small or badly connected machine meets is memory, CPU and — once — the extension download.

- **Memory and CPU fit the machine.** `--memory-limit auto` / `--threads auto` (the defaults; see
  *Commands*): 1 GB and 2 threads on a 2 GB dual-core device, 2 GB on 4 GB, the previous 3 GB / 4 threads
  from 6 GB up. DuckDB spills to the execution's `work/tmp` beyond the limit, as before. The way-to-node
  join works in bounded chunks (A). Peak resident memory of the OSM stage on the benchmark extracts:
  118 MB at 400 relations; 147 MB at 2 000 relations; 194 MB at 8 000 relations (of which ≈ 110 MB is Python, DuckDB and its two extensions before any data).
- **No network after first use.** A session loads the two extensions and installs them only if a load
  fails (`engine.load_extensions`); it used to issue `INSTALL` on every connection. Nothing else in the
  package opens a connection.
- **Checkpoints survive a power cut.** `state.json` (what `--resume` continues from) and the manifest are
  written to a temporary file, flushed to the device, renamed, and the directory entry flushed
  (`write_json(durable=True)`); a failed write replaces nothing. Parquet exports were already written to
  a temporary name and renamed; a stage interrupted mid-export is re-run from its start on resume.
- **No redundant passes added; one removed.** Each relation is normalised once for the check (and once by
  `build_footprints`, as before — see limitations); the measurements of the normalised geometry happen in
  the slice that produced it; the cross-release comparison re-reads a dataset only when it must.
- **Payloads.** Outputs are zstd Parquet as before; the additions to `state.json` / the manifest are a few
  hundred bytes per stage.

### D. Performance and memory

**Measured** with `dev/bench/m4_r2_bench.py` (tables and raw numbers: `dev/bench/results/m4-r2/`), now
three-way and in one session: **baseline R2** (`4891bdc`), **hardened R2** (`e3e3ec0`, where this pass
started) and the **follow-up** working tree; 3 warm-up runs and 20 measured repetitions each, interleaved
(OSM: 4 alternating blocks of fresh subprocesses, DuckDB on 2 threads); P95 nearest-rank. Run of 2026-11-27
on the same i7-8665U laptop under WSL2 — a shared machine (load average 2.3 at the start, 1.8 at the end of the run).

| relations | measure | baseline R2 | hardened R2 | follow-up | follow-up vs baseline R2 | follow-up vs hardened R2 |
|---:|---|---:|---:|---:|---:|---:|
| 400 | assembly step, median ms | 113.6 | 133.1 | **113.3** | **−0.3 %** | −14.9 % |
| 400 | assembly step, P95 ms | 137.8 | 170.1 | **143.8** | **+4.4 %** | −15.4 % |
| 400 | whole stage, median ms | 222.1 | 259.4 | 204.8 | −7.8 % | −21.0 % |
| 400 | whole stage, P95 ms | 259.6 | 412.3 | 250.7 | −3.4 % | −39.2 % |
| 400 | assembly step, CPU median ms | 150.4 | 174.4 | 166.5 | +10.7 % | −4.5 % |
| 400 | peak RSS, MB (one run, median of 5) | 119.1 | 118.9 | 118.2 | −0.8 % | −0.6 % |
| 2 000 | assembly step, median ms | 391.1 | 330.0 | 262.0 | −33.0 % | −20.6 % |
| 2 000 | assembly step, P95 ms | 450.4 | 406.6 | 361.6 | −19.7 % | −11.1 % |
| 2 000 | whole stage, median ms | 585.7 | 512.5 | 439.1 | −25.0 % | −14.3 % |
| 2 000 | whole stage, P95 ms | 701.4 | 690.4 | 532.9 | −24.0 % | −22.8 % |
| 2 000 | assembly step, CPU median ms | 490.2 | 397.2 | 431.4 | −12.0 % | +8.6 % |
| 2 000 | peak RSS, MB (one run, median of 5) | 141.5 | 147.0 | 147.1 | +3.9 % | +0.1 % |
| 8 000 | assembly step, median ms | 1 694.2 | 705.1 | 576.9 | −65.9 % | −18.2 % |
| 8 000 | assembly step, P95 ms | 2 225.6 | 922.8 | 632.8 | −71.6 % | −31.4 % |
| 8 000 | whole stage, median ms | 2 079.8 | 1 098.2 | 956.7 | −54.0 % | −12.9 % |
| 8 000 | whole stage, P95 ms | 2 633.3 | 1 305.0 | 1 059.8 | −59.8 % | −18.8 % |
| 8 000 | assembly step, CPU median ms | 1 942.7 | 834.4 | 990.4 | −49.0 % | +18.7 % |
| 8 000 | peak RSS, MB (one run, median of 5) | 176.9 | 195.1 | 194.0 | +9.6 % | −0.6 % |

**Small extract (400 relations).** Against baseline R2 the assembly step is −0.3 % in the median (113.6 → 113.3 ms) and +4.4 % at P95 (137.8 → 143.8 ms); the whole stage −7.8 % / −3.4 %; peak RSS 119.1 → 118.2 MB (−0.8 %). Against hardened R2: −14.9 % median, −15.4 % P95. Above baseline R2 in this run: assembly P95.

**2 000 relations.** Assembly step −20.6 % median / −11.1 % P95 against hardened R2 (−33.0 % / −19.7 % against baseline R2); whole stage −14.3 % / −22.8 %; peak RSS +0.1 % against hardened R2, +3.9 % against baseline R2. Above hardened R2 in this run: peak RSS. Above baseline R2: peak RSS.

**8 000 relations.** Assembly step −18.2 % median / −31.4 % P95 against hardened R2 (−65.9 % / −71.6 % against baseline R2); whole stage −12.9 % / −18.8 %; peak RSS −0.6 % against hardened R2, +9.6 % against baseline R2. Nothing above hardened R2. Above baseline R2: peak RSS.

**How firm the small-extract result is.** Three full runs were made that night (the two earlier ones are kept as
`m4-r2-benchmark-earlier-run-1/2`; their code differs from the final one only in the form of the slice predicate).
Assembly step at 400 relations, baseline R2 → hardened R2 → follow-up:

| run | median ms | follow-up vs baseline R2 | vs hardened R2 | P95 ms | follow-up vs baseline R2 | vs hardened R2 |
|---|---:|---:|---:|---:|---:|---:|
| earlier run 1 | 112.3 → 137.2 → 109.5 | −2.5 % | −20.2 % | 138.0 → 176.7 → 131.2 | −4.9 % | −25.8 % |
| earlier run 2 | 115.4 → 103.6 → 93.6 | −18.9 % | −9.6 % | 137.9 → 134.0 → 117.7 | −14.7 % | −12.2 % |
| final run (table above) | 113.6 → 133.1 → 113.3 | −0.3 % | −14.9 % | 137.8 → 170.1 → 143.8 | +4.4 % | −15.4 % |

The median was at or below baseline R2 in all three and 10–20 % below hardened R2; the P95 was below baseline R2
in two runs and above it in one. Byte-identical code measured twice in one session differed by up to 5.6 % at
P95 in the final run and by up to 35 % in earlier run 2 (see *identical code* below), so the honest reading is: **the regression is gone — the follow-up is
level with baseline R2 or better on a small extract — not a firm percentage gain over it.** The whole stage was
below baseline R2 in median and P95 in all three runs.

Two corrections to how the earlier numbers were taken. *Peak memory:* the hardening benchmark reported
236.4 MB for every OSM variant because `ru_maxrss` is inherited across `exec` — it was the benchmark's own
parent process. The subprocess's own high-water mark (`VmHWM`) is now recorded. *CPU time* of the assembly
step is reported next to wall-clock time: on a shared machine it is the steadier of the two, and it shows
the price of the slices — the follow-up finishes sooner on two threads but spends 9 % more CPU at 2 000
relations than hardened R2 (thread start-up and hand-over); on one thread there are no slices and no such
price.

**Matching and the assessment load** were not touched: `assignment.py` and `quality.py` are byte-identical
to hardened R2 (the benchmark checks this and marks the columns *identical code*). Measured again in the
same session, baseline R2 → follow-up:

| workload | median | change | P95 | change | peak memory | change |
|---|---:|---:|---:|---:|---:|---:|
| small_sparse (189 pairs) | 0.66 → 0.49 ms | −26.8 % | 0.85 → 0.59 ms | −30.8 % | 0.10 → 0.03 MB | −70.7 % |
| medium_sparse (5 015 pairs) | 26.64 → 20.11 ms | −24.5 % | 31.92 → 23.27 ms | −27.1 % | 2.33 → 0.61 MB | −73.7 % |
| large_sparse (100 179 pairs) | 1 086.50 → 527.61 ms | −51.4 % | 1 229.80 → 617.52 ms | −49.8 % | 53.18 → 16.80 MB | −68.4 % |
| dense_60x60 (3 600 pairs) | 61.90 → 16.37 ms | −73.5 % | 85.12 → 20.85 ms | −75.5 % | 1.85 → 1.14 MB | −38.2 % |
| dense_150x150_half (11 191 pairs) | 432.51 → 76.37 ms | −82.3 % | 530.67 → 101.24 ms | −80.9 % | 6.90 → 4.48 MB | −35.1 % |
| multi_component (18 408 pairs) | 192.73 → 136.03 ms | −29.4 % | 203.24 → 154.66 ms | −23.9 % | 7.89 → 2.76 MB | −65.0 % |
| assessment_load (500 rows into DuckDB) | 841.1 → 4.74 ms | −99.4 % | 948.8 → 5.22 ms | −99.5 % | 0.051 → 0.007 MB | −87.2 % |

The follow-up is at or below baseline R2 on every one of these in median, P95 and peak memory.
Between hardened R2 and the follow-up — the same code measured twice — the session's differences were
up to 3.8 % in the median and up to 5.6 % at P95 in this run (18.8 % and 34.7 % in earlier run 2): that is the
measurement noise against which the OSM numbers above should be read.

### Known limitations (follow-up)

- **The fixed cost is not back at R2's.** On a two-relation extract the assembly step costs about
  53 → 68 → 63 ms in CPU time (baseline R2 → hardened R2 → follow-up, single thread, measured apart from the
  benchmark): the checks added since R2 still have to be planned, and folding three statements into one
  recovered only part of it. At 400 relations the follow-up is level with or ahead of baseline R2 in the
  benchmark (2 threads) because the normalisation runs on the second thread and the surrounding stage lost
  fixed cost. **On a single thread**
  at 400 relations the assembly step alone was 121.3 → 133.6 → 124.4 ms: 9 ms better than hardened R2 but
  still about 3 ms (2–3 %) above baseline R2; the whole stage was 218.5 → 234.1 → 202.4 ms, below both.
- **Peak memory above the small extract is level with hardened R2, not below it, and both are above
  baseline R2.** One run of the stage, median of 5 fresh processes: see the table. The follow-up's medians
  at 2 000 and 8 000 relations are within 1 % of hardened R2's with fully overlapping ranges; the gap to
  baseline R2 (+3–4 % at 2 000 relations, +10 % at 8 000) came in with the hardening and is first visible
  now that the subprocess's own peak is measured. Its cause was not investigated and it was not reduced in
  this pass.
- The slice and chunk sizes (64 / 512 relations, 8 slices, 250 000 ways) and the `auto` resource rule are
  PROPOSED engineering values measured on synthetic extracts on one laptop, not calibrated on a county
  extract or on a 2–4 GB device; no run on such a device has been made. They cannot change a result.
- Slices raise CPU time while lowering wall-clock time; on a machine whose cores are busy the gain shrinks.
- The stable id rests on a release contract that code cannot enforce: a MINOR/PATCH release that did change
  rows would keep the id. `compare` across the two releases would show it (it compares content), and
  `build_fingerprint` identifies the build — but only if someone compares.
- An execution resumed by a later build contains stages of both; its rows carry the `pipeline_version`
  that wrote them (footprints written before the failure keep the earlier release).
- `assess` still opens DuckDB with its fixed 2 GB / 4 threads (`quality.py` was not touched); only `run` has
  `auto`.
- Nothing in this pass was run on the real Nairobi / Nakuru / Mombasa acquisition: every number is from
  synthetic extracts, and the raw data was not read.
- A relation is still normalised twice per run — once by the check, once by `build_footprints` for the
  stored footprint (same expression). Handing the first result on would save ≈ 40 µs per relation; it was
  left because relations are a small fraction of the footprints and it would couple two stages.
- Extension installation on first use still needs the network; there is no offline bundle.
- The hardening limitations still apply; the test floor (`ci/baselines/test-floors.json`, 164 at the time) was
  again not raised although the suite then ran 233 tests. It is now 571 (2026-11-30).

## Stage 3 — first real-data execution (Nairobi, Nakuru, Mombasa; pipeline 1.2.2 + two memory fixes)

The first execution on the acquired data, 2026-11-27, from `5bff617` (M4 code identical to `a71eb47`). It is a
real-data **execution** record: no reference sample exists, so nothing below is evidence of completeness,
precision, recall or positional accuracy (Stage 4), and nothing is an acceptance of M4 or a licence clearance.

**Where it is.** Outside the repository and outside the raw acquisition, under
`~/.local/share/pe-m4-building-inventory-stage3/trajectory-unresolved-e72daafb/` (the On Frontier trajectory label —
`oak` / `elm` — was not visible to the executing workspace and was not guessed; the directory is keyed by the
session id):

| Path | Content |
|---|---|
| `runs/m4run-315a9a014dfc261d-20261127T110745Z/` | **the inventory**: `inventory/source_footprints/source=<s>/county=<c>.parquet`, `inventory/source_occurrences/source=<s>/occurrences.parquet`, `inventory/building_candidates/county=<c>.parquet`, `inventory/candidate_members/county=<c>.parquet`, `diagnostics/`, `reference/`, `reports/`, `run-manifest.json` (GeoParquet, zstd, EPSG:4326; the run directory is 3 377 160 255 B = 3.38 GB, of which `inventory/` is 2.71 GB — *Stage 3 hardening*, D.1) |
| `evidence/` | preflight, per-county execution manifests / accounting / coverage / geometry QA / duplicates / exclusions / H3 res-9 coverage dataset (`county=<c>/`), consolidated reports, `comparison/canonical-comparison-manifest.json`, `performance.json`, provenance checks, raw-immutability and output-integrity records, the two failure diagnoses, `tests.json` |
| `runs/m4run-315a9a014dfc261d-20261127T104351Z/` | the first, failed execution (no manifest — `load_run` refuses it), kept as it stopped |
| `tools/`, `logs/` | the preflight / run wrapper / evidence scripts and the process logs |

```bash
PY=.ci-work/venvs/twin/bin/python; export PYTHONPATH=..
S=~/.local/share/pe-m4-building-inventory-stage3/trajectory-unresolved-e72daafb; R=$S/runs/m4run-315a9a014dfc261d-20261127T110745Z
$PY -m PE.twin.inventory summary $R [--county nakuru | --report source-accounting]    # inspect
$PY $S/tools/preflight.py $S && $S/tools/run_full.sh $S                                # reproduce (new execution directory)
$PY $S/tools/build_evidence.py $S RUN_DIR SEGMENT_LOGS FAILED_LOGS                     # rebuild the evidence
$PY -m PE.twin.inventory compare RUN_DIR_A RUN_DIR_B                                   # compare two executions
```

**Sources used.** Google Open Buildings V3 (S2 tiles 179, 183, 185), Microsoft release 2026-11-12 (the seven
quadkeys of the acquisition manifest, read as GeoJSON lines) and OSM (`kenya-latest.osm.pbf`, replication
timestamp in `reports/source-integrity.json`) — the pipeline's registered sources and default `run`. The source
catalogue (03) lists OSM as a footprint source (DS-BLD-006) but has no "required" column; including it follows the
accepted default and is not a new source decision. Boundaries: geoBoundaries `KEN-ADM1-32016919` (operational
baseline), processing extent = baseline ∪ OCHA COD-AB (ADR-0012).

**Integrity evidence — three kinds, kept apart.** *Reused, not re-executed:* the acquisition manifest's SHA-256 and
`gzip_integrity = PASS` for 10/10 files. *Lightweight, before the run* (`evidence/preflight.json`): presence, size
against the manifest, gzip header and first record, boundary identities, tile footprints. *Performed by the
execution itself:* `run` hashes every raw file before and after (its run-identity and immutability contract — the
SHA-256 of every input is part of `processing_run_id`); all ten equal the manifest, the PBF's MD5 equals its sidecar
and its SHA-256 is now on record, and the raw directory was unchanged afterwards. No targeted integrity check was
triggered and `verify-sources --gzip` was not run.

**Results** (source occurrences → source footprints → run-scoped candidates; there are no "final entities" in M4):

| | Nairobi KE-30 | Nakuru KE-31 | Mombasa KE-28 | total |
|---|---:|---:|---:|---:|
| baseline area, km² (EPSG:32737) | 705.288 | 7 459.325 | 226.337 | |
| Google footprints included | 841 471 | 1 323 367 | 300 578 | 2 465 416 |
| Microsoft footprints included | 408 306 | 732 496 | 184 710 | 1 325 512 |
| OSM footprints included | 537 263 | 1 060 142 | 64 297 | 1 661 702 |
| excluded `below_min_area` (Google / OSM) | 572 / 5 769 | 687 / 6 528 | 151 / 90 | 1 410 / 12 387 |
| **candidates** | **1 552 454** | **2 530 113** | **481 293** | **4 563 860** |
| … single-source / multi-source consistent | 1 355 044 / 178 596 | 2 038 857 / 460 842 | 417 455 / 62 122 | |
| … ambiguous / within-source duplicate | 18 787 / 27 | 30 381 / 33 | 1 706 / 10 | |
| … `review_required` | 1 006 042 | 1 074 951 | 267 091 | 2 348 084 |
| H3 res-9 cells centred in the baseline / without any source footprint | 6 108 / 1 380 | 64 932 / 24 728 | 1 965 / 176 | |

- **Accounting** (per file, the accounting domain): 45 518 001 input records (Google 33 466 982 rows, Microsoft
  3 986 623 lines, OSM 8 064 396 building elements) = 5 452 630 included + 13 797 excluded `below_min_area` + 34
  excluded without a usable geometry (OSM: 16 unclosed ways, 18 relations refused) + 40 051 540 outside the processing
  extent + 0 exact duplicates + 0 variants; **0 unaccounted**, for each of the 11 files, checked from the buckets,
  from the occurrence table and again from the exported Parquet files. Google's three row counts equal the
  provider's published `building_count`. Records outside the bbox prefilter are counted per file, not listed
  (unchanged R1 contract); a record without a county (outside, or no geometry) is never attributed to one.
- **Duplicates and conflicts.** The real files contain no byte-identical duplicate, no same-key variant and no
  attribute conflict inside the prefilter; that machinery is exercised by the fixtures only.
- **Attributes.** Microsoft `properties` is `{"height":null,"confidence":null}` on every one of the 3 986 623 lines of
  the seven acquired files: no height, no confidence, no feature id. (The pipeline keeps the payload of the 2 364 508
  lines inside the bbox prefilter only, which is what this record first reported; the other 1 622 115 were read in
  the hardening pass — *Stage 3 hardening*, D.2.) Google: confidence and area on each of the 4 761 336 rows inside
  the prefilter (0.65–0.984), no height; the 28 705 646 rows outside it were not examined for attributes.
- **Geometry.** Every stored geometry is non-empty, valid, POLYGON / MULTIPOLYGON, EPSG:4326 (re-validated from the
  exported files). 7 Microsoft source geometries were invalid: repaired, recorded in `geometry_ops`, flagged
  `repaired_invalid_source_geometry`; the source geometry is kept verbatim beside the normalised one for every row.
- **County assignment** (unchanged policy): one county per footprint — the largest share of its area in the
  baseline polygon; `within` / `straddles_boundary` (5 727 included footprints) / `crosscheck_extent_only`
  (62 132). Nothing is clipped or duplicated into two counties.
- **Grouping safeguards.** All 701 630 multi-member candidates that are not `ambiguous` are full cliques of
  `likely_same` links; candidate geometry is the representative member's, unmodified; no assessment was run, so no
  reference match exists, let alone became an identity.
- **Coverage.** The acquired tiles' footprints cover 100 % of each processing extent (PASS). *Acquisition
  completeness is NOT_VERIFIED:* the Microsoft catalogue lists a second file for quadkey 300111202 under
  `RegionName=Africa` (653 B) that intersects Mombasa and was not acquired; its content is unknown to this run.
  A cell without source footprints is an observation about the sources, not about buildings.

**Two defects found by the real data, and their fixes** (the only code changes; rows unchanged, `OUTPUT_SCHEMA`,
`MATCH_RULESET`, every parameter and `PIPELINE_VERSION` unchanged — raising the version is left to the release):

1. `ingest.consolidate_occurrences` — the attribute-agreement aggregate (ordered / DISTINCT lists per footprint,
   which DuckDB cannot spill) ran for every footprint and failed with `OutOfMemoryException` at the 3 GB `auto`
   limit on 4 761 336 Google occurrences, every one the only occurrence of its footprint. It now runs for footprints
   with several occurrences; the others get the row the aggregate would give them, directly. Verified equal to the
   `a71eb47` statement on all 4 761 336 real occurrences (0 differing rows, equal types).
2. `matching.build_candidates` — eight per-candidate aggregates were CTEs of one statement and exhausted the limit
   together (4 563 860 candidates); the `a71eb47` statement also fails at a 5 GB limit on this 7.8 GB machine, so no
   supported setting avoids it. Each is now materialised on its own by the SELECT it had, and joined as before.
   Verified equal to the `a71eb47` statement on the real data county by county (all 4 563 860 candidates and
   5 452 630 member rows, 0 differing).

**Recovery actually exercised.** Execution 1 failed in `ingest:google` and was left as it stopped (`state.json`
`failed`, no manifest, nothing exported). Execution 2 failed in `candidates`; after fix 2 it was continued with
`--resume` — the six completed stages were skipped, the manifest records both builds and two attempts of that
stage. Other recovery behaviour (interrupted export, MAJOR refusal) is covered by the fixture tests only.

**Measured** (i7-8665U, 8 logical CPUs, 7.8 GB RAM, WSL2, shared with another job; DuckDB 1.5.6, 3 GB / 4 threads;
acceptance threshold **NOT_APPROVED** — no real-data budget exists): stages 2 272 s in total — Google 645 s,
Microsoft 171 s, OSM 146 s, footprints 388 s, matching 301 s, candidates 116 s, export 460 s, reports 35 s,
boundaries 8 s; wall-clock of the two process invocations 3 237 s including the failed stage attempt and the raw
snapshots; CPU 8 147 s; peak RSS 3.93 GB; peak work database + spill 22.8 GB (sampled every 15 s; the 24.5 GB first
reported included 1.72 GB left on disk by the failed first execution); run directory 3.38 GB; 3.94 GB compressed
input. Per-county times are not separable (shared ingestion).

**Limitations.** Developer-machine run; no reference data; the trajectory label is unrecorded; the unacquired
Microsoft file above; boundary is the operational baseline, not a legal one; licensing unchanged (ADR-0008 OPEN);
the two fixes were verified for equality of rows, the remaining statements of the pipeline were not profiled for
memory at larger scales; the full `candidates` statement was never completed by the `a71eb47` code on this data, so
its equality with the fix is established per county, not in one pass. *Stage 3 hardening* (next section) corrects
three figures of this record, settles two of its open questions and lists what is still unresolved.

## Stage 3 hardening — equivalence, bounded memory, reconciled record (no production change; pipeline 1.2.2)

A targeted pass on the committed Stage 3 implementation (`e9c698b`), 2026-11-27. **No production code changed**:
`ingest.py` and `matching.py` are as committed (their `code_sha256` `30e25458…` is the build that completed the
Stage 3 execution). What changed is `twin/tests/test_inventory.py` (six more test cases, one strengthened) and
this document. It is not a new county execution: the Stage 3 outputs and the raw acquisition were read, never
written. Each item carries one label — `RESOLVED`, `UNRESOLVED`, `NOT VERIFIED` or `NOT APPLICABLE`; no proposed
threshold became an approved one.

Evidence for this pass (outside the repository, beside the Stage 3 directory it does not touch):
`~/.local/share/pe-m4-building-inventory-stage3/hardening-484744e1-77c6dec8/evidence/` — `stage3-reconciliation.json`,
`microsoft-reconciliation.json`, `candidate-differential-verification.json`, `ingest-differential-verification.json`,
`calibration-candidates-*.jsonl`, `tests.json`; the scripts that wrote them are in `../tools/`.

### A. Candidate aggregation: exact differential equivalence — `RESOLVED` (artificial inputs; real data per county)

`build_candidates` writes eight per-candidate aggregates (`cand_mem`, `cand_intra`, `cand_ext`, `cand_cov`,
`cand_so`, `cand_ac`, `cand_det`, `cand_lic`) one after the other and joins them. The tests now hold the function
**as it was at `a71eb47`** — one statement with eight CTEs — as a test-only reference
(`_s3_reference_build_candidates`; byte-identical to the baseline function body, checked against git) and compare the
two on the same inputs:

- **What is compared:** `candidate` — all 40 columns, every row — and `candidate_member` — all 5 columns, every
  row; column names, order and SQL types; rows as multisets in both directions (`EXCEPT ALL` each way, geometry by
  its WKB bytes), so a missing, an additional and a repeated row each show. On the hand-made input the rows are
  compared a second time value by value in Python.
- **Hand-made input** (26 footprints, one of them excluded, and 23 pairs → 12 candidates, 25 member rows; 0 rows
  differ either way). The test
  asserts that each behaviour occurs: single-member candidates; two- and three-source groups; within-source
  duplicates; three kinds of ambiguous group (a chain that is not a clique, a clique with two members of one
  source, four members with a pair missing); links inside a candidate, including a review link; links leaving a
  candidate with review, geometry-conflict and likely-duplicate flags alone and combined; coverage flags (one, two
  on one member, one on an excluded footprint); shared-origin pairs inside a candidate, in both directions, and
  between two candidates (not counted); attribute conflicts; representative choice by source priority, then
  confidence, then id; candidates with no confidence at all; NULL licence ids alone and beside a licence; a member
  in another county than its candidate; an excluded footprint and a pair that ends on it.
- **Seeded random inputs:** 24 seeds, 3 840 footprints → 1 495 candidates, 3 664 member rows, in two databases; in
  one the optimised implementation runs first, in the other the reference. 0 rows differ either way.
- **The comparison is not blind.** In the test, one changed value, one missing row, one repeated row and one changed
  column type are each reported. Outside the test suite, ten deliberately wrong copies of the optimised function —
  one mutation in each of the eight aggregates, two in the final join — were each reported as different by both
  inputs (10 / 10; the unmutated control: equal).
- **Real data** (Stage 3, unchanged): 0 differing rows county by county over all 4 563 860 candidates and 5 452 630
  member rows. The `a71eb47` statement never completed on the three counties at once, so there is no one-pass
  comparison on the real data — `NOT VERIFIED`, and not obtainable on the Stage 3 machine.

Candidate semantics, match rules, representative priority, the `candidate_id` construction and the output schema
are untouched; production has one implementation.

### B. Ingestion aggregation: equivalence — `RESOLVED`

The existing reference test compared what reaches `stg` and was complete for that: single occurrences with values,
with a NULL attribute and with every attribute NULL; byte-identical copies within a file and across files; variants;
a value against NULL; several conflicting attributes; roles, file lists, conflict lists and accounting; equality
with the aggregate over all footprints. Three things it could not see, now covered by one parametrised test
(`…occ_agg_working_table_equals…`, shapes *mixed*, *all single*, *all multi*):

- the working table `occ_agg` itself, captured just before it is dropped and compared with the `a71eb47` aggregate
  over all footprints (the test helper's SQL is the statement the baseline module executes, checked against git):
  the same 13 columns in the same order with the same SQL types — `VARCHAR`, `BIGINT`, `VARCHAR[]`, `BIGINT`,
  `BIGINT`, 5 × `DOUBLE`, `VARCHAR`, `VARCHAR[]`, `VARCHAR` — and 0 rows differing either way. That includes the
  three compared attributes that never reach `stg` (provider latitude and longitude, `properties`) and the "no
  conflict" representation: an **empty list, not NULL**, and the text **`{}`**, from the direct insert exactly as
  from the aggregate (`1`, `0`, `0` are inserted into `BIGINT` columns; `[]::VARCHAR[]` and `'{}'` are what
  `list_filter(…)` and `to_json(map_from_entries([]))::VARCHAR` give for a footprint without a conflict);
- conflicts in the provider centroid and in `properties` alone, every attribute conflicting at once, and the two
  edges of the split — no footprint reaches the aggregate (the real Stage 3 data) and every footprint does;
- a second source in the same working tables is left exactly as staged; each occurrence's role and `duplicate_of`.

Seven deliberately wrong copies of the optimised function (NULL instead of `{}`, NULL instead of the empty list, a
wrong occurrence or duplicate count, attributes in another order, singles dropped, another threshold for "several")
were each reported by this comparison (7 / 7); the earlier `stg`-level test alone would not have seen the first.

### C. Bounded memory — three kinds of evidence, kept apart

| Kind | Ingestion (`consolidate_occurrences`) | Candidates (`build_candidates`) |
|---|---|---|
| **Synthetic regression test** (routine CI; artificial rows) | 300 000 footprints, 300 010 occurrences, of which 8 footprints with several occurrences; **256 MB**, 2 threads, file database: optimised completed in 7.9 s; the eight multi-occurrence footprints went through the full duplicate / conflict aggregation (asserted value by value). The `a71eb47` aggregate on the same rows and limit: `OutOfMemoryException` (recorded, not asserted) | 300 000 footprints, 237 500 pairs, 150 000 candidates; **384 MB**, 2 threads, file database: optimised completed in 8.3 s; all eight aggregates produced with the expected row counts (150 000 / 100 000 / 62 500 / 33 334 / 5 000 / 6 250 / 150 000 / 150 000), statuses, review reasons, corroboration and licence lists as expected in closed form; no working table left. The `a71eb47` statement on the same rows and limit: completed in 9.6 s, tables equal on every column and row |
| **Synthetic one-off measurement** (not in CI; same generator, larger) | — | 1 800 000 footprints, 1 425 000 pairs, 900 000 candidates at **768 MB**: optimised completed; the `a71eb47` statement failed with `OutOfMemoryException` in the eight-CTE statement — measured twice, the same both times (optimised 58 s and 56 s). At 256–512 MB and up to 720 000 footprints the two behaved alike (both completed, or both failed in a statement the fix did not touch) |
| **Real-data execution** (Stage 3) | `a71eb47` failed at the 3 GB limit on 4 761 336 Google occurrences; the fix completed the stage (645 s) | `a71eb47` failed at 3 GB — and at 5 GB — on 4 563 860 candidates; the fix completed the stage on resume (116 s) |
| **`NOT VERIFIED`** | any extent larger than the three counties; a source with millions of multi-occurrence footprints (the aggregate still runs for those) | any extent larger than the three counties; see the next paragraph |

What the synthetic tests do **not** show: that a county, or anything larger, fits a given machine. They show that
the optimised statements complete a fixed artificial workload under a fixed limit and give the right rows. Both
tests write their size, limit, runtimes and both outcomes to the JUnit report (`s3_ingest_*`, `s3_candidates_*`
suite properties); neither depends on the reference failing.

*Found while calibrating — a limit the fixes do not move* (`NOT VERIFIED` at county scale): at small limits the
binding statement of `build_candidates` is the unchanged one that writes `candidate_member` (an ordered
`string_agg` per candidate), not the aggregates: on the synthetic workload 1 800 000 footprints did not fit 512 MB
and 3 600 000 did not fit 1 GB, in the optimised and the `a71eb47` code alike. The real 5 452 630 member rows fitted
3 GB. How much larger an extent would fit is unmeasured.

### D. The Stage 3 record, reconciled against the files

1. **Output size — `RESOLVED`.** Nothing is missing or counted twice; the two figures measure different sets of
   files, in decimal gigabytes:

   | Scope (under `runs/m4run-315a9a014dfc261d-20261127T110745Z/`) | Bytes | GB (10⁹) |
   |---|---:|---:|
   | the whole run directory, 49 files — the "3.4 GB" (`du -sh` prints 3.2G: binary units) | 3 377 160 255 | 3.377 |
   | every file with `county=<name>` in its path — the three county figures | 2 834 579 522 | 2.835 |
   | … Nairobi / Nakuru / Mombasa | 1 018 714 470 / 1 516 634 918 / 299 230 134 | 1.019 / 1.517 / 0.299 |
   | … of which `diagnostics/match_pairs/` (not inventory) | 648 435 662 | 0.648 |
   | files not partitioned by county — the difference | 542 580 733 | 0.543 |
   | … `inventory/source_occurrences/` (per source) | 528 242 332 | 0.528 |
   | … cross-county diagnostics, reference, reports, logs, manifest, state, licence notes | 14 338 401 | 0.014 |
   | `inventory/` alone (footprints 1.350, occurrences 0.528, candidates 0.725, members 0.111) | 2 714 389 105 | 2.714 |

   A second figure was wrong and is corrected above: "peak work database + spill 24.5 GB" was the size of the work
   directories of *both* executions; 1.72 GB of it was the failed first execution's database. The accepted
   execution's own peak was 22.8 GB.
2. **Microsoft attribute denominator — `RESOLVED`.** 3 986 623 is every line of the seven acquired files; 2 364 508
   is the lines inside the bbox prefilter, the only ones whose `properties` the pipeline keeps (in
   `source_occurrences`); 1 325 512 are the included footprints; 1 622 115 lines lie outside the prefilter. The
   Stage 3 statement was supported for 2 364 508 only. A read-only scan of all seven files now supports it for the
   whole acquisition: `properties` is `{"height":null,"confidence":null}` on 3 986 623 of 3 986 623 lines (0 with a
   height, 0 with a confidence, 0 with a feature id, 0 unparseable). It says nothing about files that were not
   acquired. For Google the corresponding statement still covers the 4 761 336 rows in the prefilter only —
   `NOT VERIFIED` beyond them.
3. **Microsoft index completeness — `UNRESOLVED`.** The acquired catalogue (`dataset-links-2026-11-12.csv`, 30 108
   rows) has eight rows for the seven acquired quadkeys: the seven `RegionName=Kenya` files that were acquired and
   one `RegionName=Africa` file for quadkey `300111202` (653 B, same upload date) that was not — one of 219 small
   `Africa` files in the catalogue. Its content is `NOT VERIFIED`: it is not in the acquisition and nothing was
   fetched. From its size alone it holds about 5–7 building features (653 B of gzip is what five to seven features
   of the acquired file of the same quadkey compress to) — an inference, not an observation. So the Microsoft
   acquisition is complete for `RegionName=Kenya`; it is **not established as complete for Mombasa**, whose whole
   extent lies in that quadkey (about 4 % of its area). The possible effect is bounded: a handful of Microsoft
   footprints against 184 710 included for Mombasa; no accepted record changes; Nairobi and Nakuru are not
   concerned. *Smallest next action (owner):* acquire that one file through the existing acquisition procedure and
   look at it; if none of its features intersects the Mombasa processing extent, record that and close the item,
   otherwise decide whether a handful of footprints warrants a new execution.
4. **OSM source policy — `RESOLVED` as a finding; the decision stays with the owner.** The catalogue (03) lists OSM
   buildings (DS-BLD-006) among the footprint sources of every county and gives no source a required or optional
   status; no other project document makes OSM mandatory or excludes it (ADR-0008, which covers its ODbL
   share-alike question, is OPEN). The pipeline registers three sources and `run` takes all three by default;
   `--sources google,microsoft` is supported. The execution used the default: OSM was **included by default**, not
   because a document requires it. Nothing was approved or changed here.
5. **Still open, and not turned into a pass by the pipeline completing:** the trajectory label of the Stage 3
   directory (`UNRESOLVED`); licensing — ADR-0008 OPEN, no authorisation recorded for the M4 sources
   (`UNRESOLVED`); boundary authority — ADR-0012 OPEN, geoBoundaries is the interim operational baseline, legal
   status *derived* (`UNRESOLVED`); independent reference data — none exists (`UNRESOLVED` for M4); Stage 4
   precision, recall and positional accuracy (`NOT VERIFIED`); performance acceptance (`NOT APPROVED` — every figure
   is a measured baseline, every parameter PROVISIONAL or PROPOSED).

### E. Pipeline version — `RESOLVED`: no increment required, none made

`processing_run_id` hashes the MAJOR version only (*R2 follow-up*, B); the release beyond MAJOR and the code hash
are "on record, not hashed", and `build_fingerprint` — a hash of the identity, the release and the code — exists so
that two builds of one release line are told apart. The Stage 3 manifest does that: stages `boundaries` … `matching`
carry `m4build-845a7fefaa6d3651`, stages `candidates` … `reports` `m4build-949e0253bb6781d5`, whose `code_sha256` is
the committed code's. The fixes leave the rows as they were (A, B), so the contract asks for no MAJOR, schema or
ruleset change, and it does not ask for a PATCH per code change. Raising the version now would relabel the code
after the fact without changing the 1.2.2 written into the accepted outputs. What 1.2.2 cannot do is tell the
fixed code from `a71eb47` in the per-row `pipeline_version` column — only the manifest's code hash and build
fingerprint do. *Recommendation:* keep 1.2.2 here; raise PATCH to 1.2.3, with a line for the two fixes, when the
owner next cuts a release (earlier passes each did — a convention of this file, not a rule of the contract).

### F. What acceptance still needs

Stage 3 produced and accounted for the inventory; this pass established that the two fixes do not change it. Neither
is acceptance of M4. Still required: the owner's decisions under D.3–D.5; an independent reference sample and the
Stage 4 assessment (`assess`), which alone can give precision, recall, duplicate and positional figures; approved
thresholds in place of the PROVISIONAL / PROPOSED ones; a legal review before any distribution.

## Project-held footprints (pipeline 1.3.0, `pe-m4-inventory/2`, `pe-m4-run-identity/2` — all unchanged; 2026-12-04)

Owner decision D-1 (approved 4 December 2026) names three source categories for permanent identities: Google,
Microsoft and **project-held building documents and footprint information**. The pipeline had no way to carry the
third; 1.3.0 adds it as an optional fourth source, `project`:

- **Selecting it.** `--sources google,microsoft,osm,project` (`RunConfig.sources`). It is not in the default
  selection: a run that does not select it has the same rows and the same `processing_run_id` as under 1.2.2 (the
  selected sources and the input checksums are what the id hashes; the MINOR release keeps the id — R2 follow-up).
- **Files.** GeoJSON Features, one per line, gzip or plain, listed in the acquisition manifest
  (`m4-acquisition-manifest.json`) with `"source": "project"`, a `tile_id` (a document id), `path`, `sha256` and —
  recommended — `source_release` (the release label recorded for the document; `UNKNOWN` otherwise). They are
  checksummed and read exactly like the Microsoft files (`ingest.stage_project` → `stage_microsoft(source_key=
  "project")`): the locator is the physical line, `properties.height` / `properties.confidence` are read when present.
- **Identity of the records.** Source key `project`, source id `footprints.project_held` (twin migration `0015` adds
  the `data_source` row), footprint-id prefix `prj:`, licence id `licence:project_held` — the licence is the
  document's and is recorded as NOT VERIFIED; a document whose terms forbid keeping its geometry does not belong in
  the acquisition.
- **Matching.** Project-held footprints take part in the cross-source matching of a run like any other source.
  `representative_priority` is unchanged (Google, Microsoft, OSM); a `project` footprint is the representative of a
  group only when it is the group's only source — which outline is canonical was not decided by D-1 / D-2.
- **Not changed.** The coverage report and the H3 sampling frame count Google, Microsoft and OSM footprints per
  cell as before; a `project` footprint is counted among the candidates, not in a source column of its own.

Verified on the artificial fixture of `twin/tests/owner_decisions_support.py` (two runs with the four sources,
imported, admitted and matched: `twin/tests/test_identity_owner_decisions.py`) and by the unchanged M4 suite
(`twin/tests/test_inventory.py`, whose four version pins now read 1.3.0). No real project-held document has been
ingested.

### 1.3.1 (2026-12-05): the project data contract at the reader boundary (privacy)

A project-held document is whatever the project holds; a record may carry an owner's name, a phone number, an e-mail
address, an identity number or notes. Until 1.3.1 the reader copied `properties` verbatim into
`source_occurrences` (and from there into the twin's `m4_source_occurrence`, `source_record` and `v_source_record`,
which every twin credential reads) and the first 300 characters of a rejected LINE into `rejected_records` (→
`m4_rejected_record`). From 1.3.1 (`ingest.PROJECT_RETAINED_PROPERTIES`):

- **Kept:** the geometry and the two attributes the source record names — `height` and `confidence` — as numbers
  (a non-numeric value is dropped). `source_properties` of a project record is `{"height": …, "confidence": …}`.
  Who holds the document, its licence and release stay recorded per FILE in the acquisition manifest.
- **Dropped at the reader:** every other property, nested objects, and members added inside the geometry object; the
  excerpt of a project record is the parsed geometry (WKT) or a fixed marker for a line that could not be parsed —
  never the line.
- **Unchanged:** Google, Microsoft and OSM rows; the record hash (`record_sha256`, SHA-256 of the line as read) and
  the footprint key, which are one-way digests; `processing_run_id` (a PATCH release). Rows of a run with project-held
  records differ in those two columns from a 1.3.0 build of the same run — no real project-held document was ingested
  before this change.

Test: `twin/tests/test_project_source_privacy.py` (a synthetic document full of invented personal data, through the
run, the twin import and admission, the API, the 3D tiles and every log).

## Tests

```bash
ci/test-backend.sh twin                                    # the whole twin suite (PostgreSQL + PostGIS needed)
ci/test-backend.sh twin tests/test_inventory.py            # the M4 tests only (artificial fixtures, no real data)
```

Stage 3 (`test_s3_*`, nine test cases; artificial inputs — regression evidence, not a county-scale proof):

- *ingestion* — `consolidate_occurrences` gives the rows of the aggregate over all footprints on a mixed fixture;
  its working table `occ_agg` equals that aggregate in column names, order, SQL types and every row, for a mixed
  input and for the two edges (no footprint, every footprint with several occurrences); 300 000 footprints fit
  256 MB with the multi-occurrence ones still fully aggregated;
- *candidates* — `candidate` (40 columns) and `candidate_member` equal the pre-Stage-3 eight-CTE statement, kept in
  the test file as a reference, on every column and row in both directions, on a hand-made input holding every
  behaviour and on 24 seeded random inputs; each per-candidate aggregate is a statement of its own and the
  statement that writes `candidate` aggregates nothing; 300 000 footprints fit 384 MB with all eight aggregates
  checked against closed-form expectations and no working table left.

The two memory tests record their size, limit, runtimes and the outcome of the pre-Stage-3 statement on the same
input in the JUnit report; they never require that statement to fail. See *Stage 3 hardening*, A–C.

The follow-up's tests (`test_r4_*`): the assembly step's statement budget on a small extract, with every
check expression and the three tolerances still in the statement that writes the result, and the second
pass only where the grid moved the vertices; identical rows — every column, to the last bit — sliced or
not, on 1–8 threads, chunked or not, and from one execution to the next; `processing_run_id` equal across
PATCH and MINOR releases and code changes, different for a MAJOR release and for every parameter, input,
source or engine change; a full run by another PATCH release under the same id, `compare` passing with the
version-column tolerance and failing on one changed value; a failed execution resumed by a later PATCH
release (builds and per-stage release recorded) and refused by a MAJOR one; `auto` resources, extension
loading without `INSTALL`, and atomic, durable checkpoint writes.
