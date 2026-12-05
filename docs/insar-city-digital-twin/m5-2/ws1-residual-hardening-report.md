# M5.2 WS1 — Residual Security, Identity Integrity and Acceptance Hardening Report

> **Reader's note, 2026-12-04.** This is a historical report and is left as written. Where it says that D-1 or D-2 are open, that no admission policy or validation row is installed, or that automatic matching does not exist: **D-1 — APPROVED, 4 December 2026**, **D-2 — APPROVED, 4 December 2026**, **D-3 — DEFERRED**; migration `0015` installs the policies, the authorisation and the automatic mode ([12 §14](../12-m5-2-identity-operations.md#14-owner-decisions-d-1-and-d-2-2026-12-04)).

**Date:** 2026-11-30 · **Baseline:** `616a88270543274f869bbae67e078bf0ea7d8f3d` (`main`) · **State of this work:**
uncommitted changes in the working tree; nothing staged, committed or pushed.

**M5.2 WS1 is not accepted by this report.** It records what was found, what was fixed and tested, and what still
needs the owner, data or infrastructure. Statuses used: **PASS** (demonstrated, reproducible evidence) · **FAIL** (a
required test or control failed) · **PARTIAL** (some remediation, a material gap remains) · **BLOCKED** (needs
external infrastructure, data or owner authorisation) · **NOT VERIFIED** (insufficient evidence for a reliable claim).

Evidence: `.ci-work/m5-2/ws1-residual-hardening/` (git-ignored; `MANIFEST.md` lists every file with its command,
tool version, time, exit code and SHA-256). Paths written `evidence/…` below are relative to that directory.
"Trajectory A" is the selected implementation (commit `616a882`); "Trajectory B" is the archived, unselected one.

## Summary

- **Defects found and fixed** (each with a regression test, most with a before / after run): Weespas accepted
  foreign and RS256 tokens as access tokens; the twin API could start as a development instance by omission, sent
  tokens to the session authority over plain http in its production template, served its contract in production,
  logged no refusal, and treated every staff account as an identity reviewer; the vulnerability gate accepted legacy
  entries in every lock, ignored severity changes and passed on an empty scan; working-tree secret exceptions were
  not bound to content; the CI helper generated signing keys in the checkout; the dev key path in an example file
  pointed into another developer's home; a browser test raced the page it was testing.
- **Found, not fixable without the owner:** the API's read credential can read dwelling rows straight from the
  database (pinned by a test; real dwelling data is refused meanwhile; a row-security design is prototyped); one
  signing key and no `iss` / `aud` for every service; Mobility has no revocation path; `pillow` has no fixed release
  for Python 3.10.
- **Still failing:** the bandit ratchet (82 inherited pairs), the dependency gate (`pillow` HIGH), dwelling privacy
  at the database.
- **Not verified / blocked:** the existing development key pair (absent from this checkout — none was generated);
  the deployed environment; the M3 QA crash (not reproduced, cause unresolved); performance acceptance; real-world
  matching accuracy; hosted CI (billing lock); every owner decision (D-1 … D-12, OD-1 … OD-17).
- **Regression:** Twin 551 / 551, database acceptance 194 / 194 ×3, Weespas 1 069 / 1 069, Weespas-PostgreSQL
  542 / 542, frontend 49 / 49 + build, browser E2E 5 / 5 on the final test file. Two failures of this work's own
  making are on record with their fixes (§15). No migration was added or modified; no floor lowered; no assertion
  removed.

---

## 1. Baseline verification

| Item | Result | Evidence |
|---|---|---|
| HEAD at start | `616a88270543274f869bbae67e078bf0ea7d8f3d` — the assigned commit | `evidence/00-baseline.txt` |
| Branch, worktrees, stash | `main`; one worktree (`/home/christinendungu/src/PE`); no stash entry | same |
| Working tree at start | clean (no tracked or untracked change) | same |
| Parent | `cc001a77d71ad1dbef80e5a9f33a3bdd1c37e9a5` (WS1.b) | same |
| Paths changed by `616a882` | 34 (4 263 insertions, 1 218 deletions) — the list, name-status and numstat are recorded | same |
| A's changes present | lock-aware gate (`ci/scripts/vuln_gate.py`), port 8005 (`twin/api/__main__.py`, `dev/twin-api.sh`, `vite.config.ts`, gateway template), membership / TEMPORARY checks (`twin/api/app.py`), benchmark sampler and paired comparison (`dev/m5/identity_ops_*.py`), synthetic generator and evaluation, the three `m5-2` documents, `-X faulthandler` in the M3 QA step | checked by content |
| Tools | Python 3.10.12 · Node v22.23.2 / npm 12.1.0 · PostgreSQL 14.24 with PostGIS 3.2 (the test clusters; 18.6 client also installed, without PostGIS) · bandit 1.9.4 · ruff 0.17.4 · gitleaks 8.30.1 · OSV-Scanner 2.7.0 · actionlint 1.7.12 · GDAL 3.4.1 / NumPy 1.21.5 (system Python, M3 QA) | same |

**Two discrepancies with the assignment text, recorded rather than worked around:**

1. **A's raw evidence is not at the path named** (`~/.cache/claude-hfi/…/bb5e2e1b/.ci-work/m5-2/ws1-gap-closure/`
   does not exist). The same evidence exists in this checkout at `.ci-work/m5-2/ws1-gap-closure/` and was used
   read-only. Nothing in it or in the B archive (`~/.local/share/pe-evidence/m5-2-ws1-trajectory-b-2026-11-29/`) was
   modified.
2. **The development JWT key pair is not present.** `dev/keys/` of this checkout holds only its `.gitignore`; no
   `insar_jwt_*.pem` exists anywhere under the home directory (searched by name; no key file was opened). No key
   was generated, copied or substituted — see §11.

## 2. A / B evidence reconciliation

Sources: (1) the committed code and reports of `616a882`; (2) A's raw evidence (`.ci-work/m5-2/ws1-gap-closure/`);
(3) the B archive; (4) scans and runs made for this report on four revisions (`fe86151` pre-WS1, `00525e1` WS1.a,
`cc001a7` WS1.b, `616a882`) and on the working tree. Where they disagree, (4) decides, because it was produced with
the repository's pinned tools on exact trees (`git archive` of each commit) in one session.

