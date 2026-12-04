# Verification evidence — Production Readiness Baseline, workstream 1

Automated regression and release gates. Everything below was **measured on this machine** (WSL2
Ubuntu 22.04, PostgreSQL 14.24 + PostGIS 3.2, Redis 6.0.16, Python 3.10.12, Node 22.23) on
**2026-11-06**, starting from commit `4406314` (parent repository `main` and this worktree, both
verified) plus this change, uncommitted. **Nothing has run on GitHub Actions**, and nothing was
pushed or committed: hosted execution and branch protection are **NOT VERIFIED** (§9).

## 1. Initial assessment (before this change)

| Area | Found |
|---|---|
| CI | **none**: no `.github/`, no other CI system, no pre-commit hooks |
| Hosting | `origin` = `github.com/jeff254-kedjango/PE` → **GitHub Actions** is the provider. Primary branch `main` |
| Services | Weespas (FastAPI, PostgreSQL, Redis, Celery, Alembic), Commerce (FastAPI, PostgreSQL + PostGIS, Redis; no Alembic: `create_tables()` + additive DDL at boot), InSAR (FastAPI read API over DuckDB + spatial; Celery pipeline), Mobility (FastAPI, Redis only) |
| Frontends | `weespas-frontend` (Weespas + the Commerce `/trade` UI; vitest, tsc, a `lint` script that **could not run: no ESLint config was ever committed**) and `InSAR-Final-main/frontend` (tsc + build only, **no test framework**) |
| Test frameworks | pytest (4 backends), vitest (Weespas frontend), Playwright via `NODE_PATH` from an **ad-hoc install outside the repo** (`/tmp/pw`), Node scripts against the dev stack (`commerce/e2e`) |
| Dependency manifests | `requirements.txt` per backend: Weespas 41/43 pinned, Commerce + Mobility fully pinned, **InSAR 0/16 pinned**. No Python lockfiles. Frontends: `package-lock.json` (good) |
| Security / static tooling | **none** (no secret scanning, no dependency audit, no SAST) |
| Import mechanism | code imports `PE.<service>`, resolved from **the parent of the checkout directory**. It works only if the checkout is literally named `PE` (on GitHub: `/home/runner/work/PE/PE`). In this worktree (named `elm`) it did not resolve at all; next to a different `PE/` clone it would silently test **that** clone's code |
| Migrations | Weespas: Alembic over 13 managed tables + `create_all` for everything. A tested upgrade path exists (`test_migration_upgrade.py`, from git history). **No working fresh-install path was documented or tested**: `alembic upgrade head` on an empty database fails (`relation "properties" does not exist`), and `create_all` then `upgrade head` fails (`DuplicateTable notification_audit`). Commerce: `create_tables()` at every boot, **never exercised on PostgreSQL by any test** |
| Skips (the `WEESPAS_REQUIRE_*` items) | `WEESPAS_REQUIRE_AUTH_TESTS` / `WEESPAS_REQUIRE_PG_TESTS` exist and work. **Silent skips found**: `test_event_bus.py` (no Redis; also hung collection ~2 min on an address that drops packets), Commerce `test_proximity_postgis.py` (no URL), **all 19 Mobility tests** (no Redis: exit 0), the migration tests without git history, the InSAR suites without `demo.duckdb` |
| Playwright runner | **silent SQLite fallback** when `initdb` is missing; fixed default ports (collide between concurrent runs) |
| Payments | the "Daraja mock" is `monkeypatch(mpesa_client.stk_query)` in the billing unit tests; no HTTP mock, no browser payment journey. Billing is disabled without credentials |
| Test isolation | Weespas `conftest.py` used one fixed `/tmp/weespas_test.sqlite3` and deleted it at session end, so two concurrent runs shared and deleted each other's database (observed here: another worktree ran its suite concurrently) |

### Baseline execution (existing suites as-is, real Redis + PostgreSQL provided, before any change)

| Suite | Result | Wall time |
|---|---|---|
| Weespas (incl. `tests/postgres`) | 805 passed, 0 skipped | 588 s |
| Commerce (SQLite) | 951 passed; the one PostGIS test errored on my own setup error (a Unix-socket path over 107 bytes), and passed once that was fixed | 369 s |
| InSAR | 232 passed | 139 s |
| Mobility | 19 passed | 2 s |
| Weespas frontend | tsc ok (15 s); vitest 99 files / 1582 passed (86 s); build ok (8 s) | |
| InSAR frontend | `tsc -b` ok (5 s); build ok (12 s) | |

## 2. What was implemented

