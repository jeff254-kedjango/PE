# PE/dev — local launchers and the start-up runbook for the whole stack

Weespas, InSAR, Commerce, Mobility and the twin API, each on its own port and (for the backends) its own Python
environment. The environments are **mandatory**: each service has its own lock. Weespas, Commerce and the twin run
on the same Python (3.12.16, `ci/python-version`) with the same version of every package they share
(`ci/README.md`); InSAR and mobility run on Python 3.12 too (since 2026-12-02; `ci/lib.sh pe_python_version`), each
with its own pins — they cannot share an environment with the others.

Everything below was run end to end on 2026-12-05 from a fresh checkout (WSL2, Ubuntu 22.04, PostgreSQL 14 +
PostGIS 3.2, redis-server 6.0.16, Node 22) with exactly these launchers — except what "Known limitations" lists as
BLOCKED or NOT VERIFIED.

**The databases in one command** — `dev/env/doctor.sh` (read-only: what state the three databases are in and the
exact command for every finding) and `dev/env/upgrade.sh` (provision roles → twin → commerce → weespas → grants →
doctor; safe to re-run). "The migration failed — what to run": [`dev/env/README.md`](env/README.md).

## 1. Ports and services

| Service | Port | Needed for | Launcher |
|---|---|---|---|
| Redis (`/0` weespas, `/1` weespas celery, `/2` InSAR celery, `/3` commerce, `/4` mobility) | **6379** | **mandatory** (Weespas one-time codes, rate limits, SSE bus) | `redis-server` (§3) |
| PostgreSQL 14 + PostGIS — a LOCAL, DISPOSABLE cluster | **5433** | **mandatory** (databases `weespas`, `commerce`, `twin`) | `pg_ctl` (§3) |
| Weespas backend (FastAPI) — also the SESSION AUTHORITY of every other service | **8000** | **mandatory** | `weespas-backend.sh` |
| InSAR control API (FastAPI) | **8001** | optional (pipeline rebuilds only) | `insar-control.sh` |
| InSAR read app (FastAPI) | **8002** | the risk map | `insar-backend.sh` |
| Commerce backend (FastAPI) | **8003** | Trade | `commerce-backend.sh` |
| Mobility backend (FastAPI, Redis) | **8004** | optional | `mobility-backend.sh` |
| Twin API (FastAPI) | **8005** | permanent identity, identity review, CSV contribution | `twin-api.sh` |
| InSAR frontend (Vite) — also the twin web client (`?view=identity`) | **5173** | the risk map UI | `insar-frontend.sh` |
| Weespas frontend (Vite) — also the Commerce `/trade` UI | **5174** | the Weespas UI | `weespas-frontend.sh` |
| Weespas Celery workers | — (broker `/1`) | optional (async tasks; every `CELERY_*_ENABLED` flag defaults off) | `weespas-celery.sh` |
| InSAR pipeline Celery worker | — (broker `/2`) | optional (pipeline rebuilds only) | `insar-celery.sh` |
| Commerce expiry sweeper (not Celery) | — | optional (expires pending negotiations) | `commerce-sweeper.sh` |
| Twin adjudication worker (applies reviewer decisions as `twin_worker`) | — | optional (without it a decision stays "requested") | `twin-adjudications.sh` |
| Twin CSV contribution worker (judges uploads as `twin_worker`) | — | optional (without it an upload stays "pending") | `twin-contributions.sh` |
| Commerce demo seeders (LOCAL / DEMO ONLY — §8) | — | never needed | `commerce-trending-demo.sh`, `commerce-viewer-demo.sh` |

`8000` stays Weespas because **ngrok already forwards there** for the M-Pesa STK callback
(`/api/v1/billing/mpesa/callback`). Each launcher refuses to start when its port is taken (§10).

## 2. Prerequisites

