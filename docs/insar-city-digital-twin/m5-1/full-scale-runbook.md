# M5.1 — full-scale evidence import: runbook and final acceptance requirements

> Status of the full-scale real-data population: **EXECUTED AND VERIFIED — every condition of §5 is PASS**
> (2026-12-02; [full-scale-verification-report.md](full-scale-verification-report.md)). The Project Owner ordered the resumption of the historical cluster
> (directive "M5.2 Workstream 2 implementation and M5.1 full-scale import resumption"; [owner-decisions.md](owner-decisions.md)
> D-10): the interrupted import was completed on 2026-12-01 (17 771 324 rows already checkpointed + 14 277 380 loaded
> = 32 048 704) and verified on 2026-12-02 — reconciliation, 20 integrity counts, two repeat imports, a full replay
> with 0 rows stored, and the deep read-back of all 32 048 704 rows. The earlier sequencing note (population deferred
> until after the engineering phase) is superseded by that directive for this run. Final acceptance of M5.1 is the
> owner's.
>
> The procedure below is kept as written: it is what was followed (with the attach path of §4.2 instead of a fresh
> cluster), and it is the procedure for any later population.
>
> This document is the procedure for the **one** full-scale execution that M5.1 final sign-off needs, and the
> exact evidence that execution must leave — kept for when the population is scheduled. It was written in M5.1b; **M5.1b did not run a full-scale import** (assignment §9: the run
> is executed once, with the selected and integrated implementation, after the implementation review).
>
> The import writes **evidence only**. It admits nothing, mints no identifier and creates no asset; no admission
> policy is installed and none is installed by this procedure.
> *(Correction, 2026-12-04: from schema version 15 the D-1 / D-2 policies of migration `0015` are installed in every migrated database — five rows. The import still admits nothing: an admission is a separate, explicit registration run.)*

## 1. What is known today (audit, read-only)

Produced by `dev/m5/fullscale_audit.py` from the authoritative M4 manifest and the files earlier attempts left
(`.ci-work/m5-1b/evidence/full-scale-audit.json`; no database was opened).

| Item | Value |
|---|---|
| M4 run | `m4run-315a9a014dfc261d`, execution `m4run-315a9a014dfc261d-20261127T110745Z`, pipeline 1.2.2, schema `pe-m4-inventory/2` |
| Run manifest SHA-256 | `5a05aad3b8f539b23a51b2005b4408d01c8e6756aaae585455786437bbd4fdfc` |
| Dataset files | 28 in the manifest; all 28 re-hashed in M5.1b: size and SHA-256 equal the manifest (0 problems) |
| To load | 27 files, **32 048 704 rows**; `reference/county_boundaries.parquet` (3 rows) is registered only |
| Sources | Google Open Buildings `v3` · Microsoft `2026-11-12` · OpenStreetMap `extract-2026-11-23T21:21:17Z` |

Expected rows, from the manifest (not from an approximation):

| Dataset | Files | Rows expected | Reported loaded by the most advanced attempt | Outstanding |
|---|---:|---:|---:|---:|
| `source_occurrences` (Google 4 761 336 · Microsoft 2 364 508 · OSM 2 145 272) | 3 | 9 271 116 | 9 271 116 | 0 |
| `source_footprints` (9 source × county files) | 9 | 5 466 427 | 5 466 427 | 0 |
| `rejected_records` | 1 | 34 | 34 | 0 |
| `building_candidates` (Mombasa 481 293 · Nairobi 1 552 454 · **Nakuru 2 530 113**) | 3 | 4 563 860 | 2 033 747 | **2 530 113** |
| `candidate_members` (Mombasa 549 585 · Nairobi 1 787 040 · Nakuru 3 116 005) | 3 | 5 452 630 | 0 | **5 452 630** |
| `match_pairs` (Mombasa 727 299 · Nairobi 2 875 875 · Nakuru 3 223 727) | 3 | 6 826 901 | 0 | **6 826 901** |
| `shared_origin_pairs` | 1 | 7 411 | 0 | **7 411** |
| `coverage_flags` | 1 | 381 356 | 0 | **381 356** |
| `osm_relations` / `osm_relation_members` / `h3_r9_frame` | 3 | 1 438 / 3 086 / 74 445 | 0 | **78 969** |
| **Total** | **27** | **32 048 704** | **16 771 324** (15 files) | **15 277 380** (12 files) |

