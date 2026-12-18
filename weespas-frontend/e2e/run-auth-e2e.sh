#!/usr/bin/env bash
# Run the authentication browser tests (auth.e2e.cjs) against a THROWAWAY local stack.
#
# Everything this starts is private to one run and lives in a temp directory:
#   * a Redis on a private port            (one-time-code + rate-limit state)
#   * a Postgres cluster made with initdb  (falls back to a SQLite file if initdb is missing)
#   * the Weespas API, 2 uvicorn workers   (so limits are exercised ACROSS workers)
#   * a production build of this frontend, served by `vite preview`
#   * (image-privacy spec only) two tiny image servers the SPEC starts itself, on private ports:
#     an APPROVED media origin (built into the frontend as VITE_MEDIA_ORIGINS) and an
#     UNTRUSTED one that only records what reaches it
# It never touches a developer's real database, real Redis, the default ports or a real SMS
# provider: codes are delivered to a file by the test-only outbox (SMS_PROVIDER=test_outbox,
# which the API only accepts together with APP_ENV=test). Nothing is written inside the repo.
#
# Requirements (no change to this package's dependencies):
#   WEESPAS_PYTHON   python that has weespas/requirements.txt installed (default: python3)
#   NODE_PATH        a node_modules that contains @playwright/test (and, optionally,
#                    @axe-core/playwright) — the same NODE_PATH convention commerce/e2e uses.
#                    e.g.  mkdir /tmp/pw && cd /tmp/pw && npm i @playwright/test @axe-core/playwright
#                          npx playwright install chromium
#   redis-server on PATH; initdb/pg_ctl on PATH or under /usr/lib/postgresql/*/bin (optional).
#
# Usage:  NODE_PATH=/tmp/pw/node_modules weespas-frontend/e2e/run-auth-e2e.sh [playwright args]
#   KEEP_STACK=1     leave the stack running afterwards (prints how to stop it)
#   E2E_REQUIRE_POSTGRES=1  fail instead of falling back to SQLite when initdb is missing (CI sets it)
#   E2E_DOWNSTREAM=1 ALSO start the downstream services the commerce / InSAR specs need, each
#                    authorizing every request with the Weespas session authority
#                    (POST /internal/auth/introspect, its own throwaway credential):
#                      * commerce (uvicorn, its own database in the same throwaway Postgres —
#                        needs initdb + PostGIS; COMMERCE_PYTHON, default commerce/.venv)
#                      * the InSAR read API on a throwaway copy of demo.duckdb with no-data
#                        fixtures (dev/e2e/insar_nodata_fixture.py; INSAR_PYTHON, default
#                        InSAR-Final-main/backend/.venv)
#                      * the InSAR SPA (vite, proxying /api to that read API)
#                    Without it, specs that need these services are reported as skipped.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FRONTEND_DIR="$(cd "$HERE/.." && pwd)"
REPO_ROOT="$(cd "$FRONTEND_DIR/.." && pwd)"
PY="${WEESPAS_PYTHON:-python3}"

: "${NODE_PATH:?set NODE_PATH to a node_modules containing @playwright/test (see header)}"
PW_BIN="$(printf '%s' "$NODE_PATH" | cut -d: -f1)/.bin/playwright"
[ -x "$PW_BIN" ] || { echo "no playwright binary at $PW_BIN" >&2; exit 2; }
command -v redis-server >/dev/null || { echo "redis-server not found on PATH" >&2; exit 2; }

RUN_DIR="$(mktemp -d "${TMPDIR:-/tmp}/weespas-auth-e2e.XXXXXX")"
API_PORT="${E2E_API_PORT:-18010}"
WEB_PORT="${E2E_WEB_PORT:-15180}"
REDIS_PORT="${E2E_REDIS_PORT:-16391}"
PG_PORT="${E2E_PG_PORT:-15441}"
MEDIA_PORT="${E2E_MEDIA_PORT:-15190}"          # approved media origin (image-privacy spec)
UNTRUSTED_PORT="${E2E_UNTRUSTED_PORT:-15191}"  # untrusted image host   (image-privacy spec)
DOWNSTREAM="${E2E_DOWNSTREAM:-0}"
COMMERCE_PORT="${E2E_COMMERCE_PORT:-18013}"    # commerce API          (E2E_DOWNSTREAM=1)
INSAR_API_PORT="${E2E_INSAR_API_PORT:-18012}"  # InSAR read API        (E2E_DOWNSTREAM=1)
INSAR_WEB_PORT="${E2E_INSAR_WEB_PORT:-15183}"  # InSAR SPA             (E2E_DOWNSTREAM=1)
# The InSAR SPA proxies /twin-api to the twin API (InSAR-Final-main/frontend/vite.config.ts), whose default target is
# the DEVELOPMENT port :8005. This stack starts no twin API, so the SPA is pointed at a private port on which nothing
# may listen: the twin is "not answering", exactly as on a CI runner. Left at :8005, a developer's REAL twin API
# answered this stack's tokens with 401 and the SPA ended the session (2026-12-14: four downstream specs failed).
TWIN_ABSENT_PORT="${E2E_TWIN_ABSENT_PORT:-18015}"
PIDS=()