* **Python environments.** A launcher uses, in this order: an explicit `<SERVICE>_VENV` (the path of a `bin/`
  directory: `WEESPAS_VENV`, `INSAR_VENV`, `COMMERCE_VENV`, `MOBILITY_VENV`, `TWIN_VENV`, in the environment or in
  `dev.env`); the service's own `.venv` (`weespas/.venv`, `commerce/.venv`, `InSAR-Final-main/backend/.venv`,
  `mobility/.venv`); the lock-built CI environment `.ci-work/venvs/<service>` (created by any
  `ci/test-backend.sh <service>` run). When none exists the launcher stops and says so. To create a service's own
  `.venv`, use `python3.12` (not the system `python3`, 3.10 on Ubuntu 22.04) and its lock:
  `pip install -r requirements.txt -c ../ci/constraints/<service>.txt` (InSAR: `-c ../../ci/constraints/insar.txt`).
  InSAR and Weespas also need the DuckDB spatial extension once:
  `<venv>/bin/python -c "import duckdb; duckdb.connect().execute('INSTALL spatial')"`.
* **System packages**: PostgreSQL ≥ 14 **server binaries** with PostGIS 3 (`/usr/lib/postgresql/14/bin`),
  `redis-server` + `redis-cli`, Node 22 (`ci/install-system-deps.sh` lists them).
* **Frontends**: `( cd weespas-frontend && npm ci )`, `( cd InSAR-Final-main/frontend && npm ci )`.
* **The checkout directory is named `PE`** (Weespas and Commerce import `PE.weespas…` / `PE.commerce…` from its
  parent directory).
* **Development key pair.** Weespas signs the tokens that Commerce, Mobility, InSAR and the twin API verify with an
  RS256 key pair under `dev/keys/` (`dev/keys/.gitignore` says how to create it once; never committed, never created
  by a launcher). Without it Weespas signs those tokens HS256 and every verifying service refuses them (Commerce
  answers 503 to protected requests; `twin-api.sh` refuses to start without the public key).
* **An InSAR dataset generation.** The read app serves the ACTIVE generation
  (`InSAR-Final-main/backend/data/active.json`) and `insar-backend.sh` refuses to start without one. A SYNTHETIC
  demonstration generation, once (about 2 minutes; it never replaces an existing active generation unasked):

  ```bash
  ( cd InSAR-Final-main/backend && ../../.ci-work/venvs/insar/bin/python -m scripts.seed_synthetic --publish )
  ```

  `INSAR_DATA_DIR=/some/other/dir` (in `dev.env`, or in front of that command) keeps the generation outside the
  checkout; the launchers honour the same variable.

## 3. Databases and Redis — local and disposable

