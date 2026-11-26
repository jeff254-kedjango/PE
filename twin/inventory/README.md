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

- **Matching** (`MATCHING_STRATEGY` in every report): pairs with IoU ≥ 0.5 are eligible; a greedy
  one-to-one assignment takes them in the order IoU ↓ (rounded 1e-9), centroid distance ↑ (rounded
  1e-6 m), `reference_building_id` ↑, `candidate_id` ↑, accepting a pair only if neither end is used.
  Precision = one-to-one matched candidates ÷ candidates; recall = matched references ÷ references.
  The accepted pairs are listed in `one_to_one_matches`; `candidates_eligible_but_not_assigned` and
  `references_with_several_eligible_candidates` show competition. Greedy is deterministic but not a
  maximum-cardinality assignment; with IoU ≥ 0.5 conflicts are rare and the order is documented.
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

## Tests

```bash
ci/test-backend.sh twin                                    # the whole twin suite (PostgreSQL + PostGIS needed)
ci/test-backend.sh twin tests/test_inventory.py            # the M4 tests only (artificial fixtures, no real data)
```
