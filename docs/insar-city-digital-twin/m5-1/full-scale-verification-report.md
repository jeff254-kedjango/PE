# M5.1 — full-scale evidence import: final operational and verification report

> **Reader's note, 2026-12-04.** This is a historical report and is left as written. Where it says that D-1 or D-2 are open, that no admission policy or validation row is installed, or that automatic matching does not exist: **D-1 — APPROVED, 4 December 2026**, **D-2 — APPROVED, 4 December 2026**, **D-3 — DEFERRED**; migration `0015` installs the policies, the authorisation and the automatic mode ([12 §14](../12-m5-2-identity-operations.md#14-owner-decisions-d-1-and-d-2-2026-12-04)).

> **Status: every acceptance condition of the [runbook §5](full-scale-runbook.md) is PASS** — verified on 2026-12-02
> by one continuous verification run on the completed import. The Project Owner's acceptance of M5.1 is not claimed
> here: this is the evidence for it. Nothing in this report is a statement about matching accuracy; the import
> stores evidence only and admits nothing.

## 1. Identity of what was verified

| | |
|---|---|
| M4 run | `m4run-315a9a014dfc261d` — `~/.local/share/pe-m4-building-inventory-stage3/trajectory-unresolved-e72daafb/runs/m4run-315a9a014dfc261d-20261127T110745Z` |
| Manifest SHA-256 | `5a05aad3b8f539b23a51b2005b4408d01c8e6756aaae585455786437bbd4fdfc` (equal to the manifest stored with the import) |
| Files | 28 in the manifest: 27 loaded, `reference/county_boundaries.parquet` registered only. Size and SHA-256 of all 28 equal the manifest — checked at the start of the verification run and again at the deep read-back |
| Database | `twin_import_1` in the historical cluster `~/.local/share/pe-m5-identity/b12d2391/pg-full/pg2ub2nlx5/` (PostgreSQL 14.24, PostGIS 3.2.0; 20.9 GB), import `e756d1a1-aa11-48a5-a370-2b66ad65ca7e`, schema versions 0 – 13. The cluster is kept, stopped cleanly |
| Source state | base commit `1a7ef10e0247a657a5ed3412d709ef3cddf77d70` (`main`) plus the uncommitted working tree listed in the launch record, with SHA-256 of every file of `dev/m5`, `twin/identity`, the migrations and the twin lock; interpreter Python 3.12.16 (the twin lock of that tree). Every importer child process was checked to have imported this checkout |

## 2. History — the import was loaded once and never repeated

| When (UTC) | What | Result | Evidence (`~/.local/share/pe-m5-identity/…`) |
|---|---|---|---|
| 2026-11-28 | import started by importer 1.0.0; the session ended while Nakuru candidates were loading | 17 771 324 rows in committed checkpoints (15 files complete) | historical cluster; `b12d2391/logs` |
| 2026-12-01 22:23 | first resume attempt | refused: the database was at schema 7, the release expects more (no data touched; crash recovery had completed cleanly) | `full-scale-resume-20261201T222301Z/` |
| 2026-12-01 22:48 | cold copy of the cluster kept; schema brought to 12 with no row count changed; **import resumed and completed** | 14 277 380 rows read and stored in 2 474 s; reconciliation PASS; then 2 repeat imports `already_complete`; the session ended during the replay | `full-scale-resume-20261201T224811Z/`; `b12d2391/pg-full-cold-copy-20261202-before-resume/` |
| 2026-12-02 06:50 | verification attempt | stopped by a defect of the *harness* (not the importer): on an already-complete import it expected a reconciliation the importer does not return (`KeyError`). Migration 0013 applied, no row count changed. No data affected | `full-scale-verify-20261202T065034Z/` |
| 2026-12-02 06:53, 08:47 | two verification runs by another session (same harness fix) | both interrupted during the replay when that session ended; nothing stored by a replay | `full-scale-closure-20261202T065312Z/`, `…T084726Z/` |
| **2026-12-02 10:16 – 11:34** | **the verification run reported here** | **PASS**, exit 0, 4672 s | **`full-scale-closure-20261202T101623Z/`** |