| # | Discrepancy | What the evidence shows | Authoritative |
|---|---|---|---|
| R-1 | B: "37 WS1 findings hidden by `# nosec`" | At `616a882` there are **39**, not 37: +20 in WS1.a, +10 in WS1.b, +11 −2 in commit `616a882` (added: the acceptance script 8, the benchmark 2, the synthetic generator 1; removed from the comparison driver: the suppressed HIGH `B202` of WS1.b and one `B607`). B's own JSON lists 39 added findings of which 2 (`B110`) were visible to the gate in B's tree; "37" is 39 − 2 and, coincidentally, 576 − 539. B's tree was not A's: B's two visible `B110` never existed in A. After this work: **38** (one removed by changing the code). | (4): `evidence/bandit/nosec-inventory.{json,md}` |
| R-2 | A: "82 (file, rule) pairs above the baseline" | Reproduced: 465 findings, 82 pairs above the recorded baseline, 0 HIGH — at `cc001a7`, at `616a882` and in the working tree. All 82 pairs are in files whose findings are identical at `fe86151`: none is WS1's. B's figure is the same (its JSON has 82 keys). | (4), A and B agree |
| R-3 | Different bandit totals and severities | Not a disagreement about the code — different trees and modes: normal scan 467 (2 HIGH) at `fe86151` and `00525e1`; 465 (0 HIGH) at `cc001a7`, `616a882` and now (WS1.b fixed the two `B324`). `--ignore-nosec`: 539 / 559 / 567 / 576 / **575 now**. B's "467 (296 LOW)" is B's working tree with its two extra `B110`; B's "160 MEDIUM / 107 LOW" describes the 267 findings inside the 82 pairs, not a scan total. A's report never ran `--ignore-nosec`. | (4) |
| R-4 | M3 diagnostic runs: 20, 38, 48 | **A: 48** = 20 (test 28 alone) + 20 (tests 21–31) + 5 full + 3 `-X dev` — 48 rows in A's `campaign.tsv`, all exit 0. **B: 38** = 20 focused + 5 full + 10 + 3 forced-GC — B's two CSV files, all exit 0. "20" is the focused subset of either. B's 33 focused / diagnostic runs exercised the class that had already completed (R-5). This work adds 32 (§12). | raw campaign files of A and B |
| R-5 | Which test crashed | **Test 28**, `TestExtentsAndHydrology.test_corrected_extents_pass_within_the_proposed_tolerance_only_with_owner_approval`. A's and B's copies of the original log are byte-identical (SHA-256 `1d928f92…`, 32 629 bytes) and hold **27** completion marks. B's report counted 22 and named test 23 (`test_recrop_is_resumable_and_never_touches_the_original_crops`) — the lead given in the assignment. That test had completed. | `evidence/m3qa/original-crash-test-identification.txt` |
| R-6 | 20 vs 22 API routes | The application registers **20** routes of its own (18 under `/v1`, `/healthz`, `/readyz`). FastAPI adds 4 in development (`/openapi.json`, `/docs`, `/docs/oauth2-redirect`, `/redoc`): 24 route objects. At `616a882` production had 21 (20 + `/openapi.json`); now 20. B's inventory has 24 entries and its text says "20 of 20 `/v1` routes" (18 are under `/v1`). A's "22" is not a number the registration produces in any mode; it cannot be reconstructed from A's evidence (20 + two of the four framework routes is the nearest reading). | `evidence/api-route-inventory.json`, test `test_the_route_inventory_is_exactly_this…` |
| R-7 | Browser E2E: A's final runs vs B's removed assertions | B removed two `expect` lines from the session-ended test (the re-check, after the sign-in navigation starts, that the message is still shown and the workbench absent). A rewrote the test instead: it takes a snapshot in the page at the moment the session is seen as ended (message present, no workbench, no queue item, no asset identifier) and then asserts arrival at the sign-in page and two API 401s. Assertions in that test: WS1.b 9 · promoted set 11 · B 9 · **A 10**. Neither version asserts the persistence *during* the navigation any more; A asserts strictly more than WS1.b and than B. The test file is unchanged by this work (SHA-256 `c098baf6…`). | `evidence/e2e-integrity/assertion-counts.txt` |
| R-8 | Missing / overwritten E2E artifacts | A: the artifacts of the three earliest failed runs were overwritten by later runs (declared in A's report §I); the output of the original WS1.a failure was never available (session transcript unreadable). B: attempt 1's log was overwritten (only the exit line survives); runs 4–5 named in B's report do not exist. None of these was reconstructed. | A's report §I; B archive `browser-e2e/` |
| R-9 | A's 137-line reduction of the vulnerability baseline | 7 entries, all for `InSAR-Final-main/frontend/package-lock.json` only (baseline-browser-mapping 2.10.32; nanoid 3.3.12 ×2; postcss 8.5.15 ×2; postcss-selector-parser 6.1.2 ×2). A fresh scan of all 9 locks shows none of the seven package@version pairs in any lock: they are resolved, not hidden. No entry was restored. | `evidence/security-gates/deps/` (§9) |
| R-10 | Benchmark revisions vs report claims vs source hashes | The 40 hashed files of A's measured "candidate" tree are **byte-identical to commit `616a882`** (the benchmark ran on A's then-uncommitted tree: `git_head` cc001a7 + changes); the 39 of the WS1.a side equal `00525e1`. 20 of 20 runs verified. The figures in A's report reproduce from the raw files (§13). | `evidence/performance/audit-of-A-evidence.txt` |
| R-11 | B's report | 15 unresolved `@@…@@` placeholders (executive summary, performance, regression, outstanding issues and the acceptance matrix are empty); the paired performance comparison did not complete (2 warm-up runs only); several statuses have no after-run evidence. It is a source of findings, not an acceptance record. | B archive, digest in `evidence/reconciliation-notes.md` |
| R-12 | **New:** key generation by CI | Seven earlier logs (A's `final-twin-ci.log` among them) contain "generating a throwaway dev RS256 keypair in dev/keys": `ci/lib.sh pe_dev_keys` created a signing pair in the checkout whenever none existed. This assignment forbids generating keys; the helper now does so only on a CI runner or on explicit request (§11, §16). | `evidence/key-paths/` |

Classification of every finding carried into this work:

| Class | Findings |
|---|---|
| Pre-existing (before WS1) | the 82 bandit pairs; 72 suppressed findings; 126 baseline advisories; pillow / tornado advisories (pins older than WS1, advisories published after); the two secret-scan false positives; M3 QA crash (no WS1 code in that process); one RS256 key for all services, no `iss` / `aud`; Mobility offline verification; Weespas deny-list of foreign scopes; key generation by the CI helper |
| Introduced or changed by WS1 | 39 suppressed findings; vitest / tinypool advisories (WS1.a); port 8003 collision (WS1.a); the twin API itself: `TWIN_ENV` default, http to the authority, `/openapi.json`, no denial audit, staff = reviewer, telemetry scope; dwelling rows readable by the read credential |
| Fixed by A | vitest / tinypool; lock-aware gate (partly — §9); port; membership / TEMPORARY credential checks; secret-scan fingerprints made recordable; the E2E test defect |
| Identified by B, not addressed by A | the 37 (39) suppressions (X-… items of B's §H are the same as A's §H findings; B added no code for them either) |
| New in this assignment | Weespas accepts unknown-scope and RS256 tokens as access tokens (§4); legacy / severity / TRIAGE / empty-report holes in the vulnerability gate (§9); working-tree secret exceptions not bound to content (§10); CI key generation (§11); `--write-baseline` could extend an acceptance to a new lock (§9); ambiguity of the stored idempotency key (§8); unverified commit argument in the benchmark driver (§3); registration throughput bimodal (§13); published sample sizes of both plans under-powered (§14) |
| Cannot be classified confidently | the origin of A's "22 routes"; the cause of the M3 crash; the cause of the registration bimodality |

## 3. Bandit and `# nosec` — finding-by-finding disposition

Method: the pinned bandit (1.9.4) with the exact command of `ci/security.sh sast`, normal and with `--ignore-nosec`,
on `git archive` exports of four revisions and on the working tree. A finding is *suppressed* when the
`--ignore-nosec` scan has it and the normal scan does not (matched by file, rule and line). It is *WS1-attributable*
when its (file, rule) pair holds more suppressed findings than at `fe86151`. Each one was then read in the source.

| Revision | Normal scan (H / M / L) | `--ignore-nosec` | Suppressed | Suppressed added / removed in this step |
|---|---|---:|---:|---|
| `fe86151` (pre-WS1) | 467 (2 / 171 / 294) | 539 | 72 | — |
| `00525e1` (WS1.a) | 467 (2 / 171 / 294) | 559 | 92 | +20 |
| `cc001a7` (WS1.b) | 465 (0 / 171 / 294) | 567 | 102 | +10 |
| `616a882` (A) | 465 (0 / 171 / 294) | 576 | 111 | +11, −2 |
| working tree (this work) | 465 (0 / 171 / 294) | 575 | 110 | −1 |

Not every suppressed finding is WS1's (72 predate it), and none of the 39 is a confirmed vulnerability. Disposition
of the 39 (lines are those of the working tree):

| File | Rule (sev / conf) | Lines | Step | What the code does — verified in the source | Disposition |
|---|---|---|---|---|---|
| `twin/api/auth.py` | B105 (LOW / MEDIUM) | 48 at `616a882` | WS1.a | the literal `"RS256"` beside a key named `token_alg` — an algorithm name | **Removed**: the value is now `config.JWT_ALGORITHM`; no suppression remains |
| `twin/api/queries.py` | B608 (MEDIUM) | 63, 125, 187, 253, 274, 363 | WS1.a | f-strings whose only interpolations are `_geojson('<literal column>')`, the module constant `_PROVENANCE` and `BUILDING`; every value (identifiers, cursors, limits, coordinates) is a bound parameter; cursors are type-checked before use (`decode_cursor`) | **Retained** — safe; rule named, reason stated on each line |
| `twin/identity/adjudication.py` | B608 (MEDIUM) | 614, 641 | WS1.a | `{where}` is one of two literals chosen by which keyword argument is set; the argument values are bound | Retained — safe |
| `twin/identity/lifecycle.py` | B608 (MEDIUM) | 355, 370 | WS1.a | `{expr}` is `ST_GeomFromGeoJSON(%s)` or `ST_GeomFromEWKT(%s)` (two literals); the geometry text is bound | Retained — safe; the reason was missing and was added |
| `twin/identity/matching.py` | B608 (MEDIUM) | 117, 180 | WS1.a | module-level SQL assembled once from module constants with `str.format` of literal column names; run parameters are bound (`%(cfg)s`, `%(match_run)s` …) | Retained — safe |
| `dev/m5/identity_ops_benchmark.py` | B608 (MEDIUM) | 190, 205, 453, 459, 464 | WS1.a (3), `616a882` (2) | a constant column list for `pg_stat_database`; three `EXPLAIN` texts with floats computed in the function from constants | Retained — safe (developer tooling, disposable cluster) |
| `dev/m5/identity_ops_benchmark.py` | B310 (MEDIUM) | 299, 504 | WS1.a | `urlopen` of `http://127.0.0.1:<port>` — servers the benchmark started; the run's bearer token is sent there | Retained — and the reason is now enforced: the client **refuses any base that is not `http://127.0.0.1:<port>`** |
| `dev/m5/identity_ops_benchmark.py` | B311 (LOW) | 338 | WS1.a | `random.Random(52)`: a reproducible request mix | Retained — not a secret, identifier or token |
| `dev/m5/identity_ops_benchmark.py` | B404, B603 (LOW) | 36, 482 | WS1.a | `Popen` of this interpreter with module names and ports built in the function; argument vector, no shell; environment from `child_env()` | Retained — safe; reason added |
| `dev/m5/identity_ops_compare.py` | B404, B603 ×4, B607 ×2 (LOW) | 48, 87, 113, 114, 156 | WS1.b | `git` from `PATH` and this interpreter; argument vectors, no shell. **Defect found:** the `--revision LABEL=COMMIT` value went to `git rev-parse` and `git checkout` unverified — a value starting with `-` would have been read as an option | Retained, **and fixed**: `rev-parse --verify --end-of-options`; only a 40-hex commit id reaches `clone` / `checkout` |
| `dev/m5/identity_db_acceptance.py` | B404, B603 ×3, B607 ×2 (LOW) | 30, 111, 120, 168 | `616a882` | `git` with literal revisions and file names of this checkout; pytest with a fixed vector; `TWIN_*`, `PG*`, `DATABASE_URL` removed from the child environment | Retained — safe; reasons added |
| `dev/m5/identity_db_acceptance.py` | B405, B314 (LOW, MEDIUM) | 33, 130 | `616a882` | `ElementTree.parse` of the JUnit file the script's own pytest run has just written into its output directory | Retained — trusted input |
| `dev/m5/synthetic_pairs.py` | B311 ×1 (LOW) | 215 | `616a882` | a generator seeded from name / version / seed / profile: the same seed must give the same fixture | Retained — reason added |
| `dev/m5/identity_ops_compare.py` | B202 (HIGH), B607 | 81 at `cc001a7` | WS1.b | `tarfile.extractall` of a `git archive` (and its `git` call) | **Fixed by A** (replaced by a shared clone); gone since `616a882` — these two are not among the 39 |

Totals at the end of this work: **38 retained** (B608 17 · B603 8 · B607 4 · B404 3 · B310 2 · B311 2 · B314 1 ·
B405 1), **1 removed** by changing code, **2 call sites hardened**, **0 without a rule, 0 without a reason** in WS1
files. A suppression is still not a remediation, and none is owner-accepted (OD-10).

Other code A added or changed (`synthetic_matching_eval.py`, the test files, `twin/api/app.py` credential checks) was
read for the same classes of issue: `synthetic_matching_eval.py` has no finding, suppressed or not; the credential
queries are constants.

**So that this cannot happen silently again:** `ci/security.sh sast` now runs bandit a second time with
`--ignore-nosec` and holds the difference to `ci/security/nosec-inventory.json` (`ci/scripts/nosec_gate.py`). The
step fails when a (file, rule) pair suppresses more than is recorded, when a `# nosec` names no rule, gives no reason
(outside 36 recorded legacy comments, a number that may only fall), or hides an unreviewed HIGH finding — and refuses
to judge a truncated or mismatched pair of scans. The historical ratchet and its baseline (`ci/baselines/bandit.json`)
are untouched: **the ratchet still fails on the 82 inherited pairs**, as before.

Inherited, recorded but **not reviewed** here: 72 suppressed findings in `dev/bench`, `ops/backup`,
`twin/identity/importer.py` (M5.1), `InSAR-Final-main/backend/scripts`, `weespas/scripts` and others. One is HIGH
(`dev/bench/backup_credential_bench.py` B202) and was reviewed because the gate demands it: extraction of this
repository's own `git archive` in a benchmark — low risk. OD-17.

| Check | Status |
|---|---|
| Inventory of WS1 suppressions complete, each with a disposition; none unexplained | **PASS** |
| Suppression gate (new control; 6 tests of its own) | **PASS** |
| Bandit ratchet (`sast-bandit`) | **FAIL** — 82 inherited pairs, 0 HIGH; baseline not regenerated (OD-10) |
| Review of the 72 inherited suppressions | **NOT VERIFIED** (OD-17) |

## 4. JWT cross-service trust, issuer / audience and revocation

Read from the code of every issuer and verifier (file and line references are in `evidence/jwt/trust-audit.md`);
nothing was run against a live Weespas. **Three facts shape everything:** one RS256 key pair
(`insar_jwt_private/public`) signs every downstream token; **no token carries `iss`, `aud`, `iat`, `nbf`, `jti` or a
type**, and no verifier checked any of them; a scope string is the only thing that separates services.

### 4.1 Trust matrix

| | Weespas (issuer + own API) | Commerce | Mobility | InSAR data API | Twin API |
|---|---|---|---|---|---|
| Tokens it accepts | access: HS256 / `SECRET_KEY`, no scope; telemetry routes: scope `insar_telemetry` | scope `commerce_trade` (in `scope` or `scopes[]`) | scope `mobility_dispatch` (in `scope` or `scopes[]`) | scope `insar_telemetry` | scope `insar_telemetry` (`TWIN_JWT_SCOPE`) |
| Issued by | itself: access 60 min; telemetry 120 min; commerce 120 min | Weespas | **nobody in this repository** (test minters only, 600 s) | Weespas | Weespas (the InSAR client's token) |
| Claims issued | `sub role ae exp` (+`sid`); telemetry adds `scope`; commerce adds `scope scopes` (+`name`) | — | — | — | — |
| Library; algorithms | python-jose; HS256 or RS256, chosen by the token's header, one key each (no confusion path) | PyJWT; `[COMMERCE_JWT_ALGORITHM]`, default RS256 | PyJWT; `[MOBILITY_JWT_ALGORITHM]`, default RS256 | PyJWT; `[INSAR_JWT_ALGORITHM]`, default RS256 | PyJWT; RS256 **pinned at start-up** (anything else refused) |
| Verification key | `SECRET_KEY`; RS256 public key | public key (inline or path) | public key | public key | public key file (must contain `PUBLIC KEY`) |
| Required / checked | `sub`; `exp` if present (not required by the decode) | `exp`, `sub`, scope | `exp`, `sub`, scope | `exp`, `sub`, scope | `exp`, `sub` (a string), scope; `nbf` / `iat` when present; no leeway |
| `iss` / `aud` | not issued, not checked | not checked | not checked | not checked | **now**: refused when present and not the configured value; required when `TWIN_JWT_REQUIRE_ISS_AUD=true` (off) |
| Session authority | in-process decision on every request | introspection on every request; fail closed (503) | **none** | introspection on every request; fail closed | introspection on every request; fail closed; role taken from the answer only |
| What the authority checks | account active · credential epoch `ae` · session exists and not revoked · phone verified · caller's audience (commerce caller: `commerce_trade`; InSAR and twin callers: `insar_telemetry`) | ← | — | ← | ← (sub / sid of the answer must equal the token's) |
| Revocation takes effect | next request | next request | **at `exp` only** | next request | next request |
| No key configured | RS256 minting silently falls back to HS256 | 503; production refuses to boot | 503; production refuses to boot | **development: data API public**; production refuses to boot | 503 (no anonymous mode); production refuses to boot |
| Environment default | production | development | development | development | **now: must be stated** (was development) |
| Transport to the authority | — | httpx default verification; scheme not enforced | — | same; template uses loopback http | **now**: https in production (loopback http only); no redirects; CA bundle; verification cannot be disabled |

### 4.2 Can a token for one service be replayed against another?

| Token → presented to | Weespas API | Commerce | Mobility | InSAR API | Twin API |
|---|---|---|---|---|---|
| Access (HS256) | intended | refused (not RS256) | refused | refused | refused |
| `insar_telemetry` | refused on normal routes; accepted on telemetry routes | refused (scope; authority) | refused (scope) | intended | **accepted — by design (ADR-0007): same key, same scope** |
| `commerce_trade` | refused | intended | refused | refused | refused |
| `mobility_dispatch` (RS256, no issuer today) | **was accepted as a full access token** → now refused | refused unless `scopes[]` names commerce | intended | refused | refused |
| RS256, no scope, live session | **was accepted as a full access token** → now refused | refused | refused | refused | refused |

### 4.3 Defect found and fixed — Weespas accepted foreign tokens as access tokens

`get_current_user` and `get_current_user_optional` refused a token only when its scope was one of two listed foreign
scopes. Any other correctly signed token of a live session authenticated every Weespas endpoint: a token with a
scope nobody had listed (`mobility_dispatch` has a verifier in this repository and no entry on the list), one with
only a `scopes[]` array, or an **RS256 token with no scope** — that is, anything signed with the downstream private
key, which the commerce and mobility browser harnesses read from `dev/keys`. Demonstrated: 6 of 9 new tests fail on
`616a882` with `200` where `401` is required (`evidence/weespas-targeted/access-boundary-BEFORE-fix.log`), reaching
`/policy/me` (personal data) and `/reveal` (spends money).

Fix (`weespas/services/auth_service.py`): an allow-list — an access token is what `create_access_token` mints: HS256
and no `scope` / `scopes` claim. No token Weespas issues changes; no consumer changes. After: 41 / 41 in the four
token test files, and the full Weespas suite passes (§15).

### 4.4 Issuer / audience: risk and a compatible migration

Risk today: the InSAR ↔ twin replay is intended; everything else is separated by scope and, for four of five
services, by the session authority. What `aud` / `iss` would add is defence against a *minter* mistake and a
precondition for separate keys. Requiring them in one verifier now would refuse every session.

Implemented and tested in the twin API only, **switched off** (`TWIN_JWT_ISSUER`, `TWIN_JWT_AUDIENCE` empty):

1. *Stage 1* — every verifier is told what to expect; a token without the claims is still accepted, a token with
   them must match. (A token that names an audience the twin API was not told about is refused even today.)
2. *Stage 2* — Weespas mints `iss` and `aud` (one audience per service; the telemetry token would need both
   `insar` and `twin`, or the twin its own token — OD-13).
3. *Stage 3* — after the longest lifetime (120 min), `…REQUIRE_ISS_AUD=true`: tokens without the claims are refused.

Not done, by design: no change to what Weespas mints, to Commerce, InSAR or Mobility verifiers, or to any key.

### 4.5 Mobility

Offline only: a signature, `exp`, `sub`, a scope. No introspection, no credential epoch, no session; role and
eligibility are frozen at mint time; the Redis deny-list covers ride requests, not the event stream. A disabled
account works until `exp`, and nothing bounds `exp` (no issuer exists; the verifier sets no maximum). Whether this
is an approved architecture: **not established** — the code documents the choice ("zero network calls back to
weespas"), no decision record approves it. Recommendation and alternatives: OD-15. Nothing in Mobility was changed;
its suite needs the development key pair and was **NOT RUN**.

### 4.6 Other weaknesses, not changed here (each needs a coordinated or owner decision — OD-13)

| Weakness | Severity (estimate) |
|---|---|
| One key pair for all downstream tokens; dev browser harnesses read the private key | Medium |
| The telemetry token travels in a URL (`?wt=`) and now also authorises the twin API, reviewer decisions included for an account that may review; 120 min, no `jti` | Medium (bounded by the session check; and in production by the explicit review grant, §5) |
| Missing RS256 private key in Weespas → silent HS256 fallback with `SECRET_KEY`; no production boot guard; `INSAR_TELEMETRY_REQUIRE_RS256=false` in the template | Medium (an outage plus wider use of `SECRET_KEY`; downstream services refuse such tokens) |
| InSAR data API is public in development when no key is set, and `INSAR_ENV` defaults to development | Medium |
| Verifier algorithm configurable by environment in Commerce, Mobility, InSAR (PyJWT refuses a PEM as an HMAC secret) | Low |
| Commerce and Mobility accept the audience string inside `scopes[]` | Low |
| Weespas' own decode does not require `exp` | Low (only Weespas can mint; the session check applies) |

### 4.7 Existing keys

No key was generated, copied, rotated, replaced or opened. Cryptographic correctness of the pair could not be
checked: the files are absent (§11). What *was* checked is configuration: variable names, which service receives
which half (only Weespas the private key), and that no launcher or template creates a key.

| Check | Status |
|---|---|
| Trust matrix for six services | **PASS** (code review; file / line evidence) |
| Weespas access-token boundary | **PASS** (defect fixed; before / after tests) |
| Twin API `iss` / `aud`, validity interval, forged-token tests | **PASS** (verifier side, inactive) |
| Global token contract (`iss` / `aud` issued, dedicated twin scope, key separation) | **BLOCKED** — OD-13 |
| Mobility revocation | **BLOCKED** — OD-15; suite NOT RUN |
| Deployed verifiers and keys | **NOT VERIFIED — DEPLOYED ENVIRONMENT NOT INSPECTED** |

## 5. Twin API — complete route and authorisation matrix

Derived from the application's own registration (`app.routes`), in both modes
(`evidence/api-route-inventory.json`), and pinned by a test that fails when a route is added without a session
dependency. Nothing is mounted; there is no sub-application and no hidden route. HEAD and OPTIONS are not registered
for any API route (they answer 405); CORS is not installed unless origins are configured (default: none).

Common to every `/v1` route: **authentication** = RS256 Weespas token (signature, `exp`, `sub`, scope; `iss` / `aud`
per §4.4); **session authority** = introspection on every request, fail closed (503); **denials** = 401 one opaque
message · 403 not a reviewer · 429 limit · 503 authority unavailable — each an audit event (§6). Database role:
`twin_api` (read-only transaction, rolled back) unless stated.

| # | Method, path | Who | Reads / changes | Database role |
|---|---|---|---|---|
| 1 | GET `/healthz` | anyone | nothing (no dependency touched) | — |
| 2 | GET `/readyz` | anyone | schema version; authority reachability (cached 2 s; detail hidden in production) | `twin_api` |
| 3 | GET `/v1/me` | session | the caller's own subject, role, grant | — |
| 4 | GET `/v1/assets` | session | building footprints by box or point (bounded) | `twin_api` |
| 5 | POST `/v1/assets/search` | session | building footprints by geometry (bounded) | `twin_api` |
| 6 | GET `/v1/assets/{wsp_id}` | session; a dwelling: **reviewer + reason**, else 404 | identity, status, geometry; a restricted read **writes an audit row first** | `twin_api`; `twin_reviewer` for the audit row |
| 7 | GET `/v1/assets/{wsp_id}/xrefs` | as 6 | source references | as 6 |
| 8 | GET `/v1/assets/{wsp_id}/geometry-versions` | as 6 | geometry history | as 6 |
| 9 | GET `/v1/assets/{wsp_id}/lineage` | as 6 (actor names: reviewers only) | lifecycle events | as 6 |
| 10 | GET `/v1/assets/{wsp_id}/attributes` | as 6 | attribute values | as 6 |
| 11 | GET `/v1/assets/{wsp_id}/hierarchy` | session; `include_restricted`: reviewer + reason | parents / children; whether dwellings exist is not disclosed to others | as 6 |
| 12 | GET `/v1/xrefs/resolve` | session | external identifier → building | `twin_api` |
| 13 | GET `/v1/candidates/{run}/{candidate}` | **reviewer** | M4 candidate and its records | `twin_api` |
| 14 | GET `/v1/match-proposals` | reviewer | proposals | `twin_api` |
| 15 | GET `/v1/review-queue` | reviewer | open proposals, queue size | `twin_api` |
| 16 | GET `/v1/review-queue/rate` | reviewer | review-queue rate of a run | `twin_api` |
| 17 | GET `/v1/match-proposals/{uid}` | reviewer | one proposal with evidence and decisions | `twin_api` |
| 18 | GET `/v1/assets/{wsp_id}/adjudications` | reviewer (+ reason for a dwelling) | decision requests about an asset | `twin_api` (+ audit row) |
| 19 | **POST** `/v1/match-proposals/{uid}/adjudications` | reviewer; `Idempotency-Key`; ≤ 30 / minute / reviewer / process | **files a decision request** (the only state change a client can cause; the worker, `twin_worker`, applies it under the database rules) | `twin_reviewer` (INSERT) |
| 20 | GET `/v1/adjudications/{request_uid}` | reviewer | a decision request and its outcome (token hash and session id never echoed) | `twin_api` |
| — | GET/HEAD `/openapi.json`, `/docs`, `/docs/oauth2-redirect`, `/redoc` | anyone — **development only** | the contract and its pages | — |

"Reviewer" is now a grant of its own (§6, C-9): a staff / admin role **and** — in production — an explicit grant.

Tested (`twin/tests/test_twin_api_residual_hardening.py`): the inventory is exactly these 20; every `/v1` route
answers 401 without a session with its own method and 401 or 405 with each of GET, HEAD, POST, PUT, PATCH, DELETE,
OPTIONS — never data; a user's session on each reviewer route is refused; a production instance answers 404 for all
four framework routes with GET and HEAD, with and without a session.

## 6. API security threat / control matrix

| # | Threat | Control | State | Evidence |
|---|---|---|---|---|
| C-1 | A deployment forgets `TWIN_ENV` and runs as a development instance (authority may be disabled, role read from the token) | The API refuses to start without `TWIN_ENV=production` or `=development` | **Fixed** | `test_the_api_does_not_start_without_being_told…` |
| C-2 | Tokens and the service secret cross the network in clear text to the authority (the template said `http://weespas-authority.internal:8000`) | Production refuses http to anything but loopback; the template uses https (and the authority's port 8010); optional private-CA bundle; verification cannot be switched off; redirects are not followed; no credentials / query in the URL | **Fixed** in code and template; the deployed link is **NOT VERIFIED** | `test_production_sends_tokens_…`, `test_the_authority_client_never_disables_verification…` |
| C-3 | The contract and documentation pages reachable in production | `/docs`, `/redoc`, `/docs/oauth2-redirect` **and `/openapi.json`** exist in development only | **Fixed** (A had left `/openapi.json`) | `test_a_production_instance_serves_no_contract…` |
| C-4 | A probing client leaves no trace: 401 / 403 were not logged | One JSON audit event per refusal: event, status, code, **reason**, request id, method, route *template*, client address; subject / role / session / token fingerprint only once the signature verified. Never a token, header, secret, key, idempotency key, body or query | **Fixed** | `test_every_refusal_is_an_audit_event…` |
| C-5 | Log forging or flooding through refused requests | One event is one line (JSON-escaped; the path a client typed is not logged; a malformed request id is replaced); 20 lines per (client, reason) per minute, then one `audit.suppressed` summary; bounded table | **Fixed** | `test_an_audit_event_is_one_line…`, `test_a_flood_of_refusals…`, `test_the_denial_log_is_bounded…` |
| C-6 | Reviewer operations not attributable in operational logs | `review.decision_filed` (who, proposal, request, outcome, replay) and `review.restricted_read` (who, action, asset). The durable record stays the database rows (written before, or in the same transaction as, what they record) | **Fixed** | `test_reviewer_operations_are_audit_events…` |
| C-7 | No rate limit | **Per-process backstops only**: failed authentications per client address (default 60 / min; then 429 before any signature or authority work); decisions per reviewer (30 / min). Not applied to the gateway's own address unless it is a trusted proxy — otherwise one client would lock everyone out. **A shared limit is not implemented and not claimed**: with N workers the limit is N-fold. It belongs at the gateway — proposed `limit_req` directives are in the disabled block | **PARTIAL** — OD-14 | `test_repeated_authentication_failures…`, `test_the_gateway_address_is_never…`, `test_one_reviewer_cannot_file…` |
| C-8 | A client chooses its own address (`X-Forwarded-For`) | Honoured only from `TWIN_API_TRUSTED_PROXIES`; then the right-most hop that is not itself a proxy; a malformed chain is not trusted | **Fixed** | `test_the_client_address_cannot_be_chosen…` |
| C-9 | Reviewer = any staff / admin account | Identity review is a grant of its own: role **and** (subject listed in `TWIN_IDENTITY_REVIEWER_SUBJECTS`, or the capability `twin:identity_review` in the *authority's* answer). Production accepts only this mode and ships with no subject: **nobody reviews until the owner names who does**. The grant is recorded with each decision. Development keeps the role mapping, explicitly. No grant was created; Weespas was not changed | **Fixed** technically; who reviews: **BLOCKED** (OD-3) | `test_under_the_explicit_grant…`, `test_a_decision_records_the_grant…` |
| C-10 | The API accepts the telemetry scope, not a scope of its own | Scope is configurable; a dedicated scope needs Weespas to mint it | **BLOCKED** — OD-13 | §4 |
| C-11 | One reviewer ends identities alone | Unchanged: split and physical merge are refused while no reviewer admission policy exists; no second-person rule was introduced. Design proposed | **BLOCKED** — OD-16 / OD-6 | register |
| C-12 | Automatic permanent merging | Does not exist: one operating mode, `review_every_proposed_match` | Unchanged | existing tests |
| C-13 | Oversized bodies, unbounded queries, deep pages | Unchanged from A: 256 kB body limit before parsing and before authentication; box ≤ 1 km², ≤ 1 000 features, ≤ 2 000 vertices, radius ≤ 500 m; keyset pages ≤ 200; typed cursors; statement timeout 30 s; pool 10 + 10 with 503 on exhaustion | Kept | existing tests (all pass) |
| C-14 | Host header and origin abuse | `TWIN_API_ALLOWED_HOSTS` (other hosts: 400; `*` refused in production); CORS off by default, `*` refused in production | **Fixed** (host check new) | `test_only_the_configured_host_names…` |
| C-15 | Exposure to unintended networks | Unchanged: binds 127.0.0.1:8005; the gateway block is commented out; `/readyz` and `/internal/` are not routed | Kept; deployed state **NOT VERIFIED** | template review |
| C-16 | A token valid outside its own interval | `exp` required; `nbf` and future `iat` refused; no leeway | Tested | `test_a_token_is_valid_only_inside…` |
| C-17 | The worker trusts whatever the reviewer credential filed | Unchanged and inherent in the design: the worker re-validates the request and the role recorded in it, not the reviewer's grant; a stolen `twin_reviewer` credential can file requests in any name. Mitigation is the credential's custody and the authorisation evidence stored with each request | **Open** (noted for OD-16) | §7 |

## 7. PostgreSQL roles, privileges and dwelling privacy

Measured on a disposable database provisioned by the production procedure (`ops/db/privileges.py` + migrations
0001–0010), PostgreSQL 14.24: `twin/tests/test_database_privilege_boundary.py`, matrix kept as
`evidence/database/privilege-matrix.json`.

| Capability | `twin_api` | `twin_reviewer` | `twin_worker` | `twin_backup` | `twin_migrator` | PUBLIC |
|---|---|---|---|---|---|---|
| Superuser / create role / create database / replication | no | no | no | no | no | — |
| `BYPASSRLS` | no | no | no | **yes** | no | — |
| Member of / can `SET ROLE` to | none | none | none | none | `twin_owner` (NOINHERIT: only through `SET ROLE`) | — |
| Tables and views: SELECT | all 88 | **all 88** | all 88 | all 88 | via owner | none |
| INSERT | none | `adjudication_request`, `restricted_access_audit` only | most tables (triggers decide) | none | via owner | none |
| UPDATE / DELETE | none | none | yes (row guards and append-only triggers decide) | none | via owner | none |
| TRUNCATE / REFERENCES / TRIGGER | none | none | none | none | via owner | none |
| Sequences (USAGE / UPDATE) | none | none | yes | none | via owner | none |
| Schema `public`: CREATE | no | no | no | no | via owner | no |
| Database: CREATE / TEMPORARY | no / no | no / no | no / no | no / no | — | no / no |
| Owns tables, views or functions | none | none | none | none | none (owner: `twin_owner`, cannot log in) | — |
| EXECUTE on the twin's functions | yes (default) | yes | yes | yes | yes | **yes** — all are SECURITY INVOKER: they do what the caller's table rights allow |

Also read from the catalogue: **SECURITY DEFINER functions** — none of the twin's; the three present belong to the
PostGIS extension (so there is no definer function of the twin with a search path to hijack). **Default privileges
for future objects** created by the owner — tables: worker `arwd`, API / reviewer / backup `r`; sequences likewise;
nothing to PUBLIC; none for functions. **Row security** — none on any table (see 7.1).

Real statements, as each credential: `SET ROLE` to any other role, `SET SESSION AUTHORIZATION`, temporary tables,
`CREATE` of a table / function / schema, `ALTER TABLE … DISABLE TRIGGER`, `COPY … TO PROGRAM`, `pg_read_file`,
`session_replication_role` — all refused; a `GRANT` by a role without the grant option grants nothing; the read and
reviewer credentials cannot update or delete an asset, a proposal, a request, a decision or an audit row. A's
start-up check (`verify_credentials`: membership in a writer role, `TEMPORARY`) was re-verified and its test passes.

Observation, not a defect: **`twin_reviewer` can read every table** — the same reach as `twin_api`; its name says
what it may write.

### 7.1 Dwelling privacy

| Path to a dwelling row | API (non-reviewer) | API (reviewer) | Database, `twin_api` credential |
|---|---|---|---|
| by identifier | 404 (same as "does not exist") | reason required; audit row first | **readable** |
| spatial lookup | never returned (buildings only) | never returned | **readable** (`asset_geometry_version`, spatial functions) |
| hierarchy | existence not disclosed | `include_restricted` + reason + audit | **readable** (`asset_hierarchy`, `asset_registration`) |
| attributes, geometry, ledger, views `v_asset_current_geometry`, `v_attribute_current` | as above | as above | **readable** |
| audit of the read | — | recorded | **none** |

**KNOWN GAP (pinned by a test so it cannot be forgotten):** the restriction on dwellings is enforced by the API
process, not by the database. Whoever holds the `twin_api` credential reads every dwelling row through eleven
tested paths, unaudited.

What was done without the owner decision (OD-12):

- **Real dwelling records are refused at registration** (`twin/identity/hierarchy.py`): a dwelling is registered only
  from a record that rests on simulation, unless `allow_real_restricted=True` is passed — which nothing in the code
  base does (tested). Every dwelling row that can exist today is synthetic. This enforces in code the rule that was
  only written down (D-6: no real dwelling data before the DPIA). It is an application control: `twin_worker` could
  still insert rows by hand.
- **A database-level separation was prototyped and tested, not shipped** (no migration was added — policy and
  architecture are the owner's): row-level security with an allow-list of roles, on `asset`, `asset_registration`,
  `asset_hierarchy` and the tables that hang on an asset. Measured on the disposable database:

  | Question | Result |
  |---|---|
  | `ENABLE ROW LEVEL SECURITY` alone | direct reads closed; **the twin's views still return the dwelling** (they are owned by the table owner, which is exempt) |
  | plus `FORCE ROW LEVEL SECURITY` | all eleven paths closed for `twin_api`, both views included; buildings and public relations unaffected |
  | Can `twin_api` switch it off? | no: `SET row_security = off` makes its queries fail; no `SET ROLE`; cannot alter the table or drop a policy |
  | Error side channel (a predicate that would fail on the hidden row) | the row is never read |
  | `twin_worker` | still reads and registers dwellings; triggers work |
  | `twin_backup` | already has `BYPASSRLS`: dumps stay complete |
  | PostgreSQL 14 | works (no `security_invoker` views needed) |
  | **Consequence** | the API reads a reviewer's restricted record with the *read* credential today → under the policy the reviewer gets 404. The reviewer path must read with a credential that is allowed to — an API change — and `FORCE` binds the owner in migrations |

| Check | Status |
|---|---|
| Role / privilege matrix; no credential can impersonate another role | **PASS** |
| Real dwelling data refused by default | **PASS** (application control) |
| Dwelling restriction enforced by the database | **FAIL** today (pinned); prototype tested; decision **BLOCKED** — OD-12 |

## 8. Identity transaction and idempotency integrity

Reviewed: `twin/identity/adjudication.py` (`submit`, `_apply_once`), `admission.py`, `hierarchy.py`,
`registration.py`, the triggers of migrations 0009 / 0010, and the API's decision route.

| Concern | How it is handled | Evidence |
|---|---|---|
| Concurrent decisions on one proposal | advisory lock per evidence fingerprint; the proposal's assets locked `FOR UPDATE` in a fixed order; "already adjudicated" re-checked inside the lock; the trigger refuses an applied decision on superseded geometry | existing: `test_concurrent_conflicting_decisions…`, `test_decisions_on_two_proposals_that_share_an_asset…`, `test_two_workers_draining_the_queue…` |
| Duplicate / replayed request | `INSERT … ON CONFLICT (idempotency_key) DO NOTHING`, then the stored request hash is compared: same → replay of the filed request; different → 409 | existing + **new**: 8 simultaneous sends of one key by two reviewers → exactly one request each |
| Key scope and collisions | the stored key is namespaced by the reviewer; the request hash includes the reviewer. **Ambiguity found and fixed:** `subject:key` could be read two ways if a subject contained `:` (keys may). Outcome would have been a spurious 409, never a cross-reviewer replay. A subject with `:` (none today) is now stored in a namespace of its own (`sha256v2:` of a length-prefixed encoding); every other key — plain or over-long — keeps exactly the form it had, so stored keys and retries of earlier requests still match (the first version of this fix changed the over-long form and was caught by an existing test: §15) | **new**: `test_stored_idempotency_keys_cannot_collide…` |
| Independent operations sharing a key | registration, admission and unit keys are derived per operation; decision keys are client-chosen per reviewer | existing: `test_independent_operations_get_keys_of_their_own` |
| Retry after an ambiguous timeout | the retry returns the request on file and, once the worker has decided, that decision; nothing is filed twice | **new**: `test_one_key_is_one_request_per_reviewer…` |
| Partial failure | one transaction per decision; a fault or a lost connection leaves nothing; the request stays pending and is decided once | existing: `test_a_decision_that_fails_half_way…`, `test_a_worker_whose_connection_dies…` |
| Stale state | version-bound: the evidence fingerprint is checked at the API, at filing (trigger) and at application | existing |
| Invalid transitions | final-state and lineage triggers; a corrected duplicate is not reinstated; no decision on an ended identity | existing |
| Recorded decision = applied decision | the worker re-validates the stored request and the trigger compares the decision with its request | existing |
| An unintended physical merge from a replay or failure | not possible by replay (one request, one decision); physical merge is refused without a reviewer admission policy | existing: `test_without_a_reviewer_policy…` |
| Randomness of keys | the server generates no idempotency key: the client supplies it (8–200 characters). Deterministic keys exist only in tests and fixtures | code review |
| Keys and reasons in logs | never: asserted for the idempotency key, the reviewer's reason and the evidence fingerprint | **new**: `test_reviewer_operations_are_audit_events…` |
| Flood of decision requests | 30 per reviewer per minute per process (replays count) | **new** |

Residual: the worker cannot verify the reviewer independently of the reviewer credential (C-17).

| Check | Status |
|---|---|
| Idempotency and transaction integrity | **PASS** (existing 30+ tests re-run; 2 new; 1 ambiguity fixed) |

## 9. Dependency vulnerabilities and the gate

Scanner: OSV-Scanner 2.7.0 (pinned, SHA-256 verified), online OSV database queried 2026-11-29 21:41 UTC and again 23:17 UTC (identical results), all
nine locks (six Python constraint locks, three `package-lock.json`), 1 210 packages listed. Earlier reports were not
reused. `evidence/security-gates/deps/`.

**Result: the gate FAILS** — 129 advisories (12 CRITICAL · 61 HIGH · 50 MODERATE · 6 LOW); 126 in the baseline; 4 not
accepted, 1 of them blocking.

### 9.1 Disposition matrix

| Package (lock) | Advisory | Severity | Introduced | Reachable? | Fixed in | Disposition |
|---|---|---|---|---|---|---|
| `pillow` 12.3.0 (Weespas) | GHSA-xcvg-w56q-r89m — heap overflow *saving TIFF* | HIGH | pin predates WS1; published 2026-11-12 | Request path: **no** (uploads are re-encoded to WebP only). Avatar backfill script: it wrote "the same format as the file" — **mitigated here**: it now refuses any format but JPEG / PNG / WebP / AVIF (tested) | 13.0.0, which needs Python ≥ 3.11 (PyPI metadata; 12.3.0 is the last release for 3.10) | **BLOCKING — open.** Not added to the baseline. Needs a platform decision (OD-9) |
| `pillow` 12.3.0 (Weespas) | GHSA-wqgw-9xfh-qf2g — memory DoS in TIFF / EXIF IFD parsing | MODERATE | as above | **Yes** in principle: `Image.open` on uploads; the upload routes trust the *declared* content type | 13.0.0 | new, non-blocking; open (OD-9) |
| `pillow` 12.3.0 (Weespas) | 41 further advisories (5 CRITICAL, 23 HIGH, 13 MODERATE) | — | before WS1 | baseline says: runtime, reachable | 13.0.0 | inherited baseline entries, "accepted pending upgrade" by the CI author — **not owner-approved** |
| `tornado` 6.5.10 (Weespas) | GHSA-5cjw-f85j-cv6r — open redirect | LOW | published 2026-11-13 | transitive of the Celery dashboard, not in the request path | 6.6.1 | new, non-blocking; open |
| `pytest` 8.3.4 (**Twin** lock) | GHSA-6w46-j5rx-g56g | MODERATE | Twin lock (M2) | test tooling only | 9.0.3 | accepted in the baseline for three other locks; **new in the Twin lock** by the lock-scope rule; non-blocking; open |
| `maplibre-gl` 4.7.1 (twin web client) | GHSA-jrc7-96c5-q579 | CRITICAL | before WS1 | runtime: shipped in the browser bundle | 6.4.1 — two major versions | baseline entry; open (OD-9). The only advisory left in this lock |
| `vitest` 1.6.1, `tinypool` 0.8.4 (twin web client) | 3 CRITICAL, dev-only | CRITICAL | WS1.a | — | — | **fixed by A** (vitest 4.1.12 / vite 6.4.6): verified absent from this lock. The same versions remain in the *Weespas* frontend lock as baseline entries |
| `PyJWT` 2.9.0 (Commerce, Mobility) | 17 baseline entries, among them GHSA-ffc3-869f-jxw9 (CRITICAL) and GHSA-p4g4-x82p-q773 (HIGH): the guard against using a public key as an HMAC secret can be bypassed | CRITICAL / HIGH | before WS1 | **not with today's configuration**: both verifiers pass an allow-list of one algorithm, RS256 — an HS256 token is refused before any key is used. It becomes reachable if `COMMERCE_JWT_ALGORITHM` / `MOBILITY_JWT_ALGORITHM` is ever set to an HMAC algorithm (the setting is not pinned, §4.6) | newer PyJWT (Twin and InSAR are on 2.15.1 with no advisory) | inherited baseline; open (OD-9) |
| `python-jose` 3.3.0 (Weespas) | algorithm confusion with DER / OpenSSH keys (2 CRITICAL) | CRITICAL | before WS1 | **not reachable** as Weespas decodes: one (key, algorithm) pair is chosen from the header, the public key is never an HMAC secret | — | inherited baseline; open |

Runtime compatibility of the options for `pillow`: (a) move Weespas to Python ≥ 3.11 and Pillow 13 — a platform
change, not made here; (b) stay and mitigate: done for the TIFF write path; still open for parsing (verify the image
type from its content before `Image.open`, or restrict Pillow's decoders to the four accepted formats).

### 9.2 A's frontend upgrade, verified

`package.json` and `package-lock.json` agree (root dependencies identical; lockfile v3, 433 packages). Engines:
vite 6.4.6 needs Node ^18 ‖ ^20 ‖ ≥ 22; vitest 4.1.12 needs ^20 ‖ ^22 ‖ ≥ 24; `@vitejs/plugin-react` 4.7.0 accepts
vite 6. CI uses Node 22 (`.github/actions/setup`); this host v22.23.2. The only configuration change is the proxy
port. Install, tests and build: §15.

### 9.3 Gate correctness — defects found in A's lock-scope change, fixed

| Case | `616a882` | Now |
|---|---|---|
| Advisory accepted in one lock, present in another | blocked (A's fix) | blocked |
| **Legacy entry without `locks`** (or empty, a string, not paths) | **accepted in every lock** — the scope check ran only when `locks` was non-empty | accepts **no** lock: "re-triage per lock", blocks at CRITICAL / HIGH |
| **Advisory more severe than its entry records** (re-scored, or no longer determinable) | accepted silently | new again; blocks when CRITICAL / HIGH / UNKNOWN |
| **Entry with disposition `TRIAGE` or none** | accepted (`--write-baseline` writes `TRIAGE`) | accepts nothing |
| **`--write-baseline`** | copied the old disposition onto **every lock now affected** | an existing entry gains no lock; new advisories are `TRIAGE` |
| **Empty or malformed report** (`{}`, `[]`, a result without a path) | **passed** ("0 advisories") or crashed | exit 2, "CANNOT JUDGE" |
| **A lock that was not scanned** | undetectable (the report listed only vulnerable packages) | the scan lists all packages (`--all-packages`); every lock passed to the scanner must show packages, or exit 2 |
| Stale report of an earlier run | could be judged | deleted before the scan |
| Same advisory recorded twice / malformed baseline | last entry won / traceback | exit 2 |
| Lock path spelling (`./x//y`), renamed lock, same file name elsewhere, lock outside the repository | compared as strings | normalised; a renamed or foreign lock matches no entry |
| Unknown / missing severity; new and newly published advisories; resolved entries | fail closed; reported | unchanged — now tested |

14 gate tests (49 sub-cases) in `ci/tests/test_vuln_gate.py`; against the gate of `616a882` 42 sub-cases fail
(`evidence/vuln-gate/`). The repository's baseline itself satisfies the stricter rules: all 126 entries list existing
locks, a severity and a disposition. CI runs the gate's tests before every scan (`gate-selftest`).

### 9.4 Baseline integrity

The 137 lines A removed are 7 entries, each for the twin web client's lock only. None of the seven
package-and-version pairs is in any lock today (the Weespas frontend carries *other* versions of three of them, with
their own entries). Nothing was restored; nothing was added — the four open advisories are **not** in the baseline.

| Check | Status |
|---|---|
| Gate logic (lock scope, legacy entries, severity, input integrity) | **PASS** (fixed; before / after tests) |
| A's frontend upgrade and baseline reduction | **PASS** |
| Dependency gate | **FAIL** — `pillow` HIGH, no release for Python 3.10; OD-9 |
| Inherited runtime advisories (pillow, PyJWT 2.9.0, python-jose, maplibre-gl) | **BLOCKED** — owner / platform decisions |

## 10. Secret-scan exceptions

| | Finding 1 | Finding 2 |
|---|---|---|
| Where | `InSAR-Final-main/docs/DATASETS.md:570`, commit `92fe7d6` (2026-11-09) | `dev/scripts/download_m3_inputs.py:608`, commit `5bff617` (2026-11-27) |
| Rule | `generic-api-key` | `generic-api-key` |
| What the text is (inspected in the commit and in the working tree) | the **name of an environment variable** and the literal `off`, in a table row about switching a validation mode off | the **name of a module constant** (a public geoBoundaries API URL) followed by a **dataset key string**, in an argument list |
| A credential? | No | No. The file is unchanged (it must stay byte-identical) |
| Rotation needed | none | none |

**What A's exceptions actually did** (`evidence/gitleaks/mutation-results.txt`): each finding had two fingerprints —
one with the commit (history) and one without (`file:rule:line`, working tree).

| Mutation of a copy of the two files | A's working-tree fingerprints | Content-bound allowlists (now) |
|---|---|---|
| unchanged | 0 findings | 0 |
| control: exceptions removed | 2 (the scanner still detects them) | — |
| the line moves by one | 2 reported (noise, no risk) | 0 |
| **the matched text replaced by a credential-shaped value on the same line** | **0 — ignored** | **2 reported** |
| the same value appended to the allowlisted line | — | reported |
| the same value on another line / in another file / file renamed / one character changed | reported | reported |

So the assignment's test — "modifying the matched source text causes the scanner to report again" — **failed for A's
working-tree exceptions**: a fingerprint without a commit names a line, not a content. They were replaced by
`.gitleaks.toml`: the default rules, unchanged (`useDefault = true`), plus two allowlists, each *one rule AND one
file AND the exact matched text* (anchored regular expression on the match). No path-wide, rule-wide or broad pattern.
The two commit-bound fingerprints stay in `.gitleaksignore` (a commit fixes the content). These are scanner
exceptions for text that is not a secret; **they are not owner-approved** (OD-10).

A's change to repository-relative scan paths, audited: the working-tree scan copies `git ls-files -co
--exclude-standard` to a temporary directory and scans it from inside — the same files as before. It now also
refuses to scan when the copy holds fewer files than the listing (a failed copy would have been a scan of less, and
a pass). The history scan is unchanged in scope: 58 commits scanned of 60 reachable from any ref; the other two
(`584f087`, `2a90c09`) are line-ending normalisations whose patch contains no added text. Control on a no-checkout
clone with default rules and no WS1 exception: exactly the two findings above — history is still scanned and still
detects (`evidence/gitleaks/history-results.txt`).

First run of the gate in this work **failed**: two findings in this work's own new test files (a keyword argument
named `key=` with a fixture string; a base64 literal of a made-up `user:password`). Not credentials; fixed in the
code, no exception added (`evidence/security-gates/FIRST-RUN-FAILURES.txt`).

| Check | Status |
|---|---|
| Both exceptions verified as non-credentials, in history and working tree | **PASS** |
| Exceptions narrow and content-bound; mutation re-reports | **PASS** (after replacing A's working-tree fingerprints) |
| Secret gate (history + working tree) | **PASS** |
| Owner approval of the exceptions | **BLOCKED** — OD-10 |

## 11. Development JWT key paths

No private material appears here or in the evidence: only names, sizes, modes and PASS / FAIL.

| What | Kind of evidence | Result |
|---|---|---|
| `dev/keys/` in this checkout | directory listing | holds only `.gitignore` (which ignores `*.pem`). **No `insar_jwt_private.pem`, no `insar_jwt_public.pem`.** None found anywhere under the home directory. The assignment describes an existing pair in the primary checkout; it is not present where this work ran |
| Key files tracked by git | `git ls-files` | none |
| Pair consistency, permissions | — | **NOT VERIFIED** — the files do not exist; no key was generated to stand in |
| Service `.env` files, `dev/dev.env` (active development configuration) | presence | none exists in this checkout: there is no active configuration to inspect — **NOT VERIFIED** |
| Example configuration | read | `commerce/.env.example` held `/home/jeff/PE/dev/keys/insar_jwt_public.pem` → now `../dev/keys/insar_jwt_public.pem` (relative to `commerce/`, where the service runs). `weespas/.env.example` did not mention the RS256 pair at all → now documents both variables. Mobility and the InSAR backend have no example file |
| Launch scripts | read + tests | before: only `dev/twin-api.sh` passed a key path. Now all five use one definition (`dev/lib.sh`): Weespas gets the private and public paths; Commerce, Mobility, InSAR and the twin API get the public path. A variable already set in the environment or in the service's own `.env` always wins; a path is exported only if the file exists; nothing is generated, copied or printed |
| Variable names | test | each launcher names the variable its service's code reads (`INSAR_JWT_PRIVATE_KEY_PATH` / `INSAR_JWT_PUBLIC_KEY_PATH`, `COMMERCE_JWT_PUBLIC_KEY_PATH`, `MOBILITY_JWT_PUBLIC_KEY_PATH`, `INSAR_JWT_PUBLIC_KEY_PATH`, `TWIN_JWT_PUBLIC_KEY_PATH`) — no mismatch |
| Production templates | read | `/etc/secrets/…` paths in the Weespas, InSAR and twin templates (the twin template names the same public key under another file name); Commerce and Mobility have no production template in the repository |
| Runtime configuration actually in use | — | **NOT VERIFIED — DEPLOYED ENVIRONMENT NOT INSPECTED**; no service was started with the launchers (there is no key to start them with) |

When the key is absent the launchers say what follows and do not invent one: Weespas would sign downstream tokens
HS256 (which every verifier refuses); Commerce and Mobility answer 503; the twin API launcher stops; the InSAR
launcher enables verification only when both the key and the session-authority credential are configured and
otherwise warns that the development data API runs without authentication.

**New finding, fixed — the CI helper generated keys.** `ci/lib.sh pe_dev_keys`, called by every backend suite,
created an RS256 pair in `dev/keys` whenever none existed (seven earlier logs record it). On a developer machine that
pair would then be picked up as the local signing pair. It now generates only on a CI runner (`CI` set) or on
explicit request (`PE_ALLOW_DEV_KEYGEN=1`); an existing pair is never touched and half a pair is refused. All runs in
this work were made with neither set: `dev/keys` still holds no key.

Other hard-coded home paths noticed, not changed (not key paths): `dev/dev.env.example`
(`INSAR_DUCKDB_PATH=/home/jeff/…`) and usage comments in several Weespas scripts.

| Check | Status |
|---|---|
| Example and launcher configuration portable and consistent (11 tests) | **PASS** |
| Existing key pair: presence, permissions, pair consistency | **NOT VERIFIED** (absent from this checkout) |
| Active runtime configuration | **NOT VERIFIED** |

## 12. M3 QA native exit 139

| Fact | Evidence |
|---|---|
| One crash, 2026-11-28 23:33 UTC: `m3qa-unittest FAIL(139)`; kernel: `python3[19051]: segfault at 782f00000008 … in python3.10` — the only segfault line in the kernel log, before and after this work | A's and B's preserved copies |
| The process was in **test 28 of 58**: `TestExtentsAndHydrology.test_corrected_extents_pass_within_the_proposed_tolerance_only_with_owner_approval` — 27 completion marks in the log, byte-identical in both archives. The test named in the assignment (`test_recrop_is_resumable…`) is test 23 and had completed | `evidence/m3qa/original-crash-test-identification.txt` |
| Fault address inside the interpreter (the collector walking a container: A's and B's disassembly agree); the bad pointer may have been written earlier by native code — the test that crashed need not be the one that corrupted | A's `original-crash-kernel-and-symbols.txt`, B's disassembly |
| Stack: Python 3.10.12, GDAL 3.4.1 (`python3-gdal`), NumPy 1.21.5, GEOS 3.10.2, PROJ 8.2.1; no database driver in the process | A's `process-native-libraries.txt`; versions re-read here |
| `dev/m3qa` and `dev/scripts` are unchanged by WS1 and by this work | `git diff fe86151 -- dev/m3qa dev/scripts` is empty |

Runs added by this work (each a new process; nothing in `dev/m3qa` changed; no test skipped):

| Campaign | What | Runs | Exit ≠ 0 | Kernel segfaults |
|---|---|---:|---:|---:|
| T28 | test 28 alone, `-X faulthandler` | 10 | 0 | 0 |
| RECROP | the assignment's lead, test 23, alone | 10 | 0 | 0 |
| GC | tests 21–31 with `gc.set_threshold(1,1,1)`, `PYTHONMALLOC=debug`, `-X dev` (the fault was in the collector) | 5 | 0 | 0 |
| FULL | the whole step exactly as CI runs it now | 5 | 0 | 0 |
| FULLGC | the whole step with the collector forced as in GC | 2 | 0 | 0 |
| **Total** | | **32** | **0** | **0** |

With A's 48 and B's 38 (and two more inside this work's Twin CI runs): 120 executions without a recurrence, against
one crash. That is not an explanation. No core dump can be taken on this host (`core_pattern` pipes to the WSL
crash handler; `ulimit -c` is 0 in CI's shell), and neither `gdb` nor `valgrind` is installed.

**Status: NOT REPRODUCED — ROOT CAUSE UNRESOLVED.** Not fixed. A's `-X faulthandler` is a diagnostic, not a
correction: if it happens again CI will print the Python stack of every thread. Next actions that need the owner or
the platform: a core dump on a host that allows one (`ulimit -c unlimited` + a core pattern that writes a file); a run
under valgrind or an AddressSanitizer build of GDAL 3.4; a newer GDAL binding. OD-11.

## 13. Performance evidence and owner target requests

Nothing was re-measured for acceptance. A's raw files were audited (`evidence/performance/audit-of-A-evidence.txt`):

| Claim in A's report | Raw evidence | Verdict |
|---|---|---|
| 10 alternating paired rounds, 1 warm-up per side | schedule in `comparison.json`: warm-ups, then `ws1a, cand, cand, ws1a, ws1a, cand, …` — 20 measured run documents | confirmed |
| Revisions | WS1.a side: 39 hashed files = `00525e1`. Candidate side: 40 hashed files **= commit `616a882` byte for byte** (measured on the then-uncommitted tree: `git_head` cc001a7 + changes). 20 / 20 runs verified, 0 differing files | confirmed |
| Workload | 800 synthetic buildings → 1 037 M4 candidates → 882 identities created, 153 held for review, 2 not eligible; 206 proposals; 132 decisions applied; 50 buildings with 1 part, 2 dwellings, 1 parcel each; source mix google 776 / google+microsoft 44 / microsoft 209 / osm 6 / all three 2 | confirmed (A's "882 identities": 883 at the end, after reconciliation) |
| Matching run 4.37 s → 0.34 s, −92 % | medians over 10 runs: 4.37 (4.0–4.81) → 0.34 (0.29–0.37); better in 10 / 10 pairs | confirmed — **for 206 pairs on 882 assets** |
| Registration 11.9 candidates/s; 4.4 days for 4.56 million | median of 20 runs 11.85 /s → 4.45 days | confirmed, **with a caveat A did not state**: the distribution is bimodal — rounds 1–7 ≈ 11.0–13.0 /s, rounds 8–10 ≈ 20.5–21.2 /s, on both sides alike. Something in the host changed between rounds 7 and 8 (unidentified; registration is bound by commit latency). At the faster mode the same extrapolation is 2.6 days |
| Proposed target 55 /s | 4.56 million / 55 /s = 0.96 days | arithmetic confirmed; **PROPOSED, not approved** |
| Concurrency 1 / 5 / 20, CPU / memory / PostgreSQL sampling, 0 errors, 0 lock waits | present in every run document; 0 errors in all sweeps | confirmed |
| Environment | "DEV": i7-8665U, 8 logical CPUs, 7.65 GB RAM, WSL2, shared host (load 2.3–6.5 during the runs) | confirmed — nowhere near the proposed reference (8 vCPU + 32 GB for the API, the same for PostgreSQL, NVMe) |

What these measurements are **not**: a county-scale validation (the real run has 4.56 million candidates; this is
1 037), a capacity statement (one small shared laptop), or an acceptance (no approved target, no reference
environment). The 92 % is a relative improvement on one synthetic workload.

The hardened API of this work changes 8 of the 40 hashed files (authentication, audit events, limits). It was **not
benchmarked for acceptance**; one functional run of the benchmark on the hardened tree is recorded in §15.

**Owner decision request (OD-7 / D-11):** (1) approve, change or reject each of T-1 … T-7 as *requirements* — today
they are proposals; (2) name the reference environment on which acceptance is measured, or approve the proposed one;
(3) decide whether registration of a full run in ≤ 24 h is a requirement (it implies ≈ 55 candidates/s, 2.7–4.6
times what was measured here). Until then: **BLOCKED**.

## 14. Matching accuracy — statistical review and ground-truth plan

**Real-world matching accuracy: NOT VERIFIED — APPROVED LABELLED DATA NOT AVAILABLE.** No real labelled dataset
exists (A's search record stands; the label tables are empty). The synthetic evaluation is synthetic evidence only.
Automatic merging does not exist and stays unavailable. Everything below is binomial mathematics about *plans*; it
measures nothing (`evidence/matching/sample-size-review.json`).

### 14.1 The two published calculations, recomputed

| Claim to demonstrate (95 % one-sided lower bound, 80 % power) | A published | Recomputed: first n reaching 80 % | **n from which power stays ≥ 80 %** | with an exact (Clopper–Pearson) bound | for 90 % power |
|---|---:|---:|---:|---:|---:|
| precision ≥ 0.97 if the truth is 0.99 | 300 | 294 | **339** | 392 | 470 |
| precision ≥ 0.97 if the truth is 0.985 | 600 | 595 | **677** | 726 | 917 |
| precision ≥ 0.97 if the truth is 0.98 | — | 1 495 | **1 647** | 1 692 | 2 206 |
| precision ≥ 0.95 if the truth is 0.98 | 230 | 229 | **255** | 286 | 356 |
| recall ≥ 0.90 if the truth is 0.94 | 300 | 284 | **318** | 333 | 422 |
| recall ≥ 0.90 if the truth is 0.95 | 180 | 164 | **188** | 203 | 263 |

- **A's numbers reproduce** (minimum correct counts 296, 589, 224, 279, 169 are exact) — but each is close to the
  *first* sample size at which power touches 80 %. The power of an exact test is a saw-tooth in n; a few pairs more
  can drop it below 80 % again. The stable figures are about 13 % larger, and with an exact bound instead of
  Wilson's approximation (whose coverage is below nominal near 1) A's sizes give only 65–71 % power.
- **B's numbers reproduce too** (432, 239, 362, 280, 385, 299, 598) — but they answer another question: the sample
  size at which the bound is met *if the sample comes out exactly at the assumed value*. That happens about half
  the time: **power 53 %** for 432 pairs at a true 0.985 and for 362 at a true recall of 0.93. B's table is headed
  "Wilson intervals"; its half-width rows are normal approximations and its false-merge rows the exact zero-failure
  bound. Neither plan inflates for clustering.

### 14.2 What each design can conclude per county (automatic band, holdout only)

| Design | Holdout pairs per county | Power to show ≥ 0.97 if the truth is 0.99 / 0.985 / 0.98 | All three counties pass (0.99 / 0.985) | 95 % half-width at 0.97 | False-merge upper bound with 0 / 1 observed |
|---|---:|---|---|---:|---|
| A as allocated (≥ 1 500 total: 200 per county, 60 % held out) | 120 | 0.30 / 0.16 / 0.09 | 0.03 / 0.004 | ± 0.035 | 2.5 % / 3.9 % |
| A's per-county proposal, lower | 300 | 0.82 / 0.53 / 0.28 | 0.54 / 0.15 | ± 0.020 | 1.0 % / 1.6 % |
| A's per-county proposal, upper | 600 | 0.98 / 0.80 / 0.46 | 0.94 / 0.52 | ± 0.014 | 0.5 % / 0.8 % |
| B (450 per county, half held out) | 225 | 0.61 / 0.34 / 0.17 | 0.23 / 0.04 | ± 0.024 | 1.3 % / 2.1 % |
| B if every one of the 450 were holdout | 450 | 0.91 / 0.64 / 0.32 | 0.77 / 0.26 | ± 0.017 | 0.7 % / 1.1 % |

- A decision "automation in a county only if *that* county passes" needs every county to pass separately; no pooling
  is proposed and none should be — a pooled 0.98 can hide a county at 0.95. But then the chance that all three pass
  is the product: 80 % per county is 51 % for three. For 80 % jointly each county needs ≈ 93 % power:
  **about 520 holdout pairs per county if the truth is 0.99, about 1 000–1 050 if it is 0.985** (exact bound).
- The proposed false-merge bound (≤ 1 %) needs ≥ 299 holdout pairs with **zero** false merges, 473 with one. B's 225
  cannot reach it even with none.

### 14.3 Assumptions neither plan carries through

| Issue | Effect | What to do |
|---|---|---|
| **Clustering** — pairs are drawn inside sampled H3 cells; the split is by cell | effective sample = n / (1 + (m − 1)ρ) for m pairs per cell with intra-cell correlation ρ: 5 pairs, ρ = 0.1 → 1.4 (300 behaves like 214; 420 needed); 10 pairs, ρ = 0.2 → 2.8 | estimate ρ in the pilot; plan few pairs per cell; A's cluster bootstrap at analysis is right but does not fix an under-sized sample |
| **Separate conclusions per stratum** | county × settlement × band is 27–36 cells: A's holdout gives ≈ 25 pairs per cell, B's ≈ 69; with source pairs as a fourth factor 8 and 23. A ± 0.05 estimate at 0.95 needs 73 per cell, at 0.90 needs 139 | neither design supports per-stratum conclusions beyond county × band; say which strata are "indicative only" before labelling |
| **Recall** | missed matches are found in the *unproposed* sample and scaled by its sampling weight; the binomial sizes above assume a simple random sample of true matches. A's 75 unproposed pairs per county (45 held out) leave the recall interval at roughly 0.63–1.00 in an illustrative county; B samples no unproposed pairs at all — its "recall" is within the proposed set | size the unproposed sample from the pilot's miss rate (hundreds to thousands per county); report recall as a weighted estimate with its interval |
| **Label error** | a 1 % wrong-label rate makes a true 0.99 read 0.980 and a true 0.985 read 0.975 — as large as the margin being tested | dual labelling with senior adjudication of every disagreement (both plans), plus an audit sample of *agreed* labels; κ ≥ 0.7 per stratum as an entry condition |
| **Which interval** | Wilson is anti-conservative near 1 | exact (Clopper–Pearson) one-sided bounds for acceptance; Wilson for reporting |

### 14.4 Plan retained

A's plan (`ground-truth-acquisition-plan.md`) stays the working document — sources and conditions, blind dual
labelling, senior adjudication and field verification, H3 resolution-7 split, cluster bootstrap, proposed thresholds —
with these corrections for the owner (D-3, OD-8): per county **about 520 automatic-band holdout pairs**
(≈ 870 labelled at a 60 % holdout) before any design effect, and about twice that if the truth is 0.985; a separately sized
unproposed sample for recall; exact bounds; strata declared indicative in advance. That is roughly 3 500–5 000 labelled
pairs for three counties across the bands if the truth is near 0.99 — more than either plan states (A: 2 000–3 000; B: 3 750 with half held
out). A pilot of ≈ 200 pairs to measure ρ, the miss rate and labeller agreement comes first.

| Check | Status |
|---|---|
| Statistical review of both plans | **PASS** (recomputed; both under-powered as published) |
| Real-world matching accuracy | **NOT VERIFIED — APPROVED LABELLED DATA NOT AVAILABLE**; **BLOCKED** on D-3, D-4, OD-8 |

## 15. Browser E2E history, test integrity and regression evidence

### 15.1 Regression results of this work (all on the working tree; commands in `scripts/chain.sh`)

| Suite | Command | Result | Tests (pass / fail / skip) | A's reported figure → difference |
|---|---|---|---|---|
| Twin, complete CI — **run 1** | `ci/test-backend.sh twin` | **FAIL** (exit 1) | 551: 550 / **1** / 0 | the failure was this work's own: the first version of the idempotency-key change altered the stored form of over-long keys, breaking an existing test — and compatibility with keys already stored. Fixed (existing keys keep their form); kept as `evidence/twin-ci.earlier-run-1/` |
| Twin, complete CI — **run 2** (after the fix) | same | **PASS** (exit 0) | **551 / 0 / 0** + floor (551) | 520 → 551: +26 `test_twin_api_residual_hardening.py`, +5 `test_database_privilege_boundary.py`; none removed |
| M3 QA (step of the Twin CI) | `python3 -X faulthandler -m unittest discover -v …` | PASS in both runs | 58 / 0 / 0 | 58 — same |
| Database acceptance, three independent runs on new clusters | `dev/m5/identity_db_acceptance.py` | **PASS** ×3 | 194 / 0 / 0 each; clusters `7713728600542991791`, `7713730840131887501`, `7713732982038731752` | 194 — same selection |
| Migrations | `git diff 616a882 -- twin/migrations` | empty: **no migration added or modified** | — | 0001–0010 as committed |
| InSAR frontend (the twin web client) | `ci/test-frontend.sh insar-frontend` (`npm ci`, vitest, `tsc -b`, production build, image-CSP check) | **PASS** | **49 / 0 / 0** + build | 45 → 49: +4 `idempotency.test.ts` |
| Weespas | `ci/test-backend.sh weespas` | **PASS** (twice: before and after the last Weespas change) | **1 069 / 0 / 0** (1 067 in the first run) | 1 058 → 1 069: +9 access-token boundary, +2 avatar backfill |
| Weespas on PostgreSQL | `ci/test-backend.sh weespas-postgres` | **PASS** | 542 / 0 / 0 | 542 — same |
| CI scripts' own tests | `python3 -m unittest discover -s ci/tests` | **PASS** | 33 / 0 / 0 | new |
| Browser E2E (twin workbench, Chromium) | `ci/test-twin-e2e.sh`, 8 runs | **6 of 8 passed** — see 15.2 | 14 per run | A: 4 of 4 on its final test file |
| Security: `secrets`, `config`, `workflows`, pipeline parity | `ci/security.sh …`, `pipeline_jobs.py --check` | **PASS** (after one failing first run of `secrets` and `config`, §10) | 15 jobs, 3 tiers | A: pass |
| Security: `sast` | `ci/security.sh sast` | **FAIL** — bandit ratchet, 82 inherited pairs; suppression gate and ruff pass | 465 findings, 0 HIGH | same as A |
| Security: `deps` | `ci/security.sh deps` | **FAIL** — `pillow` HIGH | 129 advisories, 4 not accepted | same blocking advisory as A |
| Benchmark, ONE functional run on the hardened tree | `dev/m5/identity_ops_benchmark.py` (A's parameters) | completed, exit 0: 0 errors in 4 732 requests of the concurrency phases, 132 decisions applied, registry integrity PASS, no 429 | not a measurement for acceptance | — |
| Mobility, Commerce, InSAR backend, Weespas browser suites | — | **NOT RUN** | — | Mobility and the Weespas browser stack need the development key pair (absent, not generated); no Commerce or InSAR backend code changed |
| Hosted CI | — | **BLOCKED / NOT RUN** — see 15.4 | — | — |

No test floor was lowered; no test was skipped, deselected or deleted; no fixture was weakened. Expectations changed
in seven assertions of two existing files, each following a deliberate behaviour change and each keeping or
extending what is checked: `/v1/me` and the authority client's answer now also carry the grant / capabilities
(exact-match assertions extended); the production fixtures use https; plain http to another host became a refused
setting (new case added); `/openapi.json` in production is now 404 where the test said 200 — the requirement it
protected ("production serves no interactive documentation") is covered more widely by a new test.

### 15.2 Browser E2E: history kept, a third test defect found

| Run | Result | What happened |
|---|---|---|
| 1 | 14 / 14 | — |
| 2 | **13 / 14** | `a session that ends while the workbench is open…`: `jsHandle.jsonValue: Execution context was destroyed, most likely because of a navigation` |
| 3 | **13 / 14** | the same test, the same error |
| 4 – 8 | 14 / 14 ×5 | after the test fix below |

Cause — a race in **A's test**, not in the product: the test took its snapshot of the session-ended screen inside
the page as a handle and read the handle after a tab click that can wait five seconds; the product's redirect to
sign-in (1.6 s) destroyed the page first. A's four final runs did not hit it; here two of three did. Fix: the page
hands the snapshot to the test **by value** at the moment it is taken (an exposed function called from a
`MutationObserver`). **All ten assertions of the test are unchanged**; none was removed or relaxed. The failed runs
are kept beside the passing ones (`evidence/twin-e2e-run2/`, `-run3/`).

This is the third successive defect in this one test (two in the gap closure, one here). Five consecutive passes
are not proof that it is now free of races; it should be watched in CI.

Test-integrity comparison (R-7): assertions in the session-ended test — WS1.b 9, promoted set 11, B 9 (two removed),
A 10, now 10. B's removal was a loss of coverage relative to the set B started from; A's rewrite kept every check
of WS1.b and added one.

Earlier history, unchanged and not reconstructed: A's report §I lists every run of the gap closure with its
artifacts; three early runs' artifacts were overwritten there; the output of the original WS1.a failure was never
available; B's attempt 1 log was overwritten and B's runs 4–5 do not exist (R-8).

### 15.3 Evidence that was lost in this work

The report files of the first, failing run of the `secrets` and `config` gates were overwritten by their rerun two
minutes later; the exit codes are in `logs/chain.log` and the findings are recorded in
`evidence/security-gates/FIRST-RUN-FAILURES.txt`. The chain script has kept earlier runs since then (that is how the
failing Twin run 1 is preserved).

### 15.4 Hosted CI

Queried read-only on 2026-11-29 21:31 UTC (`evidence/hosted-ci/status.txt`): the newest runs are for remote `main`
at `5bff617`; the latest (scheduled, 2026-11-29 10:45 UTC) has 21 jobs, every one "completed / failure" with **0
steps run** and the annotation *"The job was not started because your account is locked due to a billing issue."*
Commit `616a882` is not on the remote (9 local commits are unpushed), and nothing was pushed by this work. **No
hosted run exists for the candidate: BLOCKED (billing) / NOT RUN.** Local CI is not hosted CI.

| Check | Status |
|---|---|
| Twin, Weespas, Weespas-PostgreSQL, frontend, database acceptance, M3 QA, CI self-tests | **PASS** |
| Browser E2E | **PASS** on the final test file (5 / 5), with 2 failures of the previous test file on record |
| Test integrity (no floor lowered, no assertion removed) | **PASS** |
| Mobility, Commerce, InSAR backend, Weespas browser suites | **NOT VERIFIED** (not run) |
| Hosted CI | **BLOCKED** |

## 16. CI and deployment-configuration integrity

### 16.1 CI and security gates

| Question | Finding | State |
|---|---|---|
| Scanner versions pinned | gitleaks 8.30.1, OSV-Scanner 2.7.0, actionlint 1.7.12: downloaded by version and **verified by SHA-256 before use**; a mismatch deletes the download and stops. bandit 1.9.4 and ruff 0.17.4 come from the hashed tools lock | as intended |
| Scanner failures swallowed? | No. Every step runs through `pe_step`, which records the exit code; `pe_finish` fails the job if any step failed. bandit / ruff / OSV exit 1 means "findings" and is passed to the gate; > 1 fails the step | verified by reading and by the failing runs of this work |
| A missing tool passes? | No: a failed download stops the job. One soft spot, unchanged: `shellcheck` is optional locally (logged, not failed); hosted runners have it | noted |
| The intended repository and locks | OSV: every `ci/constraints/*.txt` and every tracked `package-lock.json` — and now **verified in the report** (`--all-packages` + `--expect-lock`): 9 locks, 1 210 packages | **fixed** |
| Empty, malformed or incomplete scanner output | dependency gate: passed on `{}` → now exit 2. bandit ratchet: read `{}` or a scan of no file as "everything fixed" → now fatal. Suppression gate: refuses truncated or mismatched scans. Secret scan: the working-tree copy is checked for completeness; stale reports are deleted before each scan | **fixed**, tested (`ci/tests`, 33 tests) |
| History and working-tree coverage of the secret scan | preserved (§10): 58 of 60 commits carry text and are scanned; the tree scan covers tracked + new, non-ignored files | verified |
| Local and pipeline gates consistent | `ci/scripts/pipeline_jobs.py --check`: 15 jobs, 3 tiers — unchanged job set; the new steps run inside the existing `static` (sast) and `dependencies` checks | **PASS** |
| Test floors | none lowered. Raised to the suites as they stand: Twin 520 → 551, InSAR frontend unit 45 → 49. Other floors untouched (Weespas executes 1 069 against a floor of 787) | **PASS** |
| Exit codes propagate | `chain.log` of this work shows 1 for every failing gate and suite, 0 otherwise | verified |
| Temporary directories and report paths | `mktemp -d` under `/tmp/pe.XXXXXX`, removed on exit; reports go to `$PE_REPORTS` | unchanged |
| New scripts | `ci/scripts/nosec_gate.py`, the rewritten `vuln_gate.py`: read JSON, write a Markdown table and (on request) the inventory / baseline; no subprocess, no shell, no network | reviewed |
| A's `-X faulthandler -v` in the M3 QA step | diagnostic only; exit status still the suite's | verified |
| Key generation by `pe_dev_keys` | generated a signing pair in the checkout when none existed → only on a CI runner or on request (§11) | **fixed**, tested |
| Gates test themselves | `gate-selftest` runs the 33 tests before the `deps` and `sast` checks | new |

### 16.2 Deployment and runtime configuration (templates only)

| Item | Finding |
|---|---|
| Port 8005 | consistent in `twin/api/__main__.py` (default), `dev/twin-api.sh`, `InSAR-Final-main/frontend/vite.config.ts` (proxy target), the gateway template (`proxy_pass http://127.0.0.1:8005`), the benchmark and the browser stack (free ports). Commerce keeps 8003 (`dev/commerce-backend.sh`, unchanged) |
| Gateway route for the twin API | **still disabled**: every line of the `/twin-api/` block is a comment (checked: no uncommented line of the template mentions the twin). Added inside the comment: proposed shared rate limits |
| Production cannot run with development authentication | the API requires `TWIN_ENV`; with `production`: a key, the session authority (required, https or loopback, secret set), RS256 only, the explicit review grant, no `*` origins or hosts. The shipped template is accepted once its secret is filled and names no reviewer (tested: `test_the_production_template_is_accepted…`) |
| Session-authority address in the template | was `http://weespas-authority.internal:8000` — plain http to another host, and the authority's stand-alone port is 8010. Now `https://weespas-authority.internal:8010` with an optional CA bundle. TLS termination in front of the authority is the operator's to provide |
| `config-*` gates | all template keys are read by code; production pins hold |
| Deployed runtime | **NOT VERIFIED — DEPLOYED ENVIRONMENT NOT INSPECTED.** Nothing was deployed, connected to or changed outside this checkout |

## 17. Licensing and legal decision requests

Nothing here is a legal conclusion. The repository records, for every external source, a licence statement "as
found" with `licence_verified = false`, `internal_use = not_authorized` and
`distribution_clearance = pending_legal_review` (migrations 0003–0006); downloading or packaging a dataset has
approved nothing. Decision D-4 (`../m5-1/owner-decisions.md`) is open.

What is third-party and what is Weespas's own:

| Third-party data (rights belong to others) | Weespas-owned (rights are Weespas's, subject to what it is derived from) |
|---|---|
| Google Open Buildings v3; Microsoft Global ML Building Footprints; OpenStreetMap; HydroSHEDS; CHIRPS; SoilGrids; OCHA / geoBoundaries boundaries; Copernicus DEM | the identity registry (`wsp_id`, lineage, decisions), match proposals and reviewer decisions, quality and QA results, the synthetic generators and fixtures, the software, analytics and enrichment computed on top |

Questions for the owner / legal review — each blocks exposure or export, none blocks engineering:

| # | Question | Why it matters here |
|---|---|---|
| L-1 | Which licence does Weespas take Google Open Buildings under — CC BY 4.0 or ODbL? | the two differ on share-alike for derived databases |
| L-2 | Are candidates and assets whose geometry is one OpenStreetMap footprint a *derivative database* under ODbL share-alike? Does serving them through the twin API, or exporting them to a customer, count as conveying it? | an admitted asset's geometry is, by the recorded basis, one source's footprint; the API returns it with a provenance summary |
| L-3 | Microsoft footprints: the acquired `LICENSE` file states one licence ("CDLA Permissive 2.0" as recorded), the catalogue another (ODbL). Which applies to the release that was acquired? | the two records in the repository disagree; marked NOT VERIFIED there |
| L-4 | HydroSHEDS: "no stand-alone redistribution" — may derived catchments or rivers appear in a customer export or a public map? | M3 layers derive from it |
| L-5 | Attribution: what must an API response, a map and an export carry for each source? | the API returns `source_id` and method in the provenance summary, not a licence or attribution text; no export path exists yet |
| L-6 | May the permanent identifier (`wsp_id`), lineage and decisions — Weespas-owned — be published or sold separately from the third-party geometry they refer to? | the product distinction above depends on it |
| L-7 | Internal engineering use of the three footprint sources: is it authorised today? | the registry says `internal_use = not_authorized`; every test and benchmark here uses synthetic footprints, and the real M4 run was imported for engineering only |
| L-8 | Field verification and imagery for ground truth (§14): licence to annotate and retain derived labels; privacy review for field work (D-6) | precondition of OD-8 |

Safe default kept: nothing is published, exported or routed; the API is not reachable from outside the host.
**Status: BLOCKED — D-4.**

## 18. Owner decision register

Updated in place: `owner-decision-register.md` (same directory). OD-1 … OD-12 keep their identifiers and text; an
update section records, per entry, what changed technically and whether implementation is blocked; OD-13 … OD-17 are
new. M5.1's D-1 … D-12 remain open in full. **No decision was taken, closed or renamed by this work.**

| ID | Decision required | Recommended | Blocked pending approval? |
|---|---|---|---|
| OD-1 | exposure of the twin API beyond the internal network | internal only until D-4 and OD-2 hold | yes |
| OD-2 | production configuration and its verification on the real host | approve the hardened template; verify the deployment | deployment: yes |
| OD-3 | who reviews identities (named subjects, or a Weespas capability) | name reviewers explicitly; later a Weespas capability | yes — nobody reviews in production until then |
| OD-4 | automatic matching | none until D-2 / D-3 are met on real data | yes |
| OD-5 | production admission policy | per D-1 | yes |
| OD-6 | physical merges and splits | reviewer decision with a second approver (OD-16) | yes |
| OD-7 | performance targets and the reference environment | decide T-1 … T-7; name the environment | yes |
| OD-8 | ground truth: acquisition, labelling, evaluation | the corrected plan of §14; pilot first | yes |
| OD-9 | dependency risk (pillow / Python 3.11, PyJWT 2.9.0, python-jose, maplibre-gl) | plan the runtime and library upgrades; interim mitigations | upgrades: yes |
| OD-10 | scanner exceptions and the bandit baseline | approve the two content-bound exceptions; review, then re-record, the baseline | acceptance: yes |
| OD-11 | the M3 crash as a known risk | accept as open, obtain a core dump on a suitable host | no |
| OD-12 | dwelling privacy enforced in the database | yes, before any real dwelling data (prototype in §7) | yes |
| OD-13 | token contract: `iss` / `aud`, a twin scope, per-service keys, RS256 mandatory | staged migration; dedicated twin scope | yes (global contract) |
| OD-14 | shared rate limits at the gateway | the proposed directives, tuned on the reference environment | values: yes |
| OD-15 | revocation for Mobility | introspection (or a short enforced lifetime) | yes |
| OD-16 | second-person authorisation and audit policy | two-person rule for split and physical merge | yes |
| OD-17 | review of the 72 inherited suppressions | review, starting with `ops/backup` | no |

## 19. Residual acceptance matrix

| # | Area | Status | Why |
|---|---|---|---|
| 1 | Baseline and evidence reconciliation | **PASS** | exact baseline; every listed discrepancy traced to raw evidence; what cannot be established is said (§2) |
| 2 | `# nosec` audit of WS1 code | **PASS** | 39 findings, each with a disposition; none unexplained; suppressions gated |
| 3 | Bandit ratchet (repository-wide) | **FAIL** | 82 inherited pairs above the baseline, 0 HIGH; baseline not regenerated (OD-10); 72 inherited suppressions not reviewed (OD-17) |
| 4 | JWT trust — Weespas access-token boundary | **PASS** | defect demonstrated and fixed |
| 5 | JWT trust — issuer / audience, dedicated scope, key separation | **BLOCKED** | a global token-contract change (OD-13); the twin API's verifier side is done and inactive |
| 6 | Mobility revocation | **BLOCKED** | offline verification; owner decision OD-15; suite not run |
| 7 | Twin API authorisation and exposure (code and templates) | **PASS** | route inventory pinned; production fails closed; explicit review grant; audit events |
| 8 | Shared rate limiting | **PARTIAL** | per-process backstops only; the gateway limit is a proposal (OD-14) |
| 9 | Reviewer admission; second-person rule | **BLOCKED** | OD-3, OD-16 — no reviewer is named, no rule introduced |
| 10 | Database privilege boundaries | **PASS** | matrix measured on a disposable database |
| 11 | Dwelling privacy at the database | **FAIL** (known gap) / **BLOCKED** | the read credential reads dwelling rows; real dwelling data refused meanwhile; row security prototyped; OD-12 |
| 12 | Identity transaction and idempotency integrity | **PASS** | reviewed; ambiguity fixed; races tested |
| 13 | Vulnerability gate logic and baseline integrity | **PASS** | fail-closed for legacy entries, severity, empty scans |
| 14 | Dependency gate | **FAIL** | `pillow` 12.3.0 HIGH, no release for Python 3.10; inherited runtime advisories (OD-9) |
| 15 | Secret scan and its exceptions | **PASS** | content-bound; not owner-approved (OD-10) |
| 16 | Development key-path integration (configuration) | **PASS** | portable, consistent, no key generation |
| 17 | Existing development key pair; active runtime configuration | **NOT VERIFIED** | the pair and the `.env` files are absent from this checkout |
| 18 | M3 QA native crash | **NOT VERIFIED** | NOT REPRODUCED — ROOT CAUSE UNRESOLVED (OD-11) |
| 19 | Performance acceptance | **BLOCKED** | no approved target, no reference environment (OD-7); A's evidence audited |
| 20 | Real-world matching accuracy | **NOT VERIFIED** / **BLOCKED** | APPROVED LABELLED DATA NOT AVAILABLE (D-3, OD-8); both plans under-powered as published |
| 21 | Browser E2E | **PASS** | 5 / 5 on the final test file; 2 earlier failures (a test race) on record |
| 22 | Regression: Twin, Weespas, Weespas-PostgreSQL, frontend, database acceptance | **PASS** | §15; one failing Twin run (this work's own defect, fixed) on record |
| 23 | Mobility, Commerce, InSAR backend, Weespas browser suites | **NOT VERIFIED** | not run |
| 24 | CI and gate integrity | **PASS** | §16 |
| 25 | Deployed configuration | **NOT VERIFIED** | DEPLOYED ENVIRONMENT NOT INSPECTED |
| 26 | Hosted CI | **BLOCKED** | billing lock; candidate not on the remote |
| 27 | Licensing | **BLOCKED** | D-4; questions L-1 … L-8 |
| 28 | Owner decisions | **BLOCKED** | D-1 … D-12, OD-1 … OD-17 open |

**M5.2 WS1 is not complete and not accepted.** Three gates fail (bandit ratchet, dependency gate, dwelling privacy
at the database), and the owner decisions, the labelled data, the reference environment and hosted CI are outside
what engineering can supply.

## 20. Changed source files and unresolved blockers

Starting HEAD `616a88270543274f869bbae67e078bf0ea7d8f3d`; final HEAD the same. Nothing staged, committed, pushed or
stashed. 41 tracked files modified, 16 files added (untracked). No migration, no key, no archived evidence touched.

| Area | Modified | Added |
|---|---|---|
| Twin API | `twin/api/app.py`, `auth.py`, `config.py`, `errors.py`, `session_authority.py`, `queries.py` (suppression reasons only) | `twin/api/audit.py`, `twin/api/limits.py` |
| Twin identity | `twin/identity/hierarchy.py` (real dwelling records refused), `lifecycle.py` (suppression reasons only) | — |
| Twin tests | `twin/tests/test_twin_api.py`, `test_twin_api_hardening.py` (expectations following behaviour changes), `twin/e2e/identity-review.e2e.cjs` (race in the session-ended test; assertions unchanged) | `twin/tests/test_twin_api_residual_hardening.py`, `test_database_privilege_boundary.py` |
| Weespas | `weespas/services/auth_service.py` (access-token allow-list), `weespas/scripts/backfill_avatar_downscale.py`, `weespas/.env.example` | `weespas/tests/test_access_token_boundary.py`, `test_avatar_backfill_formats.py` |
| Web client | `InSAR-Final-main/frontend/src/components/identity/DecisionForm.tsx` | `src/lib/idempotency.ts`, `idempotency.test.ts` |
| CI and gates | `ci/security.sh`, `ci/lib.sh`, `ci/scripts/vuln_gate.py`, `ci/scripts/ratchet.py`, `ci/baselines/test-floors.json` (raised), `.gitleaksignore`, `ci/SECURITY_BASELINE.md`, `ci/TEST_INVENTORY.md` | `ci/scripts/nosec_gate.py`, `ci/security/nosec-inventory.json`, `.gitleaks.toml`, `ci/tests/test_vuln_gate.py`, `test_nosec_gate.py`, `test_ratchet.py`, `test_dev_key_paths.py` |
| Development tooling | `dev/lib.sh`, `dev/weespas-backend.sh`, `dev/commerce-backend.sh`, `dev/mobility-backend.sh`, `dev/insar-backend.sh`, `dev/twin-api.sh`, `dev/m5/identity_ops_benchmark.py`, `identity_ops_compare.py`, `identity_db_acceptance.py`, `synthetic_pairs.py`, `commerce/.env.example` | — |
| Deployment templates | `deploy/twin.env.prod.example`, `deploy/insar-gateway.conf` (comments inside the disabled block) | — |
| Documentation | `README.md`, `twin/README.md`, `docs/insar-city-digital-twin/README.md`, `12-m5-2-identity-operations.md`, `m5-2/owner-decision-register.md` | `m5-2/ws1-residual-hardening-report.md` |

Not changed, deliberately: migrations 0001–0010; `dev/scripts/download_m3_inputs.py`; `dev/m3qa`; Commerce, Mobility
and InSAR backend code; what Weespas mints; the bandit and vulnerability baselines' accepted content; A's and B's
evidence; any key.

Unresolved blockers, in the order they matter:

1. **Owner decisions** — D-1 … D-12 and OD-1 … OD-17, all open (§18).
2. **`pillow` on Python 3.10** — the dependency gate fails until the runtime moves or the risk is accepted (OD-9).
3. **Dwelling privacy at the database** — needs OD-12; until then no real dwelling record can be registered.
4. **No reviewer exists in production** — by design of this work, until OD-3 names one.
5. **Token contract** — `iss` / `aud`, a twin scope, per-service keys; Mobility revocation (OD-13, OD-15).
6. **Labelled real-world data**, **an approved performance target and reference environment**, **the licence
   review** (D-3, D-4, D-11, OD-7, OD-8).
7. **The development key pair** — absent from this checkout: its verification, and the suites that need it, are
   outstanding.
8. **The M3 QA crash** — unexplained; needs a host that can produce a core dump.
9. **Hosted CI** — billing lock; the candidate is not on the remote.
10. **The bandit baseline** and the 72 inherited suppressions — review work (OD-10, OD-17).