cleanup() {
  local code=$?
  # The throwaway admin's sign-in details were only needed while the scenarios ran.
  [ -n "${E2E_OUTPUT_DIR:-}" ] && rm -f "$E2E_OUTPUT_DIR/admin.json" 2>/dev/null || true
  # Evidence of the privilege model this run used (provisioning + install + audit output; no secrets).
  if [ -n "${E2E_OUTPUT_DIR:-}" ]; then
    for f in schema.log commerce-schema.log; do
      [ -f "$RUN_DIR/$f" ] && cp "$RUN_DIR/$f" "$E2E_OUTPUT_DIR/$f" 2>/dev/null || true
    done
  fi
  if [ "${KEEP_STACK:-0}" = "1" ]; then
    echo "KEEP_STACK=1 — stack left running. Stop it with: kill ${PIDS[*]:-}; rm -rf $RUN_DIR"
    exit $code
  fi
  for pid in "${PIDS[@]:-}"; do [ -n "$pid" ] && kill "$pid" 2>/dev/null || true; done
  for pid in "${PIDS[@]:-}"; do [ -n "$pid" ] && wait "$pid" 2>/dev/null || true; done
  [ -d "$RUN_DIR/pg" ] && "$PG_CTL" -D "$RUN_DIR/pg" -m immediate stop >/dev/null 2>&1 || true
  sleep 0.5
  rm -rf "$RUN_DIR"
  exit $code
}
trap cleanup EXIT INT TERM

wait_http() {  # url, label, tries
  local i
  for i in $(seq 1 "${3:-80}"); do
    if curl -fsS -o /dev/null --max-time 2 "$1" 2>/dev/null; then return 0; fi
    sleep 0.5
  done
  echo "$2 did not come up at $1 — see $RUN_DIR/*.log" >&2
  KEEP_STACK=0; tail -n 30 "$RUN_DIR"/*.log >&2 || true
  return 1
}

# ---- import root: the code imports `PE.weespas...`, so the repo must be reachable as `PE` ----
mkdir -p "$RUN_DIR/root" "$RUN_DIR/cwd"
ln -s "$REPO_ROOT" "$RUN_DIR/root/PE"
export PYTHONPATH="$RUN_DIR/root" PYTHONDONTWRITEBYTECODE=1

# ---- Redis (private port, no persistence) ----
redis-server --port "$REDIS_PORT" --bind 127.0.0.1 --save "" --appendonly no \
  --dir "$RUN_DIR" --logfile "$RUN_DIR/redis.log" --daemonize no &
PIDS+=($!)

# ---- Database ----
PG_CTL="$(command -v pg_ctl || ls /usr/lib/postgresql/*/bin/pg_ctl 2>/dev/null | sort -V | tail -1 || true)"
if [ -n "$PG_CTL" ] && [ -x "$(dirname "$PG_CTL")/initdb" ]; then
  PGBIN="$(dirname "$PG_CTL")"
  mkdir -p "$RUN_DIR/pgsock"
  "$PGBIN/initdb" -D "$RUN_DIR/pg" -U weespas_e2e --auth=trust -E UTF8 --locale=C >/dev/null
  "$PG_CTL" -D "$RUN_DIR/pg" -w -l "$RUN_DIR/postgres.log" \
    -o "-p $PG_PORT -c listen_addresses=127.0.0.1 -k $RUN_DIR/pgsock -c fsync=off" start >/dev/null
  "$PGBIN/createdb" -h 127.0.0.1 -p "$PG_PORT" -U weespas_e2e weespas_e2e
  # The production privilege model (ops/README.md): weespas_e2e is only the provisioning superuser.
  # The schema is installed by the migrator as weespas_owner; the API (and every seed the specs run)
  # connects as weespas_app, the session authority pool as the read-only weespas_authority, and
  # start-up VERIFIES instead of creating — so every browser journey also proves the runtime roles
  # suffice.
  PG_ADMIN_URL="postgresql+psycopg2://weespas_e2e@127.0.0.1:$PG_PORT/weespas_e2e"
  export DATABASE_URL="postgresql://weespas_app@127.0.0.1:$PG_PORT/weespas_e2e"
  export AUTHORITY_DATABASE_URL="postgresql://weespas_authority@127.0.0.1:$PG_PORT/weespas_e2e"
  export DATABASE_SCHEMA_STARTUP=verify
  echo "database: disposable Postgres on :$PG_PORT (separated roles: weespas_app / weespas_authority)"