Never point a launcher at a shared or live database. One throwaway cluster holds the three databases; it listens
on loopback only, TCP only (no unix socket: PostgreSQL's socket path limit is ~107 bytes), with `trust`
authentication — acceptable ONLY because nothing but this machine can reach it. Do not reuse the system cluster
(`14/main`, port 5432).

```bash
PGBIN=/usr/lib/postgresql/14/bin
PE_DEV_PG="$HOME/.local/share/pe-dev-pg"                     # outside the repository

# create (once)
"$PGBIN/initdb" -D "$PE_DEV_PG" -U pe --auth=trust -E UTF8 --locale=C
# start
"$PGBIN/pg_ctl" -D "$PE_DEV_PG" -w -l "$PE_DEV_PG/server.log" \
  -o "-p 5433 -c listen_addresses=127.0.0.1 -c unix_socket_directories='' -c max_connections=200" start
# databases (once)
for db in weespas commerce twin; do "$PGBIN/createdb" -h 127.0.0.1 -p 5433 -U pe "$db"; done
"$PGBIN/psql" -h 127.0.0.1 -p 5433 -U pe -d commerce -c 'CREATE EXTENSION IF NOT EXISTS postgis'

# twin: the production role model + every migration (once, and again after a new twin/migrations/00NN_*.sql).
# Run from the directory that CONTAINS PE/.
( cd "$(git rev-parse --show-toplevel)/.." && PY=PE/.ci-work/venvs/twin/bin/python &&
  PE_DB_ADMIN_URL=postgresql://pe@127.0.0.1:5433/twin \
    "$PY" -m PE.ops.db provision --service twin --database twin &&
  TWIN_ENV=development TWIN_MIGRATION_DATABASE_URL=postgresql://twin_migrator@127.0.0.1:5433/twin \
    "$PY" -m PE.twin.migrate apply --database twin &&
  TWIN_ENV=development TWIN_DATABASE_URL=postgresql://twin_api@127.0.0.1:5433/twin \
    "$PY" -m PE.twin.schema_check --role runtime )            # → "twin schema: READY"

# stop                                                        # remove for good: stop, then rm -rf "$PE_DEV_PG"
"$PGBIN/pg_ctl" -D "$PE_DEV_PG" -m fast -w stop
```

`provision` creates the roles `twin_owner`, `twin_migrator`, `twin_api`, `twin_reviewer`, `twin_worker`,
`twin_contributor`, `twin_backup` and PostGIS; `migrate apply` installs every migration in `twin/migrations/`.
Weespas and Commerce need no schema step in this SINGLE-ROLE form: with `PE_WEESPAS_APP_ENV=development` / the
default `COMMERCE_ENV=development` each creates its own schema at start-up (`create_all`), connecting as the
cluster's superuser `pe`. (Production never does that: `ops/README.md` §2.)

**A development environment with the production role model** (the standing cluster on 127.0.0.1:5433 is one: every
service connects as its runtime role — `weespas_app`, `commerce_app`, `twin_api` — which cannot change the schema)
does need a schema step after every pull that changes a schema, for all three databases, and a service started
without it stops with `permission denied for schema public` / `must be owner of table …` (Commerce building its
schema as the runtime role) or `DatabaseNotReady … missing table(s)` (Weespas). That step is one command:

```bash
dev/env/doctor.sh          # read-only: what is behind, and why
dev/env/upgrade.sh         # twin + commerce + weespas, with the migration credentials of dev/dev.env
```

The credentials it needs (`PE_*_MIGRATION_DATABASE_URL`; a superuser URL only when roles are missing), what each
step runs, the exit codes, the development ↔ production tap and the seeding of development data:
[`dev/env/README.md`](env/README.md). Running the three per-service commands by hand still works; they now refuse a
wrong credential with the fix instead of a driver error.

Redis, in a terminal of its own (no persistence; Ctrl-C stops it):

```bash
redis-server --port 6379 --bind 127.0.0.1 --save "" --appendonly no
timeout 3 redis-cli -p 6379 ping        # PONG  (always with `timeout`: redis-cli can hang when nothing listens)
```

## 4. Configuration — `dev/dev.env`

```bash
cp dev/dev.env.example dev/dev.env && chmod 600 dev/dev.env     # then fill in; git-ignored, never committed
```

Every launcher sources `dev.env` and exports ALL of it, so a per-service value carries a `PE_<SERVICE>_` prefix and
the launcher hands it to its service under the name the service reads. A service's own `.env` (`weespas/.env`,
`commerce/.env`, from their `.env.example`) still works and **wins**: a launcher exports nothing for a variable
that file sets. Variables BY NAME (values: `openssl rand -hex 32` for every secret; the three introspection secrets
must differ):

