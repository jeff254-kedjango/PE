# PostgreSQL production readiness — remediation and verification report

Baseline: `92fe7d6` ("feat: improve InSAR memory admission and validation"; `c3493b4`, the Production
Readiness Baseline, is an ancestor). Everything below is the **uncommitted working tree** on top of it,
written and measured on **2026-11-09**. Nothing was committed, staged, pushed or deployed.

**The observed Windows PostgreSQL 18.3 instance (`commercial`, `weespas`, `fastapi_db`,
`django_tester`) was not connected to, read, modified, backed up or restored at any point.** Its
properties quoted here are the evidence supplied with the task, not new observations. Every
database test ran against disposable clusters created by `initdb` in private temporary directories
(loopback / private socket only) and removed afterwards; all data is synthetic.

Status vocabulary: **PASS** (verified here, evidence named) · **FAIL** · **BLOCKED** (needs something
outside this environment) · **NOT VERIFIED** (not established; never counted as passing) ·
**NOT APPLICABLE**.

> **Follow-up (§10, same date):** corrections on top of the committed `3a5916a` — pg_hba `samehost`
> classification, CA-file usability, complete backup-set verification (real `pg_restore --list`),
> manifest path safety, bounded tool timeouts, and **real TLS handshakes**. Rows of §5 that §10
> supersedes are marked there.

Companion documents: [`ops/README.md`](../../ops/README.md) (procedures; §1.2, §1.3, §2.2a, §3.2, §3.2a
are new), [`ops/RUNBOOKS.md`](../../ops/RUNBOOKS.md) (new "database remediation checks" table),
[`REPORT.md`](REPORT.md) (the earlier baseline report).

---

## 1. Test environment

| Item | Value |
|---|---|
| Host | WSL2 Ubuntu 22.04.5 amd64, Intel i7-8665U (4C/8T), Python 3.10.12 |
| PostgreSQL **server** used for every runtime test | **14.24** (Ubuntu), PostGIS 3.2, pg_trgm 1.6 — the only server binaries installed |
| PostgreSQL 18 | **client tools only** (18.6: `pg_dump`, `pg_restore`, `psql`; no `initdb` / `postgres`) |
| Libraries | SQLAlchemy 2.0.23, Alembic 1.20.1, psycopg2 2.9.9, GnuPG 2.2.27, redis-server (private instances) |
| Clusters | created per test session by the repository's harness (`weespas/tests/postgres/conftest.py`, `ci/lib.sh pe_start_pg`), `listen_addresses=127.0.0.1`, private socket dir, trust auth, removed after |
| Benchmark server settings | `shared_buffers=128MB`, `work_mem=4MB`, `fsync=on`, `synchronous_commit=on`, `max_connections=100` |

**PostgreSQL 18 server execution is NOT VERIFIED.** No PostgreSQL 18 server binaries exist on this
host, installing packages was out of scope, and Docker / systemd are unavailable. All server-side
evidence below is from **PostgreSQL 14.24**, which is inside the code's supported range (`provision`
requires ≥ 14). Reproduce on PostgreSQL 18 (§9).

---

## 2. Findings, corrections and evidence

Each finding: severity · root cause · code locations · correction · tests · before → after.

### A1 — A superuser could be treated as an ordinary legacy application role (CRITICAL)

* **Root cause.** `provision(..., legacy_roles=…)` only validated the *name* of a legacy role. The
  inspected databases are owned by `postgres`, a superuser; `--legacy-role postgres` would have been
  accepted: `postgres` "kept READWRITE grants" that do not bind a superuser, was "revoked" from the
  owner role, and `retire-legacy` would later report it retired while it kept every privilege.
* **Code.** `ops/db/privileges.py` (`legacy_role_findings`, `require_safe_legacy_roles`,
  `UnsafeLegacyRole`; called first in `provision`, `apply_grants`, `retire_legacy`),
  `ops/db/__main__.py`.
* **Correction.** A gate that runs **before any statement that changes anything** and refuses: a
  superuser; CREATEROLE / CREATEDB / REPLICATION / BYPASSRLS; the bootstrap superuser (oid 10); a role
  that can `SET ROLE` (membership, transitively) to any role with those attributes; a member of
  `pg_read_all_data` / `pg_write_all_data` / `pg_maintain` / server-file roles; a model role or a member
  of one; the provisioning role itself; reserved `pg_*` names; non-existent roles; invalid names.
* **Tests (PG 14).** `weespas/tests/postgres/test_provisioning_safety.py`:
  `test_provision_with_legacy_role_postgres_is_refused_before_any_change` — in a cluster where a
  superuser named `postgres` owns a database (the observed shape), `provision(legacy_roles=["postgres"])`
  raises `UnsafeLegacyRole("… postgres has SUPERUSER …")`; **statement capture shows not one
  CREATE / ALTER / GRANT / REVOKE / DROP was sent** (not merely rolled back); the catalog snapshot
  (roles, memberships, database / schema / relation owners and ACLs, default ACLs) is identical; the
  CLI exits 2 the same way; `retire-legacy --legacy-role postgres` is refused too; provisioning without
  the unsafe role then succeeds and re-owns every object. `test_other_unsafe_legacy_roles_are_refused`
  — 12 further unsafe kinds, each refused with ownership and ACLs unchanged.
* **Before → after.** Accepted silently → refused before any change (exit 2, reason printed).

### A2 — Privileged operations did not confirm the target database (HIGH)

* **Root cause.** `provision` / `retire-legacy` acted on whatever database `PE_DB_ADMIN_URL` pointed
  at. With development examples pointing at `commercial`, a mis-set URL would re-own the wrong database.
* **Code.** `ops/db/privileges.py` (`target_identity`, `confirm_target`, `TargetMismatch`),
  `ops/db/__main__.py` (`--database`, `--system-identifier`), `weespas/scripts/db_migrate.py`
  (`--database`, required by `adopt-legacy`).
* **Correction.** `provision` and `retire-legacy` **require** `--database NAME`; the connection's
  `current_database()` must equal it, must not be a system database, and (optionally) the cluster's
  `system_identifier` must match `--system-identifier`. The target identity (database, server address,
  port, version, cluster id — no credential) is printed before acting. Nothing is inferred from names.
* **Tests.** `test_privileged_commands_require_the_confirmed_target` (missing flag, wrong database
  `commercial`, wrong cluster id, system database — all exit 2, catalog unchanged; `audit` checks a
  given `--database` too); `test_legacy_adoption.py::test_unknown_or_unintended_targets_are_refused`.
* **Updated callers.** `weespas-frontend/e2e/run-auth-e2e.sh`, `dev/bench/backup_credential_bench.py`
  (current tree only), `ci/README.md`, `ops/README.md`.

### A3 — Audit gaps in the role / privilege model (MEDIUM)

* **Root cause.** `audit()` did not check PUBLIC's database CONNECT / TEMPORARY or schema USAGE
  (only schema CREATE), INHERIT on runtime / backup roles, memberships *in* model roles, default
  privileges granted to PUBLIC or to roles outside the model (or extra rights such as TRUNCATE for the
  runtime roles were only partly covered and not reset by `apply_grants`), required extensions, or the
  *shape* of guard triggers (a guard re-created as `BEFORE DELETE` only passed). The runtime self-check
  did not report TEMPORARY.
* **Code.** `ops/db/privileges.py` (`Guard.tgtype`, `_public_findings`,
  `_inherit_and_membership_findings`, `_default_privilege_grantee_findings`, `extension_findings`,
  `runtime_self_check` TEMP check, `apply_grants` default-privilege reset).
* **Tests.** `test_provisioning_safety.py::test_the_role_model_has_exactly_the_required_roles_and_attributes`
  (both services: **6 Weespas / 4 Commerce roles**; attributes, NOINHERIT, BYPASSRLS only on backup,
  owner NOLOGIN, **the only membership is migrator → owner**, only the migrator reaches the owner,
  default privileges give a future table exactly S/I/U/D to read-write roles and SELECT to read-only /
  backup, required extensions present, audit clean);
  `test_the_audit_detects_policy_drift_and_provisioning_repairs_it` (8 induced drifts each reported,
  provisioning repairs them, audit clean again); `test_a_guard_recreated_on_fewer_events_is_reported`
  (audit and the runtime self-check). Pre-existing matrices still pass: Weespas 91 prohibited
  operations × {app, worker, authority, backup}; Commerce 27 × {app, backup}.

### B1 — The migration history cannot upgrade a pre-baseline legacy database (CRITICAL)

