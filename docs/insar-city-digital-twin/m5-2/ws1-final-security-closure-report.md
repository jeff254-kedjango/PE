# M5.2 WS1 — Final Residual Security Closure and Corrective Hardening Report

> **Reader's note, 2026-12-04.** This is a historical report and is left as written. Where it says that D-1 or D-2 are open, that no admission policy or validation row is installed, or that automatic matching does not exist: **D-1 — APPROVED, 4 December 2026**, **D-2 — APPROVED, 4 December 2026**, **D-3 — DEFERRED**; migration `0015` installs the policies, the authorisation and the automatic mode ([12 §14](../12-m5-2-identity-operations.md#14-owner-decisions-d-1-and-d-2-2026-12-04)).

> **Later update (2026-11-30, M5.2 WS1 final security hardening).** The five `dev/scripts/download_m3_inputs.py`
> findings that this report leaves BLOCKED on OD-18 (§9.5, D8 / D9) were closed afterwards, under an authorisation in
> that task's brief: 4 fixed in code and 1 reviewed suppression; `sast-bandit` exits 0. The proposed patch of §9.5 was
> not applied; a stricter remediation replaced it. See `ws1-bandit-closure-report.md` (same directory). The text
> below is unchanged, as the historical record of this trajectory.
>
> **Acceptance verification (2026-11-30, starting commit `0524a6b`): `M5.2 WS1 NOT COMPLETE`.** One criterion is
> unmet: the CHIRPS download-size limit is still an estimate, because the official data server is unreachable. All
> other acceptance checks passed in fresh runs; see `ws1-bandit-closure-report.md` §16.

**Date:** 2026-11-30 · **Starting commit:** `d55b59ed1a672c91ef84a8c34e1fbdc32c38c12e` (`main`) · **State of this
work:** uncommitted changes in the working tree; nothing staged, committed, pushed, merged or promoted.

**Outcome in one paragraph.** Four of the five workstreams are closed and measured: the rate limiter is atomic
(D1–D4), the vulnerability gate accepts only explicit approvals (D5) and a baseline refresh can no longer approve
anything (D6, D7), and the dependency gate passes with Pillow fixed rather than accepted (D10). The Bandit backlog
was worked through finding by finding — 262 of the 267 inherited findings are closed (79 of the 82 pairs) — but
**`sast-bandit` still exits 1**: the last five findings are in `dev/scripts/download_m3_inputs.py`, the edit to that
file was refused by the permission system (the file was to be preserved), and it was left byte-identical. **D8 and D9
are therefore BLOCKED on one owner decision (OD-18), not PASS**, and this trajectory is not "ready for owner review"
in the sense of §13 of the assignment until that decision is taken. The prepared patch is in the evidence.

**This report does not sign off M5.2 WS1.** The owner decisions, data-quality acceptance and milestone sign-off
remain outside it (§18).

Statuses: **PASS** (measured, reproducible) · **FAIL** · **BLOCKED** (needs an owner decision or external action) ·
**NOT RUN** · **NOT VERIFIED**.

Evidence: `.ci-work/m5-2/ws1-final-security-closure/trajectory-session-1cb29d50/` (git-ignored; `MANIFEST.md` lists
every file with command, tool, time, exit code and SHA-256; `scripts/build_manifest.py --verify` re-hashes them).
Paths written `evidence/…` and `logs/…` below are relative to that directory.

---

## 1. Starting commit and worktree identity

