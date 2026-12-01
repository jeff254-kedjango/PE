# M5.1c — verification closure

Status: **OPEN (NOT COMPLETE).** State after selection, 2026-12-01: §6.2 and §6.3, and the
[acceptance register §3](../engineering-acceptance-register.md#3-m51c--verification-closure). The text from here to §6
is the Stage I record of 2026-11-28 and is kept as written.

Stage I (implementation and evidence hardening) is done on top of
`85bfbad8c62d0ef458912cae647d4803ebc0c3d6`. The representative importer comparison (D1–D8) and the concurrency
comparison (E1–E4) have **not** been measured. They stay NOT VERIFIED until Stage II has run them serially, with this
trajectory alone on the host (§6). `full_scale_three_county_import` is NOT VERIFIED, as a separate gate.

The evidence lives in the ignored directory `.ci-work/m5-1c/`. Every gate status in `acceptance.json` and
`acceptance-report.md` is computed by `.ci-work/m5-1c/scripts/build_acceptance.py` from the evidence file it names.
None of the statuses is typed in by hand. The original A1–F2 contract is reproduced verbatim in
`.ci-work/m5-1c/contract/m5-1c-original-acceptance-contract.md`.

## 1. What M5.1b changed, and how it is verified

The importer and database changes of M5.1b are listed in [11 §12](../11-m5-1-identity-foundation.md#12-m51b-hardening).
They are verified by these checks, each of which is rerun on the final Stage I tree:

| Check | Gates | Command | Evidence |
|---|---|---|---|
| OSM relations 74/76 at 1e-7° and 1e-4°, measured independently of the production code | A1, A2 | `.ci-work/m5-1c/scripts/osm_74_76_investigation.py` | `osm/osm-74-76-geometry.{json,md}`, `osm/provenance.json` |
| The two targeted regression tests | A3 | `pytest tests/test_inventory.py -k …` | `osm/osm-targeted.{junit.xml,log}` |
| Full Twin suite, with the test floor enforced | B1–B3 | `bash ci/test-backend.sh twin` | `twin-ci/run2/` |
| 3 fresh installations and 3 upgrades, 26 probes each, 150 ledger identities preserved per upgrade | C1–C3 | `dev/m5/migration_acceptance.py` | `migration/` |
| 131 security probes and a 45 × 4 privilege matrix | C4 | `dev/m5/security_acceptance.py` | `security/` |

Every PostgreSQL instance is a disposable PG14 cluster created under the evidence directory and removed afterwards.
No live or production database is used.

## 2. Comparison harness (`dev/m5/compare_import.py`)

The harness compares baseline `e56e2e9` (M5.1a) with the candidate on the representative input. These are the
guarantees Stage I added; each has a regression test in `twin/tests/test_identity_hardening.py`
(`test_m5_1c_closure_*`), and each of those tests failed on `85bfbad` before the fix
(`.ci-work/m5-1c/logs/closure-tests-red-on-85bfbad.log`).

| Guarantee | Mechanism |
|---|---|
| Content identity, not only paths | Each file is digested as `sha256(git mode \0 bytes)`. Modes 100644 / 100755 / 120000 are covered, so the executable bit and symlink targets count. The tree digest also has an implementation-only variant that excludes `docs/` and `*.md`. |
| Baseline is the commit | The baseline is built with `git archive <40-hex>` into a fresh directory. |
| Candidate is the working tree | The candidate is the tracked files plus non-ignored untracked files. It is fail-closed: a symlink that leaves the tree is refused, and so is a submodule (gitlink). Generated artefacts, datasets, databases and logs are excluded by named rules, and every exclusion is recorded. |
| What each process executed | Each importer child reports `PE.__path__` and the path and SHA-256 of every loaded `PE` module, plus its interpreter, environment and library versions. Any difference from the snapshot fails the run: a wrong `sys.path` or a module from another tree is refused. |
| Snapshots stay fixed | Both snapshots are re-verified before every unit and once at the end. |
| Equivalent databases | Before any importer starts, each fresh database must be at the expected schema version with all 43 checked tables (identity tables and staging) empty. |
| Fixed thresholds | The 0.15 relative-range limit and the ratio budgets are constants; no option relaxes them. |
| Clean up on error, timeout and interruption | Units run in their own session with a 4-hour timeout. On SIGTERM, SIGHUP or SIGINT the harness kills the unit's process group, stops the cluster, removes the snapshots, writes `interrupted-wN.json` (NOT VERIFIED) and exits 130. A remnant left by SIGKILL is swept at the next start, but only if no live process references it. |

The harness was tested end to end on the artificial 1,500-candidate fixture with two importers
(`.ci-work/m5-1c/harness-test/`, labelled **HARNESS TEST ONLY**). That run passed 42/42 origin and content checks and
30 snapshot verifications, and its initial-state check passed. The extension batch was triggered, and the run ended
NOT VERIFIED on variability, as it should on a shared host. Cleanup left nothing behind. It is **not** acceptance
evidence.

## 3. The interrupted W1 run

The only start of the representative 1-importer comparison (2026-11-28, about 15:02 EAT) was the baseline warm-up.
It stopped after 15 of 27 datasets. The evidence is preserved in `.ci-work/m5-1c/w1-interruption/`:

- postmaster pid 10976 is no longer alive;
- the PostgreSQL log has no shutdown or FATAL line;
- the importer's stdout is empty, and its stderr was last written at 15:04:42.

**Root cause:** the whole process tree was killed when the agent session that started it ended. This was not an
importer or harness error, and no measured run was produced. The harness changes in §2 address it: a signal now
leaves a NOT VERIFIED record and a clean host, and a SIGKILL remnant is swept next time. The leftover data directory
of that cluster (about 3 GB, under `.ci-work/m5-1c/benchmark/work/pg/`) belongs to this trajectory. It will be swept
by the first Stage II start.

## 4. Provenance of the representative workload

`dev/m5/workload_provenance.py` hashes the files and compares the manifests without writing anything. Its report is
`.ci-work/m5-1c/workload/workload-provenance.json`, with status **PASS**:

1. **Acquisition** `~/.local/share/pe-m4-building-inventory/`: 10 of 10 files match their recorded size and SHA-256,
   3,584,802,911 bytes in total.
2. **M4 run** `m4run-315a9a014dfc261d` (manifest `5a05aad3…fdfc`): all 17 raw inputs equal the acquired files, and
   every output equals its manifest.
3. **Sample** `m4run-315a9a014dfc261d+sample-c4d530ac34c0` (manifest `cf8d086a…6e29`): it names that run and that
   manifest SHA-256 as its parent, and carries the parent's raw inputs unchanged. Every output equals its manifest,
   and each import loads 2,288,771 rows.

The sample is the established M5.1 representative input ([ingestion-and-accounting.md §1.1](ingestion-and-accounting.md)).
It covers all three counties and every source combination, but it is not the full-scale import.

## 5. Status at the end of Stage I

| Gates | Status | Basis |
|---|---|---|
| A1–A3 | see `acceptance-report.md` | rerun on the final tree |
| B1–B3 | see `acceptance-report.md` | `twin-ci/run2/`; floor raised from 332 to 341, never lowered |
| C1–C4 | see `acceptance-report.md` | `migration/`, `security/`, rerun on the final tree |
| D1–D8, E1–E4 | **NOT VERIFIED** | not run in Stage I, by instruction |
| F1, F2 | **NOT VERIFIED** | complete only once the Stage II reports exist |

## 6. Stage II: the serial performance runs

Prerequisites:

- No other trajectory and no other benchmark is running on the host.
- `git -C /home/christinendungu/src/PE status` shows the Stage I tree. The candidate digest is recorded in each report
  and compared by `build_acceptance.py`.
- The sample and the M4 run are present. Rerun `dev/m5/workload_provenance.py` first; it must exit 0.
- Enough free disk under `.ci-work/`: the interrupted W1 cluster held about 3 GB after 15 of 27 datasets, so allow at least 25 GB for 4 concurrent databases.
- The runs are started from a terminal that outlives the agent session (for example `nohup` or `tmux`), so that the
  W1 failure cannot recur.

Commands, run one after another and never in parallel. `dev/m5/stage2_chain.sh` runs exactly this loop after its
preflight, detached from the terminal (the earlier `.ci-work/m5-1c/scripts/bench_chain.sh` exists only in the checkout
that created it):

```sh
cd /tmp
for N in 1 2 4; do
  env -u PYTHONPATH /home/christinendungu/src/PE/.ci-work/venvs/twin/bin/python \
    /home/christinendungu/src/PE/dev/m5/compare_import.py \
    --run-dir ~/.local/share/pe-m5-identity/b12d2391/sample-120k \
    --baseline-rev e56e2e9ad9d1c3e47566028e85d9a0845692ee8e \
    --out /home/christinendungu/src/PE/.ci-work/m5-1c/benchmark --workers $N
  echo "level $N exit $?"
done
```

Exit status: 0 PASS, 1 FAIL, 3 NOT VERIFIED, 130 interrupted. Each level runs one warm-up per variant, then the rounds
b,c / c,b / b,c. If the relative range of throughput or wall time exceeds 15 %, one extension batch c,b / b,c / c,b
follows, and the result is computed over all valid runs. If the range is still above 15 %, the level is NOT VERIFIED.

Each level must leave:

- `benchmark/import-comparison-wN.{json,md}`;
- `benchmark/runs-wN/` with at least 6 measured records (plus the extension batch, if run) and per-process origin files;
- `benchmark/source-identity.json`.

Then set `STAGE = "II"` in `.ci-work/m5-1c/scripts/build_acceptance.py` and run it. M5.1c is COMPLETE only if every
A1–F2 gate is then PASS.

### 6.1 State on 2026-12-01, and what must be settled before the runs

Read-only inspection from a clean checkout of `b5f6e46`; no benchmark was started (the host was shared with a second
engineering session, load average 6–20).

1. **The evidence directory is per checkout.** `.ci-work/m5-1c/` (the original acceptance contract, the Stage I
   evidence, `build_acceptance.py`, `bench_chain.sh`) is ignored by Git and exists only in the checkout that produced
   it. A fresh checkout or another session has none of it. Until the contract and `build_acceptance.py` are kept
   somewhere every checkout can read (a tracked copy is recommended), the gate-by-gate status can be computed only
   in the original checkout. The chain itself is now tracked: `dev/m5/stage2_chain.sh` (`--preflight` runs the
   checks only).
2. **The candidate is no longer the Stage I tree.** The harness measures the working tree. Stage I was recorded on
   top of `85bfbad`; `main` is now `b5f6e46` (M5.2 Workstream 1 and later), and `twin/identity/` differs from the
   Stage I tree in 13 files (`git diff --stat fe86151 HEAD -- twin/identity`), including `importer.py` and
   `datasets.py`; this change adds migration `0012` to the candidate as well. A Stage II run
   from today's tree therefore records a different candidate digest from the one in the Stage I reports, and
   `build_acceptance.py` compares the two. Either Stage II is measured on the **integrated** tree and the Stage I
   checks (A1–C4) are rerun on that same tree, or Stage II is measured on the Stage I tree (`fe86151`) in a separate
   checkout. The first is recommended: it is the implementation that will be kept. The choice is recorded before the
   run, not after it.
3. **Workload provenance: PASS** on 2026-12-01 (`dev/m5/workload_provenance.py`): 10 of 10 acquisition files
   (3 584 802 911 bytes), 17 of 17 raw inputs of the M4 run, the sample's parent run and manifest
   (`cf8d086a…6e29`), 2 288 771 rows per import.
4. **`pgrep` cannot see another session** on this host (separate PID namespaces and `/tmp`). `compare_import.py`
   now takes a host lock for a measured run (no `--import-arg`) and is refused (exit 75) while another measured run,
   or a disk-heavy suite of the same session, holds it (`dev/m5/host_lock.py`; tests
   `test_two_measured_runs_never_share_the_host…`, `test_a_measured_comparison_and_a_full_scale_import_are_refused…`).
   The thresholds, the run design and the reports are unchanged.

D1–D8, E1–E4, F1 and F2 remain **NOT VERIFIED**. Nothing was measured in this inspection.

### 6.2 After selection (2026-12-01): Stage I checks rerun on the integrated tree

Results, commands and evidence paths are in the
[engineering acceptance register §3](../engineering-acceptance-register.md#3-m51c--verification-closure). In short:

| Check | Gate group | On the integrated tree |
|---|---|---|
| Independent measurement of OSM relations 74 / 76 at 1e-7° and 1e-4° | A1, A2 | the original script is lost; the tracked reconstruction `dev/m5/osm_74_76_check.py` agrees with the documented outcome at both grids |
| The two targeted regression tests | A3 | pass (inside the full suite) |
| Full twin suite with the floor | B1–B3 | 584 tests, 584 passed, 0 skipped |
| Migration acceptance: 3 fresh installs, 3 upgrades | C1–C3 | **failed as written**, then passes after the tool was corrected — see below |
| Security acceptance | C4 | 131 probes, 0 failed; privilege matrix 48 objects × 4 roles, 0 mismatches |

Three things a reader must not miss:

1. **The acceptance contract, `build_acceptance.py` and the Stage I evidence no longer exist** (they were in the
   ignored `.ci-work/m5-1c/` of an earlier checkout; neither the Linux filesystem nor the Windows profile has a
   copy). The table above reports *checks*. Whether an individual lettered gate is met in the contract's own words,
   and F1 / F2, cannot be established until the contract is restored. Nothing is inferred in its place.
2. **The migration acceptance failed on the integrated tree as it was written.** It allowed exactly one re-created
   definition and two new reference rows on an upgrade. Migration `0011` (rainfall providers, added after Stage I)
   re-creates `raster_asset.storage_area` as a superset and adds two `data_source` rows; the tool had not been
   updated (the twin tests had). The failing run is kept. The tool now verifies each documented widening — the new
   `CHECK` must still allow every value the old one allowed — and that every pre-existing reference row is
   unchanged, instead of counting. This is a change to a Stage I check, made in the open: what it accepts is exactly
   the two widenings their migrations document, and anything else still fails.
3. **The security acceptance covers `twin_owner`, `twin_worker`, `twin_api` and `twin_backup`.** `twin_reviewer`
   (added by M5.2) is not in that tool; its privileges are covered by the twin suite
   (`test_database_privilege_boundary.py`, `test_dwelling_access_matrix.py`). The object count of its matrix is now
   48 (it was 45 on the Stage I tree).

The runs' evidence is kept outside the checkout (`~/.local/share/pe-evidence/engineering-phase-2026-12-01/m5-1c/`).
Both acceptance tools need a **short** `--out` path: the disposable cluster's Unix socket lives under it, and a long
path makes `pg_ctl start` fail before any check runs (seen on the first attempt; not a check failure).

### 6.3 Stage II after selection

Run from a **clean clone of one commit**, so that the measured candidate is exactly a commit and later documentation
commits do not change it between levels: `M5_PY=<main checkout>/.ci-work/venvs/twin/bin/python
M5_STAGE2_OUT=<short path> bash <clone>/dev/m5/stage2_chain.sh`. Status and measurements: register §3.3.

An agent session cannot keep the chain alive beyond its own end: `setsid` / `nohup` do not escape the session's
sandbox (the processes of the previous session were stopped with it). A run that must outlive a session is started
from the owner's own terminal (`tmux`).

## 7. Limits

- This is a developer machine (WSL2, 8 logical CPUs, 7.65 GB RAM, shared). Results are DEV evidence, never SRV-REF.
- The concurrency levels run N independent importers, each with its own database on one cluster. They do not measure
  contention on a single database.
- No full-scale three-county import was run or claimed.
