# Security baseline: automated checks

Recorded **2026-11-06** at commit `4406314`, when CI was introduced. These are automated scans.
They are **not** an independent security assessment or a penetration test, which remain separate
Production Readiness workstreams.

| Check | Tool (pinned) | Gate | Baseline |
|---|---|---|---|
| committed secrets | gitleaks 8.30.1 (SHA-256 verified) | any finding in the whole git history or the working tree fails | 0 real secrets. 1 verified false positive (below) |
| vulnerable dependencies | OSV-Scanner 2.7.0 over every lock | a new **CRITICAL/HIGH** (or unrated) advisory fails | 133 advisories, all pre-existing (below) |
| Python security lint | bandit 1.9.4 | ratchet: no file may gain a finding | 201 findings, 0 verified exploitable (below) |
| Python correctness | ruff 0.17.4 `E9,F63,F7,F82` | ratchet | 1 broken file (below) |
| TypeScript lint | ESLint 8 (`weespas-frontend/.eslintrc.cjs`) | ratchet | 356 findings in 148 (file, rule) pairs |
| configuration | `ci/scripts/check_config.py` | any finding fails | clean (after the fixes below) |
| security regressions | the test suites | must pass | every security suite runs in the PR tier |

## Secrets

* Full history (28 commits) plus working tree. **No credential has ever been committed.** The
  dev RS256 keypair, every `.env` and every `*.pem` are gitignored, and CI generates a throwaway
  keypair at runtime.
* **False positive, verified:** commit `5653671`, `weespas/tests/postgres/test_migration_upgrade.py:11`
  (`generic-api-key`). The matched value is `c5d6e7f8a9b0`, the Alembic revision ID of
  `weespas/migrations/versions/c5d6e7f8a9b0_revocation_outbox.py`, quoted in that commit's
  docstring. It is suppressed by its exact fingerprint in `.gitleaksignore`. No rule-wide or
  path-wide allowlist exists.
* Test-only literals such as `test-only-secret-not-used-in-prod` and the throwaway introspection
  secrets in conftests are not flagged by the default ruleset and need no suppression.

## Dependency vulnerabilities

133 advisories (**12 critical, 63 high, 52 moderate, 6 low**). Every one is in a version pinned by
a service `requirements.txt` or a frontend `package-lock.json` **before** this change. The locks
CI added have **none**: `ci/constraints/insar.txt` (newly pinning the previously unpinned InSAR
backend), `ci/constraints/tools.txt` and `ci/e2e-tools/package-lock.json`.

pip-audit was evaluated and **rejected** for that reason. Its dependency `filelock` has no release
without a HIGH advisory installable on Python 3.10, so adopting it would have introduced a new
high-severity vulnerability. OSV-Scanner is a single verified binary with no such dependency.

Remediation is the dependency-upgrade workstream (wholesale upgrades are out of scope here).
Each advisory, with its aliases, affected lock and fixed versions, is in
`ci/security/vulnerability-baseline.json`. The dispositions are the CI author's evidence-based
proposal and **need the owner's sign-off**.

| Package | Version | Severity (C/H/M/L) | Where | Clears all at | Reachability / disposition |
|---|---|---|---|---|---|
| `pillow` | 12.3.0 | 5 / 23 / 13 / 0 | weespas | 13.0.0 | **runtime, reachable.** Decodes user-uploaded images (`services/image_processing.py`). **Priority** |
| `pyjwt` | 2.9.0 | 1 / 6 / 9 / 1 | commerce, mobility | 2.15.0 | **runtime, reachable.** Verifies every RS256 bearer token. **Priority** |
| `python-jose` | 3.3.0 | 1 / 0 / 2 / 0 | weespas | 3.4.0 | **runtime, reachable.** Decodes bearer tokens (`middleware/session.py`). **Priority**; or replace it with PyJWT |
| `starlette` | 0.27.0 | 0 / 3 / 3 / 1 | all three APIs | ≥ 1.3.1 | **runtime, reachable**, every request. Upgrade together with `fastapi` |
| `fastapi` | 0.104.1 | 0 / 1 / 0 / 0 | all three APIs | 0.109.1+ | **runtime, reachable**, every request |
| `anyio` | 3.7.1 | 1 / 0 / 1 / 0 | all three APIs | 4.14.2 | runtime (starlette/httpx); moves with fastapi |
| `cryptography` | 46.0.7 | 0 / 3 / 1 / 0 | all three APIs | 50.0.0 | runtime: RS256 sign (weespas) / verify (commerce, mobility) |
| `pyasn1` | 0.6.3 | 0 / 7 / 0 / 0 | weespas | 0.6.5 | runtime, transitive (python-jose, rsa) |
| `ecdsa` | 0.19.2 | 0 / 1 / 0 / 0 | weespas | **no fix** | transitive (python-jose). Not on the token path (HS256 / RS256 only); goes away with python-jose |
| `idna` | 3.12 | 0 / 0 / 1 / 0 | weespas | 3.15 | runtime, transitive |
| `tornado` | 6.5.10 | 0 / 0 / 2 / 1 | weespas | 6.6 | ops tool only (flower, the Celery dashboard) |
| `pytest` | 8.3.4 | 0 / 0 / 1 / 0 | all three | 9.0.3 | test-only |
| `maplibre-gl` | 4.7.1 | 1 / 0 / 0 / 0 | InSAR frontend | 6.4.1 | **runtime, shipped in the bundle. Priority** (a major-version upgrade) |
| `react-router`, `react-router-dom`, `@remix-run/router` | 6.30.3 / 1.23.2 | 0 / 0 / 5 / 0 | Weespas frontend | 6.30.6 | runtime, shipped |
| `vitest`, `tinypool` | 1.6.1, 0.8.4 | 3 / 0 / 0 / 0 | Weespas frontend | 3.2.6 | dev / test only, not shipped |
| `vite`, `esbuild`, `postcss`, `nanoid`, `browserslist`, `source-map-js`, `js-yaml`, `brace-expansion`, `postcss-selector-parser`, `baseline-browser-mapping`, `@babel/core` | various | 0 / 19 / 15 / 3 | both frontends | see JSON | dev / build only, not shipped (OSV `dependency_groups: dev`) |

