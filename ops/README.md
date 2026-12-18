# Operations: database roles, migrations, backup and recovery, monitoring, deployment

`PE.ops` is the operations toolkit shared by the services (standard library + SQLAlchemy/psycopg2,
so it runs in every service's locked virtualenv). Evidence for every claim below:
[`docs/production-readiness/REPORT.md`](../docs/production-readiness/REPORT.md). Alert runbooks:
[`RUNBOOKS.md`](RUNBOOKS.md).

| Module | Purpose |
|---|---|
| `ops/db/privileges.py`, `python -m PE.ops.db` | the PostgreSQL privilege model: provision, grant, audit, self-check, retire-legacy |
| `weespas/scripts/db_migrate.py`, `commerce/scripts/db_migrate.py` | the only schema-changing processes (install / upgrade), as the owner role |
| `weespas/core/schema_check.py`, `commerce/core/schema_check.py` | read-only start-up verification (production) |
| `ops/backup/pg_backup.py`, `pg_restore_drill.py`, `app_check.py` | encrypted backups, isolated restore drills, post-restore application checks |
| `ops/monitoring/probe.py` | active probe + webhook alerting (readiness, Celery heartbeat and backlog, backup freshness) |
| `ops/observability.py` | request ids, JSON logs, secret redaction |
| `ops/preflight.py` | deployment preflight in the serving environment |

## 1. Database roles

### Why

The database guards — the append-only triggers on `notification_audit` (legal audit chain) and
`payment_ledger`, the append-only triggers on `property_document_events` (the document availability history),
the revocation invariants on `auth_sessions` and `users.auth_epoch` — bind every
role except the **owner** of the tables and superusers. Until this model the application connected as
that owner (it created the tables at start-up), so one stolen application credential could
`ALTER TABLE … DISABLE TRIGGER`, replace a guard function, or `TRUNCATE` the ledger. Commerce was the
same, and its order event log and receipts had no protection at all.

### The model (per database; Weespas shown, Commerce is `commerce_*` with one runtime role)

| Role | Login | Owns | Can | Used by |
|---|---|---|---|---|
| `weespas_owner` | **NOLOGIN** | the database, schema `public`, every table / sequence / function / type | everything on its objects | nobody directly — reached only by `SET ROLE` |
| `weespas_migrator` | yes, NOINHERIT | nothing | nothing until `SET ROLE weespas_owner` | `db_migrate` / Alembic jobs only |
| `weespas_app` | yes | nothing | SELECT/INSERT/UPDATE/DELETE on tables except UPDATE/DELETE on `notification_audit`, `payment_ledger`, `property_document_events`; USAGE/SELECT on sequences | the API (`PE.weespas.main`) |
| `weespas_worker` | yes | nothing | same as `weespas_app` | Celery workers and beat |
| `weespas_authority` | yes | nothing | SELECT only | the session authority process (`AUTHORITY_DATABASE_URL`) |
| `weespas_backup` | yes, NOINHERIT, **BYPASSRLS** | nothing | member of **no** role; SELECT on this database's tables / views / sequences / large objects, USAGE on `public`, CONNECT on this database — nothing else (§1.1) | `pg_backup` |

All roles: NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS. PUBLIC loses CONNECT,
TEMPORARY and CREATE on the database and every privilege on the schema. No runtime role has TRUNCATE,
TRIGGER or REFERENCES anywhere, CREATE on the schema or database, or any membership. **Default
privileges** of `weespas_owner` give every future table/sequence exactly the runtime grants, so a
future migration cannot create an object the runtime role can alter, and cannot forget the grants. A
new *append-only* table must be added to `RoleModel.append_only`; `audit` checks the rest.

Commerce: `commerce_owner`, `commerce_migrator`, `commerce_app` (append-only: `order_events`,
`receipts`, and since M7 / WP-C7 `business_identity_events`), `commerce_backup`. PostGIS and pg_trgm are created by provisioning (superuser).

### 1.1 The backup credentials (least privilege, per database)

Until the backup-credential hardening the backup roles were members of PostgreSQL's predefined
`pg_read_all_data`: SELECT on every table of **every database of the cluster** the login can connect
to (measured: `weespas_backup` read the `postgres` database and an unprovisioned tenant database, and
all of Commerce once CONNECT was granted). Yet it could not take a complete backup: `pg_dump` failed on
any RLS-protected table and on any large object it did not own.

Now `weespas_backup` / `commerce_backup`:

| Boundary | Effective privilege (asserted by `backup_self_check`, `audit`, the tests) |
|---|---|
| memberships | none, direct or indirect (`pg_read_all_data`, `pg_write_all_data`, `pg_read_server_files`, `pg_write_server_files`, `pg_execute_server_program`, `pg_maintain`, owner, migrator: all 0) |
| attributes | NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT, **BYPASSRLS** |
| its database | CONNECT only (no CREATE, no TEMPORARY); schema `public`: USAGE only (no CREATE) |
| tables, views | SELECT only — no INSERT / UPDATE / DELETE / TRUNCATE / REFERENCES / TRIGGER (MAINTAIN on PG ≥ 17), no grant option |
| sequences | SELECT only (reads `last_value` / `is_called`); no USAGE (`nextval`) or UPDATE (`setval`) |
| large objects | SELECT on each (none exist today); cannot write, unlink or create one (`lo_create`, `lo_creat`, `lo_from_bytea` are EXECUTE-restricted to the owner role in each provisioned database) |
| future objects | default privileges `FOR ROLE <svc>_owner IN SCHEMA public`: SELECT on new tables and sequences — the role every migration creates objects as (migrator → `SET ROLE` owner) |
| other databases | no privilege at all; the provisioned databases also refuse its connection (CONNECT revoked from PUBLIC). Databases with PostgreSQL's default PUBLIC CONNECT (e.g. `postgres`) accept the connection but every read is `permission denied` |
| owns | nothing (databases, schemas, relations, functions, types, large objects) |

**Why BYPASSRLS.** Neither schema uses row-level security today. If a table ever does, `pg_dump`
(which runs with `row_security=off`) fails unless the role bypasses RLS — the alternative,
`--enable-row-security`, dumps only the rows the policies show it, silently. BYPASSRLS is a
cluster-wide *attribute* but grants **no access**: it only stops RLS from filtering rows of tables the
role may already SELECT, i.e. its own database's. Measured: with BYPASSRLS, the other service's
RLS-protected table is still `permission denied`. A narrower per-table policy (`CREATE POLICY … TO
<backup> USING (true)` + `--enable-row-security`) was rejected: a RESTRICTIVE policy or a forgotten
policy on a new table would make the backup silently partial. Only provisioning (a superuser) can set
the attribute; it is the single elevated attribute any model role holds.

**Large objects** (PostgreSQL < 18 has no default privileges for them): provisioning reassigns any
large object to the owner role and `apply_grants` (run by every `db_migrate`) grants the backup SELECT
on each. A large object created at run time — no code does — would be unreadable until the next
migration; `pg_backup` then refuses with that finding rather than produce a failing dump.

**Fail closed.** `pg_backup` runs `backup_self_check` before every dump and refuses (status `failed`,
the findings in `latest.json`, the `backup-stale` alert) a credential that is a superuser, writes, owns,
holds a grant option, belongs to any role — e.g. an installation not yet upgraded, still in
`pg_read_all_data` — or cannot read every table, sequence and large object of the database.
`python -m PE.ops.db backup-check --service <svc>` runs the same check by hand, with
`BACKUP_DATABASE_URL`.

**Recommended in hosting (defence in depth, not verified here):** a `pg_hba.conf` line allowing each
backup role only into its own database (`host weespas weespas_backup <backup-host>/32 scram-sha-256`,
then `host all weespas_backup 0.0.0.0/0 reject`).

### Service → credential map

| Process | Variable | Role |
|---|---|---|
| Weespas API (`uvicorn PE.weespas.main:app`) | `DATABASE_URL` (+ `AUTHORITY_DATABASE_URL` for its authority pool) | `weespas_app` (+ `weespas_authority`) |
| Weespas authority process (`PE.weespas.authority_app`) | `AUTHORITY_DATABASE_URL` (or `DATABASE_URL`) | `weespas_authority` |
| Weespas Celery workers + beat (`scripts/run_workers.sh`, `run_beat.sh`) | `DATABASE_URL` | `weespas_worker` |
| Weespas operator scripts (`bootstrap_admin`, `revocation_status`, backfills) | `DATABASE_URL` | `weespas_app` (DML only) |
| Weespas migrations | `ALEMBIC_DATABASE_URL`, `ALEMBIC_SET_ROLE` | `weespas_migrator` → `weespas_owner` |
| Commerce API (`PE.commerce.main`) + expiry sweeper | `DATABASE_URL` | `commerce_app` |
| Commerce schema | `COMMERCE_MIGRATION_DATABASE_URL`, `COMMERCE_MIGRATION_SET_ROLE` | `commerce_migrator` → `commerce_owner` |
| Twin publication / ingestion workers (`PE.twin.publish_insar`) | `TWIN_DATABASE_URL` | `twin_worker` |
| Twin API (`PE.twin.api`), every read, and readiness checks | `TWIN_DATABASE_URL` | `twin_api` |
| Twin API, the reviewer's decision request and the audit of restricted reads | `TWIN_REVIEW_DATABASE_URL` | `twin_reviewer` |
| Twin API, filing a contributed CSV file and its original bytes (M7) | `TWIN_CONTRIBUTION_DATABASE_URL` | `twin_contributor` |
| Twin contribution worker: validates and registers what was filed (`PE.twin.contributions`) | `TWIN_DATABASE_URL` | `twin_worker` |
| Twin identity registration, matching and the adjudication worker (`PE.twin.identity`) | `TWIN_DATABASE_URL` | `twin_worker` |
| Twin schema (`PE.twin.migrate`) | `TWIN_MIGRATION_DATABASE_URL` (SET ROLE automatic) | `twin_migrator` → `twin_owner` |
| Backups | `BACKUP_DATABASE_URL` | `*_backup` |
| Provisioning / restore drills | `PE_DB_ADMIN_URL` / `RESTORE_ADMIN_URL` | a superuser (never stored with any service) |
| InSAR (DuckDB), Mobility (Redis) | — | no PostgreSQL access (InSAR results reach the twin database only through `PE.twin.publish_insar`) |

The twin API checks both credentials at start-up against the database (M5.2 WS1.b): a read credential that holds any
INSERT / UPDATE / DELETE / TRUNCATE privilege, or a review credential that holds more than INSERT on
`adjudication_request` and `restricted_access_audit`, stops it with a configuration error.

The **twin** database (`docs/insar-city-digital-twin/08-m2-spatial-foundation.md`) is a separate
database with its own role set (`ops/db/privileges.py` `TWIN`): `twin_worker` (readwrite; the lineage
tables are append-only), `twin_api` (read-only), `twin_reviewer` (M5.2: reads, and may INSERT a reviewer's
decision request and an access-audit record — nothing else; the worker applies a request), `twin_backup`, and
`twin_migrator` → `twin_owner`.
It never shares a credential or a database with Weespas or commerce, and its processes never read
`DATABASE_URL`. Its `migration_only` tables (`twin_schema_migrations`, `twin_database_identity`,
`data_source`, `identity_policy`, `match_validation`) are readable but not writable by the runtime roles.

Legacy top-level scripts that ALTER the schema directly (`weespas/add_*.py`, `migrate_*.py`) run on
`DATABASE_URL`; under this model they fail with *permission denied* — by design. Schema changes go
through Alembic.

### 1.2 Safety gates of the privileged commands (2026-11 remediation)

* **Target confirmation.** `provision` and `retire-legacy` (superuser) require `--database NAME` and
  refuse — before any change — when the connection reached another database, a system database
  (`postgres`, `template0/1`), or (with `--system-identifier`) another cluster. The target's identity
  (database, server address/port, version, cluster id; never a credential) is printed first. Nothing is
  inferred from names: the local development database called `commercial` is *not* assumed to be the
  production Weespas database. `adopt-legacy` has the same requirement.
* **Legacy roles must be ordinary login roles.** `--legacy-role` is refused, before any statement that
  changes anything, for a superuser (e.g. `postgres`, which owns every object of the inspected
  development databases), a role with CREATEROLE / CREATEDB / REPLICATION / BYPASSRLS, a role that can
  `SET ROLE` to such a role, a member of `pg_read_all_data` / `pg_write_all_data` / server-file roles,
  a role of the model, the provisioning role itself, a reserved `pg_*` name or a role that does not
  exist. A database owned by a superuser is provisioned **without** `--legacy-role`: ownership moves to
  `<svc>_owner` either way; the previous release must then be stopped before provisioning (it can no
  longer run DDL), or given a dedicated ordinary login role first.
* **Audit coverage.** `audit` additionally reports PUBLIC holding CONNECT / TEMPORARY / CREATE on the
  database or USAGE on the schema, any login role of the model that INHERITs, any membership in a model
  role other than migrator → owner, default privileges naming PUBLIC or a role outside the model (or
  granting more than the model), a missing required extension, and a guard trigger whose events /
  level (`tgtype`) differ from the model. `provision` / `grant` reset default-privilege drift.

### 1.3 Connection security

Application-enforced (both services, `ops/db/connection_security.py`):

| Link | Requirement | Enforcement |
|---|---|---|
| production, remote host | `sslmode=verify-full` + explicit CA (`DATABASE_SSLROOTCERT=/etc/pe/db-ca.crt`, or `sslrootcert=` in the URL; `system` = the OS trust store, accepted only when the process's libpq is ≥ 16). The CA file must be a regular file (symlinks to one are fine) that the **service's own user can open and read**, holding a PEM certificate the TLS library loads | settings refuse to load otherwise → the process does not start; preflight `connection-tls` also checks that the live session IS encrypted (`pg_stat_ssl`). Real handshakes (right CA, wrong CA, host-name mismatch, no-TLS server) are tested: `tests/postgres/test_tls_connections.py` |
| production, unix socket / loopback | TLS not applicable (never on a network) | preflight reports `NOT APPLICABLE` (not `PASS`) |
| development / test | any | — |

`DATABASE_SSLMODE` / `DATABASE_SSLROOTCERT` apply to every pool (request, authority, workers). There is
no fallback: `prefer` / `require` / `verify-ca` are refused for remote production links.

Host / server-dependent (cannot be enforced by the application; checked by
`python -m PE.ops.db server-check --service weespas --status-file /var/lib/pe/server-check.json` run
with the provisioning credential, and fed to the preflight):

```conf
# postgresql.conf
listen_addresses = '10.20.0.5'          # the private interface only; never '*'
ssl = on
ssl_cert_file = '/etc/postgresql/tls/server.crt'   # CN/SAN = the host name clients use (verify-full)
ssl_key_file  = '/etc/postgresql/tls/server.key'
ssl_min_protocol_version = 'TLSv1.2'
password_encryption = 'scram-sha-256'
log_connections = on                     # PostgreSQL 18: 'receipt,authentication,authorization'
log_disconnections = on
log_statement = 'ddl'                    # never 'all' / 'mod': they write tokens and payloads to the log
# pg_hba.conf — first match wins; nothing else is accepted
local   all        postgres                         peer
hostssl weespas    weespas_app,weespas_worker,weespas_authority  10.20.1.0/24  scram-sha-256   # app subnet
hostssl weespas    weespas_migrator,weespas_backup  10.20.9.0/28   scram-sha-256                # ops subnet
hostssl commerce   commerce_app                     10.20.1.0/24   scram-sha-256
hostssl commerce   commerce_migrator,commerce_backup 10.20.9.0/28  scram-sha-256
host    all        all                              0.0.0.0/0      reject
host    all        all                              ::/0           reject
```
plus a host firewall admitting TCP 5432 only from the same approved subnets. `server-check` treats
`samehost`, `samenet`, `all` and host names as NON-loopback (`samehost` matches every address of the
server, including its network interfaces): a `host` / `hostnossl` rule using them is reported as
accepting unencrypted network connections — use `hostssl`, or explicit `127.0.0.1/32` / `::1/128`. Observed on the local
Windows development instance (2026-11; evidence only, not changed): `listen_addresses='*'`,
`ssl=off`, loopback-only SCRAM rules, Windows Firewall default-deny with no 5432 rule, disconnection
logging off. These are development-environment weaknesses; a production host must be inspected on its
own before any claim is made about it.

### Start-up is verify-only in production

`DATABASE_SCHEMA_STARTUP` (both services) is `verify` when `APP_ENV` / `COMMERCE_ENV` is production
and `create` otherwise; `create` is **refused** in production. `verify` changes nothing and refuses to
start (exit at start-up, reason in the log) unless every model table and column exists with a
compatible type family (`ops/db/schema_compare.py`; Weespas and Commerce alike — Commerce also requires
`postgis` and `pg_trgm`), the schema is at this
release's Alembic head (a *newer* revision is accepted with a warning: expand/contract rolling
deploys), the guards are present and enabled, and the connection is a restricted runtime role. The
Celery worker runs the same check at `worker_init` and exits on failure.

## 2. Procedures

All commands from the directory containing `PE/` with the service's environment loaded. URLs come
from environment variables, never the command line (process lists are readable).

### 2.1 Fresh install

```bash
# 1. superuser, once (creates roles, takes PUBLIC's defaults away, PostGIS for commerce)
export PE_DB_ADMIN_URL=postgresql://postgres@db:5432/weespas
python -m PE.ops.db provision --service weespas --database weespas --passwords-from-env   # PE_DB_PASSWORD_WEESPAS_APP=… etc.
# 2. the migration job
export ALEMBIC_DATABASE_URL=postgresql://weespas_migrator:…@db:5432/weespas
python -m PE.weespas.scripts.db_migrate install        # create_all + stamp head, as the owner; grants; audit
# commerce
python -m PE.ops.db provision --service commerce --database commerce   # PE_DB_ADMIN_URL → the commerce database; postgis + pg_trgm
COMMERCE_MIGRATION_DATABASE_URL=postgresql://commerce_migrator:…@db/commerce \
  python -m PE.commerce.scripts.db_migrate apply
# twin (spatial core; PostgreSQL ≥ 14 + PostGIS ≥ 3 on the server). A DEDICATED, EMPTY database:
createdb -h db -U postgres twin
PE_DB_ADMIN_URL=postgresql://postgres@db:5432/twin \
  python -m PE.ops.db provision --service twin --database twin --passwords-from-env   # creates postgis
TWIN_MIGRATION_DATABASE_URL=postgresql://twin_migrator@db:5432/twin \
  python -m PE.twin.migrate apply --database twin         # refuses a populated non-twin database, edited migrations
TWIN_DATABASE_URL=postgresql://twin_api@db:5432/twin python -m PE.twin.schema_check --role runtime   # READY
```
Passwords: `--passwords-from-env` reads `PE_DB_PASSWORD_<ROLE>` and stores a client-computed
SCRAM-SHA-256 verifier — the clear text never reaches the server or its logs. Alternatively set them
with `\password <role>` in psql.

**Database identity assertions (M7 security hardening, 2026-12-06).** `provision` also creates the NOLOGIN
`<svc>_verifier` role and installs the verifier schema `pe_auth`. Who a Commerce / Weespas-document / twin-review
transaction acts for is then an assertion the DATABASE verifies; each issuer's PUBLIC key must be registered in each
database that accepts its assertions, or production start-up refuses (and the migrations refuse without the verifier):

```bash
python -m PE.ops.db.assertion_keys generate --private /secrets/authority-db.pem --public authority-db.pub.pem
PE_DB_ADMIN_URL=… python -m PE.ops.db assertion-key-register --service commerce --database commerce \
    --profile commerce-tenant --kid authority-2026-12 --public-key authority-db.pub.pem
# OD-30 (building-review acceptances): the same public key under the review key id, for commerce_references only
PE_DB_ADMIN_URL=… python -m PE.ops.db assertion-key-register --service commerce --database commerce \
    --profile commerce-review --kid authority-2026-12.review --public-key authority-db.pub.pem
PE_DB_ADMIN_URL=… python -m PE.ops.db assertion-key-register --service twin --database twin \
    --profile twin-session --kid authority-2026-12 --public-key authority-db.pub.pem
# Weespas: one key for the API (--profile weespas-api), another for the workers (--profile weespas-worker)
```
Issuer configuration: the session authority `AUTHORITY_DB_ASSERTION_KEY_PATH` / `_KID`; the Weespas API
`DB_ASSERTION_KEY_PATH` / `_KID` with `DB_ASSERTION_ISSUER=weespas-api`; the workers the same with their own key and
`weespas-worker`. Rotation and revocation (`assertion-key-revoke`), the threat model and costs:
[`docs/production-readiness/DATABASE_IDENTITY_ASSERTIONS.md`](../docs/production-readiness/DATABASE_IDENTITY_ASSERTIONS.md).
An existing installation: re-run `provision` (idempotent) before the release's migration.

### 2.2 Moving an existing database into the model (one time)

The previous release connects as one role (`OLD`) that owns everything.

1. **Back up** (§3) and keep the dump until step 6 is done.
2. `python -m PE.ops.db provision --service weespas --database <name> --legacy-role OLD` (superuser;
   `OLD` must be an ordinary login role — §1.2; a superuser-owned database is provisioned without it). Ownership of
   every object moves to `weespas_owner`; `OLD` keeps **DML only** so the running release keeps
   serving. Its start-up DDL would now fail: do not restart old instances after this point.
3. `python -m PE.weespas.scripts.db_migrate upgrade --legacy-role OLD` (migration job). Brings the
   schema to this release's head (installs any missing guard, e.g. on pre-`af132e7` installs).
4. Deploy this release with the new runtime credentials (§2.4). Start-up verifies them.
5. `python -m PE.ops.db retire-legacy --service weespas --database <name> --legacy-role OLD`; `OLD` can no longer connect.
6. `python -m PE.ops.db audit --service weespas` → `OK`. Optionally `DROP ROLE OLD` (after
   `REASSIGN OWNED BY OLD TO postgres` in each database if it created extensions).

Rollback before step 4: `ALTER … OWNER TO OLD` is not needed — restore from step 1's backup into a new
database, or re-run step 2's grants for `OLD`. After step 4 the previous release cannot boot (its
start-up DDL is refused): roll forward.

