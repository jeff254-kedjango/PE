# PE/dev/env — the local development environment in one command

Two commands, both safe to run at any time:

```bash
dev/env/doctor.sh              # READ-ONLY: what state are the three databases in, and what fixes each finding
dev/env/upgrade.sh             # bring twin, commerce and weespas to this checkout's release (safe to re-run)
```

They are for the **local development environment only** (the development tap, a server on this machine). Production
is migrated with `ops/README.md` §2.

## 1. "The migration failed" — what to run

```bash
cd ~/src/PE
dev/env/doctor.sh                     # 1. look — changes nothing; ends with "WHAT TO RUN"
$EDITOR dev/dev.env                   # 2. once: add the migration credentials (§3; template dev/env/env.example)
dev/env/upgrade.sh --dry-run          # 3. the plan — changes nothing
dev/env/upgrade.sh                    # 4. do it; ends with the doctor's verdict
dev/env/doctor.sh                     # 5. → "RESULT: READY"   (exit 0)
```

If step 4 stops, its last lines say why and what to run; fix that and run step 4 again — every step is idempotent and
a failed step rolls its own transaction back. Take a backup first when the databases hold anything you want to keep
(`pg_dump -Fc -h 127.0.0.1 -p 5433 -U commerce_backup -d commerce -f …/commerce.dump`, likewise `twin`, `weespas`).

### What went wrong before, and what happens now

The migration commands used to answer a natural invocation with the database driver's own words. Reproduced at
`f224fb2` on a disposable cluster (`~/.local/share/pe-evidence/2026-12-17-m12/env/failure-matrix-BEFORE-fixes-f224fb2.log`):

| How it was run (development settings) | What it said | Now |
|---|---|---|
| `db_migrate apply` with only `DATABASE_URL` (the runtime role `commerce_app` / `weespas_app`) | `permission denied for schema public` | refused before any change: names the role in use, `<svc>_migrator`, the variable and the `~/.pgpass` line |
| the migrator URL **without** `COMMERCE_MIGRATION_SET_ROLE` / `ALEMBIC_SET_ROLE` (the form `ops/README.md` §2.1 shows — production defaults the role, development did not) | `no schema has been selected to create in`; on an existing schema `must be owner of table listings` | **works**: on a provisioned database the migrator acts as the owner role by default |
| a runtime URL in the migration variable | `permission denied to set role "twin_owner"` | refused, same explanation |
| a role this release added, `provision` not re-run | `role "commerce_weesstock" does not exist` — *after* the schema half-applied | refused before any change, with the `provision` command |
| assertion verifier / PostGIS missing (Commerce) | a Python traceback, exit 1 | refused, exit 2, with the `provision` command |
| `alembic upgrade head` by hand on an empty Weespas database | a page of SQL and a traceback | "use `db_migrate install`" |
| `db_migrate install` on a Weespas database that already holds tables | created the missing tables and **stamped head** (a schema claiming migrations it never ran) | refused; points at `adopt-legacy` |
| Weespas `install` failing between table creation and the stamp | tables left behind, message "rolled back" | one transaction: really rolled back |
| the service started on a database that was never migrated | `DatabaseNotReady … missing table(s): …` at start-up | unchanged (correct) — `doctor` says which command installs it |

Privilege separation is unchanged: the runtime roles still cannot change the schema, the migrator still holds nothing
but the right to act as the owner role, and provisioning still needs a superuser. The checks only *read* the catalog
(`ops/db/migration_preflight.py`).

## 2. `doctor` — read-only diagnosis

Per service: reachable?; the role model on the server; who owns the schema and the database; extensions; the assertion
verifier's version; registered assertion keys (key id, issuer, purposes — never key material); the schema version
against this release (twin: `twin_schema_migrations` vs the newest `twin/migrations/00NN`; weespas: the Alembic
revision vs the head; commerce, which has no version table: every model table and column compared); every finding of
the service's own readiness check (the functions the services run at start-up); what kind of data the database holds
(administrative units, building identities by origin class, synthetic-provenance rows, the development marker) — and
for every finding the exact command that fixes it.

* It needs **runtime credentials only** (`PE_*_DATABASE_URL` in `dev/dev.env`; without them it tries the conventional
  role and database names on `--server`, default `127.0.0.1:5433`, with passwords from `~/.pgpass`).
