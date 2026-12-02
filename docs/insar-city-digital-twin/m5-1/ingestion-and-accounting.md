# M5.1 — data ingestion and accounting report

> What was imported, from what, and whether every record is accounted for. Evidence files (JSON, logs) are
> outside the repository under `~/.local/share/pe-m5-identity/b12d2391/evidence/`, written by
> `dev/m5/import_benchmark.py`. Environment: a developer machine, class **DEV** (05 §1.2) — see
> [performance-and-resources.md](performance-and-resources.md). Every database was a disposable PostgreSQL 14.24
> + PostGIS 3.2.0 cluster created for the run; no existing database was touched and no real candidate was
> admitted.

## 1. Input

| Item | Value |
|---|---|
| M4 run | `m4run-315a9a014dfc261d`, execution `…-20261127T110745Z`, pipeline 1.2.2, schema `pe-m4-inventory/2` |
| Run manifest SHA-256 | `5a05aad3b8f539b23a51b2005b4408d01c8e6756aaae585455786437bbd4fdfc` |
| Dataset files | 28, 3 377 160 255 B with reports and logs; every file's size and SHA-256 equal the manifest (checked by the importer before each import) |
| Raw inputs | the 17 hashed inputs of the run manifest (Google tiles 179 / 183 / 185, Microsoft 7 quadkeys of release 2026-11-12, OSM `kenya-latest.osm.pbf` extract 2026-11-23T21:21:17Z, boundaries); not opened by M5.1 |
| Rows in the run | 32 048 707 across 28 datasets ([11 §2.1](../11-m5-1-identity-foundation.md#21-the-m4-input-actually-available)) |

### 1.1 The deterministic real-data sample

Built by `python -m PE.twin.identity sample RUN --out … --candidates 120000 --seed m5.1` (method
`pe-m5-sample/1`; 136 s, peak 2.15 GB). Sample run id `m4run-315a9a014dfc261d+sample-c4d530ac34c0`, manifest
SHA-256 `cf8d086a38371a55237ba24eef86555a2a0d00a988758fd1cf38b26ce3016e29`, 246 MB.

| | Count |
|---|---:|
| **Core candidate groups** (requirement: ≥ 100 000) | **120 124** |
| Strata (county × source combination × M4 status) / strata without a core candidate | 37 / 0 |
| Core candidates by county | Mombasa 12 687 · Nairobi 40 866 · Nakuru 66 571 |
| Core candidates by source combination | google 52 908 · osm 29 427 · microsoft 17 953 · microsoft+osm 7 822 · google+microsoft 5 529 · google+microsoft+osm 3 590 · google+osm 2 895 |
| Core candidates by M4 status | single_source 100 218 · multi_source_consistent 18 454 · ambiguous 1 382 · within_source_duplicate 70 (all of the run) |
| Pairs M4 evaluated on a core footprint (all kept) | 329 546 |
| Context candidates added so that every pair end resolves | 241 315 |
| **Sample totals** | 361 439 candidates · 422 870 members · 426 280 footprints (3 410 excluded `below_min_area`) · 441 314 occurrences (15 000 outside the extent, 34 rejected) · 539 851 pairs · 490 shared-origin pairs · 63 055 coverage flags · 34 rejected records |
| Pairs of the run with one end outside the sample (left out; all touch context candidates only) | 460 323 |

The sample is closed for its core: every member and every evaluated pair of the 120 124 core candidates is in
it. Context candidates carry all their members and only the pairs inside the sample.

## 2. Acceptance results (assignment §12.3)

| # | Requirement | Result | Status |
|---|---|---|---|
| 1 | Record actual M4 output counts and input checksums | §1; stored per import in `m4_import_dataset` and `processing_input` | PASS |
| 2 | Ingestion for the full available M4 evidence schema | 27 of 28 datasets loaded; `county_boundaries` (3 rows) registered with checksum and reason, not loaded | PASS |
| 3 | Full-scale ingestion | §5: the interrupted import was completed (2026-12-01) and verified (2026-12-02) — 32 048 704 rows reconciled, replay 0 stored, deep read-back 27 / 27 ([report](full-scale-verification-report.md)) | **PASS** |
| 4 | Sample ≥ 100 000 candidate groups, all three counties, all source types | 120 124 core groups, 37 / 37 strata | PASS |
| 5 | Import the same dataset at least three times | 3 imports into fresh databases, then 2 further imports and 3 replays on one database | PASS |
| 6 | Second and third import create zero additional logical duplicates | every table's row count unchanged; 0 duplicate keys in 9 key checks | PASS |
| 7 | Recovery after an intentionally interrupted import | importer killed with SIGKILL; resumed to an identical result | PASS |
| 8a | 100 % accounting of expected groups, members and pair evidence | 361 439 / 422 870 / 539 851 expected = stored | PASS |
| 8b | Zero unexplained orphaned members | 0 (members that are not included footprints; included footprints in no candidate) | PASS |
| 8c | Zero unexplained orphaned source references | 0 (footprints without their primary occurrence; occurrences without footprint or rejected record; keys that do not recompute) | PASS |
| 8d | Zero unexplained orphaned admission records | 0 — and 0 admissions exist for real evidence | PASS |
| 8e | Zero duplicate logical records after replay | 0 | PASS |
| 8f | Matching input / output checksums and counts | 2 288 771 rows read back from the database equal the files (27 / 27 datasets, count and order-independent digest) | PASS |

## 3. Accounting of the sample import

Expected rows are the sample manifest's; stored rows are counted in the database after the import
(`m4_import.reconciliation`, identical in all three measured imports).

| Dataset → table | Expected | Checkpointed | Stored | |
|---|---:|---:|---:|---|
| `source_occurrences` → `m4_source_occurrence` (+ `source_record`) | 441 314 | 441 314 | 441 314 (441 314 source records) | PASS |
| `source_footprints` → `m4_source_footprint` | 426 280 | 426 280 | 426 280 | PASS |
| `rejected_records` → `m4_rejected_record` | 34 | 34 | 34 | PASS |
| `building_candidates` → `m4_candidate` | 361 439 | 361 439 | 361 439 | PASS |
| `candidate_members` → `m4_candidate_member` | 422 870 | 422 870 | 422 870 | PASS |
| `match_pairs` → `m4_match_pair` | 539 851 | 539 851 | 539 851 | PASS |
| `shared_origin_pairs` → `m4_shared_origin_pair` | 490 | 490 | 490 | PASS |
| `coverage_flags` → `m4_coverage_flag` | 63 055 | 63 055 | 63 055 | PASS |
| `osm_relations` / `osm_relation_members` / `h3_r9_frame` → `m4_diagnostic_record` | 1 438 / 3 086 / 28 914 | same | same | PASS |
| `county_boundaries` | 3 | — | registered only | REGISTERED |
| **Total loaded** | **2 288 771** | **2 288 771** | **2 288 771** | PASS |

Also stored once per import: 1 `m4_run`, 1 `m4_import`, 28 `m4_import_dataset`, 63 `m4_import_batch`,
3 `source_release`, 11 `source_file`, 1 `dataset_generation`, 1 `processing_run`, 19 `processing_input`
(17 raw inputs, the cross-check boundary, the manifest), 4 `provenance`.

Dispositions, as stored:

| Source | Included | Excluded `below_min_area` | Rejected (no usable geometry) | Outside the processing extent (sampled) |
|---|---:|---:|---:|---:|
| Google | 188 092 | 1 410 | 0 | 5 000 |
| Microsoft | 112 397 | 0 | 0 | 5 000 |
| OSM | 122 381 | 2 000 | 34 (16 `osm_way_not_closed`, 13 `osm_relation_type_unsupported`, 3 `osm_relation_geometry_invalid`, 1 `osm_relation_inner_ring_outside_outer`, 1 `osm_relation_member_type_unsupported`) | 5 000 |

Candidates: single_source 307 911 (203 908 flagged for review), multi_source_consistent 49 968 (27 609
flagged), ambiguous 3 490, within_source_duplicate 70. Pairs: cross-source 65 755 `likely_same`, 167 617
`review`, 245 217 `distinct`; within-source 106 / 215 / 60 941.

Integrity counts (all twelve are 0): footprints whose primary occurrence disagrees · occurrences classified into a
county without a footprint · excluded occurrences that are neither footprint nor rejected record · included
footprints in no candidate · members that are not included footprints · candidates whose member count or
representative disagrees · `likely_same` pairs spanning two candidates · grouped candidates not connected by
`likely_same` pairs · source-record keys that do not recompute · footprint geometries differing from their
recorded hash · candidate geometries differing from their recorded hash · admissions without an asset.

M4's own per-file input accounting (`reports/source-accounting.json`) is **NOT APPLICABLE** to a sample (a
sample has no reports); it is restated for the full run in §5.

Discrepancies: **none unexplained.** The one expected difference is by construction of the sample: 460 323
pairs of the run have one end outside the sample and are not in it; they are counted in the sample manifest.

Admitted assets and source cross-references created by the imports: **0 and 0** (`asset`, `asset_xref`,
`identity_admission`, `wsp_identity_ledger` are empty after every import and replay).

## 4. Repeatability and recovery

| Run | Outcome | Rows read | Rows stored | Tables whose row count changed |
|---|---|---:|---:|---|
| Import 1, 2, 3 (fresh databases) | completed, reconciliation PASS | 2 288 771 each | 2 288 771 each | — |
| Import again, twice (database 3) | `already_complete` (2.6–4.4 s: file checksums only) | 0 | 0 | none |
| Replay 1, 2, 3 (database 3): every row staged again | `replayed` | 2 288 771 each | **0** each | none (only `m4_import_event` gains its `replayed` rows) |

Duplicate logical records after the replays (groups with more than one row per logical key): `m4_run` 0,
`source_record` (file, locator) 0, `m4_source_occurrence` 0, `m4_source_footprint` 0, `m4_candidate` 0,
`m4_candidate_member` (run, footprint) 0, `m4_match_pair` (run, footprint pair) 0, `asset_xref` 0, `asset` 0.
Staging rows left: 0.

Interruption (a fresh database; the importer process received **SIGKILL** once 12 batches were committed):

| Observation | Value |
|---|---|
| Importer exit status | −9 (killed) |
| Import status afterwards | `incomplete` |
| Batches / rows checkpointed | 12 / 515 190 |
| Evidence rows stored | 515 190 — equal to the checkpointed rows (the batch in flight left nothing) |
| Staging rows left | 0 |
| Same command again | `resumed`, `completed`, reconciliation PASS, 370.7 s |
| Rows skipped as already checkpointed / read on resume / found already stored | 515 190 / 1 773 581 / 0 |
| Row counts of every evidence table vs. an uninterrupted import | equal |
| Deep verification after the resume | PASS, 27 / 27 datasets |
| Import events | started → resumed → completed |

Further interruption cases are covered by the test suite on the artificial fixture: a failure inside a batch
transaction, a failure between batches followed by a resume with another batch size, a batch that fails
validation, a second importer on the same run, and admission from an incomplete import (refused).

## 5. Full-scale ingestion

**Status: VERIFIED — PASS (2026-12-02).** The import interrupted on 2026-11-28 was resumed in the historical
cluster on the owner's instruction, completed on 2026-12-01 and verified on 2026-12-02: 27 files, **32 048 704 rows**
stored once (17 771 324 from the committed checkpoints of the first attempt + 14 277 380 loaded by the resumption);
every table equals the manifest; 20 integrity counts 0; M4's own source accounting restated from the stored rows:
PASS; two repeat imports `already_complete`; a replay of all 27 files stored 0 rows; the deep read-back compared all
32 048 704 rows with the files (27 / 27 datasets PASS); no asset, cross-reference, admission or ledger row exists.
Numbers per table and per file, commands and evidence: [full-scale-verification-report.md](full-scale-verification-report.md).

What the table below records is the state **before** the resumption (M5.1b audit) — kept as history:

| | |
|---|---|
| Expected, from the M4 manifest | 27 files to load, **32 048 704 rows** (+ `county_boundaries`, 3 rows, registered only); all 28 files re-hashed in M5.1b: size and SHA-256 equal the manifest |
| Attempt 1 (stopped) | 50 000-row transactions in file order; slowed as the hash-keyed indexes outgrew the cache; superseded |
| Attempt 2 (stopped) | occurrences, footprints, rejected records and the Mombasa candidates reported loaded (14 files); stopped in the candidate stage at ≈ 1 000 rows/s; superseded |
| Attempt 3 (`import-benchmark-full.log`; no completion report) | 15 files reported loaded with the manifest's row counts: occurrences 9 271 116 (Google 4 761 336 · Microsoft 2 364 508 · OSM 2 145 272), footprints 5 466 427 (9 files), rejected records 34, candidates Mombasa 481 293 and Nairobi 1 552 454 — **16 771 324 rows** |
| Outstanding | 12 files, **15 277 380 rows**: candidates Nakuru 2 530 113; members 5 452 630; pairs 6 826 901; shared-origin pairs 7 411; coverage flags 381 356; OSM relations 1 438 and their members 3 086; H3 frame 74 445 |
| Never evidenced | completion of the import; reconciliation of every table with the manifest; the integrity counts at full scale; M4's own source accounting restated from stored rows; a repeat invocation; replay; deep verification |

A log line "loaded …" is the importer's statement about one file, not a reconciliation: an import without a
completion record is incomplete, and nothing of it can be admitted. That is why the attempts above did not count —
and why the completed import was accepted only after its reconciliation, replay and deep read-back (report above).
Assignment item 3 of §2 ("full-scale ingestion") is **PASS** since 2026-12-02.

Procedure, preflight, monitoring, recovery and the exact evidence that will declare the full-scale import
complete: [full-scale-runbook.md](full-scale-runbook.md).

### 5.1 M5.1b: what changed in the importer and its accounting

See [11 §12](../11-m5-1-identity-foundation.md#12-m51b-hardening) and [m5-1c-verification.md](m5-1c-verification.md).
The sample results of §2–§4 above are M5.1a measurements and are kept as recorded. M5.1b made no completed
measurement on the sample; M5.1c imported it 24 times or more in its comparisons (every import completed and
reconciled, 0 rows lost, 0 duplicates) — see that report.

## 6. What these results do and do not show

- They show that the evidence in the database is the evidence in the M4 files — row for row for the sample —
  and that importing is repeatable and recoverable.
- They say nothing about the accuracy of the M4 inventory or of its matching: no reference sample exists
  (precision, recall, positional accuracy: **NOT VERIFIED**, as in M4).
- They do not exercise a second source release: source-record key stability across releases, candidate
  continuity and `wsp_id` stability are **NOT VERIFIED** on real data (the mechanisms are tested on two runs of
  the artificial fixture only).
