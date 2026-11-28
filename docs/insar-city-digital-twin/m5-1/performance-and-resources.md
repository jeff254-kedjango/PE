# M5.1 — performance and resource measurement report

> Measurements, not acceptance against a threshold. The repository defines no latency or throughput target for
> an evidence import or for identity operations inside the database (05 P-03 concerns HTTP API reads, P-11 the
> sustained pipeline against a forecast peak day on production-equivalent workers). Where no target exists the
> status is **MEASURED**; where a target exists and could not be measured it is **NOT VERIFIED**. Evidence:
> `~/.local/share/pe-m5-identity/b12d2391/evidence/` (`import-benchmark-sample-120k.json`,
> `identity-benchmark-sample-120k.json`, `import-benchmark-full.json`, logs), produced by `dev/m5/*.py`.

## 1. Environment (class DEV — 05 §1.2: never acceptance evidence for SRV-REF targets)

| Item | Value |
|---|---|
| CPU / cores / RAM | Intel Core i7-8665U @ 1.90 GHz (laptop, 4 cores / 8 logical CPUs), 7.65 GB |
| OS | Linux 6.6.87.2 WSL2, glibc 2.35 (Ubuntu 22.04) — virtual disk |
| **Host load** | **shared host**: 1-minute load average 2.4–4.9 during the measured runs, from other work, not visible to this process tree. Every figure below includes that contention |
| PostgreSQL / PostGIS / GEOS | 14.24 / 3.2.0 / 3.10.2 |
| Database settings | `fsync = on`, `synchronous_commit = on`, `full_page_writes = on`, `shared_buffers = 512MB`, `work_mem = 32MB` (importer transactions: 128MB), `maintenance_work_mem = 256MB`, `max_wal_size = 4GB`, `checkpoint_timeout = 5min`, `autovacuum = on`, `wal_level = replica`; everything else default |
| Client | co-located (loopback), Python 3.10.12, DuckDB 1.5.6 (reader: 1 GB, 2 threads), pyarrow 25.0.1, psycopg2 2.9.9, SQLAlchemy 2.0.23, importer `pe-m5-evidence-importer` 1.0.0 |
| Roles | the importer and the services ran as `twin_worker` through the readiness gate, on databases provisioned and migrated exactly as production (`ops/db provision`, `twin/migrate apply`) |
| Batch size / transactions | 50 000 file rows per batch; one transaction per batch (COPY to staging → checks → INSERT … ON CONFLICT DO NOTHING → checkpoint → staging emptied); registration and completion one transaction each |

> **Note added in M5.1b.** §1–§3 and §5 record the M5.1a measurements as they were made: with the build of that
> moment — 50 000-row batches in file order, importer `work_mem` 128 MB, `shared_buffers` 512 MB. The committed
> importer defaults are 500 000-row batches written in key order, COPY chunks of 50 000 rows, `work_mem` 256 MB
> (§6.5 of the foundation document), and the benchmark clusters now use `shared_buffers` 2 GB. Those sample
> figures are therefore **not** measurements of the committed implementation. (Corrected in M5.1c: this note used
> to say that M5.1b measured the committed M5.1a implementation against its working tree in a §10. No such
> measurement was completed and there was no §10. The measured comparison and its status are §10 below.)

## 2. Workload