"Reported loaded" means a log line of the third attempt (`import-benchmark-full.log`) says the importer stored the
file's rows. It is not a reconciliation. **No attempt left a completion report**: completion, the table-by-table
reconciliation, the integrity checks at full scale, a repeat invocation and the deep verification have never been
evidenced. The historical cluster (`…/b12d2391/pg-full/pg2ub2nlx5/`, 19 GB, schema version 7) was not started or
read by the audit and is not used by this runbook.

### 1.1 Audit repeated on 2026-12-01 (read-only; same result)

The audit and the no-database preflight were run again from a clean checkout of `b5f6e46`
(`dev/m5/fullscale_audit.py … --hash-files`; `python -m PE.twin.identity preflight … --no-database`). Nothing was
started, and no database was opened.

| Question | Finding | Evidence |
|---|---|---|
| Which files were reported loaded | the same 15 of 27 (16 771 324 rows); the last line of `import-benchmark-full.log` is the Nairobi candidates | `full-scale-audit.json` → `datasets`, `most_advanced_log` |
| Which files are outstanding | the same 12 (15 277 380 rows), beginning with the Nakuru candidates | `outstanding` |
| Was a file partially processed | the Nakuru candidates (2 530 113 rows) were in progress when the server stopped: the cluster's last checkpoint is 05:03:50 and `pg_control` was last written 05:08:21 EAT on 2026-11-28, after the last log line. Whole committed batches of that file may be stored; the log cannot say how many | `pg_controldata` (read-only) on `…/pg-full/pg2ub2nlx5/data` |
| Is the M4 input intact | yes — all 28 files re-hashed, size and SHA-256 equal the manifest (0 problems, 3 376 921 565 bytes); the 11 raw source files match | `full-scale-audit.json`; `preflight-no-database-20261201.json` (`files`, `source_files`, `columns`, `key_components` = PASS) |
| Is the historical database still there | yes — 19 GB (15 GB `base`, 3.4 GB `pg_wal`), untouched since 2026-11-28 05:09 | `du`, `ls` |
| Is it complete, corrupt or recoverable | **incomplete**, and **not cleanly shut down**: cluster state `in production` with a stale `postmaster.pid` (pid 14260) and nothing listening on port 46451 — the server was killed, not stopped. PostgreSQL would replay its WAL on the next start (crash recovery), after which the import could resume at batch granularity. No corruption is indicated, and none can be excluded without starting it. **Starting it writes to the historical cluster**: that is owner decision D-10, not taken | `pg_controldata`; `postmaster.pid`; `ss -ltn` |
| Does a completion report exist anywhere | **no** — none in `…/b12d2391/evidence`, none in `~/.local/share/pe-m5-identity-b12d2391/evidence` (the two earlier build-A attempts: both `FAIL`, statement timeout), none in `~/.local/share/pe-evidence` | `completion_report_present: []`; file listing |
| Were reconciliation, repeat imports, duplicate checks or deep verification ever performed at full scale | **no** — never by any attempt | `never_evidenced` |

Conclusion: **M5.1 full-scale import — NOT COMPLETE, NOT VERIFIED.** Every item of §5 is outstanding. The one
execution described below is still required.

The audit files live in the ignored `.ci-work/m5-1b/evidence/` of the checkout that produced them; another checkout
or session does not have them and regenerates them with the same command (a few minutes; read-only).

Earlier attempts and why they stopped (existing evidence, unchanged): attempt 1 — 50 000-row transactions in file
order slowed as the hash-keyed indexes outgrew the buffer cache; attempt 2 — stopped in the candidate stage
(candidates in hashed-id order reached the GiST index in random spatial order, ≈ 1 000 rows/s); attempt 3 — the
importer with chunked staging, key-ordered inserts and the narrow footprint-key registry; its log ends after the
Nairobi candidates.

## 2. Rules of the run

1. **One run, one cluster.** Not from a development worktree running beside another implementation; not twice.
2. **A fresh, dedicated cluster** (recommended, and what this runbook describes). The historical 19 GB cluster is
   left exactly as it is. Continuing the historical cluster instead is technically possible — an M5.1a database
   upgrades to `0008` and its interrupted import resumes (tested:
   `test_an_m5_1a_database_with_evidence_an_admission_and_an_interrupted_import_upgrades_and_resumes`) — but it
   would not be one continuous measured run and it changes historical evidence: an **owner decision**
   ([owner-decisions.md](owner-decisions.md) D-10), not the default.
3. **No admission, no policy.** The preflight reports the number of installed policies; it must be 0.
   *(Correction, 2026-12-04: at schema version 15 and later the preflight reports **5** — the Owner-approved D-1 / D-2 policies. "No admission" still holds; "no policy" does not.)*
