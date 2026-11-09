# Incident runbooks

One section per alert of `ops/monitoring/probe.py` (the anchor is the alert's `runbook` field) and per
failure the services refuse to start on. Every runbook: what it means, impact, first checks, actions,
and what NOT to do. Escalation: on-call engineer → backend lead → founder; a security-relevant cause
(credential, guard, audit chain) is always escalated, and its timeline recorded.

## weespas-not-ready

`GET /health/ready` on the Weespas API is not 200 (or the process is unreachable) twice in a row.

* **Impact.** The body names the failing check. `database`: every signed-in request on Weespas,
  Commerce and InSAR is refused with 503 (fail closed). `redis`: one-time-code sign-in and sign-up
  answer 503; password sign-in still works. `schema: not checked`: the process never finished
  start-up.
* **Check.** `curl -s http://<instance>/health/ready`; the process log (`health.not_ready`,
  `schema_check.finding`, `database.unavailable`); `GET /health/authority`.
* **Act.** Database: is the primary up and reachable, is `DATABASE_URL` the primary (a standby is
  refused), is the pool exhausted (`weespas_db_pool_connections{state="checked_out"}`)? Redis: restart
  or fail it over — no auth state needs restoring (SECURITY.md §11.12). Unreachable process: restart
  it; if it exits at start-up, see *start-up refused* below.
* **Never** disable the session authority, or switch `DATABASE_SCHEMA_STARTUP`, to "restore service".

## authority-not-ready

The session authority process's `/health/ready` (or `/health/authority` of any service) fails.
Every protected request on Commerce and InSAR is refused. Follow SECURITY.md §11.12 "Monitoring and
runbook": check the primary, `AUTHORITY_DB_POOL_SIZE`, lock contention on `users` / `auth_sessions`,
and that commerce / InSAR reach the authority's internal address with their own secret.

## commerce-not-ready

`/health/ready` of Commerce fails. `database`: the commerce database is unreachable (every request
503). `redis`: money actions (orders, settlement) are refused — the denylist fails closed. Restart
Redis / restore connectivity; nothing needs restoring.

## celery-heartbeat-stale

The `pe:monitor:celery_heartbeat` key is older than its threshold (300 s) or missing.

* **Meaning.** No `monitoring.heartbeat` task ran for 5 minutes: beat is down, the broker is not
  delivering, no worker consumes the `default` queue, or the backlog is so deep a 1-minute task
  waits minutes. Billing reconciliation, OTP delivery offload, analytics and feeds are stalled.
* **Check.** `scripts/run_beat.sh` / `run_workers.sh` processes; `celery -A PE.weespas.core.celery_app
  inspect ping`; queue lengths (the `celery-backlog` check); worker logs for `celery.task_failed` and
  `worker refusing to start` (start-up verification failed: see below).
* **Act.** Restart beat / the worker of the affected queue. A worker that exits at start-up with
  `DatabaseNotReady` has the wrong credential or an unmigrated database.

## celery-backlog

A Celery queue is longer than its threshold. Find the queue (`detail` names the deepest). Scale its
workers (`run_workers.sh`), look for a task failing and retrying in a loop (`celery.task_retry`), or a
dependency it waits on (Daraja for `billing.*`, SMS provider for `auth.*`).

## backup-stale

The newest backup's status file says `failed`, is missing, or its recovery point is older than the
threshold (5400 s = the 1 h RPO + a dump's run time + margin).

* **Impact.** Data written since the last good recovery point would be lost in a disaster (RPO
  breached).
* **Check.** `latest.json` → `error`; the backup job's log; disk space in `--dest`; the backup role
  can connect (`psql` as `weespas_backup`); the passphrase file exists with mode 600; `offsite` result.
* **Act.** Fix the cause and run `pg_backup` by hand now; confirm `latest.json` is `ok` and the probe
  resolves. If off-host upload failed, the local copy is valid: ship it by hand.
* **`error` starts with `refusing to back up with this credential`** — the credential check found:
  | Finding | Cause | Fix |
  |---|---|---|
  | `is a member of pg_read_all_data … run provision` | installation not upgraded to the per-database backup role | `python -m PE.ops.db provision --service <svc>` (ops/README.md §2.3a) |
  | `lacks SELECT on table X` / `on sequence X` / `cannot read large object N` | an object not created by the migration path (by hand, as another role) | `python -m PE.ops.db provision` (reassigns ownership, re-grants) |
  | `has SUPERUSER`, `has INSERT…`, `owns …`, `GRANT OPTION`, `may EXECUTE …lo_create` | `BACKUP_DATABASE_URL` names the wrong (or a tampered) role | point it at `<svc>_backup`; if the role itself drifted, `provision`, and treat a widened backup role as a security incident |
  | `lacks BYPASSRLS but row-level security is enabled on …` | provisioning not re-run since RLS was introduced on a table | `provision` |
* **Never** "fix" it by writing an unencrypted dump or by giving the backup role more privileges
  (above all not `pg_read_all_data`: cluster-wide reads, and still incomplete).

## restore (a real recovery)

1. Decide the recovery point (the newest good backup, or a PITR target time before the incident).
2. Provision a clean server; `RESTORE_ADMIN_URL` = its superuser.
3. `python -m PE.ops.backup.pg_restore_drill --manifest … --service weespas --target-db weespas` — it
   verifies checksums, restores, re-provisions the roles, audits, checks the data and starts the
   application. It refuses an existing database, so a mistake cannot overwrite anything.
4. Point the services' `DATABASE_URL` at the new server, run `ops/preflight.py`, roll the processes.
5. Record the incident: recovery point, RTO actually taken, data lost (writes after the recovery
   point), customers affected.

## start-up refused (`DatabaseNotReady`)

A process exits at start-up with `the database is not ready for this release`. The finding says why:

| Finding | Cause | Fix |
|---|---|---|
| `… has SUPERUSER / CREATEDB / …`, `owns …`, `can SET ROLE …` | the process got an owner, migrator or admin credential | give it its runtime credential (ops/README.md §1); rotate the leaked one if it was a mistake in a shared env file |
| `may CREATE in schema public`, `has TRUNCATE on …`, `has UPDATE on payment_ledger` | grants drifted (hand-granted) | `python -m PE.ops.db grant --service weespas` (migrator), or `provision` (superuser) |
| `missing table(s)`, `database is at revision X; this release requires Y` | migration not run | run the migration job (`db_migrate upgrade`), then start |
| `guard … is MISSING / DISABLED` | someone with owner rights altered a guard | **security incident**: preserve logs, find who (`pg_stat_activity`, PostgreSQL log), re-enable via `provision` / the guard migration, check the protected tables' content |

## guard tampering or audit-chain break (security incident)

Signs: a guard finding above; `app_check` / an audit reporting dangling `prev_hash` or broken order
event chains; unexpected UPDATE/DELETE on append-only tables in the PostgreSQL log. Contain (rotate
the owner/migrator credentials, revoke the session of whoever ran it), preserve evidence (PostgreSQL
log, `pg_stat_statements` if enabled), compare against the last good backup (restore it into an
isolated database and diff the protected tables), restore the guard, and report.

## database remediation checks (2026-11)

| Symptom | Meaning | Action |
|---|---|---|
| `provision refused: unsafe --legacy-role … has SUPERUSER` | the role given as the previous application role is a superuser (e.g. `postgres`) or otherwise privileged; NOTHING was changed | provision without `--legacy-role` (stop the previous release first), or create a dedicated ordinary login role for the cut-over (ops/README.md §1.2) |
| `refused: connected to database 'X', but the operation was confirmed for 'Y'` | the admin URL points at a different database than `--database`; nothing changed | fix `PE_DB_ADMIN_URL`; never "fix" it by changing `--database` without checking which database is meant |
| `upgrade failed … lacks baseline column(s)` / `c9d0e1f2a3b4: users lacks the baseline column(s)` | a pre-Alembic legacy database; the upgrade rolled back | `db_migrate adopt-legacy --database <name>` (ops/README.md §2.2a) |
| `adopt-legacy … unknown intermediate state` | tables / columns of later revisions exist without a stamp | inspect; do not stamp by hand. Restore from the pre-change backup if the state came from a failed manual attempt |
| `canceling statement due to lock timeout` (db_migrate) | a long transaction held a table the migration needs; rolled back | find it in `pg_stat_activity`, let it finish (or end it), re-run; raise `MIGRATION_LOCK_TIMEOUT` only with a maintenance window |
| `insecure database connection: … production requires sslmode=verify-full` at start-up | a remote production database link without verified TLS | set `DATABASE_SSLMODE=verify-full` and `DATABASE_SSLROOTCERT`; enable `ssl` on the server (§1.3) |
| preflight `NOT READY — NOT VERIFIED: …` | evidence missing (backup / drill / server-check status, `--expect-database`) | supply it; NOT VERIFIED is never treated as a pass |
| backup `offsite: failed: …` (status failed, local ok) | the local set is valid; the off-host copy is not | fix the transfer (credentials / bucket / network), re-run; until then the only copy is on the database host |
| drill `incompatible PostgreSQL versions: pg_restore N is newer than the target server` | client tools of the wrong major; nothing was restored | set `PG_BIN` to the target server's major (`/usr/lib/postgresql/<major>/bin`) |
| `--verify-manifest` exit 3 / `state: incomplete` | only part of the set could be checked (no `BACKUP_PASSPHRASE_FILE`, or an old manifest without `pg_dump_major`) | re-run with the passphrase file; an incomplete result is NOT a verified backup |
| `pg_restore cannot read the database archive` (checksums matched) | the dump itself is unreadable — damaged before encryption, or written by an incompatible tool | treat the set as unusable; take a new backup; check the `pg_dump` / server versions |
| `malformed manifest: … invalid file name` / `symbolic link (not followed)` | a manifest names something outside its set directory, or an artifact was replaced by a link | treat as tampering until explained; never "fix" by following the link — restore from another set |
| `the CA certificate file … is not readable by this process` | the service user cannot read `DATABASE_SSLROOTCERT` | fix ownership / mode / MAC policy for the service user; never relax `sslmode` |
| server-check `non-loopback host rule for samehost accepts unencrypted connections` | `samehost` matches the server's network addresses too | change the rule to `hostssl`, or to explicit `127.0.0.1/32` / `::1/128` |