Deterministic real-data sample `m4run-315a9a014dfc261d+sample-c4d530ac34c0`
([ingestion-and-accounting.md §1.1](ingestion-and-accounting.md#11-the-deterministic-real-data-sample)):

| Records | Count | By county (Mombasa / Nairobi / Nakuru) | By source |
|---|---:|---|---|
| Source records (occurrences) | 441 314 | — (15 034 have no county: outside the extent or rejected) | Google 194 502 · Microsoft 117 397 · OSM 129 415 |
| Source footprints | 426 280 | 46 936 / 176 171 / 203 173 | Google 189 502 · Microsoft 112 397 · OSM 124 381 |
| Candidate groups | 361 439 (120 124 core) | 41 325 / 152 237 / 167 877 | 7 source combinations |
| Candidate members | 422 870 | 46 774 / 174 645 / 201 451 | — |
| Pair-evidence records | 539 851 | — | cross-source 478 589 · within-source 61 262 |
| Other (shared-origin, coverage flags, rejected, diagnostics) | 97 017 | — | — |
| **All rows** | **2 288 771** in 63 batches | | |

## 3. Import performance — sample (warm-up + 3 measured initial imports + 3 measured replays)

One unmeasured warm-up import (598 s, the first use of the cluster), then three imports, each into a fresh
database of the same cluster.

| | Import 1 | Import 2 | Import 3 | Median |
|---|---:|---:|---:|---:|
| **Total elapsed (wall)** | 453.6 s | 480.2 s | 407.1 s | 453.6 s |
| All rows per second | 5 075 | 4 783 | 5 652 | 5 075 |
| Source records / s | 5 707 | 4 845 | 5 188 | 5 188 |
| Source footprints / s | 4 307 | 4 787 | 5 133 | 4 787 |
| Candidate groups / s | 3 698 | 3 592 | 4 442 | 3 698 |
| Candidate members / s | 6 434 | 5 140 | 7 958 | 6 434 |
| Pair-evidence records / s | 6 906 | 6 374 | 7 452 | 6 906 |
| Importer peak RSS | 472 MB | 467 MB | 464 MB | 467 MB |
| WAL generated | 2.85 GB | 2.86 GB | 2.63 GB | 2.85 GB |
| Host load average (1 min) at the end | 4.9 | 4.7 | 3.2 | |

Per-kind rates are rows of that dataset divided by the time spent loading it (all phases); they are not
independent throughputs to be added.

Time by phase (seconds; the importer's own clock):

| Phase | Import 1 | Import 2 | Import 3 | Share (import 1) |
|---|---:|---:|---:|---:|
| File checksums (28 files against the manifest) | 2.7 | 1.3 | 1.8 | 0.6 % |
| Registration (manifest, runs, inputs, provenance, datasets, files) | 0.2 | 0.2 | 0.2 | 0.0 % |
| Extraction (Parquet → Arrow → CSV, DuckDB) | 23.6 | 20.0 | 21.6 | 5.2 % |
| Staging (`COPY` into the unlogged staging tables) | 51.4 | 56.3 | 55.2 | 11.4 % |
| Validation (per-batch checks, incl. `ST_IsValid` and reference checks) | 35.9 | 39.8 | 35.5 | 8.0 % |
| **Insertion** (final tables: heap, indexes incl. GiST, foreign-key checks, WAL) | 290.1 | 316.6 | 260.9 | 64.3 % |
| Commit (63 batch commits, `fsync`) | 25.7 | 26.7 | 6.5 | 5.7 % |
| Finalization (reconciliation: counts and 12 integrity queries) | 20.5 | 16.5 | 22.2 | 4.5 % |
| **Total** | 451.0 | 478.5 | 404.9 | |

Database write and index-building time is the insertion phase: indexes are maintained during the load (the
runtime role cannot build them afterwards), so they are not separable from the heap writes.

Idempotent paths on the loaded database (database 3):

| | Run 1 | Run 2 | Run 3 |
|---|---:|---:|---:|
| **Import again** (`already_complete`: file checksums, state lookup) | — | 4.4 s | 2.6 s |
| **Replay** (every row re-staged, checked, `ON CONFLICT` absorbs it): elapsed | 168.4 s | 185.7 s | 231.5 s |
| Replay rows per second | 13 647 | 12 376 | 10 032 |
| Replay rows stored | 0 | 0 | 0 |
| Replay WAL | 0.5 MB | 0.02 MB | 0.02 MB |
| Replay importer peak RSS | 471 MB | 476 MB | 465 MB |

Resume after SIGKILL (12 of 63 batches committed): 370.7 s for the remaining 1 773 581 rows. Deep verification
(every row exported and compared with the files): 92 s for 2 288 771 rows.

Database resources after one import of the sample:

| | Size |
|---|---:|
| Database | 1.68 GB (≈ 733 B per loaded row, indexes included) |
| `m4_source_footprint` (source geometry verbatim + normalised geometry) | 428 MB |
| `m4_candidate` (incl. 51 MB GiST and primary key) | 381 MB |
| `m4_match_pair` (incl. three indexes) | 228 MB |
| `source_record` | 187 MB |
| `m4_candidate_member` / `m4_source_occurrence` | 124 MB / 124 MB |
| Staging tables after 4 passes over the data (space awaiting autovacuum; 0 rows) | 153 MB in total, largest `m4_stage_pair` 107 MB |
| Temporary files written by the server | 0 |
| Transactions per import | ≈ 360–395 committed; 34 read-only sessions ended by rollback (state lookups) |

## 4. Full-scale import

**NOT VERIFIED.** No full-scale import has completed, so there is no full-scale performance result. (This section
held an unfilled placeholder in M5.1a; M5.1b replaced it with what the existing logs record. `import-benchmark-full.json`,
named in the header as evidence, does not exist: the third attempt left a log without a completion report.)

What the logs of the stopped attempts record — wall time per file as the importer logged it, on the shared host,
not a completed run and not a benchmark:

| Stage | Rows | Attempt 2 (500 000-row batches in key order) | Attempt 3 (+ WKB staging, footprint-key registry) |
|---|---:|---:|---:|
| Occurrences (3 files) | 9 271 116 | 1 514 s (≈ 6 120 rows/s) | 1 666 s (≈ 5 570 rows/s) |
| Footprints (9 files) | 5 466 427 | 2 225 s (≈ 2 460 rows/s) | 3 272 s (≈ 1 670 rows/s) |
| Candidates, Mombasa | 481 293 | 306 s (≈ 1 570 rows/s) | 187 s (≈ 2 580 rows/s) |
| Candidates, Nairobi | 1 552 454 | stopped (≈ 1 000 rows/s) | 442 s (≈ 3 510 rows/s) |
| Candidates Nakuru, members, pairs, the remaining evidence, completion | 15 277 380 | — | not reached / not logged |

The two attempts ran at different times under different host load; the footprint stage of attempt 3 being slower
than attempt 2's says nothing reliable about the implementations. What attempt 3 does show is that the candidate
stage no longer collapses. Procedure and acceptance evidence for the one full-scale run:
[full-scale-runbook.md](full-scale-runbook.md).

## 5. Identity operations — latency (nearest-rank percentiles, 05 §1.3)

Database: the real sample (361 439 candidates, read only) plus an artificial M4 run of 6 037 candidates built by
the M4 pipeline for the purpose; admissions are of artificial candidates under an explicitly approved test
policy. One pooled connection as `twin_worker`, client co-located; each lookup is its own short transaction.
Warm-up of 100 admissions / 200 lookups, then 3 measured passes. Durable commits (`fsync = on`).

| Operation | n | P50 | P95 | P99 | Passes (P50 / P95 / P99 ms) |
|---|---:|---:|---:|---:|---|
| **Permanent identity creation** — `admit`: decision, minted id, asset, ledger, admission, member, geometry version, cross-reference, one transaction | 3 000 (3 × 1 000 distinct candidates) | 21.8 ms | 232.4 ms | 546.8 ms | 22.0 / 255.7 / 631.7 · 21.6 / 220.0 / 463.4 · 21.7 / 228.3 / 546.8 |
| **Idempotent identity retrieval** — `admit` repeated with the same key | 9 000 | 3.4 ms | 5.1 ms | 7.4 ms | 3.5 / 5.3 / 8.0 · 3.3 / 5.2 / 8.2 · 3.3 / 4.8 / 6.1 |
| Concurrent creation, 8 connections, 2 000 distinct candidates | 2 000 | 53.9 ms | 96.1 ms | 140.8 ms | 132.7 admissions / s over 15.1 s; 0 errors |
| **Source cross-reference lookup** by source + source record key | 9 000 | 2.0 ms | 3.0 ms | 3.9 ms | 2.0 / 2.9 / 3.8 · 2.1 / 3.1 / 4.5 · 2.0 / 2.9 / 3.6 |
| Source cross-reference lookup by `wsp_id` | 9 000 | 2.1 ms | 3.2 ms | 4.7 ms | 2.0 / 3.2 / 5.5 · 2.2 / 3.4 / 4.5 · 2.1 / 3.2 / 4.1 |
| **Candidate lookup** by run + candidate id, with identity state (real evidence) | 9 000 | 2.5 ms | 3.8 ms | 6.0 ms | 2.5 / 3.9 / 8.7 · 2.3 / 3.5 / 5.2 · 2.6 / 3.9 / 5.5 |
| **Candidate-member retrieval** (real evidence) | 9 000 | 2.2 ms | 6.9 ms | 25.2 ms | 2.6 / 22.0 / 31.8 · 2.2 / 3.4 / 5.2 · 2.1 / 3.3 / 4.1 |
| **Admission decision lookup** by run + candidate id | 9 000 | 2.8 ms | 4.2 ms | 5.7 ms | 2.6 / 3.6 / 4.3 · 3.0 / 4.5 / 6.9 · 2.9 / 4.3 / 5.8 |
| Admission decision lookup by `wsp_id` | 9 000 | 2.8 ms | 4.2 ms | 6.0 ms | 2.7 / 3.9 / 5.2 · 2.9 / 4.5 / 7.2 · 2.9 / 4.2 / 5.4 |
| Decision history of a candidate | 9 000 | 1.9 ms | 3.2 ms | 4.8 ms | 1.9 / 2.8 / 4.1 · 1.9 / 2.8 / 3.9 · 2.1 / 3.7 / 5.4 |
| Source record by key, with file and release (real evidence) | 9 000 | 2.0 ms | 3.3 ms | 9.5 ms | 2.1 / 4.5 / 20.4 · 1.9 / 2.9 / 3.8 · 2.1 / 3.2 / 4.8 |
| Source record by OSM native id (real evidence) | 9 000 | 1.6 ms | 2.4 ms | 3.3 ms | 1.7 / 2.5 / 3.3 · 1.5 / 2.2 / 4.0 · 1.5 / 2.3 / 2.8 |
| Pair evidence of a candidate, both ends (real evidence) | 9 000 | 2.6 ms | 5.6 ms | 21.2 ms | 3.8 / 9.9 / 29.7 · 2.2 / 3.5 / 5.2 · 2.5 / 3.7 / 5.1 |

Reading these figures:

- The lookups are dominated by the client round trips (statement plus the transaction end) under host
  contention; the server-side execution of the candidate lookup is 0.5 ms (`EXPLAIN ANALYZE`).
- Identity creation has a long tail (P95 ≈ 10 × P50): each admission ends in a durable commit on a WSL2 virtual
  disk on a shared host. With 8 connections the tail is shorter (group commit). The first pass of several
  lookups shows a colder cache (P95 22 ms → 3.4 ms).
- 0 real candidates were admitted: 5 100 admissions, all of the artificial run; the 361 439 real candidates
  ended as they began, at candidate level.

Query plans (`EXPLAIN (ANALYZE, BUFFERS)`, stored in the evidence file):

| Query | Access |
|---|---|
| Candidate by run + id (`v_candidate_identity`) | `m4_candidate_pkey`, `ix_identity_decision_candidate`, `identity_admission_run_no_candidate_id_key`, `asset_pkey` |
| Candidate members | `m4_candidate_member_pkey` (index only), `m4_source_footprint_pkey` |
| Cross-reference by source record key | `asset_xref_pkey` |
| Cross-reference by asset | `asset_wsp_id_key`, `ix_asset_xref_asset` |
| Admission by `wsp_id` (`v_identity_admission`) | `asset_wsp_id_key`, `identity_admission_…_key`, `identity_decision_pkey`, `identity_admission_member_pkey`, `m4_run_pkey` |
| Source record by key (`v_source_record`) | `source_record_pkey` |
| Source record by native id | `ix_source_record_native` |
| Pairs of a footprint | `ix_m4_match_pair_a` (and `_b`), `m4_candidate_member_pkey` |
| Candidates intersecting a point | `ix_m4_candidate_geom` (GiST) |

The only sequential scans are of the reference tables `m4_run` (2 rows), `source_file` (11) and
`source_release` (3).

Identity operations against the full inventory: **NOT VERIFIED** (no full-scale database exists).

## 6. Resource limits

| Limit | Result |
|---|---|
| The inventory is never loaded whole into process memory | PASS — Parquet is streamed in 50 000-row batches; importer peak RSS 464–476 MB for the sample (DuckDB reader capped at 1 GB). Full scale: **NOT VERIFIED** (no completed run; the peak RSS of the stopped attempts was not recorded) |
| Configured database limits respected | PASS — the runtime's lock and idle-in-transaction limits apply; the importer sets its own statement timeout (900 s) and `work_mem` (128 MB) per transaction; no temporary files; staging tables are unlogged |
| One unbounded transaction avoided | PASS — the largest transaction is one batch |

## 7. Comparison with existing evidence, and regressions

| Comparison | Status |
|---|---|
| M4 pipeline on the same run: 2 272 s of stages for 45.5 M input records, of which 460 s export the 28 datasets to Parquet; peak RSS 3.93 GB (twin/inventory/README.md, Stage 3) | Not equivalent work: M4 writes files and no database. Reported for scale only — **no valid before/after comparison exists** |
| A database-load baseline for the Twin (M2 / M3) | **NOT VERIFIED** — 08 §10 holds a placeholder and `dev/bench/RESULTS.md` has no Twin load measurement |
| Regression of existing M4 processing | none introduced: `twin/inventory` is unchanged (its tests run in `ci/test-backend.sh twin`) |
| Regression of existing Twin operations | two triggers are added to `asset` inserts (ledger, deferred admission check for non-simulated buildings) and one validation trigger to `asset_lineage` inserts; their cost on the M2 bulk-asset path was **not measured separately** (NOT VERIFIED). The M2 / M3 test suites pass unchanged |

## 8. Proposed targets, for owner review (none is adopted)

No target is defined for these operations. If one is wanted, the measurements suggest starting points to be
confirmed on the reference server, not on this machine: evidence import ≥ 5 000 rows / s sustained; idempotent
identity retrieval and indexed identity lookups P95 ≤ 10 ms, P99 ≤ 50 ms at the database; identity creation
P50 ≤ 50 ms with a P99 to be set after a measurement on production storage.

## 9. Limits of these measurements

Developer laptop, virtual disk, shared host, co-located client; a sample of 2.3 M rows for the repeated
measurements; one cluster configuration; no concurrent readers during imports; no SRV-REF run. They show that
the import and the identity operations are practical at the measured scale, not what a production server
achieves.

## 10. M5.1c: importer and concurrency comparison against the M5.1a baseline

**Status: NOT VERIFIED.** No representative baseline-versus-candidate measurement has completed. The timing-sensitive
runs are executed once, serially, on the selected implementation after trajectory selection (M5.1c closure, Stage II).
Nothing in this section is a performance result.

| Item | State |
|---|---|
| Harness | `dev/m5/compare_import.py` (driver), `_bench_unit.py` (one unit: N importers, each into its own fresh database of one cluster), `_child_bootstrap.py` (makes every importer process report the files — and their SHA-256 — it executed), `source_identity.py` (snapshots and digests) |
| Variants | baseline `e56e2e9ad9d1c3e47566028e85d9a0845692ee8e` from Git's object store; candidate = a copy of the working tree, both with deterministic digests; every process's module paths and content checked against its snapshot |
| Workload | the 120k real-data sample `m4run-315a9a014dfc261d+sample-c4d530ac34c0`, manifest SHA-256 `cf8d086a…6e29`, 2 288 771 rows per import; its provenance back to the 10 acquired source files is verified by SHA-256 (`dev/m5/workload_provenance.py`) |
| Design | one warm-up per variant, three interleaved rounds (b c / c b / b c), one more batch of three if the relative range (max − min) / median of throughput or wall time exceeds 15 %, NOT VERIFIED if it still does |
| Budgets | candidate median throughput ≥ 90 %, median peak RSS ≤ 110 %, median P95 batch-commit interval ≤ 110 % of the baseline's; WAL and temporary bytes per stored row explained above + 10 % |
| Concurrency levels | 1, 2 and 4 importer processes at once (`--workers N`): independent concurrent imports, each into its own database of one cluster — the importer has no parallel workers inside one import |
| First attempt (W1, 2026-11-28) | killed with its agent session 2 min 20 s into the baseline warm-up (15 of 27 datasets loaded, no error); no measured run; evidence `.ci-work/m5-1c/w1-interruption/` |
| Harness test (small artificial fixture, 2 importers) | every gate worked; variability 22–77 % on a host shared with another trajectory → NOT VERIFIED, as the rule requires. Not a performance result |

Commands, prerequisites and the evidence each run must leave: [m5-1c-verification.md §6](m5-1c-verification.md#6-stage-ii-the-serial-performance-runs).