Total accounted for: 17 771 324 + 14 277 380 = **32 048 704** rows, loaded exactly once. No later run loaded a row:
the verification run found 27 of 27 files and 32 048 704 of 32 048 704 rows checkpointed and read 0 rows as import.

## 3. Results against the runbook conditions

| # | Condition | Result | Evidence in `import-benchmark-full.json` |
|---|---|---|---|
| 1 – 3 | all source records, footprints, candidates, members and related evidence stored | **PASS** — every table equals the manifest (table below) | `initial_imports[0].tables` |
| 4 | every rejected record accounted for | **PASS** — 34 rejected records; both rejected-record integrity counts 0 | `…tables`, `…integrity` |
| 5 | no unexplained missing rows | **PASS** — 32 048 704 expected = checkpointed = stored; 0 outstanding | `attach.state_before_this_invocation`, `…tables` |
| 6 | no unexpected duplicates | **PASS** — 0 duplicate keys in 9 relations; the replay found every row already present | `duplicate_logical_records`, `replays` |
| 7 | no orphan or wrong relationships | **PASS** — 20 integrity counts, all 0 (also 0 at the deep read-back) | `…integrity`, `deep_verification.integrity` |
| 8 | manifest-to-database reconciliation, also against M4's own accounting | **PASS** — reconciliation PASS; `m4_source_accounting` PASS for Google, Microsoft and OSM | `…reconciliation_status`, `accounting` |
| 9 | completion state | **PASS** — import complete (completed 2026-12-01 23:30 UTC); two later invocations answered `already_complete` | `attach.state…imports`, `repeat_imports` |
| 10 | a repeat invocation changes nothing; a replay inserts nothing | **PASS** — 2 × `already_complete`, no table changed; replay: 32 048 704 rows read, **0 inserted**, no table changed | `repeat_imports`, `replays` |
| 11 | row-for-row equality with the files | **PASS** — deep read-back: 27 / 27 datasets, 32 048 704 rows compared, 0 datasets failed (1819 s) | `deep_verification` |
| 12 | checksums of all 28 files | **PASS** — at the start (`files_at_attach`) and at the deep read-back (`deep_verification.files`): 28 files, 0 problems | same |
| 13 | runtime and resources recorded | **PASS** (recorded; a resumed import is not one continuous measurement — §5) | `initial_imports`, `replays`, `database_after_load`, `environment` |
| 14 | no identity created | **PASS** — `asset` 0, `asset_xref` 0, `identity_admission` 0, `wsp_identity_ledger` 0; 0 rows in the 9 staging tables | `admitted_assets_and_xrefs`, `staging_rows_left` |

Stored rows per table (reconciled read-only against the manifest by the verification run):

| Table | Expected | Stored | |
|---|---:|---:|---|
| `m4_candidate` | 4 563 860 | 4 563 860 | PASS |
| `m4_candidate_member` | 5 452 630 | 5 452 630 | PASS |
| `m4_coverage_flag` | 381 356 | 381 356 | PASS |
| `m4_diagnostic_record:h3_r9_frame` | 74 445 | 74 445 | PASS |
| `m4_diagnostic_record:osm_relation_members` | 3 086 | 3 086 | PASS |
| `m4_diagnostic_record:osm_relations` | 1 438 | 1 438 | PASS |
| `m4_match_pair` | 6 826 901 | 6 826 901 | PASS |
| `m4_rejected_record` | 34 | 34 | PASS |
| `m4_shared_origin_pair` | 7 411 | 7 411 | PASS |
| `m4_source_footprint` | 5 466 427 | 5 466 427 | PASS |
| `m4_source_occurrence` | 9 271 116 | 9 271 116 | PASS |

## 4. Replay — every file, nothing stored

One replay of all 27 files (`--replay`: every row staged again and offered for insertion; a stored row is a failure).
32 048 704 rows read, 0 inserted, 2160 s, WAL written 106,952 bytes
(the replay event only), importer peak RSS 617.2 MB.

