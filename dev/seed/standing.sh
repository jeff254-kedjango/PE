#!/usr/bin/env bash
# The development seed on the STANDING local development environment (the cluster on 127.0.0.1:5433) — run by the
# OPERATOR who owns those databases. See docs/commerce/development-seed.md §9.
#
#   dev/seed/standing.sh dry-run  [--profile default …]     read-only: the plan and every remaining blocker
#   dev/seed/standing.sh apply    [--profile default …]     writes — needs BOTH explicit opt-ins (below)
#   dev/seed/standing.sh status                             what the databases hold of the seed (read-only)
#
# It only MAPS the settings dev/dev.env already holds (the launchers' variables) onto the seeder's; it creates no
# role, key, marker or database and never sets an opt-in for you:
#     PE_WEESPAS_DATABASE_URL            → the Weespas runtime role          (weespas_app)
#     PE_COMMERCE_DATABASE_URL           → the Commerce runtime role         (commerce_app)
#     PE_COMMERCE_MIGRATION_DATABASE_URL → the development-data tables       (commerce_migrator → commerce_owner)
#     PE_COMMERCE_REFERENCES_DATABASE_URL (optional) → building references   (commerce_references)
#     PE_TWIN_API_DATABASE_URL           → twin reads                        (twin_api)
#     PE_TWIN_WORKER_DATABASE_URL        → development identities, references (twin_worker)
#     PE_TWIN_MIGRATION_DATABASE_URL     → the development policy row        (twin_migrator → twin_owner)
#     AUTHORITY_DB_ASSERTION_KEY_PATH / AUTHORITY_DB_ASSERTION_KID → the development session-authority key that is
#                                          REGISTERED in the Commerce database (dev/env/upgrade.sh registers its
#                                          public half); or set PE_DEMO_SEED_AUTHORITY_KEY / _KID yourself
#     PE_DEMO_SEED_PASSWORD_FILE         → the one development password of the synthetic accounts (chmod 600)
#     PE_DEMO_SEED_REDIS_URL             → a Redis that is NOT the standing one on 6379 (the order path's denylist)
#
# Preconditions the operator establishes ONCE (the dry run lists whatever is missing):
#   1. the three databases at this release:            dev/env/upgrade.sh
#   2. each database marked for development data:      dev/env/upgrade.sh --mark-development
#        (COMMENT ON DATABASE <db> IS 'pe-demo-seed:development' — a production database never carries it)
#   3. the genuine ADM1 counties in the twin:          TWIN_DATABASE_URL=<twin_worker> python -m PE.twin.ingest_m3 <bundle>
#   4. the two opt-ins of a WRITE, exported by you:    PE_DEMO_SEED_STANDING_DEVELOPMENT=1  PE_DEMO_SEED_ALLOW=1
# Production settings (COMMERCE_ENV / TWIN_ENV / APP_ENV = production) are refused before anything else.
set -euo pipefail
. "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/lib.sh"        # dev/lib.sh: PE_ROOT, REPO_ROOT, dev.env, the venvs

mode="${1:-}"; [ $# -gt 0 ] && shift
case "$mode" in dry-run|apply|status|prepare-locations) ;; *)
  sed -n '2,8p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2; exit 2 ;; esac