How the gate behaves: an advisory published tomorrow against an existing pin **fails the next PR**.
That is intentional, because it has to be triaged (upgraded, or recorded here with evidence) rather
than inherited silently. When a fix lands, the gate reports the baseline entry as *resolved* so it
can be removed.

## Static analysis (bandit, ruff)

201 bandit findings: 1 HIGH, 13 MEDIUM, the rest LOW (`B311` random for non-crypto use, `B603`
subprocess, `B110` try/except/pass, …). Every HIGH and MEDIUM finding was read:

| Finding | Location | Verdict |
|---|---|---|
| B324 weak SHA1 (HIGH) | `commerce/scripts/seed_shop_profiles.py:37` | false positive: deterministic taxonomy bucketing in a seed script, not security |
| B608 SQL string (MEDIUM) | `weespas/services/insar_resolver.py:443,481` | false positive: `_in_clause()` emits only constant `?` placeholders; values are bound |
| B608 | `InSAR…/scripts/hyp3_pipeline.py:602-603`, `join_insar.py:1196`, `weespas/add_featured_expires.py` | operator-run offline/one-off scripts; interpolated values are local paths / constants |
| B310 urlopen | `weespas/services/structural_flag_export.py:183` | URL from operator config (`INSAR_CONTROL_API_URL`), with a timeout. Accepted |
| B113 no timeout | `InSAR…/scripts/osm_footprints.py:113` | offline pipeline script. Robustness, not security. Recorded |
| B105 / B108 | `dev/bench/*`, `weespas/services/auth_service.py:54,343` | false positives (bench config, a deliberately unmatchable dummy hash, a message string) |
| parse error / ruff `invalid-syntax` | `weespas/relink_eunice.py:27` | **defect**: `from sqlalchemy import or`. This one-off maintenance script has not run since the initial import. Recorded for the Weespas workstream, not changed here — **Resolved in the 2026-11-06 follow-up** (baseline entries removed) |

## Configuration checks: findings fixed by this change

* `migrations/env.py` imported a hand-written list of model modules that **missed `notification`
  and `flag_review`**. Alembic autogenerate therefore proposed `DROP TABLE notifications /
  flag_review / flag_review_view` (live, managed tables), and `alembic check` could never pass.
  Fixed: every module in the models package is imported.
* **Fresh installs lacked the append-only guards** on `notification_audit` (the legal audit hash
  chain) and `payment_ledger` (one row per settled payment). Only the migrations installed the
  triggers, while a fresh database is built by `create_all`. On a fresh install both tables
  accepted UPDATE / DELETE / TRUNCATE. Fixed (`core.database.guard_on_create`), with a behavioural
  test on real PostgreSQL.
* **Commerce: `sellers.weesstock_listed` had no additive DDL.** Any database provisioned before
  WeesStock F4 would never get the NOT NULL column, and every query loading a `Seller` would fail.
  Fixed (backfills `false`, i.e. not listed, the consent-off default), with an upgrade test that
  builds a database with the initial-import release.

## Known security-relevant defects recorded, not changed (outside this task's scope)

* **(Resolved 2026-11-06, see the follow-up below.)** `weespas-frontend/src/pages/StaffPage.tsx:34` and `StatsPage.tsx:130-140` call React hooks after
  an early `return <Navigate/>` (`react-hooks/rules-of-hooks`). When the auth state flips while
  the page is mounted (a device signed out elsewhere, a revoked session), React renders fewer
  hooks and throws, so the page crashes instead of redirecting. Frontend workstream.