| Item | Value |
|---|---|
| Workspace | `/home/christinendungu/src/PE`, branch `main` |
| HEAD at start | `d55b59ed1a672c91ef84a8c34e1fbdc32c38c12e` — the required commit ("feat(identity): harden M5.2 WS1 residual controls"); parent `616a882` |
| Working tree at start | clean; no stash; nothing staged |
| `git worktree list` | one entry — this directory. The assignment asks for a separate worktree per trajectory; this session was started in this directory, as in the earlier rounds, and worked only here. No other checkout or worktree was read or written |
| Trajectory subdirectory | `trajectory-session-1cb29d50` (the session's identifier; this session was not told whether it is "A" or "B") |
| Competing trajectory | not inspected, not copied |

`evidence/00-baseline.txt`.

## 2. Final source revision under test

HEAD is still `d55b59e`; the candidate is that commit plus the uncommitted changes listed in §3. The final gates and
suites of §12 and §15 ran on that tree; the manifest records the SHA-256 of `git diff HEAD` and of the untracked
files at the moment it was generated, so the tested source can be re-identified.

## 3. Changed files and diff statistics

`git diff --shortstat` against `d55b59e`: **72 tracked files changed, 1 809 insertions, 1 450 deletions** (890 of the
deletions are the 44 resolved entries removed from the vulnerability baseline); **4 files added** (untracked).
Nothing is staged. 27 of the modified Python files gained comments only (their syntax tree is identical to
`d55b59e`); 25 have executable changes.

| Workstream | Files |
|---|---|
| **1 — rate limiting** | `twin/api/limits.py` (rewritten limiter: `allow`, `reserve`, `Reservation`, overflow bucket, `limit_key`), `twin/api/auth.py` (reserve → settle / release); added `twin/tests/test_twin_api_rate_limit_atomicity.py` |
| **2, 3 — vulnerability gate** | `ci/scripts/vuln_gate.py`, `ci/tests/test_vuln_gate.py` |
| **4 — Bandit** (code fixes) | `twin/identity/datasets.py`, `importer.py`, `sample.py`; `twin/inventory/ingest.py`, `pipeline.py`, `matching.py`, `reports.py`; `ops/preflight.py`, `ops/backup/media_refs.py`, `ops/backup/benchmarks/dr_bench.py`; `dev/m5/common.py`, `concurrency_benchmark.py`, `migration_acceptance.py`, `security_acceptance.py`, `source_identity.py`; `dev/bench/backup_credential_bench.py`, `db_readiness_bench.py`, `insar_bench_common.py`, `m4_r2_bench.py`, `twin_spatial_bench.py`; `dev/scripts/download_m3_environmental.py`; added `twin/tests/test_identity_import_injection.py` |
| **4 — Bandit** (reviewed annotations only, no executable change) | `twin/crs_validation.py`, `twin/identity/admission.py`, `twin/inventory/engine.py`, `quality.py`; `ops/backup/benchmarks/bench_lock.py`, `media_archive.py`, `pg_backup.py`, `pg_restore_drill.py`, `ops/db/connection_security.py`, `ops/monitoring/probe.py`; `dev/m5/_bench_unit.py`, `compare_import.py`, `identity_benchmark.py`, `import_benchmark.py`; `dev/bench/db_verification_bench.py`, `m3_ingest_bench.py`, `insar_dataset_bench.py`, `insar_incremental_bench.py`, `insar_load_bench.py`, `insar_memory_bench.py`, `insar_response_equivalence.py`, `insar_scale_bench.py`; `dev/m3qa/licences.py`, `soil_native.py`; `InSAR-Final-main/backend/scripts/check_coverage.py`, `datasets.py`; `weespas/scripts/legacy_adoption.py` |
| **4 — suppression audit and records** | `ci/scripts/nosec_gate.py`, `ci/tests/test_nosec_gate.py`, `ci/security.sh` (step renamed `sast-nosec-audit`), `ci/security/nosec-inventory.json`; added `ci/security/bandit-closure-ledger.json` |
| **5 — dependencies and runtime** | `weespas/requirements.txt` (Pillow 13.0.0), `ci/constraints/weespas.txt` (regenerated on Python 3.12), `ci/constraints/twin.txt` (pytest 9.2.0), `ci/lib.sh` and `ci/lock-python.sh` (a Python per service), `.github/actions/setup/action.yml` (installs 3.12 and 3.10), `ci/security/vulnerability-baseline.json` (44 resolved entries removed), `weespas/scripts/backfill_avatar_downscale.py` (a comment) |
| **Reporting (D13) and regression** | `twin/tests/test_database_privilege_boundary.py` (role-by-table matrix and its assertions), `ci/baselines/test-floors.json` (Twin 551 → 571) |
| **Documentation** | `README.md`, `ci/README.md`, `ci/SECURITY_BASELINE.md`, `ci/TEST_INVENTORY.md`, `dev/README.md`, `docs/…/m5-2/owner-decision-register.md` (update appended); added `docs/…/m5-2/ws1-final-security-closure-report.md` |

**Not changed:** `dev/scripts/download_m3_inputs.py` (byte-identical); migrations 0001–0010; the bandit and ruff
baselines; `dev/m3qa/tests`; any key, secret or credential; the gateway configuration and the twin route; Commerce,
Mobility and InSAR application code; the earlier reports and the earlier evidence directories.

Outside the repository's tracked files: Python 3.11.18 and 3.12.16 under `.ci-work/python/` (git-ignored); the CI
virtualenvs under `.ci-work/venvs/` were rebuilt from the locks by the CI scripts.

## 4. The atomic rate-limit design (Workstream 1)

**The defect** (`twin/api/limits.py`, `twin/api/auth.py` at `d55b59e`). `WindowLimit.allow()` called `exceeded()`
and then `record()` — two critical sections. The authentication path asked `exceeded(client)` before any work and
called `record(client)` after a failure. Any number of simultaneous requests could pass the check before one of
them recorded anything.

**The design.** One invariant, held under one lock per limiter:

> for every key, at every instant: counted events in the window + reservations in flight ≤ limit

| Operation | Used for | What happens in ONE critical section |
|---|---|---|
| `allow(key)` | an event that is known when it is asked for — a reviewer's decision request | trim the window; if events + reservations ≥ limit → refuse; else count the event |
| `reserve(key)` → `Reservation` or `None` | an event known only later — "was this authentication a failure?" | trim; if events + reservations ≥ limit → `None`; else add one reservation |
| `Reservation.settle()` | the attempt was a counted failure | the reservation becomes one event stamped now |
| `Reservation.release()` | the attempt does not count | the reservation is dropped |

- **Why reservations and not a per-client lock.** A per-client lock would have to be held while the token is
  verified and the session authority is asked (up to seconds): one slow request would stall every other request of
  that client. A reservation occupies capacity while the work runs *without* any lock; the lock guards a few
  dictionary operations only and is never held across token verification, the authority call or the database.
- **Every path ends the reservation.** `authenticate()` wraps the work in `with reservation:`; leaving the block
  releases whatever was not settled — on success, on a 503, on an unexpected exception. `settle()` and `release()`
  are idempotent and the first one wins.
- **The consequence, stated.** Attempts in flight count against the allowance: a client can have at most
  (limit − its failures in the window) authentications under way at once; one more is answered 429 until the others
  are decided. With the default limit of 60 a client that has not been failing is never affected in practice (a
  uvicorn worker runs at most 40 synchronous requests at a time); a client that is one failure from being cut off can
  have one request in flight. This is what makes "100 simultaneous bad attempts → exactly 10" possible.
- **Expiry.** Events leave the window after `window_s`. A reservation neither settled nor released within
  `reservation_ttl_s` (120 s; a caller that died) is reclaimed. If such a caller settles later, the failure is still
  counted — accounting is never lost.
- **Bounded memory, never fail-open.** A key exists only while it has an event in the window or a reservation in
  flight (a successful request leaves nothing behind). At most `max_keys` (10 000) keys are tracked individually.
  When the table is full of live keys, a key that is not in it is accounted in **one shared overflow bucket with the
  same limit** — stricter for the newcomers, never absent; keys that have their own bucket keep it. At `d55b59e` a
  full table meant "not tracked — fail open".
- **A client cannot mint keys.** The key is derived from the client address by `limit_key()`: an IPv4 address is its
  own key; an IPv6 address is limited by its /64 (one subscriber routinely holds a whole /64 — a key per address
  would give that client 2⁶⁴ allowances and as many table entries). The address itself still comes from
  `client_address()`, unchanged: forwarded headers are honoured only from configured proxies, the right-most
  untrusted hop is the client, the gateway's own address is never a key.
- **What it still is not.** A per-process backstop. With N workers the effective limit is N-fold; the shared limit
  belongs at the gateway. The gateway directives remain proposals inside the disabled block, the twin route remains
  disabled, and nothing was exposed.

## 5. Concurrency tests: parameters and exact counts

`twin/tests/test_twin_api_rate_limit_atomicity.py` — 16 tests, all passing, inside the Twin suite (§12). No test
sleeps or depends on scheduler timing: threads are released together by a barrier and the worst interleaving is
**forced** — a test clock holds every thread at its first clock reading until all are there (all have started before
any decides), and holds a thread that reads the clock a second time (what a check-then-record limiter does before
recording) until all are there too. In the API tests the admitted attempts are held *inside* the signature check or
the authority call until all of them are in flight together. A barrier that is not filled within 60 s is an error,
never a pass.

| Test | Limit | Simultaneous | Admitted / reaching the outcome | Refused | Also asserted |
|---|---:|---:|---|---:|---|
| **A1** `allow()` — one key | 10 | 100 | **exactly 10** | **90** | no later call is admitted; repeated for 25 rounds: 10 / 90 every time |
| A1 `reserve()` — one key | 10 | 100 | exactly 10 reservations | 90 | after 4 are settled and 6 released, 40 simultaneous callers get exactly 6 |
| **A2** bad signatures through the API (one client address) | 10 | 100 | **exactly 10 × 401** | **90 × 429** | **exactly 10 signature verifications**; the authority asked 0 times; afterwards a *valid* token from that address is 429 without any work |
| A2 revoked sessions through the API | 10 | 100 | exactly 10 × 401 | 90 × 429 | the session authority asked **exactly 10** times |
| missing / malformed / expired credentials | 4 | sequential | 4 × 401, each counted | then 429 | the documented policy for missing credentials |
| **A3** valid tokens, one client | 200 | 10 sequential + **50 simultaneous** (held in flight together) | **60 × 200** | 0 | reservations were held while in flight (up to 50) and all released: keys 0, events 0, pending 0; the whole allowance of 200 real failures is still available afterwards |
| in-flight attempts use the allowance | 5 | 5 held in flight + 1 | 5 × 200 | the 6th: 429, authority not asked | served again as soon as the five are decided |
| **A4** authority unavailable | 3 | 20 sequential, then 3 simultaneous | **every one 503** | 0 × 429 | after each: keys 0, events 0, pending 0; then served at once when the authority is back, with the full allowance (401, 401, 401, 429); a fault inside authentication (500) releases too |
| **A5** expiry | 3 | — | events leave after exactly `window_s` (refused at 59.999 s, admitted at 60.0 s); abandoned reservations reclaimed at exactly the time-to-live; a late settlement is still counted; 1 000 successful visitors leave 0 keys | — | — |
| A5 key bound, table full | 3; `max_keys` 50 | 2 000 new keys, then 500 reservations | **exactly 3** (the shared overflow allowance) | 1 997; all 500 | the table never exceeds 50 keys at any step; keys with their own bucket keep their own limit exactly; usable again when the window moves on |
| A5 table full, simultaneous strangers | 10; `max_keys` 20 | 100 different new keys | **exactly 10** | 90 | table size stays 20 |
| IPv6 | 3 | 499 addresses of one /64 | exactly 3 | 496 | one key |
| **A6** isolation, through a trusted proxy | 3 | 30 from client A | 3 × 401 | 27 × 429 | client B and a direct client unaffected; A cannot change its key by prepending addresses; a forwarded header from an untrusted peer is ignored; the gateway's own address is never limited; an IPv6 client is limited by its /64 |
| decisions per reviewer (`allow`) | 6 | 40 | exactly 6 | 34 | another reviewer has their own allowance |

**Before / after with the same forced interleaving** (`evidence/rate-limit/race-before-after.txt`; five rounds each,
identical every round):

| Scenario (limit 10, 100 simultaneous) | limiter of `d55b59e` | candidate |
|---|---|---|
| ordinary admission `allow()` | **admitted 100**, refused 0 | admitted 10, refused 90 |
| authentication (check → verify → record, as `auth.py` did) | **401 × 100**, 429 × 0, **100 token verifications** | 401 × 10, 429 × 90, 10 token verifications |

The first version of the test clock held threads at their first clock reading only; under it the old `allow()` still
admitted exactly 10, because nothing separated its check from its record. The clock was corrected (second gate)
before the tests were recorded — a test that the old code passes proves nothing (§14).

## 6. Authentication reservation lifecycle

| Outcome of the request | HTTP | Reservation | Counted as a failure? | Test |
|---|---|---|---|---|
| limit already used by failures + attempts in flight | 429, before any signature check or authority call | none was given | — | A2 |
| no credentials / another scheme | 401 `missing_token` | settled | **yes** — the documented policy: a request without credentials is a failed authentication | `test_missing_and_malformed_credentials…` |
| token invalid, expired, wrong scope / issuer / audience / subject | 401 | settled | yes | A2 |
| token valid, session revoked or inactive (the authority says so) | 401 `session_inactive` | settled | yes — a revoked session is an authentication failure | A2 (revoked) |
| token valid, session in force | 200 | released | no | A3 |
| session authority unavailable | 503 | released | **no** — an outage is not a credential failure | A4 |
| unexpected fault during authentication | 500 | released | no | A4 |
| client not distinguishable (loopback / the gateway's own address without a usable forwarded address) | as above | no-op reservation | not limited here (the gateway's limit applies) | A6 |

## 7. Vulnerability disposition validation (Workstream 2)

**The defect.** The gate treated any disposition other than the empty string or `TRIAGE` as an approval:
`REJECTED`, `PENDING`, `UNKNOWN` or arbitrary text authorised an advisory.

**The rule** (`ci/scripts/vuln_gate.py`, `accepted_disposition()`; case-sensitive; the whole rule is one regular
expression matched against the whole value):

```
ACCEPTED: <rationale>
ACCEPTED pending upgrade: <rationale>
ACCEPTED, no fix available: <rationale>
```

the status token `ACCEPTED`; optionally one of exactly two qualifiers — the two the recorded baseline uses; a colon
and a space; a rationale whose first character is not white space. A value that is not a string is not an approval.
Everything else accepts nothing. A new qualifier can only be introduced by changing the rule in a reviewed change.

- All 14 distinct dispositions of the recorded baseline (125 × `ACCEPTED pending upgrade: …`, 1 ×
  `ACCEPTED, no fix available: …`) match the rule; none was rewritten, no approval was added.
- An unapproved advisory blocks (exit 1) at CRITICAL, HIGH and UNKNOWN and is reported, never listed as accepted,
  at MODERATE and LOW.
- The existing protections are unchanged and still tested: lock scope, legacy entries without locks, severity
  increases, duplicate entries, empty / malformed / incomplete scanner reports (exit 2), malformed baselines
  (exit 2 — never read as empty or approved).
- The gate's output quotes a rejected disposition as one short, single line, whatever it contains.

48 rejected values are tested, among them: `TRIAGE`, `REJECTED`, `UNKNOWN`, `PENDING` (bare and with a rationale),
empty, white space, null, a missing key, `accepted: …`, `Accepted: …`, `ACCEPTED PENDING UPGRADE: …`, `ACCEPTED`,
`ACCEPTED:`, `ACCEPTED: ` (no rationale), `ACCEPTEDreviewed`, `ACCEPTED reviewed`, `ACCEPTED:reviewed` (no space),
`ACCEPTED for now: …` (an unlisted qualifier), ` ACCEPTED: …` (leading space), `NOT ACCEPTED: …`, booleans, numbers,
lists and objects.

## 8. Safe baseline refresh (Workstream 3) — before and after

**The defect.** `--write-baseline` wrote the newly observed severity and kept the old disposition: an advisory that
became more severe was accepted again by the refresh.

**The rule now.** `--write-baseline` records; it never approves.

| Situation of an existing entry | Written |
|---|---|
| observed severity **higher** than the approved one (ordering LOW < MODERATE < HIGH < CRITICAL < UNKNOWN), or the recorded severity is not a severity | the observed severity; disposition `TRIAGE`; the former values kept as `previous_disposition` / `previous_severity` / `triage_reason` for the person who triages (the gate never reads them) |
| same or lower severity, valid approval | the observed severity; the approval kept **only for the locks it already listed** that still carry the advisory |
| the advisory now also appears in another lock | that lock is **not** added |
| disposition was not an approval (`TRIAGE`, `REJECTED`, `PENDING`, malformed) | a string is kept as it was; anything else becomes `TRIAGE` — never an approval |
| advisory not in the baseline | `TRIAGE` |

The same sequence against both gates (`evidence/vuln-gate/severity-refresh-before-after.txt`) — an advisory accepted
at HIGH, then observed at CRITICAL, then `--write-baseline`, then the normal gate:

| | gate of `d55b59e` | candidate |
|---|---|---|
| entry before the refresh | `severity: HIGH`, `disposition: "ACCEPTED pending upgrade: reviewed at HIGH"` | the same |
| normal gate before the refresh | exit 1 (blocks) | exit 1 (blocks) |
| entry after `--write-baseline` | `severity: CRITICAL`, `disposition: "ACCEPTED pending upgrade: reviewed at HIGH"` | `severity: CRITICAL`, `disposition: "TRIAGE"`, `previous_severity: HIGH`, `previous_disposition: "ACCEPTED pending upgrade: reviewed at HIGH"` |
| normal gate after the refresh | **exit 0 — accepted silently** | **exit 1 — blocks** |
| the same, HIGH → UNKNOWN | exit 0 — accepted silently | exit 1 — blocks |

## 9. The inherited Bandit findings (Workstream 4)

### 9.1 Fresh scan and reconciliation with the previous figure

The pinned bandit 1.9.4, the exact command of `ci/security.sh sast`, on the starting commit
(`evidence/start-security-gates/sast/`): **465 findings; 199 in the recorded baseline; 82 (file, rule) pairs above
it, holding 267 findings, in 34 files**; 0 HIGH. This is exactly the set the previous reports named — the count was
derived from the scan, not assumed; every one of the 82 pairs has a recorded count of 0, so all of its findings are
above the baseline. A further 110 findings were hidden by `# nosec` comments, 72 of them recorded as "inherited, not
reviewed" (36 comments without a reason).

### 9.2 Method

Each finding was read in the source — every interpolated value, argument vector and URL traced to where it comes
from, callers included — and given one outcome: **fixed** (code changed), **verified false positive** (a
`# nosec B###: <reason specific to that line>` on the reported line, recorded per pair in
`ci/security/nosec-inventory.json`), or **owner decision** (left visible). The 72 older suppressions were reviewed the
same way. The record is `ci/security/bandit-closure-ledger.json` — 339 rows, one per finding, each with file, rule,
line at `d55b59e`, line now, outcome, what is interpolated / executed / opened and where it comes from, the change
made, and how to verify it. The review was done in five file groups in parallel; every executable change was then
re-read centrally (an AST comparison separates the 25 files whose code changed from the 27 that only gained
comments), and the suites of §12 ran on the result.

Not done, as instructed: the ratchet baseline was not raised or regenerated; no rule was disabled; the scan scope is
unchanged; no file- or block-level suppression was added; nothing was closed merely because it is old.

### 9.3 Result

| | Above the baseline at `d55b59e` | Older suppressions |
|---|---:|---:|
| findings | 267 (82 pairs) | 72 |
| **fixed in code** | **46** | 6 |
| **verified false positive** (reviewed suppression) | **216** | 66 |
| **owner decision — NOT closed** | **5** (3 pairs, one file) | 0 |
| pairs closed | 79 of 82 | — |

Per rule (above the baseline):

| Rule | What it reports | Findings | Fixed | False positive | Open |
|---|---|---:|---:|---:|---:|
| B608 | SQL built from strings | 145 | 13 | 132 | 0 |
| B603 | subprocess call without a shell | 46 | 2 | 44 | 0 |
| B607 | executable found through `PATH` | 15 | 15 | 0 | 0 |
| B101 | `assert` used as a runtime check | 14 | 14 | 0 | 0 |
| B311 | `random` | 14 | 0 | 13 | 1 |
| B404 | `import subprocess` | 12 | 0 | 12 | 0 |
| B310 | `urlopen` | 10 | 1 | 6 | 3 |
| B110 | `try` / `except` / `pass` | 4 | 0 | 3 | 1 |
| B108 | path under `/tmp` | 4 | 0 | 4 | 0 |
| B405 | XML import | 1 | 1 | 0 | 0 |
| B105, B104 | string that looks like a password; "bind to all interfaces" | 2 | 0 | 2 | 0 |

Per area: `twin/inventory` 73 (7 fixed) · `dev/m5` 73 (14) · `dev/bench` 47 (15) · `twin/identity` 36 (3) ·
`dev/scripts` 19 (5 fixed, **5 open**) · `ops` 14 (2) · `dev/m3qa` 3 (comment only) · `twin/crs_validation.py` 2.
The status of each of the 82 pairs is in `evidence/bandit-82-pairs-status.md`.

### 9.4 Not false positives: genuine weaknesses found and fixed

| Where | Weakness | Fix | Regression evidence |
|---|---|---|---|
| `twin/identity/importer.py` `deep_verify` (hidden by a bare `# nosec B608`) | the CASE built from the **manifest's source keys** went through psycopg2 `mogrify`: a key containing `%(county_key)s` was expanded as a placeholder inside the quoted literal — SQL injection from a run manifest during `verify --deep` | `%` is doubled before `mogrify` | `test_a_percent_sign_in_a_manifest_source_key_is_text_not_a_placeholder` — fails at `d55b59e` |
| `twin/identity/datasets.py` `load_select`, `importer.check_columns` | for the three diagnostics datasets every **column name of the imported Parquet file** was written unquoted into a DuckDB SELECT (DuckDB expressions can read local files) | names must be plain identifiers; refused before registration, and again in the renderer | `test_the_importer_refuses_a_diagnostics_file…` — fails at `d55b59e` |
| `twin/identity/sample.py` `build_sample` | the same, for every dataset | the same check | `test_the_sampler_refuses_a_file…` — at `d55b59e` the injected `(SELECT 1)` reaches the statement |
| `twin/inventory/ingest.py` `bbox_predicate` | on `--resume` the bounding boxes are read back from `state.json` and were formatted into SQL unchecked | only finite numbers are formatted | Twin suite (resume paths) |
| `dev/m5/concurrency_benchmark.py` | `assert I.import_run(…)["status"] == "PASS"` — under `python -O` the **import itself** would not have run | explicit call and check | — (developer tool) |
| `dev/m5/security_acceptance.py`, `migration_acceptance.py` | values returned by the database were formatted into probe SQL | bound parameters | both tools re-run (§12) |
| `dev/bench/backup_credential_bench.py` (older suppressions) | `--before <rev>` reached `git archive` unchecked (a value starting with `-` is an option, e.g. `--remote`); a manifest table name was interpolated unescaped | option-like values refused; identifier quoted | — (developer tool) |
| `dev/bench/twin_spatial_bench.py` | `--shared-buffers` went into `pg_ctl -o`, which is passed through a shell | validated against a size pattern | — (developer tool) |
| `dev/bench/insar_bench_common.py` (older suppressions) | a lock file under `/tmp` was opened following symlinks | `O_NOFOLLOW` | — (developer tool) |
| `dev/scripts/download_m3_environmental.py` | a mirror-manifest URL can come from a CLI option and reached `urlopen` unchecked; GDAL tools were found through `PATH` on each call | http/https only; tools resolved once | M3 QA suite |
| 14 × B101 | runtime checks written as `assert` (`ops/preflight.py`, benchmarks) | explicit `raise` with the same message | Weespas suite (`ops/preflight`) |
| 15 × B607 | `git`, `tar`, `redis-server`, `gdalinfo`, `gdal_translate` started by bare name | resolved once with `shutil.which`, absolute path, clear failure when missing (`PATH` itself remains the operator's environment) | Twin and M3 QA suites |

None of these was reachable by an API client. The three importer / sampler paths are reachable by whoever supplies a
run directory to the import tools.

### 9.5 The five findings that are NOT closed (blocker)

All in `dev/scripts/download_m3_inputs.py`, which is byte-identical to `d55b59e`:

| Line | Rule | Assessment |
|---|---|---|
| 149 `head_size()`, 296 `download_resumable()` | B310 | **real, low severity**: the URL can be one that a remote response named — the geoBoundaries API's `staticDownloadLink` (checked only for being non-empty) or an href of the CHIRPS directory index (`urljoin` keeps an absolute href's scheme and host) — and there is no scheme check: a hostile or compromised response could point the tool at `file://` or `ftp://` |
| 121 `fetch_bytes()` | B310 | false positive: every caller passes one of three https constants |
| 113 | B311 | false positive: jitter of a retry delay |
| 111 | B110 | false positive: an unparsable `Retry-After` header falls through to the computed backoff |

Why it is open: that file was to be preserved, and when the minimal change was attempted the edit was refused by the
permission system. It was not worked around. The prepared change —
`evidence/owner-decisions/PROPOSED-download_m3_inputs.patch`: one http/https check in `make_request()` (all three
`urlopen` calls go through it) and five reasoned annotations — gives 0 findings on a scratch copy. Applying it (and
re-running M3 QA and the SAST gate) is the owner's decision: **OD-18**. Until then `sast-bandit` exits 1 on exactly
`download_m3_inputs.py :: B110 (1), B310 (3), B311 (1)`.

### 9.6 The suppression audit, strengthened

`sast-nosec-audit` (the step was `sast-bandit-suppressions`; `ci/scripts/nosec_gate.py`):

- a pair's inventory disposition must read `REVIEWED: <conclusion>`; `INHERITED`, `TRIAGE`, empty or anything else
  fails as **untriaged** (before: any text but `TRIAGE` passed);
- the allowance for 36 older comments without a reason is removed — every `# nosec` in the scanned tree names its
  rule and gives a reason, and a test asserts it over the whole tree;
- unchanged: no pair may suppress more than is recorded; a suppressed HIGH finding needs
  `high_severity_reviewed`; truncated or mismatched scans are refused.

Recorded now: 334 suppressed findings in 113 pairs (was 110 in 59), all `REVIEWED`; one HIGH
(`dev/bench/backup_credential_bench.py` B202 — extraction of this repository's own `git archive` output into a
fresh temporary directory; the new check on `--before` also closes the route by which another archive could have
been named).

### 9.7 What the scan holds now

203 findings: the **198** that the recorded baseline has always covered — triaged in `ci/SECURITY_BASELINE.md`
("Static analysis": every HIGH and MEDIUM read individually, LOW by category) on 2026-11-06 and **not re-read one
by one in this task** — and the **5** of §9.5. One baseline pair is now better than recorded
(`join_insar.py` B608 1 → 0, since before this task); the baseline file was left untouched.

Observed during the review, **not reported by Bandit and not changed** (each is self-inflicted only — the person
running a local tool): `twin/inventory/engine.py` `connect()` writes `--memory-limit` and the temp directory into a
DuckDB `SET` without quoting; `dev/m5/_bench_unit.py` builds a `DROP DATABASE` name from `--label`;
`twin/identity/sample.py` joins manifest output paths to the output directory without a containment check;
`ops/backup/pg_backup.py` starts `gpg` by bare name; `ops/monitoring/probe.py` opens URLs from the operator's
configuration without a scheme check.

## 10. Dependency scan across every lockfile (Workstream 5)

OSV-Scanner 2.7.0 (pinned, SHA-256 verified), `--all-packages`, online OSV database, all nine locks; the gate
verifies that each of them shows packages in the report.

| | At `d55b59e` | Candidate |
|---|---|---|
| Gate | **FAIL** (exit 1) | **PASS** (exit 0) |
| Advisories | 129 (12 CRITICAL, 61 HIGH, 50 MODERATE, 6 LOW) | **82** (7 CRITICAL, 37 HIGH, 34 MODERATE, 4 LOW) |
| Not accepted by the baseline | 4 — 1 blocking (`pillow` HIGH), `pillow` MODERATE, `tornado` LOW, `pytest` MODERATE in the twin lock | **0** |
| Unapproved CRITICAL / HIGH / UNKNOWN | 1 | **0** |
| Locks verified as scanned | 9 of 9 | 9 of 9 |
| Baseline entries | 126 | 82 (44 removed as resolved: their package version is in no lock any more) |
| Approvals added, locks added to an approval, baseline refreshed | — | none, none, not used |

What was changed to get there — fixes, not acceptances:

| Package | Lock | Before → after | Advisories closed | How |
|---|---|---|---|---|
| `pillow` | Weespas | 12.3.0 → **13.0.0** | GHSA-xcvg-w56q-r89m (HIGH, blocking), GHSA-wqgw-9xfh-qf2g (MODERATE) and the 41 baseline entries (5 CRITICAL, 23 HIGH, 13 MODERATE) | 13.0.0 is the only fixed release and needs Python ≥ 3.11 → **Weespas moved to Python 3.12** |
| `tornado` | Weespas | 6.5.10 → 6.6.1 | GHSA-5cjw-f85j-cv6r (LOW, new) and 3 baseline entries | 6.6 needs Python ≥ 3.11 — possible with the same move |
| `tomli` | Weespas | 2.5.0 → not installed | — | a backport Python 3.12 does not need |
| `pytest` | Twin | 8.3.4 → 9.2.0 (+ `Pygments` 2.21.0, its new dependency) | GHSA-6w46-j5rx-g56g (MODERATE) in the twin lock, where it had never been triaged | the version the InSAR lock already uses |

### 10.1 What remains in the scan (reported in full, unchanged)

82 advisories, every one an existing baseline entry for the locks it lists, with the disposition
"ACCEPTED pending upgrade: …" (81) or "ACCEPTED, no fix available: …" (1). **These are the CI author's dispositions of
2026-11-06; none is an owner approval** (OD-9). By lock (an advisory in several locks is counted in each):

| Lock | CRITICAL | HIGH | MODERATE | LOW | Packages (advisories) |
|---|---:|---:|---:|---:|---|
| `ci/constraints/weespas.txt` | 2 | 15 | 9 | 1 | pyasn1 0.6.3 (7), starlette 0.27.0 (7), cryptography 46.0.7 (4), python-jose 3.3.0 (3), anyio 3.7.1 (2), ecdsa 0.19.2, fastapi 0.104.1, idna 3.12, pytest 8.3.4 (1 each) |
| `ci/constraints/commerce.txt` | 2 | 13 | 15 | 2 | PyJWT 2.9.0 (17), starlette 0.27.0 (7), cryptography 46.0.7 (4), anyio 3.7.1 (2), fastapi 0.104.1, pytest 8.3.4 (1 each) |
| `ci/constraints/mobility.txt` | 2 | 13 | 15 | 2 | the same packages and versions as commerce |
| `ci/constraints/twin.txt`, `insar.txt`, `tools.txt`, `ci/e2e-tools/package-lock.json` | 0 | 0 | 0 | 0 | none |
| `InSAR-Final-main/frontend/package-lock.json` | 1 | 0 | 0 | 0 | maplibre-gl 4.7.1 (runtime; the fix is two major versions away) |
| `weespas-frontend/package-lock.json` | 3 | 16 | 16 | 2 | vite 5.4.21 (8), brace-expansion (6), js-yaml (4), nanoid (3), react-router 6.30.3 (3), tinypool 0.8.4 (2), browserslist (2), postcss (2), vitest 1.6.1, react-router-dom, @remix-run/router, esbuild, @babel/core, source-map-js, baseline-browser-mapping (1 each) |

The exact per-lock table of the final scan is `evidence/security-gates/deps/vulnerabilities.md`; the figures above
are taken from it (`evidence/dependencies/advisories-by-lock.txt`).

## 11. Pillow: final locked version and proof of the advisory's status

| Check | Result | Evidence |
|---|---|---|
| Advisory | GHSA-xcvg-w56q-r89m, HIGH, "Heap buffer overflow saving TIFF with libtiff when tags override image size"; affected: every version before **13.0.0**; not withdrawn (OSV record, modified 2026-11-27) | OSV API query, §10 scan |
| Fixed releases | 13.0.0 only (PyPI: 12.3.0 is the last release with Python 3.10 wheels; 13.0.0 `requires_python >= 3.11`, no cp310 wheel) | PyPI metadata |
| `weespas/requirements.txt` | `Pillow==13.0.0` | file |
| `ci/constraints/weespas.txt` | `pillow==13.0.0`; first line "LOCK … — Python 3.12" | file; `evidence/dependencies/weespas-lock-diff.txt` (three lines differ from the lock of `d55b59e`) |
| Installed in the CI environment | Python 3.12.16, Pillow 13.0.0 (WebP, AVIF, JPEG decoders present), tornado 6.6.1; lock check "76 installed, 76 pinned" | `lock-weespas` step of every Weespas job |
| Scan of the final tree | no advisory for `pillow` in any lock | `evidence/security-gates/deps/` |
| Not done | the advisory was not added to the baseline; nothing was accepted | `git diff` of the baseline: deletions only |

**The runtime change.** Least disruptive option that exists: only Weespas has Pillow, so only Weespas moved.

- `ci/lib.sh pe_python_version`: Weespas 3.12, every other service 3.10. Each lock states its Python in its first
  line and `pe_setup_venv` refuses a lock that disagrees; `ci/lock-python.sh` generates each lock with its service's
  interpreter. The interpreter is found as `python3.12` on `PATH` (the CI setup action now installs 3.12 and 3.10,
  3.10 remaining the default `python3`), `$PE_PYTHON`, or a project-local interpreter under `.ci-work/python/`.
- The Weespas lock was regenerated on 3.12 **seeded with the previous lock**: 73 of 76 pins are identical.
- Verified on 3.12: the complete Weespas suite and the Weespas-PostgreSQL suite (§12); `flower`, `celery`, `uvloop`,
  `httptools`, `uvicorn`, `passlib`, `jose`, `geoip2`, `duckdb`, `alembic` import.
- On this host: Python 3.12.16 and 3.11.18 were installed under `.ci-work/python/` with `uv` (project-local,
  git-ignored; two convenience links that `uv` placed in `~/.local/bin` were removed again). No system package was
  changed.
- **Not verified, and the owner's / operations' action:** the deployed Weespas runtime (OD-19). A deployment that
  stays on Python 3.10 cannot install this lock — it fails at install time rather than running the old Pillow.

## 12. Mandatory test commands: counts, exit codes, timestamps

Every row is one execution, generated from the evidence by `scripts/report_results.py` (`logs/chain.log` holds
the exit code, duration and end time of every job; each job's `summary.json` holds its steps and counts). All ran
on the candidate tree (HEAD `d55b59e` + the changes of §3); no code changed after the first of them started
(07:01 UTC) — only documents, which the last gate runs of §15 cover.

| Job | Command | Run | Exit | Ended (UTC) | Duration | Tests: total / passed / failed / errors / skipped | Steps that did not pass |
|---|---|---|---:|---|---:|---|---|
| `ci-selftests` | `python3 -m unittest discover -s ci/tests -v` | 1 of 2 | 0 | 2026-11-30T07:01:37Z | 15 s | — | — |
| `ci-selftests` | `python3 -m unittest discover -s ci/tests -v` | 2 of 2 | 0 | 2026-11-30T08:31:41Z | 14 s | — | — |
| `twin-ci` | `ci/test-backend.sh twin` | 1 of 1 | 0 | 2026-11-30T07:33:15Z | 1898 s | twin: 571 / 571 / 0 / 0 / 0 | none |
| `weespas` | `ci/test-backend.sh weespas` | 1 of 1 | 0 | 2026-11-30T07:38:56Z | 341 s | weespas: 1069 / 1069 / 0 / 0 / 0 | none |
| `weespas-postgres` | `ci/test-backend.sh weespas-postgres` | 1 of 1 | 0 | 2026-11-30T07:47:20Z | 504 s | weespas-postgres: 542 / 542 / 0 / 0 / 0 | none |
| `insar-frontend` | `ci/test-frontend.sh insar-frontend` | 1 of 1 | 0 | 2026-11-30T07:48:09Z | 49 s | insar-frontend-unit: 49 / 49 / 0 / 0 / 0 | none |
| `database-acceptance` | `dev/m5/identity_db_acceptance.py --out …` | 1 of 1 | 0 | 2026-11-30T08:19:50Z | 1901 s | — | — |
| `m5-security-acceptance` | `dev/m5/security_acceptance.py --out …` | 1 of 1 | 1 | 2026-11-30T08:19:52Z | 2 s | — | — |
| `m5-migration-acceptance` | `dev/m5/migration_acceptance.py --out … --repetitions 1` | 1 of 1 | 1 | 2026-11-30T08:19:54Z | 2 s | — | — |
| `twin-e2e-run1` | `PE_SKIP_NPM_CI=1 ci/test-twin-e2e.sh` | 1 of 1 | 0 | 2026-11-30T08:22:19Z | 145 s | twin-e2e: 14 / 14 / 0 / 0 / 0 | none |
| `twin-e2e-run2` | `PE_SKIP_NPM_CI=1 ci/test-twin-e2e.sh` | 1 of 1 | 0 | 2026-11-30T08:24:38Z | 139 s | twin-e2e: 14 / 14 / 0 / 0 / 0 | none |
| `security-sast` | `ci/security.sh sast` | 1 of 1 | 1 | 2026-11-30T08:25:37Z | 59 s | — | sast-bandit FAIL(1) |
| `security-deps` | `ci/security.sh deps` | 1 of 1 | 0 | 2026-11-30T08:27:19Z | 102 s | — | none |
| `security-secrets` | `ci/security.sh secrets` | 1 of 2 | 0 | 2026-11-30T08:27:24Z | 5 s | — | none |
| `security-secrets` | `ci/security.sh secrets` | 2 of 2 | 0 | 2026-11-30T08:31:48Z | 7 s | — | none |
| `security-config` | `ci/security.sh config` | 1 of 2 | 0 | 2026-11-30T08:27:27Z | 3 s | — | none |
| `security-config` | `ci/security.sh config` | 2 of 2 | 0 | 2026-11-30T08:31:52Z | 4 s | — | none |
| `security-workflows` | `ci/security.sh workflows` | 1 of 2 | 0 | 2026-11-30T08:27:28Z | 1 s | — | none |
| `security-workflows` | `ci/security.sh workflows` | 2 of 2 | 0 | 2026-11-30T08:31:53Z | 1 s | — | none |
| `pipeline-check` | `ci/scripts/pipeline_jobs.py --check` | 1 of 2 | 0 | 2026-11-30T08:27:28Z | 0 s | — | — |
| `pipeline-check` | `ci/scripts/pipeline_jobs.py --check` | 2 of 2 | 0 | 2026-11-30T08:31:53Z | 0 s | — | — |
| `m5-security-acceptance-rerun` | `dev/m5/security_acceptance.py --out <short path>` | 1 of 1 | 0 | 2026-11-30T08:27:56Z | 9 s | — | — |
| `m5-migration-acceptance-rerun` | `dev/m5/migration_acceptance.py --out <short path> --repetitions 1` | 1 of 1 | 0 | 2026-11-30T08:28:11Z | 15 s | — | — |
| `lock-integrity` | `scripts/lock_integrity.sh (ci/lib.sh pe_setup_venv for six environments)` | 1 of 1 | 0 | 2026-11-30T08:28:34Z | 23 s | — | — |

Read with the table:

- **Twin** — 571 tests (floor raised 551 → 571): the 551 of `d55b59e` + 16 rate-limit + 4 import-injection tests; the
  M3 QA step inside the job ran 58 tests, OK. Twin now runs on pytest 9.2.0.
- **Weespas / Weespas-PostgreSQL** — on **Python 3.12.16 with Pillow 13.0.0**: 1 069 and 542 tests, the same counts
  as on 3.10 at `d55b59e`; floors 787 and 468.
- **InSAR frontend** — `npm ci`, 49 unit tests (floor 49), `tsc -b`, production build, image-CSP check.
- **Database acceptance** — three independent runs on new clusters (`7713868179498833855`, `7713870882386133931`,
  `7713873635179245173`), 194 / 194 each.
- **CI self-tests** — 50 tests (was 33): vulnerability gate 29, suppression audit 8, ratchet 3, development key
  paths 10.
- **Browser E2E** — 2 runs, 14 / 14 each, no flaky test (the workbench exercises the changed authentication path).
- **`m5-security-acceptance` / `m5-migration-acceptance`** — the two tools whose probes now bind their values. Their
  first attempt (exit 1 after 2 s) never ran a probe: the `--out` path given by this work's own chain script was too
  long for PostgreSQL's Unix socket (107 characters). Re-run with a short working directory
  (`…-rerun`): security acceptance PASS — 131 probes, 0 failed, 192 role × object cells, 0 mismatches; migration
  acceptance PASS — 1 fresh install + 1 upgrade, 26 probes each, 0 failed.
- **Lock integrity** — all six Python environments built from their lock on the lock's Python and checked
  ("N installed, N pinned"): weespas 76 (3.12.16), commerce 35, mobility 30, insar 89, twin 33, tools 8 (3.10.12).
  The npm locks are checked by `npm ci` in the frontend job (InSAR frontend) — the Weespas frontend job was not run.
- **Not run:** Mobility, Commerce, the InSAR backend suite, the Weespas frontend and the Weespas / cross-service
  browser suites (§18 says why). They are NOT RUN, not PASS.

No floor was lowered, no assertion deleted or weakened, no test skipped or disabled (0 skipped in every suite).
Changed expectations, each tightening: two message-text assertions of the gate tests; the suppression audit's former
"legacy allowance" test now asserts that the allowance no longer exists.

Earlier executions of this task, kept in the evidence (the starting state, the mid-way gates, the Python 3.12 trial):

| Job | Command | Run | Exit | Ended (UTC) | Duration | Tests: total / passed / failed / errors / skipped | Steps that did not pass |
|---|---|---|---:|---|---:|---|---|
| `start-security-sast` | `ci/security.sh sast` | 1 of 1 | 1 | 2026-11-30T06:24:38Z | 53 s | — | sast-bandit FAIL(1) |
| `start-security-deps` | `ci/security.sh deps` | 1 of 1 | 1 | 2026-11-30T06:26:23Z | 104 s | — | deps-vulnerabilities FAIL(1) |
| `trial-weespas-py312` | `scripts/run_weespas_tests.sh tests --ignore=tests/postgres (Python 3.12 trial)` | 1 of 1 | 0 | 2026-11-30T06:37:14Z | — | — | — |
| `mid-security-deps` | `ci/security.sh deps` | 1 of 1 | 0 | 2026-11-30T06:56:41Z | 103 s | — | none |
| `mid-security-config` | `ci/security.sh config` | 1 of 1 | 0 | 2026-11-30T06:57:30Z | 49 s | — | none |
| `mid-security-sast` | `ci/security.sh sast` | 1 of 1 | 1 | 2026-11-30T06:58:22Z | 52 s | — | sast-bandit FAIL(1) |

## 13. Tool and runtime versions

| Tool | Version |
|---|---|
| Python (twin, commerce, mobility, InSAR, tools; CI scripts) | 3.10.12 |
| Python (Weespas) | **3.12.16** (project-local, `.ci-work/python/`) |
| PostgreSQL / PostGIS (disposable test clusters) | 14.24 / 3.2 |
| Redis | 6.0.16 |
| Node / npm | v22.23.2 / 12.1.0 |
| bandit / ruff | 1.9.4 / 0.17.4 |
| OSV-Scanner | 2.7.0 (SHA-256 pinned) |
| gitleaks | 8.30.1 (SHA-256 pinned) |
| actionlint | 1.7.12 (SHA-256 pinned) |
| pytest | 9.2.0 (twin) · 8.3.4 (Weespas) |
| Pillow / tornado (Weespas lock) | 13.0.0 / 6.6.1 |
| uv (used once, to fetch the Python 3.12 interpreter) | 0.13.10 |
| Host | Linux 6.6.87.2 (WSL2), x86_64 |

## 14. Failed runs, refusals and the corrections made after each

Nothing below was deleted; each is in the evidence beside the later successful run.

| # | What failed | Evidence | What was done |
|---|---|---|---|
| 1 | **SAST gate at the starting commit** — exit 1: 82 pairs above the baseline | `evidence/start-security-gates/sast/` | the subject of Workstream 4 |
| 2 | **Dependency gate at the starting commit** — exit 1: `pillow` HIGH | `evidence/start-security-gates/deps/` | the subject of Workstream 5 |
| 3 | **The first race demonstration did not expose the old `allow()`**: with a clock that held threads only at their first reading, the limiter of `d55b59e` admitted exactly 10 of 100 — the gate sat *before* its check, not *between* its check and its record. The new test would therefore have passed against the defective code | first version of `scripts/race_demo.py` output (superseded in `evidence/rate-limit/race-before-after.txt`) | the test clock gained a second gate (at a thread's second clock reading); under it the old code admits 100 of 100 in every round and the candidate exactly 10. The tests were recorded only after that |
| 4 | **Four existing gate tests failed** after the disposition rule changed — they asserted the old message text (`baseline entry has no disposition (TRIAGE)`) | terminal output of the first `ci/tests` run after the change | the two assertions now expect the new text (`baseline disposition is not an approval`); what they check — that the advisory blocks — is unchanged |
| 5 | **Four errors in the new refresh tests** — a mistake in the test's own helper call (`start()` given the severity twice) | terminal output | the helper call corrected; no gate change |
| 6 | **The edit to `dev/scripts/download_m3_inputs.py` was refused** by the permission system when attempted | this session's record; the file's `git diff` is empty | not worked around. The five findings stay open (§9.5); the change is a proposed patch for the owner (OD-18) |
| 7 | **SAST gate part-way through** — exit 1 on exactly the three pairs of that file | `evidence/mid-security-gates/sast/` | — (it is the blocker) |
| 8 | **Final SAST gate** — exit 1, the same three pairs | `evidence/security-gates/sast/` | BLOCKED on OD-18 |
| 9 | **The two M5 acceptance tools exited 1 after 2 s** in the final chain — the `--out` path this work's chain script gave them was too long for PostgreSQL's Unix-domain socket (107 characters); no probe ran | `logs/m5-security-acceptance.log`, `logs/m5-migration-acceptance.log`; the server logs of the two attempts are kept (the unused cluster files were removed) | re-run with a short working directory: both PASS (`logs/m5-*-acceptance-rerun.log`). Not a code defect |
| 10 | A review group reported its file group "not clean" because it had, correctly, refused to touch the protected file | `evidence/bandit-ledger/g2-twin-identity-m3.json` (5 rows `owner_decision`) | recorded as such |

No test of an existing suite failed in the final runs (§12). The trial of the Weespas suite on Python 3.12 passed at
the first attempt.

## 15. Security-gate summaries (final candidate)

| Gate (§8 of the assignment) | Step(s) | Result | Exit | Detail |
|---|---|---|---:|---|
| **Bandit SAST** | `sast-bandit` | **FAIL — BLOCKED on OD-18** | 1 | 203 findings, 199 recorded; **3 pairs above the baseline, all `dev/scripts/download_m3_inputs.py`** (B110 ×1, B310 ×3, B311 ×1); at the start: 465 findings, 82 pairs |
| **nosec audit** | `sast-nosec-audit` | **PASS** | 0 | 334 suppressed findings in 113 pairs, 334 recorded, every pair `REVIEWED`; 0 comments without a rule or reason |
| **Ruff SAST** | `sast-ruff` | **PASS** | 0 | 0 findings, 0 recorded |
| **Dependency vulnerability gate** | `deps-vulnerabilities` | **PASS** | 0 | 82 advisories, 82 in the baseline, 0 new, 0 blocking; 9 of 9 locks verified as scanned |
| **Lock integrity** | `lock-weespas`, `lock-commerce`, `lock-mobility`, `lock-insar`, `lock-twin`, `lock-tools` | **PASS** | 0 | every environment equals its lock, on the lock's Python (§12) |
| **Gitleaks — history** | `secrets-history` | **PASS** | 0 | every commit that carries text; default rules + the two content-bound allowlists |
| **Gitleaks — working tree** | `secrets-working-tree` | **PASS** | 0 | tracked + new, non-ignored files; the copy is verified complete before it is scanned |
| **Development configuration** | `config-dev-keys`, `config-*-keys`, `config-frontend-keys` | **PASS** | 0 | every key of every template is a real setting |
| **Production configuration** | `config-production-pins`, `config-weespas-boot-guard`, `config-twin-keys`, `config-media-origins` | **PASS** | 0 | production templates pin safe values; the Weespas boot guard refuses the unfilled template |
| **Workflow and CI syntax** | `workflows-actionlint`, `workflows-gate-parity`, `ci-scripts-syntax` | **PASS** | 0 | 15 jobs, 3 tiers; the setup action now installs Python 3.12 and 3.10. `shellcheck` is not installed on this host (the script says so and checks `bash -n`; hosted runners have it) |
| Gate self-tests | `gate-selftest` (runs before `deps` and `sast`) | PASS | 0 | 50 tests |
| Hosted GitHub Actions | — | **BLOCKED / NOT RUN** | — | account billing lock, re-checked today; the candidate is not on the remote (§18) |

The overall `ci/security.sh sast` job exits 1 because of `sast-bandit`; the other four jobs (`deps`, `secrets`,
`config`, `workflows`) exit 0. No gate was weakened: no threshold, rule set, scan scope or baseline acceptance was
changed to obtain a pass — the bandit baseline is byte-identical, the vulnerability baseline only lost entries whose
package version no longer exists in any lock, and the two gates that changed (`vuln_gate.py`, `nosec_gate.py`) became
stricter. Empty, truncated, malformed or incomplete scanner reports still fail closed (tested).

The secret, configuration and workflow gates were run once more after the last edit of this report; those runs are
the last lines of `logs/chain.log` and are in the manifest.

## 16. Evidence manifest

`MANIFEST.md` / `MANIFEST.json` in the evidence directory, generated by `scripts/build_manifest.py` **after** the
final test and gate execution. It lists every evidence file — and this report, the decision register, the closure
ledger, the suppression inventory and the vulnerability baseline — with a description, the source revision, the
command, the tool, the file's time, the exit code of the producing command and its SHA-256, and records the
SHA-256 of `git diff HEAD` and of the untracked files at that moment. `python3 scripts/build_manifest.py --verify`
re-hashes every listed file and was run after generation (0 missing or changed).

The previous evidence directories (`ws1`, `ws1b`, `ws1b-closure`, `ws1-gap-closure`, `ws1-residual-hardening`) and the
archived Trajectory B evidence were not modified.

## 17. Owner decision packet — database access to restricted (dwelling) records

**Nothing was changed.** No grant, no policy, no migration. This is the evidence and a recommendation for OD-12
(with D-5 / D-6 of the M5.1 register); the access policy is the owner's.

### 17.1 What the database allows today

Measured on a disposable database provisioned by the production procedure (`ops/db/privileges.py` + migrations
0001–0010; PostgreSQL 14.24): `evidence/database/privilege-matrix.json`, produced and asserted by
`twin/tests/test_database_privilege_boundary.py`. 85 relations owned by `twin_owner` (72 tables, 13 views).

Legend: `r` SELECT · `a` INSERT · `w` UPDATE · `d` DELETE · `D` TRUNCATE. `twin_owner` cannot log in;
`twin_migrator` holds nothing until it does `SET ROLE twin_owner`; PUBLIC holds nothing on any relation; there are no
column-level grants (0) and no row-security policies (0) — access is decided per table.

| Relations | `twin_api` | `twin_reviewer` | `twin_worker` | `twin_backup` | `twin_owner` |
|---|---|---|---|---|---|
| 47 append-only evidence tables — among them `asset_registration`, `asset_lineage`, `wsp_identity_ledger`, `identity_*`, `m4_*` evidence, `match_proposal`, `provenance`, `observation` | r | r | ra | r | rawdD |
| 18 mutable tables — `asset`, `asset_geometry_version`, `asset_hierarchy`, `asset_xref`, `attribute_assertion`, `match_run`, `m4_import`, `m4_stage_*`, `admin_unit`, `active_publication` (row guards decide which changes are allowed) | r | r | rawd | r | rawdD |
| 13 views (`v_asset_current_geometry`, `v_attribute_current`, `v_candidate_*`, `v_identity_admission`, …) | r | r | r (and the default write bits, meaningless on these views) | r | rawdD |
| 5 reference / meta tables — `data_source`, `identity_policy`, `match_validation`, `twin_schema_migrations`, `twin_database_identity` | r | r | r | r | rawdD |
| 2 request tables — `adjudication_request`, `restricted_access_audit` | r | **ra** | ra | r | rawdD |

The full role-by-table list (every relation, every role) is in the JSON under `relations`.

### 17.2 Where a dwelling record lives, and who can read it directly

| Relation | Columns | SELECT today | What of a dwelling it reveals |
|---|---|---|---|
| `asset` | asset_uid, wsp_id, kind, status, origin_class, parent_uid, valid_from, valid_to, created_at | api, reviewer, worker, backup | that the dwelling exists, its identifier, status and validity |
| `asset_registration` | asset_uid, kind, provenance_uid, basis, access_class, idempotency_key, request_sha256, actor_subject, registered_at, recorded_by | the same | on what basis and by whom it was registered |
| `asset_hierarchy` | relation_uid, parent_uid, child_uid, relation, access_class, provenance_uid, basis, actor_subject, valid_from, valid_to, recorded_at, superseded_at, recorded_by | the same | **which building or part the dwelling is in** |
| `asset_geometry_version`, view `v_asset_current_geometry` | asset_uid, version, geom, provenance_uid, valid_from, … | the same | its location / footprint, when one was recorded |
| `attribute_assertion`, view `v_attribute_current` | asset_uid, attribute, value, unit, provenance_uid, … | the same | its attributes (level, unit label — structural attributes only; anything about a person is refused at registration) |
| `asset_xref` | asset_uid, source_id, external_id, … | the same | external references, if any |
| `asset_lineage` | event_uid, event_type, from_assets, to_assets, actor_subject, … | the same | its lifecycle events |
| `wsp_identity_ledger` | wsp_id, asset_uid, kind, issued_at, issued_by | the same | that an identifier of kind dwelling was issued |
| `restricted_access_audit` | audit_uid, subject, role, action, asset_uid, reason, request_id, at, recorded_by | the same | **who read which restricted record and why** — itself sensitive |

**The bypass.** The application hides a dwelling from a non-reviewer (404, indistinguishable from "does not exist"),
requires a stated reason from a reviewer and writes an audit row before returning anything. The database does none
of this: whoever holds the `twin_api` credential — or `twin_reviewer`, or `twin_worker` — can read every row above
directly, through eleven tested paths, with no audit row. `twin_reviewer` can also read everything `twin_api` can;
its name describes what it may write. Every dwelling row that can exist today is synthetic (a real dwelling record is
refused at registration since the previous round), so no personal data is exposed now; the gap matters the day real
dwelling data is authorised.

### 17.3 Recommended least-privilege design (for the owner to accept, change or reject)

| Role | Proposed access to restricted rows | Through |
|---|---|---|
| `twin_api` (the read credential every signed-in user's request runs under) | **none** | row security on `asset`, `asset_registration`, `asset_hierarchy` (allow-list of roles; `FORCE`, so the owner-owned views are bound too) and on the tables that hang on an asset (`asset_geometry_version`, `attribute_assertion`, `asset_xref`, `wsp_identity_ledger`) — a prototype of exactly this was applied and tested on a disposable database in the previous round (all eleven paths closed; buildings unaffected; cannot be switched off by the role) |
| `twin_reviewer` | read restricted rows **only through an audited path**: a database function (owned by the owner, `SECURITY DEFINER`, fixed `search_path`) that inserts the `restricted_access_audit` row and returns the record in the same transaction — so a read without an audit row is impossible even with the credential in hand | the API's reviewer path calls that function instead of reading with `twin_api` |
| `twin_reviewer` on `restricted_access_audit` | INSERT only (today: also SELECT) | revoke SELECT; reading the audit trail becomes a separate, owner-defined role |
| `twin_worker` | read and write restricted rows (it registers units and applies decisions) | unchanged; it is the one runtime role that must see them |
| `twin_backup` | everything (it already has `BYPASSRLS`) | unchanged; the dump and its storage carry the restriction |
| `twin_owner` / `twin_migrator` | bound by the policies when `FORCE` is used | migrations that touch restricted rows must say so explicitly |

Open policy questions only the owner can answer: which roles may read restricted records at all; whether a second
person must approve; who may read the audit trail; retention; whether "that a dwelling exists" (the ledger, lineage
and counts) is itself restricted.

### 17.4 Consequences of the proposed policy for existing functionality

| Component | Consequence |
|---|---|
| Twin API, reviewer reads of a dwelling (`/v1/assets/{wsp_id}` and its sub-routes, `hierarchy?include_restricted`) | **must change**: they read with the `twin_api` credential today; under the policy they return 404 (measured in the prototype). They must go through the audited function / the reviewer credential |
| Twin API, non-reviewer paths (spatial lookup, building pages, hierarchy without restricted relations) | unchanged — they never return dwellings; public rows stay readable |
| `H.restricted_children_exist` (tells a reviewer "withheld" / "none") | must run on the reviewer path |
| Adjudication worker, registration, hierarchy operations (`twin_worker`) | unchanged |
| Start-up credential check of the API (`verify_credentials`) | should additionally assert that the read credential sees no restricted row |
| Backups and restore drills | unchanged (`BYPASSRLS`); a restored database must have the policies (they are in the schema once a migration adds them) |
| Migrations | a forward-only migration 0011 (policies, `FORCE`, the audited function, revoke of SELECT on the audit table); none was written |
| Tests | `test_KNOWN_GAP_…` (which pins today's behaviour) is replaced by the prototype's assertions; the API's dwelling tests move to the audited path |
| Benchmarks, browser E2E | the reviewer's dwelling views in the browser suite exercise the changed path |
| Performance | one policy predicate per row on seven tables for `twin_api`; not measured |

**Status: OPEN — owner decision OD-12. Not approved, not implemented.**

## 18. Remaining owner decisions and later work

None of these is decided, approved or closed by this task. The register is
`owner-decision-register.md` (same directory; an update section for this task was appended, nothing was rewritten).

### Owner decisions

| Item | Register | State |
|---|---|---|
| Database access policy and restricted dwelling-data visibility | OD-12, D-5, D-6 | open — packet in §17 |
| Change to `dev/scripts/download_m3_inputs.py` (the last five Bandit findings) | **OD-18 (new)** | open — **blocks D8 / D9** |
| Weespas production runtime on Python 3.12 | **OD-19 (new)** | open — deployment action; the deployed environment was not inspected |
| The 82 inherited dependency advisories (PyJWT 2.9.0, python-jose, starlette / fastapi, cryptography, maplibre-gl, the Weespas frontend toolchain) | OD-9 | open — dispositions are the CI author's, not an owner approval |
| Matching accuracy targets; the meaning of precision and recall for acceptance | D-2, D-3, OD-4, OD-8 | open |
| Performance targets and the reference environment | D-11, OD-7 | open |
| Production exposure and gateway activation; shared rate limits | OD-1, OD-2, OD-14 | open — the twin route is disabled, the gateway directives are proposals |
| Production reviewer grants | OD-3 | open — no reviewer is named; none was created |
| Second-person rule for destructive identity operations | OD-6, OD-16 | open |
| Token contract (`iss` / `aud`, a twin scope, per-service keys); Mobility revocation | OD-13, OD-15 | open |
| Licensing and legal review (ADR / legal items L-1 … L-8) | D-4 | open |
| The two secret-scan exceptions; the suppression dispositions | OD-10, OD-17 | engineering conclusions delivered; owner acknowledgement outstanding |
| Any new dependency or security-risk acceptance | — | none was made in this task |

### Later engineering work (separate tasks)

| Item | State |
|---|---|
| **M3 process crash** (native exit 139, once, 2026-11-28) | NOT REPRODUCED — ROOT CAUSE UNRESOLVED. The M3 QA step passed again in this task's Twin runs; repeated passes establish non-reproduction only. Historical evidence untouched. A dedicated reliability task (core dump on a host that allows one) is needed |
| **Real-world identity matching** | NOT VERIFIED — no approved labelled data. Automatic identity merging does not exist and was not introduced |
| **Performance acceptance** | NOT RUN — no approved targets or reference environment; nothing was benchmarked in this task |
| **JWT / runtime verification of the development launchers** | NOT VERIFIED — `dev/keys/` of this checkout holds no key pair (0 PEM files before and after this task); no key was generated, copied, rotated or printed. To be verified after promotion against the existing keys |
| **Hosted CI** | BLOCKED — re-checked 2026-11-30 07:01 UTC: the newest run (scheduled, 2026-11-29 10:45 UTC, remote `main` at `5bff617`) has 21 jobs, all "failure" with 0 steps run and the annotation *"The job was not started because your account is locked due to a billing issue."* Commit `d55b59e` is not on the remote (10 local commits are unpushed) and nothing was pushed. No hosted result exists for the candidate; local CI is not hosted CI |
| Suites not run here | Mobility and the Weespas / cross-service browser suites need the development key pair (absent); Commerce and the InSAR backend suites — no executable code of theirs changed (the three InSAR backend files touched gained comments only; verified by AST comparison) |

## 19. Final D1–D13 acceptance matrix

| ID | Acceptance condition | Result | Evidence |
|---|---|---|---|
| D1 | Ordinary rate limiter: atomic admission, 100 simultaneous requests, exact allowance | **PASS** — limit 10, 100 simultaneous: exactly 10 admitted, 90 refused, 25 rounds; the code of `d55b59e` admits 100 under the same interleaving | §4, §5 (A1) |
| D2 | Concurrent authentication failures cannot exceed the limit | **PASS** — exactly 10 × 401 and 90 × 429, exactly 10 signature verifications (and exactly 10 authority calls for revoked sessions) | §5 (A2) |
| D3 | Successful and 503 requests release their reservation | **PASS** — 60 valid attempts (50 simultaneous) count nothing; 503 and a 500 release; counters back to 0 | §5 (A3, A4), §6 |
| D4 | No fail-open at key-capacity exhaustion | **PASS** — table never exceeds its bound; 2 000 keys beyond it share one allowance (exactly `limit` admitted); the same under 100 simultaneous new keys | §5 (A5) |
| D5 | Only explicitly approved dispositions authorise advisories | **PASS** — one rule; 4 accepted forms and 48 rejected values tested through the command line; all 14 distinct baseline forms recognised | §7 |
| D6 | HIGH→CRITICAL and HIGH→UNKNOWN refreshes remain blocking | **PASS** — both reset to `TRIAGE` and exit 1 afterwards; every rise in the ordering tested | §8 (C1, C2) |
| D7 | Baseline refresh never grants new lock acceptance | **PASS** — the new lock is not added and blocks | §8 (C5) |
| D8 | All previously identified inherited Bandit findings reconciled; zero untriaged | **BLOCKED** — all 267 findings (82 pairs) are individually reconciled in the ledger and none is untriaged; **5 are not closed** (owner decision OD-18: the file could not be modified) | §9 |
| D9 | Bandit, nosec audit and Ruff all exit 0 | **BLOCKED** — nosec audit 0, Ruff 0, **Bandit 1** on exactly the 3 pairs of `dev/scripts/download_m3_inputs.py` | §15 |
| D10 | Every expected lock scanned; zero unapproved CRITICAL / HIGH / UNKNOWN; dependency gate exits 0 | **PASS** — 9 of 9 locks; 0 new; exit 0; Pillow 13.0.0 installed and locked. The 82 remaining advisories are baseline entries by the CI author, not owner approvals (OD-9) | §10, §11 |
| D11 | All mandatory affected suites pass; no lowered floors or weakened assertions | **PASS** for every suite that was run (Twin 571, M3 QA 58, Weespas 1 069, Weespas-PostgreSQL 542, frontend 49 + build, database acceptance 194 × 3, CI tests 50, browser E2E 14 × 2). Mobility, Commerce, InSAR backend and the Weespas frontend / browser suites were NOT RUN | §12 |
| D12 | Complete generated report and verified evidence manifest | **PASS** | this report; §16 |
| D13 | Database access matrix and all unresolved owner decisions recorded | **PASS** (reporting) — the policy itself is OPEN and nothing was changed | §17, §18 |

**D8 and D9 are not satisfied, so this trajectory does not claim engineering completion.** The blocker is a single
owner decision with a prepared, verified patch:

- **What is blocked:** the last 5 of 267 inherited Bandit findings (3 of 82 pairs), all in
  `dev/scripts/download_m3_inputs.py`.
- **Why:** the file was to be preserved and the edit was refused when attempted; it is byte-identical to `d55b59e`.
- **Impact:** `sast-bandit` exits 1; two of the five findings are a real, low-severity weakness (URLs named by
  remote responses are opened without a scheme check in an operator-run download tool).
- **Smallest safe alternatives:** (a) apply `evidence/owner-decisions/PROPOSED-download_m3_inputs.patch` (4 lines of
  code, 5 comments; 0 findings on a scratch copy) and re-run M3 QA and `ci/security.sh sast`; (b) annotations only —
  suppresses the two real findings instead of fixing them; (c) leave the gate failing. Raising the baseline was not
  done and is not proposed.
- **Decision needed:** permission to modify that file (OD-18).

M5.2 WS1 itself remains subject to its separate owner decisions, data-quality acceptance and milestone sign-off.