map() { # map SEEDER_VAR LAUNCHER_VAR — an explicit PE_DEMO_SEED_* setting always wins
  local to="$1" from="$2"
  if [ -z "${!to:-}" ] && [ -n "${!from:-}" ]; then export "$to=${!from}"; fi
}
map PE_DEMO_SEED_WEESPAS_DATABASE_URL            PE_WEESPAS_DATABASE_URL
map PE_DEMO_SEED_COMMERCE_DATABASE_URL           PE_COMMERCE_DATABASE_URL
map PE_DEMO_SEED_COMMERCE_MIGRATION_DATABASE_URL PE_COMMERCE_MIGRATION_DATABASE_URL
map PE_DEMO_SEED_COMMERCE_REFERENCES_DATABASE_URL PE_COMMERCE_REFERENCES_DATABASE_URL
map PE_DEMO_SEED_TWIN_DATABASE_URL               PE_TWIN_API_DATABASE_URL
map PE_DEMO_SEED_TWIN_WORKER_DATABASE_URL        PE_TWIN_WORKER_DATABASE_URL
map PE_DEMO_SEED_TWIN_MIGRATION_DATABASE_URL     PE_TWIN_MIGRATION_DATABASE_URL
map PE_DEMO_SEED_AUTHORITY_KEY                   AUTHORITY_DB_ASSERTION_KEY_PATH
map PE_DEMO_SEED_AUTHORITY_KID                   AUTHORITY_DB_ASSERTION_KID
export PE_DEMO_SEED_WEESPAS_PYTHON="${PE_DEMO_SEED_WEESPAS_PYTHON:-$WEESPAS_VENV/python}"
export PE_DEMO_SEED_COMMERCE_PYTHON="${PE_DEMO_SEED_COMMERCE_PYTHON:-$COMMERCE_VENV/python}"
export PE_DEMO_SEED_TWIN_PYTHON="${PE_DEMO_SEED_TWIN_PYTHON:-$TWIN_VENV/python}"
export PE_DEMO_SEED_LOCATION_SOURCE="${PE_DEMO_SEED_LOCATION_SOURCE:-m6-tiles}"
export PE_DEMO_SEED_M6_TILESET="${PE_DEMO_SEED_M6_TILESET:-$HOME/.local/share/pe-m6-tiles/m4run-315a9a014dfc261d-lod1-v4-ellipsoidal-s804e651c}"
export COMMERCE_ENV="${COMMERCE_ENV:-development}" TWIN_ENV="${TWIN_ENV:-development}"
# the services' own settings in dev.env (DATABASE_URL, REDIS_URL, …) must not reach the seeder's children
unset DATABASE_URL REDIS_URL TWIN_DATABASE_URL TWIN_MIGRATION_DATABASE_URL COMMERCE_MIGRATION_DATABASE_URL 2>/dev/null || true

pe_require_tool "$COMMERCE_VENV" python commerce COMMERCE_VENV
root="$REPO_ROOT"; alias=""
if [ "$(basename "$PE_ROOT")" != "PE" ]; then
  alias="$(mktemp -d)"; ln -s "$PE_ROOT" "$alias/PE"; root="$alias"; trap 'rm -rf "$alias"' EXIT
fi
cd "$root"
run() { PYTHONPATH="$root" PYTHONDONTWRITEBYTECODE=1 "$@"; }
case "$mode" in
  dry-run)
    # read-only twice over: the seeder's own READ ONLY transactions, and the session default for every connection
    PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=60000" \
      run "$COMMERCE_VENV/python" -m PE.dev.seed --dry-run "$@" ;;
  status)
    PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=60000" \
      run "$COMMERCE_VENV/python" -m PE.dev.seed --status "$@" ;;
  prepare-locations)
    pe_require_tool "$TWIN_VENV" python twin TWIN_VENV
    run "$TWIN_VENV/python" -m PE.dev.seed --prepare-locations "$@" ;;
  apply)
    if [ "${PE_DEMO_SEED_STANDING_DEVELOPMENT:-}" != "1" ] || [ "${PE_DEMO_SEED_ALLOW:-}" != "1" ]; then
      echo "✗ refused: a write to the standing development environment needs BOTH opt-ins, exported by the operator:" >&2
      echo "    export PE_DEMO_SEED_STANDING_DEVELOPMENT=1 PE_DEMO_SEED_ALLOW=1" >&2
      echo "  (and each database marked: dev/env/upgrade.sh --mark-development). Run 'dev/seed/standing.sh dry-run' first." >&2
      exit 3
    fi
    run "$COMMERCE_VENV/python" -m PE.dev.seed --apply "$@" ;;
esac