4. **Raw data and M4 outputs are only read.** The importer re-hashes every dataset file before it writes anything
   and refuses a directory that differs from its manifest.
5. **Defaults unchanged:** 500 000 file rows per transactional batch, 50 000 per COPY chunk, DuckDB reader 1 GB
   and 2 threads, importer `work_mem` 256 MB, statement timeout 900 s.

## 3. Preflight

```bash
cd <checkout of the integrated implementation>
ALIAS=$(mktemp -d) && ln -s "$PWD" "$ALIAS/PE" && export PYTHONPATH=$ALIAS     # the checkout as package PE, whatever its directory is called
PY=.ci-work/venvs/twin/bin/python                                              # source ci/lib.sh && pe_setup_venv twin, once
RUN=~/.local/share/pe-m4-building-inventory-stage3/trajectory-unresolved-e72daafb/runs/m4run-315a9a014dfc261d-20261127T110745Z
EVID=~/.local/share/pe-m5-identity/full-scale-$(date -u +%Y%m%dT%H%M%SZ)       # a NEW directory: existing evidence is never overwritten
WORK=$EVID/pg                                                                  # the cluster lives here (short path: socket limit)

git status --short && git rev-parse HEAD                                       # the integrated commit, clean
df -h "$(dirname "$EVID")" && free -m && uptime                                # disk, memory, load
pgrep -af 'PE.twin.identity import|postgres -D' || echo "no importer, no other cluster"
$PY -m PE.twin.identity preflight "$RUN" --evidence-class real_data --no-database --data-dir "$(dirname "$EVID")"
$PY dev/m5/fullscale_audit.py --run-dir "$RUN" --evidence ~/.local/share/pe-m5-identity/b12d2391/evidence --out "$EVID" --hash-files
```

Go / no-go:

| Check | Requirement | Why |
|---|---|---|
| `preflight` status | not `FAIL`; `files`, `columns`, `source_files`, `key_components` = PASS | the manifest, all 28 files and the hashed raw inputs agree |
| Free disk at `$WORK` | **≥ 60 GB** (the benchmark refuses to start below it) | estimated database ≈ 24 GB (32.05 M rows × ≈ 760 B, extrapolated from the 120k sample); WAL kept between checkpoints ≤ `max_wal_size` 4 GB; staging bloat; deep-verification CSV files (largest dataset, a few GB, under `$EVID`). The estimate is an extrapolation, not a measurement |
| Available memory | ≥ 4.5 GB before the start | `shared_buffers` 2 GB + importer ≈ 0.5 GB + DuckDB ≤ 1 GB + sorts (256 MB) + page cache |
| Other load | no other importer, benchmark or CI on the machine | the measurements are meaningless otherwise, and two full-scale databases have exhausted the disk before |
| Host lock | free: `~/.local/share/pe-host-locks/heavy-workload.holder.json` absent | `import_benchmark.py --full` takes the host lock before it creates the cluster and is refused (exit 75) while another measured run holds it (`dev/m5/host_lock.py`) |
| Historical cluster | stopped (`pgrep` shows no `postgres -D …pg-full…`) | it is not part of the run |
| Admission policies | 0 | evidence import only |

**`pgrep` is not sufficient on this host.** Each engineering session runs in its own PID namespace with its own
`/tmp`: the `pgrep` line above shows "no importer" while another session's importer is running, and the
`/tmp/weespas-disaster-recovery-benchmark.lock` of one session is invisible to another (found 2026-12-01). The run
therefore holds a lock on a path every session sees (`~/.local/share/pe-host-locks/`), and a second full-scale import
or a Stage II comparison started anywhere on the host is refused for as long as it runs. The lock makes two runs at
once impossible; it does not replace the decision of **which one session** runs it, or the checks of load and memory.

**Where to start it.** `nohup` / `setsid` inside an agent session do **not** outlive that session: its processes
live in the session's sandbox and are stopped with it (observed twice: the W1 comparison of 2026-11-28 and every
background process of the session of 2026-12-01). The one full-scale run is started from the owner's own terminal,
inside `tmux`, and its evidence directory is outside the checkout. A long `$EVID` path also breaks the cluster's Unix
socket (limit ≈ 107 characters): keep `$WORK` short.

WAL: the cluster runs with `wal_level = replica`, no archiving and no replication slot, `max_wal_size = 4GB`,
`checkpoint_timeout = 5min` — WAL is recycled at checkpoints and cannot grow without bound. Do not enable
archiving or create a slot for this run. The total WAL *written* is larger (≈ 1.3 KB per row on the sample:
of the order of 40 GB over the run); it is not kept.