| Service | Required | Optional |
|---|---|---|
| Weespas backend, Weespas Celery | `PE_WEESPAS_DATABASE_URL` (→ `DATABASE_URL`), `PE_WEESPAS_SECRET_KEY` (→ `SECRET_KEY`), `PE_WEESPAS_APP_ENV=development` (→ `APP_ENV`); the key pair `dev/keys/insar_jwt_{private,public}.pem` (→ `INSAR_JWT_PRIVATE_KEY_PATH`, `INSAR_JWT_PUBLIC_KEY_PATH`) | `PE_WEESPAS_SMS_PROVIDER=test_outbox` + `PE_WEESPAS_SMS_TEST_OUTBOX_PATH` (one-time codes to a local file — without them, or `AT_API_KEY`, nobody can register); `PE_COMMERCE_INTROSPECTION_SECRET`, `PE_INSAR_INTROSPECTION_SECRET`, `PE_TWIN_INTROSPECTION_SECRET` (→ `COMMERCE_/INSAR_/TWIN_INTROSPECTION_SECRET`); `PE_USERS_LOOKUP_SECRET` (→ `COMMERCE_USERS_LOOKUP_SECRET`); `INSAR_ADMIN_TOKEN`; `INSAR_DUCKDB_PATH` (default: the active generation of this checkout); `PE_TWIN_API_URL` (→ `TWIN_API_URL`, e.g. `http://127.0.0.1:8005`: server-side twin reads — discovery identity verification, the M12 condition proxy; unset ⇒ fail closed); `PE_WEESPAS_SHOPFLOOR_SCANNER=local-test` (→ `SHOPFLOOR_SCANNER`, development / test tap only: without a scanner every upload fails closed); `WEESPAS_VENV` |
| Commerce backend, sweeper, demo seeders | `PE_COMMERCE_DATABASE_URL` (→ `DATABASE_URL`); `PE_COMMERCE_INTROSPECTION_SECRET` (→ `WEESPAS_INTROSPECTION_SECRET`; unset ⇒ 503 on every signed-in request); `dev/keys/insar_jwt_public.pem` (→ `COMMERCE_JWT_PUBLIC_KEY_PATH`) | `PE_USERS_LOOKUP_SECRET` (→ `WEESPAS_USERS_LOOKUP_SECRET`), `PE_WEESPAS_INTERNAL_URL` (→ `WEESPAS_AUTHORITY_URL`, default `http://127.0.0.1:8000`), `COMMERCE_VENV`. Keep `PAYMENT_RAIL` at its default `stub` |
| InSAR read app | an active dataset generation (§2) | `PE_INSAR_INTROSPECTION_SECRET` (→ `INSAR_WEESPAS_INTROSPECTION_SECRET`) **and** `dev/keys/insar_jwt_public.pem` (→ `INSAR_JWT_PUBLIC_KEY_PATH`): together they switch authentication ON; without both the development data API is PUBLIC (the launcher warns). `INSAR_DATA_DIR`, `INSAR_VENV` |
| InSAR control API, InSAR Celery | — | `INSAR_ADMIN_TOKEN` (unset ⇒ 503 on every refresh call), `INSAR_DATA_DIR` |
| Twin API | `PE_TWIN_API_DATABASE_URL` (role `twin_api` → `TWIN_DATABASE_URL`), `dev/keys/insar_jwt_public.pem` (→ `TWIN_JWT_PUBLIC_KEY_PATH`), `PE_TWIN_INTROSPECTION_SECRET` (→ `TWIN_WEESPAS_INTROSPECTION_SECRET`; unset ⇒ 503 on every request) | `PE_TWIN_REVIEW_DATABASE_URL` (role `twin_reviewer`; without it no reviewer decision can be filed), `PE_TWIN_CONTRIBUTION_DATABASE_URL` (role `twin_contributor`) + `PE_TWIN_CONTRIBUTOR_SUBJECTS` (CSV contribution), `PE_TWIN_TILES3D_ROOT`, `PE_TWIN_TERRAIN_ROOT`, `PE_TWIN_BIM_ROOT` (→ `TWIN_BIM_ROOT`: a development-only directory outside the repository for accepted BIM products; unset ⇒ the BIM routes answer 503), `PE_TWIN_CONDITION_OWNER_LINK_S` (→ `TWIN_CONDITION_OWNER_LINK_S`, default 3600), `TWIN_VENV` |
| Twin adjudication worker, twin contribution worker | `PE_TWIN_WORKER_DATABASE_URL` (role `twin_worker` → `TWIN_DATABASE_URL`) | — |
| Mobility backend | `dev/keys/insar_jwt_public.pem` (→ `MOBILITY_JWT_PUBLIC_KEY_PATH`), an environment (`mobility/.venv` or `MOBILITY_VENV` — CI builds none), Redis (`/4`) | `mobility/.env` |
| Frontends | — | `weespas-frontend/.env`: `VITE_API_BASE_URL` (default `http://127.0.0.1:8000/api/v1`), `VITE_MEDIA_ORIGINS`. `InSAR-Final-main/frontend/.env`: `VITE_WEESPAS_API`, `VITE_WEESPAS_LOGIN_URL`, `VITE_TWIN_API`; process environment: `VITE_INSAR_API_TARGET`, `VITE_TWIN_API_TARGET` (proxy targets) |