| Piece | Files |
|---|---|
| Workflows (GitHub Actions; actions pinned to commit SHAs) | `.github/workflows/_pipeline.yml` (every job once; called with a tier), `ci.yml` (PR tier), `release.yml`, `extended.yml` (nightly + failure issue), `.github/actions/setup/action.yml` |
| Runners (same commands locally and in CI) | `ci/lib.sh`, `ci/test-backend.sh`, `ci/test-frontend.sh`, `ci/test-e2e.sh`, `ci/test-cross-service.sh`, `ci/security.sh`, `ci/repeat.sh`, `ci/verify.sh`, `ci/install-system-deps.sh`, `ci/lock-python.sh` |
| Gates and guards | `ci/pytest_pe_guard.py` (no skips; this checkout's code), `ci/scripts/gate.py` (the one required status), `ci/scripts/pipeline_jobs.py` (workflow → commands; gate parity), `ci/scripts/playwright_gate.py`, `ci/scripts/test_floor.py` + `ci/baselines/test-floors.json`, `ci/skip-allowlist.txt` |
| Reproducibility | `ci/constraints/{weespas,commerce,insar,mobility,tools}.txt` (exact locks; `check_python_lock.py`), `ci/e2e-tools/package{,-lock}.json` (Playwright + axe) |
| Security / static | `ci/scripts/vuln_gate.py` + `ci/security/vulnerability-baseline.json`, `.gitleaksignore`, `ci/scripts/ratchet.py` + `ci/baselines/{eslint-weespas-frontend,bandit,ruff}.json`, `ci/scripts/check_config.py`, `weespas-frontend/.eslintrc.cjs` |
| New regression tests | `weespas/tests/postgres/test_fresh_install.py` (fresh install; parity with an upgraded DB; append-only guards), `commerce/tests/test_schema_postgis.py` (fresh install, every-boot idempotency, upgrade from two earlier releases, `seq` backfill), `InSAR-Final-main/backend/tests/test_ratelimit_redis.py` (rate limiting on real Redis; fail-open), Commerce PostgreSQL mode (`COMMERCE_TEST_DB=postgres`, `commerce/tests/conftest.py`) |
| Application fixes, each with a test that failed before it | `weespas/migrations/env.py` (models it missed → autogenerate wanted to DROP 3 live tables), `weespas/core/database.py` `guard_on_create` + `models/insar_link.py` + `models/billing.py` (append-only triggers absent on a fresh install), `commerce/core/database.py` (missing additive DDL for `sellers.weesstock_listed`), `weespas-frontend/src/components/auth/CodeEntryForm.tsx` (resend countdown could end up to 1 s before the server's cooldown) |
| Test-infrastructure fixes | `weespas/tests/conftest.py` (per-process SQLite file), `weespas/tests/test_event_bus.py` (bounded Redis probe), `weespas-frontend/e2e/run-auth-e2e.sh` (`E2E_REQUIRE_POSTGRES`), `downstream.e2e.cjs` / `device-sessions.e2e.cjs` (two measured synchronization races, below) |
| Documents | `ci/README.md` (operation, tiers, release policy, admin settings), `ci/TEST_INVENTORY.md`, `ci/SECURITY_BASELINE.md`, this file. `README.md` / `weespas/tests/README.md` updated |

Each application fix was proven necessary by a test that failed without it, and passes with it:

| Fix | Failing evidence before | After |
|---|---|---|
| `env.py` imports every model | `alembic check` on a fresh install: `remove_table notifications / flag_review / flag_review_view` | `No new upgrade operations detected` |
| append-only guards on fresh installs | `test_fresh_install.py` with the guard disabled: 2 failed (triggers missing; trigger set ≠ upgraded) | 2 passed; UPDATE / DELETE / TRUNCATE refused on both tables |
| Commerce `weesstock_listed` additive DDL | `test_a_database_built_by_an_earlier_release_upgrades_to_the_fresh_schema[c6d44bd]` failed: `sellers` differs | 4 / 4 passed |
| deadline-based resend / expiry countdown | new vitest `a resend mid-tick keeps the button disabled for the WHOLE cooldown…` failed (enabled 2.1 s into a 3 s cooldown); the browser test failed on the mobile project (429 `cooldown` instead of `send_limit`) | vitest 19 / 19 auth tests; browser 10 / 10 (both projects × 5) |

## 3. Guards proven to fail closed

Each guard was run against a deliberately broken input and observed to fail:

| Guard | Broken input | Observed |
|---|---|---|
| skip guard | Mobility with no Redis | without the guard: 19 skipped, **exit 0**; with it: **exit 1** |
| foreign-code guard | a second copy of `PE/mobility` earlier on `sys.path` | `Exit: pe-guard: modules imported from OUTSIDE the checkout`, **exit 3** |
| `WEESPAS_REQUIRE_PG_TESTS` | an unusable PostgreSQL socket path | `Failed: could not start a throwaway PostgreSQL … a failure, not a skip` |
| vulnerability gate | baseline minus one HIGH (pyjwt CVE-2025-45768) | `1 new (1 blocking)`, **exit 1** |
| ESLint ratchet | a new file with a conditional hook | `NEW src/__ratchet_probe.ts :: react-hooks/rules-of-hooks`, **exit 1** |
| test floor | Mobility report with 18 tests (floor 19) | `FEWER than its floor`, **exit 1** |
| gate | synthetic results: one job skipped / cancelled / absent / unknown failure; release without cross-service | each **FAILED**; all-green passed |
| gate parity | the gate's PR tier missing `browser-e2e` | `tier pr: runs … gate requires …`, **exit 1** |
| actionlint | a typo'd input and an unknown `needs` job | both reported, **exit 1** |
| secret scan | its own `.gitleaksignore` comment quoting the false-positive value | flagged (comment reworded) |
| provider guard | `MPESA_CONSUMER_KEY` set; `PAYMENT_RAIL=mpesa`; an (empty) `mobility/.env` present | `refusing to run with live provider settings: …` for each, **exit 1** |

## 4. Execution evidence

Every number below comes from a `ci/verify.sh` run: a clean snapshot (full-history clone of this
repository + this working tree's 23 changed/new paths; no venvs, `node_modules`, keys, `.env` or
seeded data), the tier's jobs read from `_pipeline.yml`, and the same `gate.py` CI requires. The
evidence directories (logs, JUnit, Playwright JSON, `summary.json` per job) are under
`.ci-work/verify/<tier>-<UTC time>/` (gitignored, local).

### Per suite (PR tier, identical in each passing run)

| Suite | Engine(s) actually used | Tests executed | Passed | Failed | Skipped | Floor |
|---|---|---:|---:|---:|---:|---:|
| `weespas` | SQLite file; **real Redis** (private `redis-server`: OTP / rate-limit Lua scripts; Pub/Sub bus) | 769 | 769 | 0 | 0 | 769 |
| `weespas-postgres` | **PostgreSQL 14.24** throwaway clusters; **real Redis**; git history | 38 | 38 | 0 | 0 | 38 |
| `commerce` (pass 1) | SQLite; **real Redis** (denylist); **PostGIS 3.2** for the PostGIS suites | 956 | 956 | 0 | 0 | 956 |
| `commerce-postgres` (pass 2) | **PostgreSQL 14.24 + PostGIS 3.2** (production schema per test); **real Redis** | 952 | 952 | 0 | 0 | 952 |
| `insar` | DuckDB + spatial on a freshly seeded synthetic `demo.duckdb`; **real Redis** (rate limit; Celery result backend) | 234 | 234 | 0 | 0 | 234 |
| `mobility` | **real Redis** (GEO + Pub/Sub) | 19 | 19 | 0 | 0 | 19 |
| `weespas-frontend-unit` | vitest / jsdom | 1583 | 1583 | 0 | 0 | 1583 |
| `e2e-pr` | Chromium; full stack on PostgreSQL 14 + PostGIS, Redis | 47 | 47 | 0 | 0 | 47 |
| **Total** | | **4598** | **4598** | **0** | **0** | |

Plus, in every PR run: tsc (Weespas + InSAR frontends), both production builds, the image-CSP
deployability check, the ESLint / bandit / ruff ratchets (no new findings), 9 configuration checks,
actionlint + gate parity, gitleaks (history + working tree: 0 findings), OSV-Scanner (133 known
advisories, 0 new), and the lock check of 5 Python environments (every installed distribution
pinned: weespas 77, commerce 35, insar 89, mobility 30, tools 8) + `npm ci` of 3 projects.

After each browser run the API log was scanned for every one-time code the run issued: **0 of 39**
found in each final PR run (release run: §6).

## 5. Repeatability: three consecutive successful complete runs

Mandatory deterministic regression suite = the whole PR tier (every row of §4 + the static and
security jobs). Three consecutive `ci/verify.sh pr` runs on the **final tree**, each a fresh
snapshot (identical change list: hash `60badbd60336`), no retries anywhere, nothing changed between
them:

| Run | Evidence (`.ci-work/verify/`) | Gate | Tests | Failed | Skipped | Serial wall time |
|---|---|---|---:|---:|---:|---:|
| 1 | `pr-20261106T093522Z` | **passed** | 4598 | 0 | 0 | 1771 s |
| 2 | `pr-20261106T100457Z` | **passed** | 4598 | 0 | 0 | 1799 s |
| 3 | `pr-20261106T103502Z` | **passed** | 4598 | 0 | 0 | 1650 s |

### Every failed run along the way, with its cause

No failure was retried into a pass. Each one was diagnosed from its evidence and either fixed
(where the cause was the code or the CI) or recorded (where it was this machine):

| # | Run | Failed | Cause (from the evidence) | Disposition |
|---|---|---|---|---|
| 1 | release-tier browser run (`test-e2e.sh release`) | `downstream.e2e.cjs` "commerce refusing every token does not loop" (3 mints, expected 2) | reproduced **1 in 10** in isolation. The trace: the home page's own mint was counted *after* the test's `networkidle` baseline. The app made exactly 1 mint + 1 renewal (no loop) | **test synchronization fixed** (explicit wait for that mint; assertion unchanged). 20 / 20 in isolation |
| 2 | `pr-20261106T054359Z` | `insar` `test_pipeline_phase3.py::test_status_is_readable_without_token` | the control API reads Celery's result backend: Redis at `REDIS_URL`, defaulting to a developer's `localhost:6379` | **runner fixed**: private Redis for the InSAR job |
| 3 | `pr-20261106T061544Z` | `device-sessions.e2e.cjs` "with Redis not answering…" | `commerceTokenOf` waited for "the next mint" and caught the *outgoing* page's mint, whose body the navigation then discarded | **test helper fixed**. 12 / 12 in isolation |
| 4 | `pr-20261106T065139Z` | `device-sessions.e2e.cjs` "a sign-out whose outcome … could not confirm" | Chromium aborted the Profile chunk with `net::ERR_NETWORK_CHANGED` (trace: status −1). This host runs WSL mirrored networking; `dmesg` shows its connectivity checker failing 2211 times since boot, including at that moment | **environmental, not changed.** No retry added |
| 5 | `release-20261106T084830Z` | `auth.e2e.cjs` "sign-in: resending waits out the cooldown…" **[mobile]** | **application defect**: the resend countdown decremented on a tick phased from mount, so a resend answered mid-second re-enabled the button up to 1 s BEFORE the server's cooldown ended (the 4th send got 429 `cooldown`, not `send_limit`) | **fixed** in `CodeEntryForm.tsx` (deadline-based), with a vitest regression test that failed before. Browser 10 / 10 on both projects |
| 5b | (same run) | the Playwright gate refused the **5 by-design mobile skips** | **CI defect**: allowlist globs used `fnmatch`, which reads `[mobile]` as a character class | **fixed** (`_glob`, in both guards). Re-gating that report: 5 allowlisted, 1 refused |

Between #4 and #5, a series of three PR runs passed consecutively (`pr-20261106T072123Z`,
`…074840Z`, `…081653Z`: 4597 / 4597 each). It is **superseded**, not counted: fix #5 changed the
tree afterwards, and the series above is the one run on the final code.

The release-only and extended-only checks (cross-service, M2 fence, startup trials, database
partition) are not part of this series. Each ran on its own (§6), and the extended tier repeats
every backend suite three times nightly (`ci/repeat.sh`; its hosted run is NOT VERIFIED).

## 6. Release and extended tiers

**Release tier on the final tree: `ci/verify.sh release` → `release-20261106T110257Z`, gate
passed**, 12 / 12 jobs (same snapshot hash as §5):

| Job | Result | Detail |
|---|---|---|
| the 10 non-browser PR-tier jobs | all success | identical suites and counts to §4 |
| `browser-e2e` (desktop + mobile) | success, 658 s | 94 tests: 89 passed first time, **5 allowlisted** by-design skips (the mobile project of the two one-viewport journeys), 0 refused. Log scan: 0 of 70 issued codes in the API log |
| `cross-service` | success, 159 s | `downstream_revocation_e2e.py`: every check passed (incl. 5 trials × 12 concurrent mints racing a sign-out, all 60 tokens refused after it; Redis stale / gone; services restarted; authority DB down → fail closed). `concurrent_startup_check.py`: 4 concurrent startups per service, all exit 0 |
| **Total** | | **4645 tests, 4640 passed, 0 failed, 5 allowlisted skips** |

**Extended tier (cross-service extras), run once with `ci/test-cross-service.sh extended`:** all
passed: revocation **with the M2 rollout fence** (the previous release's commerce from git) 134 s,
3 concurrent-startup trials per service 68 s, **database partition** (100 % packet loss on loopback
via `tc netem`, inside an unprivileged user + network namespace) for Weespas 18 s and Commerce
16 s: "vanished database → error within 10 s on every pool". That run predates fixes #5 / #5b of
§5, which touch neither those scripts nor the code they exercise. The extended tier's
`repeatability` job (`ci/repeat.sh 3 <suite>` per backend suite) was exercised through §5's
equivalent and has not run as a hosted matrix job.

## 7. Durations

Local `ci/verify.sh` runs jobs **one after another** on one machine. GitHub Actions runs them in
**parallel** on separate runners, so the hosted wall time is about the slowest job plus runner setup.

| Tier | Local serial (final runs) | Slowest job (≈ hosted critical path) | Target | Status |
|---|---|---|---|---|
| PR | 1650 / 1771 / 1799 s (27.5–30.0 min) | `commerce` 464–561 s (7.7–9.4 min) | ≤ 30 min | serial ≈ at target; hosted expected ≈ 10–13 min with setup. **NOT VERIFIED on GitHub** |
| Release | 2073 s (34.6 min) | `browser-e2e` 658 s (11.0 min) | ≤ 45 min | serial within target; hosted expected ≈ 13–16 min. **NOT VERIFIED on GitHub** |

Per job (final PR runs, seconds): static 8–11 · secrets 3–5 · dependencies 91–157 · weespas
283–302 · weespas-postgres 140–162 · commerce 464–561 · insar 84–102 · mobility 2–4 ·
weespas-frontend 119–137 · insar-frontend 22–24 · browser-e2e 404–434. (Each with warm caches for
virtualenvs and tool binaries; a cold run adds ~1–3 min of installs per job.)

**Bottlenecks, and safe optimizations** (none applied, so that no mandatory test was weakened):
* `commerce` runs the suite twice (SQLite 162–202 s, PostgreSQL 260–364 s). The PostgreSQL pass pays
  a fresh `CREATE DATABASE … TEMPLATE` per test (~0.15 s × 952) and the WeesStock seeder tests
  (~107 s). Split the two passes into parallel jobs, or truncate between tests instead of cloning.
* `browser-e2e` runs one worker on purpose (shared rate limits). Shard specs across jobs, each with
  its own stack.
* `weespas` has no dominant test (769 tests, ~0.38 s each; bcrypt hashing). `pytest-xdist`, after an
  isolation audit of the shared SQLite file / module-level clients.
* `dependencies` downloads the OSV database each run. Cache it per day.

## 8. Remaining gaps: what is not done, why, and what it would take

| # | Gap | Why not done here | What would close it |
|---|---|---|---|
| G1 | **Hosted CI never executed.** No workflow has run on GitHub | no push, commit or settings change was permitted, by instruction | promote the change; open a PR; the *CI* workflow runs. Check that all 11 PR jobs + `PR / Required checks` are green, then dispatch *Release verification* and *Extended verification* once |
| G2 | **Branch protection / rulesets not configured** | repository administration is out of reach and out of mandate | `ci/README.md` → "Administrator configuration" (ruleset on `main` requiring `PR / Required checks`; `release/**` requiring `Release / Required checks`; tag ruleset) |
| G3 | First-hosted-run risks not exercisable locally: PGDG apt install of PostgreSQL 14 on `ubuntu-24.04`, purge of the image's PostgreSQL 16, the AppArmor user-namespace sysctl, `playwright install --with-deps`, network access to `extensions.duckdb.org` (DuckDB spatial) and `api.osv.dev`, shellcheck findings on `ci/*.sh` (shellcheck was unavailable locally; the scripts passed `bash -n` and a manual review) | local machine ≠ runner image | the first hosted run (G1); each failure surfaces as that step's log in the job's artifact |
| G4 | **No browser payment journey**; no HTTP-level Daraja mock exists to reuse | building one is new test infrastructure, a payment-workstream item | an in-repo Daraja stub server (OAuth, STK push, STK query, callback) started by `run-auth-e2e.sh`, plus a checkout spec. The billing state machine itself (forged callbacks, duplicate settles, Daraja down) is covered by `test_billing_service.py` / `test_billing_router_hardening.py` |
| G5 | **InSAR frontend has no unit tests** (no framework) | adding a test framework is a frontend dependency decision | vitest (as in `weespas-frontend`) for `src/lib/*`. Its user-visible contracts are asserted in the browser by `downstream.e2e.cjs` |
| G6 | **No code-coverage measurement** (no coverage tool in any lock) | adding it changes every service's lock; a coverage % without a baseline was explicitly not wanted | `pytest-cov` / `@vitest/coverage-v8` in CI-only overlays, record a baseline, then ratchet critical modules. Interim guard: test-count floors + route-authorization coverage tests |
| G7 | `commerce/e2e/*.js` (25 live-stack scripts) and `mobility/e2e/dispatch.e2e.js` not in CI | they need the persistent seeded dev stack | a seeding fixture + throwaway launcher (`TEST_INVENTORY.md`, "Not run by CI") |
| G8 | Weespas: `alembic upgrade head` on an **empty** database fails, and so does `create_all` → `upgrade head` | a baseline-revision redesign is out of scope | the supported fresh-install procedure is now pinned by a test: `create_all` (app start) → `alembic stamp head`. Document it in the deployment runbook (deployment workstream) |
| G9 | **Known schema drift** on databases upgraded along production's path (`flag_review.flag_id`, `payment_intent.checkout_request_id`: UNIQUE constraint vs the models' UNIQUE index, plus a redundant index). Enforcement is identical | reconciling it is a production migration on the payment table | a migration in the database workstream; `KNOWN_UPGRADE_DRIFT` in `test_fresh_install.py` then must be emptied (the test enforces exactly that) |
| G10 | **Defects recorded, not fixed** (outside this task): conditional React hooks in `StaffPage.tsx` / `StatsPage.tsx` (crash when the auth state flips while mounted); `weespas/relink_eunice.py` syntax error; `DELETE /admin/users/{id}` of a user with payment history is refused by the append-only ledger on PostgreSQL (the cascade conflicts with the trigger), so retention vs erasure needs a decision; 133 dependency advisories pending the upgrade workstream | each belongs to another workstream | `SECURITY_BASELINE.md` lists each with location and evidence |
| G11 | Lint debt: 356 ESLint findings held by the ratchet, not fixed; `npm run lint` (with `--max-warnings 0`) still fails locally | a mass rewrite of working code was not justified | tighten the ratchet as files are touched (`ratchet.py --write`) |
| G12 | Local runs execute jobs serially, so their wall time is not the hosted wall time | one machine | the hosted run (G1) gives true per-job durations |

### Discoveries for later Production Readiness workstreams (recorded, not acted on)

* `dev/e2e/concurrent_startup_check.py` / `db_partition_check.py` pick "the highest
  `/usr/lib/postgresql/*/bin`", and `db_partition_check.py` hard-codes uid 1001. CI accommodates
  both (single PostgreSQL major; runner uid 1001), but the scripts would be sturdier taking a path.
* The services read `.env` from their working directory (pydantic `env_file`). CI refuses to run
  next to one; production configuration should not depend on the process's working directory.
* `dev/e2e/*.py` hard-code `<service>/.venv`; CI links those to the locked environments.
* InSAR's pipeline control API silently depended on a developer's `localhost:6379` (Celery result
  backend). CI now provides a private Redis for that job; `REDIS_URL` should be explicit wherever it
  is deployed.

## 9. Hosted execution and enforcement: NOT VERIFIED

Nothing here ran on GitHub, and no repository setting was changed (by instruction: no commit, no
push, no settings change). To verify after promotion:

1. Push the change on a branch and open a pull request against `main`. The **CI** workflow starts.
   Expect 11 PR jobs + **`PR / Required checks`**, all green. Download any `reports-pr-*` artifact
   to compare counts with §4.
2. From the Actions tab, dispatch **Release verification** and **Extended verification** on that
   branch. Expect `Release / Required checks` and `Extended / Required checks` green; the extended
   run must open no `ci-extended-failure` issue (that step only runs on the schedule).
3. Configure the rulesets (`ci/README.md`, "Administrator configuration"). Then prove enforcement:
   push a commit to the PR that breaks one test, and confirm **Merge** is blocked by
   `PR / Required checks`; revert it.
4. Record the hosted per-job durations against the targets of §7.

## 10. Final assessment

| Criterion | Required | Measured | Verdict |
|---|---|---|---|
| Core service coverage | Weespas, Commerce, InSAR in mandatory CI | all three (and Mobility) have PR-tier jobs; executed locally, 3 × green | **PASS** (local) · hosted NOT VERIFIED |
| Frontend coverage | every in-scope frontend: required tests + production build | Weespas frontend: tsc, lint ratchet, vitest 1583, deployment-shaped build + CSP check, browser suite. InSAR frontend: tsc + production build + browser assertions in `downstream.e2e.cjs`, but **no unit tests** (no framework, G5) | **FAIL** (InSAR frontend unit tests absent) |
| Test inventory | 100 % classified by tier | every suite and check in `TEST_INVENTORY.md`, including those not in CI, with the reason | **PASS** |
| Mandatory PR gate | 100 % of required checks pass before merge | 11 / 11 jobs + gate green in each of 3 consecutive local runs | **PASS** (local) · merge **enforcement NOT VERIFIED** (no ruleset configured) |
| Critical test execution | 100 % execute successfully | 4598 / 4598 executed and passed, ×3; release 4640 + 5 allowlisted | **PASS** |
| Infrastructure-dependent tests | zero silent skips | 0 skips in every PR run; any skip fails (guard proven: exit 1); 5 by-design browser skips allowlisted with reasons | **PASS** |
| Database verification | real PostgreSQL + PostGIS tests succeed | PostgreSQL 14.24 + PostGIS 3.2: weespas-postgres 38, Commerce PostgreSQL pass 952, browser stack, cross-service | **PASS** |
| Redis integration | mandatory Redis tests on real Redis | private `redis-server` for every Redis-dependent suite (auth Lua, Pub/Sub, denylist, GEO, Celery backend, rate limit) | **PASS** |
| Migration verification | 100 % of supported fresh-install + upgrade paths pass | Weespas: upgrade c6d44bd → fd5a483 → M2 → head (with data, M2 code running), downgrade / re-upgrade, boot-before-migrate, **fresh install** (create_all + stamp) and its parity. Commerce: fresh install, every-boot idempotency, upgrade from c6d44bd and from 5653671, `seq` backfill. All pass. (`alembic upgrade head` on an empty DB is **not** a supported path: G8) | **PASS** |
| Critical security regressions | 100 % pass | auth, device sessions, session authority, introspection, RBAC, route-authorization coverage, billing integrity, XSS, image privacy / CSP, denylist, cross-service revocation: all pass | **PASS** |
| Secret scanning | zero newly introduced verified secrets | 0 findings (history + working tree); 1 pre-existing false positive, verified and fingerprinted | **PASS** |
| Dependency security | zero newly introduced unresolved critical / high | 0 new; the new locks have 0 advisories; 133 pre-existing advisories recorded with dispositions (owner sign-off pending) | **PASS** (pre-existing exposure remains: `SECURITY_BASELINE.md`) |
| Repeatability | 3 consecutive successful runs of the mandatory suite | 3 / 3 consecutive on the final tree; 5 earlier failures each diagnosed and fixed or recorded | **PASS** (local) |
| PR pipeline duration | ≤ 30 min | local serial 27.5–30.0 min; parallel critical path ≈ 9.4 min | **NOT VERIFIED** (hosted) |
| Release pipeline duration | ≤ 45 min | local serial 34.6 min; critical path ≈ 11 min | **NOT VERIFIED** (hosted) |
| Hosted CI run | workflow executes on the provider | never triggered | **NOT VERIFIED** (§9) |
| Branch protection / release enforcement | required checks enforced | not configured | **NOT VERIFIED** (§9; `ci/README.md`) |

Merges and releases are **not** technically blocked yet. That requires the rulesets of
`ci/README.md` and a first green hosted run.

---

# Follow-up of 2026-11-06: database integrity, page resilience, maintenance script

Everything above is the original record and is unchanged. This section covers the follow-up task,
starting from commit **`af132e7`** ("ci: establish automated regression and release gates").
Measured on the same machine; nothing committed or pushed. Hosted CI and branch protection keep
their status: **NOT VERIFIED**.

## F1. Baseline (verified before any change)

| Item | Found |
|---|---|
| Checkout | `af132e7`, clean working tree; the primary repository's `main` also at `af132e7` |
| Alembic | 15 revisions, one head **`d7e8f9a0b1c2`** (M3). `4406314` has the identical 14 migrations (no diff), so it shares that head |
| Test floors | weespas 769 · weespas-postgres **38** · commerce 956 · commerce-postgres 952 · insar 234 · mobility 19 · weespas-frontend-unit **1583** · e2e-pr 47 · e2e-release 94 |
| Ratchets | ESLint 356 (incl. StaffPage `rules-of-hooks` ×1, StatsPage `rules-of-hooks` ×4 + `exhaustive-deps` ×1) · bandit 201 (incl. `relink_eunice.py` parse-error) · ruff 2 (`relink_eunice.py` invalid-syntax) |
| Schema at start-up | `main.py` runs `create_tables()` (`create_all`) only. **No Alembic at start-up**: an existing database changes only when an operator runs `alembic upgrade head` |
| DB roles | no runtime/migration role split is documented. The role in `DATABASE_URL` runs `create_all`, so it **owns** the tables (`ALEMBIC_DATABASE_URL` can name another role for migrations) |

## F2. Root causes

1. **Append-only guards missing on existing databases.** The guards come from two places: the
   original migrations (`e15260c80e9d`, `a1b2c3d4e5f6`), and since `af132e7` the models'
   `after_create` listeners. `after_create` fires only when `create_all` *creates* a table. Every
   database installed with the fresh-install procedure (create_all, then `alembic stamp head`)
   before `af132e7` therefore has bare `notification_audit` and `payment_ledger` tables and is
   stamped at the current head. `alembic upgrade head` had nothing to apply, and nothing repaired
   them. Demonstrated by building such a database from `git archive 4406314` with that release's
   own procedure: no guard triggers, and a full-table `UPDATE payment_ledger` succeeds.
2. **StaffPage / StatsPage hook order.** Data hooks ran after the guard's early `return
   <Navigate/>`. When access ended with the page mounted, React threw `Rendered fewer hooks than
   expected. This may be caused by an accidental early return statement.` (reproduced by the new
   tests; the error boundary caught it). StatsPage also declared its protected queries *before*
   the guard, so a signed-in user **without** the role who opened `/stats` sent `GET
   /agents/me/stats?scope=mine` and `GET /agents/me/properties?skip=0&limit=10` with their token
   on the way to the redirect.
3. **`relink_eunice.py`.** `from sqlalchemy import or` (syntax error). The script's only use was
   `or_(Agent.name.ilike(f"%{user.name}%"),)`, a one-arm `or_`, i.e. that `ILIKE` alone, on a column
   that **does not exist** (the model's is `agent_name`): a second, run-time defect behind the
   first. `.first()` without ordering would also have linked an arbitrary agent among several
   matches. The docstring's "phone OR name" was never implemented.
4. **Found during verification: sign-out ordering in `AuthContext.logout()`.** `logout()` cleared
   the query cache synchronously while the protected page was still mounted, and only scheduled
   the signed-out re-render. A react-query effect the page had already committed
   (`observer.setOptions`, captured stack: `commitPassiveMountEffects → setOptions →
   #executeFetch → Query.fetch`) then ran on the empty cache, built a new query, and fetched it
   **with the token being revoked, after `DELETE /me/sessions`**. Its response would also have been
   cached after sign-out. It first showed as a failure of the new StaffPage test in a full run
   (`GET /staff/users` after the revocation). Measured under 8-core load: 1 of 25 sign-outs, and 24
   of 40 in a deeper-traced run.

## F3. Changes, each with its test and result

| File | Defect | Regression test | Observed |
|---|---|---|---|
| `weespas/migrations/versions/e8f9a0b1c2d3_append_only_guards_on_existing_databases.py` (new; `down_revision = d7e8f9a0b1c2`) | 1 | `tests/postgres/test_append_only_lifecycle.py` (13) | 13/13. Without the migration, the 4 repair scenarios fail |
| `weespas/models/billing.py` (ledger SQL named `_LEDGER_APPEND_ONLY_SQL`; behaviour unchanged), `models/insar_link.py` (comment) | 1 (SQL synchronization) | `test_the_migration_carries_exactly_the_fresh_install_sql` | pass |
| `weespas/tests/postgres/test_migration_upgrade.py` | head moved | the two `"… (head)"` assertions now name `e8f9a0b1c2d3`. Same assertion, new head | pass |
| `weespas-frontend/src/pages/StaffPage.tsx`, `StatsPage.tsx` | 2 | `src/pages/StaffPage.test.tsx` (5), `StatsPage.test.tsx` (5) | 10/10. On the original pages and `AuthContext`: 7 fail, 3 pass |
| `weespas-frontend/src/context/AuthContext.tsx` (`logout()`: UI signed out first via `flushSync`, then revoke + `queryClient.clear()`) | 4 | the two "unmounts the page BEFORE the query cache is cleared" tests; the 18 existing `AuthContext` tests | pass; stress: 0 late requests in 40 sign-outs under load |
| `weespas/relink_eunice.py` | 3 | `tests/postgres/test_relink_eunice.py` (8) | 8/8; `py_compile` OK (the original raises `SyntaxError`) |
| `ci/baselines/*` | resolved findings only | the ratchets | ESLint 356→350, bandit 201→200, ruff 2→0; 0 new findings in each |
| `ci/baselines/test-floors.json` | raised to measured | the floor checks | weespas-postgres 38→**59**, weespas-frontend-unit 1583→**1593**; nothing lowered |

**Migration design.** For each table, in the migration's transaction: refuse with the reason if
the table is missing; `CREATE OR REPLACE` the guard function (restores an altered body); keep the
trigger if it is exactly right (`tgtype` 58 = statement-level BEFORE UPDATE OR DELETE OR
TRUNCATE, enabled `O`/`A`, calling that function), otherwise drop and recreate it. Because DDL is
transactional there is no visible unguarded moment and never a duplicate. The audit table also
gets the same best-effort REVOKE as `e15260c80e9d`. Rows are never read or rewritten. **Downgrade
deliberately retains the guards** and logs that it does: removing them would leave legal and
financial rows mutable, and the previous version never updates these tables. The SQL is inlined,
byte-identical to the models' (tested).

**Page design.** Each page's default export is now a guard that calls only `useAuth()` and
renders either `<Navigate/>` or `<…Dashboard key={user.id}/>`, which holds every hook. So the hook
order is constant, and a visitor without access never mounts a data hook. The API functions take
no `AbortSignal`, so in-flight fetches are not aborted at the network level. Instead, the
dashboard unmounts and the cache is cleared (cancelling the queries) before anything else, and a
late response has nothing to render into (tested with a held response).

**Script semantics.** Same match as the original expression (`agent_name ILIKE '%name%'`). It now
refuses a blank name, no match, or several matches, and asks for `--agent-id`. No phone matching
was added.

## F4. Privilege review (append-only guards)

Measured on the throwaway cluster (`test_a_role_that_does_not_own_the_tables_cannot_bypass_the_guard`,
`test_the_table_owner_can_disable_the_guard__documented_limit`):

* A role that does **not own** the tables, even one explicitly GRANTed UPDATE, DELETE and TRUNCATE,
  is refused by the trigger (SQLSTATE P0001) on all six operations. It cannot `ALTER TABLE …
  DISABLE TRIGGER`, `DROP TRIGGER` or `DROP FUNCTION` (42501, must be owner), and cannot `SET
  session_replication_role = replica` (42501, superuser only).
* The **owner can** disable the trigger, and so can any superuser. Today the application's role
  owns these tables, so the guards stop application SQL (bugs, injected statements) but **not** a
  compromised owner credential or a DBA. The repository's REVOKE is best-effort for the same reason.
* Not changed here (no role redesign): a runtime role that does not own the schema, with migrations
  under `ALEMBIC_DATABASE_URL`, would make the guard binding for the running application too.
  Recommended for the database / deployment workstream.

## F5. Database lifecycle evidence (`test_append_only_lifecycle.py`, real PostgreSQL 14.24)

| Scenario (how the "before" database was built) | Result |
|---|---|
| Fresh install, current code: `create_tables()` + `stamp head` | both guards canonical; 6/6 refused; INSERT works |
| **Pre-guard install stamped at the old head** (`git archive 4406314`, its own procedure): no guards, UPDATE succeeded | upgrade: "was missing or wrong — installed" ×2; rows unchanged; 6/6 refused |
| Already protected (`git archive af132e7` install) | upgrade: "present and correct" ×2; **trigger OIDs unchanged** (not even recreated); protection and rows identical; 6/6 |
| Partially protected (pre-guard install, ledger guard added by hand) | audit installed, ledger left untouched (same OID); 6/6 |
| Weakened / disabled / altered (audit trigger BEFORE UPDATE only; ledger trigger DISABLED and its function changed to `RETURN NULL`, proven mutable) | both repaired; 6/6 |
| Historical production path (`history_db`: c6d44bd → fd5a483 → M2 → `d7e8f9a0b1c2`, with data) | "present and correct" ×2; rows unchanged; 6/6 |
| Parity: fresh vs repaired pre-guard vs `af132e7` vs production path | identical `pg_get_triggerdef`, `tgtype`, `tgenabled`, `md5(prosrc)` and table ACLs |
| Downgrade to `d7e8f9a0b1c2` | guards retained (same OIDs), still 6/6 enforced; "RETAINED" logged; re-upgrade clean |
| A protected table missing | upgrade refused ("table(s) payment_ledger do not exist"); stays at `d7e8f9a0b1c2` |
| `alembic heads` | exactly `e8f9a0b1c2d3`, `down_revision = d7e8f9a0b1c2` |

"6/6" means UPDATE, DELETE and TRUNCATE on each table were rejected with SQLSTATE **P0001**, the
guard's own message, and the guard function named in the error context. A permission,
foreign-key or missing-table error would fail that check. The seeded rows are valid (a real user,
a paid intent, its ledger row, an audit record), and every pre-existing row was compared before
and after.

## F6. Focused repeatability (3 consecutive runs each, no retries)

| Set | Command | Run 1 | Run 2 | Run 3 |
|---|---|---|---|---|
| Database: lifecycle + script + fresh install + migration upgrade (fresh throwaway cluster per run) | `ci/test-backend.sh weespas-postgres tests/postgres/test_append_only_lifecycle.py tests/postgres/test_relink_eunice.py tests/postgres/test_fresh_install.py tests/postgres/test_migration_upgrade.py` | 27 passed, 0 skipped, 231 s | 27 / 0, 223 s | 27 / 0, 252 s |
| Pages + auth context (final code) | `npx vitest run src/pages/StaffPage.test.tsx src/pages/StatsPage.test.tsx src/context/AuthContext.test.tsx` | 28 passed, 9 s | 28, 9 s | 28, 10 s |

(The script's docstring wording was corrected after the database runs. It is a doc-only change,
covered by the final full run below.)

## F7. Full regression and every failure along the way

Two complete `ci/verify.sh pr` runs on the final tree. They are the **same snapshot**: `af132e7`
plus 22 changed or new paths, change-list hash `a6ae7e38aa6a`. Nothing ran alongside them.

| Job | Run A `pr-20261106T174953Z` | Run B `pr-20261106T183613Z` |
|---|---|---|
| static (sast + config + workflows) | success 17 s | success 11 s |
| secrets (history + tree) | success 5 s | success 5 s |
| dependencies (133 known, 0 new) | success 324 s | success 183 s |
| weespas (769) | success 417 s | success 362 s |
| weespas-postgres (**59**) | success 305 s | success 324 s |
| commerce (956 SQLite + 952 PostgreSQL/PostGIS) | success 550 s | success 832 s |
| insar (234) | success 99 s | success 156 s |
| mobility (19) | success 2 s | success 4 s |
| weespas-frontend (tsc, lint ratchet, **1593** vitest, build + CSP) | success 135 s | success 232 s |
| insar-frontend | success 24 s | success 33 s |
| browser-e2e (47) | **failure** 564 s: 46 passed, 1 failed | success 478 s: 47 passed first time |
| **gate** | **FAILED** | **PASSED** |
| tests | 4629: 4628 passed, 1 failed, 0 skipped | **4629: 4629 passed, 0 failed, 0 skipped** |
| serial wall time | 2442 s (40.7 min) | 2620 s (43.7 min) |

Run B in detail: ratchets ESLint 350/350, bandit 200/200, ruff 0/0 (0 new); gate parity ok;
every floor met exactly (weespas-postgres 59, weespas-frontend-unit 1593, the rest unchanged);
Playwright 47/47 first time, 0 skips; 0 of 39 issued one-time codes in the API log.

**Run A's one failure, diagnosed from its evidence, not retried away.** `downstream.e2e.cjs:275`
("InSAR presentation of measured zero vs. no data"), at its THIRD navigation of the InSAR SPA.
The measured-zero and no-data buildings had already passed in the same test. The trace shows the
page document loaded and then three `net::ERR_NETWORK_CHANGED` console errors: Chromium aborted
the SPA's module loads, React never started, and no request reached the InSAR API. The kernel log
shows WSL's connectivity checker failing at 21:27:59 EAT, 3 s from that navigation; its count
since boot rose from 2211 (the `af132e7` record) to 3555. This is the host-network signature
already recorded for `af132e7` (its run 4). Nothing changed in this task is on that path (the InSAR
SPA and API are untouched; the failure precedes the page's boot). Run B, on the identical
snapshot, passed that test and all others. **Classification: environmental (this machine's
networking), documented, not counted as a pass.**

Failures before the final run, none retried into a pass:

| Run | Failed | Cause (from the evidence) | Disposition |
|---|---|---|---|
| `ci/test-frontend.sh weespas-frontend` (1st) | 1 of 1591: new StaffPage test, "Target: Jane Kamau" not found | **my test**: Testing Library's default 1 s wait, under full-suite load (≈12 CPU-min in 3.4 min) | every async wait in the new tests given an explicit 10 s timeout, late-event windows lengthened 50 ms → 500 ms (stricter); green |
| `ci/verify.sh pr` → `pr-20261106T162734Z` | `weespas-frontend`: StaffPage test saw `GET /staff/users` after `DELETE /me/sessions` | **application defect #4** (F2) | fixed in `AuthContext.logout()`, with the ordering tests |
| (same run) | `browser-e2e`: 3 map tests (InSAR map ×2, Leaflet map ×1) | **invalid run, my own procedure**: while it ran I saturated all 8 cores for the stress diagnostics (≈17:26–17:35 UTC, inside the job's 17:20:45–17:43:01 window); the job took 1336 s against ~420 s | not attributed to the code. The final run below was executed with nothing else running |
| stress diagnostics (temporary test, deleted) | — | before the fix: late request in 1/25 and 24/40 sign-outs | after: 0/40 |

## F8. Acceptance matrix

| Area | Required | Measured | Verdict |
|---|---|---|---|
| Protected tables | 2 of 2 | `notification_audit`, `payment_ledger`: canonical guard after every scenario | **PASS** |
| Prohibited operations | 6/6 rejected for the intended reason | 6/6 (P0001 + guard message + guard function in context) in each of 7 scenario checks (fresh, pre-guard, already-protected, partial, damaged, production path, after downgrade); 6/6 for a non-owner role with explicit grants | **PASS** |
| Lifecycle scenarios | all install / upgrade paths | fresh; stamped-at-old-head pre-guard; production path; already-protected; partial; weakened/disabled/altered; downgrade; missing table | **PASS** |
| Already-protected DB | succeeds, no duplicate or damage | "present and correct" ×2, trigger OIDs unchanged, protection identical | **PASS** |
| Partial protection | repaired | missing audit guard installed, existing ledger guard untouched | **PASS** |
| Data preservation | 0 lost or modified rows | every pre-existing row of both tables equal before and after, in every scenario | **PASS** |
| Fresh/upgraded parity | 100 % | identical triggerdef, tgtype, tgenabled, `md5(prosrc)`, ACLs over 4 kinds of database; migration SQL byte-equal to the models' | **PASS** |
| Downgrade | cannot silently remove | retained (same OIDs), still enforced, logged "RETAINED" | **PASS** |
| React pages | 2 of 2 corrected | StaffPage, StatsPage: 0 `rules-of-hooks` findings | **PASS** |
| Auth transitions | 2 of 2 pass mounted-revocation tests | both: redirect, no hook-order error (boundary + console), 3× consecutive | **PASS** |
| Post-revocation API activity | 0 new protected requests | both pages: only the device's own `DELETE /me/sessions`; cache cleared only after unmount; stress 0/40 late requests (before the logout fix: 24/40) | **PASS** |
| Stale async results | 0 protected content after revocation | held responses resolved after sign-out: never rendered, never re-requested | **PASS** |
| Maintenance script | compiles + query validated | `py_compile` OK; lookup, refusals and operator invocation tested on disposable PostgreSQL; import opens no connection | **PASS** |
| New regression tests | 100 % pass | 21 backend + 10 frontend, all passing | **PASS** |
| Focused repeatability | 3 consecutive | DB set 27/27 ×3; page + auth set 28/28 ×3 | **PASS** |
| New unintended skips | 0 | 0 in every run; allowlist unchanged | **PASS** |
| Test floors | no reductions | raised 38→59, 1583→1593; none lowered | **PASS** |
| ESLint ratchet | 0 new | 350/350, 0 worse | **PASS** |
| Ruff critical-error ratchet | 0 new E9/F63/F7/F82 | 0/0 | **PASS** |
| Security regressions | 0 | all security suites green; secrets 0; 0 new advisories; vulnerability baseline untouched | **PASS** |
| Alembic history | one valid head, correctly linked | `e8f9a0b1c2d3`, `down_revision d7e8f9a0b1c2` (tested) | **PASS** |
| Complete PR verification | all required jobs pass | run B: 11/11, gate passed. Run A: 10/11, 1 environmental browser failure (diagnosed above) | **PASS** (run B), with run A's failure recorded |
| Hosted CI / branch protection | (unchanged status) | not executed / not configured | **NOT VERIFIED** |

## F9. Remaining gaps and recommended next actions

| # | Gap | Evidence | Next action |
|---|---|---|---|
| H1 | Existing databases are protected only **after an operator runs `alembic upgrade head`**. The application does not migrate or check the guards at start-up | `main.py` runs `create_tables()` only | Run `alembic upgrade head` on every existing Weespas database (check: `ci/README.md`). Consider a read-only start-up check that refuses to serve when a guard is missing (deployment workstream) |
| H2 | The guards do not bind the **table owner**, which today is the application role | `test_the_table_owner_can_disable_the_guard__documented_limit` | Separate a non-owning runtime role from the migration role (`ALEMBIC_DATABASE_URL`); database / deployment workstream |
| H3 | Fetches are not aborted at the network level on sign-out (the API functions take no `AbortSignal`). Their results are discarded instead (tested) | `src/api/*` signatures | Optional: thread react-query's `signal` through the API layer |
| H4 | Other protected pages may share the shape StaffPage/StatsPage had. `AdminPage` was out of scope (no recorded finding), but the `logout()` ordering fix protects every page | ESLint reports no `rules-of-hooks` elsewhere | Frontend workstream: guard/dashboard split as a convention |
| H5 | This machine's WSL networking intermittently aborts browser requests (`ERR_NETWORK_CHANGED`) | run A trace + kernel log; `af132e7` run 4 | Hosted runners are expected to be unaffected; verify on the first hosted run |
| H6 | Unchanged from `af132e7`: hosted CI, branch protection, 133 dependency advisories, user-deletion vs. ledger retention, monitoring, backup, external assessment | — | their own workstreams; status **NOT VERIFIED** / open, as before |

---

# Production Readiness Baseline (2026-11-07, from `fc2eeea`)

Recorded in full in [`docs/production-readiness/REPORT.md`](../docs/production-readiness/REPORT.md).
Changes to this CI: `ci/security.sh` scans `ops/` too (bandit + ruff); `ci/install-system-deps.sh`
requires `gnupg`; floors raised to the measured counts — weespas 769 → 787 (+18 monitoring tests),
weespas-postgres 59 → 450 (+384 privilege-separation incl. preflight, +7 backup / restore / PITR),
commerce 956 → 1018 and commerce-postgres 952 → 1014 (+62 privilege / drill tests each); nothing
lowered. Commerce pass 2 now runs as the restricted runtime role, and the browser stack runs under the
separated role model; prior record items H1 (no start-up guard check) and H2 (guards do not bind the
application's role) are closed by that work.

---

# Backup credential hardening (2026-11-07, from `c3493b4`)

1. **Commit tested:** `c3493b41cd156bcffaa8acb430f3d3cc9c7af5ae` ("feat: establish production readiness
   baseline") plus this change, uncommitted (18 changed / new paths; the PR-tier snapshot held 15 —
   the remaining 3 are documentation written after it started: the report, this record, RESULTS.md).
   Nothing committed or pushed.
2. **PostgreSQL:** 14.24 (Ubuntu 14.24-0ubuntu0.22.04.1), `pg_dump` / `pg_restore` 14.24, PostGIS 3.2.0,
   gnupg 2.2.27, Redis 6.0.16. The project declares and CI pins PostgreSQL 14 (`provision` requires
   ≥ 14); no other major is installed here — **other majors NOT VERIFIED** (command to repeat on one:
   `PE_PG_MAJOR=<n> ci/test-backend.sh weespas-postgres tests/postgres/test_backup_credential.py` on a host
   with that server; `MAINTAIN` / `pg_maintain` are checked only where they exist, PostgreSQL ≥ 17).
3. **Environment:** WSL2 Ubuntu 22.04.5, kernel 6.6.87.2, i7-8665U 4C/8T, Python 3.10.12.
4. **Databases:** `test_backup_credential.py` starts its OWN clusters so the actual role names are used —
   cluster A: `weespas` (provisioned, real schema via `db_migrate install`, seeded), `commerce`
   (provisioned, PostGIS), `other_tenant` (unprovisioned, PostgreSQL defaults), `postgres`; cluster B:
   restore target; cluster C: an installation of `c3493b4` (its own code from git) being upgraded. Both
   service databases carry `backup_sentinel` (3 rows), `sentinel_counter` (4242, called), `rls_sentinel`
   (2 rows, RLS enabled + forced, one row hidden by policy), a 1.5 MiB large object, and future objects
   created after provisioning. The Commerce suite repeats the future-object path on the real Commerce
   schema (`db_migrate apply`).
5. **Commands and results**

| Command | Tests | Passed | Failed | Skipped |
|---|---:|---:|---:|---:|
| `ci/test-backend.sh weespas-postgres tests/postgres/test_backup_credential.py` (×3 consecutive, final tree) | 18 | 18 ×3 | 0 | 0 |
| `ci/test-backend.sh weespas-postgres tests/postgres/test_backup_credential.py tests/postgres/test_privilege_separation.py tests/postgres/test_backup_restore.py` | 409 | 408 | **1** | 0 |
| — the failure: `test_granting_itself_privileges_has_no_effect[backup]` applied the RUNTIME self-check to the backup role, which now (by design) has BYPASSRLS; changed to the backup check; re-run 5 / 5 | | | | |
| commerce pass 2, `tests/test_privilege_separation_postgres.py` | 63 | 63 | 0 | 0 |
| commerce pass 2, its credential / matrix / future-object subset (×3 consecutive) | 56 | 56 ×3 | 0 | 0 |
| **`ci/verify.sh pr` → `pr-20261107T072813Z`, clean snapshot: gate PASSED, 11 / 11 jobs** | **5 182** | **5 182** | **0** | **0** |
| — per suite: weespas 787 · weespas-postgres **468** (floor 450 → 468) · commerce **1 019** (1 018 → 1 019) · commerce-postgres **1 015** (1 014 → 1 015) · insar 234 · mobility 19 · weespas-frontend-unit 1 593 · e2e-pr 47 (first time) | | | | |
| `ci/security.sh sast secrets` | — | bandit 200 / 200, ruff 0 / 0, gitleaks 0 | — | — |

   Failures during development (fixed, not retried away): 4 of the first 17 new tests — two test
   defects (a table-count bound; unqualified names fail as 42P01 "does not exist" without schema USAGE,
   so the cross-database probes are now schema-qualified and assert 42501), and the control test found
   that the new role's NOINHERIT keeps a mistakenly re-granted `pg_read_all_data` dormant until SET ROLE
   (the control now restores the old INHERIT too); then `has_table_privilege('public.x')` itself needs
   schema USAGE — probed by OID. The benchmark first found the two "identical" databases differed
   (`created_at` default `now()`), fixed by a deterministic timestamp. bandit: 5 new B608 (3 benchmark
   SQL with integer / fixed-name inputs, 2 in `privileges.py`: a constant-only column list restructured,
   and a false positive — message text "SELECT … from backups" — reworded).
6. **Cross-database isolation:** both directions, actual logins. Connect to the other service's database:
   refused ("permission denied for database"). With CONNECT granted by mistake: `SELECT` on its
   table, its RLS table, its sequence state, `nextval`, `lo_get` of its large object, and one more table —
   6 / 6 → 42501 per direction; schema USAGE / table SELECT / sequence SELECT / TEMP / CREATE privileges all
   false. `other_tenant` and `postgres` (default PUBLIC CONNECT): connection accepted, 4 / 4 reads 42501.
   Control: with the previous model's `pg_read_all_data` + INHERIT put back, the same reads returned 3 / 3
   Commerce rows and 3 / 3 `other_tenant` rows; `provision` removed it and the reads were denied again.
   **0 unauthorized rows returned in every isolation test.**
7. **Read-only:** as each backup login, 31 (Weespas) / 27 (Commerce) prohibited statements — INSERT,
   UPDATE, DELETE, TRUNCATE, nextval, setval, `lo_put`, `lo_open` for write, `lo_unlink`, `lo_from_bytea`,
   `lo_create`, LO ownership, DISABLE TRIGGER, guard drop / replace, table ownership, RLS disable, policy
   drop, DROP / CREATE TABLE, TEMP, CREATE SCHEMA / DATABASE / ROLE, ALTER ROLE, GRANT owner, SET ROLE
   owner, COPY TO file, TRUNCATE ledger — every one 42501; rows, sequence state and large object
   unchanged (md5) afterwards; a GRANT it attempted left no ACL entry.
8. **Backup / restore:** the supported `pg_backup` as each backup login: credential check passed, exit 0,
   archive listed by `pg_restore --list` with the sentinel / RLS / future table data, BLOBS, sequence SETs,
   policy and ROW SECURITY entries; manifest row counts include both RLS rows. Weespas: the full drill into
   cluster B (artifacts, provision, restore, audit 0 findings, row counts, LO SHA-256, sequences, app start
   in production mode) passed; Commerce: decrypt + provision + `pg_restore --single-transaction` + provision.
   Restored vs source, both: rows and values, sequence `last_value` / `is_called`, LO length + SHA-256,
   policies, RLS / FORCE flags, constraints, indexes, relation list — **100 % equal**; the app credential
   still sees 1 of 2 RLS rows on the copy; the restored backup role passes its self-check. Wrong
   credentials refused before any dump: superuser, `weespas_app`, an un-upgraded `weespas_backup`, a
   table it cannot read.
9. **RLS / large objects:** neither real schema uses either (catalog: 0 RLS tables, 0 policies, 0 large
   objects; code: no `lo_*` call, no OID column). Exercised with the fixtures: 2 / 2 forced-RLS rows and a
   1 572 864-byte large object backed up and restored exactly.
10. **Benchmark:** `dev/bench/backup_credential_bench.py`, 500 000 rows (162 MiB database), previous
    release vs this tree, interleaved: 7 pairs then 15 pairs. Restore median 98.9 % / 90.6 % of before
    (**MET**); `pg_dump` 98.6 % / 86.1 %; end-to-end backup tool 112.9 % / 90.7 % — **NOT VERIFIED** (the
    campaigns disagree; spread ±25 % ≫ the measured fixed ≤ 0.5 s credential-check overhead); integrity
    44 / 44 restores. Details: `dev/bench/RESULTS.md`, appendix "Backup credential hardening".
11. **Open / NOT VERIFIED:** PostgreSQL majors other than 14; backup-duration budget; pg_hba per-database
    restriction of the backup logins (hosting); large objects created at run time on PostgreSQL < 18
    become readable only at the next `apply_grants` (none are created; `pg_backup` refuses loudly);
    hosted CI (unchanged).

## 2026-12-03 — M6 implementation candidate (tree `7d9b91d` + uncommitted M6 changes)

Run one at a time on an idle developer machine (WSL2, 8 logical CPUs, 7.6 GB), Python 3.12.16, Node 22.23.2.
Details, first attempts and their causes: `docs/insar-city-digital-twin/14-m6-3d-twin-baseline.md` §5.

| Job | Executed | Result |
|---|---:|---|
| `ci/test-backend.sh twin` | 761 | 761 passed, 0 skipped; floor 761 |
| `ci/test-frontend.sh insar-frontend` | 99 | 99 passed; floor 99; `tsc -b` + production build pass |
| `ci/test-twin-e2e.sh` | 19 | 19 passed first time; gate and floor 19 pass |
| `ci/security.sh` | 24 steps | 23 passed, bandit ratchet failed (7 new B608 in `twin/tiles3d`); corrected; `ci/security.sh sast secrets` rerun: 5 / 5 pass |

Not run for M6: the Weespas, Commerce, InSAR-backend and mobility suites, the Weespas frontend, the cross-service
tier and `e2e-pr` (no file of theirs was changed).

## 2026-12-03 (later) — M6 continuation (tree `45b19ef` + uncommitted changes)

Run one at a time on an idle developer machine (WSL2, i7-8665U, 7.6 GB), Python 3.12.16, Node 22.23.2, after the
performance campaign. Details: `docs/insar-city-digital-twin/14-m6-3d-twin-baseline.md` §11.8.

| Job | Executed | Result |
|---|---:|---|
| `ci/test-backend.sh twin` | 782 | 782 passed, 0 skipped; floor 782 |
| `ci/test-frontend.sh insar-frontend` | 110 | 110 passed; floor 110; `tsc -b` + production build pass |
| `ci/test-twin-e2e.sh` | 21 | 21 passed first time; gate and floor 21 pass |
| `ci/security.sh` | 24 steps | all pass (10 locks scanned, 0 advisories; bandit: no file gained a finding) |

The rows of the earlier entry of this day (761 / 99 / 19) belong to the tree they name and are unchanged.
Not run: the Weespas, Commerce, InSAR-backend and mobility suites, the Weespas frontend, the cross-service tier and
`e2e-pr` (no file of theirs was changed).

## 2026-12-04 — M6 hardening (tree `33784ba` + uncommitted changes)

Run one at a time on the developer machine (WSL2, i7-8665U, 7.6 GB), Python 3.12.16, Node 22, after the performance
campaign; browser tests headless. Details: `docs/insar-city-digital-twin/14-m6-3d-twin-baseline.md` §12.7.

| Job | Executed | Result |
|---|---:|---|
| `ci/test-backend.sh twin` | 787 | 787 passed, 0 skipped; floor 782 → 787 |
| `ci/test-frontend.sh insar-frontend` | 130 | 130 passed; floor 110 → 130; `tsc -b` + production build pass |
| `ci/test-twin-e2e.sh` | 22 | 22 passed first time; gate passes; floor 21 → 22 |
| `ci/security.sh` | 24 steps | all pass (10 locks scanned, 0 advisories; bandit and ruff: no file gained a finding) |

The rows of the entries of 2026-12-03 (761 / 99 / 19 and 782 / 110 / 21) belong to the trees they name and are
unchanged. Not run: the Weespas, Commerce, InSAR-backend and mobility suites, the Weespas frontend, the cross-service
tier and `e2e-pr` (no file of theirs was changed).

## 2026-12-04 (later) — M6 vertical datum corrected (tree `4a6a926` + uncommitted changes)

Run one at a time on the developer machine (shared that day with another process — 14 §13); browser tests headless.
Details: `docs/insar-city-digital-twin/14-m6-3d-twin-baseline.md` §13.5.

| Job | Executed | Result |
|---|---:|---|
| `ci/test-backend.sh twin` | 801 | 801 passed, 0 skipped; floor 787 → 801 |
| `ci/test-frontend.sh insar-frontend` | 130 | 130 passed; floor 130; `tsc -b` + production build pass |
| `ci/test-twin-e2e.sh` | 22 | 22 passed first time; gate and floor 22 pass |
| `ci/security.sh` | 24 steps | all pass on the second run (0 advisories; bandit no pair worse; nosec audit with four new reviewed entries). The first run failed on six new low-severity bandit pairs, fixed in the code |

Not run: the Weespas, Commerce, InSAR-backend and mobility suites, the Weespas frontend, the cross-service tier and
`e2e-pr` (no file of theirs was changed — the Commerce work of this day is documentation only).