* **Root cause (analysis).** Revision `25fdd2cab350` is empty: it *assumes* the legacy schema the
  initial import's `create_all` built — **17 tables** with every column of those models. A comparison of
  the `c6d44bd` (initial import) models with the current ones shows that, since then, legacy tables
  changed **only** through migrations (`users.auth_epoch`, `users.phone_verified_at`), so this
  baseline contract is exactly defined: current models minus what post-baseline revisions create or
  add. The observed `commercial` database has **9 of the 17 tables** and its `users` lacks the five
  `pending_*` columns (introduced, with seven `notify_*` / preference columns, by the hand-run
  `add_profile_fields.py`). On such a database the chain fails *before* `c9d0e1f2a3b4`:
  `b2c3d4e5f6a7` adds a foreign key to the missing `user_sessions`. The `c9d0e1f2a3b4` defect named in
  the task is real and is the next failure point. No revision adds the `pending_*` columns.
* **Why no revision was rewritten.** Inserting a repair revision *before* `c9d0e1f2a3b4` would change
  its `down_revision`, i.e. rewrite applied history; a repair *after* it is never reached. Any DDL change
  to `c9d0e1f2a3b4` would make databases that already applied it differ from new ones.
* **Correction.**
  1. **`db_migrate adopt-legacy --database NAME`** (`weespas/scripts/legacy_adoption.py`,
     `weespas/scripts/db_migrate.py`): an explicit, separate transition that runs before the history,
     in **one transaction**: a read-only plan (refuses: already under Alembic; post-baseline tables or
     columns present without a stamp; core tables absent; incompatible column types; a NOT NULL column
     without a default) → create the missing baseline tables and add the missing baseline columns with
     the models' types and defaults (additive only; the same values `add_profile_fields.py` used) →
     `stamp 25fdd2cab350` → `upgrade head` (Alembic joins the same connection: `migrations/env.py`
     `config.attributes["connection"]`) → **verification** (per-table SHA-256 fingerprints of every
     pre-existing row and non-secret column, before vs after; OTP scrub counted before and verified
     after; revision = head; full schema comparison) → commit. Any failure rolls back everything.
  2. **`c9d0e1f2a3b4`**: a precondition only — if any `pending_*` column is missing it raises a clear
     error naming the columns and `adopt-legacy`, instead of `UndefinedColumn`; it now logs how many
     rows the scrub cleared. **DDL and data statements are unchanged**, so on every database where the
     revision could ever have succeeded (the columns exist) it behaves exactly as before; on the others
     it failed and rolled back before, and fails and rolls back now, with the cause. Revision id and
     `down_revision` unchanged.
  3. **`db_migrate upgrade`** checks the baseline contract first and refuses up front; it runs the
     chain on one connection in one transaction, with lock waits bounded (`MIGRATION_LOCK_TIMEOUT`,
     default `30s`; also applied in `env.py` for direct `alembic` use).
  4. `install` remains the fresh-install path (empty database: `create_all` + `stamp head`) and is
     unchanged; `upgrade` is for databases already under Alembic; `adopt-legacy` for pre-Alembic ones.
* **Synthetic fixture.** `weespas/tests/postgres/legacy_fixture.py`: the 9-table shape with the exact
  cardinalities **109 addresses, 10 agents, 8 contact submissions, 0 deletion requests, 109 properties,
  13 categories, 181 images, 213 videos, 14 users = 657 rows**; `users` without the 12
  `add_profile_fields` columns, `users.role` as `VARCHAR(20)` (as `add_roles.py` made it); valid
  relationships (7 foreign-key paths linking 109 + 100 + 109 + 181 + 213 + 3 + 6 rows); 3 users holding
  legacy OTP values. All values are generated (`example.invalid`, `+254700000xxx`, `synthetic-hash-…`).
  *Only the absence of the five `pending_*` columns is evidence; the rest of the column shape is
  inferred from the hand-run scripts.* A second, partially initialised variant (12 tables, `pending_*`
  present, `notify_*` absent) covers the "partially initialised but supported" path.
* **Tests (PG 14).** `weespas/tests/postgres/test_legacy_adoption.py` (10 tests):
  the fixture is what it claims (counts, 9 tables, `pending_*` absent, 0 orphans on every tested FK with
  non-zero link counts, no real data); the documented procedure fails on it and leaves the schema and
  data **identical** (tables, columns, constraints, indexes, triggers, enum types, fingerprints);
  `c9d0e1f2a3b4` names the missing columns and the remedy, and `db_migrate upgrade` refuses up front;
  **adoption in the production role model** (provision → migrator `SET ROLE` owner): reaches
  `e8f9a0b1c2d3`, **all 657 rows with the same ids and every original non-secret value**, all 7
  relationships intact, OTP values cleared on exactly the 3 rows (2 `otp_code`, 3 `otp_expires_at`),
  new columns with the documented defaults on all 14 users, 109 properties `pending`, **schema
  comparison 30 tables / 307 columns, 0 findings (100 % of the model metadata)**, privilege audit clean,
  guards present and owner-owned, the application's production `verify_database` passes as
  `weespas_app`, two consecutive `status` runs identical (exit 0), a second adoption refused with no
  change, `upgrade` a clean no-op; the partial variant adopts with its 3 sessions, 1 favourite and every
  original value preserved, and its `--dry-run` changes nothing; a failure inside the chain (a
  conflicting index makes `a1b2c3d4e5f6` fail after adoption DDL ran) **rolls back everything**; a lock
  held by another transaction makes adoption fail after `MIGRATION_LOCK_TIMEOUT=1s` and roll back;
  wrong / missing `--database`, an unknown intermediate state and an empty database are refused; an
  incompatible column type is refused, not converted; the contract lists equal what the migration files
  really create / add (parsed from the sources). Unit:
  `weespas/tests/test_db_readiness_unit.py::test_c9d0_*` (precondition refuses and changes nothing;
  scrub clears exactly `otp_code`, `otp_expires_at` and the pending change *with* a code hash, leaves a
  pending change without one, and logs the counts).
* **Before → after.** Legacy upgrade impossible (fails, rolls back) → one verified, atomic transition
  to `e8f9a0b1c2d3` with zero unintended changes.
* **Unresolved environment question (unchanged, not inferred).** Whether the production Weespas
  database is `commercial`, `weespas` (1 table, 26 rows, unrelated shape) or another remains
  **NOT VERIFIED**. The tooling requires the operator to name it.

### B2 — Weespas schema verification checked table existence only (HIGH)

* **Root cause.** `weespas/core/schema_check.schema_findings` used `to_regclass` per table; missing or
  mistyped columns were not detected (Commerce compared columns but not types).
* **Code.** `ops/db/schema_compare.py` (new, catalog-only, runnable by the runtime role);
  `weespas/core/schema_check.py`, `commerce/core/schema_check.py`.
* **Correction.** Both services compare **every model table and column** with the catalog and report
  missing tables, missing columns and type-family incompatibilities (width / time-zone differences
  inside a family are not findings — they exist on databases built by the hand-run scripts). Weespas
  also checks the Alembic revision (unchanged semantics); Commerce requires `postgis` **and** `pg_trgm`.
  A regression found during this work — SQLAlchemy's PostgreSQL implementation of `Float` is a
  `Numeric` subclass, which flagged 10 float columns — is fixed (declared types are classified) and
  pinned by a unit test.
* **Tests.** Adoption test asserts `tables_checked`/`columns_checked` equal the model totals; Commerce
  `test_db_readiness_postgres.py::test_both_extensions_are_required_and_verified` likewise; existing
  start-up refusal tests (unmigrated, unguarded, privileged credential) still pass.

### C — Integrity enforcement (Weespas guards, Commerce append-only)

* **State found.** Already strong (prior baseline): 4 Weespas guards, owner-owned functions,
  append-only privileges revoked from runtime roles, exhaustive prohibited-operation matrices run **as
  the restricted roles** (not the superuser).
* **Added.** Guard *shape* verification (A3); Commerce constraint verification
  (`test_transactional_records_carry_their_integrity_constraints`: `order_events → orders`,
  `UNIQUE(order_id, seq)`, `UNIQUE(row_hash)`, `receipts → orders / sellers / listings`,
  `UNIQUE(order_id)`, `UNIQUE(receipt_hash)`, all validated; `commerce_app` cannot drop them or disable
  triggers — 42501); default privileges cannot hand future tables extra rights (A3).

### D1 — Commerce extensions not enforced (MEDIUM)

* **Root cause.** `pg_trgm` was created best-effort at schema install and its absence was swallowed;
  verify mode checked only PostGIS.