else
  # CI sets E2E_REQUIRE_POSTGRES=1: a run meant to exercise PostgreSQL must not pass on SQLite.
  if [ "${E2E_REQUIRE_POSTGRES:-0}" = "1" ]; then
    echo "E2E_REQUIRE_POSTGRES=1 but initdb/pg_ctl were not found — refusing the SQLite fallback" >&2
    exit 2
  fi
  export DATABASE_URL="sqlite:///$RUN_DIR/weespas_e2e.sqlite3"
  echo "database: disposable SQLite file (initdb not found)"
fi

# ---- API environment: TEST ONLY. Every limit is the shipped default except the resend
#      cooldown, shortened so a browser test does not sit through a minute between resends. ----
export APP_ENV=test
export SMS_PROVIDER=test_outbox
export SMS_TEST_OUTBOX_PATH="$RUN_DIR/sms-outbox.jsonl"
export SECRET_KEY="$("$PY" -c 'import secrets; print(secrets.token_urlsafe(48))')"
export DEBUG=true                       # on purpose: debug must not expose a code anywhere
export COOKIE_SECURE=false
export REDIS_URL="redis://127.0.0.1:$REDIS_PORT/0"
export CELERY_BROKER_URL="redis://127.0.0.1:$REDIS_PORT/1"
export CELERY_RESULT_BACKEND="redis://127.0.0.1:$REDIS_PORT/1"
export CORS_ORIGINS="http://127.0.0.1:$WEB_PORT,http://localhost:$WEB_PORT"
export OTP_SEND_COOLDOWN_S="${OTP_SEND_COOLDOWN_S:-6}"     # shipped default: 60
unset AT_API_KEY || true

if [ "$DOWNSTREAM" = "1" ]; then
  [ -n "${PGBIN:-}" ] || { echo "E2E_DOWNSTREAM=1 needs initdb (commerce runs on Postgres + PostGIS)" >&2; exit 2; }
  # The dev RS256 pair: Weespas signs commerce / InSAR tokens with it, both services verify.
  # E2E_JWT_KEY_DIR: a directory OUTSIDE the checkout holding a throwaway pair of the same two names (a checkout
  # whose dev/keys must stay empty); default: dev/keys.
  KEY_DIR="${E2E_JWT_KEY_DIR:-$REPO_ROOT/dev/keys}"
  export INSAR_JWT_PRIVATE_KEY_PATH="$KEY_DIR/insar_jwt_private.pem"
  export INSAR_JWT_PUBLIC_KEY_PATH="$KEY_DIR/insar_jwt_public.pem"
  # Each downstream service's own credential for the session authority (throwaway, per run).
  export COMMERCE_INTROSPECTION_SECRET="$("$PY" -c 'import secrets; print(secrets.token_urlsafe(32))')"
  export INSAR_INTROSPECTION_SECRET="$("$PY" -c 'import secrets; print(secrets.token_urlsafe(32))')"
  export COMMERCE_PUBLIC_URL="http://127.0.0.1:$COMMERCE_PORT"
  export INSAR_PUBLIC_URL="http://127.0.0.1:$INSAR_WEB_PORT"
  # The InSAR SPA calls Weespas directly (/insar/verify, telemetry).
  export CORS_ORIGINS="$CORS_ORIGINS,http://127.0.0.1:$INSAR_WEB_PORT"
fi

