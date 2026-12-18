#!/usr/bin/env bash
# Shared helpers for the PE/dev launchers. Sourced, not executed.
set -euo pipefail

PE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"   # this checkout, wherever it is (…/PE)
REPO_ROOT="$(dirname "$PE_ROOT")"                            # its parent: `import PE.…` resolves from here
WEESPAS_DIR="$PE_ROOT/weespas"
WEESPAS_FE_DIR="$PE_ROOT/weespas-frontend"
INSAR_DIR="$PE_ROOT/InSAR-Final-main/backend"
INSAR_FE_DIR="$PE_ROOT/InSAR-Final-main/frontend"
COMMERCE_DIR="$PE_ROOT/commerce"
MOBILITY_DIR="$PE_ROOT/mobility"

# Optional shared dev env (read BEFORE the environments below are resolved, so dev.env may name them).
[ -f "$PE_ROOT/dev/dev.env" ] && set -a && . "$PE_ROOT/dev/dev.env" && set +a

# The Python environment (its bin/ directory) of each backend. In this order:
#   1. an explicit <SERVICE>_VENV in the environment or in dev/dev.env   (WEESPAS_VENV, INSAR_VENV, COMMERCE_VENV,
#      MOBILITY_VENV, TWIN_VENV — the path of a bin/ directory);
#   2. the service's own .venv                                            (weespas/.venv, commerce/.venv, …);
#   3. the lock-built CI environment .ci-work/venvs/<name>                (ci/lib.sh pe_setup_venv creates it: any
#      ci/test-backend.sh <service> run does).
# Nothing is created here. When none exists the variable keeps the service's own .venv path and the launcher stops
# with pe_require_tool's message instead of a "No such file or directory".
pe_venv_bin() {
  local override="$1" own="$2" ci="$PE_ROOT/.ci-work/venvs/$3/bin"
  if [ -n "$override" ]; then echo "$override"
  elif [ -x "$own/python" ]; then echo "$own"
  elif [ -x "$ci/python" ]; then echo "$ci"
  else echo "$own"; fi
}
WEESPAS_VENV="$(pe_venv_bin "${WEESPAS_VENV:-}" "$WEESPAS_DIR/.venv/bin" weespas)"
INSAR_VENV="$(pe_venv_bin "${INSAR_VENV:-}" "$INSAR_DIR/.venv/bin" insar)"
COMMERCE_VENV="$(pe_venv_bin "${COMMERCE_VENV:-}" "$COMMERCE_DIR/.venv/bin" commerce)"
MOBILITY_VENV="$(pe_venv_bin "${MOBILITY_VENV:-}" "$MOBILITY_DIR/.venv/bin" mobility)"
TWIN_VENV="$(pe_venv_bin "${TWIN_VENV:-}" "$PE_ROOT/twin/.venv/bin" twin)"

# pe_require_tool BIN_DIR TOOL SERVICE OVERRIDE_VAR → stops the launcher, saying what to do, when the environment
# or the tool is missing.
pe_require_tool() {
  local bin="$1" tool="$2" service="$3" var="$4"
  [ -x "$bin/$tool" ] && return 0
  echo "✗ $service: no '$tool' in $bin" >&2
  echo "  No Python environment for $service was found. Either" >&2
  echo "    • build the locked one:  ci/test-backend.sh <service>  creates .ci-work/venvs/<service> (ci/README.md), or" >&2
  echo "    • create the service's own .venv with python3.12 and its lock (dev/README.md, First-time setup), or" >&2
  echo "    • set $var=/path/to/an/environment/bin in dev/dev.env." >&2
  exit 1
}

# The development JWT key pair of THIS checkout (dev/keys/*.pem: git-ignored; created once by the developer as
# dev/keys/.gitignore says). A launcher never creates, copies, prints or replaces a key: it only hands the PATH of
# an existing file to the service that needs it. Weespas signs with the private key; Commerce, Mobility, InSAR and
# the twin API verify with the public key.
PE_DEV_JWT_PRIVATE_KEY="$PE_ROOT/dev/keys/insar_jwt_private.pem"
PE_DEV_JWT_PUBLIC_KEY="$PE_ROOT/dev/keys/insar_jwt_public.pem"

# pe_default_key_path VAR FILE [SERVICE_ENV_FILE] → 0 when VAR ends up configured, 1 when it does not.
# Exports VAR=FILE only when (a) VAR is not already in the environment, (b) the service's own .env — which the
# service reads itself — does not set VAR, and (c) FILE exists. An explicit setting always wins; nothing is printed
# but the path.
pe_default_key_path() {
  local var="$1" file="$2" envfile="${3:-}"
  [ -n "${!var:-}" ] && return 0
  if [ -n "$envfile" ] && [ -f "$envfile" ] && grep -qE "^[[:space:]]*(export[[:space:]]+)?${var}=" "$envfile"; then
    return 0
  fi
  if [ -f "$file" ]; then
    export "$var=$file"
    return 0
  fi
  return 1
}