## 4. The run

One command. It creates the cluster, provisions and migrates the database exactly as production
(`ops/db provision`, `twin/migrate apply`), runs the importer as a separate process as `twin_worker` through the
readiness gate, then repeats the import twice (nothing may change), replays every row once (nothing may be
stored), counts duplicate keys, and reads every row back against the files.

```bash
nohup $PY dev/m5/import_benchmark.py --run-dir "$RUN" --out "$EVID" --work "$WORK" \
      --evidence-class real_data --full --label full > "$EVID/run.out" 2>&1 &
echo $! > "$EVID/run.pid"
head -3 "$EVID/run.out"          # prints: cluster: <dir> port <port> (kept; continue with --attach <dir>:<port>)
```

The cluster is **kept** (stopped) when the command ends, successfully or not.

### 4.1 Monitoring

```bash
tail -f "$EVID/import-benchmark-full.log"            # one line per committed batch: rows, %, rows/s, peak RSS; one per dataset
df -h "$WORK"; du -sh "$WORK"/pg*/data/pg_wal        # free disk; WAL kept (must stay near max_wal_size)
ps -o pid,rss,etime,cmd -p "$(pgrep -f 'PE.twin.identity import')"      # importer RSS (bounded: ≈ 0.5 GB on the sample)
# per dataset: expected / checkpointed / stored / outstanding (read-only; any role)
PGPORT=<port> psql -h 127.0.0.1 -U pgbench twin_import_1 -c \
  "SELECT path, dataset_status, rows_expected, rows_checkpointed, rows_outstanding, last_commit FROM v_m4_import_accounting ORDER BY last_commit NULLS LAST"
```

Stop conditions (stop means: let the current batch finish if possible, then `kill` the importer — it is safe at
any moment): free disk below 10 GB; `pg_wal` growing far beyond 4 GB; importer RSS growing steadily beyond 2 GB;
a batch rate that collapses and does not recover (compare with the log of attempt 3: occurrences ≈ 5 500 rows/s,
footprints ≈ 1 100–2 200 rows/s, candidates ≈ 2 600–3 500 rows/s — historical, shared-host figures, not targets).

### 4.2 Recovery

The import is resumable at batch granularity. A batch is one transaction — staged rows, checks, inserts, the
checkpoint row, the staging cleanup — so an interruption leaves exactly the checkpointed rows, an import that says
`incomplete`, and nothing that can be admitted.