Do **not** put `DATABASE_URL`, `SECRET_KEY` or `REDIS_URL` themselves in `dev.env`: they would reach every service
(two services read `DATABASE_URL`; one `REDIS_URL` would collapse the per-service Redis databases).
No Africa's Talking, M-Pesa or other provider key is needed, and none should be set, for a local stack.

Commerce, InSAR and the twin API authorize every signed-in request by asking Weespas whether the session is still
signed in (`POST /internal/auth/introspect`, SECURITY.md §11.12). Without the three introspection secrets, Trade,
the risk map and the twin API answer 503 to every signed-in request: they fail closed and never fall back to
accepting a token. Weespas must be running for any of them to serve signed-in users.

## 5. Start-up order (one terminal per process, from the checkout root)

```bash
# 0. infrastructure (§3):  redis-server …   and   pg_ctl … start
./dev/weespas-backend.sh      # 1. :8000  first — the session authority (and the ngrok target)
./dev/insar-control.sh        # 2. :8001  optional
./dev/insar-backend.sh        # 3. :8002  (loads the dataset: allow up to a minute)
./dev/commerce-backend.sh     # 4. :8003
./dev/twin-api.sh             # 5. :8005
./dev/insar-frontend.sh       # 6. :5173
./dev/weespas-frontend.sh     # 7. :5174
# optional, any time after the service they belong to:
./dev/mobility-backend.sh     #    :8004
./dev/commerce-sweeper.sh     #    negotiation expiry
./dev/twin-adjudications.sh   #    applies the reviewer decisions the twin API filed
./dev/twin-contributions.sh   #    judges the CSV uploads the twin API filed
./dev/weespas-celery.sh       #    only for async weespas tasks / billing reconcile   (Redis ≥ 6.2 — §11)
./dev/insar-celery.sh         #    only for a pipeline rebuild                         (Redis ≥ 6.2 — §11)
```

Only the order "Redis and PostgreSQL, then Weespas, then the rest" matters: the other services start without
Weespas but refuse signed-in requests until it answers. For the M-Pesa flow alone: `weespas-backend.sh` (ngrok →
8000) + `weespas-frontend.sh`.

## 6. Health checks

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/health            # Weespas liveness        200
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/health/ready      # … database + schema     200
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/health/authority  # … session authority     200
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8001/health            # InSAR control           200
curl -s http://127.0.0.1:8002/health                                             # InSAR read: AOIs, "authorization"
curl -s http://127.0.0.1:8002/health/dataset                                     # … the generation being served
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8002/health/authority  # … reaches Weespas       200
curl -s http://127.0.0.1:8003/health                                             # Commerce: "auth_enabled", "authorization"
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8003/health/ready      # … database              200
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8003/health/authority  # … reaches Weespas       200
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8005/healthz           # twin API liveness       200
curl -s http://127.0.0.1:8005/readyz                                             # … database (schema_version), authority
curl -s -o /dev/null -w '%{http_code}\n' http://localhost:5173/api/health        # InSAR FE proxy → :8002  200
curl -s -o /dev/null -w '%{http_code}\n' http://localhost:5173/twin-api/healthz  # InSAR FE proxy → :8005  200
curl -s -o /dev/null -w '%{http_code}\n' http://localhost:5174/                  # Weespas FE              200
```

Without a token, a protected route answers 401: `GET :8003/api/v1/me/saves`, `GET :8002/aois`, `GET :8005/v1/me`.
`GET :8000/internal/auth/health` answers 401 without a service credential — that is correct.

**Signing in locally** (no SMS provider): with `PE_WEESPAS_SMS_PROVIDER=test_outbox`, register in the Weespas UI
(or `POST /api/v1/auth/register` → 202, then `POST /api/v1/auth/register/verify` → 201) and read the one-time code
from the last line of the outbox file (`PE_WEESPAS_SMS_TEST_OUTBOX_PATH`, mode 600; delete it when done). The
downstream tokens come from `GET /api/v1/commerce/session-token` (scope `commerce_trade`) and
`GET /api/v1/insar/session-token` (scope `insar_telemetry` — InSAR and the twin API). Signing out
(`DELETE /api/v1/me/sessions/{sid}` or `DELETE /api/v1/me/sessions`) makes Weespas, Commerce, InSAR and the twin
API answer 401 to those tokens at once.

## 7. Frontends

| URL | What | Reaches |
|---|---|---|
| http://localhost:5174 | Weespas (and `/trade`) | **no dev proxy**: the browser calls `VITE_API_BASE_URL` (default `http://127.0.0.1:8000/api/v1`) directly, and Commerce at the `commerce_url` the Weespas token bridge returns (Weespas `COMMERCE_PUBLIC_URL`, default `http://localhost:8003`), cross-origin — both backends allow the origins `localhost:5173–5175` / `127.0.0.1:5173–5175` |
| http://localhost:5173 | InSAR risk map; `?view=identity` the identity-review workbench | proxy `/api/*` → `http://localhost:8002/*` (`VITE_INSAR_API_TARGET`), `/twin-api/*` → `http://localhost:8005/*` (`VITE_TWIN_API_TARGET`); telemetry and the access gate call Weespas `:8000` directly. A visitor without a token is sent to `http://localhost:5174/login?next=insar` |