* On a database upgraded along production's path, uniqueness of `flag_review.flag_id` and
  `payment_intent.checkout_request_id` is a UNIQUE **constraint** (plus a redundant index), where
  the models declare a UNIQUE **index**. Enforcement is identical; `alembic check` reports the
  difference. Pinned exactly in `tests/postgres/test_fresh_install.py` (`KNOWN_UPGRADE_DRIFT`).
  Reconciling it means a production migration on the payment table: database workstream.

## Follow-up of 2026-11-06

Three defects recorded above were fixed, each with regression tests (evidence: `VERIFICATION.md`,
"Follow-up of 2026-11-06"):

* **Append-only guards on existing databases.** Migration `e8f9a0b1c2d3` installs or repairs the
  `notification_audit` and `payment_ledger` guards on every database that reaches it. That
  includes databases installed before `af132e7` that were left bare. Privilege review: the guard
  binds every non-owner role; the table owner and superusers can still disable it (documented,
  and asserted by a test so the statement stays true).
* **`StaffPage` / `StatsPage` hook order.** Fixed. In addition, a signed-in user WITHOUT the role who
  opened `/stats` used to send `GET /agents/me/stats` and `GET /agents/me/properties` with their
  token before being redirected. That no longer happens.
* **Sign-out ordering (`AuthContext.logout`), found while verifying the above.** `logout()` cleared
  the query cache while protected pages were still mounted. An effect those pages had already
  committed could then rebuild a query and send it with the token being revoked, AFTER the
  revocation request (measured: 1 sign-out in 25 under load sent `GET /staff/users`; the response
  would also have been cached after sign-out). The protected UI now unmounts first (`flushSync`),
  and only then is the device revoked and the cache cleared. Measured after the fix: 0 late
  requests in 40 sign-outs under the same load.
* **`weespas/relink_eunice.py`.** Compiles. Its lookup also used a non-existent column
  (`Agent.name`, not `agent_name`) and could link an arbitrary agent among several name matches;
  it now refuses ambiguous matches.

Baselines changed only by removing these verified-resolved entries: ESLint 356 → 350 (StaffPage
`rules-of-hooks` ×1, StatsPage `rules-of-hooks` ×4, StatsPage `exhaustive-deps` ×1); bandit
201 → 200 (the `relink_eunice.py` parse error); ruff 2 → 0. Parsing the script produced no new
bandit finding. The vulnerability baseline and its dispositions are unchanged.

## Status of 2026-11-30 — M5.2 WS1 residual hardening: the gates themselves

Nothing in this section accepts a finding. Details and evidence:
`docs/insar-city-digital-twin/m5-2/ws1-residual-hardening-report.md` (§3, §9, §10, §16).

* **Suppressions are now gated** (`sast-bandit-suppressions`). `ci/security.sh sast` runs bandit a second time with
  `--ignore-nosec`; what `# nosec` comments hide from the ratchet is held to `ci/security/nosec-inventory.json` by
  `ci/scripts/nosec_gate.py`: no (file, rule) pair may suppress more than is recorded; every comment names its rule
  and gives a reason (36 older comments without a reason are recorded per file and may only decrease); a suppressed
  HIGH finding needs a recorded review. Recorded today: 110 suppressed findings in 59 pairs — 38 from M5.2 WS1
  (each reviewed, disposition in the inventory), 72 older ones recorded as **inherited, not reviewed**. The ratchet
  and its baseline (`ci/baselines/bandit.json`) are unchanged and the ratchet still fails on the 82 inherited pairs.
* **The dependency gate fails closed in four more cases** (`ci/scripts/vuln_gate.py`): a baseline entry without a
  usable `locks` list accepts the advisory in no lock (before: in every lock); an advisory that became more severe
  than its entry records is new again; an entry whose disposition is missing or `TRIAGE` accepts nothing; and a scan
  that is empty, malformed or does not show packages for every lock that was scanned (`--all-packages` +
  `--expect-lock`) is not judged at all (exit 2). `--write-baseline` no longer extends an existing acceptance to a
  new lock and writes new advisories as `TRIAGE`.
* **Secret-scan exceptions for the working tree are bound to content.** A fingerprint without a commit
  (`file:rule:line`) ignored any value the same rule matched on that line; the two such entries were replaced by
  allowlists in `.gitleaks.toml` (default rules unchanged; one rule AND one file AND the exact matched text). The
  working-tree scan also verifies that its temporary copy holds every file before it scans.
* **The gates test themselves first** (`gate-selftest`: `python3 -m unittest discover -s ci/tests`, 33 tests) in the
  `deps` and `sast` checks.
