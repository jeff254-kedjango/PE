# Test inventory

Every test suite and check in the repository, its purpose, dependencies, the command that runs
it, and its CI tier. Investigated at `4406314` plus this change. Counts are test functions in the
source; the executed counts (parametrization included) are in [`VERIFICATION.md`](VERIFICATION.md).

**Tiers:** PR = `ci.yml`, on every pull request and on pushes to `main` (required). Release =
`release.yml`. Extended = `extended.yml` (nightly). Every PR-tier suite also runs in the release
and extended tiers, and the extended tier runs each backend suite three times.

## Summary

| # | Area | Suite | Service | Runs on | Command | Tier |
|---|---|---|---|---|---|---|
| 1 | backend | `weespas/tests` (50 files, not `postgres/`; incl. `test_ops_monitoring.py`: probe → webhook alerting over real sockets, Celery heartbeat + backlog on real Redis, log redaction, request ids, `/metrics`, `/health/ready`) | Weespas | SQLite file + real Redis (auth Lua scripts, Pub/Sub) | `ci/test-backend.sh weespas` | PR |
| 2 | backend | `weespas/tests/postgres` (12 files with `test_property_document_events_guard.py`, 2026-12-02; incl. `test_privilege_separation.py` — the role model, the prohibited-operation matrix as every non-owner credential, production start-up / migration / preflight refusals, upgrade of a 4406314 database — `test_backup_restore.py` — encrypted backup as the backup role, restore drill into a second cluster, refusals, PITR — and `test_backup_credential.py` — the per-database backup credentials on a DEDICATED cluster with the real `weespas_backup` / `commerce_backup` roles: no membership / administration / ownership, cross-database isolation in both directions plus default-PUBLIC-CONNECT databases and a control with the old `pg_read_all_data` membership, write / LO / DDL denials, RLS + 1.5 MiB large object + future objects through `pg_backup` and a restore with 100 % comparison, refusal of wrong credentials, upgrade of a `c3493b4` installation applied twice) | Weespas | throwaway PostgreSQL 14 clusters + Redis + git history + gpg | `ci/test-backend.sh weespas-postgres` | PR |
| 3 | backend | `commerce/tests` (49 files), pass 1 | Commerce | SQLite + real Redis (denylist) + PostGIS for the PostGIS suites | `ci/test-backend.sh commerce` | PR |
| 4 | backend | `commerce/tests`, pass 2 (`COMMERCE_TEST_DB=postgres`) | Commerce | **PostgreSQL 14 + PostGIS 3**, production schema built by the migrator as `commerce_owner`; every test runs **as the runtime role `commerce_app`** (`@pytest.mark.db_owner`: the WeesStock dev seeder's tests only); `test_privilege_separation_postgres.py` (matrix, start-up, migration, upgrade from 5653671, backup + restore drill; the real schema's RLS / large-object evidence and future objects created by the migration path through `pg_backup` and the drill) | (same job) | PR |
| 5 | backend | `InSAR-Final-main/backend/tests` (23 files) | InSAR | seeded synthetic `demo.duckdb` + spatial ext., private Redis | `ci/test-backend.sh insar` | PR |
| 6 | backend | `mobility/tests` (4 files) | Mobility | real Redis (GEO + Pub/Sub) | `ci/test-backend.sh mobility` | PR |
| 6a | backend | `twin/tests` (29 files; CI floor **787** executed tests since 2026-12-04 (782 on 2026-12-03, 761 earlier that day), `ci/baselines/test-floors.json` — 571 when this row was written, 602 on 2026-12-02; the M6 files are in the follow-ups of 2026-12-03 and 2026-12-04 below), preceded in the same job by the M3 validator's tests (`dev/m3qa/tests`, 58) and the M3 input downloader's network-policy tests (`dev/scripts/tests/test_download_m3_inputs.py`, 67). The suite covers: provisioning + isolation (3 identical fresh provisionings, refusal of foreign / wrong / system / PostGIS-less targets, instance pin, edited migrations, stepwise upgrade), the prohibited-operation matrix for `twin_worker` / `twin_api`, guards binding the owner, PostGIS capability + GiST plans, CRS accuracy at 7 locations incl. western Nakuru (independent Vincenty reference), the InSAR publication boundary on generations built by the InSAR seeder (simulated + measured-shape contract fixture: source identity, lineage, refusal without fallback, history, field-observation contract), `pg_backup` + `pg_restore_drill` into a second cluster; **M5.1 identity** (`test_identity_evidence.py`, `test_identity_admission.py`, 62 tests on M4 runs built by the M4 pipeline from the artificial fixture): upgrade 5 → 7 with every baseline object and row kept, source-record key determinism, evidence import (accounting, three imports + replay without duplicates, interruption inside and between batches, refusal of changed manifests / tampered files / unknown datasets, equivalent executions, a second run), read-back of every row against the files, controlled admission (no policy → nothing admitted, idempotency, 25 concurrent attempts → one identity, rejected / unresolved / ambiguous candidates, cross-source merging disabled without validation, rollback and interrupted transactions), identifier non-reuse after physical deletion, lifecycle and append-only lineage, duplicate correction ≠ merge, orphan checks **M5.2 identity operations** (`test_identity_registry_ops.py`, `test_identity_matching.py`, `test_identity_adjudication.py`, `test_property_hierarchy.py`, `test_twin_api.py`, `test_identity_m5_2_migration.py`, on three SYNTHETIC M4 runs — one acquisition, the same acquisition with another matching parameter, a second release): registration (create / reconcile / hold, replay, concurrency, the issuance guard), the seven matching features and geometry handling, persistent version-bound proposals, the review-queue rate, all five adjudication outcomes, duplicate correction vs physical merge, split, conflicting and duplicate submissions, the reviewer credential, lifecycle, the property hierarchy and its restrictions, the twin API (authentication, roles, bounds, pagination, audit) and the end-to-end identity-resolution workflow, upgrade 8 → 9. **M5.2 WS1.b hardening** (`test_identity_ws1b_hardening.py`, `test_twin_api_hardening.py`, additions to `test_identity_m5_2_migration.py`; migration `0010`): version binding when a decision is applied (per outcome, and by the database trigger), requests the worker cannot execute, a worker that loses its connection mid-decision, two workers, decisions racing a retirement, all-or-nothing under an injected failure for every outcome, the scope of a physical merge, corrected duplicates, ended identities, identifier spelling, racing registrations of a whole run, conversion fidelity, hierarchy valid time / one building / final states, lineage shapes and order, server-assigned audit columns; the API: audited reads of restricted records by identifier, no existence oracle, the body limit before authentication, one error contract, typed cursors, forged tokens built by hand, credentials verified against the database, readiness caching, the index-supported point lookup; migrations failed at their last statement and killed mid-run, the recorded history, the 9 → 10 upgrade of a database holding WS1.a decisions. **M5.2 WS1.b acceptance closure**: idempotency of every keyed operation (replay, conflict, eight racing sessions), M4 conversion fidelity incl. provenance, confidence, pair evidence and reconciliation in a second run, the role matrix of every database role read from the catalogue (tables from `pg_class`, sequences from `pg_sequence`), termination of the exact backend inside migration 0010 (identified by the lock it waits for), the 9 → 10 catalogue difference line for line; `test_synthetic_pairs.py`: the synthetic labelled-pair generator is deterministic (pinned SHA-256), its labels follow from its invented world, its projections agree with PROJ. `dev/m5/identity_db_acceptance.py` runs the database acceptance set as independent sessions (one disposable cluster each). | Twin spatial core | throwaway PostgreSQL 14 + PostGIS 3 clusters + gpg + the insar virtualenv | `ci/test-backend.sh twin` | PR |
| 7 | frontend | Weespas frontend: `npm ci`, `tsc --noEmit`, ESLint ratchet, vitest (101 files), production build + image-CSP deployability check | Weespas + Commerce UI | Node 22 | `ci/test-frontend.sh weespas-frontend` | PR |
| 8 | frontend | InSAR frontend (the twin web client): `npm ci`, vitest (the M5.2 identity-review workbench against a mocked twin API: client, view state, queue, evidence, decision form, workbench states), `tsc -b` + production build | InSAR + twin UI | Node 22 | `ci/test-frontend.sh insar-frontend` | PR |
| 8a | browser | `twin/e2e/*.e2e.cjs` (M5.2): the identity-review workbench in Chromium — access, selection by `wsp_id` on the WebGL layer, evidence, decisions (all five outcomes: same / different / split / duplicate correction / physical merge / not a building), refusals, a role withdrawn and a session ended mid-session; responsiveness recorded | twin API + worker + twin UI | throwaway stack: PostgreSQL + PostGIS (initdb), production role model and migrations, a SYNTHETIC imported M4 run, the twin API as `twin_api` / `twin_reviewer`, the adjudication worker as `twin_worker`, a TEST authority standing in for Weespas | `ci/test-twin-e2e.sh` | PR |
| 9 | browser | `weespas-frontend/e2e/*.e2e.cjs` (6 specs), desktop project | all three + both SPAs | full throwaway stack (below) under the **production role model**: provisioned roles, schema by the migrators, API as `weespas_app`, authority pool as `weespas_authority`, Commerce as `commerce_app`, verify-only start-up | `ci/test-e2e.sh pr` | PR |
| 10 | browser | the same 6 specs, desktop + mobile projects | | | `ci/test-e2e.sh release` | Release |
| 11 | cross-service | `dev/e2e/downstream_revocation_e2e.py`, `concurrent_startup_check.py` (1 trial) | all three | real processes, PostgreSQL ×2 (+PostGIS), Redis | `ci/test-cross-service.sh release` | Release |
| 11a | cross-service | `dev/e2e/ws2_identity_e2e.py` (M5.2 WS2, 92 checks — the script counts them; a run with any other number is not this suite): Weespas listings and Commerce shops exported, linked by the twin worker (`link-references`) and applied; Weespas service lookup by `wsp_id` / listing / shop over the real Commerce API (several shops in one building, unresolved / ambiguous / unknown references return no shops, another agent's listing indistinguishable from an unknown one, Commerce down → partial and empty, twin API down → unchanged answers); the twin API against the REAL Weespas session authority (shop resolution, listing references for reviewers only, dwelling not disclosed, missing / malformed / foreign-key / expired / wrong-scope / wrong-audience / wrong-issuer tokens, reviewer route, a signed-out session refused, read-only); **owner-controlled visibility of a listing document** (privacy policy §2.3): nothing stored without a confirmed choice, the consequences returned before confirmation, public / interested-users-only / private enforced on the list and the download for an anonymous visitor, a user, an interested user (saved the listing), another agent, staff and the owner, the uniform refusal, changes taking effect at once, the public file mount not serving the store | Weespas, Commerce, twin API + worker | real processes; one PostgreSQL + PostGIS cluster (twin provisioned and migrated as production; Weespas and Commerce on its superuser), Redis, a key pair generated for the run; SYNTHETIC buildings | `ci/test-cross-service.sh release` | Release |
| 12 | cross-service | the above + `--with-m2`, 3 startup trials, `db_partition_check.py` (tc netem in a user+net namespace) | Weespas, Commerce | + git history, `unshare`, `tc` | `ci/test-cross-service.sh extended` | Extended |
| 13 | repeatability | rows 1–6a, three consecutive runs each, no retries | all | as above | `ci/repeat.sh 3 <suite>` | Extended |
| 14 | security | gitleaks: full history + working tree (default rules + the content-bound allowlists of `.gitleaks.toml`; the working-tree copy is verified complete before it is scanned) | repo | — | `ci/security.sh secrets` | PR |
| 15 | security | gate self-test (`ci/tests`), then OSV-Scanner over every lock with `--all-packages` and the baseline gate (lock scope, legacy entries, severity changes; refuses an empty or incomplete scan) | all | network (OSV) | `ci/security.sh deps` | PR |
| 16 | static | gate self-test (`ci/tests`); bandit + ruff ratchets (`sast-bandit`, `sast-ruff`); the `# nosec` comment grammar held to the installed bandit and re-proven with it (`sast-nosec-grammar`, `ci/tests/test_nosec_bandit_integration.py`); bandit again with `--ignore-nosec` and the suppression audit (`sast-nosec-audit`, `ci/security/nosec-inventory.json`); config checks; actionlint + gate parity; `bash -n` / shellcheck | all | — | `ci/security.sh sast config workflows` | PR |
| 16a | static | `ci/tests` (4 files, 33 tests, `unittest`): the dependency gate, the suppression gate, the bandit ratchet's input check, the development key-path helper and launchers, the CI key helper — each on disposable fixtures | CI scripts, `dev/*.sh` | — | `python3 -m unittest discover -s ci/tests` (run by rows 15 and 16) | PR |
| 17 | locks | each Python env installed from its lock, then lock-checked; `npm ci` | all | — | every job | PR |

## How each infrastructure-dependent test is kept from skipping silently

| Precondition (as found) | Behaviour before | In CI |
|---|---|---|
| Weespas auth tests need Redis (`conftest.auth_redis_url`) | skip, or fail with `WEESPAS_REQUIRE_AUTH_TESTS=1` | flag set; private `redis-server` |
| Weespas `tests/postgres` need `initdb` | skip, or fail with `WEESPAS_REQUIRE_PG_TESTS=1` | flag set; PostgreSQL 14 on PATH |
| Weespas migration tests need git history | `pytest.skip("git history not available")` | full-history checkout; the runner fails early without it; guard refuses the skip |
| Weespas `test_event_bus.py` probes `settings.redis_url` at import | **silent skip** (and a ~2 min hang on an address that drops packets) | `REDIS_URL` → a private Redis; probe now times out in 2 s; guard refuses the skip |
| Commerce `test_proximity_postgis.py` needs `COMMERCE_TEST_PG_URL` | **silent skip** | throwaway PostGIS database provided |
| Commerce money paths need a Redis denylist | 503 → test failure (not a skip) | private Redis provided |
| Commerce `test_categories.py` parity needs the frontend checked out | skip | the monorepo checkout always has it; guard refuses the skip |
| InSAR classification / uncertainty suites need `data/demo.duckdb` | skip | seeded with the deterministic synthetic seed first |
| Twin suite needs `initdb` + PostGIS and the insar virtualenv | skip, or fail with `TWIN_REQUIRE_PG_TESTS=1` | flag set; PostgreSQL 14 + PostGIS on PATH (`pe_pg_setup`), insar venv built first |
| InSAR synthetic-only invariants skip for AOIs with provenance `insar` | skip | tracked `provenance.json` marks all AOIs `partial`, so they run; a change to `insar` would be refused until justified |
| InSAR `test_session_revocation` / `test_ratelimit_redis` need `redis-server` | skip | installed; guard refuses the skip |
| Mobility: every test needs Redis (autouse fixture) | **silent skip of all 19** (proven: exit 0) | private Redis; guard refuses the skip (proven: exit 1) |
| Playwright runner: no `initdb` → SQLite | **silent fallback** | `E2E_REQUIRE_POSTGRES=1` (new): exit 2 instead |
| Playwright downstream specs need `E2E_DOWNSTREAM=1` | skip | always set; the Playwright gate refuses the skip |
| Playwright accessibility scan needs `@axe-core/playwright` | skip | locked in `ci/e2e-tools`; gate refuses the skip |
| Two Playwright journeys defined for one viewport (`isMobile`) | skip on the mobile project | **allowlisted** in `ci/skip-allowlist.txt` with the reason (the only two entries) |

## Not run by CI, and why

| Item | What it is | Why not in CI | What it would take |
|---|---|---|---|
| `commerce/e2e/*.js` (25 scripts: `run_all.js`, `commerce.e2e.js`, `*.fe.e2e.js`, `*.visual.js`, `trending.perf.js`) | Playwright scripts against the **persistent, seeded dev stack** on fixed ports (8000/8003/5173), with the dev login | they need the developer's seeded catalogue and live services; `run_all.js` *skips* any script whose services are down. Their API-level money assertions are covered by Commerce pass 2 on PostGIS, and the browser commerce journeys by `downstream.e2e.cjs` | a seeding fixture + throwaway-stack launcher like `run-auth-e2e.sh`; visual / perf scripts belong to a separate visual-regression / performance workstream |
| `commerce/e2e/expiry_sweep_live.py`, `cleanup_run.py` | DB-direct maintenance probes on the dev database | operate on a live dev database | out of scope |
| `mobility/e2e/dispatch.e2e.js` | dispatch flow against a running mobility server | no launcher; mobility is the earliest-stage service. Its unit + Redis suite runs in the PR tier | a throwaway launcher |
| `InSAR-Final-main/frontend/scripts/drive*.mjs`, `probe.mjs`, `inspect-layout.mjs`, `shot_phaseA.mjs` | manual Playwright probes and screenshots of the InSAR SPA | exploratory, no assertions | the InSAR SPA's contracts are asserted by `downstream.e2e.cjs` (no-data vs measured 0.0, HIGH tier preserved, session-ended redirect) |
| `dev/bench/*` | capacity / latency benchmarks (`RESULTS.md`) | performance benchmarking is out of scope for this workstream | — |
| `weespas/e2e/seed_*.py`, `dev/e2e/insar_nodata_fixture.py` | fixtures used **by** the browser suites | not tests; exercised through rows 9–10 | — |
| `weespas/redis_test.py` | a manual `PING localhost:6379` | not a test (not collected: `testpaths = tests`) | — |
| `dev/e2e/alert_drill.py` | timed alert drill: kills the real API / its Redis, measures failure → webhook FIRING and recovery → RESOLVED with the probe's production settings (30 s interval, 2 failures) | ≈ 10 min per 3 trials of waiting by design; its logic is covered in the PR tier by `test_ops_monitoring.py` (same probe code, compressed clock) | run before a release that touches monitoring; results in `docs/production-readiness/REPORT.md` |
| `dev/bench/backup_credential_bench.py` | paired before (`c3493b4`) / after backup + restore benchmark of the backup credential change | benchmark | results in `dev/bench/RESULTS.md` and `docs/production-readiness/REPORT.md` |
| `dev/bench/observability_overhead.py` | A/B cost of the request-correlation / metrics middleware | benchmark | results in `docs/production-readiness/REPORT.md` §F |
| cross-service stacks (rows 11–12) under the separated role model | they still run Weespas / Commerce on one superuser role (`create` start-up) | not converted in this milestone; the browser stack (row 9) and pass 2 (row 4) carry the role-model evidence | convert `dev/e2e/downstream_revocation_e2e.py` the way `run-auth-e2e.sh` was |

## Frontend unit tests (vitest, `weespas-frontend`)

101 files: `api` 8 · `components/trade` 18 · `components/trade/seller` 16 · `utils` 9 ·
`components/layout` 7 · `pages` 9 · `hooks` 6 · `components/map` 5 · `components/property` 5 ·
`components/ui` 3 · `context` 2 · `components` 2 · `components/auth` 2 · `components/staff` 2 ·
`components/{admin,analytics,billing,profile,shorts}` 1 each · `styles` 1 · `scripts` 1 (`image-csp.test.mjs`).
jsdom; no network. **The InSAR frontend has no unit-test framework**: its checks are type
checking and the production build, and its behaviour is asserted in the browser by
`downstream.e2e.cjs`. A unit framework there is a recommended follow-up (see `VERIFICATION.md`).

## Browser suites (`weespas-frontend/e2e`, Playwright 1.64.1 + axe 4.14.0, Chromium)

Stack per run (`run-auth-e2e.sh`, every port free and private): Redis, PostgreSQL 14 + PostGIS
(initdb), Weespas API with 2 workers, Commerce API, the InSAR read API on a no-data fixture copy of
the demo DB, the InSAR SPA, the Weespas SPA as a production build. SMS goes to the test outbox,
there is no payment provider, and public hosts are answered locally. Afterwards the API log is
scanned for any issued code.

| Spec | Covers |
|---|---|
| `auth.e2e.cjs` | two-step sign-up, phone code + password sign-in, unverified / deactivated accounts, keyboard-only journey, layout + named controls, axe accessibility scan |
| `account-security.e2e.cjs` | phone change (step-up + code), password change, "sign out other devices", a session revoked elsewhere; the revoked token is never re-sent |
| `device-sessions.e2e.cjs` | three devices; per-device sign-out enforced by Weespas **and** Commerce **and** InSAR; sign-out with Redis paused; "outcome unknown" not shown as done |
| `downstream.e2e.cjs` | Commerce and InSAR from a signed-in browser: token renewal, no loops, revoked Weespas session → one redirect; InSAR no-data vs measured 0.0, HIGH preserved, CSV |
| `map-popup-xss.e2e.cjs` | stored-XSS payloads in map popups; popup image privacy |
| `image-privacy.e2e.cjs` | no unapproved image host contacted; the `img-src` CSP delivered and enforced; redirect-to-untrusted blocked |
| `team-governance.e2e.cjs` | staff and roles (M8 / WP-C8) on the real Commerce API: invite / accept / remove through the screens, Staff / Manager / another Owner refused (403, the uniform 404), forged roles ignored, a removed member's open page becomes the refusal; navbar clearance and no sideways scroll |
| `shop-operations.e2e.cjs` | core shop operations, seller side (M9 / WP-C9) on the real Commerce API: two branches with their own hours and settings; draft (invisible to a visitor and another customer on the shop page, storefront, feed, search) → published → withdrawn; ledger row with reason and person; transfer with two linked ledger rows, refused across businesses; suppliers; Staff refused every M9 operation (screens offer none, API 403), Manager within scope only, another business's Owner the uniform 404, signed-out the sign-in gate |
| `basket-orders.e2e.cjs` | core shop operations, customer side (M9 / WP-C9): basket of four lines incl. three variants priced by the server; overselling refused; checkout → exactly ONE order (idempotent replay); fulfilment accepted → prepared → ready → collected and dispatched → delivered through the offered moves, an invalid jump refused; cancellation with reason and person; the customer sees the states, "The shop" and no claim of payment; a visitor's browser receives no stock quantity, supplier or sales field |

**Payments in the browser:** no spec drives a checkout. The repository's Daraja "mock" is the
monkeypatched `mpesa_client.stk_query` in `weespas/tests/test_billing_service.py`, which proves the
billing state machine (forged callbacks, duplicate settles, Daraja unreachable). There is no
HTTP-level Daraja mock to reuse for a browser payment journey; that is recorded as a gap. In every
CI environment billing is disabled (no credentials) and the Daraja host is `127.0.0.1:9`.

## Backend suites, per file

Every file runs in the PR tier (and therefore in release and extended), with no skips. Commerce
runs twice: SQLite and PostgreSQL + PostGIS. Its PostgreSQL pass deselects exactly 3 tests whose
subject is SQLite itself or a SQLite-only harness, and each of those runs in the SQLite pass
(`ci/test-backend.sh`, with the reasons).

### weespas (49 files, 526 test functions before parametrization — as recorded 2026-11-06 — plus the 10 files and 189 functions added 2026-12-02 at the end of the table)

| file | tests | purpose | dependencies |
|---|---:|---|---|
| `test_admin_bootstrap.py` | 19 | Administrator privileges | Redis (private, real Lua scripts) |
| `test_admission.py` | 4 | Admission control (middleware/admission.py) | SQLite file, in-process |
| `test_analytics_session_middleware.py` | 5 | The analytics session middleware (middleware/session.py) writes at most once a minute per visitor | SQLite file, in-process |
| `test_auth_flows.py` | 54 | Authentication, sign-up and account-lifecycle journeys through the real HTTP API | Redis (private, real Lua scripts) |
| `test_auth_security.py` | 6 | Auth primitives | SQLite file, in-process |
| `test_authority_coverage.py` | 1 | Every Weespas route is either authorized by the session authority or explicitly public — checked on the REAL route table | SQLite file, in-process |
| `test_avatar_downscale.py` | 8 | Avatar downscale-on-transcode — services/image_processing.py | SQLite file, in-process |
| `test_billing_router_hardening.py` | 8 | Router-level tests for the billing security-hardening pass | SQLite file, in-process |
| `test_billing_service.py` | 22 | Billing state machine | SQLite file, in-process |
| `test_billing_tasks.py` | 3 | The reconciliation sweep task | SQLite file, in-process |
| `test_celery_publish_bounds.py` | 2 | A broker outage must not stall the request that publishes a task | SQLite file, in-process |
| `test_celery_task_registry.py` | 5 | Contract tests for the Celery task REGISTRY — names, routing, and module identity | SQLite file, in-process |
| `test_commerce_token.py` | 6 | Commerce session-token bridge | SQLite file, in-process |
| `test_config_parsing.py` | 9 | Config CSV-parsing properties for the security-hardening pass | SQLite file, in-process |
| `test_confirmed_listings.py` | 5 | POST /insar/listings/confirmed — batch "is this listing ground-confirmed?" badge feed | SQLite file, in-process |
| `test_contact_post.py` | 8 | §8.1b — POST /insar/contact | SQLite file, in-process |
| `test_contact_service.py` | 6 | §8.1b pair-radiate — contact_service.viewer_building_ids_in_aoi (Chunk 1) | SQLite file, in-process |
| `test_contact_stream.py` | 4 | §8.1b — GET /insar/contact/stream | SQLite file, in-process |
| `test_deletion_requests.py` | 3 | Staff deletion requests can never delete an admin | SQLite file, in-process |
| `test_device_sessions.py` | 31 | Per-device sign-out is real (services/session_service.py, routers/me.py), and enforced by the session authority for all  | SQLite file, in-process |
| `test_entitlement_service.py` | 19 | Entitlement primitive tests (PE/billing_architecture.md §2, step 1) | SQLite file, in-process |
| `test_event_bus.py` | 5 | Chunk 0 — generic SSE + Redis Pub/Sub rail (services/event_bus.py) | Redis Pub/Sub (`REDIS_URL`) |
| `test_featured_trust.py` | 13 | Trust-weighted featured listings (the free 'advertisement' surface) | SQLite file, in-process |
| `test_flag_reviews.py` | 9 | Flag-review queue — service + router, the staff/admin side of "flag a building" | SQLite file, in-process |
| `test_geo_fuzz.py` | 7 | Coordinate fuzzing tests (PE/billing_architecture.md §5, step 2) | SQLite file, in-process |
| `test_health.py` | 3 | Smoke tests | SQLite file, in-process |
| `test_insar_bridge.py` | 23 | InSAR↔Weespas bridge | SQLite file, in-process |
| `test_insar_listing_risk.py` | 5 | GET /insar/listing/{id}/risk — the honest 3-state coverage badge (work_flow.md §9.3 B) | SQLite file, in-process |
| `test_insar_verify.py` | 5 | Background InSAR footprint-verification of a listing (services.insar_verify_tasks) | SQLite file, in-process |
| `test_internal_auth.py` | 12 | POST /internal/auth/introspect — the session authority commerce and InSAR ask on every protected request (routers/intern | SQLite file, in-process |
| `test_media_policy.py` | 19 | Media URLs a client may store through the Weespas API — today, the profile avatar | Redis (private, real Lua scripts) |
| `test_metering_service.py` | 4 | Metering service — event recording + the action vocabulary guard | SQLite file, in-process |
| `test_notifications.py` | 6 | In-app notification inbox — service + router, with the cardinal SECURITY guard | SQLite file, in-process |
| `test_otp_service.py` | 46 | One-time-code service | Redis (private, real Lua scripts) |
| `test_policy_engine.py` | 11 | Company-detection policy engine — scoring + the free/metered gate | SQLite file, in-process |
| `test_policy_tasks.py` | 3 | The company-detection beat job | SQLite file, in-process |
| `test_rbac.py` | 8 | Role-based access control logic | SQLite file, in-process |
| `test_resolver_disambiguation.py` | 19 | Attribute-aware resolver — the "bad pin" disambiguation, veto, land, provisional tier | SQLite file, in-process |
| `test_reveal_endpoint.py` | 8 | Reveal endpoint tests (PE/billing_architecture.md §6, step 3) | SQLite file, in-process |
| `test_revocation_log.py` | 9 | The revocation log, authority health, the operator tool, and the retirement of the pre-M3 Redis enforcement store (servi | SQLite file, in-process |
| `test_risk_summary.py` | 4 | Admin risk-oversight aggregate (analytics_service.aggregate_risk_summary + the staff-gated /analytics/risk/summary endpo | SQLite file, in-process |
| `test_session_revocation.py` | 18 | A phone change (and a password change, and "sign out other devices") must leave no earlier credential usable | SQLite file, in-process |
| `test_shops_on_map.py` | 11 | GET /insar/shops/near — the shops-on-the-InSAR-map aggregator (§8.1a) | SQLite file, in-process |
| `test_structural_flag_export.py` | 14 | The Weespas → InSAR structural-flag export (sync seam) | SQLite file, in-process |
| `test_structural_flags.py` | 13 | P4a integration | SQLite file, in-process |
| `test_token_signing.py` | 3 | RS256 minting of commerce and InSAR session tokens (services/auth_service._sign_rs256) | SQLite file, in-process |
| `test_trade_media_upload.py` | 5 | Generic commerce-listing media upload — POST /api/v1/media/trade | SQLite file, in-process |
| `test_uploads_static_mime.py` | 4 | Static /uploads Content-Type correctness | SQLite file, in-process |
| `test_users_lookup_bridge.py` | 11 | Commerce → weespas user-summary bridge (§8 Chunk C+) | SQLite file, in-process |
| `test_building_references_export.py` | 13 | M5.2 WS2: export of listing references for the twin (active → link with the exact point, withdrawn → unlink; 0600; refused inside the repository) | SQLite memory, in-process |
| `test_building_references_apply.py` | 21 | M5.2 WS2: applying the twin's result (every outcome, idempotent, tampered / foreign / dry-run refused); model ↔ migration parity; the Alembic chain | SQLite memory, in-process |
| `test_building_identity_privacy.py` | 13 | M5.2 WS2: a listing's `wsp_id` is the owner's only (no admin bypass); absent from every public listing response | SQLite memory, in-process |
| `test_shops_by_building.py` | 23 | M5.2 WS2: service lookup by `wsp_id` / listing / shop — no fallback, no oracle, Commerce failure → partial | SQLite memory, Commerce client monkeypatched |
| `test_shops_near_identity.py` | 8 | M5.2 WS2: shops-on-map identity guard; the route returns no `wsp_id` | SQLite memory, Commerce client monkeypatched |
| `test_property_documents_upload.py` | 19 | Owner-uploaded documents (privacy §2.3): the confirmation contract, the consequence texts, type / size limits, who may upload | SQLite memory, files under `tmp_path` |
| `test_property_documents_access.py` | 31 | Visibility × caller × listing state on the list and the download (public / interested users only / private); uniform refusal; the static mount cannot serve the store; the interested-user rule (saved the listing OR an active unlock of that listing) with the unlock read from the real entitlement store — it ends with the window and fails closed (2026-12-02) | SQLite memory, files under `tmp_path`; one test on the suite's private Redis |
| `test_property_documents_availability.py` | 28 | The four-of-six-months availability calculation from the event history (the owner's examples; withdrawn listings; fragmented periods) | SQLite memory, fixed clock |
| `test_property_documents_sweep.py` | 29 | `documents.retention_sweep`: deletion exactly at six months for a never-available floor plan and in no other case; reminders once each; no choice changed | SQLite memory, fixed clock |
| `test_property_documents_migration.py` | 5 | Alembic `a0b1c2d3e4f5`: its place in the chain (the head is `b0c1d2e3f4a5`, the guard on the history), model ↔ migration parity, `MANAGED_TABLES` | SQLite memory |
| `test_token_signing.py` | 6 | RS256 minting (key parsed once, rotation); since 2026-12-02 also: an HS256 token keyed with the RS256 public key — PEM, DER (GHSA-3qf3-8w2g-rqmx), PKCS#1, OpenSSH — never verifies, in Weespas' verifier and in the JWT library; `python-jose` / `ecdsa` / `rsa` / `pyasn1` are not installed | in-process |

### weespas-postgres (8 files, 56 test functions before parametrization)

| file | tests | purpose | dependencies |
|---|---:|---|---|
| `test_authority_concurrency.py` | 12 | The session authority's consistency guarantee on REAL PostgreSQL | PostgreSQL 14 (throwaway clusters), Redis |
| `test_authority_engine.py` | 5 | The zero-window guarantee on the REAL authority engine (core/database.make_authority_engine), on real PostgreSQL | PostgreSQL 14 (throwaway clusters) |
| `test_authority_failures.py` | 5 | The session authority under failure, on REAL PostgreSQL | PostgreSQL 14 (throwaway clusters) |
| `test_append_only_lifecycle.py` | 13 | The append-only guards on `notification_audit` and `payment_ledger` across the lifecycle (2026-11-06 follow-up): fresh install; a pre-guard install stamped at the old head (built from `4406314`); an `af132e7` install (already protected: left untouched); partial, weakened, disabled and altered guards repaired; production's upgrade path; identical protection everywhere; downgrade retains; a missing table refused; a non-owner role cannot bypass; the owner limit | PostgreSQL 14 (throwaway clusters), git history |
| `test_property_document_events_guard.py` | 13 (17 with parametrization) | **The document availability history is append-only in the database** (2026-12-02; Alembic `b0c1d2e3f4a5`, `ops/db/privileges.py`). In a database provisioned and installed under the real role model, with the API routes running on the API credential: model SQL == migration SQL; guard, owner and grants after install; upload / change of sharing / withdrawal / reactivation / owner delete write the history over HTTP and the owner reads it; availability from the stored history is the same through every reading role; **as each of the API, worker, authority and backup credentials: 47 statements refused** (UPDATE / DELETE / TRUNCATE of the history, deleting the document row or the listing from under it, disabling / dropping / replacing the guard, ownership, replica mode, role assumption) with the history byte-identical afterwards; the owner role is bound too and only the actor reference can be cleared (the real `ON DELETE SET NULL`); the retention job as the worker role; an installation at `a0b1c2d3e4f5` without the guard is detected, refused by production start-up, upgraded with every row unchanged, repaired when weakened, and keeps the guard on downgrade. One pinned `KNOWN_GAP` (account deletion refused by the payment-ledger guard) | PostgreSQL 14 (throwaway clusters), files under `tmp_path` |
| `test_fresh_install.py` | 2 | A FRESH install on real PostgreSQL, and its parity with a database upgraded the way production's was | PostgreSQL 14 (throwaway clusters), Redis, git history |
| `test_migration_upgrade.py` | 4 | The real Alembic upgrade path on PostgreSQL, from data that already exists — and the M2 → M3 rollout with the PREVIOUS v | PostgreSQL 14 (throwaway clusters), Redis, git history |
| `test_request_pool_bounds.py` | 9 | Weespas' OWN routes fail closed in bounded time, on REAL PostgreSQL | PostgreSQL 14 (throwaway clusters) |
| `test_relink_eunice.py` | 6 (8 with parametrization) | `weespas/relink_eunice.py` (2026-11-06 follow-up): compiles; import opens no connection; the agent lookup on real PostgreSQL (ILIKE on `agents.agent_name`), refusing blank / no / several matches; the script run as an operator runs it, against a disposable database, and idempotent; nothing changed when it refuses | PostgreSQL 14 (throwaway clusters) |

### commerce (49 files, 710 test functions before parametrization — as recorded 2026-11-06 — plus `test_building_identity.py`, 2026-12-02)

| file | tests | purpose | dependencies |
|---|---:|---|---|
| `test_admission.py` | 4 | Admission control (core/admission.py) | SQLite (in-memory) |
| `test_auth.py` | 5 | Auth verification | SQLite (in-memory) |
| `test_authority_coverage.py` | 1 | Every commerce route reaches the weespas session authority — checked on the REAL route table | SQLite (in-memory), real HTTP authority (in-process) |
| `test_bargain_machine.py` | 8 | Bargain state machine — offer/counter/accept turn-taking, round cap, bounds, CAS races | SQLite (in-memory) |
| `test_boost.py` | 40 | §8.3 Boost — reach economy | SQLite (in-memory) |
| `test_boost_cap.py` | 17 | Unit tests for the per-shop sponsored-cap OVERRIDE service (§8.3 item 1) | SQLite (in-memory) |
| `test_catalog_write.py` | 72 | Seller write path — ownership, scope-gating, stock-adjust validation, storefront view | SQLite (in-memory) |
| `test_categories.py` | 3 | Shop-category taxonomy | SQLite (in-memory) |
| `test_credit_score.py` | 30 | WeesStock credit-profile scoring (§WeesStock F1) — services/credit_score.py | SQLite (in-memory) |
| `test_db_liveness.py` | 3 | Connections to commerce's PostgreSQL are bounded (core/database.connect_args) | SQLite (in-memory) |
| `test_denylist.py` | 4 | Denylist gate on money actions — denied → 403, Redis-down → 503 (fail closed), clean → through | SQLite (in-memory) |
| `test_engagement.py` | 34 | Social engagement — saves (idempotent toggle + display-only social proof) and inquiries | SQLite (in-memory) |
| `test_expiry_sweep.py` | 6 | TTL expiry sweep — settlement.expire_stale + services.expiry_sweeper.run_once | SQLite (in-memory) |
| `test_feed_stock.py` | 3 | Stock-aware buyer feed | SQLite (in-memory) |
| `test_flash_sales.py` | 15 | Flash Sales — the §8 nationwide "crazy offer" grid, on the SQLite path | SQLite (in-memory) |
| `test_handle_endpoints.py` | 18 | Handle claim + resolve endpoints (§8 storefront | SQLite (in-memory) |
| `test_handle_validator.py` | 24 | Handle validator unit tests (pure function — no DB, no HTTP) | SQLite (in-memory) |
| `test_health.py` | 1 | Health endpoint smoke test (no auth required) | SQLite (in-memory) |
| `test_live_viewers.py` | 19 | Hydrated live-viewers tests (§8 Chunk C+) | SQLite (in-memory) |
| `test_media_urls.py` | 21 | Media URLs a client may store | SQLite (in-memory) |
| `test_order_integrity.py` | 6 | Order integrity — inventory and self-dealing (marketplace trust, §7/§8) | SQLite (in-memory) |
| `test_promotion.py` | 12 | §8 ephemerality — the "selling now" promotion slice, driven end to end | SQLite (in-memory) |
| `test_proximity_feed.py` | 11 | Proximity feed end-to-end on the SQLite Haversine path | SQLite (in-memory) |
| `test_proximity_postgis.py` | 1 | Opt-in PostGIS fidelity test | **PostgreSQL + PostGIS** |
| `test_quick_buys.py` | 13 | Quick Buys grid — the §8 near/interest MIX, on the SQLite Haversine path | SQLite (in-memory) |
| `test_ranking.py` | 14 | Pure unit tests for the ranking function — monotonic in each signal, no I/O | SQLite (in-memory) |
| `test_ranking_entitlement.py` | 11 | Ranking entitlement service tests (§8, Chunk B) | SQLite (in-memory) |
| `test_receipts.py` | 12 | Digital receipts (§8) — issuance on settle, money split, hash binding, authorization, reads | SQLite (in-memory) |
| `test_reverse_geocode.py` | 18 | Reverse-geocode service tests (§8 Chunk C+) | SQLite (in-memory) |
| `test_reviews.py` | 12 | Local reviews / ratings (§8) — proof-of-purchase gate, aggregate, authorization, reads | SQLite (in-memory) |
| `test_schema_postgis.py` | 3 | Commerce's schema mechanism on real PostgreSQL + PostGIS | **PostgreSQL + PostGIS**, git history |
| `test_search.py` | 18 | Global trade search (navbar unified search — trade half) | SQLite (in-memory) |
| `test_seed_weesstock_credit.py` | 38 | WeesStock credit seeder — scripts/seed_weesstock_credit.py | SQLite (in-memory) |
| `test_session_authority.py` | 14 | Commerce authorizes every protected request with the weespas session authority (services/session_authority.py, core/auth | SQLite (in-memory), real HTTP authority (in-process) |
| `test_settlement.py` | 12 | Settlement — fixed-price flow, commission ledger, idempotency, authorization, event chain | SQLite (in-memory) |
| `test_shop_profile.py` | 12 | Shop profile hovercard (§8) + follow ("Notify") — published business card, follower count, per-viewer follow state, and  | SQLite (in-memory) |
| `test_shop_ranking.py` | 11 | Shop ranking service tests (§8) | SQLite (in-memory) |
| `test_shop_ranking_endpoint.py` | 11 | GET /api/v1/sellers/me/ranking (§8, Chunk B) — endpoint tests | SQLite (in-memory) |
| `test_shop_seller.py` | 5 | §8.1b — GET /shops/{shop_id}/seller | SQLite (in-memory) |
| `test_shop_views.py` | 26 | Shop-view service tests (§8, Chunk C) | SQLite (in-memory) |
| `test_shop_views_endpoint.py` | 22 | Shop-view endpoint tests (§8, Chunk C) | SQLite (in-memory) |
| `test_shops_by_property.py` | 9 | §8.1a — POST /shops/by-property | SQLite (in-memory) |
| `test_sql_cache.py` | 4 | Listing and proximity queries stay in SQLAlchemy's compiled-statement cache (models/geo.py) | SQLite (in-memory) |
| `test_sqlite_tz_parity.py` | 4 | Regression guard for the SQLite ⇄ Postgres timestamptz parity adapter (conftest `_UTCDateTime`) | SQLite (in-memory) |
| `test_trending.py` | 23 | §8 trending rail — the deterministic queue of boosted PRODUCTS near the buyer | SQLite (in-memory) |
| `test_trending_demo.py` | 10 | trending_demo seeder — the LOCAL/DEMO fixed-pool product seeder for the §8 rail | SQLite (in-memory) |
| `test_viewer_demo.py` | 20 | Live-viewer demo seeder — services/viewer_demo.py | SQLite (in-memory) |
| `test_weesstock_endpoint.py` | 12 | GET /sellers/me/credit-profile (§WeesStock F2) — the seller's own credit profile | SQLite (in-memory) |
| `test_weesstock_market.py` | 18 | WeesStock market endpoints (§WeesStock F4) — the investor discovery/analytics surface | SQLite (in-memory) |
| `test_building_identity.py` | 47 | M5.2 WS2: shop → permanent building identity (`wsp_id`): export / apply (every outcome, idempotent, refusals), `POST /shops/by-building`, `GET /shops/{id}/building`, `wsp_id` on by-property | SQLite (in-memory); also in the PostGIS pass |

### insar (23 files, 162 test functions before parametrization)

| file | tests | purpose | dependencies |
|---|---:|---|---|
| `test_admission.py` | 4 | Admission control (app/admission.py) | real HTTP authority (in-process) |
| `test_auth.py` | 12 | The data API must require a valid RS256 telemetry token | real HTTP authority (in-process) |
| `test_authority_coverage.py` | 1 | Every InSAR data route reaches the Weespas session authority — checked on the REAL route table | real HTTP authority (in-process) |
| `test_classification_invariants.py` | 8 | Regression test for the synthetic risk engine | seeded `demo.duckdb` (DuckDB + spatial) |
| `test_collapse_score.py` | 12 | Unit tests for the unified collapse score + absolute danger scale (scripts/postprocess.py | in-process |
| `test_cors.py` | 3 | CORS is origin-locked | in-process |
| `test_decompose.py` | 10 | Unit tests for ASC + DESC LOS decomposition (scripts/decompose.py) | in-process |
| `test_event_loop_offload.py` | 2 | The DuckDB data routes run in the threadpool, not on the event loop | real HTTP authority (in-process) |
| `test_gacos_bounce.py` | 4 | Unit tests for the GACOS submission-rejection heuristic (scripts/fetch_gacos._looks_like_bounce) | in-process |
| `test_height_pipeline.py` | 9 | Unit tests for the building-height imputation and InSAR pixel-share signal (scripts/join_insar.py | in-process |
| `test_pipeline_phase3.py` | 10 | Tests for Phase 3 | in-process |
| `test_pipeline_tasks.py` | 12 | Tests for the Celery build-pipeline orchestration (scripts/pipeline) | in-process |
| `test_ratelimit.py` | 3 | Per-account rate limiting | in-process |
| `test_ratelimit_redis.py` | 2 | Per-account rate limiting against a REAL Redis | Redis (private) |
| `test_reconcile_flags.py` | 8 | Tests for startup structural-flag reconciliation (scripts/pipeline/reconcile_flags) | seeded `demo.duckdb` (DuckDB + spatial), real HTTP authority (in-process) |
| `test_retry_forever.py` | 7 | Unit tests for the network-resilience helper that makes the overnight InSAR download survive a flaky connection (scripts | in-process |
| `test_seed_guard.py` | 2 | Safety guard | in-process |
| `test_session_revocation.py` | 11 | Every protected InSAR data route asks the Weespas session authority on every request (app/session_authority.py) | Redis (private), real HTTP authority (in-process) |
| `test_stl_parallel.py` | 5 | Regression guard for the parallelized STL decomposition | in-process |
| `test_structural_flag_fusion.py` | 19 | Structural-flag fusion — the second-sensor (engineer/authority) signal | real HTTP authority (in-process) |
| `test_unmeasured_buildings.py` | 13 | Unmeasured buildings are "no data", never a measured zero | seeded `demo.duckdb` (DuckDB + spatial) |
| `test_unmeasured_sigma.py` | 1 | An unmeasured building must never be served as a perfectly measured one | seeded `demo.duckdb` (DuckDB + spatial) |
| `test_usage_meter.py` | 4 | Server-side access metering | real HTTP authority (in-process) |

### mobility (4 files, 19 test functions before parametrization)

| file | tests | purpose | dependencies |
|---|---:|---|---|
| `test_auth.py` | 5 | Auth | Redis (`REDIS_URL`, db 15) |
| `test_matcher.py` | 6 | Ride matcher | Redis (`REDIS_URL`, db 15) |
| `test_ping.py` | 4 | Ping uplink | Redis (`REDIS_URL`, db 15) |
| `test_rides_endpoint.py` | 4 | Ride endpoint | Redis (`REDIS_URL`, db 15) |

## Follow-up of 2026-11-06 (database integrity, page resilience, maintenance script)

| Suite | Added | Runs in |
|---|---|---|
| `weespas-postgres` | `test_append_only_lifecycle.py` (13 tests), `test_relink_eunice.py` (8 tests). Floor 38 → **59** | PR (and release, extended) |
| `weespas-frontend-unit` | `src/pages/StaffPage.test.tsx` (5), `src/pages/StatsPage.test.tsx` (5): authorized view; sign-out while open without a hook-order error and with no request afterwards; a late response never shown; no protected request for a user without the role; the page unmounted BEFORE `logout()` clears the query cache. Helpers `src/test-utils/protectedPageHarness.tsx`, `src/test-utils/ProtectedPage.tsx`. Floor 1583 → **1593** | PR (and release, extended) |

No skip was added to `ci/skip-allowlist.txt`; no test was removed or deselected.

## Follow-up of 2026-11-30 (M5.2 WS1 residual hardening)

Added, none removed or weakened; floors raised to the suites as they stand (`ci/baselines/test-floors.json`): Twin 520 → 551, InSAR frontend unit 45 → 49.

| Suite | File | Tests | Purpose |
|---|---|---:|---|
| twin (row 6a) | `twin/tests/test_twin_api_residual_hardening.py` | 26 | the API's security boundary: explicit environment; https to the session authority; no contract or documentation page in production; the route inventory and every method without a session; `iss` / `aud` staging; token validity interval; identity review as an explicit grant; audit events (content, one line, flood budget); client address behind proxies; per-process limits; host names; idempotency keys (collisions, races, retries) |
| twin (row 6a) | `twin/tests/test_database_privilege_boundary.py` | 5 | role / privilege matrix from the catalogue; no credential can become another role; real dwelling records refused; the pinned known gap (the read credential reads dwelling rows); a row-security PROTOTYPE applied to the test database only |
| weespas (row 1) | `weespas/tests/test_access_token_boundary.py` | 9 | only a Weespas access token (HS256, no scope) authenticates a Weespas endpoint: unknown scopes, `scopes[]` and RS256 tokens of a live session are refused |
| weespas (row 1) | `weespas/tests/test_avatar_backfill_formats.py` | 2 | the avatar backfill rewrites only the formats the upload route accepts; anything else is left byte-identical |
| insar-frontend (row 8) | `InSAR-Final-main/frontend/src/lib/idempotency.test.ts` | 4 | the decision form's Idempotency-Key comes from the platform's cryptographic generator (`randomUUID`, else `getRandomValues`), never `Math.random()` where Web Crypto exists |
| static (row 16a) | `ci/tests/test_vuln_gate.py`, `test_nosec_gate.py`, `test_ratchet.py`, `test_dev_key_paths.py` | 33 | see row 16a |

Existing tests whose expectation changed with a deliberate behaviour change (coverage of the requirement kept or
extended): `twin/tests/test_twin_api.py` (`/v1/me` and the authority client's answer gain a field; the production
fixture uses https; plain http to another host is now a refused setting) and `twin/tests/test_twin_api_hardening.py`
(`/v1/me` gains a field; a production instance answers 404 for `/openapi.json`, where it answered 200).

Not run in this work, and why: `mobility/tests` and the Weespas browser suites need the development RS256 key pair
in `dev/keys`, which is absent from the checkout the work ran in and was not generated (`ci/lib.sh pe_dev_keys`
no longer creates one on a developer machine); `commerce/tests` and the InSAR backend suite — no code of theirs
changed.

## Follow-up of 2026-11-30 (later) — M5.2 WS1 final security closure

Added, none removed or weakened; the Twin floor is raised from 551 to 571.

| Suite | File | Tests | Purpose |
|---|---|---:|---|
| twin (row 6a) | `twin/tests/test_twin_api_rate_limit_atomicity.py` | 16 | the per-process limits are exact under concurrency: 100 simultaneous callers / limit 10 → exactly 10 (ordinary admission, reservations, and through the API: 10 × 401 + 90 × 429 with exactly 10 signature checks); successes and 503s release their reservation; expiry of events and abandoned reservations; the key table's bound and its overflow bucket (never a free pass); client isolation, trusted proxies, IPv6 /64 keys. Barriers only — no sleeps |
| twin (row 6a) | `twin/tests/test_identity_import_injection.py` | 4 | column names of an imported file and source keys of a manifest never become SQL (importer, sampler, `verify --deep`) |
| static (row 16a) | `ci/tests/test_vuln_gate.py` | 29 (was 14) | + the acceptance rule for dispositions (every recognised form; 51 values that block), + baseline refresh C1–C6 (severity rises reset to TRIAGE and keep blocking; no lock gained; unapproved stays unapproved) — each through the real command line |
| static (row 16a) | `ci/tests/test_nosec_gate.py` | 8 (was 6) | + untriaged dispositions fail; + every `# nosec` comment in the scanned tree names its rule and reason |

`ci/tests` now holds 50 tests in 4 files (was 33).

Existing expectations changed, each following a deliberate tightening: two assertions on the gate's message text
(`baseline entry has no disposition (TRIAGE)` → `baseline disposition is not an approval`); the suppression audit's
test of the former "legacy" allowance now asserts that the allowance no longer exists (an unexplained comment fails;
an inventory that still carries the allowance is refused); `test_database_privilege_boundary.py` gained assertions
(role-by-table matrix, no column-level grants).

Runtime (2026-12-02): `weespas`, `weespas-postgres`, `commerce` and `twin` (rows 1 – 4, 6a) and the cross-service
tier run on **Python 3.12.16** (`ci/python-version`) with one version of every shared package — FastAPI 0.162.0,
Starlette 1.7.0, Pydantic 2.14.2, pytest 9.2.0, … (`ci/scripts/check_shared_pins.py`). InSAR, mobility and the tools
moved from 3.10 to **3.12** later the same day, each by its own entry in `ci/lib.sh pe_python_version`
(`ci/tests/test_service_python.py`); mobility gained `tests/test_token_contract.py` (16 tests: the RS256 token
contract claim by claim, identical on the old and new pins except that a non-string `sub` is now refused), and the
Weespas frontend `src/routerContract.test.tsx` (11) and `src/utils/buildRouterParseBase.test.ts` (7). The route-coverage tests enumerate routes through `tests/route_inventory.py`: on this FastAPI
`app.routes` no longer lists the routes of an included router.
Also added 2026-12-02 (not in the tables above): `InSAR-Final-main/backend/tests/test_building_references.py` (13
functions), `twin/tests/test_identity_references.py` (18), `ci/tests/test_shared_pins.py` (5).


## Follow-up of 2026-12-03 (M6 — 3D digital twin baseline, implementation candidate)

Added, none removed or weakened. Floors raised: Twin 602 → 761, InSAR frontend unit 49 → 99, twin browser 14 → 19.
No skip was added to `ci/skip-allowlist.txt`. One dependency was added to the Twin lock: `numpy==2.2.6` (the version
the InSAR lock already proves on Python 3.12; `ci/lock-python.sh twin`, seeded from the previous lock: one new pin).

| Suite | File | Tests | Purpose |
|---|---|---:|---|
| twin (row 6a) | `twin/tests/test_tiles3d.py` | 134 | the LoD1 tile builder and its validator (`twin/tiles3d`) on the ARTIFICIAL M4 fixture run through the real M4 pipeline: geodesy and WKB; triangulation (area conserved, counter-clockwise, holes); prisms face outwards whatever the ring orientation, holes and multi-part footprints, cleaned vertices counted, undrawable footprints reported; **the historical winding defect** — the float32 mechanism reproduced by a naive mesher and absent from the builder 80 km from a tile origin; the height rule (source statement or nominal, floors never derived); elevation grids (content hash); GLB round trip and damaged content; quadtree (every building once, tile limit, deterministic); relative transforms; durable publication; the build (every candidate accounted for, single-source drawn, evidence wording, candidates only, deterministic, parallel = inline, bounded pilot); **resume and interruption** — deleted / empty / zero-filled / truncated / altered tiles are rebuilt, interruption while writing tiles, between a tile and its journal line, and during manifest publication all resume to the byte-identical clean build, foreign directories and other parameters are refused; the validator finds each planted defect (winding, degenerate triangles, normals, content outside its region, metadata rules, duplicates, missing candidates, manifest / tileset / file disagreements); identity map (admitted buildings get their `wsp_id`, nothing is minted, contract refusals); terrain verification |
| twin (row 6a) | `twin/tests/test_twin_api_3d.py` | 25 | delivery of the 3D content by the twin API (`twin/api/tiles3d.py`): every route needs a session; any signed-in user reads scene description, tilesets, tiles (hash = manifest, ETag / 304, `no-store`); terrain tiles only where they exist; **only files named in the manifest are ever served** (17 traversal / internal-file attempts); a listed tile gone from disk is 503; unset roots are 404; a production instance refuses an output whose distribution is not cleared (D-4) or whose identities are test identities; OpenAPI; **the selection round trip** — a building of a tile resolves through the existing `/v1/assets/{wsp_id}` and a candidate reference never does |
| twin (support) | `twin/tests/tiles3d_support.py` | — | artificial elevation grids and terrain, a naive mesher (the reference of the defect), helpers that damage a COPY of an output |
| insar-frontend (row 8) | `InSAR-Final-main/frontend/src/lib/twin3d/{geodesy,glb,mesh,tileset,tileStream,identity}.test.ts` | 28 | the 3D view's logic without WebGL: ECEF → geodetic and transform composition; the tile reader on a tile written by the real encoder (cross-language contract) and on damaged content; mesh placement through the tile transform, per-building vertex ranges, colouring; 3D Tiles traversal (ADD refinement, screen-space error, view culling, external tilesets, unsafe URIs refused); streaming (bounded concurrency, aborts, failures and retry, memory budget); identity of a picked building (a self-contradicting row is not selectable; a nominal height is "Height unknown") |
| insar-frontend (row 8) | `InSAR-Final-main/frontend/src/components/twin3d/{Twin3DView,BuildingPanel}.test.tsx`, `src/lib/view3d.test.ts`, `src/lib/twinApi.test.ts` (+4) | 22 | the 3D view against a mocked twin API and a stand-in scene: loading / not configured / refused / failed-and-retry states, status and notices (DSM not bare earth, candidates, test identities, internal use), selection of a candidate (no identity lookup) and of an admitted building (lookup by `wsp_id`), deep links, county presets; the panel's wording of identity, height and evidence; view switching in the URL; tile fetches carry the session and a 401 ends it |
| browser (row 8a) | `twin/e2e/twin3d.e2e.cjs` | 5 | the 3D view in Chromium against the real twin API and database: 2D → 3D → 2D in place; buildings streamed over terrain and standing on it; camera rotate / tilt / zoom; pick → highlight → lookup by `wsp_id` → panel → the 2D identity record; a candidate is selectable, shown as a candidate and never sent to the identity lookup; failed tiles reported and retried; no session, no content. Tiles are built by the real builder from the stack's synthetic run with the identities of its disposable registry (scope `test`) |

Not in CI (they need the real M4 inventory, which CI does not have): `twin/e2e/twin3d.pilot.cjs` with
`playwright.pilot.config.cjs` (the 3D view on a bounded REAL pilot output over the real terrain) and
`dev/bench/twin/m6/bench.cjs` (deck.gl vs CesiumJS). Their runs are recorded in
`docs/insar-city-digital-twin/14-m6-3d-twin-baseline.md`.

## Follow-up of 2026-12-03 (later) — M6 continuation: elevation findings M6-E01 – E04, compressed delivery, view culling

Added, none removed or weakened. Floors raised: Twin 761 → 782, InSAR frontend unit 99 → 110, twin browser 19 → 21.
No skip was added to `ci/skip-allowlist.txt`. No dependency was added. Expectations changed deliberately, each
following a correction: the tile format is `pe-m6-lod1-tileset/2` (an unknown surface elevation is noData, not 0);
a missing elevation sample is NaN, not 0; a tile's ETag is the weak form when it is sent gzip-compressed.

| Suite | File | Tests | Purpose |
|---|---|---:|---|
| twin (row 6a) | `twin/tests/test_tiles3d.py` | 151 (was 134) | + **M6-E01** (7): a NoData cell has no value and is not 0; interpolation that needs a NoData neighbour has no value; a cell with weight 0 does not contribute; zeros interpolate as values; partly / entirely outside the grid; a grid with no value at all. + **M6-E02** (5): a building without a surface elevation is drawn, carries noData and is counted; the drawing fallback is the nearest surface value of the grid and is recorded; the bounded, deterministic nearest-value search; no value within reach → drawn at 0 as a stated fallback; resume keeps unknown elevations and a changed grid is another build. + **M6-E03** (4): a genuine 0 m stays 0 and distinct from unknown; the validator reports an unknown rewritten as 0, a known elevation that is not where the building is drawn, a non-finite base. + **M6-E04** (2): every prism stands at its drawn base exactly once (measured in the geometry, for valued, zero and unknown buildings); the validator reports a base elevation applied twice. One existing test was replaced by a stricter one (the fallback rule), none weakened |
| twin (row 6a) | `twin/tests/test_twin_api_3d.py` | 29 (was 25) | + the scene description states the noData value, the count of buildings without a surface elevation and the vertical reference; an output of another format version is not served; tiles are gzip-compressed for a client that accepts it and identical once decoded (plain otherwise; weak ETag; 304; no session, no bytes); the compressed-tile cache is bounded |
| insar-frontend (row 8) | `src/lib/twin3d/{geodesy,glb,mesh,tileset,tileStream,identity}.test.ts`, `src/components/twin3d/*.test.tsx`, `src/lib/view3d.test.ts` | 110 in the suite (was 99) | + M6-E03 in the client: noData / 0 m / a value arrive as three things, a tile of another format version is refused, the panel shows 0 m as 0 m and unknown as unknown with no number; + M6-E04: with terrain a building stays at its drawn level, without terrain every building stands on the drawing plane with the base removed exactly once, a tile that does not say where it is drawn from is not flattened; + tiles outside the ground the camera sees are not drawn although inside its bounding box; the view is not woken while the camera moves within one set of tiles; the notices state unknown elevations and the vertical reference; a start-place link is validated |
| browser (row 8a) | `twin/e2e/twin3d.e2e.cjs` | 7 (was 5) | + **M6-E03**: a building with no surface value shows "Unknown", no number, is still drawn at the terrain and pickable; + **M6-E04**: with terrain the drawn base coincides on screen with MapLibre's ground point (and a doubled base would be > 200 px off); without terrain every building stands on the drawing plane (foot −3 m, top = height), the map claims no elevation, the panel still states the elevation the data has |

Not in CI (they need the real inventory, a display and a GPU): `dev/bench/twin/m6/run-profile.sh` (the performance
campaign) and `twin/e2e/twin3d.pilot.cjs`. Their runs are recorded in
`docs/insar-city-digital-twin/14-m6-3d-twin-baseline.md` §11.

## Follow-up of 2026-12-04 — M6 hardening: tile format /3, selection regression, load-path tests

Floors raised: Twin 782 → 787, InSAR frontend unit 110 → 130, twin browser 21 → 22. No skip was added to
`ci/skip-allowlist.txt`. No dependency was added. Record: `docs/insar-city-digital-twin/14-m6-3d-twin-baseline.md` §12.

**Expectations changed deliberately** — the tile format is `pe-m6-lod1-tileset/3` (14 §12.3), and the tests that
stated the properties of /2 now state those of /3. Each is a replacement, not a removal of a check:

| Was (format /2) | Is (format /3) | Why |
|---|---|---|
| "every building in exactly one tile"; a parent keeps its largest and passes the rest on | "every building in exactly one **leaf**"; an inner tile shows the `parent_keep` largest of its whole area, all of them drawn again below; its `omitted_area_m2` is the largest it leaves out and never grows downwards | refinement by replacement |
| `refine: ADD`; geometric error = ground diagonal ÷ 20 | `refine: REPLACE`; error = side of a square of the largest footprint left out, checked against the inventory's areas for every inner tile | 3D Tiles' definition of the error |
| "no triangle winds against its **stored normal**"; unit normals; normals up or horizontal | "no triangle winds against its **face**", read from the mesh: no directed edge used twice, roofs counter-clockwise from above, walls vertical, no triangle in the foot plane; `mesh.measure` → `mesh.triangle_measures` + `mesh.directed_edge_conflicts` | no normals are stored |
| 4 wall vertices per corner + roof vertices (20 for a square) | 2 per corner (8 for a square), shared by roof and walls; triangles contiguous per building | shared vertices |
| `building_ref` in every tile | `building_ref` only where a building has a `wsp_id`; `Tile.refs()` is what a selection resolves | a column that repeats `candidate_id` |
| an output of format /1 is not served | outputs of /1 **and** /2 are not served / not read by the client | format check |

| Suite | File | Tests | Added |
|---|---|---:|---|
| twin (row 6a) | `twin/tests/test_tiles3d.py` | 155 (was 151) | the tileset replaces a tile by its children and its error is the largest building left out (against the inventory, per inner tile; leaves ↔ manifest counts); a county tree cut into subtree tilesets beside the county tileset — every tile reachable through them, the same tile bytes as the uncut build, a changed / missing / unlisted subtree file reported; a face turned over is found by the edge it shares the wrong way (roof and wall); triangle measures; the validator reports a degenerate triangle, a tilted wall and a floor triangle; an `identity_kind` that contradicts its row |
| twin (row 6a) | `twin/tests/test_twin_api_3d.py` | 30 (was 29) | subtree tilesets are served as the manifest records them, to a session only, and no other address of that shape is |
| insar-frontend (row 8) | `src/lib/twin3d/{geodesy,glb,mesh,tileset,tileStream,identity,terrainPrefetch}.test.ts` | 55 (was 36) | view geometry without a map (straight down, pitched, turned, towards the horizon); replacement refinement and inheritance of `refine`; continuing into a subtree tileset in the parent's frame; a camera known by its height above the ground; a loaded parent stays on screen while its replacement loads and is never fetched for that; `primed` (the first view's tiles are asked for); a candidates-only tile (no `building_ref`); light from the winding; the terrain prefetch (which tiles, once, handed over once, nothing outside coverage, a failure forgotten) |
| insar-frontend (row 8) | `src/components/twin3d/Twin3DView.test.tsx` | 13 (was 12) | the tilesets and tiles of the first view are asked for before the map is set up, and the map gets that stream |
| browser (row 8a) | `twin/e2e/twin3d.e2e.cjs` | 8 (was 7) | **selection** (the 12-of-200 finding, 14 §12.1): a click on the pixel beside a building selects nothing and releases a selection; the building's own pixel selects it; at 40 seeded positions the exact pixel's content is what the click selects |

SYNTHETIC fixtures regenerated with the real encoder (`dev/m6/make-frontend-tile-fixture.py`, deterministic): `src/test-utils/fixtures/m6-tile.glb` (format /3; building 0
has a test `wsp_id`), new `m6-tile-candidates.glb` (the same geometry, candidates only), `m6-tile.json`.

Not in CI, as before: `dev/bench/twin/m6/run-profile.sh` (now on a virtual display: no window) and
`twin/e2e/twin3d.pilot.cjs` (**NOT RUN** in this work: the campaign exercised the same view on the full format /3
output at nine locations — 100 scenes usable and pickable, 200 of 200 selections).

## Follow-up of 2026-12-04 (later) — M6 vertical datum corrected: tile format /4, terrain /2

Owner approval of 2026-12-04 (14 §13): scene heights are WGS 84 ellipsoidal, h = H + N. Added, none removed or
weakened; no skip added; no dependency added (the PNG codec of the terrain conversion is in `twin/tiles3d/png.py`).

**Expectations changed deliberately**, each following the approved correction:

| Was (format /3) | Is (format /4) | Why |
|---|---|---|
| a prism's foot is at `drawn_base_m` − skirt, its roof at `drawn_base_m` + height (scene heights = orthometric) | foot at `drawn_base_m` + `geoid_undulation_m` − skirt, roof at … + height; `drawn_base_m` / `base_elevation_m` stay orthometric | h = H + N |
| a base applied twice is reported as "not applied exactly once" | the finding names the base **and** the geoid separation, and says whether N was applied twice or not at all | validator diagnosis |
| the scene description says "EGM2008 orthometric … WITHOUT a geoid correction" | it says "WGS 84 ellipsoidal … h = H + N", with the source heights orthometric and the model's hash | the correction |
| the browser test compares the terrain under a building with the orthometric surface level | terrain = surface + N (ellipsoidal) and ≠ the orthometric level; the building base = drawn base + N | both converted |
| an output of format /1 or /2 is not served | /1, /2 **and /3** are not served; orthometric terrain (`pe-m6-terrain/1`) is not served | old outputs place the scene 12 – 30 m too high |

| Suite | File | Tests | Added |
|---|---|---:|---|
| twin (row 6a) | `twin/tests/test_tiles3d.py` | 167 (was 155) | the geoid service equals PROJ's EGM2008 → WGS 84 operation on the real nodes around Nairobi CBD, Mombasa Island and Nakuru town (×3, fixture `twin/tests/fixtures/egm2008-excerpt.json`); h = H + N and its sign; bilinear interpolation, node registration, exactness at nodes, (lon, lat) order; refusals — outside the window, non-finite input, a missing node, never 0; the model files' hash / shape / model / range; the build needs a geoid and orthometric grids and refuses to convert twice, and a window that misses a building; tile frames and regions are ellipsoidal and the manifest says so; the validator names a missing, a doubled and a wrong N; the terrain is converted per pixel, once, with its source kept and neighbouring tiles continuous; buildings stand on the converted terrain |
| twin (row 6a) | `twin/tests/test_twin_api_3d.py` | 32 (was 30) | the scene description says scene heights are ellipsoidal and terrain agrees (same model hash); orthometric terrain or terrain of another geoid model is refused at start-up |
| insar-frontend (row 8) | `src/lib/twin3d/{glb,mesh,identity}.test.ts` | 130 in the suite (unchanged count) | assertions changed in place: format /4, `geoid_undulation_m` read, heights ellipsoidal, flattening removes drawn base + N, N absent → refused |
| browser (row 8a) | `twin/e2e/twin3d.e2e.cjs` | 8 (unchanged count) | terrain and building base ellipsoidal in the browser; orthometric-as-ellipsoidal visibly off the ground |

Fixtures: the client's SYNTHETIC tiles regenerated in /4 (`dev/m6/make-frontend-tile-fixture.py`, with the SYNTHETIC
geoid of `tiles3d_support.write_geoid`); `twin/tests/fixtures/egm2008-excerpt.json` holds 4 × 4 real EGM2008 nodes
around three places (Public Domain) and PROJ 8.2.1's results — no geoid grid is in the repository.


## Follow-up of 2026-12-05 — M7 engineering hardening (record: `docs/insar-city-digital-twin/17-m7-engineering-hardening-2026-12-05.md`)

New modules (each runs in its service's suite; real PostgreSQL / GDAL where the property depends on it):

| Suite | File | What it proves |
|---|---|---|
| twin | `tests/test_identity_destructive_authority.py` (15) | split / physical merge refused without an Owner authority on every path (worker, lifecycle, API, CLI, direct SQL, application check bypassed); an authority's period, withdrawal by a new version (twin 0019), operation and scope exactness; no runtime or backup credential can record or change one |
| twin | `tests/test_contribution_reference_trust.py` (8) | a contributor's independence declaration confers nothing; no runtime credential records an independent reference (twin 0020); legacy sets are not trusted; production designates no contributor |
| twin | `tests/test_dwelling_row_security.py`, `tests/test_project_source_privacy.py` | database-enforced dwelling privacy (twin 0018) and its audited reviewer function; project-held source properties never leave the reader |
| commerce | `tests/test_tenant_isolation_postgres.py`, `tests/test_tenancy.py` | OD-27 row-level security and principal binding at every transaction begin; pooled-context leak test; purpose roles (OD-28) |
| commerce | `tests/test_reviewer_designation.py`, `tests/test_release_outcome.py` | OD-30 designated reviewer with a verified token; partial release outcome (exit 3) |
| insar | `tests/test_mosaic_gdal.py` (9, **real GDAL** via `INSAR_GDAL_PYTHON`, required), `tests/test_mosaic_currentness.py` (4), `tests/test_m7_route_gates.py` (18) | production mosaic path on GDAL GeoTIFFs; content-hash currentness and atomic replacement; quality gates on every processing and publication route |
| weespas | `tests/postgres/test_property_document_row_security.py` (42), `tests/test_property_documents_access_log.py` (7) | document row security with real roles and direct SQL; access log |
| weespas | `tests/test_shop_owner_scope.py` (2) | the shop-owner lookup scope is minted only server-side and never reaches a user's token |
| insar-frontend | `src/lib/bundle.identity.test.tsx` and the M6 loading tests | `wsp_id` identity propagation, NO_DATA rendering; the 3D route's loading order |