## 8. Optional workers and the demo seeders

* **`weespas-celery.sh`** — four pools (`auth`, `analytics`, `feeds`, `media,default`) on broker
  `redis://localhost:6379/1`; needs the Weespas settings (same `dev.env`). The API does not need it: every
  `CELERY_*_ENABLED` flag defaults to false.
* **`insar-celery.sh`** — the pipeline worker on `redis://localhost:6379/2`; only for a rebuild the control API
  enqueues (`POST :8001/admin/refresh`, header `X-Admin-Token`). A rebuild downloads and processes real SAR data:
  not something to trigger casually.
* **`commerce-sweeper.sh`** — `python -m PE.commerce.services.expiry_sweeper`, every 300 s.
* **`twin-adjudications.sh`** — `python -m PE.twin.identity adjudications --watch` as `twin_worker`.
* **`twin-contributions.sh`** — `python -m PE.twin.contributions process --watch` as `twin_worker`. The API accepts
  an upload only from a subject listed in `PE_TWIN_CONTRIBUTOR_SUBJECTS` (others: 403) and only with
  `PE_TWIN_CONTRIBUTION_DATABASE_URL` set. One-shot instead of a worker:
  `python -m PE.twin.contributions process`; the CSV contract: `python -m PE.twin.contributions contract`.
* **Demo seeders — `commerce-trending-demo.sh`, `commerce-viewer-demo.sh`. They FABRICATE data** (synthetic
  sellers / listings / boosts; shop-view heartbeats on every real shop). Safeguards, all of them in the code:
  `TRENDING_DEMO_ENABLED` / `VIEWER_DEMO_ENABLED` default to false (the launcher is the explicit opt-in: it sets
  the flag); `run_forever()` refuses to start with `COMMERCE_ENV=production` before it reads the flag; on
  SIGTERM / SIGINT the trending seeder revokes the boosts it holds and the viewer seeder backdates its own rows
  (only rows with its own session prefix). The trending seeder's fixed pool of demo sellers and listings stays in
  the database. Run them only against the disposable database of §3 — never one that holds anything real.

## 9. Shutdown

Ctrl-C in each terminal, frontends and workers first, Weespas last; then Redis (Ctrl-C) and
`pg_ctl -D "$PE_DEV_PG" -m fast -w stop`. Check: `ss -ltnp | grep -E ':(6379|5433|800[0-5]|517[34])\b'` prints
nothing.

A launcher is more than one process (`uvicorn --reload` is a reloader plus a server; `weespas-celery.sh` is four
pools; `npm run dev` is npm plus node; the twin launchers are bash plus python), so a backgrounded launcher is
stopped as a **process group** — its own, and nothing else:

```bash
setsid bash -c 'echo $$ > /tmp/pe-weespas.pid; exec ./dev/weespas-backend.sh' > /tmp/pe-weespas.log 2>&1 &
kill -TERM -- "-$(cat /tmp/pe-weespas.pid)"       # the leading "-" = that process group only
```