* Every connection is forced to `default_transaction_read_only=on` with a statement timeout. It cannot write.
* A database it cannot reach is reported **NOT INSPECTED** with the reason; nothing inside it is guessed, and the
  result is never "ready". From another database of the same cluster it can still tell which roles and databases exist.
* `--json FILE` keeps the raw facts. Exit 0 = all three inspected and ready; 1 = findings or something not inspected.

## 3. Configuration — `dev/dev.env`

`dev/env` reads the process environment and `dev/dev.env` (parsed, not executed; the environment wins). Add the lines
of [`env.example`](env.example):

| Variable | Role | Needed by |
|---|---|---|
| `PE_WEESPAS_DATABASE_URL`, `PE_COMMERCE_DATABASE_URL`, `PE_TWIN_API_DATABASE_URL` | runtime (`weespas_app`, `commerce_app`, `twin_api`) | the launchers, `doctor` |
| `PE_WEESPAS_MIGRATION_DATABASE_URL`, `PE_COMMERCE_MIGRATION_DATABASE_URL`, `PE_TWIN_MIGRATION_DATABASE_URL` | `<svc>_migrator` | `upgrade` |
| `PE_DEV_DB_ADMIN_URL` | a **superuser of the local cluster** (`postgres` on the Ubuntu system cluster, `pe` on a private one) | `upgrade`, only when a database, a role, an extension or the verifier is missing |
| `PE_DEV_AUTHORITY_DB_ASSERTION_PUBLIC_KEY` / `_KID` (and the `WEESPAS_API` / `WEESPAS_WORKER` pairs) | public keys of the development issuers | `upgrade`, optional: registers them when absent |

| `PE_TWIN_BIM_ROOT` (optional; `PE_TWIN_CONDITION_OWNER_LINK_S`, default 3600 s) | — a development-only directory **outside the repository** for accepted BIM products (M12); `dev/twin-api.sh` passes it on as `TWIN_BIM_ROOT`; unset ⇒ the BIM routes answer 503 | the twin API; `doctor` reports whether it is set and exists |

| `PE_WEESPAS_SHOPFLOOR_SCANNER=local-test` (optional) | — the development / test upload scanner; the launcher hands it over as `SHOPFLOOR_SCANNER` on the development tap only. Without a scanner every upload (shop-floor attachment, condition evidence, IFC) fails closed; on the production tap Weespas refuses `local-test` | Weespas; `doctor` prints which scanner is configured |

Passwords belong in `~/.pgpass` (`chmod 600`), one line per role — `127.0.0.1:5433:commerce:commerce_migrator:<password>` —
not in the URLs. Nothing in `dev/env` prints a URL's password, and credentials reach the child processes through
their environment, never the command line.

The database name is whatever the URL says. If your Weespas database is not called `weespas` (the standing cluster
has one owned by `weespas_owner` called `commercial`), point `PE_WEESPAS_DATABASE_URL` and
`PE_WEESPAS_MIGRATION_DATABASE_URL` at it — `upgrade` then detects whether it is empty (→ `install`), under Alembic
(→ `upgrade`) or a pre-Alembic legacy database (→ `adopt-legacy`, see below).

## 4. `upgrade` — what it does, in order

1. **inspect** (read-only, with the migration credentials): schema state of each database, and whether the superuser
   step is needed.
2. **provision** — `python -m PE.ops.db provision --service S --database DB`, with `PE_DEV_DB_ADMIN_URL`. Only when
   needed (`--provision auto`, the default): a database that does not exist (it is created), a role of this release's
   model missing, ownership not with `<svc>_owner`, PostGIS / pg_trgm missing, the assertion verifier missing or
   outdated. Without a superuser URL the run is **refused** with the exact command for the superuser to run.
3. **twin** — `python -m PE.twin.migrate apply --database DB`.
4. **commerce** — `python -m PE.commerce.scripts.db_migrate apply` (migrator → `commerce_owner`).
5. **weespas** — `python -m PE.weespas.scripts.db_migrate install` (empty), `upgrade` (under Alembic), or — for a
   pre-Alembic legacy database — `adopt-legacy --dry-run` and then a **stop**: adoption changes existing data
   structures once, so it only runs with `--adopt-legacy`, after you have taken a backup and read the plan.
6. **grants + privilege audit** — `python -m PE.ops.db grant` for each service.
7. **assertion keys** — registers the configured development public keys that are not registered yet (never a
   Project-Owner decision key). `--mark-development` additionally marks the databases as development databases (§5).
8. **doctor** — with the runtime credentials; its verdict is the command's verdict.

