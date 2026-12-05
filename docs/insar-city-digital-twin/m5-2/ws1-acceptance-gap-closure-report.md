# M5.2 WS1 — Acceptance Gap Remediation and Evidence Closure Report

> **Reader's note, 2026-12-04.** This is a historical report and is left as written. Where it says that D-1 or D-2 are open, that no admission policy or validation row is installed, or that automatic matching does not exist: **D-1 — APPROVED, 4 December 2026**, **D-2 — APPROVED, 4 December 2026**, **D-3 — DEFERRED**; migration `0015` installs the policies, the authorisation and the automatic mode ([12 §14](../12-m5-2-identity-operations.md#14-owner-decisions-d-1-and-d-2-2026-12-04)).

Repository PE / Weespas · milestone M5.2, Workstream 1 · 2026-11-29 · status: **pending working-tree changes, not
committed** (nothing staged, stashed, committed or pushed by this work; the promoted implementation stays staged as
it was found).

Evidence lives under the ignored directory `.ci-work/m5-2/ws1-gap-closure/` (below: `EV/`) — raw logs, JUnit and
Playwright reports, scanner reports, per-run records, scripts. Earlier evidence that this report relies on stays
where it was produced (`.ci-work/m5-2/ws1/`, `.ci-work/m5-2/ws1b/`, `.ci-work/m5-2/ws1b-closure/`) and was not
modified. No credential, token or secret value appears in this report or in `EV/`.

---

## A. Executive summary

**Starting position.** The promoted Trajectory A implementation of M5.2 WS1 (commit `cc001a7` plus 19 staged files)
was present and complete. The previous evaluation left five gaps open — repository-wide security scans failing, an
unexplained native crash (exit 139) in the M3 QA step, no comparable performance assessment and no approved
performance target, no real-world matching accuracy, open owner decisions on exposure — and one historical browser
E2E failure to keep visible.

**Work performed and main findings.**

1. *Security.* The scanners were run on five revisions so that every finding is attributed to the revision that
   introduced it. Two claims of the earlier reports were **wrong** and are corrected here: WS1.a **did** introduce
   three CRITICAL (dev-only) dependency advisories — `vitest 1.6.1`, `tinypool 0.8.4` — into the twin web client's
   lock; the dependency gate did not see them because it matched advisories on package / version / ID but not on the
   lock they are in. Remediated (vitest 4.1 / vite 6.4 plus patch updates: every dev-only advisory of that lock is
   gone), and the gate is now lock-aware (replay: it would have blocked them). The two secret-scan findings are
   verified false positives that predate WS1 — recorded with evidence; the secret gate now passes. All 82 bandit
   pairs above the ratchet are pre-WS1 (M2 – M5.1); the 120 MEDIUM findings outside `dev/` were reviewed one by one:
   108 false positives, 12 low risk, 0 real risk. The dependency gate still **fails**, on a newly published HIGH
   advisory against Weespas `pillow` (not WS1). The exposure review found that WS1.a gave the twin API **the commerce
   service's port** (8003) — fixed (8005) — and two gaps in the API's start-up credential check — fixed and tested.
2. *M3 QA crash.* The crash happened in **test 28** of 58 (the previous report named the wrong test class). A
   48-execution stability campaign in fresh processes (incl. Python's debug memory checks) passed every time: the crash
   is **NOT REPRODUCED UNDER TESTED CONDITIONS**; its root cause remains **unexplained**. The process loads no
   database driver; the only non-standard native code is GDAL 3.4.1 / PROJ / GEOS and NumPy. The CI step now prints
   the Python stack of every thread on a native crash.
3. *Performance.* A paired WS1.a / WS1.b benchmark (10 measured rounds, alternating order, 1 / 5 / 20 concurrent
   callers, CPU / memory / PostgreSQL sampling) was run with both revisions verified by file hashes from inside the
   measuring process — §F. No approved target exists and no reference environment (SRV-REF) is available:
   **performance acceptance is BLOCKED**; targets are proposed, PENDING OWNER APPROVAL.
4. *Matching accuracy.* No approved real-world labelled dataset exists (searched; recorded). Real-world accuracy stays
   **NOT VERIFIED**; a ground-truth acquisition and labelling plan with quantified sample sizes is provided.
5. *Exposure and owner decisions.* Every endpoint was traced through authentication, authorisation and database
   access; repository configuration is distinguished from the (unverifiable) deployed state; an owner decision
   register (OD-1 … OD-12) is provided. Nothing is authorised.
6. *Browser E2E history.* The first failures are kept beside the later results; the session-ended test, which
   failed intermittently in the WS1.b closure, was found to have **two successive test defects** and is now
   race-free (§I).

**Remaining blockers.** Owner decisions (D-1 … D-4, D-11, OD-1 … OD-12); an approved real-world reference sample;
SRV-REF; the Weespas `pillow` upgrade; the bandit ratchet (inherited debt, not regenerated); the unexplained M3 crash.

---

## B. Baseline and provenance

| Item | Value |
|---|---|
| Starting commit (HEAD) | `cc001a77d71ad1dbef80e5a9f33a3bdd1c37e9a5` — "feat(identity): harden M5.2 WS1 identity operations" |
| Branch / worktrees | `main`; one worktree (`/home/christinendungu/src/PE`) |
| WS1.a reference | `00525e129891497f67146f86ddf0bd493ef26083` |
| Pre-WS1 (M5.1c) | `fe86151951f84fef8f09b12dcc3f9b8b6e887858` |
| Working tree at start | 19 files staged (the promoted Trajectory A changes), 0 unstaged, 0 untracked, 0 stash entries; index tree `2ba87023…` |
| Promoted implementation present | yes — every staged file listed with the SHA-256 of its index blob in `EV/evidence/00-starting-baseline.txt`; key changes spot-checked by content (start-up credential check, test-key isolation, exact backend termination, role matrix, synthetic generator / evaluation, verified performance driver, README sections) |
| Environment | Linux 6.6.87.2-microsoft-standard-WSL2, Intel i7-8665U × 8 logical CPUs, 7.6 GiB RAM, Python 3.10.12, PostgreSQL 14.24 + PostGIS 3.2.0 / GEOS 3.10.2 / PROJ 8.2.1, Node 22.23.2 |

Changes of this work are **unstaged** working-tree changes on top of the staged promoted implementation, so that
`git diff` shows exactly this work and `git diff --cached` exactly the promoted implementation.

---

## C. Initial gap inventory

| # | Gap (as handed over) | Provenance of the original finding |
|---|---|---|
| 1 | Repository-wide security scans failing (bandit, dependencies, secrets), classified "inherited" | WS1.b reports: `.ci-work/m5-2/ws1b/security-report.md`, `.ci-work/m5-2/ws1b-closure/security-report.md` (the classification was asserted from report history, not from per-revision scans) |
| 2 | M3 QA step exited 139 once; not reproduced in later repetitions; cause unexplained | `.ci-work/m5-2/ws1b/evidence/twin-ci-candidate-1/{steps.tsv, m3qa-unittest.log}`; kernel record in `.ci-work/m5-2/ws1b-closure/evidence/m3qa-exit139/kernel-and-symbols.txt` |
| 3 | No accepted service-performance target; no sufficiently comparable WS1.a / WS1.b assessment (a 1-run smoke only) | `.ci-work/m5-2/ws1b-closure/logs/performance-smoke.log` |
| 4 | Real-world matching accuracy NOT VERIFIED (synthetic evaluation only) | `12-m5-2-identity-operations.md` §12b |
| 5 | Owner decisions open; API exposure not authorised | `../m5-1/owner-decisions.md` D-1 … D-12 |
| 6 | First failed M5.2 browser E2E run(s) must stay in the record | §I |

---

## D. Security assurance

### D.1 Scanners, versions, commands

| Scanner | Version (pinned, SHA-256-verified by `ci/security.sh`) | What it scans |
|---|---|---|
| bandit | 1.9.4 (tools venv, `ci/constraints/tools.txt`) | Python of weespas, commerce, mobility, InSAR backend, twin, dev, ops (tests and e2e excluded), held to `ci/baselines/bandit.json` |
| ruff (E9, F63, F7, F82) | tools venv | same targets, ratchet `ci/baselines/ruff.json` |
| OSV-Scanner | 2.7.0 | every lock: `ci/constraints/*.txt`, every `package-lock.json`; gate `ci/scripts/vuln_gate.py` against `ci/security/vulnerability-baseline.json` |
| gitleaks | 8.30.1 | whole git history + the working tree; ignore file `.gitleaksignore` |
| actionlint, config checks | 1.7.12 | workflows, env templates, production pins, gate parity |

Commands: `bash ci/security.sh {sast|deps|secrets|config workflows}` (gate results, before and after);
`EV/scripts/scan_revisions.sh` (the same binaries and arguments on five revisions:
`af132e7` — when the baselines were recorded, `fe86151` — pre-WS1, `00525e1` — WS1.a, `cc001a7` — WS1.b, and the
candidate working tree); `EV/scripts/attribute_findings.py` (attribution, `EV/evidence/security-attribution.{md,json}`).

### D.2 Results before and after (gate exit codes)

| Gate (`ci/security.sh …`) | Before (promoted tree, start of this work) | After (candidate) | Notes |
|---|---|---|---|
| `sast` — bandit ratchet | **FAIL** (exit 1): 465 findings, 199 recorded, 82 (file, rule) pairs above the record, 0 HIGH | **FAIL** (exit 1): 465 findings, 82 pairs above, 0 HIGH | unchanged debt, all pre-WS1 (D.3); this work's two transient findings removed; baseline not regenerated |
| `sast` — ruff | PASS (0) | PASS (0) | |
| `deps` — OSV + vulnerability gate | **FAIL** (exit 1): 133 baselined; 3 new, 1 blocking (pillow HIGH); the three WS1.a CRITICALs **not detected** (lock-blind gate) | **FAIL** (exit 1): 129 advisories (was 136), 126 baselined (7 resolved entries removed), 4 new — 1 blocking (pillow HIGH, Weespas), 3 non-blocking (pillow MODERATE, tornado LOW, pytest MODERATE newly visible in the twin lock); the WS1.a CRITICALs **gone** | logs `EV/logs/security-before-deps.log`, `EV/logs/final-security-deps-2.log` |
| `secrets` — gitleaks history + working tree | **FAIL** (exit 1): 2 + 2 | **PASS** (exit 0) | verified false positives recorded with evidence |
| `config`, `workflows` | PASS (previous closure, same configuration) | **PASS** (every step) | |
| `ci/scripts/pipeline_jobs.py --check` | — | PASS: 15 jobs, 3 tiers | |

A repository-wide scan is **not** described as passing: `sast` and `deps` still exit 1.

### D.3 Attribution — inherited versus introduced (from per-revision scans, not from earlier reports)

| Revision | bandit findings (HIGH / MEDIUM / LOW) | OSV advisories, counted per lock |
|---|---|---|
| `af132e7` (baselines recorded) | 200 (1 / 12 / 187) | 196 |
| `fe86151` (pre-WS1) | 467 (2 / 171 / 294) | 197 |
| `00525e1` (WS1.a) | 467 (2 / 171 / 294) | 200 |
| `cc001a7` (WS1.b) | 465 (0 / 171 / 294) | 200 |
| candidate (end of this work) | 465 (0 / 171 / 294) | 177 |

- **Bandit.** Every (file, rule) pair above the recorded ratchet reached its current count at `fe86151`, i.e.
  **before WS1**. By the commit that added the file: M4 building inventory (`1f39115`, `4891bdc`) 96 findings; M5.1
  identity foundation (`e56e2e9`, `976be50`, `85bfbad`) 109; M3 (`ae48400`, `38915db`, `5bff617`) 24; M2 (`fb3242d`)
  9; production-readiness / disaster recovery (`3a5916a`, `4230c70`, `541f829`, `694fd0e`, `c3493b4`) 29. WS1.a added
  none; WS1.b removed the two HIGH (non-security hash uses declared `usedforsecurity=False`). This work's own first
  version of the benchmark added two LOW `try/except/pass` findings — replaced by counted handlers, so the candidate
  adds none.
- **Dependencies.** Three advisories were **introduced by WS1.a**, all in `InSAR-Final-main/frontend/package-lock.json`,
  all dev / test-time only: `vitest 1.6.1` GHSA-5xrq-8626-4rwp (CRITICAL: file read / execution while the Vitest UI
  server listens) and `tinypool 0.8.4` GHSA-5gmw-xhrv-c9v3, GHSA-85c8-ppgw-ccpr (CRITICAL: prototype-pollution gadgets
  to RCE through worker options). WS1.a's `package.json` added vitest and jsdom; the lock grew from 268 to 441
  packages. **Exploitability in this project:** low — CI and developers run `vitest run` (no UI server; `@vitest/ui`
  is not installed) and no untrusted input reaches tinypool options; but they are CRITICAL advisories that a gate is
  supposed to stop, and the earlier reports' statement that WS1 added none was false. One advisory (`pytest 8.3.4`,
  MODERATE) is pre-WS1 in `ci/constraints/twin.txt`. Everything else predates WS1.