| File | Expected rows | Read | Already present | Newly stored | Seconds |
|---|---:|---:|---:|---:|---:|
| `inventory/source_occurrences/source=google/occurrences.parquet` | 4 761 336 | 4 761 336 | 4 761 336 | **0** | 374.5 |
| `inventory/source_occurrences/source=microsoft/occurrences.parquet` | 2 364 508 | 2 364 508 | 2 364 508 | **0** | 176.2 |
| `inventory/source_occurrences/source=osm/occurrences.parquet` | 2 145 272 | 2 145 272 | 2 145 272 | **0** | 124.4 |
| `inventory/source_footprints/source=google/county=mombasa.parquet` | 300 729 | 300 729 | 300 729 | **0** | 39.1 |
| `inventory/source_footprints/source=google/county=nairobi.parquet` | 842 043 | 842 043 | 842 043 | **0** | 81.9 |
| `inventory/source_footprints/source=google/county=nakuru.parquet` | 1 324 054 | 1 324 054 | 1 324 054 | **0** | 146.2 |
| `inventory/source_footprints/source=microsoft/county=mombasa.parquet` | 184 710 | 184 710 | 184 710 | **0** | 16.8 |
| `inventory/source_footprints/source=microsoft/county=nairobi.parquet` | 408 306 | 408 306 | 408 306 | **0** | 43.7 |
| `inventory/source_footprints/source=microsoft/county=nakuru.parquet` | 732 496 | 732 496 | 732 496 | **0** | 80.9 |
| `inventory/source_footprints/source=osm/county=mombasa.parquet` | 64 387 | 64 387 | 64 387 | **0** | 13.4 |
| `inventory/source_footprints/source=osm/county=nairobi.parquet` | 543 032 | 543 032 | 543 032 | **0** | 91.8 |
| `inventory/source_footprints/source=osm/county=nakuru.parquet` | 1 066 670 | 1 066 670 | 1 066 670 | **0** | 125.6 |
| `diagnostics/rejected_records.parquet` | 34 | 34 | 34 | **0** | 0.1 |
| `inventory/building_candidates/county=mombasa.parquet` | 481 293 | 481 293 | 481 293 | **0** | 62.4 |
| `inventory/building_candidates/county=nairobi.parquet` | 1 552 454 | 1 552 454 | 1 552 454 | **0** | 135.2 |
| `inventory/building_candidates/county=nakuru.parquet` | 2 530 113 | 2 530 113 | 2 530 113 | **0** | 253.1 |
| `inventory/candidate_members/county=mombasa.parquet` | 549 585 | 549 585 | 549 585 | **0** | 25.5 |
| `inventory/candidate_members/county=nairobi.parquet` | 1 787 040 | 1 787 040 | 1 787 040 | **0** | 46.5 |
| `inventory/candidate_members/county=nakuru.parquet` | 3 116 005 | 3 116 005 | 3 116 005 | **0** | 61.9 |
| `diagnostics/match_pairs/county=mombasa.parquet` | 727 299 | 727 299 | 727 299 | **0** | 24.0 |
| `diagnostics/match_pairs/county=nairobi.parquet` | 2 875 875 | 2 875 875 | 2 875 875 | **0** | 95.5 |
| `diagnostics/match_pairs/county=nakuru.parquet` | 3 223 727 | 3 223 727 | 3 223 727 | **0** | 108.9 |
| `diagnostics/shared_origin_pairs.parquet` | 7 411 | 7 411 | 7 411 | **0** | 2.2 |
| `diagnostics/coverage_flags.parquet` | 381 356 | 381 356 | 381 356 | **0** | 6.4 |
| `diagnostics/osm_relations.parquet` | 1 438 | 1 438 | 1 438 | **0** | 0.5 |
| `diagnostics/osm_relation_members.parquet` | 3 086 | 3 086 | 3 086 | **0** | 0.1 |
| `reference/h3_r9_frame.parquet` | 74 445 | 74 445 | 74 445 | **0** | 1.1 |

