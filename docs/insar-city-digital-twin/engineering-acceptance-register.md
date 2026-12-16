# Engineering acceptance register — software engineering phase

The persistent register of the current phase's engineering requirements (owner directive of 2026-11-30, §6). Every
entry gives:
- **requirement:** its ID and description;
- **target:** a numerical target, or an exhaustive pass/fail check;
- **conditions:** the test environment and workload;
- **how:** the command or procedure that verifies it;
- **result:** the measured result of the latest execution;
- **status:** see below;
- **evidence:** where the logs are;
- **depends on:** any dependency or owner approval.

A requirement is complete only when its criterion has passed and its evidence is recorded.

**Environment for every entry unless stated:**
- local development machine: WSL2 Ubuntu 22.04 (kernel 6.6.87.2), Intel Core i7-8665U, 8 logical CPUs, 7.6 GB RAM,
  2 GB swap; PostgreSQL 14.24 + PostGIS 3.2, Redis 6.0.16;
- Python 3.10.12 (system: GDAL 3.4.1) and Python 3.12.16 (Weespas, project-local under `.ci-work/python`); Node 22.23;
- class **DEV** (05 §1.2): shared with other work, so never SRV-REF acceptance evidence.

**Evidence root:** `~/.local/share/pe-evidence/engineering-phase-2026-12-01/` on the development machine, written
below as `$EV`. It is **outside the checkout on purpose**: the earlier root `.ci-work/engineering-phase/evidence/` is
ignored by Git and did not survive a fresh checkout — the first populated register's evidence, the M5.1c Stage I
evidence and the M5.1c acceptance contract were lost with it (§1). Evidence is local; GitHub holds the source and this
register, not the logs. Verification is local only.

**Status values.**

| Status | Meaning |
|---|---|
| **PASS** | the check was executed in the run named in the row, passed, and its evidence is at the path given |
| **FAIL** | an executed check failed |
| **NOT RUN** | the check was not executed |
| **BLOCKED** | a named prerequisite prevents execution |
| **NOT VERIFIED** | the available information does not establish acceptance (including: reported earlier, evidence not accessible) |
| **MEASURED — TARGET AWAITING OWNER APPROVAL** | a measurement exists; the number it is compared with is a proposal |
| **PLANNED** · **DEFERRED TO REAL-WORLD EVALUATION** | not part of this phase's executed work |
| **DEFERRED — POST-ENGINEERING DATA POPULATION** | a data-population operation that follows this phase by the owner's sequencing direction of 2026-12-01; still required, its acceptance conditions unchanged and not PASS |