- **Why the gate missed them.** `vuln_gate.py` keyed the baseline on (ecosystem, package, version, advisory). The
  same vitest / tinypool versions were already accepted for `weespas-frontend` (dev-only), so their arrival in a
  second lock was invisible. Replay of the old and the new gate on the per-revision scans
  (`EV/evidence/vuln-gate-replay/`): old gate — 1 blocking at `fe86151`, `00525e1` and `cc001a7` alike; lock-aware
  gate — 1 blocking at `fe86151`, **4 blocking** at `00525e1` and `cc001a7` (the three above plus pillow).
- **Secrets.** Both findings (`InSAR-Final-main/docs/DATASETS.md:570`, commit `92fe7d6`, 2026-11-09;
  `dev/scripts/download_m3_inputs.py:608`, commit `5bff617`, 2026-11-27) predate WS1 and are present at `fe86151`;
  `af132e7` had none.

### D.4 Remediation performed

| Finding | Remediation | Verification |
|---|---|---|
| vitest / tinypool CRITICAL (WS1.a) | `vitest` ^4.1.12 (no tinypool dependency), `vite` ^6.4.6 (vitest 4 requires vite ≥ 6); patch-level updates of the inherited dev-only `browserslist`, `nanoid`, `postcss`, `source-map-js`, `@babel/core`, `postcss-selector-parser`, `baseline-browser-mapping` | OSV on the new lock: 24 advisories → 1 (`maplibre-gl`, runtime, inherited, major upgrade); repository-wide 136 → 129 advisories, per lock 200 → 177; 0 introduced by WS1 remain; unit tests 45 / 45, type-check and production build pass; browser E2E §I |
| Gate blind to a vulnerable version entering another lock | `ci/scripts/vuln_gate.py`: an advisory accepted only for other locks is new — blocking at CRITICAL / HIGH — in a lock the baseline entry does not list | replay above |
| Secret-scan false positives (pre-WS1) | recorded in `.gitleaksignore` with the evidence the file's own rules require (commit, file, line, what the match is — by shape, the value not reproduced); `ci/security.sh` now scans the working-tree copy from inside it, so a finding's fingerprint is repository-relative (it began with a random `/tmp` directory, so no false positive could ever be recorded). The files scanned are unchanged | secret gate: FAIL (2 + 2) → PASS |
| Twin API default port 8003 = commerce's port since the initial import (`c6d44bd`, `dev/commerce-backend.sh`, the Weespas commerce client, monitoring probes) | 8005 (`twin/api/__main__.py`, `dev/twin-api.sh`, the Vite proxy, the commented gateway block) | e2e uses explicit ports; §I |
| Start-up credential check did not see a NOINHERIT membership in a writer role (SET ROLE path) or TEMPORARY rights | `twin/api/app.py: verify_credentials` refuses both | `test_the_api_refuses_database_credentials_that_are_not_what_the_role_model_says` extended (grant a NOINHERIT membership in `twin_worker` → refused, while the table-privilege query still shows no write; grant TEMPORARY → refused) |

### D.5 Findings still requiring action (dispositions)