* **Correction / tests.** Required in `schema_findings` and in `audit` (`extension_findings`);
  provisioning installs both as the superuser. `test_db_readiness_postgres.py`: both present → verified;
  `DROP EXTENSION pg_trgm` → production verify **refuses** and audit reports it → provision + apply
  restore it → verified; a database with neither → both reported. **Both extensions installed and
  verified in the test environment: PASS (PG 14 / PostGIS 3.2).**

### D2 — No TLS policy for database connections (HIGH)

* **Root cause.** Nothing required or verified TLS; libpq's default `sslmode=prefer` silently falls back
  to clear text; no CA configuration existed.
* **Code.** `ops/db/connection_security.py` (new); `weespas/core/config.py`, `weespas/core/database.py`,
  `commerce/core/config.py`, `commerce/core/database.py`; `deploy/weespas.env.prod.example`;
  `ops/db/__main__.py server-check`; `ops/preflight.py`.
* **Correction.** New settings `DATABASE_SSLMODE` / `DATABASE_SSLROOTCERT` (both services, every pool).
  In production a **remote** link must be `verify-full` with an explicit CA file (or `system`), else the
  settings refuse to load — no fallback. Loopback / unix-socket links are reported **NOT APPLICABLE**,
  not PASS. The preflight additionally confirms from `pg_stat_ssl` that the live session is encrypted
  and that `password_encryption` is SCRAM. `server-check` (provisioning credential) judges `ssl`,
  `password_encryption`, `listen_addresses`, every `pg_hba` rule (trust / md5 / password, non-`hostssl`
  remote rules, rules open to every address), `log_connections`, `log_disconnections` and
  payload-logging `log_statement`. Deployment guidance with a concrete `postgresql.conf` / `pg_hba.conf`
  is in `ops/README.md §1.3`.
* **Tests.** Unit: 16 policy / hba / settings / engine tests (remote without TLS, `require`,
  `verify-ca`, `prefer`, explicit override weaker than the URL, missing or non-existent CA, loopback /
  IPv6 / socket links, AUTHORITY URL, engines carry `sslmode`/`sslrootcert` on both pools).
  PG 14: `test_the_server_check_reports_this_test_cluster` (the throwaway cluster — ssl off, trust,
  logging off — is reported on every count and becomes preflight `server-hardening FAIL`); preflight
  `connection-tls` = NOT APPLICABLE on the loopback test link.
* **NOT VERIFIED.** An actual `verify-full` TLS handshake: the test clusters have no certificates and
  generating a CA was not part of the harness; a TLS test server is reproducible (§9).
* **Observed development weaknesses (evidence supplied, not re-inspected, not changed):** Windows
  instance `listen_addresses='*'`, `ssl=off`, disconnection logging off, connection logging not
  explicitly on; mitigated there only by loopback-only SCRAM `pg_hba` rules and a default-deny firewall
  without a 5432 rule. No claim is made about any production host.

### E — Backup and recovery (HIGH: restore failed in this environment)

* **Root causes.** (1) No client / server version check: with `PG_BIN` pointing at PostgreSQL 18 tools
  and a PostgreSQL 14 server, `pg_restore` 18 sent `SET transaction_timeout` and the restore failed
  half-way — **3 of the existing backup tests failed at baseline for exactly this reason**. (2) The
  drill interpolated `--target-db` into `CREATE DATABASE "…"`. (3) Pruning counted manifests, not valid
  sets, ran even after a failed off-host copy, and accepted `--keep-min 0`. (4) No independent
  post-encryption verification; the media archive was not covered by any verification. (5) The status
  did not distinguish "off-host not configured" from success and had no local/off-host split. (6) A
  failure after encryption could leave unverified artifacts; the media `.partial` clear-text archive was
  not removed on failure. (7) Passphrase file: only the mode was checked.
* **Code.** `ops/backup/pg_backup.py`, `ops/backup/pg_restore_drill.py`.
* **Corrections.** `pg_dump ≥ server` checked; tools resolved from `PG_BIN`, else the server's own
  `/usr/lib/postgresql/<major>/bin`, else `PATH`; manifest v2 records server / `pg_dump` majors,
  TOC entries, verify timing; the drill refuses — before creating anything — a target older than the
  source, a `pg_restore` that cannot read the archive, or one newer than the target. After encryption the
  file is decrypted again (streamed, no clear text on disk) and compared with the dump's SHA-256; the set
  is re-verified from disk (`verify_set`), including the media archive; `--verify-manifest` re-checks
  any set later. `latest.json`: `status` (`ok` only when a verified local set exists AND the off-host
  copy succeeded or is not required), `local`, `offsite` (`ok` / `not configured` / `failed: …`);
  `--require-offsite`. A failure removes every unverified artifact and all clear text. Pruning runs
  only after a fully successful run, counts only complete sets, never removes incomplete ones, and
  requires `--keep-min ≥ 1`. Passphrase file: regular file, not a symlink, owned by the running user,
  mode 0600, non-empty. Drill target names must be plain identifiers; `--status-file` feeds the
  preflight. Scheduling (systemd timer / cron + flock / Windows Task Scheduler) in `ops/README.md §3.2a`.
* **Test harness fix.** The PostgreSQL test session now pins `PG_BIN` to the clusters' own binaries
  (`conftest._client_tools_match_the_test_clusters`), as the subprocess helpers already did; the
  mismatched combination is tested explicitly instead (below). This does not weaken any assertion.
* **Tests (PG 14).** `weespas/tests/postgres/test_backup_hardening.py` (9): manifest records versions
  and every artifact verifies (CLI and API), tampered media detected, no clear text; off-host failure →
  `failed` with a valid local set kept and the probe alerting, working off-host copy byte-identical,
  `--require-offsite`; a failure after the dump (gpg failing) leaves **nothing** but the status file;
  unsafe passphrase files (group-readable, symlink, empty) refused; a failing run never prunes, the
  newest valid set survives beside incomplete sets, `--keep-min 0` rejected; **the real PostgreSQL 18
  `pg_restore` against a PostgreSQL 14 target is refused before any database is created** (on hosts
  without 18 tools a stand-in reporting a newer major exercises the same path — the test never skips);
  a non-identifier drill target refused and the drill status recorded. Unit: version rules, passphrase
  rules, `verify_set` (tamper, wrong passphrase, missing file), pruning, `tool_major`. Existing
  `test_backup_restore.py` / `test_backup_credential.py` (snapshot consistency, credential refusal,
  full drill with app check, tamper / wrong passphrase / existing target / source-cluster refusals,
  PITR) pass again (they failed at baseline).
* **Before → after.** Baseline: 3 backup/restore tests FAIL in this environment → all pass; drills:
  5/5 timed drills PASS (§4).

### F — Preflight classification (MEDIUM)

* **Root cause.** PASS/FAIL only; missing evidence (no `--backup-status`) was silently omitted; the
  verdict "OK" could be printed with no backup, drill, identity or host evidence.
* **Code.** `ops/preflight.py` (rewritten), `ops/db/__main__.py` (`server-check --status-file`),
  `ops/backup/pg_restore_drill.py` (`--status-file`).
* **Correction.** Five statuses; separate checks: `no-migration-credential`, `config`, `environment`,
  `database-reachable`, `database-identity` (`--expect-database`, `--expect-system-identifier`),
  `schema`, `extensions` (Commerce), `integrity-guards`, `runtime-privileges`, `authority-privileges`,
  `connection-tls`, `password-encryption`, `server-hardening`, `backup`, `backup-offsite`,
  `restore-drill`, `redis`, `metrics`. A settings failure marks the database checks **BLOCKED**;
  absent inputs are **NOT VERIFIED**; **"PRODUCTION READY" (exit 0) only when every check is PASS or
  NOT APPLICABLE**; otherwise "NOT READY — <status>: <checks>" (exit 1).
* **Tests.** `test_privilege_separation.py::test_the_preflight_passes_a_correct_serving_environment_and_names_each_defect`
  (rewritten for the new contract: READY with complete evidence; NOT READY with each input missing →
  NOT VERIFIED; each defect → FAIL in its own check; wrong database → identity FAIL; insecure remote
  URL → config FAIL + database checks BLOCKED; stale backup, unconfigured off-host, failed drill);
  unit tests of every classification and of the verdict rule.

---

## 3. Tests executed (exact commands, actual outcomes)

