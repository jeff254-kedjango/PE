# 11 — Milestone 5.1: permanent asset identity foundation, candidate evidence and controlled admission

> Status: **IMPLEMENTED, backend only** (M5.1a), **hardened in M5.1b** (migration `0008`, importer 1.1.0 —
> [§12](#12-m51b-hardening)). **M5.1 is not signed off:** the full-scale real-data population is NOT VERIFIED and
> is **DEFERRED — POST-ENGINEERING DATA POPULATION** (owner sequencing direction of 2026-12-01: it follows the
> software engineering phase, and real-world matching evaluation follows it). It is executed once, then
> ([full-scale runbook](m5-1/full-scale-runbook.md)). The importer's engineering is verified now, on the
> representative sample ([acceptance register §2.1](engineering-acceptance-register.md)). The schema, services and importer
> described here exist and are tested. Nothing in this document is a policy approval, a licence clearance or an
> accuracy result.
> **2026-12-04 — Owner decisions:** **D-1 — APPROVED, 4 December 2026** and **D-2 — APPROVED, 4 December 2026**;
> **D-3 — DEFERRED**. Migration `0015` installs the admission policies and the matching authorisation; §7.2 and §11
> carry dated corrections and [§13](#13-owner-decisions-d-1-and-d-2-2026-12-04) describes what was implemented and
> verified. Still neither a licence clearance nor an accuracy result.
> What M5.1 does **not** contain is listed in [§11](#11-limits-of-m51-and-what-m52-builds-on).
> Decisions behind it: [ADR-0003](decisions/ADR-0003-permanent-weespas-identity.md),
> [ADR-0004](decisions/ADR-0004-provenance-and-confidence-envelope.md); model:
> [04](04-spatial-asset-data-model.md); foundation: [08](08-m2-spatial-foundation.md).

Reports of this stage (measured results, each claim classified PASS / FAIL / NOT VERIFIED / NOT APPLICABLE):

| Report | File |
|---|---|
| Migration acceptance | [m5-1/migration-acceptance.md](m5-1/migration-acceptance.md) |
| Data ingestion and accounting | [m5-1/ingestion-and-accounting.md](m5-1/ingestion-and-accounting.md) |
| Performance and resources | [m5-1/performance-and-resources.md](m5-1/performance-and-resources.md) |
| Security and privilege impact | [m5-1/security-and-privileges.md](m5-1/security-and-privileges.md) |
| Browser-testing readiness for M5.2 | [m5-1/browser-testing-readiness.md](m5-1/browser-testing-readiness.md) |
| Owner decisions (D-1, D-2 approved 4 December 2026; D-3 deferred; others as recorded there) | [m5-1/owner-decisions.md](m5-1/owner-decisions.md) |
| **M5.1c** verification closure: what M5.1b changed, the acceptance evidence, performance status (not yet measured), limits | [m5-1/m5-1c-verification.md](m5-1/m5-1c-verification.md) |
| **M5.1b** full-scale import: audit, runbook, final acceptance requirements | [m5-1/full-scale-runbook.md](m5-1/full-scale-runbook.md) |

## 1. What M5.1 delivers

| # | Capability | Where |
|---|---|---|
| 1 | Permanent identity: issuance of `wsp:<kind>:<ULID>`, a ledger that makes an identifier unusable a second time, immutability | migration `0007`; `twin/identity/admission.py` |
| 2 | Persistent source records with deterministic occurrence keys; persistent candidates, members and every evaluated pair | migration `0006`; `twin/identity/importer.py`, `datasets.py` |
| 3 | Controlled admission of a candidate into `asset`, under an approved policy, idempotent and safe under concurrency | migration `0007`; `twin/identity/admission.py` |
| 4 | Source cross-references (`asset_xref`), first geometry version (`asset_geometry_version`), lifecycle and lineage safeguards | migration `0007`; `twin/identity/lifecycle.py` |
| 5 | A repeatable, resumable, verifiable import of an M4 run | `python -m PE.twin.identity import` |

M4 is consumed as it is: `twin/inventory` is unchanged and its outputs and the raw acquisition are only read.

## 2. Baseline and what the inspection established

Starting commit `68b03bf019f95e48b2ba0fde73803cffe0b9b91e` on `main` (two local M4 commits ahead of
`origin/main` at `5bff617`), working tree clean, one worktree.

| Finding | Evidence | Consequence |
|---|---|---|
| The M2 asset tables hold no inventory | No migration or program writes `asset`; only tests insert simulated rows | M5.1 starts from an empty registry |
| `twin_worker` cannot create temporary tables, indexes or truncate | `ops/db/privileges.py`; `twin/tests/test_privileges.py` | The staging area is part of the schema (`m4_stage_*`) |
| The source catalogue had Google and OSM footprints, not Microsoft | `0001_foundation.sql` | `0006` adds `footprints.microsoft_global_ml_buildings` and `m4.building_candidates`, nothing cleared |
| M4 footprint ids are content-derived; Microsoft records have no native id; Google `full_plus_code` repeats (42 codes on 84 footprints in the real run) | `twin/inventory/ingest.py`; the real run | A separate deterministic occurrence key (§3) |
| The real M4 run is complete and matches its manifest | §2.1 | Used as input, read-only |
| `10-m4-building-inventory.md`, referenced by `twin/inventory/README.md`, does not exist | `docs/insar-city-digital-twin/` | Documented; not created here (M4 documentation is not reopened) |
| `08-m2-spatial-foundation.md` §10–§12 still contain placeholders | the file | Documented; unchanged |
| 04 calls the catalogue id (`DS-BLD-002`) the `source_id`; the implemented `data_source.source_id` is `footprints.google_open_buildings` with `catalogue_ref = DS-BLD-002` | `0001_foundation.sql` | The implemented columns are used |
| 04 describes `asset_xref(wsp_id, …)`; the implemented table references `asset_uid` | `0002_assets_observations.sql` | The implemented key is used; `wsp_id` is one join away |

### 2.1 The M4 input actually available

Run `m4run-315a9a014dfc261d`, execution `m4run-315a9a014dfc261d-20261127T110745Z`, pipeline 1.2.2, output schema
`pe-m4-inventory/2`, under `~/.local/share/pe-m4-building-inventory-stage3/trajectory-unresolved-e72daafb/runs/`.
`run-manifest.json` SHA-256 `5a05aad3b8f539b23a51b2005b4408d01c8e6756aaae585455786437bbd4fdfc`; run directory
3 377 160 255 B. The raw acquisition (`~/.local/share/pe-m4-building-inventory`, manifest SHA-256 `56f0ce76…f81e58`)
is referenced through the 17 hashed inputs of the run manifest and was not opened.

| Dataset (28 files) | Rows |
|---|---:|
| `source_occurrences` (3 files) | 9 271 116 |
| `source_footprints` (9 files) | 5 466 427 (5 452 630 included, 13 797 excluded `below_min_area`) |
| `building_candidates` (3 files) | 4 563 860 |
| `candidate_members` (3 files) | 5 452 630 |
| `match_pairs` (3 files) | 6 826 901 (974 193 `likely_same`, 2 013 652 `review`, 3 839 056 `distinct`) |
| `shared_origin_pairs` | 7 411 |
| `coverage_flags` | 381 356 |
| `rejected_records` | 34 |
| `osm_relations` / `osm_relation_members` / `h3_r9_frame` / `county_boundaries` | 1 438 / 3 086 / 74 445 / 3 |

The candidate and member counts equal the reference figures of the assignment. Every file's size and SHA-256
equal the manifest (checked by the importer before anything is read).

## 3. Three identity levels and their identifiers

| Level | Identifier | Scope | Stable when … | Never |
|---|---|---|---|---|
| 1 Source record | `source_record_key` = `srk1:` + 32 hex | one occurrence of a record: source, release, file content, locator | the same release and the same file are imported again (it hashes the file's SHA-256, the locator and the record hash) | a building identity; stable across releases |
| 1 (M4's view) | `footprint_id` (`gob:` / `msb:` / `osm:`…) | a source record's content within a source; stored per run | the content is unchanged (Google: plus code + WKT; Microsoft: geometry text) — an OSM element keeps its id when its geometry changes | unique across sources; a building identity |
| — | row / line number, OSM element id | a locator inside one file | — | an identity |
| 2 Candidate | (`processing_run_id`, `candidate_id`) | one M4 processing run | never across runs: the id embeds the run and hashes the member set | a permanent identity |
| 3 Canonical asset | `wsp:<kind>:<ULID>` (`asset.wsp_id`); relational key `asset.asset_uid` (UUID) | the platform | always: immutable, never reused | derived from geography, source or run |

`source_record_key` is computed **in the database** by `twin_source_record_key(source_id, source_release,
file_sha256, source_locator, record_sha256)` — SHA-256 over those five values joined by newlines, first 32 hex
digits. `twin/identity/keys.py` holds the same rule for independent verification. Per source:

- **Google Open Buildings** — `full_plus_code` is kept as `source_native_id` and flagged
  `source_native_id_unique = false` where it repeats. Records are distinguished by the key (file SHA-256,
  `csv_data_row:<n>`, record hash).
- **Microsoft** — no native id exists in the files. The key is release + file SHA-256 + `geojsonl_line:<n>` + the
  SHA-256 of the line. A line number alone is never treated as an identity: a changed file has another SHA-256
  and therefore other keys.
- **OpenStreetMap** — `way/<id>` / `relation/<id>` is kept as `source_native_id`, with the extract's replication
  timestamp as the release. The key is release + file SHA-256 + `osm_element:<type>/<id>` (M4 records no
  per-element hash). The element id is never used as an asset identity.

Source-record key stability, candidate continuity and `wsp_id` stability are three different measurements
(`twin/identity/measure.py`, §9); none of them is taken as proof of another.

## 4. Schema

Two additive migrations. Every table is owned by `twin_owner`; grants come from the role model.

### 4.1 `0006_m5_identity_evidence` — evidence

| Table | Key | Content | Mutability |
|---|---|---|---|
| `m4_run` | `run_no` (identity); UNIQUE `processing_run_id` | the logical M4 run: evidence class, run identity, config hash, match ruleset with its rules and thresholds, parameters, engine | append-only |
| `m4_import` | `import_uid`; UNIQUE `generation_uid`; at most one `evidence_load` per run | one imported manifest: kind, execution id, manifest SHA-256, importer, `completed_at`, `reconciliation` | closed once (guard) |
| `m4_import_dataset` | (`import_uid`, `path`) | every dataset of the manifest: rows, bytes, SHA-256, content digest, `load` / `register_only` + reason | append-only |
| `m4_import_batch` | (`import_uid`, `path`, `batch_no`) | the checkpoint of each committed batch: first row, rows read / inserted / already present | append-only |
| `m4_import_event` | `event_uid` | started, resumed, completed, replayed, verified, verification_failed, correction | append-only |
| `source_release` | `release_no`; UNIQUE (`source_id`, `source_release`) | a release of a catalogued source, with the release evidence the run recorded | append-only |
| `source_file` | `file_no`; UNIQUE (`release_no`, `file_sha256`) | a raw file: SHA-256, path, bytes, tile, locator kind | append-only |
| `source_record` | `source_record_key` | one occurrence: file, locator, native id, record hash, the source's own attribute values | append-only |
| `m4_source_occurrence` | (`run_no`, `source_record_key`) | what the run made of the occurrence: footprint key, role (primary / exact duplicate / variant), disposition, county | append-only |
| `m4_source_footprint` | (`run_no`, `footprint_id`) | the source footprint: source geometry verbatim (`geom_source_wkb`), normalised geometry, attribute conflicts and their values, status and exclusion reason, QA flags | append-only |
| `m4_footprint_key` | (`run_no`, `footprint_id`) | the register of a run's footprint identifiers, one narrow row per footprint: the foreign-key target of everything that refers to a footprint (§6.5) | append-only |
| `m4_rejected_record` | (`run_no`, `record_key`) | records without a usable geometry, with reason and raw excerpt | append-only |
| `m4_candidate` | (`run_no`, `candidate_id`) | the candidate group as M4 exported it, with its geometry and review reasons | append-only |
| `m4_candidate_member` | (`run_no`, `candidate_id`, `footprint_id`); UNIQUE (`run_no`, `footprint_id`) | membership | append-only |
| `m4_match_pair` | (`run_no`, `pair_id`) | every pair M4 evaluated: IoU, overlap, centroid distance, Hausdorff, area ratio, source confidences, height agreement, rule, confidence, band, flags | append-only |
| `m4_shared_origin_pair` | (`run_no`, `pair_id`) | the shared-origin diagnostic with its thresholds | append-only |
| `m4_coverage_flag` | (`run_no`, `footprint_id`, `other_source_key`) | possible-merged-footprint flags | append-only |
| `m4_diagnostic_record` | (`run_no`, `dataset`, `record_key`) | OSM relation assembly rows and the H3 res-9 sampling frame, row by row as `json` | append-only |
| `m4_stage_*` (9, UNLOGGED) | index on `batch_no` | one batch in flight; empty at every commit | transient |

Relationships (foreign keys): `m4_source_occurrence → source_record → source_file → source_release → data_source`;
`m4_source_footprint → m4_source_occurrence` (its primary occurrence) and `→ data_source`;
`m4_footprint_key → m4_source_footprint` (one key per footprint);
`m4_candidate → m4_footprint_key` (representative); `m4_candidate_member → m4_candidate, m4_footprint_key`;
`m4_match_pair → m4_footprint_key` (both ends); `m4_shared_origin_pair → m4_match_pair`;
`m4_coverage_flag → m4_footprint_key`; `m4_source_occurrence → m4_run`; `m4_import → dataset_generation`.
A reference to a footprint key is a reference to a stored footprint: a key cannot exist without its footprint
(foreign key) and no footprint is without its key (reconciliation).

Indexes besides the keys: `ix_m4_candidate_geom` (GiST), `ix_m4_match_pair_a` / `_b`,
`ix_source_record_native` (partial), `ix_m4_import_event_import`, `ux_m4_import_evidence_load` (partial unique).
Indexes are kept to what integrity and the lookups of §10 need: every index of a multi-million-row table is
maintained during the load, because the runtime role cannot build one afterwards. Geometry columns are `geometry(Geometry, 4326)` with
`ST_IsValid AND NOT ST_IsEmpty` checks.

Views: `v_source_record` (a key resolved to file and release), `v_m4_import_status` (complete / incomplete).

Reused M2 structures, not duplicated: `dataset_generation` (the run manifest verbatim, one row per imported
manifest, `source_system = 'm4_inventory'`), `publication_event` (registered / refused), `processing_run` and
`processing_input` (the run and its 17 hashed raw inputs plus the manifest itself), `provenance` (one record per
source layer `source_footprints:<source>` and one for `building_candidates`), `data_source`.

`data_source` additions (reference rows): `footprints.microsoft_global_ml_buildings` (DS-BLD-004) and
`m4.building_candidates` (derived). Licences are recorded as found; `licence_verified = false`,
`internal_use = not_authorized`, `distribution_clearance = pending_legal_review`, `legal_review = pending`.

### 4.2 `0007_m5_identity_admission` — identity

| Table | Key | Content | Written by |
|---|---|---|---|
| `wsp_identity_ledger` | `wsp_id`; UNIQUE `asset_uid` | every identifier ever issued | the `asset` insert trigger only; append-only |
| `identity_policy` | (`policy_id`, `policy_version`) | an admission policy: scope, actor kinds, admissible M4 statuses, maximum sources, source list, review flag rule, minimum detection confidence, validation reference, approval reference, validity | migrations only |
| `match_validation` | `validation_id` | approved validation evidence for a match ruleset | migrations only |
| `identity_decision` | `decision_uid`; total order `decision_seq` | every decision about a candidate: admit, reject, hold_unresolved, reopen — with basis, reason, policy, actor, evidence snapshot, time | `twin_worker`; append-only |
| `identity_admission` | `asset_uid`; UNIQUE (`run_no`, `candidate_id`); UNIQUE `idempotency_key`; UNIQUE `decision_uid` | the admission: candidate, decision, request hash, geometry basis, geometry hash, representative footprint, geometry provenance | `twin_worker`; append-only |
| `identity_admission_member` | (`asset_uid`, `footprint_id`); UNIQUE `source_record_key` | the member source records an admission rested on | `twin_worker`; append-only |
| `match_label_set`, `match_label` | `label_set_id`; `label_uid` | labelled pairs for future validation | `twin_worker`; append-only |

Functions: `twin_mint_wsp_id(kind)`, `twin_candidate_state(run_no, candidate_id)`,
`twin_source_record_key(…)` (0006). None is `SECURITY DEFINER`.

Triggers (all bind the owner role too):

| Trigger | On | Enforces |
|---|---|---|
| `trg_asset_ledger` | `asset` AFTER INSERT (statement) | the identifier goes on the ledger; a second issue fails on the ledger's primary key |
| `trg_wsp_identity_ledger_guard` | ledger BEFORE INSERT | the ledger is written only through an asset insert |
| `trg_asset_admission_required` | `asset` AFTER INSERT, deferred | a building that is not simulated has an admission at COMMIT |
| `trg_identity_decision_check` | `identity_decision` BEFORE INSERT | the state rules and, for `admit`, the policy and evidence rules of §7 |
| `trg_identity_decision_complete` | `identity_decision` AFTER INSERT, deferred | an `admit` decision has its admission at COMMIT |
| `trg_identity_admission_check` | `identity_admission` BEFORE INSERT | admit decision of the same candidate; active building; origin matches the evidence class; geometry basis is the candidate's |
| `trg_identity_admission_complete` | `identity_admission` AFTER INSERT, deferred | all members recorded with their own source record; geometry version 1 equals the candidate geometry; one cross-reference per member |
| `trg_asset_lifecycle_check` | `asset` BEFORE UPDATE | an admitted asset that is not active is not changed again (only retired → active) |
| `trg_asset_status_lineage` | `asset` AFTER UPDATE OF status, deferred | a lineage event of the matching kind in the same transaction |
| `trg_asset_lineage_check` | `asset_lineage` BEFORE INSERT | named assets exist; shape of each event kind |

Views: `v_candidate_identity` (every candidate with its identity state and, if admitted, its asset),
`v_identity_admission` (an admission with its decision, policy, evidence and asset),
`v_match_label_measure` (precision and recall of the `likely_same` band against stored labels).

Changes to M2 objects — all widening, none destructive:

- `asset_lineage.event_type`: the CHECK is re-created as a superset (`duplicate_correction`, `retirement`,
  `reinstatement` added; the six existing values stay).
- `asset_lineage.change_class`: a new STORED generated column — `physical_change`, `representation_change` or
  `administrative_correction`, derived from the event type.
- `asset`, `asset_lineage`: additional triggers. The M2 guards (`trg_asset_guard`,
  `trg_asset_lineage_append_only`, …) are unchanged.

`asset_uid` stays the UUID relational key; `wsp_id` keeps its format CHECK and UNIQUE constraint; `asset.status`
keeps its five values. No `provisional` status exists and no candidate state is stored on `asset`.

### 4.3 `0008_m5_identity_hardening` — M5.1b (additive; `0006` and `0007` are byte-identical to M5.1a)

| Object | Kind | Enforces |
|---|---|---|
| `trg_m4_import_batch_check` on `m4_import_batch` | BEFORE INSERT, row | a checkpoint is the next link of its dataset's chain: batch number = previous + 1, first row = rows already checkpointed, never beyond the manifest's rows, never for a completed import or a registered-only dataset |
| `trg_m4_candidate_sealed`, `trg_m4_candidate_member_sealed`, `trg_m4_footprint_key_sealed`, `trg_m4_match_pair_sealed` | AFTER INSERT, statement (over the rows actually stored) | nothing is added to the candidates, members, footprint keys or pairs of a run whose evidence load is complete; a replay stores nothing and passes |
| `trg_asset_xref_source_record` on `asset_xref` | BEFORE INSERT, row | a cross-reference whose `external_id` is a source record key (`srk1:…`) is written only by the admission that rested on that record, or by a duplicate correction of the same transaction; other reference kinds (M5.2) are untouched |
| `ux_asset_xref_open_source_record` | partial unique index (`valid_to IS NULL AND external_id LIKE 'srk1:%'`) | a source record has at most one open cross-reference |
| `asset_wsp_id_canonical_ulid` | CHECK, `NOT VALID` (new rows) | an identifier of an asset that is not simulated is a canonical ULID: first character `0`–`7` (a 128-bit value) |
| `v_m4_import_accounting` | view | per dataset of an import: expected, checkpointed, stored, already present, outstanding, first / last commit, status |

All bind the owner role as well; none is `SECURITY DEFINER`. Six guards are added to the role model
(`ops/db/privileges.py`), so `audit`, `runtime_self_check` and the readiness gate report a missing or altered one.

## 5. Privileges

The role model (`ops/db/privileges.py`, `TWIN`) is extended, not changed:

- 23 new tables are in `append_only`: `twin_worker` holds SELECT and INSERT on them, never UPDATE or DELETE.
- `identity_policy` and `match_validation` are in `migration_only`: runtime roles read them; only a migration
  (the owner role) writes them. A runtime credential cannot approve its own policy.
- `m4_import` is the one new mutable table; its guard lets an import be closed once and never deleted.
- `twin_api` holds SELECT only, on the new tables and views as on the old ones.
- 11 new guards are registered, so `audit`, `runtime_self_check` and the readiness gate report a missing,
  disabled or altered one (M5.1b: 6 more — §4.3).

Details and the tests behind each line: [m5-1/security-and-privileges.md](m5-1/security-and-privileges.md).

## 6. The importer

`python -m PE.twin.identity import RUN_DIR --evidence-class real_data` (as `twin_worker`, after the readiness
gate). It reads a complete M4 run directory and writes evidence only.

0. **Preflight (M5.1b, optional but recommended before a long import).** `python -m PE.twin.identity preflight
   RUN_DIR --evidence-class … --data-dir PGDATA`: manifest, key components, files, columns, raw-input provenance,
   available memory, free disk against an estimate, and the state of an earlier import of the run — nothing is
   written.
1. **Gates, before any write.** The manifest is complete and of schema `pe-m4-inventory/2`; no source id or
   release contains a control character (they are hashed, newline-joined, into the source record key); every dataset file
   has the size and SHA-256 the manifest records; every dataset is known (an unknown one is refused, never
   skipped); the files have the expected columns; the evidence class is stated (`real_data` or
   `artificial_test_fixture`; a sample directory states `real_data_sample` itself); no other import of the run
   is in progress (advisory lock).
2. **Registration, one transaction.** `dataset_generation` (manifest verbatim), `publication_event`,
   `processing_run`, `processing_input`, `provenance`, `m4_run`, `m4_import`, `m4_import_dataset`,
   `source_release`, `source_file`. A source file must be one of the hashed inputs of the manifest. For an
   artificial fixture the provenance is `simulated`, with a simulation run, so it can never be read as real.
3. **Load, one transaction per batch** of `--batch-rows` file rows (default 500 000), in dependency order:
   occurrences → footprints → rejected records → candidates → members → pairs → shared-origin pairs → coverage
   flags → diagnostics. `COPY` into the staging table in chunks of `--chunk-rows` (default 50 000 — the only
   rows held in memory); the batch's checks (missing keys, another run's rows, invalid or empty geometry,
   references to rows that were not imported, duplicates) in one pass; `INSERT … SELECT … ORDER BY` the final
   table's primary key `… ON CONFLICT DO NOTHING`; the checkpoint row; staging emptied. A failed check rolls
   the batch back and reports the number of offending rows. A batch is written in key order so that the large
   primary-key indexes grow sequentially instead of at random positions (§6.5). M5.1b: before a dataset is read its
   checkpoints must form one chain from row 0; an occurrence's locator must be well-formed for its file's kind and
   an OSM native id must be its typed element (`way/…`, `relation/…`); and in a first load every row of a batch
   must be new — a row already stored under the same key fails the batch at once (it used to surface only at the
   final reconciliation). One log line per committed batch (rows, %, rows/s, peak RSS).
4. **Completion, one transaction.** Per dataset the checkpointed rows equal the manifest; per table the stored
   rows equal the expected rows; twenty integrity counts are zero (§6.2); M4's own input accounting is restated
   from the stored rows. Only then `completed_at` and `reconciliation` are set.

Parquet files are streamed through DuckDB and Arrow; memory is bounded by one chunk. Nothing is written to the
run directory.

### 6.1 Repeat, resume, replay, refusal

| Situation | Behaviour |
|---|---|
| The same run directory again, import complete | nothing is written (`already_complete`) |
| The same run directory, import incomplete | continues after the last checkpoint (`resumed`); any batch size |
| `--replay` on a complete import | every row is staged again; `ON CONFLICT` must absorb all of them — one stored row is an error |
| The same execution id with another manifest | refused: a changed manifest is not a repeat |
| A file that differs from the manifest | refused before any write |
| Another execution of the same `processing_run_id` | recorded as `equivalent_execution` (no rows loaded) only if every dataset has the same row count and content digest; otherwise refused, with a `publication_event` of action `refused` |
| Another `processing_run_id` (other inputs, release, parameters, ruleset) | a distinct run; source records already stored are not stored again |
| A run whose source **release** changed while a file did not (same SHA-256) | the file is registered once per release; its records get the new release's keys and are stored once (M5.1b — M5.1a failed here: §12) |
| A second importer of the same run at the same moment | refused (advisory lock per run); with `--wait-for-lock-s N` it waits — for the server backend of a killed importer to end |
| The run recorded under another evidence class | refused |

Uniqueness that backs this: `m4_run.processing_run_id`, `dataset_generation (source_system,
external_generation_id)`, `m4_import.generation_uid`, the partial unique index on the evidence load of a run,
`source_record_key`, and the primary keys of every evidence table.

### 6.2 What is reconciled

Integrity counts that must be zero: footprints whose primary occurrence disagrees; occurrences classified into a
county without a footprint; excluded occurrences that are neither a footprint nor a rejected record; included
footprints in no candidate; members that are not included footprints; candidates whose member count or
representative disagrees with their members; `likely_same` pairs spanning two candidates; grouped candidates not
connected by their `likely_same` pairs; source-record keys that do not recompute; two source records at one
locator of one file; footprints and footprint keys that do not correspond; footprint and candidate geometries whose SHA-256 (of the WKB hex, M4's rule) differs from the recorded hash; admissions without an asset.
Added in M5.1b: footprints without a footprint key; rejected records without their excluded occurrence; footprints
whose source differs from their source record's; members whose source differs from their footprint's; source files
of the run that are not hashed inputs of its manifest; rows left in staging by the import.

The stored reconciliation also carries, per dataset and in total, the whole accounting chain: rows expected
(manifest) = rows read = rows staged = rows checked = rows stored, rows already present = 0, rows rejected by the
importer = 0 (a row that fails a check fails its whole batch, which is not stored), rows checkpointed, rows
reconciled — and the checkpoint chain of every dataset. The same per dataset, live: `v_m4_import_accounting`
(`python -m PE.twin.identity status --datasets`).

`verify RUN_ID --run-dir RUN_DIR --deep` re-hashes the files, repeats the reconciliation and reads **every row
back** in the file's own column layout — including the columns that are stored normalised and rebuilt by joins —
comparing an order-independent digest of the rows with the file's.

### 6.3 What is loaded and what is only registered

All datasets of the run are loaded except `county_boundaries` (3 rows): it is reference geometry of the M4 run,
not identity evidence, and the twin's boundaries are the M3 administrative units. It is registered in
`m4_import_dataset` with its checksum and that reason. The JSON reports under `reports/` are not loaded;
`source-accounting.json` is read at completion and its per-source figures are stored in the reconciliation.
Records outside M4's bbox prefilter are counted per file by M4 and never listed (M4's accounting contract); the
difference is quantified per source in the reconciliation.

### 6.4 Samples

`python -m PE.twin.identity sample RUN_DIR --out DIR --candidates N --seed S` writes a deterministic, stratified
subset as a run directory of its own (strata: county × source combination × M4 candidate status; every stratum
is represented). Core candidates carry all their members and every pair M4 evaluated on them; the candidates at
the other end of those pairs are added whole so that every reference resolves. A sample has its own run identity
`<parent>+sample-<hash>` with `subset_of = <parent>` and evidence class `real_data_sample`; a production policy
cannot admit anything from it.

### 6.5 Three choices that make the load scale

Each was made after a full-scale attempt showed the cost of the simpler form
([performance-and-resources.md §4](m5-1/performance-and-resources.md)).

1. **Batches are large and written in key order.** Most keys of the evidence are hashes (source-record keys,
   footprint ids, candidate ids): in file order they arrive at random positions of their index. With 50 000-row
   transactions in file order the load slowed from 15 s to 30 s per batch within the first 4 million rows, the
   hash-keyed indexes missing the buffer cache on every insert. A batch is now up to 500 000 rows, sorted by the
   final table's primary key before it is inserted.
2. **Two large secondary indexes were removed** that only repeated what the keys guarantee: a unique index on
   (`file_no`, `source_locator`) — now a reconciliation check — and an index on the occurrence's footprint key,
   which no query of M5.1 needs.
3. **References to a footprint go to a narrow key table.** A foreign-key check locks the row it finds. With
   candidates, members and pairs referencing the footprint table itself, 24 million checks rewrote its wide rows
   (two geometries each, 5 GB at full scale) at random: the candidate stage ran at about 1 000 rows per second.
   `m4_footprint_key` holds one small row per footprint and is the target of those references.

What stays random by nature: the footprint → candidate membership index, the two footprint indexes of the pair
table, the native-id index, and the check of a footprint against its primary occurrence.

## 7. Admission

### 7.1 States of a candidate

A candidate's state is its latest decision in `identity_decision`; it is never a column of `asset` and never a
column of `m4_candidate`.

| State | Latest decision | Meaning | May be admitted |
|---|---|---|---|
| `candidate` | none, or `reopen` | imported evidence; addressable by (`processing_run_id`, `candidate_id`) | yes, under a policy |
| `unresolved` | `hold_unresolved` | an identity question is open (duplicate, split, merge, distinctness) | no |
| `rejected` | `reject` | must not become an asset | no (a reviewer may `reopen`) |
| `admitted` | `admit` | has an asset; final for the candidate | — |

Transitions the database refuses: any decision after `admit`; `admit` unless the state is `candidate`; `reopen`
unless rejected or unresolved, and unless by a reviewer; repeating `reject` / `hold_unresolved`;
`hold_unresolved` on a rejected candidate.

### 7.2 Policies

A policy is a row of `identity_policy`, written by a migration with the owner's approval reference. **No policy
is installed**, so nothing can be admitted in a database migrated from this repository. Rules a policy states:
which actor kinds may decide (`system`, `reviewer`), which M4 candidate statuses are admissible, the maximum
number of sources in a group, an optional list of admissible sources, whether candidates flagged for review are
admissible, an optional minimum detection confidence (an unknown confidence fails it), and the geometry basis.

> **Correction, 2026-12-04.** "No policy is installed" described M5.1 until migration `0015`. Since **D-1 — APPROVED,
> 4 December 2026**, five production policies are installed (§13.1); a test database still has none of its own, and a
> production policy admits neither a fixture nor a sample.

Rules no policy row can relax (constraints and the decision trigger):

- An automatic (`system`) policy admitting groups of several sources needs a `match_validation` record of the
  same scope; a production validation must rest on an independent reference. No validation record exists:
  **automatic cross-source merging is disabled.** A `reviewer` deciding one candidate is not an automatic merge.
  *(Correction, 2026-12-04: **D-2 — APPROVED, 4 December 2026**. Migration `0015` records the Owner's authorisation
  as `match_validation` rows with `basis = owner_authorisation`; a MEASURED production validation still needs an
  independent reference, and none exists — §13.2.)*
- An automatic policy cannot list the M4 statuses `ambiguous` or `within_source_duplicate`.
- An automatic admission of a group requires every pair of its members to be `likely_same` in the stored pair
  evidence; a chain A–B, B–C without A–C is refused whatever M4 labelled the group.
- The evidence import of the run is complete.
- Scope: a `test_fixture` policy admits `artificial_test_fixture` runs only; a `production` policy admits
  `real_data` runs only — never a sample, never a fixture.
- A source record backs one admission only (`ux_identity_admission_member_record`): a candidate of another run
  that contains an admitted record is refused, naming the existing asset.

M4 match confidences are recorded in the decision's evidence; they are not used as admission authority.

### 7.3 The admission transaction

`admit(processing_run_id, candidate_id, policy_id, policy_version, idempotency_key, actor, actor_kind, basis,
reason)`:

1. advisory transaction lock on the candidate (the decision trigger takes the same lock);
2. an admission with this idempotency key exists → the same request returns it (`idempotent_replay`), another
   request raises `IdempotencyConflict`; the candidate is already admitted → its identity is returned
   (`candidate_already_admitted`);
3. the evidence snapshot is assembled: the candidate, its members with their source records and releases, every
   pair among the members, the links to other candidates by band, the run, the policy;
4. `identity_decision` (the trigger decides); `asset` with `twin_mint_wsp_id('building')`, status `active`,
   origin `external_reference` (or `simulated` for an artificial fixture); `identity_admission`;
   `identity_admission_member`; `asset_geometry_version` 1; `asset_xref`;
5. COMMIT — the deferred checks run; any failure rolls everything back, including the ledger entry.

### 7.4 Cross-references and geometry of an admitted asset

- `asset_xref`: one row per member source record — `source_id` (the catalogue row), `external_id` = the
  `source_record_key`, `source_version` = the source release, `match_method = 'm4_candidate_member'`,
  `match_confidence` = the candidate's M4 match confidence for a group and NULL for a single record,
  `review_state = 'auto_accepted'` (system) or `'reviewed'` (reviewer). The source's native id is in
  `source_record.source_native_id`. An `external_id` is never a `wsp_id`. Nothing writes an `asset_xref` for a
  candidate that is not an asset.
- `asset_geometry_version` 1 is the candidate's geometry, which M4 defines as the representative member's
  normalised geometry, unmodified. The basis (`m4_representative_member_geometry`), the geometry hash, the
  representative footprint and the provenance record of the representative's source layer are stored in
  `identity_admission`. Source footprint geometries stay in `m4_source_footprint`, independent of the asset.
- InSAR `building_id` (AOI-scoped row index), Weespas `property.id` (a listing) and Commerce `shop.id` (a
  business) are not cross-referenced in M5.1 and no catalogue row is added for them: nothing in M5.1 produces
  such a reference, and inventing one would be a false statement about a physical building. They belong to M5.2.

## 8. Lifecycle and lineage

`twin/identity/lifecycle.py` — each operation is one transaction and writes its lineage event:

| Operation | Status | Lineage event | `change_class` |
|---|---|---|---|
| `retire` | active → retired | `retirement` | administrative_correction |
| `reinstate` | retired → active | `reinstatement` | administrative_correction |
| `demolish` | active → demolished | `demolished` | physical_change |
| `correct_duplicate` | active → retired | `duplicate_correction` (from the duplicate, to the survivor) | administrative_correction |
| `merge_into` | active → merged | `merge` (from the absorbed, to the survivor) | physical_change |

A duplicate correction retires the duplicate, closes its open cross-references and records them again on the
surviving asset; it is never a `merge` and the duplicate never gets status `merged`. The identifier of every
asset involved is unchanged and stays on the ledger. A split, and a merge or replacement that needs a new
successor identity, are not offered: a new identity is created only by an admission, and admitting a successor
belongs to the adjudication work of M5.2 (the lineage vocabulary and the database rules already cover them).

## 9. Measurement, prepared and not yet provable

- `match_label_set` / `match_label` hold labelled pairs (`same`, `different`, `split`, `merge`,
  `not_a_building`), each referring to two stored footprints and, where M4 evaluated the pair, to that pair. No
  pair evidence is created for a pair M4 never evaluated.
- `measure.match_quality()` reports auto-merge precision and match recall per county from those labels. It
  returns PASS or FAIL only for an `independent_reference` label set with at least 500 pairs in the county;
  otherwise NOT_VERIFIED. The thresholds (0.97, 0.90, 500) are PROPOSED (05 §6.2). **No labels exist.**
  *(2026-12-04: unchanged by D-2 — the values stay provisional quality targets, and the labels are D-3, deferred.)*
- `measure.run_continuity()` compares two imported runs level by level: source-record key stability, footprint
  content continuity, candidate continuity; canonical `wsp_id` stability is reported NOT_VERIFIED — it needs the
  persistent matching of M5.2 and two consecutive source releases, neither of which exists.

## 10. Operations

```bash
PY=.ci-work/venvs/twin/bin/python; export PYTHONPATH=..
export TWIN_DATABASE_URL=postgresql+psycopg2://twin_worker@db:5432/twin        # password: PGPASSFILE
RUN=~/.local/share/pe-m4-building-inventory-stage3/trajectory-unresolved-e72daafb/runs/m4run-315a9a014dfc261d-20261127T110745Z

# install / upgrade the schema (migration credential), as for every twin release
TWIN_MIGRATION_DATABASE_URL=… $PY -m PE.twin.migrate apply --database twin

# import the evidence of a run; the same command continues an interrupted import
$PY -m PE.twin.identity import "$RUN" --evidence-class real_data
$PY -m PE.twin.identity preflight "$RUN" --evidence-class real_data --data-dir "$PGDATA"   # before a long import (writes nothing)
$PY -m PE.twin.identity status                                  # complete / incomplete, rows checkpointed vs expected
$PY -m PE.twin.identity status --datasets                       # … and per dataset: expected, checkpointed, stored, outstanding

# verify: reconciliation again; with the run directory also the file checksums; --deep reads every row back
$PY -m PE.twin.identity verify m4run-315a9a014dfc261d
$PY -m PE.twin.identity verify m4run-315a9a014dfc261d --run-dir "$RUN" --deep
$PY -m PE.twin.identity import "$RUN" --evidence-class real_data --replay      # prove a re-load stores nothing

# a deterministic sample of a run, as a run directory of its own (no database involved)
$PY -m PE.twin.identity sample "$RUN" --out ~/somewhere/sample --candidates 100000 --seed m5.1

# inspect
$PY -m PE.twin.identity outcomes                                # candidates by identity state, per run
$PY -m PE.twin.identity show --run m4run-315a9a014dfc261d --candidate m4cand:9a014dfc261d:0f5fec340b6c09174144
$PY -m PE.twin.identity show --wsp-id wsp:building:01…          # admission record, cross-references, lineage
$PY -m PE.twin.identity continuity RUN_ID_A RUN_ID_B

# decide (admission is refused without an approved policy in force for the evidence; until 2026-12-04 none was
# installed — since migration 0015 the D-1 policies are: owner.d-1.google/1, owner.d-1.microsoft/1, owner.d-1.project-held/1 …)
$PY -m PE.twin.identity admit --run RUN_ID --candidate CANDIDATE_ID --policy POLICY_ID/VERSION \
    --idempotency-key KEY --actor WHO --reason WHY
$PY -m PE.twin.identity decide --run RUN_ID --candidate CANDIDATE_ID --decision hold_unresolved \
    --basis ambiguous_pairwise_evidence --reason WHY --actor WHO
```

SQL for the same questions: `SELECT * FROM v_m4_import_status;` · `SELECT * FROM v_candidate_identity WHERE
processing_run_id = … AND candidate_id = …;` · `SELECT * FROM v_identity_admission WHERE wsp_id = …;` ·
`SELECT * FROM v_source_record WHERE source_record_key = …;`.

Operational notes:

- An interrupted import leaves an incomplete import record and the rows of its committed batches; they are not
  usable (admission is refused) until the import completes. They cannot be deleted (append-only): finish the
  import. After a killed importer its server backend may still be finishing the statement it was in; it then rolls
  the batch back and releases the run's lock. Until it has, the same command answers *another import of run … is
  in progress*; `--wait-for-lock-s N` waits for it.
- `PE` must be importable as a package. In a checkout whose directory is not called `PE` (CI, worktrees), use a
  temporary alias: `ALIAS=$(mktemp -d); ln -s "$PWD" "$ALIAS/PE"; export PYTHONPATH=$ALIAS` — never a permanent
  symlink beside the checkout.
- The importer sets its own statement timeout (`--statement-timeout-s`, default 900 s) and `work_mem` (256 MB,
  for sorting a batch) per transaction; the runtime's lock and idle-in-transaction limits of `twin/db.py` apply
  unchanged.
- Staging tables are emptied by `DELETE` inside each batch transaction; the space is reclaimed by autovacuum
  (which must stay enabled). Batches reach staging through an index, so dead rows do not slow a batch.
- Benchmarks and acceptance scripts: `dev/m5/` (disposable clusters; evidence written outside the repository).

## 11. Limits of M5.1 and what M5.2 builds on

> M5.2 Workstream 1 is implemented: [12-m5-2-identity-operations.md](12-m5-2-identity-operations.md). The limits
> below are kept as they were recorded; where M5.2 addressed one, document 12 says how.

Not implemented, by scope: the Twin identity API and Weespas session authority; the Weespas resolver
re-pointing; InSAR, Weespas and Commerce cross-references; persistent matching across runs and releases; the
adjudication workbench and its decisions that create successor identities (split, merge into a new asset); any
frontend; parcels, dwellings and the property hierarchy.

Known limits of what is implemented:

| Limit | Effect on M5.2 |
|---|---|
| No admission policy and no validation evidence exist; no real candidate is admitted — **superseded 2026-12-04**: D-1 and D-2 are approved and migration `0015` installs the policies and the authorisation (§13); no real candidate has been admitted yet because the full-scale registration is post-engineering data population | The registry stays empty until the owner approves a policy ([owner-decisions](m5-1/owner-decisions.md) D-1, D-2) — approved 4 December 2026 |
| `source_record_key` changes with every changed file; nothing links an asset to the next release's records | M5.2 must add persistent matching before `wsp_id` stability can be measured |
| A candidate of a new run containing an admitted source record is refused, not linked | M5.2 defines the explicit continuity link; the refusal is the safe default until then |
| The full-scale real-data import has not completed (NOT VERIFIED; **DEFERRED — POST-ENGINEERING DATA POPULATION**) | M5.1 cannot be signed off until the one full-scale run passes ([runbook](m5-1/full-scale-runbook.md)); it runs after the engineering phase, and M5.2 work that needs the full inventory waits for it. It is not a prerequisite of the engineering phase |
| M4's `processing_run_id` does not hash the source release label: the same files under a new release label, with the same parameters, give the same run id — the importer refuses it as a non-identical execution of the imported run | An M4 matter (run identity); the refusal is safe. A new release that changes any file gives a new run id |
| Admission rules for asset kinds other than `building` do not exist; other kinds can still be inserted directly | Each later kind needs its own admission basis |
| Simulated assets can be inserted directly (M2 test and simulation fixtures) | Documented exemption; they are never real buildings (0002) |
| A lineage row's `recorded_by` is the database role; the acting person is inside `evidence_ref` (JSON) | M5.2's authenticated subject should become a column when the API exists |
| The pairwise-unanimity rule of the decision trigger cannot be reached with real M4 output (M4 labels such groups `ambiguous`, which no automatic policy may list); it is defence in depth and has no direct test | None |
| One interrupted import leaves unusable rows until it is finished; there is no purge | Operational: finish the import |
| Licences of the three footprint sources are not verified and no internal-use authorisation is recorded for them | [owner-decisions](m5-1/owner-decisions.md) D-4 |

## 12. M5.1b hardening

Starting commit `e56e2e9ad9d1c3e47566028e85d9a0845692ee8e`, committed as `976be504`. Everything of M5.1a above is kept.
(An `m5-1b-hardening.md` report was referenced here and never written; the verification of what M5.1b changed, with
its evidence, is [m5-1/m5-1c-verification.md](m5-1/m5-1c-verification.md).) In short:

| Area | M5.1b |
|---|---|
| Defect fixed | The importer joined each staged occurrence to **every** release of its source ever registered. A run whose release label changed while a file did not could not be imported at all (demonstrated on `e56e2e9`; importer 1.1.0 uses the releases of the manifest being imported) |
| Database (`0008`) | checkpoint chain; seal on the evidence of a completed import; source-record cross-references only through admission or duplicate correction, one open per record; canonical ULID for non-simulated identities; `v_m4_import_accounting` (§4.3) |
| Importer 1.1.0 | key-component gate; locator and OSM typed-element checks; fail-fast on rows already stored; checkpoint-chain verification; complete accounting chain and six more integrity counts in the reconciliation; per-batch progress; `preflight`; `status --datasets`; `--wait-for-lock-s` |
| Identifiers | `keys.py`: canonical ULID encode / decode / validate, verified against what the database mints |
| Tests | 22 new tests (`twin/tests/test_identity_hardening.py`), among them the importer as a real child process killed with SIGKILL, resumed by a new process and repeated; the Twin test floor is raised from 164 to the suite's actual count |
| Acceptance tooling | `dev/m5/`: migration acceptance to `0008`, security acceptance (privilege matrix and probes per role), import comparison against a baseline commit (not completed in M5.1b, and unable to prove which code it ran — replaced in M5.1c), full-scale audit; evidence under the ignored `.ci-work/m5-1b/` |
| Not done, by scope | no full-scale import (one run, deferred to after the engineering phase); no policy, no admission of real data, no calibration; nothing of M5.2 |


## 13. Owner decisions D-1 and D-2 (2026-12-04)

> - **D-1 — APPROVED, 4 December 2026** — Any qualifying building footprint represented in Google Maps, Microsoft Maps
>   or project-held documents is eligible for permanent `wsp_id` issuance without requiring a second source or D-3
>   confirmation. Incorrect footprints can be removed from active use through the identity lifecycle while preserving
>   identity history and audit records.
> - **D-2 — APPROVED, 4 December 2026** — Automatic real-world building matching is authorised across eligible source
>   evidence. Matching must retain evidence, scores, configuration and version information and support review,
>   reconciliation, correction and later calibration.
> - **D-3 — DEFERRED** — Independent real-world matching-quality evaluation using authorised staff/engineer reference
>   data remains scheduled for the post-engineering evaluation phase.

This section describes what migration `0015_owner_decisions_d1_d2.sql` and `twin/identity` do for the M5.1 part of
those decisions — admission, provenance, lifecycle. Matching, the automatic outcome and the D-3 preparation are in
[12 §14](12-m5-2-identity-operations.md#14-owner-decisions-d-1-and-d-2-2026-12-04). Everything stated here was run
(§13.6); nothing here is a licence clearance or an accuracy result, and no real candidate has been admitted — the
full-scale registration is data population, after the engineering phase.

### 13.1 How the pre-approval state was encoded, and what changed

Before 2026-12-04 the gate was the *absence of rows*: `identity_policy` and `match_validation` were empty, the
decision trigger of `0007` refuses an admission without a policy in force, and a table constraint refuses a
`system` policy over several sources without a validation record. Nothing else needed to be unlocked, and nothing
was: the triggers, constraints and credentials of §4.2, §5 and §7 are unchanged. Migration `0015` writes the rows —
with the migration credential, the only one that can — each carrying `approval_ref` "D-1 — APPROVED, 4 December 2026
— Project Owner" (or D-2, or both), `approved_at` 2026-12-04:

| Policy (scope `production`) | Admits | Rules |
|---|---|---|
| `owner.d-1.google/1` | single-source candidates of `footprints.google_open_buildings` | `system`; `max_sources = 1`; no confidence floor; flagged candidates included |
| `owner.d-1.microsoft/1` | … of `footprints.microsoft_global_ml_buildings` | as above |
| `owner.d-1.project-held/1` | … of `footprints.project_held` | as above |
| `owner.d-1-d-2.cross-source/1` | `multi_source_consistent` groups whose members are all from those three sources | `system`; `max_sources = 3`; unflagged only; rests on the D-2 authorisation `owner.d-2.m4-rule-baseline`; the trigger still requires every member pair to be `likely_same` |
| `owner.d-1.reviewer/1` | what a reviewer's adjudication admits (successor identities) | `reviewer`; the three sources; all four M4 statuses |

One qualifying source is sufficient: no second source, no detection-confidence floor (none was approved, and
Microsoft records carry none) and no D-3 confirmation are required. One policy per source category means a
restriction on one provider is applied by withdrawing that policy (a later migration sets `withdrawn_at`) without
stopping the others.

**Flagged candidates.** A candidate M4 flagged for review (a review-band or conflicting link to a neighbour) is
eligible: the flag is a question about the neighbour, not about the footprint. Two identities for one building are
prevented where they always were — by the registration's issuance guard (12 §4): the first of a flagged pair is
admitted, the second is held for review. A direct `admit` of one candidate bypasses that guard, as it always did;
population uses `register`.

**What D-1 does not cover.** OpenStreetMap is not one of the three named categories: an OSM-only candidate, and a
group with an OSM member, is `not_eligible` under every installed policy and stays a candidate. Samples of real
data and fixtures are admitted by no production policy (0007).

### 13.2 Sources and licensing

D-1's "Google Maps" and "Microsoft Maps" are implemented with the openly licensed releases M4 already ingests —
Google Open Buildings v3 and Microsoft Global ML Building Footprints (03, DS-BLD-002 / DS-BLD-004). No map service is
queried or scraped, and geometry is retained only for sources whose terms allow it
([ADR-0008](decisions/ADR-0008-licensing-strategy.md), note of 2026-12-04). Project-held documents are a new,
optional M4 source: `project` (`twin/inventory`, pipeline 1.3.0 — a run that does not select it has the same rows
and the same `processing_run_id` as before). Its files are GeoJSON-lines listed in the acquisition manifest with
`source: project` and their `source_release`; they are read by the reader that reads the Microsoft files, and keep
their own source id (`footprints.project_held`, added to `data_source` by `0015`), footprint-id prefix (`prj:`),
licence record and provenance layer. `0015` changes no licence state: `licence_verified`, `internal_use` and
`distribution_clearance` of every footprint source are as they were (D-4 stays open).

### 13.3 What an admission under D-1 records

Nothing was added to the admission transaction of §7.3; D-1 uses it as it is. For every identity: the decision with
its policy, actor, reason and the evidence it rested on (candidate, members, pairs, policy row with its approval
reference); the admission with the geometry basis and hash; one cross-reference per member source record with the
source id, the source release and the source-record key; the first geometry version with the provenance record of
the source layer; the source footprint as delivered (`m4_source_footprint.geom_source_wkb`), its normalisation
operations and the pipeline version. The four identifiers stay four things: candidate id (`m4cand:…`), source-record
key (`srk1:…`), footprint id (`gob:` / `msb:` / `prj:` …) and `wsp_id` (`wsp:building:…`); native application
identifiers are references (12 §11, 13).

Idempotency and concurrency are those of §7.3 and were re-verified for each source category: the same request
again returns the identity; another request for the same candidate returns it too; 25 concurrent admissions of one
footprint create exactly one identity. A second release of the same buildings issues no second identity:
unchanged records reconcile to the identity they already are, changed records are held by the issuance guard and
matched (12 §14.3).

### 13.4 Incorrect footprints (assignment §5.1)

No new mechanism: the lifecycle of §8 and M5.2.

| Case | Operation | What it does | What stays |
|---|---|---|---|
| the footprint is not a building, is in the wrong place, was withdrawn by its source | `lifecycle.withdraw_incorrect_footprint` (CLI `withdraw`) | a `retirement` event with actor, time, reason and kind; with `replacement_wsp_id`, a `replaced_by` event linking the identity that carries the correct footprint; status `retired` | the `wsp_id` and its ledger row, the asset row, the admission and decision with their evidence, every geometry version, every source reference, every earlier event |
| the right building with the wrong outline | `lifecycle.refine_geometry` | closes the current geometry version and records the corrected one with its provenance; a `geometry_refined` event | the identity (unchanged, still active), the earlier outline as a closed version |
| two identities for one building | `lifecycle.correct_duplicate` (or the `merge / duplicate_correction` adjudication) | the duplicate is retired, its references are carried to the survivor, a `duplicate_correction` event | both identifiers; never recorded as a merge |
| the withdrawal was the mistake | `lifecycle.reinstate` | the SAME identifier is active again | everything |

"Active operational use" is read from `asset.status = 'active'` everywhere: the spatial API's default answer
(`/v1/assets`, `status=active`), point resolution of native references (`references._target`), the matcher and the
issuance guard, the hierarchy rules, new native references (`0013` trigger). A withdrawn identity disappears from
all of them and is still returned when asked for explicitly (`status=retired` / `any`, `/v1/assets/{wsp_id}`, the
`identity` command), with its history and — where recorded — the identity it leads to. The 3D tilesets are static
artefacts built from an identity map: a withdrawal reaches them at the next build (the map is exported from
`v_candidate_resolution`; M6 tilesets were not rebuilt).

The identifier is never used again: `asset.wsp_id` is unique, the issuance ledger keeps the identifier whatever
happens to the asset row, and `asset`, the ledger, admissions, decisions, geometry versions and lineage refuse
DELETE (and the ledger and lineage every UPDATE) for every role.

### 13.5 Limits

- No real candidate has been admitted. The policies were exercised on an ARTIFICIAL run labelled `real_data` in
  disposable databases, which is what makes the production rows — and nothing a test installed — the deciding ones.
- OpenStreetMap footprints are outside D-1 as worded (§13.1) — an owner question if they are meant to be included.
- `replaced_by` is classed `physical_change` by the `change_class` column of `0007`; for a withdrawn incorrect
  footprint the event's evidence says `correction: incorrect_footprint`. The class of an existing event type was
  not redefined.
- The representative geometry of a cross-source group is still chosen by M4's `representative_priority`
  (Google, Microsoft, OSM; `project` last): D-1 / D-2 did not decide which source's outline is canonical.

### 13.6 Verification

Run on 2026-12-04 / 05 through the project's runner (`ci/test-backend.sh twin …`, throwaway PostgreSQL 14 + PostGIS
clusters, artificial fixtures only). The tests of this section are in `twin/tests/test_identity_owner_decisions.py`
(fixtures: `owner_decisions_support.py`); results and logs: §14.7 of
[12](12-m5-2-identity-operations.md#147-verification).

| Requirement | Test (`test_identity_owner_decisions.py`) |
|---|---|
| the decisions are recorded with date and authority; one source suffices; OSM not included; no licence state changed | `test_migration_0015_records_the_owner_decisions_with_date_and_authority`, `test_dates_are_the_owners` |
| single-source admission of a Google, a Microsoft and a project-held footprint under the INSTALLED production policies; no label, no measured validation, no second source; provenance preserved; four distinct identifiers; cross-source group = one identity | `test_d1_single_source_footprints_of_each_category_get_a_permanent_identity_under_the_installed_policies` |
| idempotent; a repeat and a second release issue no second identity | `test_d1_admission_is_idempotent_and_repeated_ingestion_never_issues_a_second_identity` |
| 25 concurrent admissions of one footprint → one identity (each source category) | `test_d1_25_concurrent_admissions_of_one_footprint_create_exactly_one_identity[project/google/microsoft]` |
| a policy admits only its own source; a production policy admits no fixture | `test_d1_policies_are_bound_to_their_source_and_to_real_evidence` |
| an incorrect footprint is withdrawn with actor / time / reason / replacement; gone from the API's default answer, point resolution and the matcher; ledger, admission, geometry, references, history intact; identifier never reissued (worker and superuser); nothing deletable; reinstatement keeps the identifier | `test_an_incorrect_footprint_is_withdrawn_from_every_active_surface_and_its_history_stays` |
| a wrong outline is corrected in place; the earlier geometry version is kept | `test_a_wrong_outline_is_corrected_in_place_and_the_earlier_geometry_is_kept` |
| project-held footprints are their own source in the pipeline (1.3.0) | `test_the_pipeline_keeps_project_held_footprints_as_their_own_source_and_is_unchanged_without_them` |

The bounded demonstration `dev/m5/d1_d2_demo.py` (disposable cluster, fixture footprints) admits under the installed
policies, re-registers, ingests a second release, matches, applies the automatic outcome, withdraws an incorrect
footprint and reverses one match, and prints what the database then holds; two consecutive runs gave the same
outcomes and counts (34 identities from release 1, 1 from release 2, 25 automatic matches, registry integrity PASS).