# Create the schema ONCE before the workers start. On PostgreSQL: provision the roles (superuser),
# then the migration process installs the schema as the owner (python -m PE.weespas.scripts.db_migrate,
# which also audits the result). On SQLite: create_all, as before (one role, nothing to separate).
# ---- WP-C12: what the shop-floor journey (shop-floor.e2e.cjs) needs from the stack, set only when the run NAMES it
# (ci/test-e2e.sh, the audit tool) and only where the caller has not set a value: the development scanner (EICAR only;
# refused in production), a private attachment directory of THIS run outside the public media root, and the rule that
# prompt bodies live in a volatile store (this stack's Redis runs without snapshots or an append-only file). Every
# rate limit stays at its shipped default — the journey waits out the per-pair prompt limit itself.
for arg in "$@"; do case "$arg" in *shop-floor.e2e.cjs*)
  export SHOPFLOOR_SCANNER="${SHOPFLOOR_SCANNER:-local-test}"
  export SHOPFLOOR_ATTACHMENT_DIR="${SHOPFLOOR_ATTACHMENT_DIR:-$RUN_DIR/sf-attachments}"
  export SHOPFLOOR_REQUIRE_VOLATILE_REDIS="${SHOPFLOOR_REQUIRE_VOLATILE_REDIS:-1}"
  export E2E_SF_ATTACHMENT_DIR="${E2E_SF_ATTACHMENT_DIR:-$SHOPFLOOR_ATTACHMENT_DIR}"
  ;; esac; done

# ---- M12 (opt-in, E2E_TWIN=1; default off — every other journey is untouched): the REAL twin API beside this Weespas,
# for the property owner's building-condition and BIM journey (property-condition.e2e.cjs). Weespas signs the session
# tokens and the ownership attestation with its own RS256 key and answers the twin's introspection; the twin side
# (python -m PE.twin.e2e.m12_twin_side: disposable PostGIS cluster, migration 0028, a development identity for a
# genuine M4 candidate footprint, TWIN_BIM_ROOT in the run directory) is started once the API is up, further down.
TWIN="${E2E_TWIN:-}"
if [ -z "$TWIN" ]; then          # not stated: on only when the run NAMES the journey that needs it (ci/test-e2e.sh, the audit tool)
  TWIN=0
  for arg in "$@"; do case "$arg" in *property-condition.e2e.cjs*) TWIN=1 ;; esac; done
fi
TWIN_PORT="${E2E_TWIN_PORT:-18016}"
# the genuine M4 candidate the development identity is issued for (internal engineering data: kept outside the repository)
E2E_TWIN_POINTS="${E2E_TWIN_POINTS:-$HOME/.local/share/pe-m12/genuine-m4-candidate-points.json}"
if [ "$TWIN" = "1" ]; then
  [ -f "$E2E_TWIN_POINTS" ] || { echo "the twin journey needs E2E_TWIN_POINTS (a JSON of genuine M4 candidate points); none at $E2E_TWIN_POINTS" >&2; exit 2; }
  [ -n "${PGBIN:-}" ] || { echo "E2E_TWIN=1 needs initdb (the twin runs on PostgreSQL + PostGIS; Weespas on separated roles)" >&2; exit 2; }
  TWIN_PY="${TWIN_PYTHON:-$REPO_ROOT/.ci-work/venvs/twin/bin/python}"
  [ -x "$TWIN_PY" ] || { echo "no twin interpreter at $TWIN_PY (set TWIN_PYTHON)" >&2; exit 2; }
  KEY_DIR="${E2E_JWT_KEY_DIR:-$REPO_ROOT/dev/keys}"
  export INSAR_JWT_PRIVATE_KEY_PATH="${INSAR_JWT_PRIVATE_KEY_PATH:-$KEY_DIR/insar_jwt_private.pem}"
  export INSAR_JWT_PUBLIC_KEY_PATH="${INSAR_JWT_PUBLIC_KEY_PATH:-$KEY_DIR/insar_jwt_public.pem}"
  [ -f "$INSAR_JWT_PRIVATE_KEY_PATH" ] && [ -f "$INSAR_JWT_PUBLIC_KEY_PATH" ] \
    || { echo "E2E_TWIN=1 needs the RS256 key pair at $KEY_DIR (ci/lib.sh pe_dev_keys)" >&2; exit 2; }
  export TWIN_INTROSPECTION_SECRET="$("$PY" -c 'import secrets; print(secrets.token_urlsafe(32))')"
  export TWIN_API_URL="http://127.0.0.1:$TWIN_PORT"
  export TWIN_READ_TIMEOUT_S=5
  export SHOPFLOOR_SCANNER="${SHOPFLOOR_SCANNER:-local-test}"      # the development engine (EICAR only); refused in production
  export PRIVATE_DOCUMENT_DIR="$RUN_DIR/private_documents"         # evidence files and IFC originals of THIS run only