**Sequencing (owner direction of 2026-12-01, established; not reopened):** this phase is completed and verified
first; the full-scale project data population follows it, then real-world matching evaluation
([collaboration standard §16](../engineering-collaboration-standard.md#16-authoritative-owner-sequencing-decision)).
Engineering completion of this phase is judged on the rows of this register that belong to the phase. The deferred
population (§2.3) is not among them.

A result reported by an earlier session or trajectory is **HISTORICAL** until the check is run again or its original
evidence is examined; the row says which. A milestone is not complete because some of its component checks pass.

All results below are of **2026-12-01**, executed at the commit named in each section, unless the row says HISTORICAL.

---

## 1. Reconciliation of the pre-selection hand-over

[`pre-selection-evidence-handover-2026-12-01.md`](pre-selection-evidence-handover-2026-12-01.md) preserved findings of
two trajectories (A and B) from conversation text. Each claim was checked against what is actually on the machine.

### 1.1 Trajectory A — TAMSAT (data root `~/.local/share/pe-rainfall-traj-a41c504f/`, found intact)

| Hand-over claim | What the accessible evidence shows | Status |
|---|---|---|
| 2020 acquisition: 12/12 files, **58,206,538 bytes**, zero failures, 1,324 s | A's manifest records 12 provider files, every one on disk with its recorded size and SHA-256 (re-hashed), first attempt each, no failure. Their sizes sum to **58,198,346 bytes**, not 58,206,538 (8,192 less): the reported byte figure is **not supported** by the files. All 12 are SHA-256-identical to B's independent acquisition of the same day. The 1,324 s has no surviving log; the manifest's retrieval times (06:42:13 → 07:03:27 UTC, root created 06:39:59) are consistent with it | **PASS** for 12/12 files and integrity (verified now); byte figure corrected; duration HISTORICAL |
| Real-file reader test passed on `rfe2020_01.v3.1.nc` | A's log is not accessible. The same test was run again on that file (identical SHA-256) with tool 1.2.0: 1 test, OK | **PASS** (re-executed: RAIN-04); A's own run HISTORICAL |
| Real crop validation: 7/7 checks, 12/12 months, zero source/crop mismatches | A's validation report is on disk (`reports/tamsat_v3_1_monthly/validation-2020-01_2020-12.json`, tool 1.0.0): PASS, 7 checks, 12 months, `mismatched: []` | **PASS** (original evidence examined) |
| Finite values in 0–3,000 mm; worst NoData 0.0652 % (December 2020) | Report: no non-finite, none out of range; `worst_pct 0.0652`, `worst_month 2020-12`. 0–3,000 mm is the proposed plausibility ceiling, not the measured range: the measured values are **0 – 792.3 mm** | **PASS** against the *proposed* thresholds (RAIN-06, RAIN-07) |
| Reproducibility: 12/12 crops byte-identical across independent roots | A's root and A's `-repro` root: 12/12 crop SHA-256 equal (re-hashed). Also equal to B's crops (tool 1.1.0) and to the re-processing with tool 1.2.0 | **PASS** (verified now, extended to four roots) |
| Processing 3.2 s / 102 MB; validation 1.7 s; bundling 1.2 s | No log of A's survives. B's logs of the same workload: 2.61 s / 105 MB, 1.21 s, 1.25 s; re-run with 1.2.0: 1.19 s / 106 MB, 0.64 s, 0.62 s (page cache warm) | A's figures HISTORICAL; comparable measurements in RAIN-10 |
| Real TAMSAT twin ingestion: NOT RUN | Run since: the real bundle ingested into a disposable twin database (RAIN-09) | **PASS** (new) |
| IMERG real acquisition/read: NOT RUN (no credentials) | Still no credentials (`~/.netrc` absent, no `EARTHDATA_*`): the acquisition stops with exit status 3 | **BLOCKED** (RAIN-12) |
| Rainfall unit tests: 33 passed, 1 skipped | The suite is now 45 tests; run again: see RAIN-01 | superseded; **PASS** (re-executed) |
| A's populated register | not recovered anywhere on the machine | **NOT VERIFIED** — rebuilt here from evidence |
| A's privacy findings on migration `0012`; its migration performance benchmark (invalidated by variability) | no file of A's on these survives. Nothing is recorded as a performance pass; the gate's cost is measured in PRIV-PERF-01, with its noise | HISTORICAL; not a pass |

A's bundle (`rainfall-bundle-3ed8d1b9cfb3.json`, tool 1.0.0) embeds a creation time, so the same content bundled twice
got two hashes; that was fixed in tool 1.1.0. The bundle of record is now `rainfall-bundle-7158ebc37352.json` (1.2.0).

### 1.2 Trajectory B — integration, provenance, cross-service and browser evidence

| Hand-over claim | What the accessible evidence shows | Status |
|---|---|---|
| Stage I was verified on an earlier tree; 13 identity files differ, incl. `importer.py`, `datasets.py`; migration `0012` added | Confirmed: `git diff --stat fe86151 HEAD -- twin/identity` = 13 files (+2 218 / −186); `twin/inventory` 9 files; migrations 0009 – 0012 are new. In `importer.py` / `datasets.py` the changes are a file-column identifier check and static-analysis annotations | **PASS** (finding verified) → Stage I rerun: §3 |
| Workload provenance PASS, 10/10 acquisition files | B's original report file was not found. Run again: PASS, 10/10 files (3 584 802 911 bytes), 17/17 raw inputs, sample parent and manifest, 2 288 771 rows per import | **PASS** (re-executed: M51C-PROV) |
| Cross-service JWT logs, rerun-after-fix logs, browser E2E logs, backend summaries were located | The surviving logs were read (`$EV/prior-session/`). **They are not passes:** `test-cross-service.sh release` failed three times (first: no PostgreSQL server binary chosen; after the harness fixes: `cross-service-revocation FAIL(2)` twice — the session-authority process did not start); `test-e2e.sh pr` never ran a test (the Chromium download stopped at 50 %); `weespas-postgres` was refused (shared lock held) and then cut off. Mobility 19/19, Commerce 1 022 + 1 018, Weespas 1 069, InSAR frontend 49 did pass in those logs | HISTORICAL for the passes; the failures were real — see §4 for the fix and the current results |

---

## 2. M5.1 — the M4-to-Twin importer, and the full-scale population

Two different things, kept apart as the owner's direction requires:
- **§2.1 the importer — engineering, verified now.** Its data contracts, database behaviour, accounting,
  reconciliation, integrity, resumability, replay safety and resources, on the representative 120k real-data sample
  and in the test suites.
- **§2.3 the full-scale population of the three counties — EXECUTED AND VERIFIED, 2026-12-02.** 27 datasets,
  32 048 704 rows; every condition PASS. The owner ordered the resumption of the historical cluster (D-10 decided);
  until then this entry read "deferred".

A §2.1 result verifies the software within the sample's scope. It is not a full-scale result.

### 2.1 Importer engineering — representative real-data verification (this phase)

Run of 2026-12-01, **commit `9703103`** measured as a clean clone (`git status --porcelain` empty, recorded in the
report), with source identity recorded: the package was imported from the clone. Workload: the representative 120k
real-data sample `m4run-315a9a014dfc261d+sample-c4d530ac34c0`, a deterministic subset of the three-county M4 run
covering all three counties and every source combination. Per import: 120 124 core candidates (361 439 with context),
426 280 footprints, 441 314 occurrences, 539 851 pairs; 12 dataset kinds, 27 files, **2 288 771 rows** (3 more,
`county_boundaries`, registered only). Its provenance back to the 10 acquired source files is PASS (M51C-PROV).
Disposable PostgreSQL 14.24 + PostGIS 3.2.0 cluster with the durable benchmark settings; importer defaults
(500 000-row batches, 50 000-row COPY chunks); the importer ran as a separate process, as `twin_worker`, through the
readiness gate. Host: DEV laptop (§ environment), idle apart from this run.

Command (from the clone; `ALIAS` makes the clone importable as `PE`):

```
PYTHONPATH=$ALIAS .ci-work/venvs/twin/bin/python dev/m5/import_benchmark.py \
    --run-dir ~/.local/share/pe-m5-identity/b12d2391/sample-120k --out ~/.local/share/pe-ib/out --label sample-120k-at-9703103
```

Exit status 0, overall **PASS**. Report: `$EV/m5-1-importer/import-benchmark-sample-120k-at-9703103.{json,log}`.
A first start was refused by the importer before any database was written, because it was passed
`--evidence-class real_data` for a sample whose class is `real_data_sample`. That was the operator's error, and the
refusal is correct behaviour. Kept: `$EV/m5-1-importer/attempt0-operator-error-evidence-class.stdout.log`.

| ID | §18 item | Requirement (existing design source) | Result | Status |
|---|---|---|---|---|
| M51-ENG-01 | 1, 2 | The importer loads the M4 evidence schema through the production path: provisioning and migration as in production, readiness gate, runtime role ([11](11-m5-1-identity-foundation.md); [ingestion-and-accounting §1](m5-1/ingestion-and-accounting.md)) | 3 measured imports, each into a fresh database at schema 12: `PASS`; 27 / 27 files, 2 288 771 rows read = rows stored, 27 batches each | **PASS** |
| M51-ENG-02 | 3 | Manifest reconciliation and accounting: every dataset `rows_expected = rows_stored`; rejected records accounted for by reason; manifest SHA-256 and every file's size and SHA-256 checked | reconciliation `PASS` in all 3 imports; 28 / 28 files checked at the deep verification (0 problems); rejected records listed by source and reason in the report. The comparison with M4's own `source-accounting.json` is NOT_APPLICABLE on a sample (a sample carries its counts in its manifest) — it is a full-scale check (§2.3 #8) | **PASS** (sample scope) |
| M51-ENG-03 | 6 | No duplicate logical records; no orphan relationships; no staging rows left | duplicate-key counts 0 in all 9 checked tables; the **20 integrity counts** 0 in every import and at the deep verification; staging tables 0 rows | **PASS** |
| M51-ENG-04 | 5 | Idempotency: a repeat invocation changes nothing; a replay re-stages every row and stores none | 2 repeats: `already_complete`, 2.3 s and 2.4 s, tables changed: none. 3 replays: 2 288 771 rows read, **0 inserted** each (≈ 103 s), tables changed: none | **PASS** |
| M51-ENG-05 | 4 | Interruption and recovery: SIGKILL of the importer mid-load leaves an incomplete, consistent import; the same command finishes it | killed (exit −9) after 13 committed batches; 867 628 rows checkpointed = 867 628 stored; status `incomplete`; staging empty; resume skipped the 867 628 and read the remaining 1 421 143 (0 found already stored), events `started, resumed, completed`, reconciliation PASS, row counts equal to an uninterrupted import, deep verification after resume PASS (27 / 27) | **PASS** |
| M51-ENG-06 | 2, 3 | Deep verification: every stored row read back and compared with the files | 27 / 27 datasets, **2 288 771 rows** compared, 0 failed, 84.4 s | **PASS** |
| M51-ENG-07 | 9, 10 | The evidence import admits nothing: no asset, cross-reference, admission or ledger entry; no personal data (privacy PRIV-DWL-02, PRIV-ENF-01; [security-and-privileges §6](m5-1/security-and-privileges.md)) | `asset`, `asset_xref`, `identity_admission`, `wsp_identity_ledger`: 0 rows after all imports, repeats and replays; the importer ran as `twin_worker` (least privilege; its privilege matrix: C4 in §3.2) | **PASS** |
| M51-ENG-08 | 8 | Performance and resources, recorded (no owner-approved target: D-11 is in the real-world evaluation phase) | wall time 202.2 / 227.2 / 204.7 s → **10 114 – 11 359 rows/s**. Importer phases (import 1): insertion 120.5 s, staging 33.1, validation 22.7, extraction 12.5, finalisation 11.2, checksums 0.8. Rates by kind (import 1): source records 12 867/s, footprints 8 824/s, candidates 8 370/s, members 18 607/s, pair evidence 14 499/s. Importer peak RSS **431 – 440 MB**. WAL **2.17 GB** per import (≈ 948 B/row). Database after load 1.73 GB | **MEASURED — TARGET AWAITING OWNER APPROVAL** |
| M51-ENG-09 | 7 | Migrations and schema compatibility | 3 fresh installs and 3 upgrades from version 5, 26 / 26 probes each, one final catalogue (C1–C3 check, §3.2); twin suite 584 / 584 (§4) | **PASS** |

HISTORICAL comparison, not a pass or fail: the same sample on 2026-11-28, at `68b03bf` with 50 000-row batches,
took 453.6 / 480.2 / 407.1 s per import. The present importer with 500 000-row batches takes ≈ 47 % of that time on
the same machine. Both are DEV-class figures.

What this does **not** establish: anything at full scale. Rows, table sizes, WAL, index depth and run time all grow
by ≈ 14 × at full scale; the outcome there is §2.3.

### 2.2 Read-only audit and preflight of the full-scale run (2026-12-01; historical — the run was executed on 2026-12-02, §2.3)

| ID | Requirement | How | Result | Status | Evidence |
|---|---|---|---|---|---|
| M51-AUD-01 | Establish from the authoritative manifest and the earlier attempts which datasets were ever reported loaded | `dev/m5/fullscale_audit.py --run-dir <M4 run> --evidence ~/.local/share/pe-m5-identity/b12d2391/evidence --out $EV/m5-1 --hash-files` | 15 of 27 files reported loaded (16 771 324 rows) by the most advanced attempt; **12 files, 15 277 380 rows outstanding**; no completion report from any attempt | **PASS** (the audit ran; its finding is that the import is NOT VERIFIED) | `$EV/m5-1/full-scale-audit.{json,md}` |
| M51-AUD-02 | Input manifest and checksums agree | same command (`--hash-files`) and `python -m PE.twin.identity preflight <run> --evidence-class real_data --no-database` | 28/28 dataset files: size and SHA-256 equal the manifest (3 376 921 565 bytes); 11 raw source files match; `manifest`, `key_components`, `files`, `columns`, `source_files` = PASS | **PASS** | `$EV/m5-1/preflight-no-database.json` |
| M51-AUD-03 | Historical database condition, without starting it | `pg_controldata` on the historical data directory (reads one file) | 19 GB; cluster state `in production`, last checkpoint 2026-11-28 05:03:50, control file 05:08:21; stale `postmaster.pid`; not shut down cleanly → a start would run crash recovery, i.e. **write to it** | **PASS** (inspection only); cluster preserved untouched — not started, recovered, modified or reused. The inspection establishes its control state, not whether its contents are complete or recoverable | `$EV/m5-1/historical-cluster-pg_controldata.txt` |
| M51-PRE-01 | Disk ≥ 60 GB at the import location | `df` | 895 GB free | **PASS** | preflight JSON (`disk`) |
| M51-PRE-02 | Memory ≥ 4.5 GB available before the start | `free -m` | 4.7 – 5.4 GB available while idle (7.6 GB machine) — met only with nothing else running | **PASS** at inspection time; to be re-checked at the start | — |
| M51-PRE-03 | Host sufficiently idle; one designated run; no competing heavy workload | `dev/m5/host_lock.py` (taken by `import_benchmark.py --full`), load average | the lock mechanism is tested (`test_two_measured_runs_never_share_the_host…`, `test_a_measured_comparison_and_a_full_scale_import_are_refused…`: PASS in the twin suite) | **NOT RUN** — checked when the population is scheduled | twin suite report |
| M51-PRE-04 | Database connection preflight (`database` check, 0 admission policies) | preflight **with** a database | needs the destination database of the run | **NOT RUN** — at scheduling | — |
| M51-PRE-05 | Destination of the run — owner decision **D-10** (fresh dedicated cluster, or continue the historical one) | [owner-decisions.md](m5-1/owner-decisions.md) D-10, item 7 | as recorded on 2026-12-01: "deferred until the population is scheduled; then reassessed from that day's evidence". **Superseded 2026-12-02:** the owner decided D-10 (resume the historical cluster) and the population was executed and verified (§2.3) | **DECIDED AND EXECUTED 2026-12-02** (was: DEFERRED — POST-ENGINEERING DATA POPULATION) | [report](m5-1/full-scale-verification-report.md) |

### 2.3 The full-scale population — its acceptance conditions (runbook §5)

**Status: PASS (2026-12-02), awaiting the owner's acceptance.** One verification run on the completed import:
`~/.local/share/pe-m5-identity/full-scale-closure-20261202T101623Z/import-benchmark-full.json` (exit 0; base commit
`1a7ef10` + the uncommitted working tree fingerprinted in its launch record; Python 3.12.16). Report with the
per-table and per-file numbers: [m5-1/full-scale-verification-report.md](m5-1/full-scale-verification-report.md).
The import itself was completed on 2026-12-01 (`full-scale-resume-20261201T224811Z/`) and was not repeated.

| # | Condition | Status |
|---|---|---|
| 1–3 | all source records, footprints, candidates, members and related evidence loaded (27 datasets, 32 048 704 rows) | **PASS** — 11 tables equal the manifest |
| 4 | every rejected record accounted for | **PASS** — 34 |
| 5 | no unexplained missing rows (`rows_expected = rows_checkpointed = rows_stored`) | **PASS** — 0 outstanding |
| 6 | no unexpected duplicates | **PASS** — 0 in 9 relations |
| 7 | no orphan relationships (20 integrity counts = 0) | **PASS** — 20 / 20 are 0 |
| 8 | manifest-to-database reconciliation, also against M4's accounting | **PASS** |
| 9 | completion state `complete` | **PASS** |
| 10 | two repeat invocations change nothing; a replay inserts nothing | **PASS** — 2 × `already_complete`; replay 32 048 704 rows read, 0 inserted (Google, Microsoft, OSM and all other files) |
| 11 | deep row-for-row verification, 27/27 datasets | **PASS** — 32 048 704 rows compared |
| 12 | checksums of all 28 files at the import and at the deep verification | **PASS** — both |
| 13 | runtime and resources recorded | **PASS** (recorded; a resumed import is not one continuous measurement) |
| 14 | no identity or asset created as a side effect | **PASS** — 0 assets, cross-references, admissions, ledger rows; 0 staging rows |

Confirmed defect found on the way, in the acceptance harness and not in the importer: `dev/m5/import_benchmark.py`
failed with `KeyError('reconciliation')` when attached to an import that was already complete (reproduced:
`full-scale-verify-20261202T065034Z/run.out`). Fixed (a read-only reconciliation at that step), rehearsed on a
synthetic run, then used.


## 3. M5.1c — verification closure

**Status: OPEN.** Stage I was produced on tree `fe86151` (2026-11-28). The integrated tree differs (§1.2), so its
checks were run again on the integrated tree (§3.2). Stage II: §3.3.

### 3.1 The acceptance contract is not available — what that limits

The contract (`.ci-work/m5-1c/contract/m5-1c-original-acceptance-contract.md`), the script that computed every gate
status from evidence (`build_acceptance.py`), the Stage I evidence and its acceptance report existed only in an
ignored directory of an earlier checkout. A search of the whole Linux filesystem and of the Windows user profile found
none of them (2026-12-01). What the tracked record still defines is the **group** each check serves
([m5-1c-verification.md §1](m5-1/m5-1c-verification.md)): A1–A2, A3, B1–B3, C1–C3, C4, D1–D8, E1–E4, F1–F2, and the
fixed thresholds in `dev/m5/compare_import.py` (which cite "the M5.1c contract §5.6").

Consequences, applied below:
- a **check** is reported PASS when it was executed and passed;
- an individual lettered **gate** (for example "B2") is not reported as met where its exact wording is unknown: it is
  **NOT VERIFIED — contract text unavailable**. No criterion is inferred;
- **F1 and F2** ("final acceptance closure") cannot be computed at all without the contract and the builder.

**Needed from the owner:** the contract file (a copy from another machine or backup), or a re-issued contract. Once
it is back it belongs in a tracked location.

### 3.2 Stage I checks, rerun on the integrated tree (commit `82017e2`)

| Gate group | Check (as documented) | Command | Result on the integrated tree | Check status | Gate status | Evidence |
|---|---|---|---|---|---|---|
| A1, A2 | OSM relations 74 / 76 at 1e-7° and 1e-4°, measured independently of the production code | original script lost; reconstruction: `/usr/bin/python3 dev/m5/osm_74_76_check.py --out $EV/m5-1c/stage1/osm` (fixture ring coordinates, vertex rounding, OGR assembly — no pipeline code) | 74: 1 polygon / 2 holes at 1e-7° (1 399.7 m², fixture 1 400) → 1 polygon / **1 hole** at 1e-4°; 76: 2 polygons / 1 hole (1 231.6 m², fixture 1 232) → **1 polygon** / 1 hole; all valid; every outcome equals what the pipeline's tests assert | **PASS** (reconstructed check) | **NOT VERIFIED** — not the original script; contract text unavailable | `$EV/m5-1c/stage1/osm/osm-74-76-independent-check.json` |
| A3 | the two targeted regression tests | within the full twin suite: `test_r3_osm_relations_whose_rings_only_touch_are_built_at_the_default_grid_with_their_members`, `test_r3_osm_normalisation_that_changes_polygons_or_holes_is_excluded_with_evidence` | both pass (584-test run of the full suite) | **PASS** | NOT VERIFIED as a lettered gate (contract text unavailable) | `$EV/reports/test-backend-twin/twin.junit.xml` |
| B1–B3 | full twin suite, test floor enforced | `bash ci/test-backend.sh twin` | 584 tests · 584 passed · 0 failed · 0 skipped (1 825 s); steps `m3qa-unittest`, `m3-downloader-unittest`, `rainfall-unittest`, `twin`, `twin-floor` all pass; floor 571 | **PASS** | NOT VERIFIED per individual gate (contract text unavailable) | `$EV/suites/backend-twin.log`, `$EV/reports/test-backend-twin/` |
| C1–C3 | 3 fresh installations and 3 upgrades, probes each, ledger identities preserved | `dev/m5/migration_acceptance.py --out $EV/m5-1c/stage1/migration` | **Run 1, tool as written: FAIL** — 3 fresh installs PASS; 3 upgrades FAIL ("changed or lost 2, unexplained 1; rows preserved False"): the tool allowed one re-created definition and two new reference rows, and migration `0011` adds a second documented widening and two more rows. **Run 2, tool corrected (`82017e2`): PASS** — 3 fresh + 3 upgrades; 26/26 probes each; versions 0–12; 0 audit and 0 readiness findings; 85 tables; one final catalog (`d80e3b2a…`); each widening verified as a superset; pre-existing reference rows unchanged, 4 added; 150 of 150 pre-existing identities on the ledger | **PASS** after a correction to the check (run 1 **FAIL** is kept) | NOT VERIFIED per individual gate | `$EV/m5-1c/stage1/migration/`, `$EV/suites/stage1-migration-acceptance.log` |
| C4 | security probes and the privilege matrix | `dev/m5/security_acceptance.py --out $EV/m5-1c/stage1/security` | 131 probes (owner 19, `twin_worker` 50, `twin_api` 31, `twin_backup` 31), 0 failed; privilege matrix 48 objects × 4 roles = 192 cells, 0 mismatches; 0 audit findings before and after; 0 SECURITY DEFINER functions; default privileges PASS; secrets scan 102 files, 0 hits; schema 12 | **PASS** | NOT VERIFIED as a lettered gate | `$EV/m5-1c/stage1/security/`, `$EV/suites/stage1-security-acceptance.log` |

Tree: the twin suite ran at `cecf077`; `82017e2` differs from it only in `dev/m5/migration_acceptance.py` (the tool itself) and documentation, so the suite result holds for `82017e2`. The first start of both acceptance tools died before any check ran (`pg_ctl start` failed: the evidence path was too long for a Unix socket) — a harness condition, kept as `…DID-NOT-START…log`, not a check result. `twin_reviewer` is not among the four roles of the security acceptance tool; it is covered by the twin suite.

| ID | Requirement | How | Result | Status | Evidence |
|---|---|---|---|---|---|
| M51C-PROV | The representative workload has its documented provenance (acquisition → M4 run → sample) | `dev/m5/workload_provenance.py --acquisition … --m4-run … --sample ~/.local/share/pe-m5-identity/b12d2391/sample-120k --out $EV/m5-1c/workload` | PASS: 10/10 acquisition files (3 584 802 911 bytes); 17/17 raw inputs of the M4 run; sample parent and manifest `cf8d086a…6e29`; 2 288 771 rows per import; nothing written to the inputs | **PASS** (workload provenance only — not a performance result) | `$EV/m5-1c/workload/workload-provenance.json` |
| M51C-LOCK | Two measured runs never overlap, across sessions | twin suite tests of `dev/m5/host_lock.py` | `test_two_measured_runs_never_share_the_host_and_a_killed_holder_leaves_no_lock` and `test_a_measured_comparison_and_a_full_scale_import_are_refused_while_another_measured_run_holds_the_host`: pass; and in use: the Stage II run holds the lock (holder note recorded in each report) | **PASS** | twin suite report |

### 3.3 Stage II — representative importer comparison and concurrency comparison

Baseline `e56e2e9ad9d1c3e47566028e85d9a0845692ee8e`; candidate: a clean clone of commit `82017e2e552d80dce4e5011ddc66f9ba6463f784`; workload: the
120k sample (2 288 771 rows per import); 1, 2 and 4 importers, serially; thresholds fixed in the harness — candidate
median throughput ≥ 90 % of the baseline's, median peak RSS ≤ 110 %, median P95 batch-commit interval ≤ 110 %;
relative range of throughput and of wall time ≤ **15 %** per variant, else one extension batch, else NOT VERIFIED.
Procedure: `dev/m5/stage2_chain.sh` (preflight, provenance, then `dev/m5/compare_import.py --workers N`).

Run of 2026-12-01, started 10:56 UTC from a clean clone (0 uncommitted paths). Preflight: 894 GB free, 5.9 GB memory
available, load average 1.3, host lock free, workload provenance PASS. One PostgreSQL 14.24 cluster per level with
durable settings (`fsync`, `synchronous_commit`, `full_page_writes` on; `shared_buffers` 2 GB; `max_wal_size` 4 GB);
importer defaults (500 000-row batches, 50 000-row COPY chunks). Host condition: the laptop was otherwise idle from
this session's side (one resumable ≈ 50 KB/s download; documentation edits); load from outside the session's view was
present at times (below). Each level is one invocation; no run was dropped, no threshold touched.

**Harness gates per level** (the eight checks `compare_import.py` evaluates; their mapping onto the individual lettered
gates is in the unavailable contract):

| Harness gate | Threshold | 1 importer (`w1`) | 2 importers (`w2`) | 4 importers (`w4`) |
|---|---|---|---|---|
| measured runs per variant | ≥ 3 | 6 + 6 (extension batch ran) — PASS | 3 + 3 — PASS | not measured |
| source identity (every process ran the snapshot it was given; snapshots unchanged) | all checks | 28 / 28; 30 snapshot re-verifications unchanged — PASS | 24 / 24; 18 unchanged — PASS | not measured |
| workload equivalence (same manifest, rows, batch sizes, one cluster) | equal | 2 288 771 rows; PASS | PASS | not measured |
| candidate median throughput / baseline | ≥ 0.90 | **1.058** (10 781 vs 10 187 rows/s) — PASS | **1.008** (13 378 vs 13 272 rows/s, sum of both importers) — PASS | not measured |
| candidate median peak RSS / baseline | ≤ 1.10 | **1.010** (434 vs 430 MB) — PASS | **0.954** (437 vs 458 MB per importer) — PASS | not measured |
| candidate median P95 batch-commit interval / baseline | ≤ 1.10 | **1.011** — PASS | **1.024** — PASS | not measured |
| imports succeed and reconcile | 0 lost rows, 0 duplicates, 0 failed, 0 reconciliation failures | 12 imports: 0 / 0 / 0 / 0 — PASS | 12 imports: 0 / 0 / 0 / 0 — PASS | not measured |
| variability: relative range of throughput and of wall time, per variant | ≤ 0.15, after at most one extension batch | first three rounds: baseline 0.88 / 4.29, candidate 0.45 / 0.73 → extension → all 12 runs: baseline **0.93 / 4.62**, candidate **0.48 / 0.76** — **NOT VERIFIED** | baseline **0.040 / 0.038**, candidate **0.065 / 0.069**; no extension needed — PASS | not measured |
| **Level result (exit status)** | | **NOT VERIFIED** (3) | **PASS** (0) | **NOT VERIFIED** — interrupted (130) in its warm-up; restarted, see below |

WAL and temporary bytes per stored row: ratio 1.000 and 0.998 (levels 1, 2); no temporary files; nothing flagged for
explanation.

**Why level 1 is NOT VERIFIED.** Ten of its twelve measured units ran at 9 630 – 11 554 rows/s. In round 3 the
baseline unit took 1 240 s instead of ≈ 220 s (1 845 rows/s) and the candidate unit that followed 359 s (6 379
rows/s), while swap was in use and the load average rose to 4 – 6 with no process of this session accounting for it
(sessions on this host cannot see each other's processes). The harness did what the contract's repeatability rule
requires: it kept every valid run, ran its one extension batch, and reported the level NOT VERIFIED. The medians are
barely moved by the two slow units (which is why the three ratio gates pass), but a level that fails the
repeatability limit is not an acceptance result, and it is not presented as one. Note also that the ten undisturbed
units alone spread by ≈ 17 % (baseline) and ≈ 18 % (candidate): on this shared laptop the 15 % limit is at the edge of
what a one-importer level can meet even when nothing else interferes. The limit was not changed.

**Next for level 1:** one repeat of the level as a new, fully recorded invocation on a host verified idle from the
owner's side — both invocations stay in the evidence. That is a decision about when the host is quiet, not an
automatic retry.

**Level 4, first start (13:00 UTC): stopped by the operator at 13:35 UTC, during the unmeasured warm-up** (SIGTERM; exit 130;
`interrupted-w4.json`: unit and cluster stopped, snapshots removed, NOT VERIFIED). Four importers and a 2 GB buffer
pool on a 7.6 GB machine run in swap: the warm-up unit alone took over 30 minutes, so the level needs 4 – 7 hours of
an otherwise idle host, and the suites of §4 were still owed. Nothing of it is a measurement.

**Repeat of level 1** — started 15:45 UTC from the same clean clone into a second evidence directory
(`~/.local/share/pe-s2/out2/`), after every suite of §4 had finished and the host was quiet (load 1.6, 6.0 GB
available). Result: **NOT VERIFIED (exit 3)**. Seven harness checks pass: 6 + 6 runs; source identity 28 / 28 and 30
snapshot checks unchanged; workload equivalent; throughput ratio **0.962**; peak RSS **0.991**; P95 batch interval
**1.010**; 12 imports, 0 lost, 0 duplicates, 0 failed, 0 reconciliation failures. Variability fails: the baseline
spread 0.136 / 0.142, inside the limit, but the candidate spread 0.882 / 3.288. Two consecutive candidate units
were slow (922 s, then 375 s), and the slowdown spanned the boundary between them: the end of one unit and the start
of the next ([performance-and-resources.md §10.3](m5-1/performance-and-resources.md)). The queued level 4 was
cancelled before it started (the chain was stopped; `stage2-chain.tsv` records level 1 only).

**Diagnosis of the slow units.** A controlled experiment
(`dev/m5/plan_stability_experiment.py`; 9 imports with planner statistics never, always, and as shipped) did not
support the first hypothesis, stale planner statistics: every import was normal speed and passed. The slow episodes
follow wall-clock windows across unit boundaries, which points to the host, not the importer. The source is
not observable from the session, so it is recorded as a **suspicion** (§10.3). No importer change is made.

Evidence: `~/.local/share/pe-s2/out/` (`import-comparison-w{1,2,4}.{json,md}`, `runs-wN/` with every unit record and
per-process origin file, `source-identity.json`, `stage2-chain.{log,tsv}`, `stage2-preflight.txt`); the reports are
copied to `$EV/m5-1c/`. Clean clone measured: `~/.local/share/pe-s2/src/PE` at `82017e2`.

| Gates | Status | Basis |
|---|---|---|
| D1–D8 (representative importer comparison) | **NOT VERIFIED** | two complete invocations of the one-importer comparison. Both passed the seven other harness checks (throughput 1.058 and 0.962, RSS 1.010 and 0.991, P95 interval 1.011 and 1.010, every import reconciled). Both failed the 15 % repeatability limit in host slowdown windows. Individual gates D1–D8 also need the contract text |
| E1–E4 (concurrency comparison) | **NOT VERIFIED** | 2 importers: all eight harness checks **PASS**. 4 importers: **NOT RUN** to a result (first start stopped in its warm-up; the level needs 4 – 7 h and swaps on this 7.6 GB machine). The group needs both levels, and individual gates E1–E4 also need the contract text |
| F1, F2 (final acceptance closure) | **BLOCKED** | needs the Stage II reports **and** the acceptance contract and builder (§3.1) |

---

## 4. Suites: backend, cross-service, frontend, browser, security

Commands are run from the repository root; each is one invocation with the test floor enforced and no test filter.
"Skipped" counts tests the guard would have refused unless allow-listed.

| ID | Suite | Command | Tests · passed · failed · skipped | Exit | Status | Evidence |
|---|---|---|---|---|---|---|
| SUITE-01 | Mobility backend | `ci/test-backend.sh mobility` | mobility: 19 · 19 · 0 · 0 | 0 | **PASS** | `$EV/reports/test-backend-mobility/`, `$EV/suites/backend-mobility.log` |
| SUITE-02 | Commerce backend (SQLite + PostGIS pass, then the whole suite on PostgreSQL as `commerce_app`) | `ci/test-backend.sh commerce` | commerce-postgres: 1018 · 1018 · 0 · 0<br>commerce: 1022 · 1022 · 0 · 0 | 0 | **PASS** | `$EV/reports/test-backend-commerce/`, `$EV/suites/backend-commerce.log` |
| SUITE-03 | Weespas backend | `ci/test-backend.sh weespas` | weespas: 1070 · 1070 · 0 · 0 | 0 | **PASS** (run with the authority fix uncommitted; the committed `e5ef998` is the same content) | `$EV/reports/test-backend-weespas/`, `$EV/suites/backend-weespas.log` |
| SUITE-04 | Weespas on PostgreSQL (privilege separation, migrations, backup credential) | `ci/test-backend.sh weespas-postgres` | weespas-postgres: 542 · 542 · 0 · 0 | 0 | **PASS** (10 min on a quiet host). An earlier attempt was stopped by the operator after ≈ 70 tests on a host that was swapping; two failures flashed in its progress line and no summary was written — **not reproduced** in this complete run, and not explained | `$EV/reports/test-backend-weespas-postgres/`, `$EV/suites/backend-weespas-postgres.log` |
| SUITE-05 | InSAR backend | `ci/test-backend.sh insar` | insar: 491 · 491 · 0 · 0 | 0 | **PASS** | `$EV/reports/test-backend-insar/`, `$EV/suites/backend-insar.log` |
| SUITE-06 | Twin backend (incl. m3qa, M3 downloader and rainfall unit steps) | `ci/test-backend.sh twin` | twin: 584 · 584 · 0 · 0 | 0 | **PASS** | `$EV/reports/test-backend-twin/`, `$EV/suites/backend-twin.log` |
| XSV-01 | Cross-service: session revocation across Weespas, Commerce, InSAR and the dedicated authority process (real processes), and concurrent start-up | `PE_ALLOW_DEV_KEYGEN=1 ci/test-cross-service.sh release` | revocation: **61 / 61 checks** in 137 s (the M2 rollout scenario is the `extended` tier: not run); concurrent start-up: 4 + 4 processes, all exit 0 | 0 | **PASS** (after fix `e5ef998`; the two runs before it: FAIL, kept) | `$EV/suites/cross-service-release-run2-after-authority-fix.log`, `$EV/cross-service/run2/` |
| FE-01 | Weespas frontend: typecheck, lint ratchet, unit tests, production build + image CSP | `ci/test-frontend.sh weespas-frontend` | weespas-frontend-unit: 1593 · 1593 · 0 · 0 | 0 | **PASS** (after the `cross-spawn` upgrade, `b95ba1d`; also PASS just before it at `c79d6bb`). **Run 1 of this session FAILED: 30 of 1 593** — 5-second test timeouts while the machine was still swapping after the stopped level-4 run (load 13 – 15); kept as `frontend-weespas.run1-FAIL-30-under-load-13.log`. The suite is timing-sensitive on a loaded host | `$EV/reports/test-frontend-weespas-frontend/`, `$EV/suites/frontend-weespas.after-cross-spawn-upgrade.log` |
| FE-02 | InSAR frontend: unit tests, build | `ci/test-frontend.sh insar-frontend` | insar-frontend-unit: 49 · 49 · 0 · 0 | 0 | **PASS** | `$EV/reports/test-frontend-insar-frontend/`, `$EV/suites/frontend-insar.log` |
| E2E-01 | Twin identity-review workbench in a browser | `ci/test-twin-e2e.sh` | twin-e2e: 14 · 14 · 0 · 0 | 0 | **PASS** — 14 tests, 14 passed first time, 0 allow-listed skips, 0 refused (Playwright gate); Chrome for Testing 156.0.8078.4 | `$EV/reports/test-twin-e2e/`, `$EV/suites/twin-e2e.log` |
| E2E-02 | Weespas + Commerce + InSAR browser journeys (desktop) | `ci/test-e2e.sh pr` | e2e-pr: 47 · 47 · 0 · 0 | 0 | **PASS** — 47 tests, 47 passed first time, 0 allow-listed skips, 0 refused; the log scan found 0 of 39 issued sign-in codes in the API log. The `release` tier (desktop + mobile, floor 94) was **NOT RUN** | `$EV/reports/test-e2e-pr/`, `$EV/suites/e2e-pr.log` |
| SEC-01 | Security: secrets, dependency advisories, static analysis and suppression audit, configuration, workflows | `ci/security.sh` | run at `160e4ba`: 24 steps — secrets (history, working tree), gate self-tests (55), bandit ratchet, suppression audit, ruff, 9 configuration checks, workflow lint and gate parity, script syntax: all pass; **`deps-vulnerabilities` FAIL: 83 advisories, 82 in the baseline, 1 new and blocking** (`cross-spawn` 7.0.6, GHSA-ghv9-86vm-4v8m, CRITICAL). After the upgrade (`b95ba1d`), `ci/security.sh deps`: 82 advisories, 82 in the baseline, **0 new** — pass | 1, then 0 for the failed check | **PASS** after the fix — as two runs: every other check at `160e4ba`, the dependency check at `b95ba1d`. A single complete run at the final commit was **NOT RUN** (the host was measuring Stage II). The two attempts before these could not start (tool download reset by the network; made resumable in `160e4ba`) | `$EV/suites/security.run3-FAIL-new-advisory-cross-spawn.log`, `$EV/reports/security.run3-…/`, `$EV/suites/security-deps.after-upgrade.log` |

**Checkpoint verification at `8c7058f` (2026-12-01/02; the M5.1 sequencing reconciliation and the §2.1 results).**
`8c7058f` changes documentation only. Its code equals `160e4ba` (+ `dev/m5/plan_stability_experiment.py`, a
measurement tool). Run there on a clean tree (`$EV/final-8c7058f/run.log`):

| Suite | Command | Tests · passed · failed · skipped | Exit | Status | Evidence |
|---|---|---|---|---|---|
| Twin backend: importer, migrations, identity, the dwelling privacy controls (access matrix, database gate, pinned OD-12 gap); with m3qa, the M3 downloader and rainfall unit steps | `ci/test-backend.sh twin` | twin: 584 · 584 · 0 · 0; all unit steps pass; floor 571 | 0 | **PASS** | `$EV/final-8c7058f/report-twin/`; the access and privilege matrices and the gate latency as JSON in `$EV/final-8c7058f/` |
| Secrets: history and working tree (incl. the new standard document) | `ci/security.sh secrets` | 2 steps · 2 passed | 0 | **PASS** | `$EV/final-8c7058f/report-security-secrets/` |

The other suites of this section were not re-run for this documentation-only checkpoint. Their results above stand
for the commits named in their rows.

**Local JWT prerequisite (XSV-KEY).** `dev/keys/insar_jwt_private.pem` and `insar_jwt_public.pem` were absent at the
start. A development-only pair was created through the documented opt-in (`PE_ALLOW_DEV_KEYGEN=1`, `ci/lib.sh
pe_dev_keys`): RSA 2048, private key mode 600; `openssl rsa -check` reports the key consistent, and the public key
derived from the private key equals the public file; both are ignored by Git (`dev/keys/.gitignore:7`) and
`git status` shows neither. No key was printed, copied or committed, and no production key exists on the machine.
**PASS.** The trust model is unchanged: Weespas signs, the services verify with the public key and ask the Weespas
session authority about every signed-in request.

**Defect found by the cross-service check (XSV-01) and fixed.** The dedicated session-authority process
(`PE.weespas.authority_app`) could not start: a route function named `health` shadowed the imported `core.health`
module (`AttributeError` in the startup hook; `/health/ready` unusable). Runs before the fix: FAIL (kept:
`$EV/prior-session/final-test-cross-service-sh-release.log`, `$EV/suites/cross-service-release-run1.log`). Fixed in
`e5ef998` with a test that starts the app; the row above is the run after the fix.

---

## 5. Rainfall — TAMSAT 3.1 and NASA GPM IMERG V07B (ADR-0013)

Four kinds of evidence are kept apart: **S** synthetic fixtures (unit tests) · **M** real provider metadata ·
**R** real acquired provider data · **T** real data ingested into a twin database. A row is R or T only when it says so.
Tool: `dev/rainfall` 1.2.0 at commit `82017e2`; system Python 3.10.12, GDAL 3.4.1.

| ID | Requirement | Target | How | Result | Kind | Status | Evidence |
|---|---|---|---|---|---|---|---|
| RAIN-01 | Unit suite of both providers (policy, login flow, resume, size limit, checksum, reader, crop, validation, bundle, reproducibility) | all pass; the only skip is the opt-in real-file test | `cd dev && /usr/bin/python3 -m unittest discover -s rainfall/tests -t .` (also step `rainfall-unittest` of the twin suite) | 45 tests: 44 passed, 1 skipped (`test_real_tamsat_file`, run separately in RAIN-04), 0 failed | S | **PASS** | twin suite log, step `rainfall-unittest` |
| RAIN-02 | Archive discovery and download limits | every file of both archives measured | survey of 2026-11-30 | 526 TAMSAT files (largest 6 401 934 B → limit 8 MiB); 333 IMERG granules (largest 19 573 535 B → limit 24 MiB). The survey file is not on the machine; the figures are constants in `providers.py`. A CMR record retrieved on 2026-12-01 gives 17 953 168 B for 2020-01 and publishes **no checksum** | M | **NOT VERIFIED** (HISTORICAL survey; one record re-read) | `~/.local/share/pe-rainfall-a41c504f/source/imerg_v07b_monthly/_metadata/` |
| RAIN-03 | TAMSAT real acquisition: every file at exactly its published size, within the limit, SHA-256 recorded | 12/12 for 2020; 0 failures | `python3 -m rainfall acquire --provider tamsat --start 2020-01 --end 2020-12` | two independent acquisitions (A and B), each 12/12, first attempt, 58 198 346 bytes, 0 failures; the two sets are SHA-256-identical; B's run 1 378.9 s, peak RSS 76 MB (≈ 41 KiB/s — the provider link, not the tool) | R | **PASS** | both data roots' `manifest.json`; `~/.local/share/pe-rainfall-a41c504f/acquire-tamsat-2020.log` |
| RAIN-04 | Reader: the crop equals the provider's file cell for cell; the file declares the product version | every cell equal (4 decimals); NoData mapped; `title` contains "Version 3.1" | `PE_RAINFALL_REAL_TAMSAT=<…>/rfe2020_01.v3.1.nc /usr/bin/python3 -m unittest rainfall.tests.test_rainfall.Grid.test_real_tamsat_file` | 1 test, OK; all 12 files declare `TAMSAT Rainfall Estimate (RFE) - Version 3.1` | R | **PASS** | `$EV/rainfall/real-file-reader-test-1.2.0.log`, `real-tamsat-2020-reprocess-1.2.0.json` |
| RAIN-05 | Validation of the real crops | 7/7 checks PASS, 12/12 months | `python3 -m rainfall validate --provider tamsat --start 2020-01 --end 2020-12` | PASS 7/7: months complete 12/12; source integrity 0 mismatched; crop integrity 0; 1 grid; values finite and in range; NoData within limit; unit `mm` | R | **PASS** | `~/.local/share/pe-rainfall-continuation-92c4be6/reports/…/validation-2020-01_2020-12.json` (and A's and B's reports) |
| RAIN-06 | Plausible values | every valid value in [0, 3000] mm per month — **PROPOSED** ceiling | part of RAIN-05 | measured 0.0 – 792.3 mm | R | **MEASURED — TARGET AWAITING OWNER APPROVAL** (passes the proposal) | same |
| RAIN-07 | NoData inside the corrected M3 extents | TAMSAT ≤ 2 % per month, IMERG 0 % — **PROPOSED** | part of RAIN-05 | TAMSAT worst 0.0652 % (2020-12): 1 of 1 534 cells, on the Mombasa coast. IMERG: not measured | R (TAMSAT) | **MEASURED — TARGET AWAITING OWNER APPROVAL** (TAMSAT passes the proposal); IMERG **BLOCKED** | same |
| RAIN-08 | Reproducibility of processed outputs | the same provider files give byte-identical crops and the same bundle | process the 12 files in independent data roots; bundle twice | 12/12 crops byte-identical across four roots (A, A-repro, B, continuation) and three tool versions; since 1.1.0 the bundle carries no clock value — same content, same bundle | R | **PASS** | `$EV/rainfall/real-tamsat-2020-reprocess-1.2.0.json`; `~/.local/share/pe-rainfall-a41c504f/evidence/reproducibility-real-tamsat.json` |
| RAIN-09 | Twin ingestion of a real bundle | ingested as `twin_worker`; 5 verification counts 0 as `twin_api`; a repeat registers nothing | `dev/rainfall/twin_ingest_check.py <bundle> --data-root <root>` on a **disposable** database provisioned and migrated as a deployment (schema 12) | 24 files re-hashed; 1 generation, 12 raster assets (`rain.tamsat_v3_1`, `mm`, 2020-01 … 2020-12), 24 processing inputs; 5/5 counts 0; repeat: `already ingested`; 0.17 s | T (disposable database) | **PASS** — no operational twin database exists; nothing was ingested into one | `$EV/rainfall/twin-ingest-real-tamsat-2020-tool-1.2.0.json` |
| RAIN-10 | Processing throughput and memory | no approved target | `/usr/bin/time -v python3 -m rainfall process / validate / bundle` on the 12 real files (58.2 MB in, 12 crops, 342 925 B out) | process 2.61 s, 105 MB peak RSS (cold) / 1.19 s, 106 MB (warm); validate 1.21 s / 0.64 s, 81 MB; bundle 1.25 s / 0.62 s, 81 MB. Proposed target for discussion: process ≤ 1 s per file and ≤ 256 MB — the crop reads one window, so cost should not grow with the provider's grid | R | **MEASURED — TARGET AWAITING OWNER APPROVAL** | `~/.local/share/pe-rainfall-a41c504f/evidence/*.log`; `$EV/rainfall/*-tool-1.2.0.log` |
| RAIN-11 | Interrupted download: resume to the published size; a changed file is not spliced | resumed file = published size; resume conditional on the server's validator | kill the acquisition mid-file, run it again | 2021-01: killed at 786 432 B, resumed, 4 804 802 B = published, 121 s (tool 1.1.0, unconditional). 2021-02: killed at 524 288 B with `Last-Modified` recorded, resumed with `If-Range`, 4 853 724 B = published, `resume_validated: true`, 173 s. Replaced-file case: unit test (S) | R (resume) · S (replaced file) | **PASS** | `$EV/rainfall/real-interrupt-*.log`; manifest of the continuation root |
| RAIN-12 | IMERG V07B real acquisition, read, validation, ingestion | as RAIN-03 … RAIN-09 for IMERG | `python3 -m rainfall acquire --provider imerg …` | exit status 3: "NASA Earthdata Login credentials are required … nothing was sent to the login host". No real granule has been downloaded or read. Everything known about IMERG data handling is S | — | **BLOCKED** — a NASA Earthdata Login account with the GES DISC application approved | `$EV/rainfall/imerg-acquire-blocked.log` |

CHIRPS is not a provider of this register and no CHIRPS access problem blocks anything: it remains only as the record of
the accepted M3 generation. TAMSAT and IMERG are separate layers with their own source, unit and resolution; nothing
merges or substitutes them (unit tests and the twin ingester's checks).

---

## 6. Privacy and access control (cross-cutting; policy: [`docs/privacy/`](../privacy/README.md))

In scope of the **current milestone** (twin M5.2 Workstream 1): dwelling-level records. Requirement IDs are those of the
[traceability record](../privacy/privacy-traceability.md); the matrix is [access-matrix.md §1](../privacy/access-matrix.md).
All dwelling records in these tests are **synthetic**; no real dwelling record exists or can be created.

| ID | Requirement (measurable outcome) | Target | How | Result | Status | Evidence |
|---|---|---|---|---|---|---|
| PRIV-01 | Every actor × operation on a dwelling record has an explicit outcome (PRIV-DWL-01) | 100 % of cells allow or deny, each asserted | `twin/tests/test_dwelling_access_matrix.py::test_every_actor_and_operation_on_a_dwelling_record_has_an_explicit_outcome` (API in the production explicit-grant mode) | 13 actors, 100 asserted cells, every one an explicit allow or deny (measured matrix kept as JSON) | **PASS** | `$EV/privacy/dwelling-access-matrix.json`; twin suite report |
| PRIV-02 | Zero unauthorised reads or writes through the API | 0 | same test: unauthenticated; user; agent; professional; property owner; shop owner; staff and administrator without a grant | 0 succeeded: 401 unauthenticated; 404 (as a missing record) for every signed-in actor without a grant, with or without a stated reason; not listed in spatial search; no create / change / delete / export operation exists | **PASS** | same |
| PRIV-03 | A granted read is audited; a revoked grant or session is denied | 1 audit row per read; 0 reads after revocation | same test | each of 5 routes: 400 without a reason, 200 with one and exactly one `restricted_access_audit` row (subject, role, action, reason, request id — no token or credential); after the grant is withdrawn: 404; after the session is revoked at the authority: 401 | **PASS** | same |
| PRIV-04 | A real dwelling record cannot be admitted, at the database (PRIV-DWL-02) | 0 real dwelling rows creatable by any runtime credential | `test_database_privilege_boundary.py::test_the_database_refuses_a_real_dwelling_record_whatever_the_application_passes` and `::test_a_real_dwelling_record_is_refused_until_the_owner_decides` | refused for `twin_worker` by direct `INSERT`, `INSERT … SELECT`, multi-row and `COPY`, for every real origin; `twin_api` / `twin_reviewer` cannot insert at all; origin and kind cannot be changed afterwards; no runtime credential can disable, drop or replace the trigger or switch roles; a database with the trigger disabled is reported not ready by every runtime credential | **PASS** | twin suite report |
| PRIV-05 | Dwelling rows are protected against direct database reads (PRIV-DWL-03; **OD-12**) | `twin_api` reads 0 dwelling rows on all 11 paths | pinned gap test `…::test_KNOWN_GAP_…`; prototype test `…::test_PROTOTYPE_row_security_…` (test database only) | **not met by the shipped schema**: `twin_api` (and `twin_reviewer`, `twin_worker`) read dwelling rows on all 11 paths. The prototype (row-level security with `FORCE`) closes all 11 on a test database | **FAIL** against the policy target (known, pinned) → implementation **BLOCKED** on owner decision OD-12 | twin suite report; `$EV/privacy/twin-privilege-matrix.json` |
| PRIV-06 | Service identities hold least privilege on dwelling tables | no write of any kind by `twin_api` / `twin_reviewer`; no export to a program | access-matrix test (database part); `test_database_privilege_boundary.py` (role matrix) | create / change / delete / registration change / audit rewrite / `COPY … TO PROGRAM`: all refused for both; `twin_reviewer` inserts only requests and audit rows; no runtime role is a superuser, owner, or member of another role | **PASS** | same |
| PRIV-07 | Dwelling records carry nothing about a person (PRIV-DWL-04) | personal attributes refused | `test_property_hierarchy.py::test_no_legal_ownership_tenure_or_personal_data_is_stored` | owner, tenant, occupant, phone, email, national-id and similar attributes refused; structural attributes only | **PASS** | twin suite report |
| PRIV-PERF-01 | Latency of the dwelling gate (authorisation overhead) | none approved — a baseline | `…::test_the_latency_of_the_dwelling_gate_is_measured`, 300 sequential requests per case after 10 warm-ups, in-process client, throwaway cluster | p50 / p95 / p99 in ms — public building read 31.3 / 40.1 / 56.4; dwelling denied 34.4 / 60.9 / 96.5; reviewer without a reason 30.5 / 41.4 / 61.2; granted reviewer with audit 47.7 / 68.3 / 114.4 (≈ +16 ms at p50: the audit insert on a second connection); 0 errors; 20 – 31 sequential requests/s. Database gate on the allowed write path (register a simulated dwelling, 150 each): p50 24.6 ms with the trigger, 23.9 ms without (+0.7 ms; within the run's noise). Load average during the run 7 – 9 on 8 CPUs (the full suite was running): indicative only | **MEASURED — TARGET AWAITING OWNER APPROVAL** (no limit is proposed from one noisy DEV run) | `$EV/privacy/dwelling-gate-latency.json` |
| PRIV-08 | Shop financial isolation; cross-owner denial (PRIV-SHOP-01, -02) | 0 cross-party / cross-owner reads | Commerce suite (`test_settlement.py::test_non_party_cannot_view_order`, `test_receipts.py::test_non_party_cannot_view_receipt`, `test_weesstock_endpoint.py::…never_sees_another_sellers_numbers`, …) | Commerce suite: 1 022 + 1 018 tests, all pass, incl. the cited isolation tests | **PASS** (application level; database-level isolation between shops is not implemented — PRIV-SHOP-06) | `$EV/reports/test-backend-commerce/` |
| PRIV-09 | Human roles are not database identities; services are isolated from each other's databases (PRIV-STAFF-05, PRIV-ENF-01) | per-service roles; no cross-database read | `weespas/tests/postgres/`, `commerce/tests/test_privilege_separation_postgres.py`, `twin/tests/test_provisioning.py`, `test_privileges.py` | twin: pass (584-test suite; security acceptance 192 cells, 0 mismatches). Commerce: pass (`commerce-postgres` runs the whole suite as `commerce_app`: 1 018). Weespas: pass (`weespas-postgres`: 542 / 542) | **PASS** | suite reports |

Not in the current milestone and **not implemented** (recorded gaps of the Weespas and Commerce work areas, with the
owner decisions they need — OD-22 … OD-25): general audit record and exceptional-access process; staff job scopes;
enforcement of `is_public_profile`; data export; retention jobs; financial delegates. Nothing is deleted
automatically; the 24-month figure is an inactivity review, not a deletion deadline
([retention-schedule.md](../privacy/retention-schedule.md): RECOMMENDED, NOT APPROVED).

---

## 7. Deferred, planned, and proposed-versus-approved

### §Deferred — to the real-world evaluation phase (not cancelled, not waived)

| Item | Why deferred | Needs |
|---|---|---|
| M4 real-world matching accuracy (precision, recall, by county and setting) | needs independently labelled reference data; the M4 pipeline itself is implemented and was executed on real data | reference sample (D-3, OD-8), approved targets (D-2) |
| M5 matching quality and automatic-match thresholds | same | D-2, D-3, OD-4 |
| Service-performance targets on a reference server (SRV-REF) | every figure here is DEV class | D-11, OD-7 |
| Accuracy of the rainfall estimates against gauges | not an engineering-phase criterion | evaluation phase |

M3 remains **accepted with limitations**: the technical foundation is accepted; external distribution is not cleared
(legal review of dataset licences, D-4). That is a distribution boundary, not a development blocker.

### §ADC — adaptive data contribution (ADR-0014)

ADC-01 … ADC-12 are **PLANNED**: no upload, purpose catalogue, quarantine or adaptation path exists. The provenance and
generation model and the validate-then-register pattern exist in the twin (exercised by RAIN-05, RAIN-09). The
milestone mapping is owner decision OD-21.

### Thresholds: proposed versus owner-approved

| Threshold | Value | Source | Approved? |
|---|---|---|---|
| Stage II: median throughput ≥ 90 %, peak RSS ≤ 110 %, P95 batch interval ≤ 110 % of the baseline; relative range ≤ 15 % | constants of `compare_import.py` | the M5.1c contract (unavailable; the harness cites its §5.6) | part of the M5.1c contract; D-11 (budget as a standing target) is **open** |
| Full-scale import: ≥ 60 GB disk, ≥ 4.5 GB memory | runbook §3 | engineering extrapolation from the 120k sample | runbook rule; not a measured requirement of this run |
| TAMSAT monthly ceiling 3 000 mm; IMERG 10 mm/hr | `providers.py` | engineering proposal | **no** |
| NoData inside the extents: TAMSAT ≤ 2 %, IMERG 0 % | `pipeline.py` | engineering proposal | **no** |
| Rainfall processing ≤ 1 s per file, ≤ 256 MB | this register | proposal from RAIN-10 | **no** |
| Dwelling-gate latency | none | PRIV-PERF-01 is a baseline | **no target proposed** |
| Retention periods; 24-month inactivity review | [retention-schedule.md](../privacy/retention-schedule.md) | recommendation | **no** (OD-24) |

## 8. Open items that block acceptance

| Item | Status | What unblocks it |
|---|---|---|
| M5.1 full-scale population | **PASS** — executed and verified 2026-12-02 (§2.3) | the owner's acceptance |
| M5.1c F1 / F2 and every individual lettered gate | BLOCKED | the original acceptance contract (or a re-issued one) |
| M5.1c Stage II | level 1 NOT VERIFIED twice (repeatability, host windows); level 2 PASS; level 4 NOT RUN | level 4 (4 – 7 h, from the owner's terminal); a level-1 result on a host without slowdown windows; the contract for the lettered gates |
| OD-12 database read restriction for dwellings | FAIL against the policy target; implementation BLOCKED | owner approval of an option and its sub-decisions; then D-6 (DPIA) before any real dwelling record |
| IMERG real data | BLOCKED | NASA Earthdata Login account |
| Browser suites | PASS: twin workbench 14 / 14, journeys (desktop) 47 / 47. The `release` tier (mobile) NOT RUN | — (run `ci/test-e2e.sh release` when the host is free) |
| Proposed thresholds above | awaiting approval | owner |

---

## 9. Verification of 2026-12-02 — one environment, document sharing, WS2 in CI, M5.1 closure

Owner directive "Long-term stable environments, D-12 privacy policy alignment and CI operational verification".
**Source state of every result below:** base commit `1a7ef10e0247a657a5ed3412d709ef3cddf77d70` (`main`) plus the
uncommitted working tree (nothing staged, nothing committed); its file list and SHA-256 fingerprint are in
`~/.local/share/pe-evidence/final-2026-12-02/source-fingerprint.txt`. Environment: WSL2 Ubuntu 22.04, PostgreSQL
14.24 + PostGIS 3.2, Redis 6.0.16; Python **3.12.16** for Weespas, Commerce and the twin. Evidence root (`$F`):
`~/.local/share/pe-evidence/final-2026-12-02/` — one console file per command and `reports/<job>/` (JUnit, step
table, logs). Earlier runs of the day that failed and were corrected are kept beside the final ones
(`*.first-run*`). Environment-alignment evidence: `~/.local/share/pe-evidence/env-alignment-2026-12-02/`.

### 9.1 Environment (ENV)

| ID | Requirement | Verification | Result | Evidence |
|---|---|---|---|---|
| ENV-01 | Weespas, Commerce and the twin run on one exact, supported Python | `ci/python-version` = 3.12.16; `ci/lib.sh pe_base_python` refuses another patch release; each virtualenv's own interpreter queried; the WS2 check records the interpreter of each service process | **PASS** — 3.12.16 ×3 (before: 3.12.16 / 3.10.12 / 3.10.12; 3.10 is end-of-life since 2026-10-01) | `env-alignment…/python-versions-BEFORE.txt`, `…-AFTER.txt`, `python-versions.html` (official lifecycle page as fetched); `$F/reports/test-cross-service-release/ws2-identity-e2e/ws2-identity-e2e.json` → `interpreters` |
| ENV-02 | Every package shared by two or three of them resolves to one version | `python3 ci/scripts/check_shared_pins.py 3.12.16 weespas commerce twin` (run by `pe_setup_venv` before every suite) | **PASS** — 35 shared packages, one version each (before: FAIL, 18 packages at two versions) | `env-alignment…/shared-pins-BEFORE.json`, `shared-pins-AFTER.json` |
| ENV-03 | The installed environment is exactly the lock, and complete | `ci/scripts/check_python_lock.py` per virtualenv | **PASS** — weespas 80 / 80, commerce 35 / 35, twin 31 / 31 installed = pinned. **Confirmed defect fixed:** an environment whose install had failed passed this check empty | `$F/reports/*/lock-*.log`; `ci/tests/test_python_lock_check.py` |
| ENV-04 | Reproducible installation with the existing mechanism | locks regenerated with `ci/lock-python.sh <svc> --seed …`; virtualenvs built by `pe_setup_venv` | **PASS** for the three services. The InSAR fixture environment (3.10, lock unchanged) could not be downloaded again (a 21 MB wheel timed out repeatedly): the checkout's existing lock-verified environment was copied and re-checked against the lock (89 / 89) | `env-alignment…/lock-*.log`, `venv-*.log`; `$F/ci-twin.first-attempt-insar-env-download-failed.console` |
| ENV-05 | Why 3.12 and not a later release | wheel availability of all 83 pins for 3.12 / 3.13 / 3.14 queried from PyPI; the pinned database layer tried on a real 3.13.18 | 3.12: every pin installable. 3.13 / 3.14: `psycopg2-binary 2.9.9`, `uvloop 0.19.0`, `httptools 0.6.1` have no wheel; `SQLAlchemy 2.0.23` does not import on 3.13 | `env-alignment…/wheel-availability-by-python.json`, `python313-pinned-db-layer.txt` |
| ENV-06 | InSAR, mobility, tools | — | **NOT DONE** — still Python 3.10 (end-of-life) with the old web stack (mobility: 32 accepted advisories). Outside the three named services; recorded as open | `ci/README.md` |

### 9.2 Suites on the new environment

| Suite | Command | Tests | Passed | Failed | Skipped | Exit | Evidence |
|---|---|---:|---:|---:|---:|---:|---|
| Weespas (SQLite + Redis) | `ci/test-backend.sh weespas` | 1434 | 1434 | 0 | 0 | 0 | `$F/ci-weespas.console`, `reports/test-backend-weespas/` |
| Weespas on PostgreSQL 14 | `ci/test-backend.sh weespas-postgres` | 542 | 542 | 0 | 0 | 0 | `$F/ci-weespas-postgres.console` (first run: 3 failed — §9.5 D-3) |
| Commerce (SQLite + Redis) | `ci/test-backend.sh commerce` | 1121 | 1121 | 0 | 0 | 0 | `$F/ci-commerce.console` (first run: 1 failed — §9.5 D-4) |
| Commerce on PostgreSQL + PostGIS | same command, pass 2 | 1118 | 1118 | 0 | 0 | 0 | same |
| Twin (PostgreSQL + PostGIS), with `m3qa`, the M3 downloader and rainfall unit tests | `ci/test-backend.sh twin` | 602 | 602 | 0 | 0 | 0 | `$F/ci-twin.console` (first run: 596 of 602, 6 failed — §9.5 D-5, D-6) |
| InSAR (Python 3.10, unchanged environment) | `ci/test-backend.sh insar` | 508 | 508 | 0 | 0 | 0 | `$F/ci-insar.console` |
| **Cross-service, release tier** | `ci/test-cross-service.sh release` | revocation 61 checks · start-up 1 trial · WS2 identity 92 checks | 61 · pass · 92 | 0 | 0 | **0** | `$F/ci-cross-service-release.console`, `reports/test-cross-service-release/` (run twice: before and after the last change to the script; both exit 0) |
| CI self-tests | `python3 -m unittest discover -s ci/tests` | 63 | 63 | 0 | 0 | 0 | `reports/security-secrets-sast-config-workflows/gate-selftest.log` |

Floors (`ci/baselines/test-floors.json`) raised to these counts (weespas 1434, weespas-postgres 542, commerce 1121,
commerce-postgres 1118, twin 602, insar 508). Frontend unit suites and the browser tiers were
**NOT RUN** on this day: no frontend file changed.

### 9.3 WS2 in CI (CI)

| ID | Requirement | Result | Evidence |
|---|---|---|---|
| CI-01 | The release-tier command executes and exits 0 | **PASS** — 7 steps, all pass | `reports/test-cross-service-release/steps.tsv` |
| CI-02 | The WS2 check executes every check, none skipped | **PASS** — 92 made, 92 passed, 0 failed, 0 skipped; the script fails below 92 | `…/ws2-identity-e2e/ws2-identity-e2e.json` |
| CI-03 | What it exercises is real | real Weespas, Commerce and twin API processes, the twin worker's `link-references`, Redis, PostgreSQL + PostGIS; the twin API asks the real Weespas authority. Classification of the 92 checks and what is *not* HTTP: [13 §9.1](13-m5-2-ws2-application-integration.md) | same; service logs beside the JSON |
| CI-04 | No Twin HTTP client is claimed for Weespas | the design is export → link → apply and local lookup; the "twin API down" checks pass | 13 §9.1 |

### 9.4 Privacy (PRIV) — owner-chosen document visibility, and the boundaries around it

| ID | Requirement | Verification | Result |
|---|---|---|---|
| PRIV-08 | The owner chooses public / private / interested users only per uploaded document; nothing is stored or changed without the choice confirmed after the consequences are shown | `weespas/tests/test_property_documents_upload.py` (41 cases); WS2 check, documents section | **PASS** |
| PRIV-09 | The choice is enforced on the list and on the download for every kind of caller; refusals do not confirm existence; no administrator bypass | `test_property_documents_access.py` (101 cases: visibility × caller × listing state); WS2 check (anonymous, user, interested user, other agent, staff, owner — over HTTP) | **PASS** |
| PRIV-10 | Availability counts public and interested-users-only time, not private time, and only while users can retrieve the document; four of six months | `test_property_documents_availability.py` (36 cases, the owner's five examples included) | **PASS** |
| PRIV-11 | A floor plan never available in its six months is deleted after six months and in no other case; reminders through the inbox; no choice changed | `test_property_documents_sweep.py` (31 cases) | **PASS** |
| PRIV-12 | Database privileges for the new tables follow the Weespas role model; fresh install, upgrade and legacy adoption reach the new schema | `ci/test-backend.sh weespas-postgres` | **PASS** (after D-3) |
| PRIV-13 | Session authority: missing, malformed, foreign-key, expired, wrong-scope, wrong-audience, wrong-issuer credentials and a signed-out session are refused by the twin API; a committed revocation is refused by Weespas, Commerce and InSAR at once | WS2 check (twin API section); `downstream_revocation_e2e.py` | **PASS** — 19 and 61 checks |
| PRIV-14 | Dwelling-level records of the twin: API restriction and audit; real dwelling records refused by the database | twin suite (`test_dwelling_access_matrix.py`, `test_database_privilege_boundary.py`) | **PASS** (unchanged controls; 602 / 602) |
| PRIV-05 (unchanged) | Database-level read restriction for dwelling rows — **OD-12** | pinned gap test | **FAIL against the policy target, unchanged** — OD-12 is open; its remaining decision is restated in the owner register (update of 2026-12-02). D-12 is a different entry and is established |
| — | Frontend screens for the choice and its confirmation; backup of the private document directory; database-level append-only guard on the history table | — | **NOT BUILT** |

### 9.5 Defects confirmed and corrected on 2026-12-02

| # | Defect (how it was confirmed) | Correction | Regression evidence |
|---|---|---|---|
| D-1 | The M5.1 acceptance harness failed with `KeyError('reconciliation')` when attached to an already complete import (`full-scale-verify-20261202T065034Z/run.out`) | `dev/m5/import_benchmark.py`: read-only reconciliation at that step | rehearsal on a synthetic run, then the full-scale run (§2.3) |
| D-2 | CI: a failed `pip install` left an empty virtualenv that was stamped and passed the lock check (`$F/reports/security-sast-config/lock-tools.log`) | `ci/lib.sh`, `ci/scripts/check_python_lock.py` | `ci/tests/test_python_lock_check.py` |
| D-3 | Weespas: upgrading a previous-release database failed — the legacy-adoption contract did not list the tables of the two newest migrations, one of them from the committed WS2 work (3 failures in `weespas-postgres`, first run) | `weespas/scripts/legacy_adoption.py` | `weespas-postgres` 542 / 542 |
| D-4 | Commerce: one test shared a SQLite connection between 12 threads; Python 3.12 refuses that (1 failure, deterministic) — a test-harness defect, not a product defect | the fixture makes requests take turns on the connection; the test now also runs on PostgreSQL | `commerce` 1121 / 1121, `commerce-postgres` 1118 / 1118 |
| D-5 | Twin migration `0013` (committed WS2 work) marked three identifier namespaces licence-verified and owner-authorised without a review or a decision (`test_ingest_m3.py`, first run) | forward migration `0014_native_reference_source_status.sql` | twin suite |
| D-6 | Twin WS2 tests, never run before: a wrong table name in a helper, one wrong expected message, one hardcoded data-source count | tests corrected (no assertion weakened) | twin suite |
| D-7 | Route-coverage tests of Weespas and Commerce walked `app.routes`, which on FastAPI 0.162 no longer lists included routers — "no unprotected route" would have held on an almost empty list (Commerce: 3 routes seen instead of 70) | `tests/route_inventory.py` in both services | both suites |
| D-8 | `sast-bandit` ratchet: SQL assembled with an f-string in the InSAR reference export (WS2) | literal statements and a bound parameter | `sast-bandit` pass; InSAR reference tests 17 / 17 |

### 9.6 Open after this day

| Item | Status | Needs |
|---|---|---|
| `deps-vulnerabilities` | **FAIL** — three advisories without an approval (not in the baseline; they block at scan time): `python-jose` 3.5.0 (CRITICAL, no fixed release), `react-router` 6.30.3 (HIGH), `ws` 8.21.0 (HIGH) | the owner's triage; replacing `python-jose` by PyJWT in Weespas; a frontend dependency update |
| Secrets scan, static analysis, configuration, workflow lint | **PASS** — `ci/security.sh secrets sast config workflows`, exit 0 (gitleaks over the whole history and the working tree: 0 findings; bandit 0 pairs worse; nosec audit; ruff; 9 configuration checks; actionlint). First run: one finding, a hardcoded test password in the new cross-service script — now generated per run | — |
| Hosted CI | **NOT VERIFIED** — nothing was pushed; the setup action now requests Python 3.12.16 | a hosted run after the owner's commit |
| InSAR, mobility, tools on Python 3.10 | open (ENV-06) | scheduling |
| Move to Python 3.14 | planned follow-up | upgrade of SQLAlchemy, psycopg2-binary, uvloop, httptools first |
| Document sharing: frontend, backup of the private directory, details OD-26 a – g | open | owner |
| OD-12 | open, restated | owner |

## 10. M6 — 3D digital twin baseline (opened 2026-12-03; implementation candidate, Stage 1)

Record: [14-m6-3d-twin-baseline.md](14-m6-3d-twin-baseline.md). Stage 1 ends with an implementation candidate for
the owner's comparison; the rows marked Stage 2 are closed only by the full three-county build and its campaign.
No row here is an owner acceptance.

| ID | Requirement | Target | Command / procedure | Result | Status | Evidence |
|---|---|---|---|---|---|---|
| M6-TER-01 | Terrain output intact and traceable to the M3 GLO-30 inputs | every input, tile and grid equals its recorded hash; county extents covered | `python -m PE.twin.tiles3d terrain-verify <terrain> --inputs <glo30>` | 11 / 11 inputs, 440 / 440 tiles, 3 grids, 0 findings | **PASS** | 14 §5 V1 |
| M6-BLD-01 | Tile builder on the real inventory, bounded pilot, all three counties | exit 0; every selected candidate drawn or reported | 14 §4 | 292,276 / 292,276 drawn, 182 tiles | **PASS** (pilot) | 14 §5 V2 |
| M6-VAL-01 | Deep validation and reconciliation with the M4 run | 0 findings | `… validate <out> --deep --inventory <run>` | 0 findings on the pilot | **PASS** (pilot) | 14 §5 V3 |
| M6-VAL-02 | OGC 3D Tiles 1.1 / glTF 2.0, independent validator | 0 errors | CesiumGS `3d-tiles-validator` 0.6.1 | 0 errors, 0 warnings on the pilot | **PASS** (pilot) | 14 §5 V5 |
| M6-GEO-01 | No triangle winding against its normal (the 2026-12-03 finding) | 0, on every tile | validator `--deep`; regression tests | 0 on the pilot; mechanism reproduced and closed in tests; the original 24 triangles cannot be re-examined (files gone) | **PASS** (new output) / **NOT VERIFIED** (cause on the original files) | 14 §3 |
| M6-DUR-01 | Interrupted builds resume to the clean result; a journal line is never trusted without its file | byte-identical manifest after resume | `twin/tests/test_tiles3d.py` (resume and interruption) | all cases pass | **PASS** | 14 §5.1 |
| M6-ID-01 | Candidate and permanent identity never confused; nothing minted | builder, validator, API and client rules | tests listed in 14 §2 | pass | **PASS** (test identities) | 14 §5.1 |
| M6-ID-02 | Real buildings selectable by `wsp_id` | admitted identities in the tiles | — | no real building has a `wsp_id` | **BLOCKED** — owner decisions D-1, D-2 | 14 §10 |
| M6-API-01 | 3D content only to authenticated sessions; only manifest-listed files; production refuses uncleared content | — | `twin/tests/test_twin_api_3d.py` | pass | **PASS** | 14 §5.1 |
| M6-FE-01 | 3D view integrated in the existing client; 2D preserved | unit, build and browser suites | `ci/test-frontend.sh insar-frontend`, `ci/test-twin-e2e.sh` | 14 §5.1 | 14 §5.1 | 14 §5.1 |
| M6-FE-02 | 3D view on real tiles over real terrain | streams, draws, picks in all three counties | `twin3d.pilot.cjs` | 14 §5.2 | 14 §5.2 | 14 §5.2 |
| M6-FULL-01 | Full three-county output (4,563,860 candidates) built and validated | 0 findings; every candidate accounted for | `dev/m6/full-build.sh` | — | **NOT RUN** — Stage 2 | 14 §8 |
| M6-P07 | 05 P-07 initial useful 3D scene | P75 ≤ 5 s, P95 ≤ 8 s, LC and SC (proposed) | 05 §2; `bench.cjs` | — | **NOT RUN** — no reference profile | 14 §7 |
| M6-P08 | 05 P-08 3D rendering | median ≥ 30 FPS, P95 frame ≤ 33.3 ms (proposed) | same | — | **NOT RUN** — no reference profile | 14 §7 |
| M6-P09 | 05 P-09 browser memory | P95 of run peaks ≤ 1.5 GB (proposed) | same | — | **NOT RUN** — no reference profile | 14 §7 |
| M6-P10 | 05 P-10 selection response | P95 ≤ 500 ms (proposed, not owner-approved) | same | exploratory figures only | **NOT RUN** | 14 §7 |
| M6-REN-01 | Renderer decision deck.gl vs CesiumJS | evidence on the LC profile | `dev/bench/twin/m6` | harness built; both renderers draw the same tiles; exploratory DEV figures only | **NOT DECIDED** — Stage 2 | 14 §6 |

### 10.1 M6 continuation of 2026-12-03 (tree `45b19ef` + uncommitted changes) — current verification

The table above is the Stage 1 record (tree `7d9b91d` + the then-uncommitted M6 files; pilot output, format
`pe-m6-lod1-tileset/1`): its PASS rows stay attached to that tree and evidence. The rows below are the **current**
state after the continuation (format `/2`, the full output). Where a row was re-verified on the changed code it says
so; nothing above was edited.

| ID | Requirement | Stage 1 (historical) | Current — what was run on the current tree | Current status | Evidence |
|---|---|---|---|---|---|
| M6-ADR-01 | ADR-0011: OGC 3D Tiles 1.1 + glTF / GLB data delivery | recommended | **approved by the Project Owner**; conformance: project validator 0 findings and CesiumGS validator 0 errors on the full output | **APPROVED (owner)**; conformance **PASS** | 14 §11.1, §11.4 |
| M6-TER-01 | Terrain output intact, traceable to GLO-30 | PASS | re-run: 0 findings | **PASS** | 14 §11.4 |
| M6-FULL-01 | Full three-county output built and validated; every candidate accounted for | NOT RUN | 4,563,860 / 4,563,860 drawn, 2,712 tiles; deep validation + M4 reconciliation 0 findings | **PASS** | 14 §11.3 |
| M6-VAL-02 | Independent standards validation | PASS (pilot) | full output: 0 errors, 0 warnings | **PASS** | 14 §11.4 |
| M6-GEO-01 | No triangle winding against its normal | PASS (pilot) / NOT VERIFIED (cause on the lost files) | 0 in all 2,712 tiles, Nakuru `r`, `r2`, `r3` included | **PASS** (current output); the cause on the original files stays **NOT VERIFIED** (files gone) | 14 §11.3 |
| M6-TS-01 | No zero-byte or incomplete tileset is reported as built | — | no zero-byte file; manifest ↔ files exact; interruption tests | **PASS** | 14 §11.3, §11.8 |
| M6-E01 | Missing / NoData elevation samples are tested and are not zero | — (finding) | CONFIRMED and corrected; 7 focused tests | **PASS** | 14 §11.2 |
| M6-E02 | A building without a sampled surface elevation is emitted, marked unknown, counted; any visual fallback is identified as one | — (finding) | CONFIRMED DEFECT corrected; tests | **PASS** | 14 §11.2 |
| M6-E03 | Missing elevation and a genuine 0 m stay distinguishable from grid to panel | — (finding) | CONFIRMED DEFECT corrected; backend, API, client and browser tests | **PASS** | 14 §11.2 |
| M6-E04 | Placement with and without terrain; base elevation applied exactly once | — (finding) | with terrain VERIFIED WORKING; without terrain a defect for unknown elevations corrected; tests on both paths | **PASS** | 14 §11.2 |
| M6-VD-01 | Vertical references compatible, or their limitation explicitly bounded | documented | no geoid model available; limitation stated in manifest, API and client; no correction applied | **BOUNDED LIMITATION** (not corrected) | 14 §11.2 |
| M6-DUR-01 | Interrupted builds resume to the clean result | PASS | re-run in the twin suite on the changed builder | see 14 §11.8 | 14 §11.8 |
| M6-ID-01 | Candidate and permanent identity never confused; nothing minted | PASS (test identities) | re-run (twin suite, browser suite) | see 14 §11.8 | 14 §11.8 |
| M6-ID-02 | Real buildings selectable by `wsp_id` | BLOCKED | unchanged | **BLOCKED** — owner decisions D-1, D-2 (not reopened) | 14 §10 |
| M6-API-01 | 3D content only to authenticated sessions; manifest-listed files only; production refuses uncleared content | PASS | re-run + compressed delivery, format check | see 14 §11.8 | 14 §11.8 |
| M6-FE-01 | 3D view integrated; 2D preserved | PASS | re-run (unit, build, browser incl. the 14 identity-workbench tests) | see 14 §11.8 | 14 §11.8 |
| M6-FE-02 | 3D view on the real output over real terrain | PASS (pilot, software WebGL) | full output, real GPU: 100 / 100 scenes usable and pickable at nine locations; 188 / 200 scripted selections | **PASS** for streaming, drawing and picking; selection reliability open (12 clicks) | 14 §11.5 – §11.6 |
| M6-P07 | 05 P-07 — **approved target**: P75 ≤ 5 s, P95 ≤ 8 s, LC and SC | NOT RUN | LC-like machine, n = 100: P75 16.8 s, P95 21.8 s | **FAIL** as measured on LC; SC **BLOCKED**; reference environment **NOT VERIFIED** | 14 §11.6 |
| M6-P08 | 05 P-08 — **approved target**: median ≥ 30 FPS, P95 ≤ 33.3 ms on LC | NOT RUN | 20 runs, 8,504 frames (< 30,000): 8.6 FPS, P95 233.5 ms | **FAIL** as measured (GPU via WSLg: stated confound); reference environment **NOT VERIFIED** | 14 §11.6 |
| M6-P09 | 05 P-09 — **approved target**: P95 of run peaks ≤ 1.5 GB | NOT RUN | 20 runs: 856 MB (tab), 1,345 MB with the GPU process | within target as measured; reference environment **NOT VERIFIED** | 14 §11.6 |
| M6-P10 | 05 P-10 — exploratory, not a gate | NOT RUN | 188 valid clicks: P95 225 ms | exploratory | 14 §11.6 |
| M6-REN-01 | Renderer evaluation deck.gl vs CesiumJS | NOT DECIDED | same workload on the real GPU; neither meets the LC budgets | **NOT DECIDED** (technical evaluation; owner-level if a change is proposed) | 14 §11.7 |

### 10.2 M6 hardening of 2026-12-03 / 04 (tree `33784ba` + uncommitted changes) — current verification

§10 (Stage 1) and §10.1 (continuation) are historical records and are unchanged: their statuses belong to the trees,
outputs and evidence they name. The rows below are the **current** state — tile format `/3`, the full output
`…-lod1-v3-format3` — and say what was run on the current tree. Record: [14 §12](14-m6-3d-twin-baseline.md).
Thresholds are those the owner approved on 2026-12-03; none was changed.

| ID | Requirement | 2026-12-03 continuation (historical) | Current — what was run on the current tree | Current status | Evidence |
|---|---|---|---|---|---|
| M6-ADR-01 | ADR-0011: OGC 3D Tiles 1.1 + glTF / GLB data delivery | APPROVED (owner) | unchanged decision; format /3 conforms: project validator 0 findings, CesiumGS validator 0 errors, 0 warnings on the full output | **APPROVED (owner)**; conformance **PASS** | 14 §12.4 |
| M6-FULL-01 | Full three-county output built and validated; every candidate accounted for | PASS (format /2) | 4,563,860 / 4,563,860 drawn, each in exactly one of 7,326 leaf tiles (9,831 tiles, 2.78 GB); deep validation + M4 reconciliation 0 findings | **PASS** | 14 §12.4 |
| M6-VAL-02 | Independent standards validation | PASS (format /2) | full format /3 output: 0 errors, 0 warnings | **PASS** | 14 §12.4 |
| M6-GEO-01 | No triangle winding against its face (stored normals no longer exist: checked on the mesh itself) | PASS (current output) | 0 in all 9,831 tiles; regression tests of the float32 mechanism re-run on the shared-vertex mesh | **PASS**; the cause on the lost original files stays **NOT VERIFIED** | 14 §12.3, §12.7 |
| M6-E01 – E04 | Elevation semantics (noData −9999, `drawn_base_m`, base applied once, with and without terrain) | PASS | preserved unchanged in format /3; backend, client and browser tests re-run | **PASS** | 14 §12.7 |
| M6-API-01 | 3D content only to authenticated sessions; manifest-listed files only | PASS | re-run; + subtree tilesets served as listed and nothing else of that shape | **PASS** | 14 §12.7 |
| M6-ID-01 | Candidate and permanent identity never confused; nothing minted | PASS (test identities) | re-run (twin suite, client, browser); `building_ref` optional in a candidates-only tile, the rule unchanged | **PASS** (test identities) | 14 §12.7 |
| M6-ID-02 | Real buildings selectable by `wsp_id` | BLOCKED | unchanged | **BLOCKED** — owner decisions D-1, D-2 (not reopened) | 14 §10 |
| M6-FE-01 | 3D view integrated; 2D preserved | PASS | re-run: 130 unit tests, build, 22 browser tests incl. the 14 identity-workbench tests | **PASS** | 14 §12.7 |
| M6-FE-02 | 3D view on the real output over real terrain | PASS for streaming, drawing, picking; selection reliability open (12 clicks) | full format /3 output, real GPU: 100 / 100 scenes usable and pickable at nine locations | **PASS** | 14 §12.5 |
| M6-SEL-01 | Scripted selection is reliable (the 12 of 200 of 2026-12-03) | open, not diagnosed | reproduced (188 / 200); cause: the harness clicked pixels beside buildings; corrected; 200 / 200 twice; browser regression test | **PASS** — application **VERIFIED WORKING**, harness **CONFIRMED DEFECT** corrected | 14 §12.1 |
| M6-VD-01 | Vertical references compatible, or their limitation explicitly bounded | BOUNDED LIMITATION (no geoid model available) | quantified with EGM2008: −16.05 m Nairobi CBD, −29.20 m Mombasa Island, −14.02 m Nakuru town (−30.4 … −12.3 m over the three counties); no conversion — no approved requirement mandates one | **QUANTIFIED LIMITATION; owner decision M6-VD-1 requested** | 14 §12.2 |
| M6-P07 | 05 P-07 — **approved target**: P75 ≤ 5 s, P95 ≤ 8 s, LC and SC | FAIL: P75 16.8 s, P95 21.8 s | LC-like machine, n = 100: P75 6.6 s, P95 8.8 s | **FAIL** as measured on LC (improved 2.5 ×); SC **BLOCKED**; reference environment **NOT VERIFIED** | 14 §12.5 |
| M6-P08 | 05 P-08 — **approved target**: median ≥ 30 FPS, P95 ≤ 33.3 ms on LC | FAIL: 8.6 FPS, P95 233.5 ms | 20 runs, 15,125 frames (< 30,000): 15 FPS, P95 116.7 ms | **FAIL** as measured (improved 1.7 ×); the rig's ceiling is 30 FPS / 66.7 ms for an empty map — **NOT VERIFIED** on a reference environment | 14 §12.5 |
| M6-P09 | 05 P-09 — **approved target**: P95 of run peaks ≤ 1.5 GB | within target: 856 MB | 20 runs: 426 MB (tab), 802 MB with the GPU process | within target as measured; reference environment **NOT VERIFIED** | 14 §12.5 |
| M6-P10 | 05 P-10 — exploratory, not a gate | 188 valid clicks: P95 225 ms | 200 valid clicks of 200: P95 144 ms | exploratory | 14 §12.5 |
| M6-REN-01 | Renderer evaluation deck.gl vs CesiumJS | NOT DECIDED | both read format /3; same workload measured for both; neither meets both targets here | **NOT DECIDED** (not selected, not favoured) | 14 §12.5 |
| M6-RIG-01 | Automated browser runs leave no window and no process | a window on the desktop (headed browser for the GPU) | benchmark on a virtual display; browser tests headless; process check after every run | **PASS** | 14 §12.6 |


### 10.3 M6 vertical datum corrected (2026-12-04; tree `4a6a926` + uncommitted changes) — current verification

§10, §10.1 and §10.2 are historical records and are unchanged. The rows below are the **current** state of the items
the correction touches; the rows of §10.2 that are not repeated here stand. Record: [14 §13](14-m6-3d-twin-baseline.md).

| ID | Requirement | §10.2 (historical) | Current — what was run on the current tree | Current status | Evidence |
|---|---|---|---|---|---|
| M6-VD-01 | Vertical references compatible: scene heights WGS 84 ellipsoidal (h = H + N), EGM2008 orthometric source values preserved, N location-dependent | QUANTIFIED LIMITATION; owner decision M6-VD-1 requested | owner approved the correction (2026-12-04); buildings converted per building, terrain per pixel; geoid service = PROJ to 5 × 10⁻⁷ m at 24 337 points; every building's N checked against the model in the full output (0 findings); source values unchanged in `base_elevation_m`, `drawn_base_m` and the grids | **PASS** | 14 §13.2 – §13.4 |
| M6-VD-02 | Buildings and terrain aligned after the correction, no seam between terrain tiles | — | real data, 893 buildings: base − terrain unchanged to ≤ 0.004 m; synthetic: buildings on converted terrain within 0.05 m, neighbouring tiles continuous (tests); browser: terrain and base ellipsoidal, orthometric-as-ellipsoidal visibly off | **PASS** | 14 §13.4, §13.5 |
| M6-VD-03 | No double conversion; no silent N = 0 | — | builder refuses non-orthometric grids and a build without a geoid; converter refuses non-orthometric terrain; service refuses out-of-window, non-finite and missing nodes; validator names "N twice" / "no N" | **PASS** (tests) | 14 §13.5 |
| M6-FULL-01 | Full three-county output built and validated; every candidate accounted for | PASS (format /3) | format /4: 4,563,860 / 4,563,860, 9,831 tiles; deep + inventory + geoid 0 findings | **PASS** | 14 §13.4 |
| M6-VAL-02 | Independent standards validation | PASS (format /3) | format /4: 0 errors, 0 warnings | **PASS** | 14 §13.4 |
| M6-TER-01 | Terrain intact and traceable to GLO-30 | PASS | source `terrain-v1` verified against the 11 inputs, then converted; the converted output verified (0 findings, 11 / 11 inputs, source tile hashes listed) | **PASS** | 14 §13.4 |
| M6-API-01 | 3D content only to sessions; only manifest-listed files; only current formats | PASS | re-run (33 API tests) + orthometric terrain and a geoid-model mismatch refused at start-up | **PASS** | 14 §13.5 |
| M6-FE-01 | 3D view integrated; 2D preserved | PASS | re-run: client 130 / 130; browser 22 / 22 first time (14 identity-workbench + 8 3D) | **PASS** | 14 §13.5 |
| M6-P07 | 05 P-07 — approved target P75 ≤ 5 s, P95 ≤ 8 s | FAIL: P75 6.6 s, P95 8.8 s | re-run on format /4: 8.5 / 13.7 s on a disturbed machine; repeated on a steadier one: 6.9 / 8.7 s (n = 100 each) | **FAIL** as measured on LC; SC **BLOCKED**; reference **NOT VERIFIED** | 14 §13.5 |
| M6-P08 | 05 P-08 — approved target ≥ 30 FPS, P95 ≤ 33.3 ms | FAIL: 15 FPS, 116.7 ms | 20 runs, 16 326 frames: 15 FPS, P95 100 ms | **FAIL** as measured; not verifiable on this rig; reference **NOT VERIFIED** | 14 §13.5 |
| M6-P09 | 05 P-09 — approved target ≤ 1.5 GB | 426 MB | 411 MB | within target as measured; reference **NOT VERIFIED** | 14 §13.5 |
| M6-P10 | 05 P-10 — exploratory | 200 / 200, P95 144 ms | 200 / 200, P95 132 ms | exploratory | 14 §13.5 |
| M6-SEC-01 | Security and static gates on the changed tree | — | `ci/security.sh` 24 steps (second run; the first found six new low-severity pairs, fixed) | **PASS** | 14 §13.5 |

## 11. Commerce workstream M7 – M13 — planned acceptance

Owner directive of 2026-12-04 ([ADR-0015](decisions/ADR-0015-commerce-workstream-m7-m13.md)): each milestone M7 – M13
carries a Commerce work package, accepted with the milestone. The plan, with every criterion's test and the open
decisions, is [15 — Commerce development plan](15-commerce-development-plan-m7-m13.md). **Nothing below has been
built or run**: every row is **NOT RUN** until its milestone executes it; "Current" is the evidence of 2026-12-04
(15 §3). Rows are added here, never edited away, as each milestone runs.

| ID | Requirement (measurable) | Milestone | Current (evidence 2026-12-04) | Status | Open decision |
|---|---|---|---|---|---|
| CW-C7 | Building / business / shop identities and relationships: AC-C7-1 … AC-C7-8 (one building ≥ 3 independent shops of ≥ 2 businesses; one business ≥ 2 branches in ≥ 2 buildings; separate cards per shop; business before location; duplicates by own key; no silent move on building-identity change; migration lossless; OD-27 / OD-28 decided) | M7 | shops ↔ `wsp_id` IMPLEMENTED (WS2 92/92, CI-01 … 03); business entity MISSING | NOT RUN — planned for M7 | OD-27, OD-28 |
| CW-C8 | Governance and tenant isolation: AC-C8-1 … AC-C8-8 (0 cross-shop reads / writes over the route inventory; same under the runtime database role; deny without context; 0 pool leaks in 1 000 interleaved requests; revocation effective within one request; every route has a permission; approvals recorded; service identities) | M8 | application-level isolation PASS (PRIV-08, owner scope only); database-level MISSING (no RLS, asserted); roles MISSING | NOT RUN — planned for M8 | OD-27 … OD-30 |
| CW-C9 | Core shop operations: AC-C9-1 … AC-C9-6 (branches with own staff / stock / hours; variants; publishing; basket → order → fulfilment; permission matrix; no private field public) | M9 | listings, stock, single-listing orders PARTIAL | NOT RUN — planned for M9 | — |
| CW-C10 | Financial integrity, delegation, receipts, notifications, WeeStock, eTIMS: AC-C10-1 … AC-C10-7 (no non-migrator role alters a financial record; refunds as linked records; expired / revoked delegation refused mid-session; exactly one receipt + notification under 100 injected failures; minimal previews; WeeStock contract versioned; receipt labelled not a tax invoice) | M10 | receipts IMPLEMENTED (unique, hashed); append-only by grants only (no trigger); refunds, delegation, notifications, eTIMS MISSING | NOT RUN — planned for M10 | OD-31 … OD-34 |
| CW-C11 | Social and Twin City discovery: AC-C11-1 … AC-C11-5 (one marker and exactly N cards for N eligible shops; card → catalogue → basket → order; "butchers in Kilimani"; 0 private fields in discovery; both renderer paths, P-07 / P-08 thresholds unchanged) | M11 | social browsing IMPLEMENTED; 3D markers MISSING; by-building listing PARTIAL | NOT RUN — planned for M11 | OD-25, OD-39 |
| CW-C12 | Digital shop floor: AC-C12-1 … AC-C12-8 (unopened prompt gone at 10 s with its body deleted; shop-scoped presence and conversations; customer controls; consent indicators; attachments scanned; voice notes and calls; rate limits; DPIA) | M12 | viewer presence analytics PARTIAL; chat, prompts, voice MISSING | NOT RUN — planned for M12 | OD-35 … OD-37 |
| CW-C13 | Reputation, verification, integration: AC-C13-1 … AC-C13-5 (verified vs unverified always distinguishable; moderation and disputes recorded; cross-platform suite first-time pass; every F-01 … F-55 PASS or waived; security review closed) | M13 | verified reviews IMPLEMENTED; rest MISSING | NOT RUN — planned for M13 | OD-38 |
| CW-DOC | The Commerce Product & Architecture Agreement is in the repository, so that the plan can be checked against it | owner | **not in the repository** (searched: tree, 91 revisions, home directory) — the plan uses the owner's restatement of 2026-12-04 | BLOCKED — owner to add the document | — |

### 11.1 M8 — rows added 2026-12-07 (Commerce WP-C8; flood-hazard screening)

Added by the M8 follow-up hardening as a documentation reconciliation: **no check was run for these rows on
2026-12-07**; every result is that of the run of 2026-12-06 named in the row (tree `7b1ace5` + the then-uncommitted
M8 work, committed as `6934d44`), read from its evidence under `~/.local/share/pe-evidence/m8-s7b1ace5/`. The
"NOT RUN — planned" statuses of CW-C7 and CW-C8 in the table above, and "database-level MISSING (no RLS, asserted)",
are the record of 2026-12-04 (CW-C7 ran in M7: §12, §13). Engineering results — not an acceptance by the Project
Owner.

| ID | Requirement | Evidence (2026-12-06) | Result | Status |
|---|---|---|---|---|
| CW-C8-SUITE | Commerce suite with WP-C8, both passes | `commerce/full-tier-run.log`, `full-tier/` (`ci/test-backend.sh commerce`) | SQLite 1 682 / 1 682; PostgreSQL as `commerce_app` 1 679 / 1 679 (3 SQLite-only tests deselected by the script); exit 0 | **PASS** |
| CW-C8-1, -2, -4, -5, -6, -8 | AC-C8-1, -2, -4, -5, -6, -8 (15 §6 item 10) | `commerce/ac-c8-*.log`; [WP-C8 acceptance record](../commerce/wp-c8-acceptance-record.md) §1 | each criterion's tests pass on SQLite and PostgreSQL (the database criteria on PostgreSQL with the real roles: 99 tests) | **PASS** |
| CW-C8-3 | AC-C8-3: public discovery returns **only** the published field list (15 §14.2) and works without shop context | `commerce/ac-c8-3-public-discovery-{sqlite,postgres}.log` (4 tests each) | works without shop context; no never-public field on the 18 discovery routes; **but** fields that were public before WP-C8 and are not in §14.2's list remain (acceptance record §3) | **NOT VERIFIED** as written — the field list is the Owner's decision; PASS only for what is tested |
| CW-C8-7 | AC-C8-7: approval-required refused without approval; both persons recorded with it | `commerce/ac-c8-7-permission-engine-approvals-{sqlite,postgres}.log` | 97 tests pass per engine, 7 of them the criterion's — on a probe route under a test-only grid | **PASS** for the mechanism only: no production route is approval-required under the safe minimum (OD-29 open) |
| CW-C8-POLICY | The permission grid in force is Owner-approved | — | in force: the engineering **safe minimum**; a grid **proposal** exists, marked NOT POLICY and refused by the loader | **NOT VERIFIED** — awaiting the Owner (OD-29; details of OD-30) |
| CW-C8-DEFECT | Visitor heartbeat on PostgreSQL (M7 code) | acceptance record §4 no. 2 | reported by the WP-C8 workstream: a signed-in visitor reusing another signed-in visitor's `session_id` for the same shop gets HTTP 500; nothing leaks. No test pins it and no log of it is in the evidence directory; the code path is unchanged at `6934d44` | **NOT VERIFIED** — open defect, reported, not fixed, not re-executed for this row |
| M8-FLD-SW | Flood screening — processing / software tests | `flood/dev-flood-unittest.log`, `flood/twin-flood-tests.log`, `flood/real-run*.log` | `dev/flood/tests` 33 / 33; twin flood tests 77 / 77; real three-county run exit 0, 36 files verified, 38 of 38 files byte-identical on reproduction | **PASS** (software). Not flood tests: 2 of the 234 tests in the 14 neighbouring twin files failed, on `7b1ace5` itself ([20 §1.10](20-m8-flood-hazard-screening.md)) |
| M8-FLD-SYN | Flood — synthetic scenario evaluation (the CSI harness on constructed rasters) | `flood/dev-flood-unittest.log` (the 9 `CsiTests`, inside the 33 above) | the harness computes, refuses and classifies as specified; a synthetic fixture is recorded as NOT VERIFIED whatever it scores | **Software verification only — not accuracy**; no synthetic score is evidence of flood-extent skill |
| M8-FLD-CSI | Flood — independent real-world validation: CSI ≥ 0.5 (provisional, 05 §6.7) against an independently mapped event extent | none exists | no independently mapped, authorised event extent on disk; no CSI computed against a real observation; no approved rule for deriving a binary extent from a screening index | **NOT VERIFIED — DATA-BLOCKED** (Owner / external-data dependency; requirements: [20 §1.7.1](20-m8-flood-hazard-screening.md#171-what-is-required-to-move-real-world-validation-forward)) |

"DATA-BLOCKED" qualifies NOT VERIFIED here (the status table above has no such value of its own): the acceptance is
not established **because** the observation it needs does not exist — not because a check failed.

### 11.2 M9 completion and M10 — rows added 2026-12-15

Tree: `10b4fa9` + the uncommitted M9 / M10 work of 2026-12-15. Evidence root (outside the checkout):
`~/.local/share/pe-evidence/2026-12-15-m9-m10/` (`m9-landslide/`, `m10-infrastructure/`, `wp-c9/`, `wp-c10/`,
`coordinator/`). Engineering results — not an acceptance by the Project Owner. "NOT RUN — planned" for CW-C9 and
CW-C10 in the table of §11 is the record of 2026-12-04. Every PostgreSQL result is on a disposable cluster; the
standing databases were read (twin only, SELECT) and never written. Each workstream ran its own targeted files while
the others were still editing the tree, so a targeted PASS below is a pass of those files at that moment — the
complete-suite rows say what was and was not confirmed on the final tree.

| ID | Requirement | Evidence | Result | Status |
|---|---|---|---|---|
| SUITE-COMMERCE-SQLITE | Complete Commerce suite on the final tree, SQLite pass (`ci/test-backend.sh commerce`) | `coordinator/commerce-sqlite-full.junit.xml`, `coordinator/suite-commerce.log` | 1 992 / 1 992, 0 failed, 0 errors, 0 skipped | **PASS** |
| SUITE-COMMERCE-PG | The same, PostgreSQL pass as `commerce_app` | `coordinator/commerce-postgres-INCOMPLETE-stopped-at-82pct.log` | reached 82 % with no failure, then the run was stopped by the host for lack of memory; no JUnit report | **NOT RUN** (incomplete) |
| SUITE-WEESPAS, SUITE-WEESPAS-PG, SUITE-TWIN | Complete Weespas, Weespas-PostgreSQL and Twin suites on the final tree | — | not started: the host ran out of memory (7.8 GB, swap exhausted) and the run was not restarted | **NOT RUN** |
| SUITE-MOBILITY | Complete Mobility suite (code unchanged since `10b4fa9`) | `coordinator/suite-mobility/mobility.junit.xml` | 37 / 37 | **PASS** |
| SUITE-INSAR | Complete InSAR backend suite (code unchanged since `10b4fa9`) | `coordinator/suite-insar/insar.junit.xml` | 775 / 776; `test_session_revocation.py::test_an_unreachable_or_slow_authority_is_503_within_the_bound` failed, a time-bound test, on a host at load ≈ 20 (the suite took 1 812 s against 593 s the day before, when it passed 776 / 776 on the identical tree) | first complete run **FAIL** (1 time-bound test, host at load ≈ 20); the complete suite was repeated on the quiet host: **776 / 776 PASS** in 517 s (`coordinator/insar-session-revocation-rerun/insar.junit.xml`) |
| SUITE-FLOORS | `ci/baselines/test-floors.json` raised for the added tests | — | not raised: floors are raised only from complete passing runs | **NOT RUN** |
| M9-LS-RUN | Core M9: the record run verified against disk (integrity, inputs, coverage, CRS, resolution, NoData, reproducibility) | `m9-landslide/20-…`, `21-…` | 36 files re-hashed; 9 / 9 inputs; 3 / 3 counties, 15 COGs; 38 / 38 files identical in three stored reproductions; 45 / 45 partial recomputations bit-identical; not re-run in full | **PASS** (real source data, read-only) |
| M9-LS-SW | Landslide processing, ingestion and API software tests | `m9-landslide/30-…`, `41-…`, `42-…`, `43-…`, `45-…` | `dev/landslide` 62 / 62; twin ingestion 104 and API 12, each passing across two runs (the M10 migration was changing underneath); real bundle ingested twice on a disposable database, second ingest a no-op | **PASS WITH LIMITATIONS** — no single clean run on the final tree (see SUITE-TWIN) |
| M9-LS-REG | The run is registered in the standing twin database with coverage `processed_awaiting_qc` | `m9-landslide/10-…`, `11-…` (read-only) | schema 25, guards present; 0 landslide products, coverage records, generations; no county geography | **NOT RUN** — nothing registered; the Owner's step |
| M9-LS-AUC | ROC AUC ≥ 0.75 (provisional, 05 §6.7) against an independent inventory | none exists | no inventory on the host; harness fail-closed for formal results | **NOT VERIFIED — DATA-BLOCKED** |
| CW-C9-1 … -4 | AC-C9-1 … AC-C9-4 | `wp-c9/05-…`, `06-…`, `07-…` | pass on SQLite, PostgreSQL as `commerce_app`, and real roles under real concurrency | **PASS** |
| CW-C9-5 | AC-C9-5 permission matrix | `wp-c9/05-…`, `06-…` | Staff refused all 39 M9 operations in production; "allowed with the permission" only under a test grid | **PASS WITH LIMITATIONS** — duty-profile content not approved (OD-29 remainder) |
| CW-C9-6 | AC-C9-6 no private field public | same | M9 responses clean; pre-existing public fields outside 15 §14.2 unchanged | **PASS WITH LIMITATIONS** (CW-C8-3 unchanged) |
| CW-C9-OD30 | Manager governance as decided (OD-30) at API, engine and database; Staff restrictions (OD-29); upgrade path | `wp-c9/01-…` – `04-…` | 175 + 175 API tests; 160 direct-SQL tests as real roles; 12 upgrade tests | **PASS** (disposable PostgreSQL, SQLite); not applied to the standing database |
| CW-C9-UI | Seller-console and customer journeys against the real contract | `wp-c9/frontend-…` | 1 042 unit tests (mocked), typecheck, 67 / 67 client request sites resolve to routes | **PASS WITH LIMITATIONS** — browser journeys NOT RUN |
| M10-INF-SW | Core M10: contract, ingestion, database enforcement, access matrix, API, upgrade 25 → 26 | `m10-infrastructure/06-…`, `09-…`, `10-…` | 119 / 119 new tests; pins re-run 20 / 20 after correction | **PASS** (software; synthetic fixtures on disposable PostgreSQL) |
| M10-INF-SENS | 100 % sensitivity-class assignment | same | enforced by constraint for every registered asset; no real asset registered | **PASS** for the mechanism; no real data to measure |
| M10-INF-POS | Positional accuracy (05 §6.8) | none | no independent reference sample | **NOT VERIFIED** |
| M10-INF-COMP, -FRESH | Attribute completeness on real data; freshness | none | no real dataset; no freshness target defined | **NOT RUN**; **NOT VERIFIED** |
| M10-INF-DATA | Roads, bridges, dams, utilities, facilities registered from authorised sources | 03 §G.1 | none acquired; agreements and licences outstanding (R-01) | **BLOCKED** — external |
| M10-INF-PERF | Bounded spatial reads | `m10-infrastructure/06-performance-30000.json` | 30 000 synthetic records: medians 2.6 – 28.8 ms for public reads, 150 ms for an audited C4 page | synthetic-workload evidence only |
| M10-INF-UI | Frontend integration | — | not built | **NOT RUN** |
| CW-C10-1 … -7 | AC-C10-1 … AC-C10-7 | `wp-c10/`; 15 §8.1 | -1, -2, -5, -7 PASS; -3 PASS for the engine only; -4 PASS WITH LIMITATIONS; -6 PASS for the consumable set | see 15 §8.1 — engineering, decisions OD-31 … OD-34 open |
| M10-SCHEMA | Twin `0026` and the Commerce M9 / M10 schema applied to the standing databases | — | prepared and proven on disposable clusters, including upgrades from the baseline | **NOT RUN** — the Owner's approval |

## 12. M7 integrated hardening (2026-12-05; tree `3a43f04` + uncommitted changes) — current verification

Engineering verification only: **nothing here is an Owner acceptance**, and no Owner decision was taken. Everything
was executed on 2026-12-05 on the developer machine (Intel i7-8665U, 8 logical CPUs, 7.6 GB, WSL2; PostgreSQL 14 +
PostGIS 3 throwaway clusters; Python 3.12.16; Node 22.23.2), on synthetic fixtures. Statuses: PASS · FAIL · NOT RUN —
DEFERRED BY OWNER · BLOCKED · NOT VERIFIED · NOT APPLICABLE. Records: [12 §15](12-m5-2-identity-operations.md),
[16 §8a](16-m7-csv-data-contribution.md), [15](15-commerce-development-plan-m7-m13.md),
`InSAR-Final-main/docs/COUNTY_FRAME_PLAN.md`, `ci/SECURITY_BASELINE.md` (2026-12-05), `dev/README.md`,
`dev/bench/results/twin/m6/README.md`.

**Baseline reproduction.** The three confirmed failures were reproduced on an untouched export of `3a43f04` before
they were corrected: a reviewer's `split` and `physical_merge` requests were **applied** (14 of the 16 new twin tests
fail there; the 2 that pass are the "approved behaviour continues" tests); a contributor's self-declared labels were
stored as `independent_reference`, evaluated as `real_reference` and **accepted as the basis of a production
promotion**; a stale Commerce unlink result **cleared a newer association** (45 of 55 new tests fail there, on SQLite
and on PostgreSQL).

| ID | Area | What was run | Result | Status |
|---|---|---|---|---|
| M7H-D1 | D-1 ordinary source admission and correction | `ci/test-backend.sh twin` (complete) incl. `test_identity_owner_decisions.py`, `test_identity_destructive_authority.py` (production path: withdrawal of an incorrect footprint, history preserved) | 945 passed, 0 failed, 0 skipped | **PASS** |
| M7H-D2 | D-2 automatic matching and ambiguity safeguards | same run: `test_identity_matching.py`, `test_identity_owner_decisions.py`, `test_identity_evaluation.py` | in the 945 | **PASS** |
| M7H-AUTH | D-1 / D-2 destructive-operation authority (OD-6, OD-16 open) | `test_identity_destructive_authority.py` (11): worker, lifecycle functions, direct SQL as `twin_worker`, CLI, API, production path; database refusing with the application check bypassed | 11 passed (0 of the 9 refusal tests pass on `3a43f04`) | **PASS** — interim fail-closed boundary; the decisions themselves stay open |
| M7H-CSV | CSV original, checksum, quarantine, versioning | `test_contribution_contract.py`, `test_contributions.py` | in the 945 | **PASS** |
| M7H-REF | CSV independent-reference trust boundary | `test_contribution_reference_trust.py` (5): declaration recorded, no `real_reference`, production promotion refused, contributor credential, database refusing a bypassed service, upgrade of a database that already holds a self-declared set | 5 passed (0 on `3a43f04`) | **PASS**; a verification process for contributed labels does not exist (D-3) |
| M7H-C7-ID | Commerce business / shop / building identities | `ci/test-backend.sh commerce` (complete, both passes) | SQLite 1274 passed; PostgreSQL + PostGIS 1271 passed; 0 failed, 0 skipped | **PASS** |
| M7H-C7-UNLINK | Commerce Twin unlink safety | `test_building_reference_binding.py` (both passes); `ci/test-cross-service.sh release` (real export → Twin → apply) | in the counts above; ws2 identity 124 / 124 checks | **PASS** |
| M7H-C7-REVIEW | Commerce building-review controls | `test_building_reviews.py`, `test_review_attribution.py`, review cases of the binding tests | in the counts above | **PASS** for lifecycle, audit and state binding; operator identity **NOT VERIFIED** — no approved per-operator identity exists (OD-30): the label is recorded as unverified beside the database login and OS account |
| M7H-C7-ISO | Commerce owner isolation and privacy | Commerce suite (cross-owner 404, private fields, runtime-role privileges on PostgreSQL); cross-service revocation | passed | **PASS** for the implemented controls; tenant isolation (OD-27 / OD-28) is **not decided** and not claimed |
| M7H-IN-PLAN | InSAR county frame plan | `frame_plan verify`; artefact SHA-256 and sizes against `MANIFEST.json`; `test_frame_plan.py` | artefacts match; planner-code hashes in the manifest no longer match two edited files (text / comments) | **PASS** for the artefacts; plan regeneration **BLOCKED** (the catalogue snapshot is not in the repository; no real-data acquisition in this phase) |
| M7H-IN-PIPE | InSAR pipeline and generation lifecycle, incl. Nakuru ascending 130 (two scenes per epoch) | `ci/test-backend.sh insar` (complete) incl. `test_multi_slice_acquisition.py` (26) | 663 passed, 0 failed, 0 skipped | **PASS** on synthetic fixtures; real two-slice order / mosaic / inversion **NOT RUN — DEFERRED BY OWNER** (real-data phase) |
| M7H-IN-SUM | InSAR building summaries (`wsp_id`, quality, freshness) | InSAR suite; `twin/tests/test_insar_m7_quality.py`, `test_insar_publication.py` | passed (the reported freshness now uses the publication's clock; the two-stack freshness uses the older stack) | **PASS**. Weespas read an unmeasured building's stored tier 0 as `monitored` / "Stable" (reproduced on `3a43f04`); corrected in `weespas/services/insar_resolver.py` — such a building is `not_monitored` (`weespas/tests/test_insar_unmeasured_buildings.py`, 8 tests) |
| M7H-IN-FE | InSAR frontend | `ci/test-frontend.sh insar-frontend` (locked install, unit, floor, production build); `ci/test-twin-e2e.sh` | 215 passed; build passed; browser 23 / 23 | **PASS** |
| M7H-M6 | M6 P-07 / P-08 (approved targets unchanged) | `run-profile.sh LC … p07-deck p08-deck`, existing full outputs | P-07 n = 100: P75 5.4 s, P95 6.6 s; P-08 20 runs, 24,704 frames: 20 FPS, P95 66.7 ms; P-09 460 MB | P-07 **FAIL** as measured on LC (P75 > 5 s; P95 within 8 s); P-08 **FAIL** as measured; SC **BLOCKED** (cannot be reproduced on this rig); reference environment **NOT VERIFIED** |
| M7H-XS | Cross-service integration | `ci/test-cross-service.sh release` | revocation, concurrent start-up, ws2 identity (124 / 124): all pass. The first run failed in 1 s: the script handed the check an evidence directory inside the checkout, which the check refuses — corrected | **PASS**; `extended` **NOT RUN** |
| M7H-SEC | Security and dependencies | `ci/security.sh` (all five checks) | failed on `3a43f04` (3 secret-scan false positives in the commit, 3 bandit pairs); after review and recording: all steps pass | **PASS** (`ci/SECURITY_BASELINE.md`, 2026-12-05) |
| M7H-WEESPAS | Weespas backend (unchanged by this work) | `ci/test-backend.sh weespas`, `weespas-postgres` | first run 1440: 1439 passed + 1 stale pin (corrected); `weespas-postgres` 635: 634 passed + 1 fixture exemption (corrected, re-run); final `weespas` run after the resolver change: see the handover of 2026-12-05 | **PASS** after the two test corrections (both were out of step with the role model, one of them already on `3a43f04`) |
| M7H-WFE | Weespas frontend (unchanged by this work) | `ci/test-frontend.sh weespas-frontend`, four runs | typecheck, lint ratchet, build: pass. Unit: 1 – 6 different 5 s timeouts per run of 1611; 1611 / 1611 with four workers | **FAIL** as executed on this machine (timing under full parallelism); not a change of this work |
| M7H-DEV | Local developer stack | launchers started on their ports, health, sign-in, cross-service tokens and revocation over HTTP, shutdown | all API services and both frontends verified; Celery workers **BLOCKED** (Redis 6.0.16 < 6.2 needed by the locked kombu); Mobility **NOT VERIFIED** (no environment) | **PASS** for the verified parts (`dev/README.md`) |

## 13. M7 engineering hardening, completion and verification (2026-12-05 / 06; tree `f5f7030` + uncommitted changes)

**Correction of the record above (dated, not a rewrite).** §12 describes "tree `3a43f04` + uncommitted changes". That
work was afterwards checkpointed by the Project Owner as commit `f5f7030` ("Checkpoint M7 implementation before engineering
hardening"). A commit is a checkpoint, **not an Owner acceptance**: every status of §12 keeps the meaning it had, and
§12's PRIV-05 / OD-12 rows are superseded only by what this section records. Record: [17](17-m7-engineering-hardening-2026-12-05.md)
(defects fixed, guarantees and residuals, the Owner decision register). Evidence of every run below: `~/.local/share/pe-evidence/m7-engineering-hardening-2026-12-05/`.

Every result below was executed on 2026-12-05 / 06 against the working tree (checkpoint `f5f7030` + the uncommitted
hardening), on throwaway PostgreSQL 14 + PostGIS 3 clusters and Redis instances started by the scripts, with synthetic
fixtures only. The machine carried load from processes outside this session for most of the day (load average 10 – 30).

| ID | Area | What was run (final, complete) | Result | Status |
|---|---|---|---|---|
| M7E-TWIN | Twin backend incl. D-1/D-2, authority (0017 + **0019**), reference trust (**0020**), dwelling row security (**0018**), project-held privacy, lifecycle status | `ci/test-backend.sh twin` | 958 passed, 0 failed, 0 skipped; m3qa / downloader / rainfall unittest steps pass | **PASS** |
| M7E-COM | Commerce incl. OD-27 RLS, OD-28 purpose roles, OD-30 reviewer designation, partial release, WP-C7 | `ci/test-backend.sh commerce` | SQLite 1365 / 1365; PostgreSQL + PostGIS 1362 / 1362 (3 SQLite-only tests deselected by the script); 0 skipped. The first final run had 2 failures, both fixed and re-run: a contract test faking the database (adapted to the new identity-status lookup) and a test-harness defect (the fake authority's listen backlog of 5 against 12 concurrent connections) | **PASS** |
| M7E-WSP | Weespas backend incl. document row security, shop-owner scope, unmeasured-building resolver | `ci/test-backend.sh weespas` | 1457 / 1457, 0 skipped | **PASS** |
| M7E-WSPG | Weespas on real PostgreSQL incl. 42 document row-security tests, preflight row-security check, backup / restore drill with the all-rows integrity read | `ci/test-backend.sh weespas-postgres` | 809 / 809, 0 skipped (the complete suite — the previous evaluation had only a targeted re-run) | **PASS** |
| M7E-INS | InSAR backend incl. real-GDAL mosaic (9, required), currentness (4), route gates (18), multi-slice (26) | `ci/test-backend.sh insar` | 696 / 696, 0 skipped | **PASS** |
| M7E-INSFE | InSAR frontend incl. the 3D client's bundle split | `ci/test-frontend.sh insar-frontend` | 230 / 230; locked `npm ci`, floor, production build pass | **PASS** (one 1 s wait timeout seen once by the M6 workstream at load ≈ 20 did not recur: suspected load sensitivity, NOT VERIFIED) |
| M7E-WFE | Weespas frontend | `ci/test-frontend.sh weespas-frontend`, twice | 1611 / 1611 both times; typecheck, lint ratchet, floor, build pass. Root cause of the earlier timeouts measured and fixed (worker bound) | **PASS** |
| M7E-E2E | Twin browser suite (identity review, 3D view) | `ci/test-twin-e2e.sh` | 23 / 23 after the spec was updated to the database-enforced reviewer behaviour (the first run failed exactly there) | **PASS** |
| M7E-XS | Cross-service release | `ci/test-cross-service.sh release` | revocation 61 / 61, concurrent start-up, WS2 identity 127 / 127 (real Commerce export → Twin → Commerce apply; stale refusal; designated-reviewer refusals and acceptance) | **PASS** |
| M7E-XSX | Cross-service extended | `ci/test-cross-service.sh extended` | revocation with the previous release's Commerce 71 / 71; 3 concurrent start-up trials; database partition (tc netem, unprivileged namespaces) for Weespas and Commerce | **PASS** |
| M7E-SEC | Security and dependencies | `ci/security.sh` (all checks) | 24 / 24 steps; bandit 196 (baseline 199, no pair worse); every suppression reviewed (`ci/security/nosec-inventory.json`) | **PASS** |
| M7E-PRIV-05 | Dwelling rows protected against direct database reads (supersedes §12 PRIV-05 FAIL / BLOCKED) | twin suite: `test_database_privilege_boundary.py`, `test_dwelling_row_security.py`, `test_dwelling_access_matrix.py` | `twin_api`, `twin_reviewer`, `twin_contributor` read 0 dwelling rows on every path incl. views and COPY; the worker keeps registration access; a reviewer reads through one audited function | **PASS** (the Owner's sub-decisions of OD-12 remain — 17 §3) |
| M7E-CELERY | Celery workers (Weespas, InSAR) | — | locked Kombu 5.7.0 needs Redis ≥ 6.2; machine has 6.0.16; `dev/scripts/install-redis-local.sh` prepared, not run (a download and build were not permitted in this session) | **BLOCKED** |
| M7E-M6 | M6 P-07 / P-08 / P-09 (targets unchanged) — separate acceptance track | `run-profile.sh LC … p07-deck p08-deck` on the final client build | P-07 n = 100: P75 10.6 s, P95 15.9 s; P-08 20 runs, 16,358 frames (< 30,000 required): 20 FPS, P95 133.3 ms; P-09 P95 442.9 MB. **Disturbed rig** (the idle check never passed in 3 h; CPU probe 43 % of samples > 4 × the fastest) | P-07 **FAIL**, P-08 **FAIL** as measured; P-09 **PASS**; reference device **NOT VERIFIED**; SC **BLOCKED**. Record: 14 §15 |
| M7E-REAL | Real HyP3 / Sentinel-1 checks, D-3, phones | — | deliberately sequenced after engineering (`InSAR-Final-main/docs/REAL_DATA_CHECKS.md`) | **NOT RUN** |


## 14. Second engineering pass on `e2b7e038` (2026-12-15) — current verification

**Reconciliation.** §11.2 above names "tree `10b4fa9` + the uncommitted M9 / M10 work"; that work was published as
**`e2b7e038`**, the current published baseline. This section records work on the working tree after `e2b7e038`
(**uncommitted**). Engineering PASS here is **not** Project Owner acceptance; synthetic results are not real-world
quality. Evidence root: `~/.local/share/pe-evidence/2026-12-15-m9-m10/`; the files belonging to this tree are listed in
`coordinator/r2-lead-evidence-index.md` — a separate session (isolated worktree `dbeed92d`) wrote other `r2-*` files
there, which are **excluded**. Host: WSL2, 8 CPU, ≈ 4 GB available, load 4–7 during the runs; disposable PostgreSQL
14.24 + PostGIS 3.2; all runs sequential under one lock.

| ID | Scope | Evidence | Result | Status |
| --- | --- | --- | --- | --- |
| R2-M9-VERIFY | Run `m9l-411a46d3a3c5f7207fac`, read-only, no reprocessing: 36/36 manifest files, 9/9 inputs, 3/3 counties (boundary archive in every county lineage), 15/15 COGs, 3 reproductions × 38/38 identical, labels REGIONAL / PROVISIONAL / UNVALIDATED, 0 probability / class / threshold keys | `m9-landslide/r2-20-*`, `r2-21-*` | as stated | **PASS** |
| R2-M9-TESTS | landslide processing 62; ingest 104; twin API 12; frontend 21 (published-tree export for the twin runs) | `m9-landslide/r2-30-*`, `r2-46-*`, `r2-47-*`, `r2-61-*` | 0 failed, 0 skipped | **PASS** (on the published tree; the shared-tree runs `r2-43/44` errored in setup on an interim `0027`, since fixed) |
| R2-M9-STANDING | Standing Twin DB re-read | — | cluster down after a host reboot; not started | **NOT RUN** (state carried: v25, 0025 applied, 0 M9 products / coverage / generations, no county geography) |
| R2-M9-VALID | Independent validation | — | no licensed inventory, no approved protocol | **BLOCKED** |
| R2-C9 | Production-grid test corrected; 39/39 ops; 273/273 Staff refusals; OD-29 / OD-30 app + DB | `wp-c9/r2-c9ops-01…06` | 6+6, 175+175, 160, 37 | **PASS** |
| R2-C9-UI | Mocked seller console; tsc; browser journeys (real stack) | `wp-c9/r2-c9ops-07…14` | 1042/1042; 0 errors; 27/27 across attempts 3 and 5 | **PASS WITH LIMITATIONS** (two intermittent failures unexplained) |
| R2-M10-BE | Dam-internal C4 at every layer; Owner-decision-gated C4 access / generalisation; multi-source reconciliation (7 scenarios); 20-source catalogue × 19 fields; 15/15 coverage states; six routes; migration 25→27 (`0027` forward-only, `0026` unchanged) | `m10-infrastructure/r2-01-contract-sources`, `r2-02-…`, `r2-03-api`, `r2-04-neighbour-modules`, `r2-coverage-15.json`, `r2-access-matrix.json` | 105 / 72 / 15 / 222, 0 skipped | **PASS** (synthetic only) |
| R2-M10-PERF | 30,000 synthetic assets, 15 public reads after warm-up, 8 audited | `m10-infrastructure/r2-be-*` | medians −7 % … +14 %; generalised cells **+138 %**; ingest +77 % | **NOT VERIFIED** — host not comparable; generalised-cell regression real (Owner-key check twice per query) |
| R2-M10-FE | Infrastructure layers in the Twin workspace; C4 withheld; bridges first-class; 15-cell coverage | `m10-infrastructure/r2-frontend-10/11/12` | tsc 0; vitest 436/436; headless Chromium 2/2 (intercepted synthetic API) | **PASS WITH LIMITATIONS** (not against a live twin API) |
| R2-C10-AUTH | One financial authority at app + DB; 13 mandatory direct-SQL refusals; positive TEST-ONLY paths; app = DB (12/12 cases); Owner-decision forgery refused; key revocation; e2b7e038-shape upgrade | `wp-c10/r2-c10-authority-postgres-final` | 43/43, 0 skipped, real `commerce_app` | **PASS** |
| R2-C10-SUITES | Financial suites SQLite; PostgreSQL mode; pins | `wp-c10/r2-c10-financial-sqlite-try1`, `r2-c10-suites-postgres`, `r2-c10-pins-rerun`, `r2-c10-pool-leak-rerun` | 22/22; 76/76; 65+1 after one environmental timeout | **PASS** |
| R2-C10-INT | Commerce dispatcher → real Weespas consumer, 151 injected transport failures | `wp-c10/r2-integration-*` | 6/6 × 4 runs | **PASS WITH LIMITATIONS** (in-process transport; Weespas DB not under its restricted role) |
| R2-C10-RCPT-UI | Customer receipt screen | `wp-c10/r2-receipt-ui-*` | 100/100 mocked; browser **BLOCKED** (no authority can exist in e2e) | **PASS WITH LIMITATIONS** |
| R2-FULL | Full Commerce PostgreSQL, Weespas, Weespas-PostgreSQL, Twin suites | — | host memory (≈ 4 GB, shared) | **NOT RUN** |

Not applied anywhere real: Twin `0026`/`0027`, the Commerce C9/C10 upgrade. Outstanding Owner decisions: owner
decision register, "Update — 2026-12-15 (second engineering pass)".

## 15. Round 3 on `8199009` (2026-12-16) — C10 integration, three-county seed, M11 geography, WP-C11

Working tree after `8199009` ("Promote C10, M11 and WP-C11 implementation"), **uncommitted**. Engineering
verification only — not Owner acceptance; synthetic data proves no real-world accuracy, occupancy, revenue or rating.
Evidence root: `~/.local/share/pe-evidence/2026-12-16-r3/` (lead, seed, m11, c10, wp-c11). Other `2026-12-16*`
evidence directories (`2026-12-16-c10-m11`, `2026-12-16b-seed-m11-c11`) were not written by this round. Host: WSL2,
8 CPU, ~5 GB available; sustained external load 10–18 outside this account's view during most runs. Disposable
PostgreSQL 14.24 + PostGIS for every database test; standing `127.0.0.1:5433` read-only only.

**Starting conditions** (`lead/starting-conditions.txt`): the full M4 run directory no longer exists (read by M5.1 on
2026-12-02 and M6 on 2026-12-04; removed since); the M6 tiles (manifest `ddeffce9…0ecd`, tileset `c45cd6e5…5216`,
both re-hashed) hold all 4,563,860 candidates and 1,018 source-reported heights; 0 admitted `wsp_id`; standing
Commerce lacks the C10 upgrade. Full-scale M5.2 registration is BLOCKED (needs the run).

| ID | Scope | Evidence | Result | Status |
|---|---|---|---|---|
| R3-C10-XS | Running-services receipt path (separate Commerce API, 2 dispatchers, fault proxy, Weespas API; loopback-only netns) | `c10/xs-netns-2` | 5/5; 118 injected failures recovered; 48 sales → 48 receipts, ≤ 1 notification each | **PASS** |
| R3-C10-SUITES | 13 C10 / financial / receipt files | `c10/c10-suite-{sqlite,postgres}` | 110/110 and 110/110, 0 skipped | **PASS** |
| R3-COMMERCE-COMBINED | 27 Commerce files on the merged tree (C10, discovery, pins, tenancy, migrations, governance) | `lead/final-commerce-combined` (+ `final-commerce-env-rerun`) | 367 passed; `test_tenant_isolation_api` setup error (Redis denylist timeout, failed closed) → 4/4 on rerun; 1 failure, below | **PASS WITH LIMITATIONS** |
| R3-POOL | `test_no_context_leaks_across_2000_…` | `lead/final-pool-leak-quiet`, `final-commerce-env-rerun` | 606–1,204 of 2,400 transactions completed before 30 s pool-checkout timeouts under external load; leak invariants 0 / 0 / 0 in every run; the test uses neither changed code path; 2,400/2,400 on 2026-12-15 (quieter host) | **FAIL (environmental) — NOT VERIFIED this round** |
| R3-TENANCY | Teardown masking fix (aborted / pending-rollback transaction rolled back on unbind) | `lead/lead-tenancy-refusal-r3` | 23/23 | **PASS** |
| R3-JIT | Commerce connections `jit=off` (5–11 s JIT per RLS query found by the seed run) | `lead/lead-db-jit-r2` | 3/3 | **PASS** |
| R3-MIGRATION-PIN | `owner_decisions` missing from the pre-M7 exclusion list (baseline defect) | `lead/lead-business-migration` | 7/7 | **PASS** |
| R3-SEED-TESTS | Seeder: NDC 199 allocator, M6-tile location source, data contract, listings/orders/simulated sales via APIs, retention, resume, refusals | `seed/seed-tests-r3b` | 28/28, 0 skipped | **PASS** |
| R3-SEED-PLACEMENT | 5,000 points vs genuine M4 footprints (M6 tiles) and ADM1 counties | `seed/volume-default-r3b-*` | 4,501 candidates; 5,000 points; 0 rejected / outside footprint / outside county; 499 shared; 0 `wsp_id`; 0 identity references | **PASS** |
| R3-SEED-VOLUME | Default profile | `seed/volume-default-r3a*` (readings; manifest lost), `r3b-capture-live1.json` (exact) | exact: 36,000 accounts, 1,000 businesses, 5,000 mapped shops + placements, 1,908 Manager memberships (stopped); r3a readings: Staff ≈ 10,000, listings 25,000, orders ≈ 4,600 | **FAIL against target** — orders, fulfilment, simulated sales not reached at volume (proven at test scale only) |
| R3-M11 | Candidate geometry from M6 tiles, per-product quality, source heights, DSM-as-surface | `m11/m11-r1`, `m11-real-*-r1` | 102/102; census 4,563,860 / 1,018 = manifest; 1,018 shadows computed (indicative height, not_verified identity) | **PASS WITH LIMITATIONS** (no real-world accuracy) |
| R3-WP-C11 | Weespas-minted scoped Commerce token, fail-closed identity, cache, markers, ratings by provenance | `wp-c11/wc11-*` | Commerce 169/169 (PG) and 165/165 (SQLite); Weespas 77/77; Twin 4/4; Twin frontend 124/124; Weespas frontend 13/13 | **PASS** |
| R3-LIVE | Live full-stack browser journey (real Weespas, Commerce, Twin processes; headless Chromium) | `wp-c11/live-iter-6` | 12/12; 14 real points PASS; genuine marker / popup DATA-BLOCKED in all three counties; positive markers only in TEST-FIXTURE runs | **PASS WITH LIMITATIONS** |
| R3-COMBINED-TWIN | M11 + discovery admission + neighbours on the merged tree | `lead/final-twin-combined-r3` | 237/237 | **PASS** |
| R3-COMBINED-FE | Twin frontend (tsc + vitest), Weespas frontend (tsc + 3 files) | `lead/final-twin-frontend`, `final-weespas-frontend` | 500/500; 18/18 | **PASS** |
| R3-PERF | P-07 / P-08 with markers | — | no reference hardware | **NOT RUN** |
| R3-STANDING-SEED | Apply the seed to the standing databases | `seed/standing-dry-run-r3.json` | blocked: no Weespas / migrator credential; C10 upgrade unapplied; contract tables absent; no counties in the standing twin | **BLOCKED — NEEDS OWNER DECISION** |
