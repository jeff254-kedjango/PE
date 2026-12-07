# 21 — M8 hardening completion: engineering handover (2026-12-07)

**This is an engineering handover, not an acceptance.** The Project Owner retains acceptance, Owner decisions, Git
publication and deployment. Nothing here was staged, committed, pushed or deployed. Labels used: PASS, FAIL, NOT RUN,
BLOCKED, NOT VERIFIED.

Evidence (outside the checkout, new directory, nothing overwritten):
`~/.local/share/pe-evidence/m8-completion-s6026fd9/{h10,h1,h3,h8,h5}/`.

## A. Starting state

| | |
|---|---|
| Repository / branch | `~/src/PE`, `main` |
| Baseline | `6026fd938f6508c5815225a1e92e890d7114c4ac` — "Checkpoint M8 hardening follow-up" (verified before any change) |
| Working tree at start | clean; one worktree; `stash@{0}: pre-sync-backup` present and untouched |
| Host | WSL2, 8 threads, 7.8 GB |
| Tools | bandit 1.9.4 (tools venv, Python 3.12.16); system Python 3.10.12 with GDAL 3.4.1; Node v22.23.2; Playwright 1.64.1 + Chromium rev. 1248; PostgreSQL 14.24 + PostGIS 3.2.0; Redis 6.0.16; **ShellCheck: not installed** |

## B. Outcome matrix