* **No key is generated on a developer machine unasked**: `ci/lib.sh pe_dev_keys` creates the throwaway RS256 pair
  only when `CI` is set or `PE_ALLOW_DEV_KEYGEN=1`; an existing pair is never touched.

## Status of 2026-11-30 (later) — M5.2 WS1 final security closure

Report and evidence: `docs/insar-city-digital-twin/m5-2/ws1-final-security-closure-report.md`. Nothing here is an
owner approval.

* **Bandit backlog closed, except one file.** At `d55b59e` the ratchet failed on 82 (file, rule) pairs holding 267
  findings (465 in the scan, 199 recorded). Each of the 267 was read in the source
  (`ci/security/bandit-closure-ledger.json`, one row per finding): **46 fixed in code** (asserts used as runtime
  checks, executables found through `PATH`, SQL values that could be bound, three injection paths in the identity
  importer and sampler, unchecked URL schemes), **216 verified false positives** annotated `# nosec B###: reason`
  on their line and recorded per pair in `nosec-inventory.json`, **5 not closed** — all in
  `dev/scripts/download_m3_inputs.py`, a file that was not modified (owner decision OD-18). *Closed afterwards:
  see "Status of 2026-11-30 (latest)" below.* The scan now holds 203
  findings: the 198 that the recorded baseline has always covered (triaged in "Static analysis" above — every HIGH
  and MEDIUM read, LOW by category; not re-read one by one here) and those 5. **The baseline
  (`ci/baselines/bandit.json`) was not changed**; the ratchet therefore still fails, on exactly
  `download_m3_inputs.py :: B110 / B310 / B311`.
* **Suppression audit** (step renamed `sast-nosec-audit`; `ci/scripts/nosec_gate.py`): the 72 suppressions that were
  recorded as "inherited, not reviewed" were reviewed too (66 verified, 6 fixed). An inventory disposition must
  now read `REVIEWED: <conclusion>`; anything else — `INHERITED`, `TRIAGE`, empty — fails as untriaged, and the
  allowance for older comments without a reason is gone (there are none left). Recorded: 334 suppressed findings in
  113 pairs, one of them HIGH (`dev/bench/backup_credential_bench.py` B202: extraction of this repository's own
  `git archive` output), marked reviewed.
* **Dependencies: the gate passes.** `pillow` 12.3.0 → **13.0.0** (fixes GHSA-xcvg-w56q-r89m, HIGH, and 42 other
  advisories). Pillow 13 needs Python ≥ 3.11, so **Weespas moved to Python 3.12** — its lock was regenerated on
  3.12 with every other pin unchanged except `tornado` 6.5.10 → 6.6.1 (4 advisories) and `tomli` (not installed on
  3.12); the other services stay on 3.10 (`ci/lib.sh pe_python_version`; each lock states its Python and a mismatch
  is refused). The twin lock's `pytest` 8.3.4 → 9.2.0 (the advisory the lock-scope rule had flagged there). 129 →
  82 advisories, 0 not accepted; 44 baseline entries removed because their package version is no longer in any
  lock. The remaining 82 are the inherited entries, unchanged ("ACCEPTED pending upgrade" by the CI author — not
  owner-approved).
* **What counts as an accepted advisory** (`ci/scripts/vuln_gate.py`): only `ACCEPTED: <rationale>`,
  `ACCEPTED pending upgrade: <rationale>` or `ACCEPTED, no fix available: <rationale>` — case-sensitive, a colon and
  a space, a rationale that is not empty. `REJECTED`, `PENDING`, `UNKNOWN`, `TRIAGE`, an empty value, another type,
  any other text accept nothing.
* **`--write-baseline` approves nothing**: an advisory that became more severe than it was approved at is written
  with the new severity and `TRIAGE` (the former disposition kept beside it as `previous_disposition`, never read
  by the gate); an approval is kept only at the same or a lower severity and only for the locks it already listed;
  a disposition that was not an approval stays unapproved.

## Status of 2026-11-30 (latest) — Bandit closure of the M3 input downloader (`0524a6b`, `42eb0d2`)

Report and evidence: `docs/insar-city-digital-twin/m5-2/ws1-bandit-closure-report.md` (§16: the acceptance
verification). Nothing here is an owner approval.

* **The last five findings are closed; `sast-bandit` passes.** `dev/scripts/download_m3_inputs.py`, under the owner's
  authorisation (OD-18): B110 ×1 and B310 ×3 **fixed in code** (every request goes through one HTTPS-only opener: exact
  host + path allowlist, port 443, no credentials or IP literals, every redirect validated and at most 5, every
  resolved address globally routable and the connection made to it, TLS verified, connect timeout ≤ 10 s, read
  inactivity ≤ 30 s, a finite per-source size limit enforced while streaming, no environment proxy); B311 ×1 a
  **verified false positive** (retry jitter; `# nosec B311: <reason>`, recorded in `nosec-inventory.json`). Fresh
  scan: 198 findings against the 199 of the baseline, 0 pairs worse. **The baseline was not changed**
  (`ci/baselines/bandit.json` SHA-256 `2edbd94c…6d37b`).
