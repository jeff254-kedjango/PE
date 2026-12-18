#!/usr/bin/env bash
# dev/audit/runner.sh — one guarded pytest process for the audit tool, on DISPOSABLE services only (ci/lib.sh).
#   runner.sh <profile> <log> <junit> [pytest args…]      (called by `pe-audit run`, already under the shared flock)
# Profiles: twin | commerce-sqlite | commerce-postgres | weespas | weespas-postgres | seed | plain
# No standing database is ever contacted: clusters and Redis are started by ci/lib.sh (or by the suite's own conftest
# with the binaries ci/lib.sh selects) in a private temp directory that is removed on exit.
# The line "# audit-runner: setup complete" in the log separates a set-up failure (NOT RUN) from a test result.
profile="${1:?profile}"; log="${2:?log}"; junit="${3:?junit}"; shift 3
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
export PE_JOB="audit-$profile-$$"
export PE_REPORTS="${PE_WORK:-$repo/.ci-work}/reports/audit/$$"
{
  echo "# audit-runner: profile=$profile started $(date -Is)"
  echo "# pytest args: $*"
} > "$log"
# shellcheck source=../../ci/lib.sh
source "$repo/ci/lib.sh" 2>>"$log"
pe_on_exit "rm -rf '$PE_REPORTS'"
exec 3>&2 2>>"$log"            # set-up messages (pe_log / pe_die) go to the log
pe_forbid_live_providers
plugins=(-p pytest_pe_guard)
keys_plugin() {
  if [ ! -f "$repo/dev/keys/insar_jwt_private.pem" ] || [ ! -f "$repo/dev/keys/insar_jwt_public.pem" ]; then
    export PYTHONPATH="$repo/dev/audit/plugins:$PYTHONPATH"
    plugins+=(-p pe_audit_throwaway_keys)
  fi
}
case "$profile" in
  twin)
    venv=twin; cwd="$repo/twin"
    pe_pg_setup
    export TWIN_REQUIRE_PG_TESTS=1 TWIN_INSAR_PYTHON="$(pe_venv insar)/bin/python" TWIN_M3_PYTHON=/usr/bin/python3
    db="disposable PostgreSQL $("$PE_PG_BIN/postgres" --version | awk '{print $3}') + PostGIS clusters started by twin/tests/conftest.py"
    ;;
  commerce-sqlite|commerce-postgres)
    venv=commerce; cwd="$repo/commerce"; keys_plugin
    pe_start_redis denylist
    export REDIS_URL="redis://127.0.0.1:$PE_REDIS_PORT_denylist/0"
    pe_start_pg commerce
    COMMERCE_TEST_PG_URL="$(pe_pg_createdb commerce commerce_test postgis)"; export COMMERCE_TEST_PG_URL
    if [ "$profile" = commerce-postgres ]; then
      export COMMERCE_TEST_DB=postgres
      db="disposable PostgreSQL $("$PE_PG_BIN/postgres" --version | awk '{print $3}') + PostGIS (ci/lib.sh pe_start_pg), tests as commerce_app; disposable Redis"
    else
      db="SQLite (+ disposable PostgreSQL/PostGIS for the PostGIS-only tests); disposable Redis"
    fi
    ;;
  weespas)
    venv=weespas; cwd="$repo/weespas"; keys_plugin
    pe_start_redis bus
    export REDIS_URL="redis://127.0.0.1:$PE_REDIS_PORT_bus/0" WEESPAS_REQUIRE_AUTH_TESTS=1
    db="SQLite file + disposable Redis"
    ;;
  weespas-postgres)
    venv=weespas; cwd="$repo/weespas"; keys_plugin
    pe_pg_setup
    export WEESPAS_REQUIRE_PG_TESTS=1 WEESPAS_REQUIRE_AUTH_TESTS=1
    db="disposable PostgreSQL $("$PE_PG_BIN/postgres" --version | awk '{print $3}') clusters started by weespas/tests/postgres/conftest.py"
    ;;
  seed)
    venv=commerce; cwd="$repo"; keys_plugin
    pe_start_pg seed
    pe_start_redis seed
    export PE_SEED_TEST_PG_PORT="$PE_PG_PORT_seed" PE_SEED_TEST_REDIS_URL="redis://127.0.0.1:$PE_REDIS_PORT_seed/0"
    db="disposable PostgreSQL $("$PE_PG_BIN/postgres" --version | awk '{print $3}') + PostGIS (ci/lib.sh pe_start_pg) + disposable Redis"
    ;;
  plain)
    venv="${PE_AUDIT_VENV:-twin}"; cwd="$repo"; db="none"
    ;;
  *) pe_die "unknown audit profile '$profile'" ;;
esac
py="$(pe_venv "$venv")/bin/python"
[ -x "$py" ] || pe_die "no $venv virtualenv at $py — create it once with: ci/test-backend.sh ${venv} --collect-only"
exec 2>&3 3>&-
set +e
{
  echo "# database: $db"
  echo "# database class: DISPOSABLE (never the standing 127.0.0.1:5433 cluster)"
  echo "# python: $("$py" --version 2>&1) ($py)"
  echo "# cwd: $cwd"
  echo "# command: PE_CI_GUARD=1 $py -m pytest ${plugins[*]} -p no:cacheprovider -rfEs -q --junitxml=$junit -o junit_family=xunit2 $*"
  echo "# audit-runner: setup complete"
} >> "$log"
( cd "$cwd" && PE_CI_GUARD=1 "$py" -m pytest "${plugins[@]}" -p no:cacheprovider -rfEs -q \
    --junitxml="$junit" -o junit_family=xunit2 "$@" ) >> "$log" 2>&1
rc=$?
echo "# audit-runner: exit=$rc finished $(date -Is)" >> "$log"
exit $rc