### 2.2a A legacy database that predates Alembic (`adopt-legacy`, one time)

The first revision (`25fdd2cab350`) is empty: it *assumes* the 17 legacy tables built by the initial
import's `create_all`. A database older than that — no `alembic_version`, fewer tables, `users` without
the `pending_*` / `notify_*` columns of `add_profile_fields.py` (the inspected `commercial` development
database has this shape) — cannot be stamped and upgraded: the chain fails inside (`user_sessions`
missing for `b2c3d4e5f6a7`, `users.pending_*` for `c9d0e1f2a3b4`) and rolls back. Instead:

```bash
python -m PE.ops.backup.pg_backup …                                    # 1. a verified backup first
python -m PE.ops.db provision --service weespas --database <name>      # 2. superuser: roles, ownership
python -m PE.weespas.scripts.db_migrate adopt-legacy --database <name> --dry-run   # 3. read the plan
python -m PE.weespas.scripts.db_migrate adopt-legacy --database <name>             # 4. migrator → owner
python -m PE.ops.db audit --service weespas --database <name>          # 5. → OK
```
Step 4 is ONE transaction: create the missing baseline tables and add the missing baseline columns
(models' types and defaults; additive only), stamp `25fdd2cab350`, `upgrade head`, then verify — every
pre-existing row and non-secret value unchanged (SHA-256 fingerprints per table, before vs. after), the
legacy OTP values cleared exactly as counted, the schema complete against the models — and only then
commit. Any failure (including a lock not obtained within `MIGRATION_LOCK_TIMEOUT`, default `30s`)
leaves the database exactly as it was. It refuses databases that are already under Alembic, that hold
tables / columns of post-baseline revisions without a stamp (an unknown intermediate state), that lack
the core legacy tables, or whose columns have incompatible types. Which physical database is the
production Weespas database (`commercial`, `weespas`, or another) is an operator decision; the tool
never infers it from the name.

### 2.3 Every deployment that changes the schema

Order: **back up → migrate → deploy → verify**. Migrations must be backward compatible with the
release still running (expand / contract: add columns/tables first, remove them one release later).
```bash
python -m PE.ops.backup.pg_backup --service weespas --dest …         # recovery point before the change
python -m PE.weespas.scripts.db_migrate upgrade                      # migration job, its own credential
python -m PE.ops.preflight --service weespas --expect-database weespas --backup-status …/latest.json \
    --restore-drill-status …/drill.json --server-check-status …/server-check.json   # in the NEW release's env
# roll the release; each instance's start-up verifies again; then:
python -m PE.ops.db audit --service weespas
```
A failed migration rolls back: `db_migrate upgrade` runs the whole chain in one transaction on one
connection, after checking the baseline contract (refusal up front if it is not met); lock waits are
bounded by `MIGRATION_LOCK_TIMEOUT` (default `30s`); `db_migrate` exits 2 and the running release is
unaffected. If a migration committed but the release is bad: Alembic
`downgrade` (same credential) if the revision supports it, else restore (§3.2) — never edit by hand.

### 2.3a Upgrading the backup credential of an existing installation (one time)

From any release with the `pg_read_all_data` backup role (≤ `c3493b4`):

1. Deploy this release's `ops/` to the hosts that run provisioning and backups.
2. `python -m PE.ops.db provision --service weespas --database <name>` (and `--service commerce --database <name>`)
   as the superuser. In one
   transaction it revokes `pg_read_all_data` from the backup role, sets NOINHERIT + BYPASSRLS, grants
   SELECT on every existing table / sequence / large object, installs the default privileges, and
   restricts large-object creation. Idempotent (two consecutive runs: identical effective privileges,
   tested); no row, trigger, runtime grant or unrelated role is touched.
3. Verify: `python -m PE.ops.db audit --service weespas` → `OK`, and with the backup credential
   `BACKUP_DATABASE_URL=… python -m PE.ops.db backup-check --service weespas` → `OK`.
4. Run `pg_backup` once by hand; `latest.json` must say `ok`.

**Detecting a failed or skipped upgrade:** `backup-check` / `audit` report `weespas_backup is a member
of pg_read_all_data … run provision`; the new `pg_backup` refuses to dump with that finding, so the
probe's `backup-stale` alert fires within its threshold. **Rollback:** not needed for data (nothing is
rewritten); to return to the old role, run the previous release's `provision` — not recommended.
Never grant `pg_read_all_data` back to fix a failing backup: run `provision`.

