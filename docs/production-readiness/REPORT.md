# Production Readiness Baseline — engineering report

Baseline `fc2eeea` ("fix: harden database guards and protected pages"); everything below is the
uncommitted working tree on top of it, measured on **2026-11-07** on the development machine (WSL2
Ubuntu 22.04, i7-8665U 4C/8T, PostgreSQL **14.24** + PostGIS 3.2, Redis 6.0.16, Python 3.10.12,
Node 22). Nothing was committed, pushed, deployed, or run against a live database.

Labels used throughout: **VERIFIED** (measured here, evidence named), **NOT VERIFIED** (could be
measured but the result is not conclusive or not yet obtained), **BLOCKED** (needs hosting, access or
an external party), **NOT APPLICABLE** (shown not to apply).

Companion documents: [`ops/README.md`](../../ops/README.md) (procedures), [`ops/RUNBOOKS.md`](../../ops/RUNBOOKS.md)
(incidents), [`SECURITY_ASSESSMENT_READINESS.md`](SECURITY_ASSESSMENT_READINESS.md) (threat model,
assessment scope), [`dev/bench/RESULTS.md`](../../dev/bench/RESULTS.md) (performance, appendix).

---

## A. Executive summary

**What was found.** The PostgreSQL loophole was wider than the documented one. All four database
guards — the append-only triggers on `notification_audit` and `payment_ledger`, and the revocation
invariants on `auth_sessions` and `users.auth_epoch` — were owned by the role every Weespas process
connects as (the API, the session authority and the Celery workers shared one `DATABASE_URL`), because
start-up ran `create_all` and `CREATE OR REPLACE FUNCTION` with it. Alembic silently fell back to that
same credential. Commerce ran ~60 `ALTER TABLE` / `CREATE INDEX` statements at every boot as its
application role, so it owned everything too, and its hash-chained order log and receipts had no
database protection at all. PostgreSQL 14's PUBLIC defaults (CREATE on `public`, TEMP, CONNECT) were in
force. There was **no backup or restore capability of any kind**, no readiness check covering the
database / Redis / schema, no alert path, no background-job liveness signal, and application INFO logs
were dropped (no root handler under uvicorn).

**What was fixed (locally, verified on real PostgreSQL 14).**
* A role model per database — NOLOGIN owner, SET-ROLE-only migrator, restricted runtime roles per
  process kind (API, workers, read-only authority), read-only backup role — with provisioning that
  also adopts an existing single-role database, default privileges for future objects, a catalog
  audit, and a start-up self-check. The prohibited-operation matrix (91 operations × 4 credentials,
  **all refused**), the application's workflows under runtime credentials (whole Commerce PostgreSQL
  suite, 47 browser journeys, Weespas sign-in → revoke → authority), fresh install, upgrade of a
  previous-release database, and future objects are proven by automated tests in the PR tier.
* Production start-up is verify-only and fails closed; Alembic / the Commerce schema tool refuse the
  runtime credential; a deployment preflight refuses a serving environment holding a migration
  credential.
* Encrypted, snapshot-consistent backups by the backup role; a restore drill into an isolated cluster
  that ends with the application itself starting in production mode on the copy; PITR mechanism.
* Readiness endpoints, Prometheus metrics (Weespas), JSON logs with request ids and secret redaction,
  Celery heartbeat / failure / backlog signals, and an active probe with webhook alerting.

**What remains open.** Everything that needs a hosting environment (alert destinations, off-host
backup storage, WAL archiving, hosted CI and deployment), the independent security assessment, 133
pre-existing dependency advisories (12 critical, 63 high) awaiting disposition, and the performance
regression budget for the new middleware, which this host could not resolve to ±5 % (NOT VERIFIED; the
measured cost is 69 µs per request).

**Milestone decision (§J):** the locally achievable scope is **complete**; **InSAR 1.0 can proceed**;
a **production release is blocked** by the open items in §I.

---

## B. Production-readiness gap register

Severity: Critical / High / Medium / Low. Status: FIXED, NOT FIXED, NOT VERIFIED, BLOCKED.