The Google replay recorded on 2026-12-01 (4 761 336 rows, 0 stored, 373 s —
`full-scale-resume-20261201T224811Z/import-benchmark-full.log`) is preserved; this run repeated it together with the
Microsoft and OSM files because a replay is not checkpointed.

## 5. Durations and resources (class DEV — a shared development host; not a benchmark)

| Step | Duration |
|---|---:|
| Resumed load of 14 277 380 rows (2026-12-01) | 2 474 s (≈ 5 770 rows/s) |
| Read-only reconciliation with file hashes | 414 s |
| Two repeat imports | 19 s and 17 s |
| Replay of 32 048 704 rows | 2160 s (≈ 14,835 rows/s) |
| Deep read-back of 32 048 704 rows | 1819 s |
| The verification run, start to exit | 4 672 s |

Host: Intel(R) Core(TM) i7-8665U CPU @ 1.90GHz, 8 logical CPUs, 7.65 GB RAM, WSL2; durable PostgreSQL
settings (`dev/m5/common.py`). Other verification work without a database (test suites at low priority, security scans) ran on the
host during parts of the run; the statement timeout was set to 3 600 s in advance, as runbook §4.2 allows.

## 6. Commands and exit statuses

```
cd ~/src/PE
PYTHONPATH=~/.local/share/pe-m5-identity/pe-alias-resume ~/.local/share/pe-ci-work/venvs/twin/bin/python \
  dev/m5/import_benchmark.py --run-dir <M4 run> --out ~/.local/share/pe-m5-identity/full-scale-closure-20261202T101623Z/ --work ~/.local/share/pe-m5-identity/full-scale-closure-20261202T101623Z/pg \
  --evidence-class real_data --full --label full --statement-timeout-s 3600 \
  --attach ~/.local/share/pe-m5-identity/b12d2391/pg-full/pg2ub2nlx5:46451          # exit 0, "import benchmark (full): PASS"
```

Rehearsed first on a synthetic run with the same interpreter and harness (complete import, then attach to the
completed import): PASS (`~/.local/share/pe-m5-identity/rh-101542-py312-attach/`).
Evidence: `~/.local/share/pe-m5-identity/full-scale-closure-20261202T101623Z/` — `import-benchmark-full.json` (SHA-256 `e6069ce0c6b39b756dec19d1ecaef4615725cd94b090f31438814483a97438ca`),
`import-benchmark-full.log`, `run.out`, `launch-record.txt` (base commit, working-tree status, code fingerprint, command),
`summary-against-runbook-5.json`.

## 7. The one code change this needed

`dev/m5/import_benchmark.py` (the acceptance harness, not the importer): when `--attach` finds an import that an
earlier invocation completed, the importer loads nothing and returns no reconciliation; the harness then reconciles
the database read-only against the manifest and the files (no event written) instead of failing. **Confirmed defect**
(reproduced: `full-scale-verify-20261202T065034Z/run.out`), fixed, rehearsed, then used for the run above. The
importer (`twin/identity/importer.py`) is unchanged.

## 8. Limitations

- The import was started by importer 1.0.0 (2026-11-28) and completed by the current one; its load performance is
  per invocation, not one continuous run. Correctness does not depend on that: the stored rows were compared with the
  files row for row.
- The verification proves the stored evidence equals the M4 outputs. It says nothing about the quality of the M4
  matching, and no identity has been admitted (no policy is approved — D-1).
- The verified database is at schema version 13. After the run, twin migration `0014` was added to the working tree
  (it resets two status columns of three `data_source` reference rows — [13 §3](../13-m5-2-ws2-application-integration.md));
  it touches no evidence table and has not been applied to this cluster — the next `--attach` applies it. All 56 files
  fingerprinted in the launch record (`dev/m5`, `twin/identity`, migrations 0001 – 0013, the role model, the twin
  lock) are unchanged since the run.
- Evidence class DEV: durations are not SRV-REF acceptance evidence.
- The cluster is a development cluster on this machine. Moving the verified evidence into an operational twin
  database is a separate, later step with its own decision.