### 2.4 Credential rotation (no downtime)

Runtime / worker / authority / backup roles: `ALTER ROLE weespas_app PASSWORD '<SCRAM verifier>'`
(or `provision --passwords-from-env`) changes the password while existing connections stay open;
update the secret store, roll the processes (each reconnects with the new value), done. For a
zero-error rotation create `weespas_app_v2` with identical grants (add it to the model's `readwrite`),
switch processes over, then retire the old one. Migrator: rotate freely (only jobs use it). Backup
passphrase: new backups use the new passphrase; keep the old one until every backup encrypted with it
has aged out of retention. Revoking a leaked backup credential: `ALTER ROLE weespas_backup PASSWORD NULL` (or `NOLOGIN`) stops new
logins at once; then `SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename =
'weespas_backup'`, set a new password, update the backup host's PGPASSFILE. It never had write access,
so no data needs checking — only what it could read: its own database. Never put any of these in a repository, a CI variable visible to forks,
or a log.

### 2.5 Local development

`APP_ENV=development` (and `COMMERCE_ENV=development`) keep the single-role convenience: start-up
builds missing tables as the connecting role. The browser test stack (`ci/test-e2e.sh`) runs the full
production model instead.

A development environment that IS provisioned with the role model (runtime roles that cannot change the
schema) is installed and upgraded like production — `provision`, then each service's migration command —
and `dev/env/upgrade.sh` runs exactly that sequence for the three databases in one command
(`dev/env/README.md`; `dev/env/doctor.sh` is its read-only diagnosis). Two development-only behaviours of
the migration commands (2026-12-17, `ops/db/migration_preflight.py`; privileges unchanged):

* on a provisioned database the migrator (or the provisioning superuser) acts as the owner role even when
  `ALEMBIC_SET_ROLE` / `COMMERCE_MIGRATION_SET_ROLE` is not set — production always did; development used
  to fail with `no schema has been selected to create in` / `must be owner of table …`;
* every command checks, before it changes anything, that the credential may act as the owner, that the
  roles of this release's model exist, and that the extensions and the assertion verifier are installed —
  and refuses (exit 2) with the credential in use, the one needed and the exact command. A runtime
  credential is refused in development too.

Also: `db_migrate install` (Weespas) refuses a database that already holds tables (use `adopt-legacy`), and
creates the schema and its Alembic stamp in one transaction.

## 3. Backup and recovery

### 3.1 What is protected

| Data | Store | Backed up by | Notes |
|---|---|---|---|
| Weespas (identity, sessions, listings, payments ledger, audit chain) | PostgreSQL | `pg_backup --service weespas` | critical |
| Commerce (shops, listings, orders + event chain, receipts) | PostgreSQL + PostGIS | `pg_backup --service commerce` | critical |
| Twin spatial core (generations, provenance, lineage, observations, identity) | PostgreSQL + PostGIS | `pg_backup --service twin` (as `twin_backup`); drill: `pg_restore_drill --service twin` | the analytical InSAR generations it references stay in the InSAR store (row below) |
| Uploaded media (Weespas `UPLOAD_DIR`: `images/`, `videos/`, `avatars/`, `trade/images/`, `trade/videos/`) | local disk | `pg_backup --service weespas --media <UPLOAD_DIR>` — the SAME set as the database, §3.4 | remote object storage is NOT supported by this tool (§3.4.8) |
| InSAR risk data | DuckDB file | not by this tool | rebuildable from the pipeline; copy the file for faster recovery |
| Redis (OTP codes, rate limits, Celery queues) | memory | not backed up | ephemeral by design: losing it signs nobody in or out (SECURITY.md §11.12) |
| Keys, secrets | secret store | the secret store's own backup | never in a database backup |

### 3.2 Procedures

```bash
# backup (hourly from cron / systemd timer; the probe alerts on a stale or failed one)
export BACKUP_DATABASE_URL=postgresql://weespas_backup@db:5432/weespas   # password: PGPASSFILE
export BACKUP_PASSPHRASE_FILE=/run/secrets/pe-backup-passphrase           # chmod 600
export BACKUP_OFFSITE_CMD='aws s3 cp {file} s3://pe-backups/weespas/'     # or rclone, gsutil …
python -m PE.ops.backup.pg_backup --service weespas --dest /var/backups/pe/weespas --media /srv/pe/uploads

# restore drill (monthly, and after any change to the backup path) — an ISOLATED cluster only.
# A FULL recovery: the database AND the set's uploaded media (§3.4); the media destination must not exist.
export RESTORE_ADMIN_URL=postgresql://postgres@restore-host:5432/postgres
python -m PE.ops.backup.pg_restore_drill --service weespas \
    --manifest /var/backups/pe/weespas/weespas-<ts>.manifest.json --target-db weespas_drill_<date> \
    --media-dest /srv/pe-recovery/<date>/uploads --report drill.json
# database only (explicitly; the report then says full_recovery: false for weespas)
python -m PE.ops.backup.pg_restore_drill --service weespas --database-only \
    --manifest /var/backups/pe/weespas/weespas-<ts>.manifest.json --target-db weespas_drill_<date>
```
Status semantics (`latest.json`): `status` is `ok` only when a verified local set was written AND the
off-host copy succeeded (or none is required); `local` (`ok`/`failed`) and `offsite` (`ok` /
`not configured` / `failed: …`) are reported separately; `--require-offsite` turns "not configured"
into a failure (recommended in production). After writing, the set is verified COMPLETELY from disk
(below) and the run fails unless the result is `verified`; the manifest then records
`decrypt_verified`, `archive_verified` and the `pg_restore` major used. A failure leaves no clear text
and no unverified artifact. Pruning runs only after a fully successful run and only counts COMPLETE
sets (`--keep-min` ≥ 1), so it can never remove the only valid recovery copy.

**Verifying a set** (`pg_backup.verify_set`, one implementation used by the backup run, the CLI and
the restore drill): `python -m PE.ops.backup.pg_backup --verify-manifest <set>.manifest.json`

| Exit | State | Meaning |
|---|---|---|
| 0 | `verified` | manifest well-formed; every artifact a plain regular file inside the set directory (no absolute path, `..`, separator, hidden name or symlink — symlinks are refused, never followed) with its recorded size and SHA-256; each decrypts with `BACKUP_PASSPHRASE_FILE` to its recorded clear-text SHA-256; the database dump is **listed by a compatible `pg_restore --list`** (not older than the recorded `pg_dump`; TOC count equal to the one recorded at dump time); the media archive (format 2) has every member validated and hashed and matched file by file against its authenticated inventory, which belongs to THIS set (§3.4.2) — it is never given to `pg_restore` |
| 3 | `incomplete` | nothing failed, but not everything could be checked — no passphrase (ciphertext checksums only: `media.state` `checksum-only`), a manifest without `pg_dump_major`, or a **legacy media archive** without an inventory (`media.state` `archive-only`, code `legacy-media`: archive checksum + structure only, never per-file). **Not** a verified backup |
| 1 | `failed` | anything checked was wrong, or `pg_restore` is incompatible / unavailable |

The decrypted dump exists only during verification, in a fresh private directory (0700, file 0600,
created exclusively; `--verify-manifest` uses `$TMPDIR`) and is removed on success, failure, timeout
(default 1 h per tool invocation) and exception. A successful `pg_restore --list` proves the archive is
READABLE by that client, not that it restores into every server version: the restore drill keeps its
stricter source / target / client check, and runs this same complete verification (with its own,
target-checked `pg_restore`) before it creates the target database.

Versions: `pg_dump` must be ≥ the server's major (checked); `PG_BIN` is used when set, otherwise the
server's own `/usr/lib/postgresql/<major>/bin`, otherwise `PATH`. The manifest records the server and
`pg_dump` majors; the drill refuses — before creating anything — a target older than the source, a
`pg_restore` that cannot read the archive, or a `pg_restore` NEWER than the target server (PostgreSQL
18 client tools against a 14 server send `SET transaction_timeout`, which 14 rejects mid-restore).
The drill's `--status-file` records its outcome for the preflight; `--target-db` must be a plain
lower-case identifier.

Identities: the backup is taken by `<svc>_backup` (read-only, its own database only); the restore
runs as the TARGET cluster's superuser (`RESTORE_ADMIN_URL`), which provisions the role model first so
the dump's owners and grants resolve. The backup credential has no restore or administrative
privilege and must never be given one. The drill's data phase verifies row counts, the Alembic
revision, every large object's length and SHA-256, and that no sequence is behind the backup.
A real recovery is the drill pointed at the replacement server, followed by switching `DATABASE_URL`
of the services to it. It never overwrites an existing database and refuses the source cluster.

**Point-in-time recovery** (needed for RPO < the dump interval): `archive_mode=on` with
`archive_command` to off-host storage, a nightly `pg_basebackup`, and recovery with `restore_command`
+ `recovery_target_time` — the mechanism is proven locally on PostgreSQL 14
(`test_point_in_time_recovery_replays_archived_wal_to_a_chosen_instant`); archive storage needs the
hosting environment.

The JSON also carries `not_verified_codes` (`no-passphrase`, `no-pg-dump-version`, `legacy-media`) and,
for a set with media, `media.state` (`verified` / `archive-only` / `checksum-only` / `failed`) with
`files`, `dirs`, `content_bytes` and `sha256_verified` (how many files' SHA-256 matched the inventory).

### 3.2a Scheduling

The target is a successful recovery point at least every 60 minutes (RPO ≤ 60 min — a proposed
target, not yet verified on any production host). On a Linux host with systemd:

```ini
# /etc/systemd/system/pe-backup-weespas.service
[Service]
Type=oneshot
User=pebackup
EnvironmentFile=/etc/pe/backup-weespas.env      # BACKUP_DATABASE_URL (no password), PGPASSFILE,
                                                # BACKUP_PASSPHRASE_FILE, BACKUP_OFFSITE_CMD, PG_BIN
ExecStart=/opt/pe/venv/bin/python -m PE.ops.backup.pg_backup --service weespas \
          --dest /var/backups/pe/weespas --media /srv/pe/uploads --require-offsite
TimeoutStartSec=50min
# /etc/systemd/system/pe-backup-weespas.timer
[Timer]
OnCalendar=hourly
RandomizedDelaySec=120
Persistent=true
[Install]
WantedBy=timers.target
```
Without systemd (e.g. the inspected WSL environment, which does not run it): a crontab entry
`7 * * * * flock -n /run/lock/pe-backup-weespas /opt/pe/bin/backup-weespas.sh` (the wrapper loads the
same environment file). On a Windows-hosted PostgreSQL, a Task Scheduler task (hourly, "run whether
user is logged on or not", stop if running longer than 50 min) invoking the same command. The probe's
`backup_status` check (`max_age_s: 5400`) alerts when a run is missed or fails, whatever the scheduler.
The monthly restore drill: a separate timer on the isolated restore host with
`--status-file /var/backups/pe/weespas/drill.json --drop-after`.

### 3.3 Objectives and retention (proposed; see the report for measured values)

| | Proposed target | Mechanism |
|---|---|---|
| RPO | ≤ 1 h | hourly `pg_backup` (recovery point = the dump's snapshot); ≤ minutes with WAL archiving |
| RTO | not agreed — no target is claimed | restore drill procedure (database + media, §3.4); measured drill durations and projections per media volume: DISASTER_RECOVERY_REPORT.md |
| Backup age alert | > 1 h 30 min since the last good recovery point | probe `backup_status` (`max_age_s: 5400`) |
| Retention (proposal, needs business / legal sign-off) | hourly 72 h, daily 35 days, monthly 12 months | local `--keep-days 3`; daily / monthly tiers by the off-host bucket's lifecycle rules |

Retention rationale: 72 h of hourly points covers a weekend incident detected late; 35 days of dailies
covers a monthly reconciliation cycle; 12 monthlies cover year-end. Payment and audit records are kept
in the **live** database (append-only); backups are not the archive of record, so backup retention can
stay short — which also bounds how long erased personal data survives in backups (Kenya Data Protection
Act 2019, data minimisation). Legal record-keeping periods must be confirmed by counsel before launch.

### 3.4 Uploaded media: one recovery set with the database

Weespas stores uploads on the local filesystem under `UPLOAD_DIR` (default `uploads`, relative to the
process directory): `images/` and `videos/` (property media and their worker-made `.webp` / `.jpg`
thumbnails), `avatars/`, `trade/images/` and `trade/videos/` (commerce seller-console media). The
database holds each file's location as the URL it is served under, `/uploads/<path>`, and `main.py`
serves `UPLOAD_DIR` at `/uploads` — the SAME directory the upload endpoints write to (before this
change the mount was hard-wired to `./uploads`, so a recovered deployment pointed at a restored
`UPLOAD_DIR` would have served the process directory instead, silently).

**Private property documents are a second, separate store — NOT in this recovery set yet.** Floor plans and other
documents an owner uploads to a listing (privacy policy §2.3; `weespas/routers/property_documents.py`) are written to
`PRIVATE_DOCUMENT_DIR` (default `private_documents`, relative to the process directory; mode 0700, files 0600). It
must lie **outside** `UPLOAD_DIR` — the application refuses to start when it does not, because everything under
`UPLOAD_DIR` is served publicly. The files leave only through the authorised download route. The API and the Celery
worker that runs `documents.retention_sweep` need the same `PRIVATE_DOCUMENT_DIR`. `pg_backup --media` does **not**
include this directory: until that is built, back it up with the database by the operator's own means (the rows are
in `property_documents`; a row whose file is missing answers 404), and restore both together.

#### 3.4.1 Backup: database + media into one set

```bash
export BACKUP_DATABASE_URL=postgresql://weespas_backup@db:5432/weespas
export BACKUP_PASSPHRASE_FILE=/run/secrets/pe-backup-passphrase
python -m PE.ops.backup.pg_backup --service weespas --dest /var/backups/pe/weespas --media /srv/pe/uploads
#   optional: --media-compress-level 0..9 (default 0 — see below)
```

One run writes `<set>.dump.gpg`, `<set>.media.tar.gz.gpg` and, only after BOTH verified completely,
`<set>.manifest.json` (until then it exists only as a hidden `.<set>.manifest.json.pending`, which no
reader treats as a set; a failure removes everything the run wrote). In order:

1. the database snapshot (unchanged, §3.2) — and, in the SAME snapshot transaction, every
   `/uploads/…` reference of the database (`ops/backup/media_refs.py`: `property_images.url`,
   `.thumbnail_url`, `property_videos.url`, `.thumbnail_url`, `.streaming_url`, `users.avatar`,
   `agents.agent_profile_picture`, `property_categories.icon_url`);
2. the media archive, streamed in one pass — stat the whole tree; read each file ONCE (opened
   relative to its directory, `O_NOFOLLOW`; `fstat` before and after: same inode, size, mtime, ctime;
   no growth, no truncation) through tar → gzip → gpg; nothing clear-text is written to disk; stat the
   whole tree again. The three views must be identical, otherwise the run fails with `SourceChanged`
   (a file added, removed, replaced, truncated or rewritten during the run). Files modified within 2 s
   of the start are also re-read and re-hashed at the end: a same-size rewrite inside one timestamp
   tick would otherwise leave size, mtime and ctime unchanged (`recently_modified_files_rehashed`). A symlink, FIFO, socket,
   device or non-UTF-8 name fails it with `UnsupportedSource` (nothing is silently skipped);
3. the **inventory** — every directory, and every file's relative path, size and SHA-256, computed
   from the bytes actually archived — is the archive's last member, together with the set it belongs to
   (`set_id`, `service`, the dump's clear-text SHA-256);
4. the **reference check**: every local reference of step 1 must be a file of the inventory, with the
   database's recorded size where it records one (`file_size`). Otherwise the two artifacts are not one
   recovery point (a file deleted after the snapshot, typically) and the run fails;
5. complete verification of the written set from disk (§3.2 + §3.4.2), then publication.

The manifest's `media` entry records `format` (`weespas-media-archive/2`), `files`, `dirs`,
`content_bytes`, `bytes_plain` / `sha256_plain` (the clear-text archive), `bytes` / `sha256` (the
ciphertext), `inventory_sha256`, `compress_level`, `source_change_check`, `reference_check` (per domain
counts; `external` = http(s) URLs, never treated as local paths) and `verified`. `latest.json` adds
`media_file`, `media_files`, `media_content_bytes` and `media_seconds`.

Encryption: the same gpg symmetric AES256 / S2K SHA512 parameters as the dump; for the media artifact
only, gpg's own compression layer is off (`--compress-algo none`: the payload is a gzip stream of
already-compressed media). Compression: gzip level **0** by default (stored deflate blocks: a valid
gzip/tar). An in-process OpenPGP implementation was built, proven gpg-compatible and measured in the
2026-11 follow-up: on the 1 GiB / 10 000-file workload it was no faster (verify 86.8 vs 85.4 MiB/s) and
slower for backup (64.1 vs 73.5 MiB/s) — gpg runs in its own process, outside the Python GIL — so it was
removed; gpg remains the only encryption implementation (DISASTER_RECOVERY_FOLLOWUP_REPORT.md). Measured on this hardware, deflate of incompressible data runs at 22 MiB/s (level 1) and
reduces it by 0.03 % — JPEG / WebP / AVIF / MP4 / WebM do not compress; `--media-compress-level`
trades that throughput for size when the media is compressible.

#### 3.4.2 Verification of the media artifact

`pg_backup --verify-manifest` (and the drill's `artifacts` phase) decrypt the media artifact once and,
streaming: check the ciphertext size and SHA-256; the clear-text size and SHA-256; that it is a
gzip tar whose every member is a directory or regular file named `files/<safe path>` or the one
`INVENTORY.json` (absolute, `..`, backslash, drive-prefixed, empty-component, control-character,
over-long or non-UTF-8 names, links, devices, FIFOs, sparse members, duplicates and names equal after
Unicode NFC normalisation are refused); that every file's size and SHA-256 equals its inventory
entry, with nothing missing and nothing extra; that the inventory's own SHA-256, file count and byte
total equal the manifest's and that it names this set. A wrong passphrase, a damaged or modified
ciphertext (gpg's integrity check), a truncated stream, data after the gzip member, or any of the above
is `failed`. Reading runs in three threads (read; SHA-256 of the clear-text archive + the tee of the
retained copy; inflate) and inflation is BOUNDED (`max_length` = 1 MiB per call): a decompression bomb
cannot grow memory (before the 2026-11 follow-up, tarfile's `r|gz` inflated each 1 MiB block without a
bound — one hostile block could expand to ~1 GiB).

The inventory is authenticated by the encryption: changing it means producing a new ciphertext, which
needs the passphrase; the binding to `set_id` and the dump's SHA-256 means a genuine media artifact of
ANOTHER set does not verify against this manifest. **Legacy sets** (media written before format 2, no
inventory) verify as `archive-only` → state `incomplete`: their per-file content cannot be established
from the archive itself (an inventory computed from the same archive would prove nothing), so the
drill refuses to restore their media and they are never reported as per-file verified.

#### 3.4.3 Consistency guarantees — and what they are not

Guaranteed by a successful run: (a) the media tree did not change at all while it was archived (start
scan = bytes read = end scan), so the archive is a point-in-time image of the tree; (b) every file the
database SNAPSHOT references is in that image, with its recorded size; (c) the two artifacts are bound
to each other (inventory → dump SHA-256). The database snapshot is taken BEFORE the media scan, so files
uploaded between the two are in the archive but unreferenced (reported as `unreferenced_archive_files`
— harmless, as are `trade/*` files, which only the commerce database references).

NOT guaranteed: an atomic cross-resource snapshot. The application writes a file and then commits its
row (uploads), and unlinks a file and then deletes its row (deletions), without any coordination
mechanism; there is no write-freeze or maintenance mode in Weespas today. The checks above turn every
inconsistency they can observe into a FAILED backup — never into a published one — but under steady
upload traffic a media backup will fail (any upload during the archive window is a source change).
For a backup that must succeed, quiesce media writes (ops/RUNBOOKS.md, "consistent-media-backup"):
stop the Weespas API instances and the Celery `media` workers for the window, confirm nothing is
writing, back up, restart. No lock is introduced that only the backup would honour.

Recommended schedule (a proposal, not verified in production): the hourly database-only backup for
the RPO (§3.2a), plus a database + media set in a quiesced window (e.g. nightly). A failed media run
never prevents the database-only timer from producing its sets.

#### 3.4.4 Restoring: database + media drill, and a real recovery

```bash
export RESTORE_ADMIN_URL=postgresql://postgres@restore-host:5432/postgres   # ISOLATED cluster
export BACKUP_PASSPHRASE_FILE=/run/secrets/pe-backup-passphrase
python -m PE.ops.backup.pg_restore_drill --service weespas \
    --manifest /var/backups/pe/weespas/weespas-<ts>.manifest.json \
    --target-db weespas_drill_<date> --media-dest /srv/pe-recovery/<date>/uploads \
    [--media-dir-mode 750 --media-file-mode 640] [--media-reserve-gib 10] [--drop-after] --report drill.json
# media alone (no database): verify + restore into a new directory
python -m PE.ops.backup.media_archive restore --manifest …/weespas-<ts>.manifest.json --dest /srv/pe-recovery/<date>/uploads
python -m PE.ops.backup.media_archive verify  --manifest …/weespas-<ts>.manifest.json
```

The destination: an absolute path that does **not exist** (an existing directory — even an empty one —
a file or a symlink is refused untouched) whose parent exists; it may not overlap the backup's recorded
`source_dir` or this process's `UPLOAD_DIR`. Phases: `artifacts` (§3.2 + §3.4.2; the verified dump AND
the verified clear-text media archive are kept in the drill's private 0700 work directory — the media
is decrypted exactly once) → `provision` → `restore` → `model` → `data` → **`media`** → `app`.
Anything invalid stops the drill in `artifacts`, before any database, role or media directory exists.

`media` (`media_archive.restore_archive`): a lock (`.<name>.restore.lock` beside the destination; the
drill holds `.<name>.drill.lock` from its first check, so a second drill of the same destination is
refused before it provisions anything); a free-space check (content + 4 KiB per entry + the reserve);
extraction into a fresh `.<name>.restore-<id>` directory (0700) beside the destination — same
filesystem — every directory and file created relative to its parent's fd with `O_NOFOLLOW`, files
`O_EXCL`, modes from `--media-dir-mode` / `--media-file-mode` (never the archive's; owner = the user
running the restore); every extracted file re-read from disk and its SHA-256 compared with the
inventory; a stat walk (nothing missing, nothing extra, no link or special file); `syncfs`; then ONE
`renameat2(RENAME_NOREPLACE)`: the destination appears complete or not at all and is never replaced
(also not an empty directory). On a platform without `renameat2` the restore refuses to publish. Any
failure removes the staging directory (only after checking it is still the one created — same
inode, owned by us) and reports whether that cleanup succeeded.

`app`: the service starts with `UPLOAD_DIR` = the restored root and must prove that its `/uploads`
mount serves exactly that directory (`mount_is_restored_root`), that every database media reference
resolves beneath it (component by component, `O_NOFOLLOW`; a reference with `..`, a backslash, or a
symlink leading outside counts as an escape / missing file) with the database's size and the
inventory's SHA-256, that up to 3 referenced files per domain (≤ 16 MiB) come back byte-identical
through `GET /uploads/<path>`, that a missing file answers 404 and a traversal is not served.

**A real recovery** is the same command pointed at the replacement server with the production media
location as `--media-dest` (it must not exist yet: restore beside it and switch, never into it), then
`UPLOAD_DIR=<that directory>` for the API and the Celery `media` workers (ops/RUNBOOKS.md, "restore").
Make the restored tree readable by the service user: run the restore as that user, or choose
`--media-file-mode 640` / `--media-dir-mode 750` and give the directory to the service's group.

#### 3.4.5 Reading the report

| Field | Meaning — success requires |
|---|---|
| `recovery_scope` | `database+media` (with `--media-dest`), `database-only (explicit)` or `database-only` |
| `full_recovery` / `full_recovery_reason` | `true` only when every phase passed AND everything the service needs came back; a Weespas drill without media is `false` ("the application's uploads are NOT recovered") even if every phase passed |
| `database_artifact.state`, `media_artifact.state` | `verified` |
| `media_restore.expected_files` / `files`, `expected_bytes` / `bytes` | equal |
| `media_restore.sha256_verified` | = `expected_files` (each file re-read from disk and matched) |
| `media_restore.missing` / `unexpected` / `mismatched` / `dir_differences` | 0 |
| `media_restore.archive_matches_verified_artifact`, `archive_sha256` | true; = the manifest's `media.sha256_plain` |
| `media_references.resolved` / `local_files_referenced` | equal; `missing` = `path_escapes` = `sha256_mismatch` = 0 |
| `media_references.mount_is_restored_root` | true (`mount_root` is the destination) |
| `media_references.by_domain`, `unreferenced_domains` | per media domain; `trade/*` is restored and inventory-verified but its references live in the separate commerce database — check them with §3.4.11 |
| `phases.<name>.seconds`, `rto_seconds` | measured durations (`rto_seconds`: artifacts start → app check passed) |
| `cleanup_errors` | absent; present = the drill failed (`failed: cleanup`) |

#### 3.4.6 Failures

| Symptom | Meaning | Action |
|---|---|---|
| `gpg failed to decrypt … (wrong passphrase or damaged file)` | wrong `BACKUP_PASSPHRASE_FILE`, or the ciphertext was modified | use the right passphrase; a modified file: take the previous set (and investigate) |
| `SHA-256 does not match the manifest`, `not a readable gzip tar`, `do not match its inventory`, `unsafe member name`, `belongs to another backup set` | corrupted, truncated or tampered artifact | never restore it; use another set; preserve it for investigation |
| `already exists` / `in progress` / `overlaps` | destination refused; nothing was touched | choose a new path (or wait for the other restore) |
| `not enough free space` | below content + overhead + reserve | free space elsewhere or use another filesystem; never lower the reserve to squeeze a restore in |
| `writing … failed: No space left on device` / interrupted restore | staging removed (`staging_cleanup: removed`), destination absent | fix, re-run into the same (still non-existent) path |
| `staging cleanup FAILED` | the restore failed AND its `.<name>.restore-<id>` could not be removed | remove that directory by hand after checking it is the one named in the report |
| `SourceChanged` / `not one recovery point` (backup) | media changed during the run / a referenced file is missing | quiesce media writes and re-run (RUNBOOKS) |
| `UnsupportedSource` (backup) | links / special files in `UPLOAD_DIR` | the application never creates them: investigate, move them out |

#### 3.4.7 Cleaning up disposable recovery resources

`--drop-after` drops the drill database and removes the restored media directory — the latter only if
it is still the directory this drill published (inode recorded at publication). By hand: `DROP DATABASE
weespas_drill_<date>` on the restore cluster, and `rm -r /srv/pe-recovery/<date>` after checking the
path is the report's `media_destination`. Never point a cleanup at a path that a report does not name.
The drill's private work directory (retained dump and media archive) is always removed; a failure to
remove it is reported and fails the drill.

#### 3.4.8 Not supported

Remote object storage (S3, GCS, Cloudinary …) — `routers/media.py` mentions it as a future option; no
integration exists and none is claimed. Media referenced by absolute http(s) URLs (seed photos, a
`MEDIA_ORIGINS` CDN) is outside the local backup and reported as `external`. Commerce media recovery as
part of a Weespas set: the commerce database is a separate set (§3.4.11). Non-UTF-8 file names,
links and special files in `UPLOAD_DIR` (the backup fails). A platform without `renameat2`. Legacy
(pre-inventory) media archives are not restored by the drill.

Known application limitation (not changed here): the delete endpoints of `routers/media.py` locate a
file as `UPLOAD_DIR.parent / <url without the leading slash>`, which is correct only when the last
component of `UPLOAD_DIR` is `uploads`. Name the restored directory `…/uploads` (as in every example
above) or deleting a recovered image leaves its file behind.

#### 3.4.9 Disk safety for recovery drills and benchmarks

Before a drill or benchmark, compute its peak temporary storage and require it **plus a 10 GiB
reserve** to be free on every filesystem involved (`df -B1 --output=avail <dir>`). For media of `C`
bytes (assume no compression):

| Operation | Peak on the work / destination filesystem |
|---|---|
| backup with `--media` | ciphertext `C` (+ the dump) — no clear-text archive is written |
| verify (`--verify-manifest`) | the clear-text dump only; the media is streamed |
| drill / `media_archive restore` | retained clear-text archive `C` + restored tree `C` + 4 KiB per file/dir (+ dump, + the database) |
| benchmark of a workload | fixture `C` + set `C` + retained `C` + restored `C` (W2, 5 GiB: ≈ 20 GiB + 10 GiB reserve) |

The drill re-checks this itself (`storage` in the report; `--media-reserve-gib`, default 1, 10 for the
benchmarks) and refuses to start below it. Watch free space during long runs (`watch -n 5 df -h`). The
drill creates only: the target database, the provisioned roles (prefix), `<dest>` and its
`.<name>.restore-<id>` / `.<name>.*.lock` siblings, and a `pe-drill-*` work directory in `$TMPDIR` —
anything else (repository, worktrees, other databases, existing uploads, caches) is never its to
delete.

**The shared benchmark lock (implemented and enforced).** `/tmp/weespas-disaster-recovery-benchmark.lock`
is one host-wide lock for every worktree, user and process (`ops/backup/benchmarks/bench_lock.py`:
exclusive, NON-blocking `flock`; opened `O_NOFOLLOW`, must be a singly linked regular file still named
by the path; never unlinked; released when the descriptor closes — also when the holder crashes or is
killed). Who takes it, before creating anything:

| Entry point | Lock | Refusal |
|---|---|---|
| `dr_bench probe` / `media` / `drills` / `dbonly` (`HEAVY_COMMANDS`) | taken first — before the run directory, fixtures, databases, restore destinations or the report — held until the report is published | at once (< 1 s, never waits): no run directory, the `--out` report not created or overwritten, JSON diagnostic on stdout + stderr, **exit 75**; no `flock` available: **exit 69** (fail closed) |
| `pytest weespas/tests/postgres` (and `ci/test-backend.sh weespas-postgres`) | session fixture `_shared_benchmark_lock`, before any test cluster starts | the session stops with **exit 75**; no cluster or database is created |
| `dr_bench env` / `plan` | none — they only read system facts and write their small report | — |
| ordinary unit tests (`weespas/tests/*.py`) | none | — |

After the lock, the runner's storage preflight measures free bytes on every filesystem the run uses —
`--work`, `$TMPDIR` (PostgreSQL clusters) and the report's directory — against what it will put there
(`PEAK_ESTIMATE` + `PG_ESTIMATE`) plus 10 GiB, and refuses with a `NOT VERIFIED` report and **exit 74**
before creating anything. During the run a sampler thread measures all of them every 2 s; after a
breach no further step starts (`NOT VERIFIED`). The report's `space` section lists each filesystem's
mount point, initial and minimum free bytes and sample count. Cleanup removes only directories this
run recorded (device + inode, owner checked, symlinks never followed); the run directory itself is
`rmdir`-ed (never recursive) only if it is still that inode; any cleanup failure makes the run `FAILED`.
To run the benchmarks on a shared host just start them; on exit 75, retry later.

#### 3.4.11 Commerce media references (a separate recovery set)

Commerce has its OWN database and backup set (`pg_backup --service commerce`); a Weespas set never
contains it. Its `listings.media_urls` (JSON array of URLs in a Text column), `shops.avatar_url` and
`shops.banner_url` hold `/uploads/trade/…` URLs that point INTO the Weespas media root (uploaded through
Weespas `POST /api/v1/media/trade`). A Weespas drill restores and inventory-verifies those files
(`trade/images`, `trade/videos`) but cannot check those references; Commerce never writes or deletes
files there. After restoring BOTH — the commerce drill and the Weespas database + media drill — check
the cross-set references (read-only SELECTs; the URL comes from the environment):

```bash
export COMMERCE_CHECK_DATABASE_URL=postgresql://postgres@restore-host:5432/commerce_drill_<date>
python -m PE.ops.backup.media_refs check --service commerce --media-root /srv/pe-recovery/<date>/uploads
# exit 0: every local reference resolves beneath the root (O_NOFOLLOW, component by component);
#      1: findings (missing, escaping, malformed media_urls JSON, missing tables); 2: could not run
```

The two sets are taken at different times, so a commerce reference to a Weespas upload made after the
Weespas set's recovery point is reported missing: that is a real data-loss finding of the pair of sets,
not a tool error. Consistent pairs need both backups inside one quiescence window (ops/RUNBOOKS.md).
Commerce media recovery is therefore NOT claimed as part of a Weespas recovery.

#### 3.4.10 Performance figures

docs/production-readiness/DISASTER_RECOVERY_REPORT.md and DISASTER_RECOVERY_FOLLOWUP_REPORT.md (re-measured with
interleaved native references; the backup / verify / restore throughput targets are still FAILED) have the measured backup / verify / restore
throughputs and full-drill durations for the synthetic workloads (1 GiB / 10 000 files, 5 GiB /
10 000 files, 1 GiB / 50 000 files) and projections to 10 and 100 GiB. They are measurements on one
WSL2 laptop with synthetic media — inputs for an RTO decision, not a production RTO: none has been
agreed (§3.3) and no production media volume is known.

## 4. Monitoring

| Signal | Where | Alert |
|---|---|---|
| Liveness | `GET /health` (Weespas, Commerce, InSAR, Mobility); the twin API: `GET /healthz` | — (orchestrator restarts) |
| Readiness | `GET /health/ready` — Weespas: database primary, Redis, verified schema; authority process: database; Commerce: database, Redis, schema. The twin API: `GET /readyz` (database and session authority) — not in `ops/monitoring/probe.example.json`; the twin route is not exposed by default | probe `http`, critical |
| Session authority | `GET /health/authority` (Weespas, Commerce, InSAR) | probe `http`, critical (SECURITY.md §11.12) |
| Request rate, errors, latency | Weespas `GET /metrics` (`weespas_http_requests_total`, `…_duration_seconds`); every service: one JSON `http.request` record per request (route template, status, duration_ms, request_id) | Prometheus / log pipeline (hosting) |
| DB pool saturation | `weespas_db_pool_connections{pool,state}` | hosting |
| Background jobs | Celery heartbeat (`monitoring.heartbeat` every 60 s → Redis), queue lengths, `celery.task_failed` log records | probe `redis_key_age` (critical), `redis_list_len` |
| Backups | `latest.json` of `pg_backup` | probe `backup_status`, critical |
| Security events | 401/403/429 by route in the metrics and access records; `session_authority.*`, `schema_check.finding`, `health.not_ready` warnings | log pipeline (hosting) |
| Deploy / migration | `db_migrate` / `preflight` exit status and output | the deployment pipeline |

The probe runs **outside** the services (`--once` from a systemd timer every 30 s, or `--loop`),
alerts after 2 consecutive failures, repeats every 30 min while firing, and sends RESOLVED. Webhook
URLs come from environment variables. Example config: [`monitoring/probe.example.json`](monitoring/probe.example.json).
`/metrics` is off unless `METRICS_TOKEN` is set, then bearer-only; the gateway also blocks it.

Logs: in production every process writes one JSON object per line to stderr (`LOG_FORMAT=json`,
`LOG_LEVEL`), with `request_id`; bearer tokens, JWTs, URL passwords and `password/secret/token=` values
are redacted before output. uvicorn's own access log (which prints query strings) is lowered to WARNING.
Run uvicorn with `--no-access-log` as well.

Not yet configured (hosting): a metrics scraper / time-series store, a log pipeline, the alert
destinations (Slack / PagerDuty / SMS), external uptime checks, multi-worker metric aggregation
(`/metrics` is per process).