* **Suppression audit:** 335 suppressed findings in 114 pairs, all recorded and `REVIEWED`, 0 problems.
* **The downloader's tests run in CI**: step `m3-downloader-unittest` of `ci/test-backend.sh twin` (67 tests,
  local servers only — no external network or DNS).
* **Open:** the CHIRPS per-file size limit (12 MiB) is an estimate — the official host was unreachable, so no
  artifact was measured (fails closed). Environment-proxy support is an owner decision (OD-20).


## Status of 2026-12-02 — one Python and one web stack for Weespas, Commerce and the twin

Owner directive of 2026-12-02 (long-term supported environments, shared-package consistency). Working tree on top of
`1a7ef10`, not committed. Rule and reasons: [`ci/README.md` — Python and shared packages](README.md).

* **Interpreter.** Commerce and the twin ran on Python 3.10, end-of-life since 2026-10-01
  (<https://devguide.python.org/versions/>, read 2026-12-02). All three now run on **3.12.16** (`ci/python-version`;
  `ci/lib.sh` refuses another patch release for them). InSAR, mobility and the tools are still on 3.10 — open.
* **Shared packages.** Weespas and Commerce were on FastAPI 0.104.1 / Starlette 0.27.0 / Pydantic 2.5.0 /
  anyio 3.7.1 / cryptography 46.0.7 / PyJWT 2.9.0 / pytest 8.3.4 — the pins this file had recorded as "ACCEPTED
  pending upgrade". They are now on the versions the twin already ran (FastAPI 0.162.0, Starlette 1.7.0,
  Pydantic 2.14.2, anyio 4.16.0, cryptography 50.0.2, PyJWT 2.15.1, httpx 0.28.1, uvicorn 0.54.0, pytest 9.2.0, …):
  35 packages shared by two or three of the locks, **one version each**, enforced by
  `ci/scripts/check_shared_pins.py` (run by `pe_setup_venv`; self-tests in `ci/tests/test_shared_pins.py`).
  Weespas only: `python-jose` 3.3.0 → 3.5.0 and `pyasn1` 0.6.3 → 0.6.5.