fi

if [ -n "${PG_ADMIN_URL:-}" ]; then
  # M7 security hardening (ops/db/assertions.py): who a document transaction acts for is an assertion the database
  # verifies. Throwaway key pairs for this run: the API's (registered in weespas_e2e) and — the main app also serves
  # /internal/auth — the session authority's (registered in commerce_e2e below). Private halves stay in $RUN_DIR.
  mkdir -p "$RUN_DIR/keys" && chmod 700 "$RUN_DIR/keys"
  for k in weespas-api authority; do
    ( cd "$RUN_DIR/cwd" && "$PY" -m PE.ops.db.assertion_keys generate --bits 2048 \
        --private "$RUN_DIR/keys/$k.pem" --public "$RUN_DIR/keys/$k.pub.pem" ) >>"$RUN_DIR/schema.log" 2>&1
  done
  export DB_ASSERTION_KEY_PATH="$RUN_DIR/keys/weespas-api.pem" DB_ASSERTION_KID=e2e-weespas-api DB_ASSERTION_ISSUER=weespas-api
  export AUTHORITY_DB_ASSERTION_KEY_PATH="$RUN_DIR/keys/authority.pem" AUTHORITY_DB_ASSERTION_KID=e2e-authority
  ( cd "$RUN_DIR/cwd" && PE_DB_ADMIN_URL="$PG_ADMIN_URL" "$PY" -m PE.ops.db provision --service weespas --database weespas_e2e \
    && PE_DB_ADMIN_URL="$PG_ADMIN_URL" "$PY" -m PE.ops.db assertion-key-register --service weespas --database weespas_e2e \
       --profile weespas-api --kid e2e-weespas-api --public-key "$RUN_DIR/keys/weespas-api.pub.pem" \
    && ALEMBIC_DATABASE_URL="postgresql+psycopg2://weespas_migrator@127.0.0.1:$PG_PORT/weespas_e2e" \
       ALEMBIC_SET_ROLE=weespas_owner "$PY" -m PE.weespas.scripts.db_migrate install ) \
    >"$RUN_DIR/schema.log" 2>&1 || { cat "$RUN_DIR/schema.log" >&2; echo "schema install failed" >&2; exit 2; }
else
  ( cd "$RUN_DIR/cwd" && "$PY" -c "import PE.weespas.main; from PE.weespas.core.database import create_tables; create_tables()" ) \
    >"$RUN_DIR/schema.log" 2>&1
fi

( cd "$RUN_DIR/cwd" && exec "$PY" -m uvicorn PE.weespas.main:app --host 127.0.0.1 \
    --port "$API_PORT" --workers 2 --log-level info ) >"$RUN_DIR/api.log" 2>&1 &
PIDS+=($!)