| Finding | Severity | Introduced | Disposition |
|---|---|---|---|
| Weespas `pillow 12.3.0` GHSA-xcvg-w56q-r89m (heap overflow saving TIFF), newly published; joins 41 pillow advisories already accepted "pending upgrade" (fixed in 13.0.0) | HIGH (blocking) | not WS1 (Weespas lock, unchanged since `af132e7`) | **requires owner / Weespas action** (OD-9): pillow 13 upgrade; Weespas decodes user-uploaded images |
| Weespas `pillow` GHSA-wqgw-9xfh-qf2g, `tornado 6.5.10` GHSA-5cjw-f85j-cv6r | MODERATE / LOW (non-blocking) | not WS1 | same |
| Twin web client `maplibre-gl 4.7.1` GHSA-jrc7-96c5-q579 (XSS-sanitiser bypass) | CRITICAL, runtime | pre-WS1 (in the lock at `fe86151`), accepted in the baseline "PRIORITY: upgrade" | requires a major upgrade (6.4.1) of the map library — OD-9 |
| Bandit ratchet: 82 pairs above the baseline | 0 HIGH; 120 MEDIUM outside `dev/` reviewed — 108 false positives, 12 low risk, 0 real risk; LOW findings by category (subprocess with fixed argv, seeded `random`, `assert` in dev scripts, `try/except/pass`) | pre-WS1 | **baseline not regenerated** (that would accept 265 findings without review of the LOW ones); OD-10 |
| Unquoted Parquet column names in the M5.1 importer's diagnostics path (`twin/identity/importer.py:1045`, `datasets.load_select`, `twin/identity/sample.py:116`) | LOW (operator-supplied run directory; not reachable from the API) | M5.1 | proposed hardening: compare json_row datasets' columns with an allow-list or quote identifiers — not changed here (M5.1 import code) |

The full per-finding review (file, lines, rule, classification, reason) is in `EV/evidence/bandit-medium-review.md`.

---

## E. M3 QA stability

**Status: NOT REPRODUCED UNDER TESTED CONDITIONS. Root cause: unexplained. Not fixed.**

### E.1 The original failure

| Item | Value |
|---|---|
| Run | `ci/test-backend.sh twin` of the WS1.b review, 2026-11-28 23:32–23:33 UTC (02:32–02:33 local), step `m3qa-unittest`, `FAIL(139)` after 65 s (`EV/evidence/m3qa-stability/original-crash-steps.tsv`) |
| Command | `PYTHONPATH=$REPO/dev /usr/bin/python3 -m unittest discover -s $REPO/dev/m3qa/tests -t $REPO/dev` (system Python 3.10.12 with the Ubuntu GDAL bindings; no virtualenv) |
| Kernel record | `python3[19051]: segfault at 782f00000008 ip 0000559b07c2f60f sp 00007ffc3a677cf0 error 4 in python3.10[559b07b3e000+2b6000]` — a read of an unmapped address inside the interpreter binary |
| Faulting code | ELF offset `0x15e60f` in `/usr/bin/python3.10`, between the exported symbols `PyObject_GC_Del` and `_PyTuple_MaybeUntrack` — CPython's cyclic garbage collector (`Modules/gcmodule.c`) following a corrupted object pointer (`EV/evidence/m3qa-stability/original-crash-kernel-and-symbols.txt`) |
| Test executing | **test 28 of 58**: `TestExtentsAndHydrology.test_corrected_extents_pass_within_the_proposed_tolerance_only_with_owner_approval`. Derivation: the log shows 27 progress dots (2 + 2 + 1 + 1 + 21) between outputs that identify tests 3 and the three end-to-end decisions; the order of the 58 tests is fixed by discovery (`-v` run). The previous report named the CHIRPS re-crop class (tests 21–25) — that was wrong, and its 40 targeted repetitions ran a neighbouring workload |
| Crash diagnostics | none beyond the kernel line: no faulthandler (not enabled), core files go to WSL's crash handler (`|/wsl-capture-crash`), not accessible from the distribution |

### E.2 Investigation

- **Native code in the process** (`EV/evidence/m3qa-stability/process-native-libraries.txt`): GDAL 3.4.1 (`_gdal`,
  `_ogr`, `_osr`, `libgdal.so.30.0.1`) with PROJ 8.2.1, GEOS 3.10.2, libtiff, HDF5, netCDF, spatialite, poppler,
  xerces; NumPy 1.21.5; standard-library modules. **No database driver** (psycopg2, DuckDB, SQLAlchemy) and no other
  spatial binding (shapely, pyproj, fiona) is loaded — interaction with the database drivers is excluded for this
  process.
- **Concurrency.** The M3 QA code uses GDAL from several Python threads (`chirps_recrop` with a thread pool,
  `soil_native`, the QA phases); `geo.py` keeps PROJ objects per thread because they are not thread-safe; the
  fixture of tests 21–25 runs the re-crop with two worker threads shortly before test 28.
- **Object lifetime.** The code takes child geometries with `GetGeometryRef()` (e.g. `geo.polygonal`,
  `boundaries._interior_rings`) — references into a parent object, a classic source of use-after-free in the GDAL
  SWIG bindings when the parent is freed first. Reviewed paths keep the parent alive for the duration; no defect was
  found by reading. A garbage-collector crash is consistent with an object freed or overwritten by native code
  earlier and traversed later; it does not identify which.
- **Not a resource exhaustion** (that is SIGKILL, 137; ~5 GB were free). The original run overlapped other jobs on
  the host (a frontend CI run and security scans), i.e. different thread scheduling.
- **Not a WS1 regression.** `dev/m3qa/` and `dev/scripts/` are byte-identical in `00525e1`, `cc001a7` and the
  candidate; the process imports nothing of `twin/`.

### E.3 Stability campaign (this work)

`EV/scripts/m3qa_campaign.sh`; one line per execution in `EV/evidence/m3qa-stability/campaign.tsv` (exit code,
seconds, tests run, result, kernel segfaults logged during the run, start time); every log in `.../logs/`.

