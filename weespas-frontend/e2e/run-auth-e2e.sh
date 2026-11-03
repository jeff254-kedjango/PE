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
#   KEEP_STACK=1   leave the stack running afterwards (prints how to stop it)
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
PIDS=()

cleanup() {
  local code=$?
  # The throwaway admin's sign-in details were only needed while the scenarios ran.
  [ -n "${E2E_OUTPUT_DIR:-}" ] && rm -f "$E2E_OUTPUT_DIR/admin.json" 2>/dev/null || true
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
  export DATABASE_URL="postgresql://weespas_e2e@127.0.0.1:$PG_PORT/weespas_e2e"
  echo "database: disposable Postgres on :$PG_PORT"
else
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

# Create the schema ONCE before the workers start. The app also runs create_all() in every
# worker's startup hook, and two workers doing that concurrently on an empty Postgres race
# each other (duplicate pg_type) — a pre-existing startup hazard, sidestepped here.
( cd "$RUN_DIR/cwd" && "$PY" -c "import PE.weespas.main; from PE.weespas.core.database import create_tables; create_tables()" ) \
  >"$RUN_DIR/schema.log" 2>&1

( cd "$RUN_DIR/cwd" && exec "$PY" -m uvicorn PE.weespas.main:app --host 127.0.0.1 \
    --port "$API_PORT" --workers 2 --log-level info ) >"$RUN_DIR/api.log" 2>&1 &
PIDS+=($!)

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