Common prefix (the repository's `PE` import root, disposable clusters from PG 14 binaries):
```bash
S=<scratch dir with root/PE -> this checkout>
cd weespas && PATH=/usr/lib/postgresql/14/bin:$PATH PYTHONPATH=$S/root:$PWD/../ci ../.ci-work/venvs/weespas/bin/python -m pytest -p no:cacheprovider …
```

| # | Command / scope | Server | Outcome |
|---|---|---|---|
| 0 | **Baseline** `tests/postgres` on an untouched `git archive 92fe7d6` copy | PG 14 | 451 passed, **3 failed** (`test_backup_by_the_restricted_identity_restores_completely[weespas,commerce]`, `test_a_full_restore_drill_into_an_isolated_cluster`: `pg_restore` 18 → `SET transaction_timeout`), 14 skipped (the copy has no git history) |
| 1 | `tests/postgres/test_legacy_adoption.py` | PG 14 | 10 passed |
| 2 | `tests/postgres/test_provisioning_safety.py` | PG 14 | 18 passed |
| 3 | `tests/postgres/test_backup_hardening.py` | PG 14 (+ PG 18 client tools) | 9 passed |
| 4 | `tests/test_db_readiness_unit.py` | none (SQLite for the `c9d0` unit tests) | 29 passed |
| 5 | **Final** full Weespas `tests/postgres` (`-p pytest_pe_guard`, `WEESPAS_REQUIRE_PG_TESTS=1`) | PG 14 | **506 passed**, 0 skipped (§3.1) |
| 6 | **Final** `env -u PG_BIN ci/test-backend.sh weespas` | SQLite + Redis (labelled: not PostgreSQL evidence) | **816 passed**, 0 skipped (§3.1) |
| 7 | `env -u PG_BIN ci/test-backend.sh commerce` (CI script: own PostGIS cluster + Redis, no skips allowed) | PG 14 + PostGIS 3.2 | exit 0: pass 1 (SQLite + PostGIS-marked) **1022 passed**; pass 2 (whole suite on PostgreSQL) **1018 passed**, 4 deselected by the script's design |
| 8 | `dev/bench/db_readiness_bench.py` | PG 14 | §4 |

### 3.1 Final runs

| Run | Command | Outcome |
|---|---|---|
| Weespas PostgreSQL suite (final tree, full git history, skip guard on, `WEESPAS_REQUIRE_PG_TESTS=1`) | `pytest -p pytest_pe_guard tests/postgres` | **506 passed, 0 skipped, 0 failed** (baseline: 468 tests, 3 failing; +38 new) — PG 14 |
| Weespas suite without PostgreSQL, the CI way | `env -u PG_BIN ci/test-backend.sh weespas` | **816 passed, 0 skipped**, exit 0 — SQLite + private Redis (**not** PostgreSQL evidence) |
| (same suite run by hand without Redis) | `pytest tests --ignore=tests/postgres` | 809 passed, 5 skipped, 2 errors — all 7 are "live Redis required / REDIS_URL must be set"; superseded by the CI run above |
| Commerce, the CI way | `env -u PG_BIN ci/test-backend.sh commerce` | exit 0: **1022 passed** + **1018 passed** (PostgreSQL pass), 0 skipped |

`PG_BIN` is unset for the CI-script runs, as in CI; the shell's `PG_BIN=/usr/lib/postgresql/18/bin`
(client tools only) is exercised deliberately by `test_an_unsupported_version_combination_…`.

---

## 4. Performance (PG 14.24, same machine, same database, identical workloads)

Dataset: the 657-row synthetic fixture adopted to `e8f9a0b1c2d3` (30 tables). Old = `92fe7d6` code,
new = this tree; both as the restricted runtime role `weespas_app` over loopback TCP. Raw output:
[`dev/bench/results/db_readiness_2026-11-09.json`](../../dev/bench/results/db_readiness_2026-11-09.json).

**Runtime** — 4 rounds in ABBA order, each with 30 warm-up + 200 measured operations; percentiles over
the pooled 800 samples per tree and workload. Effective engine configuration recorded from each tree:
**identical** (`pool_size 10, max_overflow 20, pool_timeout 30, pre_ping, connect_timeout 2,
keepalives 1/2/1/3, tcp_user_timeout 5000`; the TLS arguments are empty when `DATABASE_SSLMODE` /
`DATABASE_SSLROOTCERT` are unset).

| Workload | Old P50 / P95 (ms) | New P50 / P95 (ms) | P95 change |
|---|---|---|---|
| PK lookup (`properties`) | 2.83 / 5.14 | 2.72 / 5.36 | **+4.36 %** (≤ 5 % target) |
| Listing page (join + order + limit 20) | 3.47 / 6.39 | 2.82 / 6.24 | −2.24 % |
| Pool checkout (warm pool) | 0.70 / 1.40 | 0.54 / 1.18 | −15.65 % |
| Connection establishment (new libpq connection) | 4.58 / 9.16 | 4.59 / 8.61 | −6.05 % |

With byte-identical engine configuration and an unchanged request path, the differences are
measurement noise (WSL timer / scheduler jitter); a first, 2-round run showed PK P95 swinging in both
directions, which is why the pooled ABBA protocol was adopted. **Production start-up verification**
(once per process): P50 57.6 → 45.9 ms, P95 89.5 → 55.1 ms (30 + 200), faster despite comparing all 307
columns (one catalog query replaces 30 `to_regclass` calls). Enabling TLS in production adds a
handshake to connection establishment only — **NOT VERIFIED** (no TLS server here).

**Migration** — `adopt-legacy` on a fresh copy of the fixture, 5 repetitions: 2.27 / 2.16 / 2.44 /
2.66 / 2.60 s → **median 2.44 s, max 2.66 s**; 0 failed runs. Lock *waits* were not instrumented;
bounded acquisition is proven by `test_lock_acquisition_is_bounded` (gives up after 1 s, rolls back).
Expensive operations: `fingerprint()` reads every legacy table twice (before / after) — O(rows), 657
rows here; `ADD COLUMN … DEFAULT <constant>` is metadata-only on PG ≥ 11 (no table rewrite);
`ALTER TABLE` takes ACCESS EXCLUSIVE on `users`/`properties` for the transaction (seconds on this size;
schedule the one-time adoption in a maintenance window for large tables).

**Backup** (5 repetitions, as `weespas_backup`): elapsed median **1.27 s**, max 1.28 s; dump 0.43–0.57 s,
encrypt 0.14–0.29 s, independent decrypt-verify 0.14–0.19 s; dump 147 012 B → encrypted ≈ 29 720 B;
throughput 0.26–0.35 MB/s (meaningless at this size: fixed process start-up dominates).

**Restore drill** (5 repetitions into a second isolated cluster, all phases incl. the application
started in production mode as `weespas_app` with a private Redis): **5/5 PASS**, total median **4.95 s**,
max 5.75 s (restore 1.40–1.95 s, app 2.24–2.61 s). The first benchmark run had no Redis available to the
restored application: its readiness check returned 503 and **all 5 drills correctly FAILED** in the app
phase (data, model and integrity phases passed) — the drill fails closed.

**RTO / RPO.** No RTO target has been agreed, so none is claimed; the drill duration above is for a
657-row database only. RPO ≤ 60 min (hourly recovery points) remains a **proposed** target, NOT
VERIFIED on any host (no scheduler exists in the inspected environment).

---

## 5. Acceptance matrix

| Area | Acceptance target | Status | Evidence |
|---|---|---|---|
| Role architecture | 6 Weespas + 4 Commerce roles defined and audited | **PASS** (PG 14) | `test_the_role_model_has_exactly_the_required_roles_and_attributes`, unit `test_role_model_counts_and_shape` |
| Legacy-role safety | `--legacy-role postgres` fails safely, no changes | **PASS** (PG 14) | `test_provision_with_legacy_role_postgres_is_refused_before_any_change` (+12 kinds) |
| Target confirmation | privileged ops confirm the database | **PASS** (PG 14) | `test_privileged_commands_require_the_confirmed_target` |
| PUBLIC privileges | no CONNECT / TEMP / schema CREATE / USAGE | **PASS** (PG 14) | audit + drift test |
| Default privileges | correct for future tables / sequences, no extra rights | **PASS** (PG 14) | role-model test, drift test, `test_objects_a_future_migration_creates_follow_the_model` |
| Model schema | 100 % of model tables / columns verified | **PASS** | 30 / 307 (Weespas), all Commerce tables / columns (asserted equal to model totals) |
| Migration history | current head reached | **PASS** (PG 14) | `e8f9a0b1c2d3` after adoption; existing upgrade / fresh-install suites |
| Existing data fixture | all 657 synthetic records accounted for | **PASS** | fixture + adoption tests |
| Referential integrity | 100 % of tested FKs valid | **PASS** | 7 relationships, 0 orphans, before and after |
| Migration data safety | zero unintended deletions / business-field changes | **PASS** | fingerprints in-tool + per-value comparison in test |
| OTP cleanup | only approved fields modified | **PASS** | 3 rows, `otp_code` / `otp_expires_at` (+ pending code fields) only; unit test |
| Migration failure | transactional rollback | **PASS** (PG 14) | mid-chain failure, lock timeout, refusals — schema + data identical |
| Runtime privileges | zero unintended elevated capabilities | **PASS** (PG 14) | matrices (restricted roles), runtime self-check, audit |
| Backup privileges | zero unintended write / admin privileges | **PASS** (PG 14) | `test_backup_credential.py`, backup self-check |
| Integrity protection | 100 % guards present, enabled, effective | **PASS** (PG 14) | guard findings incl. shape; matrices; Commerce constraints |
| Commerce extensions | postgis + pg_trgm installed and verified | **PASS** (PG 14 / PostGIS 3.2) | `test_db_readiness_postgres.py` |
| Connection security (policy) | verified TLS required for remote production links | **PASS** (application-enforced, unit) | settings refuse; preflight `connection-tls` |
| Connection security (live TLS) | a `verify-full` handshake against a TLS server | ~~NOT VERIFIED~~ → **PASS (PG 14), §10** | superseded: `tests/postgres/test_tls_connections.py` (real handshakes) |
| Server hardening | ssl, SCRAM, pg_hba, listen_addresses, logging | **BLOCKED** (host-dependent) | `server-check` implemented and proven to detect the test cluster's weaknesses; production host not available |
| Backup integrity | 100 % manifest checksums verified | **PASS** (PG 14); *archive readability was NOT actually checked by `verify_set` at that point — corrected in §10 (C1)* | `verify_set`, post-encryption decrypt check, tamper tests |
| Restoration | exact row counts and schema state recovered | **PASS** (PG 14) | drill data + model + app phases; 5/5 timed drills |
| Version compatibility | client / server majors checked | **PASS** | real PG 18 `pg_restore` vs PG 14 target refused |
| Failure handling | every induced failure reported, fail closed | **PASS** | §2 tests (offsite, gpg, passphrase, prune, lock, chain, versions, extension, privileges) |
| Preflight | no READY when anything is missing / unverified | **PASS** (PG 14) | rewritten preflight test + unit tests |
| Performance | ≤ 5 % P95 regression | **PASS** (PG 14) | §4 (max +4.36 %, identical engine config) |
| PostgreSQL 18 server | all of the above on PG 18 | **NOT VERIFIED** | no PG 18 server binaries (§9) |
| RPO ≤ 60 min | hourly verified recovery points on the production host | **NOT VERIFIED** | scheduling documented; no host |
| RTO | target agreed and met | **NOT VERIFIED** (no target agreed) | drill timings only |
| Production DB mapping | which database is production Weespas | **NOT VERIFIED** | operator decision; never inferred |
| External backups | existence of backups outside inspected locations | **NOT VERIFIED** | not searched exhaustively (task evidence) |

---

## 6. Defects fixed in code vs. actions required on a production host

**Fixed in code (this tree):** A1, A2, A3, B1, B2, C (additions), D1, D2 (application side), E, F.

**Required on the production host (cannot be done or verified from here):**
1. Decide and record which database is production Weespas; take and verify a backup of it first.
2. `provision --database …` (superuser), then `adopt-legacy --database …` if it predates Alembic.
3. Server TLS certificate (SAN = the host name clients use), `ssl=on`, `ssl_min_protocol_version`,
   `password_encryption=scram-sha-256`, `pg_hba.conf` `hostssl` + SCRAM rules for the approved subnets
   only and a final `reject`, `listen_addresses` = private interface, host firewall, connection /
   disconnection logging (ops/README.md §1.3). Then `server-check --status-file`.
4. Distribute the CA file; set `DATABASE_SSLMODE=verify-full`, `DATABASE_SSLROOTCERT` for remote links.
5. Hourly backup scheduler with `--require-offsite`, off-host bucket with lifecycle rules, passphrase
   in the secret store; monthly drill on an isolated restore host with `--status-file`.
6. Run `preflight` with all inputs; deploy only on "PRODUCTION READY".
7. Agree an RTO target; time a drill at production data volume.

---

## 7. Changed files

Modified: `ops/db/privileges.py`, `ops/db/__main__.py`, `ops/backup/pg_backup.py`,
`ops/backup/pg_restore_drill.py`, `ops/preflight.py`, `ops/README.md`, `ops/RUNBOOKS.md`,
`weespas/core/config.py`, `weespas/core/database.py`, `weespas/core/schema_check.py`,
`weespas/migrations/env.py`, `weespas/migrations/versions/c9d0e1f2a3b4_user_phone_verified_at.py`,
`weespas/scripts/db_migrate.py`, `weespas/tests/postgres/conftest.py`,
`weespas/tests/postgres/test_privilege_separation.py`, `commerce/core/config.py`,
`commerce/core/database.py`, `commerce/core/schema_check.py`, `deploy/weespas.env.prod.example`,
`dev/bench/backup_credential_bench.py`, `weespas-frontend/e2e/run-auth-e2e.sh`, `ci/README.md`.

New: `ops/db/connection_security.py`, `ops/db/schema_compare.py`, `weespas/scripts/legacy_adoption.py`,
`weespas/tests/postgres/legacy_fixture.py`, `weespas/tests/postgres/test_legacy_adoption.py`,
`weespas/tests/postgres/test_provisioning_safety.py`, `weespas/tests/postgres/test_backup_hardening.py`,
`weespas/tests/test_db_readiness_unit.py`, `commerce/tests/test_db_readiness_postgres.py`,
`dev/bench/db_readiness_bench.py`, `dev/bench/results/db_readiness_2026-11-09.json`, this report.

Existing test changes (none weakens an assertion): the preflight test was rewritten for the stricter
contract (it now also requires NOT VERIFIED / BLOCKED behaviour); one `Settings(...)` call in
`test_production_refuses_create_mode` uses a loopback URL because a remote production URL without TLS
is now refused on its own grounds (tested separately); the PostgreSQL test session pins `PG_BIN` to the
clusters' binaries (the mismatch is tested explicitly).

---

## 8. Outstanding risks

* **PG 18 behaviour untested** (catalog columns used — `pg_stat_ssl`, `pg_hba_file_rules`,
  `pg_default_acl`, `aclexplode`, `has_*_privilege('public', …)`, `log_connections` as a list in 18 — are
  long-standing, but not run on 18 here).
* **Legacy column shape is partly inferred**; `adopt-legacy --dry-run` must be read against the real
  database before step 4, and it refuses unknown shapes rather than guessing.
* `adopt-legacy` holds ACCESS EXCLUSIVE locks on legacy tables for the whole transaction; fine at 657
  rows, needs a maintenance window at larger volumes.
* `pg_restore` newer than the target is refused even if a particular combination might work; operators
  must use matching client tools (documented).
* Retention keeps incomplete sets for inspection; they accumulate until an operator removes them.
* The preflight's `server-hardening` relies on a status file produced with the superuser credential;
  its age limit (7 days) bounds staleness but not configuration changes in between.

---

## 9. Reproducing on PostgreSQL 18 (NOT VERIFIED here)

```bash
sudo apt-get install postgresql-18 postgresql-18-postgis-3        # on a disposable test host only
export PE_PG_MAJOR=18 PATH=/usr/lib/postgresql/18/bin:$PATH
unset PG_BIN
ci/test-backend.sh weespas-postgres                             # initdb's its own clusters
ci/test-backend.sh commerce
python dev/bench/db_readiness_bench.py --old-root <archive of 92fe7d6> --new-root <this tree> \
    --pg-bin /usr/lib/postgresql/18/bin --out db_readiness_pg18.json
```
TLS: create a test CA and server certificate (`openssl req -x509 …`), start a throwaway cluster with
`-c ssl=on -c ssl_cert_file=… -c ssl_key_file=…` and a `hostssl … scram-sha-256` rule, then run the
preflight with `DATABASE_SSLMODE=verify-full DATABASE_SSLROOTCERT=<ca>` (expect `connection-tls PASS`)
and with a wrong CA (expect the connection to fail, never to fall back).

---

## 10. Follow-up: connection auditing and backup-set verification (baseline `3a5916a`)

Work tree on top of the committed `3a5916a` ("feat: harden PostgreSQL production readiness"),
2026-11-09, same host and constraints as §1: the Windows PostgreSQL instance was not contacted;
every test used disposable `initdb` clusters (PostgreSQL **14.24**) and synthetic data; nothing was
committed, staged or pushed. Client tools for every PostgreSQL-14 test: `/usr/lib/postgresql/14/bin`
(the harness pins `PG_BIN`; CI scripts run with `PG_BIN` unset). The PostgreSQL 18 **client** tools are
used only where a test deliberately needs a newer client.

### 10.1 Baseline evidence of the defects (executed, not inferred)

`ops/…` probed directly on an untouched `git archive 3a5916a` and on this tree (no server needed;
script and output kept outside the repository). Same inputs for both:

| Probe | `3a5916a` | this tree |
|---|---|---|
| `host … samehost scram-sha-256` reported as clear-text network access | **no** (defect G1) | yes |
| `hostnossl … samehost` reported | **no** (G1) | yes |
| genuine `::1` loopback rule, as `pg_hba_file_rules` reports it (address `::1` + netmask `ffff:…:ffff`) | **flagged** as non-loopback — false positive (G1b) | not flagged |
| CA "file" containing arbitrary text accepted for a remote production link | **yes** (G2) | refused |
| CA path that is a directory | refused (`isfile`) | refused |
| non-archive bytes with matching encrypted + clear-text checksums: `verify_set(…, passphrase)` | **`ok: true`** (C1) | `state: failed` (`pg_restore cannot read the database archive`) |
| same set, no passphrase | `ok: true` — indistinguishable from a full check (C1) | `state: incomplete` |
| manifest `"file": "../<other dir>/secret.dump.gpg"` | **read the file outside the set directory** and reported `encrypted SHA-256 matches` (D1) | refused before anything is read |

### 10.2 Defects, root causes, corrections

**G1 — `samehost` treated as loopback (HIGH).** `_addr_is_loopback()` returned `True` for the keyword
`samehost`, so a `host`/`hostnossl` rule with it escaped the "non-loopback rule accepts unencrypted
connections" audit. `samehost` matches *every* address of the server, including its network
interfaces. **Correction** (`ops/db/connection_security.py`): a new `_hba_network()` returns an IP
network only for explicit addresses; the keywords `samehost` / `samenet` / `all` and host names are
never loopback (what they match depends on the host's interfaces at connection time, which the audit
cannot reliably observe — classified conservatively). `hostssl` rules are still not reported as
clear text, `reject` rules are ignored, `all` / `samenet` remain "open to every address".
**G1b (found while fixing G1).** `pg_hba_file_rules` reports `::1/128` as address `::1` + netmask
`ffff:…:ffff`, a form `ipaddress` rejects for IPv6, so the old code classified a genuine IPv6 loopback
rule as non-loopback. Netmasks are now converted to prefix lengths (non-contiguous or family-mismatched
masks → not loopback). Proven on a real server's `pg_hba_file_rules` (§10.3).

**G2 — CA readability not established (MEDIUM).** `link_policy()` checked only `os.path.isfile()`.
**Correction:** `ca_file_problem()` requires (after symlinks) a regular file that this process actually
**opens and reads** (so permission bits, ACLs, MAC policy — or a privileged process bypassing them — are
all accounted for by the real outcome), non-empty, ≤ 4 MiB, containing a PEM certificate that Python's
TLS library loads (`load_verify_locations` + `get_ca_certs`). `sslrootcert=system` is accepted only
when the process's own libpq (psycopg2 `libpq_version()`, here 16) is ≥ 16; unknown → refused. Messages
name the path and reason only — never contents or credentials (tested). Loopback / unix-socket and
non-production behaviour unchanged; `verify-full` still required.

**C1 — "complete" verification never ran `pg_restore` (HIGH).** `verify_set()`'s docstring claimed the
archive was checked by `pg_restore`; the code compared hashes only, and returned `ok` without a
passphrase too. **Correction** (`ops/backup/pg_backup.py`) — one implementation used by the backup run,
`--verify-manifest`, retention and the restore drill:
* `manifest_errors()` validates the manifest's structure (types, 64-hex digests, non-negative integer
  sizes, version ranges, artifact names and suffixes `.dump.gpg` / `.media.tar.gz.gpg`, distinct files)
  **before** any value is used;