| Item | Outcome | Implementation | Verification evidence | Remaining gap |
|---|---|---|---|---|
| **H10** Bandit suppression safety | **PASS** | Gate `ci/scripts/nosec_gate.py` rewritten around the one accepted form `# nosec B###[, B###]  # reason`; pinned rule list `ci/security/bandit-rules.json`; new step `sast-nosec-grammar` in `ci/security.sh`; all 365 comments in 65 files converted (comment tokens only) | Real-scanner probe and 11 integration tests with the installed bandit; 12 gate tests; `ci/security.sh sast` exit 0; both scans identical finding-for-finding before and after | None for the grammar. Noted, not changed: 14 suppression tokens hide no finding today (§C.6); the ratchet baseline can be tightened 199 → 196 (Owner's artefact) |
| **H1** Fail-closed M3 QA accounting | **PASS** | `dev/m3qa/render.py`: `decision(g, *, uncovered_not_passing)` — keyword-only, no default, type-checked; caller `dev/m3qa/__main__.py` updated | 2 new tests fail on `6026fd9`, pass now; full M3 QA suite 75 / 75, exit 0 | None |
| **H3** Authenticated governance E2E | **PASS** | No change needed (no defect found) | `team-governance.e2e.cjs` on the real Weespas + Commerce stack: 14 / 14 passed (7 desktop, 7 mobile), 0 skipped, 0 flaky, exit 0; backend logs: 302 / 302 introspections 200, governance 401 ×10, 403 ×22, 404 ×60 | Approval create / decide / cancel, successful decline / withdraw, invitation expiry and a shop-scoped Manager are not exercised against the real API (§D.3) |
| **H8** ShellCheck | **NOT RUN** | None | `command -v shellcheck` exit 1; no copy in any tool cache, venv or `node_modules`. Supplementary only: `bash -n` / `sh -n` over 43 project-owned scripts, 43 ok | An actual ShellCheck run. The tool was not installed, as instructed |
| **H5** Real-world flood CSI | **NOT VERIFIED — DATA-BLOCKED** | Harness made fail-closed for real comparisons under an unapproved rule (`dev/flood/validation.py`, `--rule-approval`); readiness record and procedure in `20-…` §1.7.2 | Local data inspection: no independent event extent on disk; flood suite 36 / 36 | An independently mapped, authorised event extent and an Owner-approved binary-extent rule (§E) |

## C. Security evidence (H10)

### C.1 What the installed bandit does — measured, not assumed

bandit 1.9.4, `core/manager.py`: `NOSEC_COMMENT = #\s*nosec:?\s*(?P<tests>[^#]+)?#?`; every word of `tests` is tried
as a rule id, then as a rule **name**; unknown words are dropped with a warning; if no word is known the set is empty,
which means *every rule on the line*. Probe on a line with two findings (`h10/probe-bandit-parser.txt`):

| Comment on a line with B608 + B301 (or B303) | Still reported |
|---|---|
| none | B301, B608 |
| `# nosec B608: constants only` | B301 |
| `# nosec B608: the value is a pickle of our own blob` | **nothing** — `pickle` is a test name |
| `# nosec B608: h is md5 of the seed` | **nothing** — `md5` is a test name (B303) |
| `# nosec B608 - the value is a pickle …` | **nothing** |
| `# nosec B999  # …`, `# nosec b608  # …`, `# nosec` | **nothing** — blanket |
| `# nosec B608  # the value is a pickle of our own blob` | **B301** |
| `# nosec B608  # h is md5 of the seed` | **B303** |
| `# nosec B608, B301  # both reviewed` | nothing (both named) |

So a second `#` safely ends the rule list; the colon form does not; an unknown or lower-case id is a blanket suppression.

### C.2 The gate

- Accepts only `# nosec B###[, B###]  # reason`: ids only before the second `#`, each a rule of the pinned bandit,
  comma-separated, no duplicates; a reason of at least 8 characters, 6 letters and one three-letter word.
- Refuses: blanket `# nosec`; the colon / dash forms; rule names in the list; unknown, lower-case or malformed ids;
  missing or meaningless reasons.
- Recomputes, with bandit's own two patterns, the set each comment suppresses and requires it to equal the ids named.
- Reads comment **tokens** (as bandit does) of **every file the scan read** — 528 files — not only files with a
  finding; a file the tokenizer cannot finish is judged line by line.
- Fails when a finding is suppressed under a rule that no comment of its file names.
- Unchanged and still enforced: per-file / per-rule inventory counts, `REVIEWED:` dispositions, the
  `high_severity_reviewed` requirement, refusal to judge incomparable scans.
- `sast-nosec-grammar` (new step): the pinned ids, names and both patterns must equal the installed bandit's, and the
  integration tests run again with `PE_REQUIRE_BANDIT=1` (a missing scanner fails instead of skipping).

### C.3 Audit and correction of existing comments

- 365 `# nosec` comments in 65 files of the scanned tree; all were in the colon form. The new gate, run on the
  unconverted tree, failed with 365 problems (`h10/before/new-gate-on-unconverted-tree.txt`).
- None was widened by a rule *name* at `6026fd9`. The Twin MD5 lines (`twin/identity/importer.py:1006`,
  `twin/inventory/engine.py:167`) have `md5_number_lower` in the SQL, not as a word of the comment; the `md5` wording
  in `twin/identity/sample.py` had already been reworded. Seven comments name two ids on purpose (`B603, B607`).
- Conversion (`h10/convert_nosec.py`): comment tokens only, 365 lines in, 365 out. The 65 files' token streams are
  identical to `6026fd9` once comments are removed (`h10/code-unchanged-proof.txt`).

### C.4 Scans before and after

| Scan (same command as `ci/security.sh sast`) | Before | After |
|---|---|---|
| Normal: findings / files | 196 / 528 | 196 / 528 — identical (file, line, rule, severity, confidence, range) |
| `--ignore-nosec`: findings | 557 | 557 — identical |
| Suppressed (difference) | 361 in 124 pairs | 361 in 124 pairs; 361 recorded; 0 problems |
| Parser warnings on stderr | several thousand | 0 |
| Other stderr (`nosec encountered … no failed test`) | 659 | 659, shown in full |

`ci/security/nosec-inventory.json`, `bandit-closure-ledger.json` and `ci/baselines/bandit.json` are unchanged. Scan
paths, exclusions, severities and failure policy are unchanged.

### C.5 Official run

`PE_REPORTS=… bash ci/security.sh sast` — **exit 0**: gate-selftest, lock-tools, sast-bandit (0 pairs worse),
sast-nosec-audit, sast-nosec-grammar, sast-ruff all pass (`h10/security-sast.console`).

### C.6 Observations left for the Owner (nothing changed)

- 14 suppression tokens hide no finding of their rule today (`h10/comments-suppressing-nothing.txt`:
  `commerce/core/rls.py` ×6, `ops/db/privileges.py` ×2, `twin/identity/importer.py` ×2, B607 in
  `ops/backup/pg_backup.py` ×2 and `dev/m5/identity_ops_compare.py:113`, B311 in `dev/m5/synthetic_pairs.py:46`).
  Removing them changes no count; they were left as reviewed annotations.
- The ratchet reports the baseline can be tightened 199 → 196. `ci/baselines/bandit.json` was not edited.
- The security components `secrets`, `deps` and `config` were not re-run; this work does not touch their inputs.

## D. Regression evidence

| # | Command (cwd `~/src/PE`) | Kind | Result | Exit |
|---|---|---|---|---|
| 1 | `python3 -m unittest -v ci.tests.test_nosec_gate ci.tests.test_nosec_bandit_integration` | local; real bandit on synthetic fixtures | 23 run, 23 passed, 0 skipped | 0 |
| 2 | `python3 -m unittest discover -s ci/tests` | local | 110 run, OK | 0 |
| 3 | `bash ci/security.sh sast` | local, real scans of the tree | all 6 steps pass | 0 |
| 4 | New H1 tests against `6026fd9` product code | local | 7 run, **2 failed** (expected), 1 skipped (evidence file absent from the scratch copy) | 1 |
| 5 | `python3 -m unittest -v m3qa.tests.test_m3qa.TestDecisionAccounting` | local, synthetic + read-only replay of committed real evidence | 7 run, OK | 0 |
| 6 | `PYTHONPATH=dev /usr/bin/python3 -X faulthandler -m unittest discover -v -s dev/m3qa/tests -t dev` | local, synthetic | 75 run, OK; 0 CRS warnings | 0 |
| 7 | `PE_ALLOW_DEV_KEYGEN=1 PE_SKIP_NPM_CI=1 bash ci/test-e2e.sh release team-governance.e2e.cjs` | **real service stack**, browser | 14 passed, 0 failed, 0 skipped, 0 flaky | 0 |
| 8 | same path, `downstream.e2e.cjs`, desktop | real service stack, browser | 5 passed, **1 failed** (see D.4) | 1 |
| 9 | `bash ci/security.sh workflows` | local | actionlint, gate parity, `bash -n` pass; both ShellCheck steps **NOT RUN** | 0 |
| 10 | `sh/bash -n` over 43 tracked project shell scripts | local, syntax only | 43 ok | 0 |
| 11 | `PYTHONPATH=dev /usr/bin/python3 -m unittest discover -v -s dev/flood/tests -t dev` | local, synthetic | 36 run, OK | 0 |
| 12 | `… -s dev/rainfall/tests -t dev` | local, synthetic | 45 run, OK, 1 skipped (opt-in) | 0 |

### D.1 H1 data flow

`m3qa.__main__.run`: `gates = render.gates(report)` → `acct = render.accounting(report)` →
`render.decision(gates, uncovered_not_passing=acct["not_passing_uncovered"])`. It is the only production caller
(asserted by an AST test over `dev`, `twin`, `ops`, `ci`). Omitting the argument, passing it positionally, or passing
`None`, a string, a dict or an iterator raises `TypeError`. The gating / documented non-gating / uncovered distinction
and the single SoilGrids exemption (`historical.rasters.soilgrids_2`) are unchanged; no historical evidence was edited.

### D.2 Protected areas (H2, H4, H6, H7, H9)

Not reopened. The full Twin tier was **not** re-run: Twin code does not call `render.decision` or
`flood.validation.record`, and the 65 converted files differ from `6026fd9` in comments only. Test floors, the
deselection reporting, CRS handling and the Owner-decision documents were not edited.

### D.3 H3 — what the real run did and did not cover

Stack (`weespas-frontend/e2e/run-auth-e2e.sh` through the gate script): disposable PostgreSQL + PostGIS under the
production role model, real Weespas API as session authority, real Commerce API as `commerce_app` with a registered
assertion key, production build of the frontend. Accounts were created by real sign-up in the disposable database;
no production or real user data was involved; the stack and its temp directories were removed afterwards.

- Covered: sign-in gate when signed out (no Commerce request); Owner invites; only the invitee accepts; Staff and
  Manager refused Owner-only operations; another tenant's Owner gets a uniform 404; a removed member is refused on
  the next request while the Weespas session stays valid; activity log.
- Not covered against the real API: approval create / decide / cancel / expiry (no production route is
  approval-required under the safe minimum in force); a successful decline or withdraw; invitation expiry; a
  shop-scoped Manager. Chromium only.
- The stack started while the comment conversion was landing; the Commerce diff at that moment was comment-only.
- OD-29 and the open details of OD-30 were not touched.

### D.4 Unrelated failure seen (not fixed)

`downstream.e2e.cjs` "InSAR presentation of measured zero vs. no data" fails at line 291: the tooltip reads
`0.0 mm/yr (simulated)` where the spec expects `(measured)`. The four Commerce tests of that spec pass. The cause was
not traced; it is outside this assignment and will fail the full `pr` tier until resolved.

## E. Data-validation status (H5)

| Class | Status |
|---|---|
| Real reference data | **None on disk.** Local inspection (`h5/01-local-reference-data-search.txt`): only the model's own outputs, its inputs (DEM, WorldCover, rainfall), reference geometry and Sentinel-1 catalogue metadata. DS-FLD-001 … 008 are not acquired |
| Synthetic fixtures | Unchanged, labelled synthetic; a synthetic record is always NOT VERIFIED |
| Exploratory calculations | **None performed.** The harness now labels any real comparison under an unapproved rule `exploratory`, acceptance NOT VERIFIED |
| Real-world CSI validation | **NOT VERIFIED — DATA-BLOCKED** |

Still required (detail: `20-m8-flood-hazard-screening.md` §1.7.1, procedure §1.7.2): an independently mapped extent of
a documented event inside the processed counties; its source and mapping method; event date and acquisition time;
geometry in a stated CRS with resolution; the observation's coverage footprint; licence and the Owner's
authorisation; checksum and provenance; known limitations; and an Owner-approved binary-extent rule fixed before the
observation is looked at. The CSI threshold of 0.5 remains provisional. Nothing was downloaded.

## F. Final engineering handover

- **Complete:** H10 (grammar, gate, conversion, tests, official scan); H1; H3 executed on the real stack.
- **Not run:** H8 ShellCheck (tool unavailable; not installed). Full Twin tier; `secrets`, `deps`, `config` security
  components; full `pr` / `release` browser tiers.
- **Blocked on data and Owner decisions:** H5.
- **For the Owner:** the 14 idle suppression tokens; tightening the bandit baseline; the InSAR tooltip expectation;
  the flood reference data and binary-extent rule.

### Changed files (all unstaged)

- `ci/scripts/nosec_gate.py`, `ci/scripts/bandit_stderr.py` (docstring), `ci/security.sh`, `ci/README.md`,
  `ci/SECURITY_BASELINE.md`, `ci/TEST_INVENTORY.md`
- new: `ci/security/bandit-rules.json`, `ci/tests/test_nosec_bandit_integration.py`; updated `ci/tests/test_nosec_gate.py`
- 65 Python files under `weespas/`, `commerce/`, `InSAR-Final-main/backend/`, `twin/`, `dev/`, `ops/` — `# nosec`
  comment form only
- `dev/m3qa/render.py`, `dev/m3qa/__main__.py`, `dev/m3qa/tests/test_m3qa.py`
- `dev/flood/validation.py`, `dev/flood/__main__.py`, `dev/flood/tests/test_flood.py`
- `docs/insar-city-digital-twin/20-m8-flood-hazard-screening.md` (§1.7.2), this file

Gitignored, left in place by the E2E harness: `dev/keys/insar_jwt_*.pem` (throwaway) and
`InSAR-Final-main/backend/data/` synthetic seed.