* **Advisories per lock** (OSV-Scanner 2.7.0, this day's database). `ci/security/vulnerability-baseline.json` was
  refreshed from the scan with `--write-baseline`, which approves nothing: 11 entries that no longer apply were
  removed (`idna` 3.12.0, `pyasn1` 0.6.3 ×7, `python-jose` 3.3.0 ×3) and 45 entries now name fewer locks (32 no longer
  apply to `commerce.txt` / `weespas.txt`; 13 npm entries no longer apply to the InSAR frontend lock). No entry was
  added: the repository's baseline holds approvals only (its self-test refuses a `TRIAGE` entry), so the unapproved
  advisories below are not in it and block at scan time. 82 → 71 entries:

  | Lock | Before | After |
  |---|---|---|
  | `commerce.txt` | 32 (2 CRITICAL, 13 HIGH) | **0** |
  | `weespas.txt` | 27 (2 CRITICAL, 15 HIGH) | **2**: `ecdsa` 0.19.2 (HIGH, no fixed release — accepted before) and `python-jose` 3.5.0 (CRITICAL, below) |
  | `twin.txt` | 0 | 0 |
  | `mobility.txt` | 32 | 32 — unchanged, not part of this change |

* **`deps-vulnerabilities` FAILS — three advisories need a person's decision** (not in the baseline; nothing was
  accepted on anyone's behalf):
  1. `python-jose` 3.5.0, GHSA-3qf3-8w2g-rqmx, CRITICAL — the algorithm-confusion advisory this file had accepted for
     3.3.0 "pending upgrade" was extended (DER-encoded public keys) and has **no fixed release**; 3.5.0 is the newest.
     Moving to 3.5.0 removed the two other `python-jose` advisories. The lasting fix is to verify Weespas tokens with
     PyJWT (2.15.1, already used by Commerce and the twin) — a change to Weespas' authentication code, not done here.
  2. `react-router` 6.30.3 (weespas-frontend), GHSA-x8j4-g9rr-8j87, HIGH — published after the baseline; fixed only
     in 7.18.3 / 8.3.1 (a major upgrade of the router). Also GHSA-7m2v-44vx-v55w (MODERATE).
  3. `ws` 8.21.0 (weespas-frontend, development tooling), GHSA-37g9-w4hg-h9qr, HIGH — fixed in 8.23.0.
  Items 2 and 3 are in the frontend's npm lock, which this change did not touch.
* **`sast-bandit`, `sast-nosec-audit`, `sast-ruff` pass.** One new finding was introduced by the M5.2 WS2 work and is
  fixed: `InSAR-Final-main/backend/scripts/building_references.py` assembled a DuckDB statement with an f-string
  (B608); it now uses two literal statements and a bound parameter. 198 findings against the 199 of the baseline,
  0 pairs worse; `ci/baselines/bandit.json` unchanged.
* **A defect of the CI itself, found and fixed.** A `pip install` that timed out left an empty virtualenv which
  `pe_setup_venv` stamped as good and `check_python_lock.py` passed ("0 installed, 8 pinned"); the next step died on
  a missing program. A failed install is now fatal and leaves no virtualenv, and the lock check fails when a
  required package is not installed (`ci/tests/test_python_lock_check.py`).
* **A weakness of two coverage tests, found and fixed.** On FastAPI 0.162 `app.routes` no longer lists the routes of
  an included router. `weespas/tests/test_authority_coverage.py` and `commerce/tests/test_authority_coverage.py`
  walked `app.routes`: their "no unprotected route" assertion would have held on an almost empty list. They now
  enumerate through the framework's route iterator (`tests/route_inventory.py`); Commerce: 66 routes require the
  session authority, 1 is optional, 3 are public.

## Status of 2026-12-02 (second entry) — advisory triage and remediation: the baseline is empty

Assignment "Property document audit integrity … dependency lifecycle remediation". Working tree on top of `78f3508`,
not committed. Evidence: `~/.local/share/pe-evidence/audit-integrity-2026-12-02/` (`security/`, `runtime-migration/`,
`frontend/`). The earlier entry of this day reported "three advisories need a person's decision". Each finding was
verified against the resolved version, the advisory text (OSV / GitHub advisory database) and the code that uses the
package, and remediated where a supported fixed release exists. They were not three independent decisions.

**Result of `ci/security.sh deps` (OSV-Scanner 2.7.0, pinned SHA-256, this day's database):** 9 locks verified as
scanned, **0 advisories**; all **71** baseline entries reported `resolved` and removed by `--write-baseline` (which
approves nothing). `ci/security/vulnerability-baseline.json` holds **0** entries: no advisory is accepted, by anyone.
A scanner that reports nothing is not proof that nothing is wrong: it means no *published* advisory matches a pinned
version today. A newly published HIGH / CRITICAL advisory fails the gate until it is fixed or a person accepts it.

| Finding | Where | Severity | In the affected range? | Do the exploit conditions apply here? | Remediation |
|---|---|---|---|---|---|
| `python-jose` 3.5.0 — GHSA-3qf3-8w2g-rqmx (CVE-2026-85394; incomplete fix of CVE-2024-33663): a DER-encoded public key is accepted as an HMAC secret "when algorithms are not explicitly restricted" | Weespas backend, runtime, direct | CRITICAL | yes (all versions ≤ 3.5.0; **no fixed release**, last release 2025-05) | **No.** Reproduced in the library (`security/python-jose-GHSA-3qf3-8w2g-rqmx-probe-BEFORE.txt`: with `algorithms=["HS256","RS256"]` and the DER key, 3.5.0 accepts the forged token). Weespas never verifies that way: `_decode_token` picks one (key, algorithm) pair from the header, so an HS256 token is only checked against `SECRET_KEY`; the forged token was refused in every encoding | **Removed.** Weespas signs and verifies with **PyJWT 2.15.1** (the library Commerce, the twin, Mobility and InSAR already verify these tokens with — a shared pin). Token format, algorithms and claims unchanged. `weespas/tests/test_token_signing.py` (+3 tests) |
| `ecdsa` 0.19.2 — GHSA-wj6h-64fc-37mp (Minerva timing attack; no fixed release) | Weespas backend, transitive of python-jose only | HIGH | yes | No (Weespas never used ECDSA) — previously "ACCEPTED, no fix available" | **Removed** with python-jose (also `rsa` 4.9.1, `pyasn1` 0.6.5: no advisory against these versions; they had no other dependant) |
| `react-router` 6.30.3 — GHSA-x8j4-g9rr-8j87 | Weespas frontend, runtime, direct | HIGH | yes | **Yes** — path matching runs in the visitor's browser in declarative mode; measured: a 20 000-slash path took 3.9 s on 6.30.3 | **7.18.7** (the maintained 7.x line; 8.x needs React 19). `src/routerContract.test.tsx` (11 tests, 10 of them identical on 6.30.3) |
| `react-router` / `react-router-dom` / `@remix-run/router` — GHSA-7m2v-44vx-v55w, GHSA-2j2x-hqr9-3h42, GHSA-337j-9hxr-rhxg, GHSA-wrjc-x8rr-h8h6, GHSA-jjmj-jmhj-qwj2 | same | MODERATE | yes | No / low (data-router `redirect()`, SSR hydration, open redirects: the app is declarative `<BrowserRouter>` and navigates to constants) | fixed by the same upgrade |
| `ws` 8.21.0 — GHSA-37g9-w4hg-h9qr | Weespas frontend, **development only** (jsdom) | HIGH | yes | No (no WebSocket peer in unit tests; not in the built artifact) | 8.23.1 (lock update) |
| `vitest` 1.6.1 (GHSA-5xrq-8626-4rwp), `tinypool` 0.8.4 (2), `vite` 5.4.21 (8), `esbuild` 0.21.5 (1) | Weespas frontend, development only | CRITICAL / HIGH / MODERATE | yes | No (test-runner UI / dev server not exposed; mostly Windows) | vitest 4.1.12, vite 6.4.6 — the versions the InSAR frontend already ran |
| `brace-expansion`, `browserslist`, `js-yaml`, `nanoid`, `postcss`, `source-map-js`, `@babel/core`, `baseline-browser-mapping` (20 advisories) | Weespas frontend, development only, transitive | HIGH … LOW | yes | No (developer-authored input only) | lock update within the declared ranges |
| `maplibre-gl` 4.7.1 — GHSA-jrc7-96c5-q579 (attribution-control sanitiser) | InSAR frontend / twin workbench, runtime, direct | CRITICAL | yes | No (both maps set `attributionControl: false`) | **5.24.1** (the maintained 5.x line carries the fix) |
| `fastapi` 0.104.1 (1), `starlette` 0.27.0 (7), `PyJWT` 2.9.0 (17), `cryptography` 46.0.7 (4), `anyio` 3.7.1 (2), `pytest` 8.3.4 (1) | Mobility backend (runtime; pytest: test only) | CRITICAL … LOW (32 entries "ACCEPTED pending upgrade") | yes | not assessed one by one — a supported fixed version existed for all | the versions Commerce and the twin run (`mobility/requirements.txt`); `mobility/tests/test_token_contract.py` (16 tests) pins the token contract on old and new pins |

Not an advisory, the same work: **InSAR, Mobility and the CI tools left Python 3.10** (end of life 2026-10-01) for
3.12 — `ci/lib.sh pe_python_version`, one entry per service; InSAR changed no package version.

**Compatibility corrections these upgrades needed** (details: acceptance register §10):
PyJWT refuses a non-string `sub` (fail-closed; Weespas mints strings) · the historical release trees that the
PostgreSQL suites run `import jose`: a PyJWT-backed stand-in is importable by those subprocesses only
(`weespas/tests/postgres/legacy_release_compat/`) · react-router 7 ships an inert `"http://localhost"` parse base that
the artifact guard refuses: rewritten at build time · Vite 6 escaped the CSP `<meta>` · vitest ≥ 3 no longer resets
`vi.fn()` state on `restoreAllMocks`.

**What remains** (nothing accepted in the baseline):
* the GDAL tooling (`dev/m3qa`, `dev/rainfall`, the M3 downloader tests) runs on the operating system's Python 3.10
  with Ubuntu 22.04's `python3-gdal` 3.4.1 — upstream end-of-life, patched by the distribution until 22.04's standard
  support ends (2027-04). Moving it means GDAL bindings for another interpreter or a newer OS release: not done;
* Python 3.12 is in its security-fix phase (until 2028-10). 3.13 / 3.14 are blocked for Weespas by
  `SQLAlchemy 2.0.23`, `psycopg2-binary 2.9.9`, `uvloop 0.19.0`, `httptools 0.6.1` and for InSAR by `numpy 2.2.6` /
  `scipy 1.15.3` (no wheels) — recorded follow-up, not a vulnerability;
* Node 22 is in maintenance LTS until 2027-04-30; CI floats on `22`. This machine's 22.23.2 is behind 22.23.5;
* packages with no published lifecycle (most PyPI / npm libraries) are classified from release activity only.

## Status of 2026-12-05 — M7 integrated hardening: the gate failed on `3a43f04`; what was found and what was done

Nothing here is an owner approval or a risk acceptance. Run: `ci/security.sh` (all five checks) on the tree `3a43f04`
+ the uncommitted M7 hardening; the SAST ratchet was also run on an untouched export of `3a43f04` to tell what the
commit brought from what the hardening added.

| Step | On `3a43f04` as committed | Cause | Now |
|---|---|---|---|
| `secrets-history` | **FAIL** — 3 findings, rule `generic-api-key`, all in commit `3a43f04` | three literals of SYNTHETIC test fixtures in `twin/tests` (a declared professional registration reference of an invented contributor, twice; the idempotency label of a test request). Each read at the matched span: none is a credential | commit-bound fingerprints in `.gitleaksignore` (values described by shape, not reproduced — that file is scanned too); **PASS** |
| `secrets-working-tree` | **FAIL** — the same three lines | same | content-bound allowlists in `.gitleaks.toml` (one rule AND one file AND the exact text), the existing convention; **PASS** |
| `sast-bandit` | **FAIL** — 3 (file, rule) pairs worse: `InSAR-Final-main/backend/scripts/frame_plan.py` B310, `hyp3_pipeline.py` B404 and B603 | M7 code added without a review record | read in the source, verified false positives (HTTPS-only check immediately before `urlopen`; one `subprocess.run` with an argument list, no shell, argv from a fixed stage table); `# nosec B###: reason` on the line and `REVIEWED:` entries in `nosec-inventory.json`; **PASS** |
| `sast-bandit` (added by the hardening) | — | `clip_to_common_grid.py` B603 (the multi-slice mosaic runs through the MintPy environment: argument list, no shell), `commerce/core/database.py` B608 × 2 (DDL text whose only interpolated fragments are two module constants — a trigger and a function name) | same procedure: annotated and recorded; **PASS** |
| `sast-nosec-audit` | pass | — | pass: 347 suppressed findings in 123 pairs (was 341 in 118), every disposition `REVIEWED:` |
| `sast-ruff`, `deps-vulnerabilities`, `config-*`, `workflows-*`, `ci-scripts-syntax` | pass | — | pass |

`ci/baselines/bandit.json` was **not** changed. Two pairs are better than the baseline records
(`hyp3_pipeline.py` B608 2 → 0, `join_insar.py` B608 1 → 0, both already so on `3a43f04`); tightening the baseline is
left to its owner (`--write`).

Two findings appeared in a test file this work added (`twin/tests/test_identity_destructive_authority.py`: a reason
text and an idempotency label that the scanner read as credential assignments); the lines were reworded rather than
excepted. `shellcheck` is not installed on this machine: `ci/*.sh` were checked with `bash -n` only, as the script
says.

## Status of 2026-12-06 — M7 engineering hardening on `f5f7030`

`ci/security.sh` (all five checks): **24 / 24 steps pass** on the final tree. Found on the way and dispositioned (nothing
accepted as risk; `ci/baselines/bandit.json` unchanged):

* `commerce/core/rls.py` (OD-27 row-level security): 11 bandit B608 findings — policy, view, function and guard DDL
  assembled at import time from module constants. Read in the source: no request, file or environment value reaches the
  text; the principal is bound as a `set_config` parameter (`commerce/core/tenancy.py`). Annotated `# nosec B608: reason`
  on each line; recorded in `ci/security/nosec-inventory.json` (13 suppressed in the file, REVIEWED).
* `commerce/core/database.py`: a third B608 of the same kind (the append-only guard of `building_reviewer_designations`,
  OD-30) — inventory count 2 → 3, REVIEWED.
* Earlier the same day (2026-12-05 entry above): the 3 secret-scan false positives of commit `3a43f04` and the 5 bandit
  pairs; still passing.

### 2026-12-07 — M8 hardening completion: the `# nosec` comment grammar (H10)

* **Defect.** bandit 1.9.4 reads everything after `# nosec` up to the next `#` as its list of tests and tries every
  word as a rule id or a rule NAME. The project's form `# nosec B###: reason` therefore let the wording of a reason
  widen a suppression (`md5`, `pickle`, `eval`, `random` … are test names), and the audit accepted it. An id bandit
  does not know (`B999`, `b608`) silences every rule on its line. Proven with the installed scanner:
  `ci/tests/test_nosec_bandit_integration.py`.
* **Form, from this date:** `# nosec B###  # reason` (several ids: `# nosec B603, B607  # reason`). The second `#`
  ends bandit's list; the reason is never parsed. Earlier entries of this file that quote `# nosec B###: reason`
  describe the form in force when they were written.
* **Gate** (`ci/scripts/nosec_gate.py`, step `sast-nosec-audit`): judges every comment token of every file the scan
  read — not only files with a finding — and accepts only that form: ids only, each a rule of the pinned bandit
  (`ci/security/bandit-rules.json`), comma-separated, then `#`, then a reason of words. It recomputes with bandit's own
  two patterns what each comment suppresses and requires it to equal the ids named, and fails when a finding is
  suppressed under a rule no comment of its file names. New step `sast-nosec-grammar`: the pinned rule list and both
  patterns must equal the installed bandit's, and the grammar proof is re-run with the real scanner.
* **Existing comments:** all 365 (65 files) converted mechanically, comment tokens only. Both scans are identical
  finding for finding before and after (196 visible; 557 with `--ignore-nosec`; 361 suppressed in 124 pairs); the
  inventory, the ledger and the baseline are unchanged. None of the 365 was widened by a rule NAME at 6026fd9; seven
  named two ids on purpose (`B603 B607`) and still do.
* **Not changed:** scan paths, exclusions, severities, the ratchet, the inventory's dispositions.