| What happened | What to do |
|---|---|
| Importer killed, crashed, or the terminal was lost | Wait until its server backend is gone — it finishes or abandons the statement it was in and rolls the batch back: `SELECT count(*) FROM pg_stat_activity WHERE application_name = 'twin-identity-import'` must be 0 (the importer otherwise answers *another import of run … is in progress*; `--wait-for-lock-s N` waits for it). Then continue: `$PY dev/m5/import_benchmark.py --run-dir "$RUN" --out "$EVID" --work "$WORK" --evidence-class real_data --full --label full-resumed --attach <dir>:<port>` |
| Machine rebooted / cluster stopped | The same `--attach` command: it starts the kept cluster (crash recovery replays the WAL; unlogged staging tables come back empty) and resumes |
| `ImportFailed … batch N … was not stored` | A row of that batch failed a check, or rows were already stored under the same keys. Nothing of the batch is stored. The message names the file, the rows and the count. This is a defect of the input or of the database state, not a transient: **stop and investigate**; do not edit data |
| `the checkpoints … do not form one chain` | The checkpoint rows were tampered with or written by something else. Stop |
| A batch that is many times slower than the ones before it, from `candidate_members` on (or a statement timeout there) | Seen on the 120k sample on 2026-12-01: occasional imports × 4 slower overall, × 5 – 21 on the datasets that join against tables the same import has just filled. **Cause not established** ([performance-and-resources.md §10.2 – §10.3](performance-and-resources.md#102-finding-the-load-time-of-one-import-is-not-deterministic--planner-statistics-during-a-load)): a controlled experiment did **not** support the stale-statistics explanation first suspected. The import stays correct and resumable; the open question is time. Watch the per-batch rates; if a batch exceeds the statement timeout, use the row below. Investigate before the population is scheduled |
| Statement timeout in a batch or in the reconciliation | Re-run with `--statement-timeout-s 3600` (the import resumes; if only the reconciliation was left, only it runs) |
| Reconciliation `FAIL` | The import stays `incomplete` with a `verification_failed` event listing the failing counts. Stop and investigate; a repeat runs the reconciliation again |
| Disk full | PostgreSQL stops. Free space (never by deleting `pg_wal` or evidence), then `--attach` |
| A second importer started by mistake | It is refused (advisory lock per run) and writes nothing |

A resumed run is complete and acceptable as an import, but its wall time, WAL and rates are those of each
invocation: the performance figures of a resumed run are reported per invocation and are **not** one continuous
measurement.

## 5. Final reconciliation and the evidence that declares completion

Everything below must be present in `$EVID` and true. Anything missing or false: the full-scale import stays
**NOT VERIFIED** (or **FAIL**, with the reason).

| # | Requirement (assignment §9) | Evidence | Where |
|---|---|---|---|
| 1 | All Google, Microsoft and OSM source records of the three counties | `tables`: `m4_source_occurrence` 9 271 116 = expected; per source 4 761 336 / 2 364 508 / 2 145 272 in `accounting.occurrences_by_source_and_disposition` | `import-benchmark-full.json` → `initial_imports[0].tables`, `accounting` |
| 2 | All footprints and candidate groups | `m4_source_footprint` 5 466 427; `m4_candidate` 4 563 860 (Mombasa 481 293 · Nairobi 1 552 454 · Nakuru 2 530 113) | same |
| 3 | All members and related evidence | `m4_candidate_member` 5 452 630; `m4_match_pair` 6 826 901; `m4_shared_origin_pair` 7 411; `m4_coverage_flag` 381 356; diagnostics 1 438 / 3 086 / 74 445 | same |
| 4 | Every rejected record accounted for | `m4_rejected_record` 34, each with its reason; integrity `rejected_records_without_their_excluded_occurrence` = 0 and `excluded_occurrences_neither_footprint_nor_rejected_record` = 0 | `integrity` |
| 5 | No unexplained missing rows | every dataset: `rows_expected = rows_checkpointed = rows_stored`, `rows_outstanding = 0`, `checkpoint_chain = PASS`; `totals.rows_expected = 32 048 704 = rows_reconciled` | `m4_import.reconciliation` (`totals`, `datasets`), `v_m4_import_accounting` |
| 6 | No unexpected duplicates | `duplicate_logical_records`: all 0; `rows_already_present` = 0 in every dataset | `import-benchmark-full.json` |
| 7 | No orphan foreign keys / wrong relationships | all 20 integrity counts = 0 | `integrity` |
| 8 | Manifest-to-database reconciliation, also against M4's own accounting | `reconciliation.status = PASS`; `m4_source_accounting.status = PASS` (M4's `reports/source-accounting.json` restated from the stored rows; the records M4 counted outside its bbox prefilter and never listed are quantified per source) | same |
| 9 | Successful completion state | `v_m4_import_status.status = complete`; events `started` (… `resumed`) `completed` | database; `status` command |
| 10 | A repeat invocation produces no duplicates | `repeat_imports`: 2 × `already_complete`, `tables_changed = []`; `replays`: `rows_inserted = 0`, `tables_changed = []` | `import-benchmark-full.json` |
| 11 | Row-for-row equality with the files | `deep_verification.status = PASS`, 27 / 27 datasets, 32 048 704 rows compared | same |
| 12 | Checksums | file size and SHA-256 of all 28 files = manifest, before the import and at the deep verification | `deep_verification.files`; audit |
| 13 | Runtime and resources | wall time, time per phase, rows/s per dataset, importer peak RSS, WAL bytes, database and table sizes, temporary files, environment | `initial_imports[0]`, `database_after_load`, `environment` |
| 14 | No identity was created | `admitted_assets_and_xrefs`: `asset`, `asset_xref`, `identity_admission`, `wsp_identity_ledger` all 0; `identity_policy` 0 rows | same; preflight |

Then, once: record the result (the numbers above, PASS / FAIL per row) in
[ingestion-and-accounting.md §5](ingestion-and-accounting.md) and
[performance-and-resources.md §4](performance-and-resources.md), keep `$EVID` (JSON, logs) and the stopped
cluster, and update the completion matrix. Only then can M5.1 be signed off.

## 6. What this procedure does not do

It does not admit a candidate, activate a policy, calibrate a threshold, label a pair, open an API or touch the
historical cluster, the raw acquisition or the M4 run directory. Its performance figures are of a developer
machine (class DEV, 05 §1.2): they show the import completes within the machine's resources, not what a
production server achieves.