Never `pkill uvicorn` / `killall node` / `pkill -f celery`: other checkouts, test suites and editors run the same
programs.

## 10. A port is occupied

A launcher prints `✗ Port N is already in use` and exits; nothing was started.

```bash
ss -ltnp '( sport = :8000 )'                      # who listens: program and pid
ps -o pid,ppid,pgid,lstart,cmd -p <pid>           # what it is, when it started, which group
ls -l /proc/<pid>/cwd                             # which checkout it runs from
```

If it is an earlier launcher of yours, stop that one (§9). If it is not yours — another checkout, a CI run (those
use random high ports and their own throwaway databases), a system service — leave it and move this stack instead:
`WEESPAS_PORT`, `INSAR_CONTROL_PORT`, `INSAR_PORT`, `COMMERCE_PORT`, `MOBILITY_PORT`, `TWIN_API_PORT`,
`INSAR_FE_PORT`, `WEESPAS_FE_PORT` change a launcher's port. A moved backend also needs its callers told:
`PE_WEESPAS_INTERNAL_URL` (Commerce / InSAR / twin → Weespas), `VITE_INSAR_API_TARGET`, `VITE_TWIN_API_TARGET`,
`VITE_API_BASE_URL`, and the CORS allow-lists only cover frontend ports 5173–5176 (Weespas) / 5173–5175 (Commerce).

## 11. Known limitations

* **Celery workers need Redis ≥ 6.2 — BLOCKED on Ubuntu 22.04's redis-server 6.0.16.** The locked kombu 5.7
  restores unacknowledged messages with `ZRANGE … BYSCORE REV`; on 6.0 each worker connects to the right database
  (`/1`, `/2`) and exits at once with `ResponseError: value is not an integer or out of range`. `weespas-celery.sh`
  and `insar-celery.sh` check the server version and say so instead (`PE_SKIP_REDIS_VERSION_CHECK=1` skips the
  check). The API processes are not affected. With no worker: Weespas's `CELERY_*_ENABLED` features stay off
  (their default), and an InSAR rebuild the control API enqueues is never picked up.
* **No RS256 key pair** (`dev/keys/*.pem`): Commerce 503 on protected requests, the twin API does not start, InSAR
  runs public.
* **No introspection secret** for a service: that service answers 503 to every signed-in request.
* **No `PE_WEESPAS_SMS_PROVIDER=test_outbox` and no `AT_API_KEY`**: one-time codes are not delivered — no sign-up,
  no phone sign-in.
* **No active InSAR generation**: `insar-backend.sh` refuses to start; the Weespas risk pill says "Risk data
  unavailable". The synthetic generation of §2 labels every AOI `synthetic` — it is demonstration data, not
  measurements. Weespas resolves `INSAR_DUCKDB_PATH` when it starts: restart it after a new generation is
  published.
* **No `INSAR_ADMIN_TOKEN`**: the control API answers 503 to refresh calls.
* **No `PE_USERS_LOOKUP_SECRET`**: live viewers on the seller console show as "Guest".
* **No twin workers**: reviewer decisions stay "requested", CSV uploads stay "pending".
* **No `PE_TWIN_TILES3D_ROOT` / `PE_TWIN_TERRAIN_ROOT`**: the 3D view says that no tiles are available.
* **A fresh twin database is empty**: `/v1/me` and the contribution path work; asset, review-queue and 3D routes
  have nothing to return until data is ingested (`twin/README.md`).
* **Payments**: Commerce's `PAYMENT_RAIL` defaults to `stub`; Weespas billing is off without the `MPESA_*`
  settings. Leave both that way locally.
* **NOT VERIFIED on 2026-12-05**: `mobility-backend.sh` (no mobility environment in the checkout that was
  tested); the Weespas risk pill end to end (the database opens, but an empty Weespas database
  has no listing to resolve); a real pipeline rebuild; the demo seeders (deliberately not run).
* `uvicorn --reload` restarts a backend whenever a file under its directory changes — expect restarts while
  someone edits that service.