if [ "$DOWNSTREAM" = "1" ]; then
  COMMERCE_PY="${COMMERCE_PYTHON:-$REPO_ROOT/commerce/.venv/bin/python}"
  INSAR_PY="${INSAR_PYTHON:-$REPO_ROOT/InSAR-Final-main/backend/.venv/bin/python}"
  INSAR_FE_DIR="$REPO_ROOT/InSAR-Final-main/frontend"
  # E2E_COMMERCE_ONLY=1: start commerce but NOT the InSAR read API / SPA — for the commerce specs only, on a machine
  # without a published InSAR dataset. The InSAR specs then fail (no E2E_INSAR_* URL): run them without it.
  COMMERCE_ONLY="${E2E_COMMERCE_ONLY:-0}"
  [ "$COMMERCE_ONLY" = "1" ] || [ -f "$INSAR_FE_DIR/node_modules/vite/bin/vite.js" ] \
    || { echo "run npm ci in InSAR-Final-main/frontend first" >&2; exit 2; }
  "$PGBIN/createdb" -h 127.0.0.1 -p "$PG_PORT" -U weespas_e2e commerce_e2e
  mkdir -p "$RUN_DIR/ccwd"
  # Commerce under the same model: provisioned roles + PostGIS, schema applied by commerce_migrator
  # as commerce_owner, the service itself as commerce_app with a verify-only start-up.
  ( cd "$RUN_DIR/ccwd" && env -u ALEMBIC_DATABASE_URL \
      DATABASE_URL="postgresql+psycopg2://commerce_app@127.0.0.1:$PG_PORT/commerce_e2e" \
      PE_DB_ADMIN_URL="postgresql+psycopg2://weespas_e2e@127.0.0.1:$PG_PORT/commerce_e2e" \
      "$COMMERCE_PY" -m PE.ops.db provision --service commerce --database commerce_e2e \
    && env PE_DB_ADMIN_URL="postgresql+psycopg2://weespas_e2e@127.0.0.1:$PG_PORT/commerce_e2e" \
      "$COMMERCE_PY" -m PE.ops.db assertion-key-register --service commerce --database commerce_e2e \
      --profile commerce-tenant --kid e2e-authority --public-key "$RUN_DIR/keys/authority.pub.pem" \
    && env COMMERCE_ENV=development DATABASE_URL="postgresql+psycopg2://commerce_app@127.0.0.1:$PG_PORT/commerce_e2e" \
      COMMERCE_MIGRATION_DATABASE_URL="postgresql+psycopg2://commerce_migrator@127.0.0.1:$PG_PORT/commerce_e2e" \
      COMMERCE_MIGRATION_SET_ROLE=commerce_owner "$COMMERCE_PY" -m PE.commerce.scripts.db_migrate apply ) \
    >"$RUN_DIR/commerce-schema.log" 2>&1 \
    || { cat "$RUN_DIR/commerce-schema.log" >&2; echo "commerce schema install failed" >&2; exit 2; }
  # Per-process env (`env`), so nothing here leaks into the Weespas API's environment.
  ( cd "$RUN_DIR/ccwd" && exec env COMMERCE_ENV=development DATABASE_SCHEMA_STARTUP=verify \
      DATABASE_URL="postgresql+psycopg2://commerce_app@127.0.0.1:$PG_PORT/commerce_e2e" \
      COMMERCE_JWT_PUBLIC_KEY_PATH="$INSAR_JWT_PUBLIC_KEY_PATH" \
      REDIS_URL="redis://127.0.0.1:$REDIS_PORT/3" \
      WEESPAS_URL="http://127.0.0.1:$API_PORT" WEESPAS_INTROSPECTION_SECRET="$COMMERCE_INTROSPECTION_SECRET" \
      CORS_ORIGINS="http://127.0.0.1:$WEB_PORT" \
      "$COMMERCE_PY" -m uvicorn PE.commerce.main:app --host 127.0.0.1 --port "$COMMERCE_PORT" ) \
    >"$RUN_DIR/commerce.log" 2>&1 &
  PIDS+=($!)

  if [ "$COMMERCE_ONLY" != "1" ]; then
  # A throwaway copy of the demo DB with a measured-zero, an unmeasured and a flagged-unmeasured
  # building; the real InSAR app serves it.
  INSAR_FIXTURE="$( cd "$REPO_ROOT/InSAR-Final-main/backend" && \
    "$INSAR_PY" "$REPO_ROOT/dev/e2e/insar_nodata_fixture.py" build "$RUN_DIR/insar.duckdb" )"
  ( cd "$REPO_ROOT/InSAR-Final-main/backend" && exec env -u REDIS_URL INSAR_ENV=development \
      INSAR_JWT_PUBLIC_KEY_PATH="$INSAR_JWT_PUBLIC_KEY_PATH" \
      INSAR_WEESPAS_URL="http://127.0.0.1:$API_PORT" INSAR_WEESPAS_INTROSPECTION_SECRET="$INSAR_INTROSPECTION_SECRET" \
      "$INSAR_PY" "$REPO_ROOT/dev/e2e/insar_nodata_fixture.py" serve "$RUN_DIR/insar.duckdb" "$INSAR_API_PORT" ) \
    >"$RUN_DIR/insar-api.log" 2>&1 &
  PIDS+=($!)

  # The InSAR SPA's dev server is what proxies /api to the read API (vite.config.ts).
  if (exec 3<>"/dev/tcp/127.0.0.1/$TWIN_ABSENT_PORT") 2>/dev/null; then
    echo "port $TWIN_ABSENT_PORT is in use: the InSAR SPA's twin target must be a port nothing listens on" \
         "(set E2E_TWIN_ABSENT_PORT)" >&2
    exit 2
  fi
  ( cd "$INSAR_FE_DIR" && exec env VITE_INSAR_API_TARGET="http://127.0.0.1:$INSAR_API_PORT" \
      VITE_TWIN_API_TARGET="http://127.0.0.1:$TWIN_ABSENT_PORT" \
      VITE_WEESPAS_API="http://127.0.0.1:$API_PORT/api/v1" \
      VITE_WEESPAS_LOGIN_URL="http://127.0.0.1:$WEB_PORT/login" \
      node "$INSAR_FE_DIR/node_modules/vite/bin/vite.js" --host 127.0.0.1 --port "$INSAR_WEB_PORT" --strictPort ) \
    >"$RUN_DIR/insar-web.log" 2>&1 &
  PIDS+=($!)
  fi