| ID | WS | Sev. | Finding and practical risk | Evidence / components | Fix or action | Verification | Status |
|---|---|---|---|---|---|---|---|
| PRB-01 | A | Critical | Weespas' runtime credential owned every table and guard: a stolen app credential could disable the append-only and revocation triggers, replace their functions, truncate the payment ledger / audit chain, un-revoke sessions | `core/database.py` `create_tables()` at start-up; `test_a_previous_release_database_moves_into_the_model` disables a guard as the legacy role | `ops/db/privileges.py` role model; ownership moved to NOLOGIN `weespas_owner` | matrix: every prohibited op refused with the expected SQLSTATE as `weespas_app`, `weespas_worker`, `weespas_authority`, `weespas_backup` | **FIXED** |
| PRB-02 | A | High | Schema DDL at every start-up with runtime credentials (Weespas `create_all` + `CREATE OR REPLACE FUNCTION`; Commerce ~60 ALTER/CREATE INDEX) — forces runtime ownership | `main.py`, `commerce/main.py`, `commerce/core/database.py` | `DATABASE_SCHEMA_STARTUP` (verify in production; `create` refused there); `db_migrate` scripts own all schema work | `test_production_start_up_*` (both services), browser stack in verify mode | **FIXED** |
| PRB-03 | A | High | Alembic fell back to `DATABASE_URL` when `ALEMBIC_DATABASE_URL` was unset: migrations ran as the runtime role | `migrations/env.py _db_url()` | no fallback outside development/test; must run as the schema owner (`ALEMBIC_SET_ROLE`) | `test_migrations_refuse_the_runtime_credential` | **FIXED** |
| PRB-04 | A | High | Commerce `order_events` (hash chain) and `receipts` were mutable / truncatable by the runtime role | `models/order.py`, `models/receipt.py` ("DB-level trigger is a follow-up") | append-only by privilege for `commerce_app` | commerce matrix; 932 runtime-role tests + 20 owner-marked dev-seeder tests | **FIXED** (residual PRB-04b) |
| PRB-04b | A | Low | Commerce append-only tables have no trigger: the owner (migration) role could still rewrite them | — | add a trigger migration mirroring Weespas' | — | NOT FIXED |
| PRB-05 | A | Medium | PostgreSQL 14 defaults: PUBLIC may CREATE in `public`, create TEMP tables, CONNECT | catalog | provisioning revokes; audit and self-check report it | matrix rows `create-table`, `create-temp-table`, unrelated role cannot connect | **FIXED** |
| PRB-06 | A | Medium | No start-up check that the guards exist (prior record H1) | `main.py` | verify mode refuses a missing / disabled guard and an unmigrated schema | `test_production_start_up_refuses_an_unmigrated_or_unguarded_database` | **FIXED** |
| PRB-07 | A | Medium | The internally-reachable session authority used a read-write credential | `core/database.py` | `AUTHORITY_DATABASE_URL` → read-only `weespas_authority` | browser stack and boot test use it; matrix | **FIXED** (must be configured in hosting) |
| PRB-07b | D | Low | Backup manifests are not signed | `ops/backup` | sign with a hosting-held key | — | NOT FIXED |
| PRB-08 | A | Low | Legacy top-level scripts (`weespas/add_*.py`, `migrate_*.py`) ALTER the schema with `DATABASE_URL` | repo root of `weespas/` | now fail with permission denied (by design); archive them | — | NOT FIXED (documented) |
| PRB-09 | A | Medium | Deleting a user with payment history fails on the append-only ledger (prior G10); retention vs erasure undecided | `routers/admin.py` | product / legal decision | — | NOT FIXED |
| PRB-10 | C | Medium | Cross-service release-tier stacks (`dev/e2e/downstream_revocation_e2e.py` etc.) still run single-role | `dev/e2e` | convert like `run-auth-e2e.sh` | — | NOT FIXED |
| PRB-11 | A | Low | A runtime role with UPDATE can `LOCK TABLE` (availability, not integrity) — inherent to DML grants | — | statement / lock timeouts (exist for the authority pool) | — | NOT FIXED (accepted residual) |
| PRB-20 | B | High | No readiness signal for database / Redis / schema; `/health` is liveness only | `main.py` | `/health/ready` (Weespas, authority, Commerce) | `test_readiness_names_the_failing_dependency`; drill | **FIXED** |
| PRB-21 | B | High | No alerting path at all | — | `ops/monitoring/probe.py` + webhooks, runbooks | 6/6 alerts in the drill; unit tests | **FIXED locally**; hosted destinations BLOCKED |
| PRB-22 | B | Medium | No request correlation; app INFO logs dropped; unstructured | uvicorn default logging | `ops/observability.py` | `test_request_ids_are_propagated_and_logged` | **FIXED** |
| PRB-23 | B | Low | uvicorn's access log prints raw query strings; no redaction anywhere | uvicorn | access log lowered, JSON access record with route template; redaction filter | `test_credentials_never_reach_the_log_output` (7 forms) | **FIXED** |
| PRB-24 | B | Medium | Celery failures, beat / worker death and backlog invisible | `core/celery_app.py` | heartbeat task, failure / retry records, backlog check | `test_the_celery_heartbeat_…`, `test_queue_backlog` | **FIXED** |
| PRB-25 | B | Medium | Commerce has no native metrics (no library in its lock); Weespas metrics are per process | — | log-derived metrics for Commerce; multi-worker aggregation in hosting | — | NOT FIXED |
| PRB-26 | B | Medium | Availability SLO cannot be measured without production traffic | — | probe + uptime service in hosting | — | BLOCKED |
| PRB-30 | C | High | No automated test of database privilege boundaries or of the app under restricted credentials | — | new suites + Commerce pass 2 as runtime role + browser stack under the model | §E | **FIXED** |
| PRB-31 | C | Medium | No automated backup / restore test | — | `test_backup_restore.py`, Commerce drill test | §E | **FIXED** |
| PRB-32 | C | High | Hosted CI never executed; branch protection not configured (prior G1 / G2) | `ci/VERIFICATION.md` §9 | push + rulesets (out of this milestone's scope) | — | BLOCKED |
| PRB-40 | D | Critical | No backups, no restore procedure, no encryption, no monitoring of backups | repo-wide | `ops/backup/*`, probe `backup_status`, runbooks | drills §D | **FIXED locally** |
| PRB-41 | D | High | No off-host backup storage, no WAL archiving in a hosting environment | — | `BACKUP_OFFSITE_CMD`, archive_command to object storage | PITR mechanism VERIFIED locally | BLOCKED |
| PRB-42 | D | Medium | Backup retention needs business / legal sign-off | — | proposal in `ops/README.md` §3.3 | — | NOT VERIFIED |
| PRB-43 | D | Medium | Uploaded media on local disk | `uploads/` | archived + encrypted by `pg_backup --media`; object storage recommended | media path exercised by option only | NOT VERIFIED |
| PRB-50 | E | High | No independent security assessment | — | scope + package prepared | — | BLOCKED |
| PRB-51 | E | Critical | 133 pre-existing dependency advisories (12 critical, 63 high) | `ci/SECURITY_BASELINE.md` | upgrade / disposition with owner sign-off (outside this milestone by instruction) | OSV gate blocks NEW ones | NOT FIXED — release blocker |
| PRB-70 | A / D | High | The backup roles were members of `pg_read_all_data`: SELECT on every table of every database of the cluster they could connect to (measured: the `postgres` database, an unprovisioned tenant database, all of Commerce once CONNECT was granted) | `provision()`; reproduction §K | per-database explicit grants, no membership (§K) | `test_backup_credential.py`, both directions | **FIXED** |
| PRB-71 | D | High | Backups could not be complete: `pg_dump` as the backup role FAILED on any RLS-protected table and on any large object it did not own (pg_read_all_data covers neither) | reproduction §K | BYPASSRLS (no access of its own) + per-LO SELECT; manifest + drill verify LO SHA-256 and sequence state | RLS + 1.5 MiB LO backed up and restored 100 % | **FIXED** |
| PRB-72 | A | Medium | Any role — backup and runtime included — could create (and own) large objects (PostgreSQL's PUBLIC EXECUTE on `lo_create` & co.) | probe §K | EXECUTE restricted to the owner role per provisioned database | matrix rows `lo_from_bytea`, `lo_create` | **FIXED** |
| PRB-73 | D | Low | `pg_backup` accepted any credential (superuser, runtime, un-upgraded) | `pg_backup.py` | `backup_self_check` before every dump; refusal reported in `latest.json` | `test_the_backup_tool_refuses_…` | **FIXED** |
| PRB-74 | D | Low | PostgreSQL < 18 has no default privileges for large objects: a large object created at run time (no code does) stays unreadable by the backup until the next `apply_grants` | PostgreSQL limitation | `pg_backup` refuses with that finding (loud, alerting) | `backup_self_check` | NOT FIXED (documented) |
| PRB-75 | A | Low | Backup login can still CONNECT to databases that keep PostgreSQL's default PUBLIC CONNECT (e.g. `postgres`); data there is denied, catalogs readable | measured | `pg_hba.conf` per-database restriction in hosting | — | BLOCKED (hosting) |
| PRB-53 | E | Medium | DB / Redis TLS and Redis AUTH not required by the templates | `deploy/*.env.prod.example` | `sslmode=verify-full`, Redis ACL / private network in hosting | — | BLOCKED |
| PRB-60 | Deploy | Medium | No release preflight; a release could start against an un-migrated schema or with an owner credential | — | `ops/preflight.py`; verify-mode start-up | `test_the_preflight_passes_…` | **FIXED** |

---

## C. Architecture and security evidence

### C.1 Database ownership and roles

See [`ops/README.md` §1](../../ops/README.md#1-database-roles) for the model and the service → role
map, and [`SECURITY_ASSESSMENT_READINESS.md` §4](SECURITY_ASSESSMENT_READINESS.md#4-database-role-and-privilege-matrix-verified-on-postgresql-1424)
for the verified privilege matrix. Enforcement points, in depth:

1. **Provisioning / grants** (`ops/db/privileges.py provision`, `apply_grants`): ownership, PUBLIC revokes,
   explicit grants, append-only revokes, default privileges for future objects.
2. **Audit** (`python -m PE.ops.db audit`, run by `db_migrate` after every change): ≈20 classes of
   deviation from the model, read from catalogs and effective privileges.
3. **Start-up self-check** (`runtime_self_check`, role-name agnostic): the API, the authority process and
   every Celery worker refuse to serve with a credential that could own, create, alter, truncate,
   trigger, reference, assume an owner, or update / delete append-only rows.
4. **The guards themselves** (triggers) — unchanged, now binding every serving credential.

### C.2 Monitoring and alerting

```
 services ──/health, /health/ready, /health/authority──▶  probe (outside the services, every 30 s)
 Celery beat ─monitoring.heartbeat─▶ worker ─▶ Redis key ──▶  probe (age ≤ 300 s), queue LLEN
 pg_backup ─▶ latest.json ─────────────────────────────────▶  probe (status ok, age ≤ 5400 s)
                                         probe ── 2 consecutive failures ──▶ webhook(s) FIRING / RESOLVED
 Weespas /metrics (bearer) ──▶ Prometheus (hosting)     JSON logs + request_id ──▶ log pipeline (hosting)
```

### C.3 Backup and recovery

```
 weespas_backup (SELECT on its own DB only; BYPASSRLS; §K) ─ credential self-check ─▶ REPEATABLE READ,
                                   row_security=off snapshot ─▶ counts + revision + recovery point + LO / sequence state
                                   └ pg_dump --snapshot ─▶ pg_restore --list ─▶ gpg AES-256 ─▶ manifest (sha256 ×2)
                                                                         └▶ BACKUP_OFFSITE_CMD (hosting)
 drill: checksum → decrypt → checksum → provision roles → pg_restore --single-transaction → audit
        → row counts / revision → app start (verify, runtime role) + /health/ready + integrity checks
```

### C.4 Deployment and recovery safety model

back up → migrate (own credential, transactional, audited) → preflight in the new serving environment →
roll processes (each verifies at start-up) → audit. A serving process can never change the schema; a
migration can never run as a serving credential; a restore can never overwrite an existing database
or the source cluster. Rollback: Alembic downgrade with the migration credential, or restore.

---

## D. Measurable verification report

| Metric | Target | Actual result | Environment | Evidence | Status |
|---|---|---|---|---|---|
| Production runtime DB consumers on restricted credentials | 100 % | 6 / 6 identified consumers (API, authority, workers/beat, operator DML scripts, Commerce API, Commerce sweeper) mapped to runtime roles; enforced at start-up for API, authority, workers, Commerce | local PG 14 | `ops/README.md` §1; start-up tests | **VERIFIED** (configuration in hosting BLOCKED) |
| Runtime accounts owning protected objects | 0 | 0 (audit + `_owned_anything` per role) | local PG 14 | `test_an_installed_database_complies_with_the_model` | **VERIFIED** |
| Runtime accounts with a path to owner / migrator / superuser | 0 | 0 (`pg_has_role` MEMBER false for all 4 × 3 targets) | local PG 14 | same test | **VERIFIED** |
| Prohibited operations rejected | 100 % | 364 / 364 Weespas (91 operations × 4 credentials) + 54 / 54 Commerce (27 × 2), each with the expected SQLSTATE; 12 / 12 self-GRANT attempts without effect | local PG 14 | `test_a_non_owner_credential_cannot`, commerce matrix | **VERIFIED** |
| Legitimate workflows under runtime credentials | 100 % | Commerce PG suite 932 / 932 as `commerce_app` (20 dev-seeder tests as owner by design); 47 / 47 browser journeys under the model; Weespas workflow + boot tests pass | local | §E | **VERIFIED** |
| Protected tables keeping their safeguards | 100 % | 4 / 4 Weespas guards present, enabled, owner-owned after install, upgrade, restore; 2 / 2 Commerce append-only by privilege | local PG 14 | audit, restore drill | **VERIFIED** |
| Critical components in the monitoring inventory | 100 % | 9 / 9 (Weespas API, authority, workers+beat, Commerce API, InSAR read API, PostgreSQL ×2, Redis, backups) in `probe.example.json` | config | `ops/monitoring/probe.example.json` | **VERIFIED** (as inventory) |
| Critical components with working health + failure visibility | 100 % | readiness verified for Weespas API, authority, Commerce; Celery via heartbeat; backups via status; InSAR via existing `/health*` | local | tests | **VERIFIED** locally |
| Critical alerts tested through the notification path | 100 % | 6 / 6 delivered to a local webhook (API killed ×3, Redis killed ×3) | local | `dev/e2e/alert_drill.py` | **VERIFIED locally**; hosted destinations **BLOCKED** |
| Alert detection + delivery time | ≤ 5 min | 58.0–59.0 s (median 58.0 s; bound 65 s at 30 s × 2 failures + 5 s timeout); RESOLVED 30.0 s after recovery | local | alert drill | **VERIFIED locally** |
| Metric freshness | ≤ 60 s | probe cycle 30 s; `/metrics` computed at scrape time (pool gauges live) | local | design + tests | **VERIFIED locally**; scrape interval BLOCKED |
| Secret / token leakage in application logs | 0 | 0 of 7 credential forms after redaction (incl. exception text); 0 of the browser run's one-time codes in the API log (existing scan) | local | `test_credentials_never_reach_the_log_output`; e2e log scan | **VERIFIED** (for the tested forms) |
| Critical incidents without a runbook | 0 | 0 of 9 alert / refusal types | docs | `ops/RUNBOOKS.md` | **VERIFIED** |
| Monthly availability | ≥ 99.5 % (proposed SLO) | not measurable: no production traffic | — | — | **BLOCKED** |
| RPO | ≤ 1 h | hourly schedule → worst case 1 h + dump time (8.1 s at 463 MB); recovery point = snapshot timestamp (rows written after it absent after restore: tested). With WAL archiving: seconds (mechanism verified) | local | `test_a_full_restore_drill…`, PITR test | **VERIFIED as mechanism**; schedule in hosting **BLOCKED** |
| RTO | ≤ 4 h | 4.3 s (test data), 8.1 s (Commerce, settled sale), **23.1 s for a 463 MB / 2 M-row database** (pg_restore 17.5 s ≈ 26 MB/s on this laptop) | local | drills | **VERIFIED at local scale**; production size **NOT VERIFIED** |
| Max age of a recoverable backup | ≤ 1 h | alert threshold 5400 s on the snapshot time; schedule not deployed | local | probe test | **BLOCKED** (scheduling) |
| End-to-end restore drills | ≥ 1 | 3 Weespas (test data) + 1 Commerce + 1 scaled; each passes artifacts, provision, restore, audit, data, app | local | §E | **VERIFIED** |
| Backup integrity verification | 100 % of restore artifacts | 100 % (ciphertext + clear SHA-256, `pg_restore --list`, row counts, revision, app integrity); tampered and wrong-passphrase artifacts refused | local | tests | **VERIFIED** |
| Recovery scenarios documented | 100 % | backup, restore, PITR, failed migration, credential rotation, legacy cut-over, guard tampering | docs | `ops/README.md`, `RUNBOOKS.md` | **VERIFIED** |
| Critical workflows with automated regression | 100 % or justified | all listed in §E; cross-service stacks under the model not converted (PRB-10) | CI | §E | **VERIFIED** with one documented gap |
| Release / PR CI jobs pass before RC | 100 % | PR tier 11 / 11 + gate PASSED (`pr-20261106T233035Z`, 5 162 / 5 162 tests); the preceding run FAILED on 5 defects of this change, all fixed (§E.2); release tier not re-run | local | `.ci-work/verify/` | **VERIFIED** (PR tier, local); release tier NOT VERIFIED; hosted **BLOCKED** |
| Skipped critical security tests | 0 | 0 (skip guard; allowlist unchanged) | local | pe-guard output | **VERIFIED** |
| Unexplained test-floor reductions | 0 | 0 (floors only raised: §E) | — | `ci/baselines/test-floors.json` | **VERIFIED** |
| DB privilege / append-only negative tests on real PostgreSQL | 100 % | 100 % (none on SQLite) | local PG 14 | test files | **VERIFIED** |
| New critical tests, 3 consecutive focused runs | 3 / 3 | 3 / 3 (391 + 19 + 126 tests each run, 0 failures, 0 retries) | local | §E.3 | **VERIFIED** |
| P95 regression of new request-path instrumentation | ≤ 5 % | `/auth/me` c1 +5.7 %, c8 +4.8 %; `/health` −8.4 % / +3.1 % — within-variant spread larger than the effect; deterministic cost 69 µs/request | local | `dev/bench/RESULTS.md` appendix | **NOT VERIFIED** |
| Throughput regression | ≤ 5 % | −2.0 % / −6.4 % (`/auth/me` c1 / c8), +1.8 % / −6.2 % (`/health`) — same caveat | local | same | **NOT VERIFIED** |
| New application errors / pool failures from the changes | 0 | 0 in every benchmark run and every suite | local | same | **VERIFIED** |
| Unresolved Critical findings at release decision | 0 | 1 (PRB-51, pre-existing advisories) | — | §B | **NOT MET** |
| Unresolved High without risk exception | 0 | PRB-21 hosted / PRB-32 / PRB-41 / PRB-50 (BLOCKED) | — | §B | **NOT MET** (blocked items) |

---

## E. Test and automation evidence

PostgreSQL 14.24 (throwaway `initdb` clusters, `fsync=off`), PostGIS 3.2, Redis 6.0.16, Python 3.10.12,
gpg 2.2. Commands are the CI scripts (`ci/README.md`).

### E.1 New and changed suites (focused runs during development)

| Suite / file | Command | Tests | Result |
|---|---|---:|---|
| `weespas/tests/postgres/test_privilege_separation.py` | `ci/test-backend.sh weespas-postgres tests/postgres/test_privilege_separation.py` | 384 | 384 passed, 0 skipped (≈90 s) |
| `weespas/tests/postgres/test_backup_restore.py` | `… tests/postgres/test_backup_restore.py` | 7 | 7 passed (≈24 s) |
| `weespas/tests/test_ops_monitoring.py` | `ci/test-backend.sh weespas tests/test_ops_monitoring.py` | 18 | 18 passed |
| `commerce/tests/test_privilege_separation_postgres.py` | commerce PostgreSQL pass | 62 | 62 passed |
| Commerce pass 2 as `commerce_app` | `COMMERCE_TEST_DB=postgres` | 952 | 952 passed (first run as runtime role: 932 passed, 20 failed — all the dev WeesStock seeder, which rewrites receipts; marked `db_owner` with justification) |
| Browser PR tier under the role model | `ci/test-e2e.sh pr` | 47 | 47 passed first time, 0 skips (6.7 min) |

Defects found by the new tests and fixed during development: the backup role was created NOINHERIT and
could not use `pg_read_all_data` (backup test); a Redis URL with an empty user name was not redacted
(redaction test); two catalogue / manifest identifiers were interpolated into SQL without quoting
(bandit B608 — fixed with driver identifier quoting); the alert drill first imported a sibling `PE/`
checkout (the hazard the CI guard exists for — fixed with its own import root).

### E.2 Full PR tier, clean snapshot (`ci/verify.sh pr`: full-history clone of `fc2eeea` + this tree)

**Run 1 — `pr-20261106T225850Z`: gate FAILED** (recorded, not retried away). 6 / 11 jobs succeeded
(dependencies, weespas-postgres 450 / 450, insar, mobility, both frontends, browser-e2e 47 / 47 under the
role model). The five failures were defects of this change, each fixed and re-run:

| Job | Failure | Cause | Fix |
|---|---|---|---|
| static | bandit B101 new in `dev/bench/observability_overhead.py` | an `assert` added after the last SAST run | explicit check + `SystemExit` |
| secrets | gitleaks: 3 findings in `test_ops_monitoring.py` | synthetic JWT / secret literals in the redaction test | values built at run time (scanner config untouched) |
| weespas | 3 failed: two start-up tests, route-coverage table | the `auth_redis` fixture patches `app_env=production` → verify mode on the SQLite suite; `/health/ready`, `/metrics` unclassified | fixture also declares `database_schema_startup="create"`; routes classified (public probe / service-authenticated) |
| commerce | route-coverage test, both passes | `/health/ready` unclassified | classified as a public probe |

**Run 2 — `pr-20261106T233035Z`, final tree: gate PASSED, 11 / 11 jobs**, serial wall time 2 808 s.

| Suite | Engine | Executed | Passed | Failed | Skipped | Floor |
|---|---|---:|---:|---:|---:|---:|
| weespas | SQLite + real Redis | 787 | 787 | 0 | 0 | 787 (was 769) |
| weespas-postgres | PostgreSQL 14.24, Redis, git history, gpg | 450 | 450 | 0 | 0 | 450 (was 59) |
| commerce (pass 1) | SQLite + Redis + PostGIS suites | 1 018 | 1 018 | 0 | 0 | 1 018 (was 956) |
| commerce-postgres (pass 2) | PostgreSQL + PostGIS **as `commerce_app`** | 1 014 | 1 014 | 0 | 0 | 1 014 (was 952) |
| insar | DuckDB + Redis | 234 | 234 | 0 | 0 | 234 |
| mobility | Redis | 19 | 19 | 0 | 0 | 19 |
| weespas-frontend-unit | vitest | 1 593 | 1 593 | 0 | 0 | 1 593 |
| e2e-pr | Chromium, full stack **under the role model** | 47 | 47 (first time) | 0 | 0 | 47 |
| **Total** | | **5 162** | **5 162** | **0** | **0** | |

Plus: bandit 200 / 200 and ruff 0 / 0 against their baselines (0 new; `ops/` now scanned), 9 config
checks, actionlint + gate parity, gitleaks history + tree 0 findings, OSV 133 known / 0 new, 5 locked
Python environments, 0 of 39 issued one-time codes in the API log. Floors were only raised, each to the
measured count; the skip allowlist is unchanged. Hosted execution: **BLOCKED / NOT VERIFIED** (as before).

### E.3 Repeatability of the new critical tests (final tree, no retries, fresh clusters each run)

| Set | Command | Run 1 | Run 2 | Run 3 |
|---|---|---|---|---|
| privilege separation + backup / restore / PITR | `ci/test-backend.sh weespas-postgres tests/postgres/test_privilege_separation.py tests/postgres/test_backup_restore.py` | 391 / 391, 137 s | 391 / 391, 138 s | 391 / 391, 119 s |
| monitoring + route coverage | `ci/test-backend.sh weespas tests/test_ops_monitoring.py tests/test_authority_coverage.py` | 19 / 19, 10 s | 19 / 19, 10 s | 19 / 19, 8 s |
| Commerce privilege model + drill + coverage (both passes) | `ci/test-backend.sh commerce tests/test_privilege_separation_postgres.py tests/test_authority_coverage.py` | 63 + 63, 102 s | 63 + 63, 101 s | 63 + 63, 53 s |

0 failures, 0 skips, 0 flaky tests observed. (The whole Commerce PostgreSQL pass and the browser suite
under the role model also passed in the two clean-snapshot runs of E.2 — browser in both.)

### E.4 Ran locally vs. requires hosting

Ran locally: every row above, the alert drill, both benchmarks, the scaled drill. Requires hosting:
GitHub Actions execution of the tiers, alert delivery to real destinations, off-host backup upload and
lifecycle, WAL archiving to object storage, a restore drill on production-sized data on production-class
hardware, a deployment / rollback rehearsal, metrics scraping and log pipeline.

---

## F. Performance report

**Reused (not repeated):** `dev/bench/RESULTS.md` §0–15 and the M3 appendix — capacity, authorization
latency, revocation under load, outage recovery. The role separation does not change any statement the
request paths execute (only which role executes them); start-up verification runs once per process;
backups and drills run in their own processes — none of these was re-benchmarked.

**New measurement (one change on every request):** the request-correlation / metrics middleware and the
JSON access record — `dev/bench/RESULTS.md`, appendix "Production Readiness Baseline". In-process A/B,
same app and data, 3 × 3 000 requests per variant and concurrency, interleaved. Deterministic cost
69 µs / request (after two optimizations found by this measurement; 115–146 µs before). Against the
budgets: 0 new errors (met); P95 and throughput **NOT VERIFIED** — two of eight indicators nominally
beyond 5 % (`/auth/me` c1 P95 +5.7 %, c8 throughput −6.4 %) with run-to-run spread larger than the
differences on this shared laptop. Needed: a dedicated quiet host or ≥ 10 runs per variant.

**Backup / restore resource use** (scaled drill, 463 MB database): backup 10.9 s wall (dump 8.1 s, encrypt
2.2 s; 67 MB custom-format dump → 57.5 MB encrypted); restore 17.5 s; the backup runs in a REPEATABLE
READ READ ONLY transaction on its own connection (no table locks beyond ACCESS SHARE). Its effect on
concurrent request latency was **not measured** (NOT VERIFIED).

**Hosting-dependent:** every capacity and latency figure for production hardware and networks remains as
`RESULTS.md` §9–13 state it.

---

## G. Recovery and deployment instructions

[`ops/README.md`](../../ops/README.md): §2.1 fresh install, §2.2 moving an existing database into the
model, §2.3 every deployment, §2.4 credential rotation, §3.2 backup / restore / PITR, §4 monitoring setup.
[`ops/RUNBOOKS.md`](../../ops/RUNBOOKS.md): alert and refusal runbooks, real recovery.

---

## H. Independent security assessment readiness

[`SECURITY_ASSESSMENT_READINESS.md`](SECURITY_ASSESSMENT_READINESS.md): inventory, threat model,
attack surface, privilege matrix, evidence, unresolved findings, proposed scope and access, remediation
template. **BLOCKED — INDEPENDENT ASSESSMENT NOT YET PERFORMED.** The review behind this report is
INTERNAL.

---

## I. Outstanding production-readiness checklist

**Completed locally**
- [x] Role separation, provisioning / adoption, grants, default privileges, audit, start-up self-check (both services)
- [x] Verify-only production start-up; migration tools fail closed; deployment preflight
- [x] Privilege matrix, workflows under runtime roles, fresh install, upgrade, future objects — real PostgreSQL, PR tier
- [x] Readiness endpoints, metrics, structured redacted logs, request ids, Celery heartbeat / failures / backlog
- [x] Probe + webhook alerting; alert drill 6 / 6 in ≤ 59 s
- [x] Encrypted, verified backups; isolated restore drills with application checks; PITR mechanism
- [x] Runbooks, operations manual, assessment package

**Implemented but not verified in hosting**
- [ ] Alert delivery to real destinations (Slack / PagerDuty / SMS) and an external uptime monitor
- [ ] Prometheus scrape + log pipeline; multi-worker metrics aggregation
- [ ] Hourly backup schedule, off-host storage + lifecycle retention, WAL archiving
- [ ] Restore drill on production-sized data and hardware (RTO at scale)
- [ ] Provisioning with real secrets from the secret store; TLS to PostgreSQL / Redis
- [ ] Hosted CI runs of all tiers; deployment + rollback rehearsal

**Requires an independent external party**
- [ ] Independent security assessment (scope in the readiness package)
- [ ] Legal confirmation of retention periods (payments, audit chain, personal data in backups)

**Remaining remediation**
- [ ] PRB-51 dependency advisories (12 critical, 63 high) — upgrade or documented disposition
- [ ] PRB-09 user deletion vs. ledger retention policy
- [ ] PRB-10 cross-service stacks under the role model; PRB-04b Commerce trigger guards; PRB-07b signed manifests; PRB-08 legacy DDL scripts; PRB-25 Commerce metrics
- [ ] Middleware regression budget on a quiet host

**Release blockers**
- PRB-51 (Critical, pre-existing), PRB-50 (assessment), PRB-41 (off-host backups / WAL), PRB-32 (hosted CI
  + branch protection), hosted alert delivery (PRB-21 hosted part), PRB-53 (transport security), and
  production configuration of the role model (runtime credentials in the secret store).

---

## J. Milestone decision

* **Locally achievable Production Readiness Baseline scope: COMPLETE.** Every Category A item is
  implemented and verified on real PostgreSQL with automated tests in the PR tier, with two items
  honestly reported NOT VERIFIED rather than passed (the middleware regression budget, production-scale
  RTO).
* **InSAR 1.0 development can proceed.** New InSAR work inherits the model: any new table is created by
  a migration as the owner and receives runtime grants by default privilege; a new append-only table
  must be added to `RoleModel.append_only`.
* **Hosting-dependent requirements that stay open:** alert destinations and uptime, metrics / log
  pipelines, backup scheduling + off-host storage + WAL archiving, production-scale restore drill,
  secrets + TLS, hosted CI and deployment rehearsal, availability SLO measurement.
* **Critical / High risks that prevent a production release today:** PRB-51 (12 critical + 63 high
  pre-existing dependency advisories), PRB-50 (no independent assessment), PRB-41 (no off-host backups),
  PRB-32 (CI not enforced), and the hosted alerting path. **Weespas is not production-ready and has not
  been independently assessed.**

---

## K. Backup credential least-privilege hardening (from `c3493b4`, 2026-11-07)

Full verification record: [`ci/VERIFICATION.md`](../../ci/VERIFICATION.md), "Backup credential
hardening". Model and procedures: [`ops/README.md` §1.1, §2.3a](../../ops/README.md).

**Reproduced before the change** (baseline code, throwaway PostgreSQL 14.24 cluster, real role names):
`weespas_backup` (member of `pg_read_all_data`) returned `tenant-secret` from an unprovisioned
database, `postgres-db-secret` from the `postgres` database, and `commerce-A,commerce-B,commerce-C`
from Commerce as soon as CONNECT was granted; `pg_dump` as it exited 1 on an RLS table ("query would be
affected by row-level security policy") and on an owner-owned large object ("permission denied for
large object"); and it could `lo_from_bytea` a large object it then owned.

**Model now:** member of no role, NOINHERIT, BYPASSRLS, SELECT on its own database's tables / views /
sequences / large objects, USAGE on `public`, CONNECT on its own database; default privileges of the
owner role for future tables and sequences; no write, grant option, ownership, CREATE, TEMP, LO
creation. `pg_backup` checks all of it before every dump.

| Requirement | Target | Result | Status |
|---|---|---|---|
| `pg_read_all_data` / `pg_write_all_data` / server-file / `pg_maintain` memberships | 0 | 0 direct, 0 indirect (both identities; `pg_has_role` MEMBER and USAGE false) | **VERIFIED** |
| SUPERUSER / CREATEDB / CREATEROLE / REPLICATION | disabled | disabled (both) | **VERIFIED** |
| Connection to own database | 100 % | 100 % (both) | **VERIFIED** |
| Unauthorized cross-database reads | 0 | 0 rows in every attempt: other service's DB refused at connect; with CONNECT granted by mistake 6 / 6 reads 42501 per direction; default-PUBLIC-CONNECT databases 4 / 4 reads 42501. Control with the old membership: 3 / 3 rows exposed | **VERIFIED** |
| Own tables / sequences readable | 100 % | 100 % (every non-extension table and sequence) | **VERIFIED** |
| INSERT / UPDATE / DELETE / TRUNCATE | 100 % denied | 100 % (42501), rows unchanged; plus nextval, setval, LO write / unlink / create, DDL, trigger / RLS / policy changes, ownership, GRANT, role / database creation — 27 (Commerce) / 31 (Weespas) statements | **VERIFIED** |
| Objects owned by backup | 0 | 0 (databases, schemas, relations, functions, types, large objects) | **VERIFIED** |
| Schema CREATE, GRANT OPTION | denied, 0 | denied, 0 | **VERIFIED** |
| REFERENCES / TRIGGER | 0 | 0 (MAINTAIN: PostgreSQL 17+ only, checked when present; NOT APPLICABLE on 14) | **VERIFIED** |
| Future tables / sequences | 100 % | 100 % (Weespas and real Commerce schema; created by migrator → SET ROLE owner; read with no further GRANT; in the backup and the restore) | **VERIFIED** |
| RLS completeness | all rows | 2 / 2 RLS rows (FORCE RLS) dumped and restored; app credential sees 1 / 2 before and after; policies equal | **VERIFIED** (neither real schema uses RLS: catalog evidence) |
| Large objects | exact bytes | 1.5 MiB payload: length and SHA-256 equal after restore; read-only for the backup | **VERIFIED** (neither application creates any: code + catalog evidence) |
| Restore agreement | 100 % | 100 %: rows, values, sequence state, LO, policies, RLS flags, constraints, indexes, relation list | **VERIFIED** |
| Provisioning idempotency (upgrade) | 2 / 2 | 2 / 2, identical effective privileges; data, triggers, runtime grants, unrelated role unchanged | **VERIFIED** |
| Restore duration budget | ≤ 110 % | 98.9 % (7 pairs), 90.6 % (15 pairs) | **MET** |
| Backup duration budget | ≤ 110 % | 112.9 % (7 pairs), 90.7 % (15 pairs); noise > effect; fixed overhead ≤ 0.5 s | **NOT VERIFIED** |
| PostgreSQL versions | oldest + current supported | 14.24 only (the project declares and CI pins 14; no other major installed) | 14 **VERIFIED**; others **NOT VERIFIED** |
