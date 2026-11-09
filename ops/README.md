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
`payment_ledger`, the revocation invariants on `auth_sessions` and `users.auth_epoch` — bind every
role except the **owner** of the tables and superusers. Until this model the application connected as
that owner (it created the tables at start-up), so one stolen application credential could
`ALTER TABLE … DISABLE TRIGGER`, replace a guard function, or `TRUNCATE` the ledger. Commerce was the
same, and its order event log and receipts had no protection at all.

### The model (per database; Weespas shown, Commerce is `commerce_*` with one runtime role)

| Role | Login | Owns | Can | Used by |
|---|---|---|---|---|
| `weespas_owner` | **NOLOGIN** | the database, schema `public`, every table / sequence / function / type | everything on its objects | nobody directly — reached only by `SET ROLE` |
| `weespas_migrator` | yes, NOINHERIT | nothing | nothing until `SET ROLE weespas_owner` | `db_migrate` / Alembic jobs only |
| `weespas_app` | yes | nothing | SELECT/INSERT/UPDATE/DELETE on tables except UPDATE/DELETE on `notification_audit`, `payment_ledger`; USAGE/SELECT on sequences | the API (`PE.weespas.main`) |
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
`receipts`), `commerce_backup`. PostGIS and pg_trgm are created by provisioning (superuser).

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
| Backups | `BACKUP_DATABASE_URL` | `*_backup` |
| Provisioning / restore drills | `PE_DB_ADMIN_URL` / `RESTORE_ADMIN_URL` | a superuser (never stored with any service) |
| InSAR (DuckDB), Mobility (Redis) | — | no PostgreSQL access |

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
```
Passwords: `--passwords-from-env` reads `PE_DB_PASSWORD_<ROLE>` and stores a client-computed
SCRAM-SHA-256 verifier — the clear text never reaches the server or its logs. Alternatively set them
with `\password <role>` in psql.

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
2. `python -m PE.ops.db provision --service weespas` (and `--service commerce`) as the superuser. In one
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

## 3. Backup and recovery

### 3.1 What is protected

| Data | Store | Backed up by | Notes |
|---|---|---|---|
| Weespas (identity, sessions, listings, payments ledger, audit chain) | PostgreSQL | `pg_backup --service weespas` | critical |
| Commerce (shops, listings, orders + event chain, receipts) | PostgreSQL + PostGIS | `pg_backup --service commerce` | critical |
| Uploaded media | `uploads/` (local disk) | `pg_backup --media uploads/` | object storage recommended |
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

# restore drill (monthly, and after any change to the backup path) — an ISOLATED cluster only
export RESTORE_ADMIN_URL=postgresql://postgres@restore-host:5432/postgres
python -m PE.ops.backup.pg_restore_drill --service weespas \
    --manifest /var/backups/pe/weespas/weespas-<ts>.manifest.json --target-db weespas_drill_<date> --report drill.json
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
| 0 | `verified` | manifest well-formed; every artifact a plain regular file inside the set directory (no absolute path, `..`, separator, hidden name or symlink — symlinks are refused, never followed) with its recorded size and SHA-256; each decrypts with `BACKUP_PASSPHRASE_FILE` to its recorded clear-text SHA-256; the database dump is **listed by a compatible `pg_restore --list`** (not older than the recorded `pg_dump`; TOC count equal to the one recorded at dump time); the media archive is a readable gzip tar with the recorded file count (it is never given to `pg_restore`) |
| 3 | `incomplete` | nothing failed, but not everything could be checked — no passphrase (ciphertext checksums only), or a manifest without `pg_dump_major`. **Not** a verified backup |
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
| RTO | not agreed — no target is claimed | restore drill procedure; drill durations measured on the 657-row synthetic dataset only (DATABASE_REMEDIATION_REPORT.md) |
| Backup age alert | > 1 h 30 min since the last good recovery point | probe `backup_status` (`max_age_s: 5400`) |
| Retention (proposal, needs business / legal sign-off) | hourly 72 h, daily 35 days, monthly 12 months | local `--keep-days 3`; daily / monthly tiers by the off-host bucket's lifecycle rules |

Retention rationale: 72 h of hourly points covers a weekend incident detected late; 35 days of dailies
covers a monthly reconciliation cycle; 12 monthlies cover year-end. Payment and audit records are kept
in the **live** database (append-only); backups are not the archive of record, so backup retention can
stay short — which also bounds how long erased personal data survives in backups (Kenya Data Protection
Act 2019, data minimisation). Legal record-keeping periods must be confirmed by counsel before launch.

## 4. Monitoring

| Signal | Where | Alert |
|---|---|---|
| Liveness | `GET /health` (all services) | — (orchestrator restarts) |
| Readiness | `GET /health/ready` — Weespas: database primary, Redis, verified schema; authority process: database; Commerce: database, Redis, schema | probe `http`, critical |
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