fi

# Frontend: a PRODUCTION build served by `vite preview` — what users would actually get, and
# stable under test (the dev server re-optimises dependencies and reloads pages mid-run). The
# build goes to the temp directory, not to ./dist. `exec node …/vite.js` (not `npx vite`) so
# the PID we keep IS the server and cleanup cannot leave it behind holding the port.
VITE_JS="$FRONTEND_DIR/node_modules/vite/bin/vite.js"
[ -f "$VITE_JS" ] || { echo "run npm ci in weespas-frontend first" >&2; exit 2; }
echo "frontend: building…"
# VITE_MEDIA_ORIGINS names ONE extra image origin — the spec's own approved media server — so
# the "explicitly configured media origin" path (page-side check AND the img-src policy built
# from the same value) is exercised for real. Nothing else is trusted: not the untrusted
# server on the next port, not any public host.
# A build has no default API and refuses loopback origins (src/utils/buildImagePolicy.ts): this
# one is FOR this machine, so it says so with WEESPAS_ALLOW_LOOPBACK_BUILD=1. It is a test
# artifact, never a deployable one — `image-csp.mjs verify` rejects it without --allow-loopback.
( cd "$FRONTEND_DIR" && VITE_API_BASE_URL="http://127.0.0.1:$API_PORT/api/v1" \
    VITE_MEDIA_ORIGINS="http://127.0.0.1:$MEDIA_PORT" WEESPAS_ALLOW_LOOPBACK_BUILD=1 \
    node "$VITE_JS" build --outDir "$RUN_DIR/dist" --emptyOutDir --logLevel warn ) >"$RUN_DIR/build.log" 2>&1 \
  || { echo "frontend build failed:" >&2; tail -n 30 "$RUN_DIR/build.log" >&2; exit 1; }
# The same check a deployment runs, on this artifact: its policy names exactly the API and media
# origins it was built for (and would be refused if it named none, a wildcard, or — without the
# flag — a loopback host).
( cd "$FRONTEND_DIR" && node scripts/image-csp.mjs verify --dist "$RUN_DIR/dist" --allow-loopback \
    --expect-api-origin "http://127.0.0.1:$API_PORT" --expect-media-origins "http://127.0.0.1:$MEDIA_PORT" ) \
  >"$RUN_DIR/csp-verify.log" 2>&1 \
  || { echo "image policy check of the built frontend failed:" >&2; cat "$RUN_DIR/csp-verify.log" >&2; exit 1; }
( cd "$FRONTEND_DIR" && exec node "$VITE_JS" preview --outDir "$RUN_DIR/dist" \
    --host 127.0.0.1 --port "$WEB_PORT" --strictPort ) >"$RUN_DIR/web.log" 2>&1 &
PIDS+=($!)