| Campaign | Workload | Fresh-process executions | Exit 0 | Other exits | Kernel segfaults during runs | Seconds (median, min–max) |
|---|---|---:|---:|---:|---:|---|
| F1 | test 28 alone, `-X faulthandler -v` | 20 | 20 | 0 | 0 | 32.8 (18.4–46.5) |
| F2 | the two classes around it (tests 21–34: the re-crop class with GDAL threads, then the class of test 28) | 20 | 20 | 0 | 0 | 43.2 (31.5–59.7) |
| FULL | the whole step exactly as CI runs it (58 tests) | 5 | 5 | 0 | 0 | 122.1 (119.2–138.7) |
| DEV | the whole step under `python3 -X dev` (PYTHONMALLOC=debug hooks: buffer under/overflow and use-after-free detection in Python's allocator; faulthandler) | 3 | 3 | 0 | 0 | 275.6 (157.2–292.3) |

No warning, debug-allocator report or fatal-error message appeared in the `-X dev` logs. Earlier repetitions
(previous stage, kept in `.ci-work/m5-2/ws1b-closure/evidence/m3qa-exit139/`): 5 full quiet runs, 2 full runs with
12 busy processes on 8 CPUs, 40 runs of the re-crop class with 8 busy processes — all exit 0 (the class repetitions
recorded a count only; their individual logs were not kept). The M3 QA step also passed inside every complete Twin
CI run since (§J).

### E.4 Outstanding root-cause questions

Which native object was corrupted; whether the fault is a GDAL 3.4.1 binding / threading defect (the most likely
class, not demonstrated) or something else; whether it recurs at a measurable rate under the original concurrent
load. **Remediation done:** the CI step now runs `python3 -X faulthandler -m unittest discover -v` — a recurrence
prints every thread's Python stack and the name of the running test; the outcome and coverage of the step are
unchanged. **Proposed (M3, owner decision OD-11):** core-dump capture on the CI host; a run of the step on a newer
GDAL; accept as a known intermittent risk meanwhile.

---

## F. Performance assessment

**Status: comparison PASS (completed, reproducible, both revisions verified); performance acceptance BLOCKED — no
approved target (all PROPOSED, PENDING OWNER APPROVAL, owner decision D-11 / OD-7) and no reference environment
(SRV-REF, 05 §1.2) on which an acceptance measurement could be made. A developer-machine result is never acceptance
evidence (05 §1.2).**

### F.1 References and how they were verified

| | WS1.a reference | WS1.b candidate |
|---|---|---|
| Code | `00525e129891497f67146f86ddf0bd493ef26083`, a separate shared clone detached at the commit (in scratch; this repository untouched) | `cc001a7` + the staged promoted changes + this work's unstaged changes (the working tree) |
| Schema in the measured database | version 9 (migrations 0001 – 0009) | version 10 (0001 – 0010) |
| Proof of identity | in every measured run the benchmark process reported the SHA-256 of the 39 / 40 identity, API, migration and role-model source files it actually loaded and the directory they came from; the driver compared them with `git show <commit>:<file>` (WS1.a) and with the working tree (candidate, hashed before and after the campaign): **20 / 20 runs verified**, revisions differ |
| Harness | byte-identical for both (`dev/m5/identity_ops_benchmark.py` of this tree copied over the reference's; SHA-256 `de9ffa70…`) |

The schemas differ by migration 0010 (five trigger functions re-defined, two triggers, one `asset_lineage` column with
its index). They do not invalidate the comparison: the same workload is driven through each revision's own code
and schema, as it would run in production; 0010's extra work (row locks, a version check per applied decision, an
order column) is part of what is measured.

### F.2 Method

| Item | Value |
|---|---|
| Command | `.ci-work/m5-2/ws1-gap-closure/scripts/run_performance.sh` → `dev/m5/identity_ops_compare.py --revision ws1a=00525e1 --warmup-runs 1 --runs 10 --buildings 800 --samples 150 --decisions 20 --hierarchy 50 --per-client 30 --decisions-per-caller 2` |
| Hardware / OS | Intel i7-8665U (4 cores / 8 threads, 1.9 GHz), 7.65 GB RAM, WSL2 kernel 6.6.87.2, virtual disk; the API, the worker, PostgreSQL and the load clients on the same machine; nothing else running (the campaign ran alone) |
| Runtime | Python 3.10.12, psycopg2 2.9.9, SQLAlchemy 2.0.23, DuckDB 1.5.6, FastAPI / uvicorn of `ci/constraints/twin.txt`; PostgreSQL 14.24, PostGIS 3.2.0, GEOS 3.10.2, PROJ 8.2.1 |
| Database configuration | a new disposable cluster per run; `fsync = on`, `synchronous_commit = on`, `full_page_writes = on`, `shared_buffers = 512MB`, `work_mem = 32MB`, `effective_cache_size = 4GB`, `max_wal_size = 4GB`, `autovacuum = on`; the production role model and migration runner |
| Dataset | SYNTHETIC, deterministic: 800 Google-like squares plus overlapping Microsoft-like outlines (every 4th shifted 1.5 m, every 20th 0.2 m) → 1 037 M4 candidates, 882 identities created + 153 held for review per run, 206 match proposals, 132 applied decisions, 50 buildings given units — identical in every run of both revisions |
| Warm-up | one complete run per revision, discarded; inside every run 30 requests per sequential endpoint and 5 per caller and workload discarded |
| Repetitions and order | 10 measured runs per revision in 10 rounds, the order alternating (a b, b a, a b, …) |
| Concurrency | 1, 5 and 20 closed-loop callers (no think time) per workload; 30 measured requests per caller |
| Metrics | throughput, p50 / p95 / p99 (nearest rank), error rate (any non-2xx or exception), CPU seconds and utilisation and peak RSS of the API, the worker, PostgreSQL (postmaster and all backends) and the clients, host CPU busy share, PostgreSQL commits, blocks read / hit, temporary bytes, buffers written, maximum active backends, backends waiting for a lock (sampled every 0.2 s) |
| Analysis | per metric: median and range per revision; **paired** change = median over rounds of (candidate − reference) / reference; "improvement" / "REGRESSION" only when the two ranges do not overlap |
| Evidence | `EV/evidence/performance/` (`comparison.{json,md}`, every run's `identity-ops-benchmark.json` and log, `report-tables.md`, `sweep-summary.md`, `cpu-per-request.md`); two stopped attempts kept and labelled (`performance-aborted-*`) |

### F.3 Results — operations (medians of 10 runs; paired change)

| Operation | WS1.a | WS1.b | Paired change | Verdict |
|---|---|---|---:|---|
| Matching run (candidate–identity and identity–identity proposals, 206 pairs) | 4.37 s | 0.34 s | −92 % | improvement (10 / 10 rounds) |
| Matching throughput | 47 pairs/s | 600 pairs/s | +1 170 % | improvement |
| Registration (create + replay) | 11.9 candidates/s | 11.9 candidates/s | −1 % | within variation |
| Reconciliation (the same records in another run) | 75.7 candidates/s | 82.7 candidates/s | +4 % | within variation |
| Decision end to end through the API (sequential) p50 / p95 | 171 / 198 ms | 180 / 216 ms | −0.3 % / +3 % | within variation |
| Decision applied by the worker (`same`) p50 / p95 | 74 / 135 ms | 80 / 149 ms | +10 % / +9 % | within variation (worse in 7 / 10 rounds) |
| Decision applied (`not_a_building`, `different`) p50 | 67 / 64 ms | 69 / 58 ms | +6 % / +2 % | within variation |
| Hierarchy writes (part, dwelling, parcel, link) p50 | 25 – 39 ms | 25 – 37 ms | −3 … +0.4 % | within variation |
| Hierarchy reads p50 | 2.1 ms | 1.4 ms | −8 … −10 % | within variation |
| Mixed spatial load (4 callers, 70 % point / 30 % bbox) | 59.6 req/s, p95 110 ms | 59.0 req/s, p95 114 ms | −1 % / +7 % | within variation |

Where the time goes (stage sampling, medians): **registration** is bound by commit latency, not computation — 2 278
transactions in 89 s with ~7 CPU-seconds in the registering process and ~7 in PostgreSQL (≈ 39 ms per commit on this
virtual disk; each identity is admitted in its own transaction by design). The WS1.a **matcher** spent 4.1
CPU-seconds in PostgreSQL per run on its quadratic identity–identity self-join (WS1.b: 0.09); at 1 500 buildings one
WS1.a run took about 20 minutes, which is why the first campaign attempt was stopped (`performance-aborted-1500-buildings/`).

### F.4 Results — concurrency (medians of 10 runs, WS1.a → WS1.b)

| workload | callers | throughput req/s WS1.a → WS1.b | p50 ms | p95 ms | p99 ms | errors (all rounds) |
|---|---:|---|---|---|---|---:|
| GET /v1/assets?lon&lat (point identify, 25 m) | 1 | 27 → 44 | 33 → 21 | 59 → 26 | 68 → 41 | 0 |
| GET /v1/assets?lon&lat (point identify, 25 m) | 5 | 85 → 83 | 55 → 57 | 92 → 86 | 108 → 108 | 0 |
| GET /v1/assets?lon&lat (point identify, 25 m) | 20 | 75 → 83 | 267 → 234 | 352 → 308 | 398 → 347 | 0 |
| GET /v1/assets?bbox (≈ 0.11 km²) | 1 | 24 → 23 | 38 → 38 | 76 → 80 | 81 → 103 | 0 |
| GET /v1/assets?bbox (≈ 0.11 km²) | 5 | 39 → 38 | 119 → 125 | 186 → 189 | 219 → 218 | 0 |
| GET /v1/assets?bbox (≈ 0.11 km²) | 20 | 39 → 38 | 506 → 521 | 627 → 648 | 685 → 717 | 0 |
| GET /v1/assets/{wsp_id} (identity registry read) | 1 | 43 → 41 | 20 → 23 | 34 → 33 | 35 → 36 | 0 |
| GET /v1/assets/{wsp_id} (identity registry read) | 5 | 100 → 96 | 49 → 50 | 66 → 67 | 74 → 76 | 0 |
| GET /v1/assets/{wsp_id} (identity registry read) | 20 | 98 → 97 | 201 → 201 | 257 → 262 | 291 → 297 | 0 |
| GET /v1/assets/{wsp_id}/xrefs (source references) | 1 | 42 → 43 | 22 → 19 | 32 → 34 | 36 → 37 | 0 |
| GET /v1/assets/{wsp_id}/xrefs (source references) | 5 | 94 → 93 | 51 → 50 | 75 → 72 | 96 → 96 | 0 |
| GET /v1/assets/{wsp_id}/xrefs (source references) | 20 | 96 → 95 | 206 → 205 | 268 → 270 | 292 → 304 | 0 |
| GET /v1/review-queue (page of 25) | 1 | 14 → 17 | 62 → 55 | 106 → 95 | 130 → 106 | 0 |
| GET /v1/review-queue (page of 25) | 5 | 41 → 39 | 119 → 122 | 161 → 161 | 192 → 201 | 0 |
| GET /v1/review-queue (page of 25) | 20 | 38 → 38 | 520 → 525 | 656 → 690 | 728 → 775 | 0 |
| GET /v1/match-proposals/{uid} (proposal evidence) | 1 | 20 → 22 | 53 → 41 | 63 → 62 | 68 → 67 | 0 |
| GET /v1/match-proposals/{uid} (proposal evidence) | 5 | 70 → 66 | 68 → 74 | 91 → 93 | 102 → 104 | 0 |
| GET /v1/match-proposals/{uid} (proposal evidence) | 20 | 55 → 55 | 357 → 360 | 456 → 458 | 544 → 508 | 0 |

| decisions through the API ('different') | callers | throughput /s WS1.a → WS1.b | p50 ms | p95 ms | p99 ms | applied (per round) | errors |
|---|---:|---|---|---|---|---|---:|
| POST /v1/match-proposals/{uid}/adjudications | 1 | 6.0 → 6.2 | 148.8 → 144.8 | 181.5 → 176.2 | 181.5 → 176.2 | 2 / 2 | 0 |
| POST /v1/match-proposals/{uid}/adjudications | 5 | 17.6 → 16.8 | 258.8 → 229.8 | 338.0 → 350.9 | 338.0 → 350.9 | 10 / 10 | 0 |
| POST /v1/match-proposals/{uid}/adjudications | 20 | 28.6 → 26.1 | 546.5 → 579.9 | 791.2 → 843.1 | 831.9 → 887.1 | 40 / 40 | 0 |

No request failed in any run (0 errors in 2 × 10 runs × 18 sweep stages and the decision stages). No backend waited
for a lock in any sampled moment of any stage, including 20 concurrent decision requests.

### F.5 Regressions investigated

The automatic verdicts flagged three resource metrics, all in the point-identify workload: API CPU utilisation at 1
and 5 callers (+67 %, +16 %, worse in 10 / 10 rounds) and PostgreSQL peak RSS at 1 caller (+2 %, ≈ 9 MB). Utilisation
is CPU-seconds per wall-second; WS1.b answers point lookups faster (1 caller: 44 vs 27 req/s, p95 26 vs 59 ms — the
index-supported prefilter WS1.b added), so it does more requests per second. Normalised per request
(`cpu-per-request.md`):

| workload | callers | API ms/req WS1.a | API ms/req WS1.b | paired Δ API | PostgreSQL ms/req WS1.a | PostgreSQL ms/req WS1.b | paired Δ PG | API+PG Δ |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| GET /v1/assets?lon&lat (point identify, 25 m) | 1 | 12.7 | 13.2 | +4 % | 21.7 | 4.3 | -81 % | -50 % |
| GET /v1/assets?lon&lat (point identify, 25 m) | 5 | 13.6 | 16.1 | +17 % | 21.0 | 4.4 | -80 % | -42 % |
| GET /v1/assets?lon&lat (point identify, 25 m) | 20 | 19.3 | 18.4 | -6 % | 26.0 | 4.7 | -82 % | -50 % |
| GET /v1/assets?bbox (≈ 0.11 km²) | 1 | 27.8 | 28.5 | +4 % | 11.0 | 10.5 | +9 % | +7 % |
| GET /v1/assets?bbox (≈ 0.11 km²) | 5 | 30.7 | 31.8 | +0 % | 11.9 | 12.6 | +8 % | +3 % |
| GET /v1/assets?bbox (≈ 0.11 km²) | 20 | 32.5 | 33.2 | +4 % | 10.7 | 11.4 | +8 % | +4 % |
| GET /v1/assets/{wsp_id} (identity registry read) | 1 | 10.5 | 11.7 | +7 % | 6.0 | 7.2 | +26 % | +13 % |
| GET /v1/assets/{wsp_id} (identity registry read) | 5 | 12.8 | 13.1 | +2 % | 4.6 | 4.4 | -5 % | +1 % |
| GET /v1/assets/{wsp_id} (identity registry read) | 20 | 13.5 | 13.5 | +3 % | 4.3 | 4.3 | +2 % | +4 % |
| GET /v1/assets/{wsp_id}/xrefs (source references) | 1 | 11.2 | 10.7 | -4 % | 6.3 | 5.7 | +1 % | -2 % |
| GET /v1/assets/{wsp_id}/xrefs (source references) | 5 | 13.6 | 13.9 | +0 % | 4.9 | 5.1 | +3 % | +1 % |
| GET /v1/assets/{wsp_id}/xrefs (source references) | 20 | 13.8 | 14.0 | +2 % | 4.6 | 4.9 | +4 % | +3 % |
| GET /v1/review-queue (page of 25) | 1 | 16.7 | 14.3 | -11 % | 57.5 | 50.2 | -11 % | -10 % |
| GET /v1/review-queue (page of 25) | 5 | 19.0 | 20.1 | +6 % | 63.4 | 67.7 | +5 % | +5 % |
| GET /v1/review-queue (page of 25) | 20 | 25.3 | 25.9 | +2 % | 65.2 | 65.3 | -0 % | +1 % |
| GET /v1/match-proposals/{uid} (proposal evidence) | 1 | 16.7 | 16.0 | -4 % | 23.7 | 23.2 | -6 % | -4 % |
| GET /v1/match-proposals/{uid} (proposal evidence) | 5 | 16.8 | 17.8 | +4 % | 18.0 | 19.3 | +5 % | +4 % |
| GET /v1/match-proposals/{uid} (proposal evidence) | 20 | 21.8 | 22.1 | +2 % | 19.0 | 19.0 | -0 % | -0 % |

Per point-identify request the API process uses +4 % / +17 % / −6 % CPU at 1 / 5 / 20 callers while PostgreSQL uses
80 – 82 % less; the total per request falls by 42 – 50 %. The +17 % at 5 callers (13.6 → 16.1 ms) is the only
per-request increase above the stage-to-stage resolution and is not seen at 1 or 20 callers; it is recorded, not
explained, and not material. The other workloads are within ± 11 % per request in both processes except one
single-caller registry read in PostgreSQL (+26 %, 6.0 → 7.2 ms, not seen at 5 or 20 callers). **No material
regression was found.**

### F.6 Proposed service-performance targets — PENDING OWNER APPROVAL

Documented basis: 05 §2 (P-01 – P-03, themselves PROPOSED / NOT MEASURED) and the measured workload. Deployment
assumption: SRV-REF (API host and PostGIS host, 8 vCPU / 32 GB each, NVMe), county-scale data (RD-2: 1.5 – 4 M
footprints; the real M4 run has 4.56 M candidates), the client in the same region with injected RTT.

| ID | Operation | Proposed target | Load | Consequence of missing it | DEV indication (not evidence) |
|---|---|---|---|---|---|
| T-1 (= P-01) | point identify and bbox lookup | P95 ≤ 250 ms, P99 ≤ 750 ms | P-02: 50 virtual users with 2 s think time, 25 req/s sustained | the map click / pan feels broken; P-06 (usable map ≤ 3 s) cannot be met | point at 5 callers ≈ 85 req/s, p95 86 ms; bbox at 5 callers ≈ 38 req/s, p95 189 ms — on 1 037 candidates, not county scale |
| T-2 (= P-03) | identity reads (asset, references, lineage, hierarchy) | P95 ≤ 300 ms, P99 ≤ 800 ms | as T-1 | detail panels lag; WS2 integrations (listings, shops) inherit the latency | p95 ≈ 67 – 75 ms at 5 callers |
| T-3 | reviewer reads (review queue, proposal evidence) | P95 ≤ 750 ms, P99 ≤ 1 500 ms | 20 concurrent reviewers (closed loop) | review throughput falls; reviewers abandon the queue | p95 ≈ 460 – 690 ms at 20 callers |
| T-4 | a reviewer's decision, POST until applied | P95 ≤ 2 s; 0 errors; ≥ 10 decisions/s with 20 reviewers | 20 concurrent reviewers, one worker | decisions answered 202 (pending) instead of applied; reviewers retry | p95 ≈ 0.84 s, 26 decisions/s at 20 callers |
| T-5 | registration of a real run | ≥ 55 candidates/s sustained (4.56 M candidates in ≤ 24 h) | one registrar, production storage | a full registration takes days; re-registration after a release blocks the queue | **11.9 candidates/s on this disk** — commit-bound; at that rate a full run would take ≈ 4.4 days; meeting T-5 needs ≈ 8 ms per commit (≈ 2.2 commits per candidate; NVMe-class storage) or batched admission (a design change, not proposed here) |
| T-6 | matching run of a real run | ≤ 2 h for 4.56 M candidates | one matcher | proposals are stale before review starts | 600 pairs/s on 206 pairs; county-scale behaviour unmeasured |
| T-7 | every API workload | error rate 0 % below the T-1 load; 503 (never 5xx without envelope) above it | — | silent failures | 0 errors in every run |

Single-process capacity observed on DEV: the API is one uvicorn process; its CPU saturates near one core (≈ 125 –
130 %) at 20 callers and throughput plateaus there (38 – 98 req/s by workload). Horizontal scaling (several API
processes) is a deployment decision; the measurements say one process will not carry a public launch.

**Not established here:** any target, any SRV-REF measurement, county-scale behaviour, open-model (arrival-rate)
load, network RTT, durability of results on production storage.

---

## G. Matching accuracy

**Real-world matching accuracy: NOT VERIFIED.** No suitable labelled real-world dataset exists. Search record:
`EV/evidence/real-labelled-data-search.txt` — no tracked file of labels / ground truth; no such file in any data
directory of M3 – M5 (`~/.local/share/pe-*`, by name to depth 5); the `reference/` directories of the real M4 run and
of the M5.1 samples contain `county_boundaries.parquet` and `h3_r9_frame.parquet` only; the label store
(`match_label_set`, `match_label`, migration 0007) is empty in every migration; owner decisions D-2 / D-3 are open.
No production or personal data was used. No label was fabricated; synthetic results are not substituted.

The synthetic evaluation (`12-m5-2-identity-operations.md` §12b) remains **synthetic evidence** — it tests the
software's behaviour under stated, assumed conditions (it found, for example, that the would-be automatic band is
below the proposed 0.97 precision even there), not real-world accuracy.

**Plan:** `ground-truth-acquisition-plan.md` (this directory) — data sources and acquisition conditions; sampling
from the stored H3 frame stratified by county × settlement type and by band, plus unproposed neighbours for recall;
a calibration / holdout split by H3 res-7 cell against leakage; double blind labelling with senior adjudication and
field verification; agreement targets (κ ≥ 0.7); exact binomial sample sizes (e.g. demonstrating automatic-band
precision ≥ 0.97 needs 300 holdout pairs if the truth is 0.99, 600 if it is 0.985 — so a per-county demonstration
needs ≈ 2 000 – 3 000 labelled pairs, more than D-3's ≥ 500 per county); pair-level and entity-level metrics with the
false-merge rate as the harmful error; Wilson and cluster-bootstrap intervals; proposed thresholds; governance;
effort (≈ 120 labeller-hours for 1 500 pairs, 3 – 4 engineer-weeks of tooling). All of it PROPOSED.

**Safety restriction in force:** automatic identity merging is disabled and cannot be enabled by configuration
(`canonical_config()` refuses any mode other than `review_every_proposed_match`; a database CHECK keeps every
proposed `match` review-required); a physical merge is a reviewer decision and currently refused (no reviewer
admission policy).

---

## H. API exposure and owner decisions

### H.1 Exposure assessment — verified in repository code and configuration

| Area | Finding |
|---|---|
| Routes | 22 routes. Every `/v1` route requires an RS256 Weespas token (public key only; `exp`, `sub`, scope checked; `aud` / `iss` not checked — the scope binds it) **and** a session-authority introspection on every request; the role comes from the authority only. Review routes (candidates, proposals, queue, rate, decisions, adjudication history) require `staff` / `admin`; configuration refuses any other role. |
| Unauthenticated | `/healthz` (version), `/readyz` (schema version, readiness of the authority, write path, key; coarse in production; cached 2 s), `/openapi.json` (also in production), `/docs` and `/redoc` (development only) |
| Database access | reads as `twin_api` in read-only transactions; the decision POST and restricted-read audit rows as `twin_reviewer` (INSERT on two tables); decisions applied by a separate worker as `twin_worker` under database rules. The API refuses to start with a credential that can write, own, administer, SET ROLE to a writer, advance a sequence, create objects or create temporary tables. No code path writes identity tables from the API process. |
| Restricted data | dwellings: non-reviewers get the same 404 as for a never-issued identifier; reviewers need `X-Access-Reason`, recorded before data is returned (no audit path → 503); spatial lookups return buildings only; `restricted_relations` not disclosed to non-reviewers. **Enforced in the application** — `twin_api` can read dwelling rows (OD-12). |
| Inputs | 256 kB body limit before parsing / authentication; bounded bbox, radius, vertices, pages; typed cursors; NUL refused; one error envelope with no internals |
| Network | API binds 127.0.0.1:8005 by default (was 8003 = commerce's port — fixed); the `/twin-api/v1/` gateway block is **commented out**; nothing binds 0.0.0.0; DB TLS `verify-full` enforced in production for remote hosts; the authority URL in the production template is **http://** (tokens and the service secret in clear on the internal network — OD-2) |
| Environment defaults | `TWIN_ENV` unset ⇒ development (docs on, authority may be disabled, no TLS enforcement) — production hardening is opt-in (OD-2); CORS off by default |
| Audit / logs | adjudication requests store subject, role from the authority, session id and an unsalted SHA-256 of the token (redacted in responses, readable by SELECT roles); restricted reads audited with subject, role, action, reason (free text), client-supplied request id; uvicorn's default access log (production command) records client address, path and query |
| Test-only code | `twin/e2e/authority_stub.py` (mints tokens with any role) is a separate application, started only by the e2e stack, unusable without its test variables; the only bypass inside production code is `TWIN_SESSION_AUTHORITY=disabled`, refused when `TWIN_ENV=production` |
| CI / deployment | no workflow deploys anything (all `contents: read`, test-only); no container, unit or other gateway file for the twin exists in the repository |

**Not verifiable from the repository** (requires the deployed environment): that `TWIN_ENV=production` is set; the
real bind address and port; whether the live gateway matches the reference file and whether `/twin-api/` or
`/openapi.json` are reachable; firewall / VPN isolation; TLS on the authority link; the database roles and grants as
provisioned; `pg_hba` and server TLS; that secrets are set and distinct; that the worker runs and as which role;
access-log settings and retention; the D-4 licence clearance. **No production system was contacted.**

### H.2 Owner decision register

`owner-decision-register.md` (this directory): OD-1 API exposure · OD-2 deployment and access boundaries · OD-3
operational roles and authority · OD-4 matching automation · OD-5 production admission policy · OD-6 physical merge /
split authorisation · OD-7 performance targets · OD-8 real-world reference data · OD-9 dependency risk acceptance ·
OD-10 security-scan exceptions and the bandit baseline · OD-11 the M3 crash · OD-12 dwelling privacy controls. Each
with the decision, alternatives, implications, consequences, recommendation, safe default and the evidence needed.
The M5.1 decisions D-1 … D-12 remain open (verified in `../m5-1/owner-decisions.md`).

**Safe defaults kept intact:** API not routed by the gateway; binds loopback; automatic matching unavailable; no
admission policy; no reviewer admission policy (no successor identities); restricted dwellings; all existing access
restrictions unchanged.

---

## I. Browser E2E history

Command throughout: `PE_SKIP_NPM_CI=1 PE_REPORTS=<dir> bash ci/test-twin-e2e.sh` (Chromium headless shell 1248 via
Playwright 1.64.1; a throwaway stack: disposable PostgreSQL 14 + PostGIS, the production role model and migrations,
the real twin API, the real adjudication worker, a TEST session authority, the Vite dev server of the client).

| # | When (UTC) | Revision | Result | Failure point / observation | Artifacts |
|---|---|---|---|---|---|
| WS1.a-dev | 2026-11-28, before 20:44 | WS1.a working tree | failures during development (session-ended test raced the gate's redirect; a label shown as `not_available`) | corrected in WS1.a before commit | **not retained** — overwritten by the next run; known only from the WS1.a session record |
| WS1.a-final | 2026-11-28 20:44–20:47 | `fe86151` + WS1.a changes | **11 / 11 pass** | — | `.ci-work/m5-2/ws1/evidence/twin-e2e/`, `logs/twin-e2e.{log,meta}` |
| C-1 | 2026-11-29 11:53 | promoted tree (WS1.b closure) | **fail before any browser test** (stack exit 1 after 10 s) | the seed of two new review pairs: `AssertionError: no proposal for candidate … / assets None, wsp:building:…` (registration had chosen the other candidate as the identity) — fixed by admitting the Google side first | **not retained** (re-run into the same directory); only `.ci-work/m5-2/ws1b-closure/logs/chain.log` line 6 |
| C-2a | ≈ 12:00 | same, seed fixed | 2 failed, 2 passed, 10 not run | the non-reviewer test still expected the text `restricted` (the API had stopped disclosing dwelling records to non-reviewers — expected-behaviour change, test updated); the responsiveness test's 10 s sanity bound exceeded (17.4 s, CPU load ≈ 20) | **not retained** (re-run into the same directory) |
| C-2b | ≈ 12:10 | same | 3 passed, 1 failed, 10 not run | blank page, `net::ERR_NETWORK_CHANGED` (WSL network re-checks logged by the kernel) | `.ci-work/m5-2/ws1b-closure/evidence/twin-e2e-attempts/attempt-2-network-changed.log` |
| C-3 | 12:14–12:20 | same | 12 / 14 | responsiveness sanity bound (10 068 ms > 10 000); session-ended test (blank page after the redirect) | `…/attempt-3-12-of-14.log`, `attempt-3.playwright.json` |
| C-4 | 12:20–12:22 | same | **14 / 14 pass** | — | `…/attempt-4-14-of-14.log`, `.ci-work/m5-2/ws1b-closure/evidence/twin-e2e/` |
| C-5 | 12:22–12:24 | same | 13 / 14 | session-ended test: the click on a tab waited up to 5 s for an element the session-ended screen had already removed, the 1.6 s redirect fired, the aborted navigation left a blank error page | `…/attempt-5-13-of-14-session-test-race.log` |
| C-6 | 12:27–12:29 | promoted (staged) tree, first correction of the test | 13 / 14 | the corrected test held the sign-in request and then asserted the old page was **still** shown after the redirect — a requirement that does not exist (after the redirect the sign-in page is what the visitor should see) | `.ci-work/m5-2/ws1b-closure/evidence/twin-e2e-run1/` |
| C-7 | 12:29–12:31 | same | interrupted by the user (partial log) | — | `…/twin-e2e-run2/` |
| G-1 | 2026-11-29 17:53–17:56 | candidate, second correction, first version | 13 / 14 | the snapshot version gave the tab click a 300 ms timeout; the tab was not yet clickable, no request was made, no 401, no session-ended state in 30 s — **a defect of this work's own correction**, fixed (5 s timeout; the snapshot is taken in the page meanwhile, so the wait cannot let the redirect overtake it) | `EV/evidence/twin-e2e-run1/` |
| G-2 | 17:56–17:58 | candidate (the fix was saved 5 s before Playwright loaded the test file — counted as informative only) | 14 / 14 | — | `EV/evidence/twin-e2e-run2/` |
| G-3 | 17:58–18:00 | candidate, final test file (SHA-256 `c098baf6…908f`) | **14 / 14** | — | `EV/evidence/twin-e2e-run3/` |
| G-4 | 18:52–18:55 | same | **14 / 14** | — | `EV/evidence/twin-e2e-run4/` |
| G-5 | 18:55–18:58 | same | **14 / 14** | — | `EV/evidence/twin-e2e-run5/` |
| G-6 | 18:58–19:00 | same | **14 / 14** | — | `EV/evidence/twin-e2e-run6/` |

**Correction (this work).** The session-ended test now records what the visitor is told as **one snapshot taken
inside the page** at the first moment the session-ended state is rendered (polling every 25 ms), before the 1.6 s
redirect can replace the page; the sign-in request is answered with a stub page and its arrival asserted; the token is
then shown to be refused by the API itself. Assertions kept: "Your session has ended" shown, no workbench, no queue
items, no identity identifier on screen, redirected to `/login?next=insar`, 401 from the API. Removed: the assertion
introduced in C-6 that the old page persists after the redirect. The application was not changed.

---

## J. Regression evidence

All on the candidate working tree; every suite through the repository's documented scripts (CI-equivalent).

| # | Suite | Command | Tests | Passed | Failed | Errors | Skipped | Floor | Result | Evidence |
|---|---|---|---:|---:|---:|---:|---:|---|---|---|
| 1 | Focused: start-up credential check and role matrix | `run_twin_tests.sh … tests/test_twin_api_hardening.py -k "credentials or every_database_role or configuration"` | 3 | 3 | 0 | 0 | 0 | — | PASS | `EV/evidence/targeted/credentials.xml` |
| 2 | Twin backend (M3 QA unittest step + the whole Twin suite, disposable PostgreSQL / PostGIS) | `bash ci/test-backend.sh twin` | 520 (+ 58 M3 QA) | 520 (+ 58) | 0 | 0 | 0 | 520 — met | PASS | `EV/evidence/twin-ci/`, `EV/logs/final-twin-ci.log` |
| 3 | Database / migration acceptance (fresh install, upgrades 5 / 7 / 8 / 9 → 10, checksums, failure injection, backend termination, privileges, registry / hierarchy / lineage integrity) | `dev/m5/identity_db_acceptance.py --runs 1` (cluster `7713664210588318241`) | 194 | 194 | 0 | 0 | 0 | — | PASS (16 / 16 requirements) | `EV/evidence/database-acceptance/` |
| 3a | — the three independent runs of the previous stage on the same database code (clusters `7713547903759443566`, `7713550981080494881`, `7713554069436898943`) | same, `--runs 3` | 3 × 194 | 3 × 194 | 0 | 0 | 0 | — | PASS | `.ci-work/m5-2/ws1b-closure/evidence/database-acceptance/` |
| 4 | Twin web client: unit tests, type-check, production build (vitest 4.1, vite 6.4) | `bash ci/test-frontend.sh insar-frontend` | 45 | 45 | 0 | 0 | 0 | 45 — met | PASS | `EV/evidence/insar-frontend/` |
| 5 | Browser E2E (all five decision outcomes, access, privacy, sessions) | `PE_SKIP_NPM_CI=1 bash ci/test-twin-e2e.sh` | 14 per run | 14 in runs G-3 … G-6; 13 in G-1 | 1 in G-1 | 0 | 0 | 14 — met | PASS on the final test file (4 / 4 runs); G-1 failure explained (§I) | `EV/evidence/twin-e2e-run{1…6}/` |
| 6 | Weespas backend (incl. the decompression-bomb test and the twin introspection caller) | `bash ci/test-backend.sh weespas` | 1 058 | 1 058 | 0 | 0 | 0 | 787 — met | PASS | `EV/evidence/weespas/` |
| 7 | Weespas PostgreSQL suite | `bash ci/test-backend.sh weespas-postgres` | 542 | 542 | 0 | 0 | 0 | 468 — met | PASS | `EV/evidence/weespas-postgres/` |
| 8 | Security / configuration gates | `bash ci/security.sh sast deps secrets config workflows` | — | — | — | — | — | — | sast FAIL, deps FAIL (both explained, §D), secrets / config / workflows PASS | `EV/evidence/security-gates-after/` |
| 9 | CI consistency | `ci/scripts/pipeline_jobs.py --check` | — | — | — | — | — | — | PASS (15 jobs, 3 tiers) | `EV/logs/final-pipeline-check.log` |
| 10 | M3 QA stability campaign | `EV/scripts/m3qa_campaign.sh … 20 20 5 3` | 48 executions | 48 | 0 | 0 | 0 | — | all exit 0 | `EV/evidence/m3qa-stability/` |

No test was skipped or deselected (the CI guard `pytest_pe_guard` reported 0 skipped / xfailed in every Twin run).
**Test floors:** unchanged by this work (`twin` 520, `insar-frontend-unit` 45, `twin-e2e` 14 were set in the promoted
implementation from executed counts and are met; no floor was lowered). The Weespas floors (787 / 468) are below the
executed counts (1 058 / 542); raising them is a Weespas decision and was not done here.
**Migrations:** `0001` – `0010` byte-identical to their commits; no migration added.

---

## K. Implementation summary (unstaged changes of this work)

| File | Change | Why |
|---|---|---|
| `InSAR-Final-main/frontend/package.json`, `package-lock.json` | vitest ^4.1.12, vite ^6.4.6; patch updates of dev tooling | remove the CRITICAL advisories WS1.a introduced; every dev-only advisory of the lock |
| `ci/scripts/vuln_gate.py` | lock-aware comparison with the baseline | the gate missed vulnerable versions entering another lock |
| `ci/security.sh` | working-tree secret scan run from inside the copy | stable, recordable fingerprints |
| `.gitleaksignore` | two verified false positives (history + tree fingerprints) with evidence | pre-WS1 findings, not credentials |
| `ci/test-backend.sh` | M3 QA step with `-X faulthandler -v` | a recurrence of the native crash must name its test and stack |
| `twin/api/__main__.py`, `dev/twin-api.sh`, `InSAR-Final-main/frontend/vite.config.ts`, `deploy/insar-gateway.conf` | default port 8005 | 8003 is the commerce service's port |
| `twin/api/app.py` | start-up check: SET ROLE memberships in writer roles, TEMPORARY | gaps found by the exposure review |
| `twin/tests/test_twin_api_hardening.py` | the two new refusals tested | — |
| `twin/e2e/identity-review.e2e.cjs` | session-ended test: atomic in-page snapshot | intermittent test defect (§I) |
| `dev/m5/identity_ops_benchmark.py` | concurrency sweep 1 / 5 / 20, concurrent decisions, per-stage CPU / RSS / PostgreSQL sampling, counted (not silenced) exceptions | the performance requirements of this assignment |
| `dev/m5/identity_ops_compare.py` | the new metrics; paired round-by-round analysis | idem |
| `ci/security/vulnerability-baseline.json` | seven entries the gate reports as resolved removed (tightening; nothing added) | the upgraded lock no longer contains them |
| `docs/insar-city-digital-twin/m5-2/*.md` (new), `README.md`, `12-m5-2-identity-operations.md`, docs index | this report, the owner decision register, the ground-truth plan; status updates | deliverables |

No migration was added or changed (`0001` – `0010` byte-identical to their commits). No test was removed, skipped or
weakened; no test floor was lowered.

---

## L. Outstanding issues

| Item | Kind | Owner / next step |
|---|---|---|
| Weespas `pillow 12.3.0` — newly published HIGH advisory (blocking), plus 41 accepted pillow advisories, all fixed in 13.0.0; Weespas decodes user uploads | dependency, **not WS1** | Weespas maintainers / owner (OD-9): upgrade to pillow 13 — the dependency gate fails until then |
| Twin web client `maplibre-gl 4.7.1` CRITICAL (runtime, pre-WS1, accepted) | dependency | map-client upgrade to 6.4.1 (OD-9) |
| Bandit ratchet fails on 82 pre-WS1 pairs (0 HIGH, 0 real risk among the reviewed MEDIUM) | static-analysis debt | owner (OD-10): review the LOW findings and regenerate the baseline, or keep the ratchet red |
| Three low-risk hardening proposals in non-WS1 code (M5.1 importer column names, a dead InSAR function, a Weespas URL scheme) | hardening | code owners |
| M3 QA crash (exit 139) — not reproduced, cause unexplained | reliability, **not WS1** | M3 (OD-11): core-dump capture, newer GDAL; diagnostics now in CI |
| No approved performance target; no SRV-REF; registration on this storage ≈ 11.9 candidates/s (≈ 4.4 days for a real run), commit-bound | performance | owner (D-11 / OD-7): approve or amend T-1 … T-7; provide SRV-REF; decide whether registration throughput needs a design change |
| No approved real-world labelled data; real matching accuracy NOT VERIFIED | data | owner (D-3 / OD-8): commission the reference sample (plan provided) |
| Automatic matching / merging — not available, not authorised | policy | owner (D-2 / OD-4); physical merges reviewer-only (OD-6) |
| No production admission policy; no reviewer admission policy | policy | owner (D-1 / OD-5 / OD-6) |
| API exposure; production configuration (http to the authority, `TWIN_ENV` default, `/openapi.json`, access logs); deployed state not verifiable here | deployment | owner (D-4, OD-1 – OD-3); a review of the deployed host |
| Dwelling privacy enforced in the application only | privacy | owner (D-5 / D-6 / OD-12) before any real dwelling data |
| Original artifacts of three failed browser runs (WS1.a development, C-1, C-2a) not retained | evidence | none possible — recorded as missing (§I) |
| Per-request API CPU +17 % for point identify at 5 callers (total CPU per request −42 %) | performance observation | unexplained, not material (§F.5) |
| Independent acceptance review and formal owner sign-off | governance | owner |

---

## M. Final acceptance matrix

| Gate | Sub-requirement | Status |
|---|---|---|
| **1. Repository-wide security assurance** | scanners run, versions / commands / exit codes recorded | PASS |
| | findings attributed per revision from actual scans (not from reports) | PASS |
| | WS1-introduced findings remediated (vitest / tinypool CRITICAL) | PASS |
| | gate defect that hid them fixed (lock-aware dependency gate) | PASS |
| | secret scan | PASS |
| | static analysis (bandit ratchet) | FAIL (pre-WS1 debt; 0 HIGH, 0 real risk among reviewed MEDIUM) |
| | dependency gate | FAIL (Weespas `pillow` HIGH — owner action) |
| | config / workflows / CI consistency | PASS |
| | **overall** | **PARTIAL** |
| **2. M3 QA native-library stability** | original evidence located and preserved; executing test identified (test 28) | PASS |
| | stability campaign (20 + 20 focused fresh-process, 5 full, 3 debug-memory) | PASS (48 / 48 exit 0) |
| | original failure reproduced | NOT VERIFIED — not reproduced under tested conditions |
| | root cause established | NOT VERIFIED (unexplained) |
| | crash diagnostics for a recurrence | PASS (CI step prints stacks) |
| | **overall** | **NOT VERIFIED** — not reproduced, not fixed, cause unexplained |
| **3. Performance acceptance** | comparable, reproducible WS1.a / WS1.b benchmark (10 paired rounds, 1 / 5 / 20 callers, revisions verified) | PASS |
| | material regression investigated | PASS (none material) |
| | approved performance targets | BLOCKED (proposed, PENDING OWNER APPROVAL) |
| | evidence of meeting targets on SRV-REF | BLOCKED (no SRV-REF; DEV is never acceptance evidence) |
| | **overall** | **BLOCKED** |
| **4. Real-world matching accuracy** | search for an approved labelled dataset | PASS (none exists) |
| | real-world precision / recall / false-merge rate | NOT VERIFIED |
| | ground-truth acquisition and labelling plan | PASS (proposal) |
| | automatic merging disabled | PASS |
| | **overall** | **BLOCKED** (needs D-3 and an approved dataset); real-world accuracy NOT VERIFIED |
| **5. Owner decisions and API exposure** | exposure and authorisation review traced through code and configuration | PASS |
| | defects found by the review fixed (port collision, credential-check gaps) | PASS |
| | deployed configuration verified | NOT VERIFIED (not accessible; not attempted) |
| | owner decision register | PASS |
| | owner decisions taken / exposure authorised | BLOCKED (owner) |
| | **overall** | **BLOCKED** |
| **6. Historical browser E2E evidence** | first failures kept beside later results; missing artifacts declared | PASS |
| | current browser E2E on the final test file | PASS (4 / 4 runs, 14 / 14) |
| | **overall** | **PASS** |
| **7. Regression and integrity** | Twin 520 / 520, database acceptance 194 / 194, frontend 45 / 45, Weespas 1 058 / 1 058 and 542 / 542, 0 skipped, floors intact, migrations unchanged | **PASS** |

**M5.2 WS1 is not accepted by this report.** Engineering verification of the implementation (gates 6, 7 and the
engineering parts of 1 – 5) is complete and reproducible; what remains is owner-controlled (decisions, targets, a
reference server, an approved labelled dataset, exposure), dependency maintenance outside WS1 (Weespas `pillow`), the
pre-WS1 static-analysis debt, and an unexplained intermittent crash in the M3 QA step. M5.3 should not begin before
the owner has accepted or decided the open items of §L.