# pe_env_is_set VAR [SERVICE_ENV_FILE] → 0 when VAR is in the environment (non-empty) or the service's own .env sets it.
pe_env_is_set() {
  local var="$1" envfile="${2:-}"
  [ -n "${!var:-}" ] && return 0
  [ -n "$envfile" ] && [ -f "$envfile" ] && grep -qE "^[[:space:]]*(export[[:space:]]+)?${var}=" "$envfile"
}

# pe_default_env VAR VALUE [SERVICE_ENV_FILE] → exports VAR=VALUE unless VALUE is empty, VAR is already in the
# environment, or the service's own .env sets VAR (the service reads that file itself, and an environment variable
# would override it). The same precedence as pe_default_key_path. The value is never printed.
pe_default_env() {
  local var="$1" value="$2" envfile="${3:-}"
  [ -n "$value" ] || return 0
  pe_env_is_set "$var" "$envfile" && return 0
  export "$var=$value"
}

# Weespas and Commerce both read DATABASE_URL (and Weespas SECRET_KEY, APP_ENV, …) — names that cannot live in the
# ONE dev/dev.env every launcher sources, because each would reach every service. dev.env therefore carries them
# under PE_WEESPAS_* / PE_COMMERCE_* and these two helpers hand each service its own, the way the PE_*_SECRET
# values are handed out. A service's own .env (weespas/.env, commerce/.env) still wins: nothing is exported for a
# variable it sets. Used by every launcher that imports the service's settings (API, Celery, sweeper, seeders).
pe_weespas_env() {
  local f="$WEESPAS_DIR/.env" v
  pe_default_env DATABASE_URL "${PE_WEESPAS_DATABASE_URL:-}" "$f"
  pe_default_env SECRET_KEY "${PE_WEESPAS_SECRET_KEY:-}" "$f"
  pe_default_env APP_ENV "${PE_WEESPAS_APP_ENV:-}" "$f"
  pe_default_env SMS_PROVIDER "${PE_WEESPAS_SMS_PROVIDER:-}" "$f"
  pe_default_env SMS_TEST_OUTBOX_PATH "${PE_WEESPAS_SMS_TEST_OUTBOX_PATH:-}" "$f"
  # Where the uploaded media is (weespas/core/media_storage.py). Unset ⇒ weespas/uploads and weespas/private_documents
  # of THIS checkout. Set them when the media lives outside the checkout (shared storage).
  pe_default_env UPLOAD_DIR "${PE_WEESPAS_UPLOAD_DIR:-}" "$f"
  pe_default_env PRIVATE_DOCUMENT_DIR "${PE_WEESPAS_PRIVATE_DOCUMENT_DIR:-}" "$f"
  # Where Weespas reaches the twin API server-side (identity verification of discovery results, the M12 condition
  # proxy). Unset ⇒ Weespas answers twin-not-configured / UNVERIFIED (fail closed). dev.env: PE_TWIN_API_URL.
  pe_default_env TWIN_API_URL "${PE_TWIN_API_URL:-}" "$f"
  # WP-C12 / M12 uploads (shop-floor attachments, condition evidence, IFC files) pass weespas/shopfloor/scanner.py and
  # fail closed without a scanner. `local-test` is the DEVELOPMENT / TEST engine: it is handed over on the development
  # tap only; on the production tap Weespas itself refuses it too (no scanner → nothing is released).
  case "${APP_ENV:-${PE_WEESPAS_APP_ENV:-}}" in
    development|test) pe_default_env SHOPFLOOR_SCANNER "${PE_WEESPAS_SHOPFLOOR_SCANNER:-}" "$f" ;;
    *) [ -n "${PE_WEESPAS_SHOPFLOOR_SCANNER:-}" ] && echo "  ⓘ PE_WEESPAS_SHOPFLOOR_SCANNER ignored: the tap is not development / test." >&2 ;;
  esac
  for v in DATABASE_URL SECRET_KEY; do
    pe_env_is_set "$v" "$f" && continue
    echo "✗ weespas: $v is not configured (no weespas/.env sets it, and PE_WEESPAS_$v is not in dev/dev.env)." >&2
    echo "  A local stack needs a LOCAL, DISPOSABLE PostgreSQL database: see dev/README.md, \"Databases\"." >&2
    exit 1
  done
}
pe_commerce_env() {
  local f="$COMMERCE_DIR/.env"
  pe_default_env DATABASE_URL "${PE_COMMERCE_DATABASE_URL:-}" "$f"
  pe_env_is_set DATABASE_URL "$f" && return 0
  echo "✗ commerce: DATABASE_URL is not configured (no commerce/.env sets it, and PE_COMMERCE_DATABASE_URL is not in" >&2
  echo "  dev/dev.env). A local stack needs a LOCAL, DISPOSABLE PostgreSQL + PostGIS database: dev/README.md, \"Databases\"." >&2
  exit 1
}