wait_http "http://127.0.0.1:$API_PORT/health" "API" 120
wait_http "http://127.0.0.1:$WEB_PORT/" "frontend" 120
if [ "$TWIN" = "1" ]; then
  export E2E_TWIN_STATE="$RUN_DIR/twin-state.json"
  ( cd "$RUN_DIR/cwd" && exec "$TWIN_PY" -m PE.twin.e2e.m12_twin_side serve --work "$RUN_DIR/twin" --port "$TWIN_PORT" \
      --weespas-url "http://127.0.0.1:$API_PORT" --jwt-public-key "$INSAR_JWT_PUBLIC_KEY_PATH" \
      --introspection-secret "$TWIN_INTROSPECTION_SECRET" --authority-public-key "$RUN_DIR/keys/authority.pub.pem" \
      --authority-kid "$AUTHORITY_DB_ASSERTION_KID" --points "$E2E_TWIN_POINTS" --state "$E2E_TWIN_STATE" \
      ${E2E_OUTPUT_DIR:+--keep-logs "$E2E_OUTPUT_DIR/twin-logs"} ) >"$RUN_DIR/twin-side.log" 2>&1 &
  TWIN_PID=$!
  PIDS+=($TWIN_PID)
  for _ in $(seq 1 600); do                 # the twin registry is seeded and a development identity issued: minutes
    [ -f "$E2E_TWIN_STATE" ] && break
    kill -0 "$TWIN_PID" 2>/dev/null || { echo "the twin side stopped:" >&2; tail -n 40 "$RUN_DIR/twin-side.log" >&2; exit 1; }
    sleep 1
  done
  [ -f "$E2E_TWIN_STATE" ] || { echo "the twin side did not become ready:" >&2; tail -n 40 "$RUN_DIR/twin-side.log" >&2; exit 1; }
  wait_http "http://127.0.0.1:$TWIN_PORT/healthz" "twin API" 60
  export E2E_TWIN=1 E2E_TWIN_PYTHON="$TWIN_PY" E2E_TWIN_API_URL="http://127.0.0.1:$TWIN_PORT"
  echo "twin: real twin API on :$TWIN_PORT (disposable PostGIS; development identity for a genuine M4 candidate footprint)"
else
  export E2E_TWIN=0
fi
if [ "$DOWNSTREAM" = "1" ]; then
  wait_http "http://127.0.0.1:$COMMERCE_PORT/health" "commerce" 120
  export E2E_DOWNSTREAM=1
  export E2E_COMMERCE_URL="http://127.0.0.1:$COMMERCE_PORT"
  if [ "$COMMERCE_ONLY" != "1" ]; then
    wait_http "http://127.0.0.1:$INSAR_API_PORT/health" "InSAR API" 240
    wait_http "http://127.0.0.1:$INSAR_WEB_PORT/" "InSAR SPA" 120
    export E2E_INSAR_API_URL="http://127.0.0.1:$INSAR_API_PORT"
    export E2E_INSAR_WEB_URL="http://127.0.0.1:$INSAR_WEB_PORT"
    export E2E_INSAR_FIXTURE="$INSAR_FIXTURE"
  fi
else
  export E2E_DOWNSTREAM=0
fi

export E2E_WEB_URL="http://127.0.0.1:$WEB_PORT"
export E2E_API_URL="http://127.0.0.1:$API_PORT/api/v1"
export E2E_MEDIA_URL="http://127.0.0.1:$MEDIA_PORT"
export E2E_UNTRUSTED_URL="http://127.0.0.1:$UNTRUSTED_PORT"
export E2E_DIST="$RUN_DIR/dist"
export E2E_OUTBOX="$SMS_TEST_OUTBOX_PATH"
export E2E_REDIS_PORT="$REDIS_PORT"
export E2E_PYTHON="$PY"
export E2E_API_LOG="$RUN_DIR/api.log"
export E2E_OUTPUT_DIR="${E2E_OUTPUT_DIR:-${TMPDIR:-/tmp}/weespas-auth-e2e-results}"

set +e
"$PW_BIN" test --config "$HERE/playwright.config.cjs" "$@"
STATUS=$?
set -e

# The application log of a full run must not contain a single code that was issued.
if [ -s "$SMS_TEST_OUTBOX_PATH" ]; then
  LEAKS="$("$PY" - "$SMS_TEST_OUTBOX_PATH" "$RUN_DIR/api.log" <<'PYEOF'
import json, re, sys
codes = {json.loads(line)["code"] for line in open(sys.argv[1]) if line.strip()}
log = open(sys.argv[2], errors="replace").read()
print(sum(1 for c in codes if re.search(rf"(?<!\d){c}(?!\d)", log)), len(codes))
PYEOF
)"
  echo "log scan: ${LEAKS% *} of ${LEAKS#* } issued codes found in the API log"
  [ "${LEAKS% *}" = "0" ] || STATUS=1
fi
exit $STATUS