**Order for a twin database at 0025 – 0027** (the standing one is at 0027 with `0028_m12_building_condition`
pending): the M10 pre-flight `twin/preflight/m10_infrastructure_preflight.sql` (read-only) is written for versions
25 – 27. If you want its report, run it **before** `upgrade` —
`psql "postgresql://twin_migrator@127.0.0.1:5433/twin" -v ON_ERROR_STOP=1 -f twin/preflight/m10_infrastructure_preflight.sql`
— never after: on a version-28 database it answers `STOP: unexpected schema version`, which is that script's own
rule and not a failure of the upgrade. `upgrade` never runs it; `doctor` prints this reminder while it applies.

`--dry-run` performs step 1 and prints the rest. `--only twin` (repeatable) limits the run.

Exit status: `0` ready · `1` done, with findings (listed, each with its fix) · `2` usage / configuration (what to add
is printed) · `3` refused by a safety gate, nothing changed (production tap, a server that is not this machine, a
runtime credential in a migration variable, the superuser step needed but no superuser URL, a legacy database without
`--adopt-legacy`) · `4` a step failed (its transaction was rolled back; earlier steps stay applied).

## 5. The two taps — development ↔ production

The tap is each service's **existing** environment setting; there is no separate "mode":

| Service | Setting | Development tap | Production tap |
|---|---|---|---|
| Weespas | `APP_ENV` (`PE_WEESPAS_APP_ENV` in `dev.env`) | `development` | `production` (its own default) |
| Commerce | `COMMERCE_ENV` | `development` (its default) | `production` |
| Twin | `TWIN_ENV` | `development` (the `dev/twin-*.sh` launchers set it) | `production` |

**Development tap** = those settings **and** databases that are marked as development databases
(`COMMENT ON DATABASE … IS 'pe-demo-seed:development'`). Only there do development building identities (a `wsp_id`
issued by the twin's own identity authority for a genuine M4 candidate footprint, recorded with the non-real
evidence class), seeded shops and simulated sales exist — every surface labels them "Development data". To mark the
three local databases (refused for a twin database that holds real-data identity evidence):

```bash
dev/env/upgrade.sh --mark-development
```

**Production tap** = point the services at the real databases and set the three settings to `production`. Same code,
same UI. Nothing synthetic crosses: a production database never carries the marker, so the development-data guards in
the databases refuse every development write; development / simulated identities, placements, shops, orders, reviews
and sales are refused or excluded server-side whatever a flag says. `dev/env` itself refuses to run on the production
tap — a production database is installed and upgraded with `ops/README.md` §2 (backup first, the migration job's own
credential, start-up in verify-only mode).

Switching back and forth on one machine = two sets of URLs in `dev/dev.env` (or two files: `PE_DEV_ENV_FILE=…
dev/env/doctor.sh`), never one database used for both.

## 6. Seeding the development environment

The seeder is owned by the development-data workstream: **[`docs/commerce/development-seed.md`](../../docs/commerce/development-seed.md)**
(`python -m PE.dev.seed`). It needs what this directory provides — the three databases at this release
(`doctor` → READY), marked as development databases (§5), the development authority key registered — plus the
genuine ADM1 counties in the twin (`python -m PE.twin.ingest_m3 <accepted M3 ingest-bundle.json>`) and the M6 tileset.
`doctor` lists what is still missing under "ADVISORIES".

## 7. Starting and checking the services

Unchanged: the launchers of `dev/` (`dev/README.md` §5 for the order, §6 for the health checks). `upgrade` and
`doctor` only deal with the databases; with `doctor` at READY, `./dev/weespas-backend.sh`, `./dev/commerce-backend.sh`
and `./dev/twin-api.sh` start without schema errors.

## 8. Tests

`dev/env/tests` — every test on its own disposable PostgreSQL cluster (initdb in a temp directory, loopback, removed
on exit); nothing is skipped. From the checkout root, with the three service environments built (`.ci-work/venvs`):

```bash
( cd dev/env && PE_CI_GUARD=1 PYTHONPATH="$(cd ../../.. && pwd):$(cd ../../ci && pwd)" \
    ../../.ci-work/venvs/twin/bin/python -m pytest -p pytest_pe_guard -p no:cacheprovider tests -q )
# the Owner-backup scenario (a private dump outside the repository) is collected only when it is named:
PE_ENV_OWNER_BACKUP_DIR=~/.local/share/pe-db-backups/pre-migration-20261215T194236Z   …same command…
```