# The InSAR data directory of this checkout (INSAR_DATA_DIR overrides it, for the InSAR processes and for this).
pe_insar_data_dir() { echo "${INSAR_DATA_DIR:-$INSAR_DIR/data}"; }

# pe_insar_duckdb_path → prints the DuckDB file Weespas may read for the listing risk pill, or nothing: the database
# of the ACTIVE dataset generation (data/active.json → data/generations/<id>/demo.duckdb), else a legacy
# data/demo.duckdb. Derived from the checkout — no machine-specific path belongs in a template. The path is resolved
# when the launcher starts: after a new generation is published, restart Weespas.
pe_insar_duckdb_path() {
  local d gen; d="$(pe_insar_data_dir)"
  if [ -f "$d/active.json" ]; then
    gen="$(sed -n 's/.*"generation_id"[[:space:]]*:[[:space:]]*"\(gen-[^"/]*\)".*/\1/p' "$d/active.json" | head -n 1)"
    if [ -n "$gen" ] && [ -f "$d/generations/$gen/demo.duckdb" ]; then echo "$d/generations/$gen/demo.duckdb"; return 0; fi
  fi
  if [ -f "$d/demo.duckdb" ]; then echo "$d/demo.duckdb"; fi
  return 0
}

# pe_require_redis_for_celery BROKER_URL → stops a Celery launcher when the Redis server behind the broker is too old.
# The locked kombu (5.7) restores unacknowledged messages with `ZRANGE … BYSCORE REV`, a Redis ≥ 6.2 command: on an
# older server (Ubuntu 22.04 ships redis-server 6.0.16) every worker connects, then dies at once with
# "ResponseError: value is not an integer or out of range". The API processes are not affected — only Celery workers.
# A server that does not answer `redis-cli info` here (down, or password-protected) is only reported: Celery's own
# message follows. PE_SKIP_REDIS_VERSION_CHECK=1 skips the check.
pe_require_redis_for_celery() {
  local url="$1" host=localhost port=6379 ver major minor
  [ "${PE_SKIP_REDIS_VERSION_CHECK:-0}" = "1" ] && return 0
  command -v redis-cli >/dev/null 2>&1 || return 0
  if [[ "$url" =~ ^rediss?://([^@/]*@)?([^:/@]+)(:([0-9]+))? ]]; then host="${BASH_REMATCH[2]}"; port="${BASH_REMATCH[4]:-6379}"; fi
  # `redis-cli` can hang instead of failing when nothing listens (seen on WSL2): always bounded.
  ver="$(timeout 3 redis-cli -h "$host" -p "$port" info server 2>/dev/null | sed -n 's/^redis_version:\([0-9][0-9.]*\).*/\1/p' | head -n 1)" || true
  if [ -z "$ver" ]; then
    echo "  ⓘ no Redis answered at $host:$port (not running, or it needs a password) — the workers will keep retrying." >&2
    return 0
  fi
  major="${ver%%.*}"; minor="${ver#*.}"; minor="${minor%%.*}"
  if [ "$major" -lt 6 ] || { [ "$major" -eq 6 ] && [ "$minor" -lt 2 ]; }; then
    echo "✗ Redis $ver at $host:$port is too old for the Celery workers: they need Redis ≥ 6.2 (ZRANGE … BYSCORE)." >&2
    echo "  The workers would connect and exit at once. Run a newer redis-server for the broker (the API processes" >&2
    echo "  work with this one), or set PE_SKIP_REDIS_VERSION_CHECK=1 to try anyway." >&2
    exit 1
  fi
}

# pe_reload_args CODE_DIR → uvicorn's auto-reload arguments, ONLY when PE_DEV_RELOAD=1 (default: none — no reload).
# Measured 2026-12-14: without the `watchfiles` package (not in the Weespas / Commerce locks) uvicorn falls back to
# StatReload, which polls every file of the tree several times a second — 16 % (Weespas) and 12 % (Commerce) of a CPU
# core while idle — runs an extra reloader process per service, and restarted the API whenever ANY file changed
# (tests included). When enabled, only CODE_DIR is watched and tests/ are excluded.
pe_reload_args() {
  [ "${PE_DEV_RELOAD:-0}" = "1" ] || return 0
  printf '%s\n' --reload --reload-dir "$1" --reload-exclude 'tests/*' --reload-exclude '*/tests/*'
}

# Refuse to start if a port is already taken — clearer than a uvicorn stacktrace.
require_port_free() {
  local port="$1" name="$2"
  if command -v ss >/dev/null 2>&1 && ss -ltn "( sport = :$port )" 2>/dev/null | grep -q ":$port"; then
    echo "✗ Port $port is already in use — cannot start $name." >&2
    echo "  Find it with:  ss -ltnp '( sport = :$port )'" >&2
    exit 1
  fi
}

banner() { echo "▶ $*"; }