* every artifact: existence, recorded size, SHA-256;
* with the passphrase: the **database** dump is decrypted by `private_decrypt()` into a fresh
  `mkdtemp` directory (0700) as a file created `O_CREAT|O_EXCL` 0600, its SHA-256 compared, then
  `pg_restore --list` run on it (`archive_toc_entries`; the TOC count must equal the one recorded at
  dump time); the file and directory are removed in a `finally` — success, failure, timeout,
  exception; the **media** archive is streamed through `gpg` into a hashing reader and Python's
  `tarfile` (`r|gz`) — checksum, structure, member names, file count — and is never handed to
  `pg_restore`;
* `select_list_tool()` chooses `pg_restore` by the recorded `pg_dump_major` (PG_BIN, else
  `/usr/lib/postgresql/<major>/bin`, else PATH) and refuses one older than the archive's `pg_dump`, or
  one that is unavailable — a **failure**, never a pass;
* explicit **states**: `verified` (everything above passed; CLI exit 0), `incomplete` (nothing failed
  but something could not be checked: no passphrase, or no `pg_dump_major` in the manifest; exit 3),
  `failed` (exit 1). An unsafe passphrase file yields a `failed` JSON result, not a traceback;
* the backup run now requires `verified` for the set it just wrote (replacing its two separate
  streamed decrypt checks — the duplicate implementation `decrypted_sha256()` was removed) and records
  `decrypt_verified`, `archive_verified`, `verified_with_pg_restore_major`, `verify_seconds`;
* the restore drill's artifacts phase **is** `verify_set(…, pg_restore=<the drill's target-checked
  tool>, keep_dump_as=…)`: it runs before `CREATE DATABASE`, only a `verified` set proceeds, and the
  drill restores exactly the bytes that were verified. The drill validates the manifest first and keeps
  its stricter `check_restore_tools` (a listing is proof of readability, not of restorability into
  every server version: the PG 18 client lists a PG 14 archive, and the drill still refuses it for a
  PG 14 target — tested). The drill's private work directory is now removed in full.

**C2 — tool timeouts did not bound the wait (MEDIUM, found during verification).** A timed-out `gpg` was
killed, but a grandchild holding the pipe kept `communicate()` waiting until it exited: the induced
1-second decryption timeout took **30.2 s** (measured in the first CI run's `--durations`). Tools now run
in their own session (`start_new_session=True`) and the whole process group is killed on timeout or
exception; `pg_restore --list` uses the same bounded `Popen` path. The same test now takes **1.2 s** and
asserts the bound (< 15 s).

**C3 — the drill leaked its private work directory (LOW, found during verification).** `3a5916a`
removed the drill's work directory only when it was empty (`work.rmdir() if … not any(work.iterdir())`);
the restored application, run with that directory as its working directory in the `app` phase, creates
`uploads/` there, so every successful drill left a `pe-drill-*` directory behind (several were found in
`/tmp`; the decrypted dump itself was always removed). It is now removed with `shutil.rmtree` in the
drill's `finally`. Regression: `test_a_valid_set_still_restores_through_the_drill` records the drill's
own `mkdtemp` and asserts it no longer exists. (Pre-existing `/tmp/pe-drill-*` directories were left
in place: not all can be attributed to this work's runs.)

**D1 — manifest artifact paths (HIGH).** Names from the manifest were joined to the set directory and
followed. **Correction:** `safe_artifact()` — names must match `^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$`
without `..` (no absolute paths, separators, hidden or empty names); `lstat` — symlinks are refused,
never followed; the artifact must be a regular file and its resolved path must lie directly in the set
directory. Applied identically to database and media artifacts, and to `_valid_sets()` (retention),
where a traversing or symlinked artifact no longer counts as a recovery copy.

### 10.3 Real TLS handshakes — **PASS** (PostgreSQL 14.24, libpq 16)

`weespas/tests/postgres/test_tls_connections.py` (7 tests): a throwaway CA and a server certificate for
`pe-db.test` generated with `cryptography` (pinned dependency; `weespas/tests/tls_certs.py`); a
disposable cluster with `ssl=on`, `ssl_min_protocol_version=TLSv1.2`, `pg_hba` = `hostssl` + SCRAM for
127.0.0.1/32 and ::1/128, `hostnossl … reject`; a second disposable cluster without TLS. The application
connects through its production path (`Settings()` with `APP_ENV=production`, then
`make_request_engine`) to `pe-db.test` — remote for the policy — with libpq `hostaddr=127.0.0.1` (no
DNS); the password is generated per run and passed only via `PGPASSWORD` (asserted absent from all
output).

| Case | Result |
|---|---|
| right CA, matching host name, `verify-full` | **connected; `pg_stat_ssl.ssl = true`, TLS 1.2/1.3, cipher recorded** |
| unrelated CA | refused: `certificate verify failed` |
| host names the certificate does not carry (`other-db.test`, …) | refused: `does not match host name` |
| CA path a directory / not a certificate / absent | refused at settings load, before connecting |
| `verify-full` against the server **without** TLS | refused: `server does not support SSL` (control: the same server accepts a deliberate `sslmode=disable` connection — so this is a refusal to fall back, not an outage) |
| `prefer` / `require` / `verify-ca` / `disable` for the remote production URL | refused at settings load |
| non-TLS client against the TLS server | rejected by the server (`no encryption`) |
| `server_findings()` on the TLS cluster's real `pg_hba_file_rules` (incl. `::1` + netmask) | no clear-text / open-rule finding; `ssl=on` |

Not covered (NOT VERIFIED): client-certificate authentication, certificate revocation (CRL), and TLS on
a PostgreSQL 18 server.

### 10.4 Tests (exact commands, actual results)

New tests — all passed, none skipped (counts from the CI JUnit reports of the final runs):

| File | Tests | Server |
|---|---|---|
| `weespas/tests/test_connection_security_unit.py` | 38 | none |
| `weespas/tests/test_backup_verification_unit.py` | 38 | none (stand-in `pg_restore` where the subject is verify_set's *reaction* to the tool: version, exit, hang) |
| `weespas/tests/postgres/test_backup_verification.py` | 9 | PG 14, **real** `pg_restore`, real backups, real drill |
| `weespas/tests/postgres/test_tls_connections.py` | 7 | PG 14 with TLS, real handshakes |

Requirement → test map (C = backup verification, D = paths): C.1 valid set →
`test_a_real_backup_set_is_completely_verified`; C.2 media not given to pg_restore →
`test_only_the_decrypted_dump_reaches_the_real_pg_restore` (wrapper around the real binary) and
`test_the_media_archive_is_checked_as_a_gzip_tar`; C.3 malformed archive with matching checksums →
`test_an_archive_real_pg_restore_cannot_read_fails_despite_matching_checksums` (truncated real dump,
random bytes, empty); C.4/C.5 corruption / wrong passphrase →
`test_a_corrupted_ciphertext_and_a_wrong_passphrase_fail`; C.6 → `test_a_missing_artifact_or_wrong_size_fails`;
C.7 → `test_incompatible_or_unavailable_pg_restore_is_a_failure`; C.8 →
`test_without_a_passphrase_verification_is_incomplete_never_verified`,
`test_the_cli_exit_status_distinguishes_verified_incomplete_and_failed`; C.9/C.10 plaintext removal →
success tests above plus `test_plaintext_is_removed_after_a_pg_restore_timeout`,
`…_after_a_decryption_timeout`, `…_after_an_unexpected_exception` (ValueError, KeyboardInterrupt);
C.11 → `test_the_drill_refuses_an_invalid_archive_before_creating_its_target` (no database, no role
created), `test_the_drill_refuses_a_malformed_manifest_before_touching_the_target`; D →
`test_unsafe_database_artifact_names_are_refused_before_anything_is_read` (15 names; asserts nothing is
opened), `test_unsafe_media_artifact_names_are_refused`, `test_symlinked_artifacts_are_refused_not_followed`
(byte-identical target outside the set; asserts it is never read), `test_a_directory_in_place_of_an_artifact_is_refused`,
`test_ordinary_artifact_names_are_accepted`, `test_retention_does_not_count_a_set_whose_manifest_escapes_its_directory`.
G1 → `test_a_non_tls_rule_using_samehost_is_flagged[host|hostnossl]`,
`test_a_hostssl_rule_using_samehost_is_not_reported_as_clear_text`, `test_explicit_loopback_rules_stay_loopback`
(6), `test_everything_else_is_not_loopback` (14), `test_reject_all_and_samenet_handling_is_preserved`.
G2 → `test_a_valid_readable_ca_file_is_accepted`, `test_unusable_ca_files_are_rejected` (missing,
directory, empty, text, bad PEM, FIFO), `test_an_unreadable_ca_file_is_rejected_deterministically`
(denial injected at the open, so it holds under a privileged user; plus a real `chmod 000` when the user
is not root — here uid 1001), `test_missing_ca_configuration_is_rejected_for_remote_production`,
`test_system_trust_store_depends_on_the_linked_libpq`, `test_loopback_and_non_production_behaviour_is_unchanged`.

Existing tests changed (no assertion removed or weakened): `test_db_readiness_unit.py` — the `ca_file`
fixture now holds a real test CA (its placeholder body was accepted only because of G2), and
`test_verify_set_detects_tampering_and_a_wrong_passphrase` gained assertions that its set (no
`pg_dump_major`) is `incomplete`, not verified; `test_backup_hardening.py` — the check count is 5
(adds the archive listing and media tar) with new assertions on `state`, `toc_entries`, `media_files`.
One existing assertion (`test_backup_restore.py`: drill errors contain "checksum does not match" /
"gpg failed") failed on the first full run because the shared verifier worded its errors differently;
the **messages** were made to carry both phrasings — the test is unchanged.

A test-ordering defect in a NEW test was found and fixed before the final runs:
`test_the_drill_refuses_an_invalid_archive_before_creating_its_target` asserted that the owner role did
not exist on the module-shared target cluster, which is false after a successful drill in the same module
(roles are cluster-wide). It now asserts that the cluster's databases and roles are unchanged by the
refused drill (a stronger statement); verified in both test orders.

Final runs (all on the final code, sequentially, `PG_BIN` unset as in CI):

| Command | Result |
|---|---|
| `ci/test-backend.sh weespas-postgres` (PG 14, `WEESPAS_REQUIRE_PG_TESTS=1`, skip guard) | **522 passed, 0 skipped** (§3.1: 506 → +16) |
| `ci/test-backend.sh weespas` (SQLite + private Redis; not PostgreSQL evidence) | **892 passed, 0 skipped** (§3.1: 816 → +76) |
| `ci/test-backend.sh commerce` (PG 14 + PostGIS 3.2) | **1022 passed** + **1018 passed** (PostgreSQL pass; 4 deselected by the script's design), 0 skipped |
| `git diff --check` | clean |
| `ruff check --select E9,F63,F7,F82,F401,F841` on every changed / new Python file | clean |

Earlier run of the same chain (before C2 and the message wording): weespas-postgres 521 passed /
**1 failed** (the wording, above) → fixed; then 522 passed. Weespas 892, Commerce 1022 + 1018 passed.

### 10.5 Performance (old = `3a5916a`, new = this tree; same disposable PG 14.24 cluster, same data)

Harness: `dev/bench/db_verification_bench.py`; raw results
[`dev/bench/results/db_verification_2026-11-09.json`](../../dev/bench/results/db_verification_2026-11-09.json)
(final code) and `…_run1_before_C2.json` (the same benchmark one revision earlier, kept for transparency).
Server PostgreSQL 14.24 (`shared_buffers=128MB`, `work_mem=4MB`, `fsync=on`, `synchronous_commit=on`,
`max_connections=100`), client `pg_restore` 14.24, Python 3.10.12, WSL2 / i7-8665U. Dataset: the
657-row synthetic legacy fixture adopted to `e8f9a0b1c2d3`. Protocol: **10 rounds per workload,
alternating the trees in ABBA order**, each round a fresh process with its own warm-up; percentiles
over the pooled samples.

| Workload | Samples per tree | Old P50 / P95 (ms) | New P50 / P95 (ms) | Change P50 / P95 |
|---|---|---|---|---|
| **Readiness / start-up verification** (`verify_database` as `weespas_app`; 30 warm-up + 200 per round) | 2 000 | 23.74 / 32.57 | 23.71 / 28.32 | −0.1 % / **−13.1 %** |
| Production `Settings()` with a remote `verify-full` URL + real CA file (30 + 200 per round) | 2 000 | 1.83 / 2.68 | 2.68 / 3.96 | **+46.7 % / +47.8 %** (+0.85 / +1.28 ms) |
| Backup verification **with** passphrase (1 + 10 per round) — old: checksums + decryption; new: complete | 100 | 378.9 / 500.0 | 406.3 / 550.2 | +7.2 % / +10.0 % (+27 / +50 ms) |
| Backup verification, new, **no** passphrase (state `incomplete`) | 100 | — | 1.54 / 2.86 | — |
| Whole `pg_backup` run (dump + encrypt + verify + manifest), 10 runs each | 10 | median 1 588, max 2 066 | median 1 609, max 1 708 | +1.3 % (median) |

Backup set measured: dump 147 015 B (29 749 B encrypted, 354 TOC entries), media 20 files
(401 971 B encrypted). States observed: old `verified` (its own, checksum-based notion); new
`verified` with the passphrase, `incomplete` without — exactly as specified.

**Readiness target (≤ 5 % P95): PASS.** The code path is unchanged by this work (the CA check runs in
`Settings`, not in `verify_database`); −13.1 % is noise — two old-side rounds had P95 44–46 ms against
26–32 ms for the rest; per-round P95 ranges overlap fully (old 26.4–46.4, new 25.8–30.9). The earlier
run gave −0.6 % P95 for the same workload.

**Settings (+0.85 ms P50 / +1.28 ms P95, once per process start).** Investigated with a
micro-profile of the same call (2 000 iterations): `stat` 0.001 ms, open + read 0.03 ms,
`ssl.SSLContext()` 0.22 / 0.47 ms, context + `load_verify_locations` + `get_ca_certs` 0.52 / 0.99 ms;
the whole `ca_file_problem` 0.62 / 1.31 ms. ~85 % is the TLS library parsing the certificate — the part
that detects an unloadable CA. `settings = Settings()` runs once per process (and in the preflight),
never per request; the cost was kept rather than weaken the check. Unaffected: loopback links and
`check_files=False` callers (0.011 ms).

**Verification (+27 ms P50).** Added work: `pg_restore --list` (measured alone on a 110 KB archive:
11.3 / 26.7 ms), the tar walk of the media archive, and the private temp file. Each `gpg` invocation
is dominated by the deliberately expensive key derivation (`--s2k-count 65011712`; ~160–250 ms, very
noisy here: two back-to-back identical decrypts measured 157 and 194 ms P50) and both trees make two.
The private-file write is not separable from that noise. The earlier run (`…_run1_before_C2.json`)
measured +8.6 % P50 / **+33.8 % P95** for the same comparison — per-round P95 there spanned 526–850 ms
(old) and 579–1 085 ms (new); the final run's +10.0 % P95 is the figure on the final code, and both are
reported. The whole backup run is unchanged (+1.3 %) because the two former stand-alone streamed
decrypt checks were replaced by the one complete verification.

These are **verification-performance** figures for a 657-row database. They are not an RTO and no
recovery objective has been measured.

### 10.6 Status of this follow-up

| Requirement | Status | Evidence |
|---|---|---|
| `samehost` cannot bypass the non-TLS host-rule audit | **PASS** | G1 unit tests; §10.1 probe |
| explicit IPv4 / IPv6 loopback rules keep their classification (incl. as the server reports them) | **PASS** | unit tests; `test_server_check_on_the_tls_cluster` (real `pg_hba_file_rules`) |
| unreadable / invalid / missing CA refused for remote production | **PASS** | G2 unit tests; `test_an_unusable_ca_is_refused_before_any_connection` |
| complete verification = decrypted dump listed by a compatible `pg_restore` | **PASS** | §10.4 C.1–C.3 |
| incomplete verification never reported as complete | **PASS** | C.8 (state + exit 3) |
| incompatible / unavailable `pg_restore` → failure | **PASS** | C.7 |
| temporary plaintext private and removed on every path | **PASS** | C.9 / C.10 (modes 0600 / 0700 observed by the tool itself); drill work directory: C3 |
| manifest paths cannot escape the set or follow symlinks | **PASS** | D tests (nothing outside the set opened) |
| drill rejects invalid artifacts before creating the target | **PASS** | C.11 (PG 14, real drill) |
| real TLS handshake (right CA ok; wrong CA, host mismatch, no fallback refused) | **PASS (PG 14)** | §10.3 |
| existing suites pass without weakened assertions | **PASS** | §10.4 final runs |
| readiness / start-up verification P95 regression ≤ 5 % | **PASS** (−13.1 % P95, noise; earlier run −0.6 %) | §10.5, `dev/bench/results/db_verification_2026-11-09.json` |
| verification time measured incl. decryption and `pg_restore --list` | **PASS** (measured: P50 406 ms / P95 550 ms) | §10.5 |
| PostgreSQL 18 **server** | **NOT VERIFIED** | no PG 18 server binaries on this host (§9) |
| production TLS (real certificates, the production host's `pg_hba`, CA distribution) | **NOT VERIFIED** / operator | §6 items 3–4 |
| production recovery objectives (RTO / RPO) | **NOT VERIFIED** | §10.5 times are verification performance only |

### 10.7 Limitations and operator-dependent work

* `samehost` / `samenet` are classified without knowing the host's interfaces. A `host … samehost` rule
  on a host whose only interface is loopback is therefore reported too (a conservative false
  positive); the remedy is to write the explicit loopback networks.
* The CA check proves the file is a loadable certificate readable by *the process that runs the
  check* — the services check at their own start-up, so that is the service user. A preflight or
  `server-check` run as another user proves it for that user only.
* `pg_restore --list` proves archive readability by that client; restorability into a given server is
  proven only by a restore drill against that server (unchanged requirement: monthly drill, §3.2a).
* Verification decrypts the dump to `$TMPDIR` (or the drill's work directory). On a host where `/tmp`
  is a shared or persistent disk, point `TMPDIR` at a private tmpfs for the backup / verification user.
* Old manifests without `pg_dump_major` (written before `3a5916a`, which introduced it) can only be
  `incomplete`; re-verify by restoring them in a drill, or take a new backup.
* Operator-dependent (unchanged from §6): server certificate and `ssl=on` on the production host,
  `pg_hba` (`hostssl` + SCRAM, explicit networks, final `reject`), CA distribution to the services
  (readable by the service user), the backup schedule and the monthly drill.

### 10.8 Files changed by this follow-up

Modified: `ops/db/connection_security.py` (G1, G1b, G2), `ops/backup/pg_backup.py` (C1, C2, D1;
`decrypted_sha256` removed), `ops/backup/pg_restore_drill.py` (manifest validation first; artifacts
phase = complete `verify_set`; work directory removed in full — C3), `ops/README.md`, `ops/RUNBOOKS.md`,
`weespas/tests/test_db_readiness_unit.py`, `weespas/tests/postgres/test_backup_hardening.py`, this report.

New: `weespas/tests/tls_certs.py`, `weespas/tests/test_connection_security_unit.py`,
`weespas/tests/test_backup_verification_unit.py`, `weespas/tests/postgres/test_backup_verification.py`,
`weespas/tests/postgres/test_tls_connections.py`, `dev/bench/db_verification_bench.py`,
`dev/bench/results/db_verification_2026-11-09.json`,
`dev/bench/results/db_verification_2026-11-09_run1_before_C2.json`.

Not touched: Alembic migrations, the services' application code (only their shared `ops/` dependency),
InSAR, Commerce, authentication and frontend code.

---

## 11. Follow-up: database + uploaded-media disaster recovery (baseline `541f829`)

The restore drill of §10 restored PostgreSQL only: the media archive was verified (checksum, gzip-tar
structure, file count) but never extracted, and nothing proved that a recovered application could read
a recovered file. That gap is closed; the full implementation and acceptance report is
[DISASTER_RECOVERY_REPORT.md](DISASTER_RECOVERY_REPORT.md), operator documentation is
[ops/README.md §3.4](../../ops/README.md) and [ops/RUNBOOKS.md](../../ops/RUNBOOKS.md) ("restore",
"consistent-media-backup", "media-backup-failed").

In short: the media artifact now carries an authenticated per-file inventory bound to its set; the
backup detects any source change and checks every database reference against the archive in the
dump's own snapshot; the manifest is published only after complete verification; the drill decrypts
the media once (preflight), restores it into a new directory with fd-relative, no-follow extraction,
re-verifies every file from disk and publishes atomically; the application check proves that the app
serves the restored root and that every database media reference resolves beneath it. `weespas/main.py`
now serves `/uploads` from `UPLOAD_DIR` (the directory the upload endpoints already wrote to).

Unchanged and re-tested: encryption parameters of the dump, SHA-256 and `pg_restore --list`
verification, TLS / CA validation and connection security (`ops/db/connection_security.py` not
modified), database-only backup and drill behaviour (same phases, same CLI; a Weespas drill without
media now additionally reports `full_recovery: false`).

Outstanding risks added by this follow-up: no atomic cross-resource snapshot exists (an executable
quiescence procedure is documented; the backup fails rather than publishes when it observes an
inconsistency, so under steady upload traffic media backups fail until writes are quiesced);
commerce-side references to Weespas media are not checked; remote object storage is unsupported;
`routers/media.py` delete endpoints assume the last component of `UPLOAD_DIR` is `uploads`.
