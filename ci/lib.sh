# shellcheck shell=bash
# Shared library for ci/*.sh — sourced, never executed. The same code runs on a developer's
# machine and in GitHub Actions; nothing here assumes either.
#
# What it provides:
#   * a short private TMPDIR per run (PostgreSQL's unix-socket path limit is ~107 bytes, and a long
#     TMPDIR silently breaks every throwaway cluster), removed on exit with everything started;
#   * the `PE` import root (the services import `PE.<service>`; the checkout may have any name);
#   * throwaway PostgreSQL (+ PostGIS check) and Redis on free localhost ports;
#   * reproducible per-service virtualenvs from ci/constraints/*.txt, lock-checked after install;
#   * a guard that refuses to run with real payment / SMS credentials in the environment;
#   * `pe_step`: run one check, keep its log, record status + duration, keep going, fail at the end.
set -euo pipefail

PE_REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PE_REPO_ROOT
export PE_WORK="${PE_WORK:-$PE_REPO_ROOT/.ci-work}"          # gitignored
# Each service's Python is recorded in ONE place: pe_python_version, below. (There is no PE_PYTHON_VERSION any more:
# until 2026-12-02 it selected 3.10 for InSAR, mobility and the tools.)
# One reports directory per invocation (script + its arguments), emptied at the start, so a run's
# step table and JUnit files are its own. CI uploads it as the job's artifact.
PE_JOB="${PE_JOB:-$(basename "$0" .sh)${*:+-$(echo "$*" | tr -c 'A-Za-z0-9_\n-' '-')}}"
export PE_REPORTS="${PE_REPORTS:-${PE_REPORTS_ROOT:-$PE_WORK/reports}/$PE_JOB}"
rm -rf "$PE_REPORTS"
mkdir -p "$PE_WORK" "$PE_REPORTS"

PE_IN_GHA="${GITHUB_ACTIONS:-false}"
_PE_CLEANUP=()
_PE_FAILED=()
_PE_NOT_RUN=()

pe_log()   { printf '\033[1;34m[ci]\033[0m %s\n' "$*" >&2; }
pe_error() { if [ "$PE_IN_GHA" = "true" ]; then echo "::error::$*" >&2; else printf '\033[1;31m[ci] ERROR\033[0m %s\n' "$*" >&2; fi; }
pe_die()   { pe_error "$*"; exit 1; }
pe_group() { [ "$PE_IN_GHA" = "true" ] && echo "::group::$*" >&2 || pe_log "── $*"; }
pe_endgroup() { [ "$PE_IN_GHA" = "true" ] && echo "::endgroup::" >&2 || true; }

pe_on_exit() { _PE_CLEANUP+=("$*"); }
_pe_cleanup() {
  local i
  for (( i=${#_PE_CLEANUP[@]}-1; i>=0; i-- )); do eval "${_PE_CLEANUP[$i]}" >/dev/null 2>&1 || true; done
}
trap _pe_cleanup EXIT

# ---- short private temp dir ---------------------------------------------------------------------
PE_TMP="$(mktemp -d /tmp/pe.XXXXXX)"
export PE_TMP TMPDIR="$PE_TMP"
pe_on_exit "rm -rf '$PE_TMP'"

# ---- import root: `import PE.weespas…` must resolve to THIS checkout ----------------------------
mkdir -p "$PE_TMP/root"
ln -s "$PE_REPO_ROOT" "$PE_TMP/root/PE"
export PYTHONPATH="$PE_TMP/root:$PE_REPO_ROOT/ci${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONDONTWRITEBYTECODE=1

# pe_free_ports N → N DISTINCT free localhost ports, one per line. All N sockets are held open
# together while the kernel picks them: allocating one at a time (bind 0, close, repeat) can hand
# out the same port twice — measured: the browser stack's API and Redis once got the same port.
pe_free_ports() {
  python3 -c '
import socket, sys
held = [socket.socket() for _ in range(int(sys.argv[1]))]
for s in held: s.bind(("127.0.0.1", 0))
print("\n".join(str(s.getsockname()[1]) for s in held))' "$1"
}
pe_free_port() { pe_free_ports 1; }

# ---- no real payment or SMS provider, ever ------------------------------------------------------
pe_forbid_live_providers() {
  local v bad=()
  for v in MPESA_CONSUMER_KEY MPESA_CONSUMER_SECRET MPESA_PASSKEY MPESA_SHORTCODE AT_API_KEY; do
    [ -n "${!v:-}" ] && bad+=("$v")
  done
  [ "${MPESA_ENV:-sandbox}" = "sandbox" ] || bad+=("MPESA_ENV=${MPESA_ENV}")
  [ "${PAYMENT_RAIL:-stub}" = "stub" ] || bad+=("PAYMENT_RAIL=${PAYMENT_RAIL}")
  # weespas, commerce and mobility settings also read `.env` from the working directory: a
  # developer's real one would put live credentials (M-Pesa, SMS) under the tests. CI checkouts
  # never have one; a local run must not either (ci/verify.sh uses a clean clone).
  for v in weespas commerce mobility; do
    [ -f "$PE_REPO_ROOT/$v/.env" ] && bad+=("$v/.env exists")
  done
  [ ${#bad[@]} -eq 0 ] || pe_die "refusing to run with live provider settings: ${bad[*]}"
  # Billing stays disabled (no credentials), and even a stray call cannot reach Safaricom:
  # the Daraja host is the discard port on loopback.
  export MPESA_ENV=sandbox MPESA_BASE_URL="http://127.0.0.1:9" MPESA_CALLBACK_URL=""
  export PAYMENT_RAIL=stub
  unset AT_API_KEY || true
}

# ---- dev RS256 keypair (gitignored; CI has none) ------------------------------------------------
# An existing pair in dev/keys is used as it is — never read, replaced or rotated here.
# When there is none, a THROWAWAY pair is generated only where that is safe to do unasked: on a CI runner (CI is set:
# an ephemeral checkout), or when the caller asks for it (PE_ALLOW_DEV_KEYGEN=1). On a developer's machine nothing is
# generated silently: the launchers (dev/*.sh) use dev/keys as the signing pair of the local stack, and a key that a
# test run invented must not become that pair by accident. Suites that need the pair (mobility, the browser stacks)
# then fail and say why; suites that do not (twin, most of weespas) run as usual.
pe_dev_keys() {
  local d="$PE_REPO_ROOT/dev/keys"
  if [ -f "$d/insar_jwt_private.pem" ] && [ -f "$d/insar_jwt_public.pem" ]; then return 0; fi
  if [ -f "$d/insar_jwt_private.pem" ] || [ -f "$d/insar_jwt_public.pem" ]; then
    pe_die "dev/keys has half a keypair; refusing to overwrite it"
  fi
  if [ -z "${CI:-}" ] && [ "${PE_ALLOW_DEV_KEYGEN:-0}" != "1" ]; then
    pe_log "dev/keys holds no RS256 key pair and none is generated on a developer machine (set PE_ALLOW_DEV_KEYGEN=1 for a throwaway pair, or create one as dev/keys/.gitignore says); suites that need it will fail"
    return 0
  fi
  pe_log "generating a throwaway dev RS256 keypair in dev/keys (gitignored)"
  openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$d/insar_jwt_private.pem" 2>/dev/null
  openssl rsa -in "$d/insar_jwt_private.pem" -pubout -out "$d/insar_jwt_public.pem" 2>/dev/null
  chmod 600 "$d/insar_jwt_private.pem"
}

# ---- PostgreSQL ---------------------------------------------------------------------------------
# PE_PG_MAJOR selects the server (CI: 14, installed by ci/install-system-deps.sh). Without it, the
# newest local server that HAS PostGIS. Its bin dir goes first on PATH, so the test conftests and
# the Playwright runner (which look for pg_ctl on PATH first) use the same one.
pe_pg_setup() {
  local major="${PE_PG_MAJOR:-}" d
  if [ -z "$major" ]; then
    for d in $(ls -d /usr/lib/postgresql/*/bin 2>/dev/null | sort -V -r); do
      local m; m="$(basename "$(dirname "$d")")"
      if [ -f "/usr/share/postgresql/$m/extension/postgis.control" ]; then major="$m"; break; fi
    done
  fi
  [ -n "$major" ] || pe_die "no PostgreSQL server with PostGIS found (set PE_PG_MAJOR; CI: ci/install-system-deps.sh)"
  export PE_PG_BIN="/usr/lib/postgresql/$major/bin"
  [ -x "$PE_PG_BIN/initdb" ] && [ -x "$PE_PG_BIN/pg_ctl" ] || pe_die "PostgreSQL $major server binaries missing at $PE_PG_BIN"
  [ -f "/usr/share/postgresql/$major/extension/postgis.control" ] || pe_die "PostGIS is not installed for PostgreSQL $major"
  export PATH="$PE_PG_BIN:$PATH" PE_PG_MAJOR="$major"
}

# pe_start_pg NAME → starts a throwaway cluster; sets PE_PG_PORT_<NAME>; superuser `pe`, trust auth.
pe_start_pg() {
  local name="$1" port dir
  [ -n "${PE_PG_BIN:-}" ] || pe_pg_setup
  port="$(pe_free_port)"; dir="$PE_TMP/pg-$name"
  mkdir -p "$dir"
  "$PE_PG_BIN/initdb" -D "$dir/data" -U pe --auth=trust -E UTF8 --locale=C >"$dir/initdb.log" 2>&1 \
    || { cat "$dir/initdb.log" >&2; pe_die "initdb failed"; }
  "$PE_PG_BIN/pg_ctl" -D "$dir/data" -w -l "$PE_REPORTS/postgres-$name.log" \
    -o "-p $port -c listen_addresses=127.0.0.1 -k $dir -c fsync=off -c max_connections=200" start >/dev/null \
    || { tail -n 30 "$PE_REPORTS/postgres-$name.log" >&2; pe_die "PostgreSQL ($name) did not start"; }
  pe_on_exit "'$PE_PG_BIN/pg_ctl' -D '$dir/data' -m immediate stop"
  printf -v "PE_PG_PORT_${name}" '%s' "$port"; export "PE_PG_PORT_${name}"
  pe_log "PostgreSQL $PE_PG_MAJOR ($name) on 127.0.0.1:$port"
}

# pe_pg_createdb NAME DB [postgis] → prints a SQLAlchemy URL to the new database.
pe_pg_createdb() {
  local var="PE_PG_PORT_$1"; local port="${!var}" db="$2"
  "$PE_PG_BIN/createdb" -h 127.0.0.1 -p "$port" -U pe "$db"
  if [ "${3:-}" = "postgis" ]; then
    "$PE_PG_BIN/psql" -h 127.0.0.1 -p "$port" -U pe -d "$db" -qtAc "CREATE EXTENSION postgis" >/dev/null \
      || pe_die "CREATE EXTENSION postgis failed on $db"
    pe_log "  $db: PostGIS $("$PE_PG_BIN/psql" -h 127.0.0.1 -p "$port" -U pe -d "$db" -qtAc 'SELECT postgis_lib_version()')"
  fi
  echo "postgresql+psycopg2://pe@127.0.0.1:$port/$db"
}

# ---- Redis --------------------------------------------------------------------------------------
# pe_start_redis NAME → sets PE_REDIS_PORT_<NAME>.
pe_start_redis() {
  local name="$1" port dir i
  command -v redis-server >/dev/null || pe_die "redis-server not installed (CI: ci/install-system-deps.sh)"
  port="$(pe_free_port)"; dir="$PE_TMP/redis-$name"; mkdir -p "$dir"
  redis-server --port "$port" --bind 127.0.0.1 --save "" --appendonly no --dir "$dir" \
    --logfile "$PE_REPORTS/redis-$name.log" --daemonize no &
  local pid=$!
  pe_on_exit "kill $pid"
  for i in $(seq 1 100); do
    redis-cli -h 127.0.0.1 -p "$port" ping >/dev/null 2>&1 && break
    sleep 0.1
  done
  redis-cli -h 127.0.0.1 -p "$port" ping >/dev/null 2>&1 || pe_die "redis-server ($name) did not start"
  printf -v "PE_REDIS_PORT_${name}" '%s' "$port"; export "PE_REDIS_PORT_${name}"
  pe_log "Redis $(redis-server --version | grep -o 'v=[0-9.]*') ($name) on 127.0.0.1:$port"
}

# ---- Python environments ------------------------------------------------------------------------
pe_service_dir() {
  case "$1" in
    weespas) echo "$PE_REPO_ROOT/weespas" ;;
    commerce) echo "$PE_REPO_ROOT/commerce" ;;
    insar) echo "$PE_REPO_ROOT/InSAR-Final-main/backend" ;;
    mobility) echo "$PE_REPO_ROOT/mobility" ;;
    twin) echo "$PE_REPO_ROOT/twin" ;;
    tools) echo "$PE_REPO_ROOT/ci" ;;
    *) pe_die "unknown service '$1'" ;;
  esac
}
pe_requirements() { [ "$1" = tools ] && echo "$PE_REPO_ROOT/ci/requirements-tools.txt" || echo "$(pe_service_dir "$1")/requirements.txt"; }
pe_constraints()  { echo "$PE_REPO_ROOT/ci/constraints/$1.txt"; }

# pe_python_version SVC → the Python (major.minor) that service's lock (ci/constraints/SVC.txt) was generated and
# proven on. Every service has its OWN entry: they are independent applications and none moves because another did.
#   weespas, commerce, twin   the services of the shared integration environment run on ONE Python, pinned to the
#                             patch release in ci/python-version (3.12.16).
#   insar                     3.12 — every package of its lock as it stood on 3.10 (numpy 2.2.6, scipy 1.15.3,
#                             pandas 2.3.3, pyarrow 25.0.1, duckdb 1.5.6, shapely 2.1.2, statsmodels 0.15.0 …) publishes
#                             a wheel for 3.12, so the interpreter moved and no package did. numpy 2.2.6 and
#                             scipy 1.15.3 publish none for 3.14: going there means changing the numerical stack too.
#   mobility                  3.12 — moved together with its web / token stack (mobility/requirements.txt).
#   tools                     3.12 — bandit + ruff (ci/requirements-tools.txt), same versions as on 3.10.
# CPython 3.12 receives security fixes until 2028-10. 3.10, which InSAR, mobility and the tools ran on until
# 2026-12-02, reached end of life on 2026-10-01 (https://devguide.python.org/versions/).
# The first line of each lock states its version; pe_setup_venv refuses a lock that disagrees with this table.
PE_INTEGRATION_SERVICES="weespas commerce twin"
PE_INTEGRATION_PYTHON="$(tr -d '[:space:]' < "$PE_REPO_ROOT/ci/python-version")"     # exact, e.g. 3.12.16
pe_is_integration_service() { case " $PE_INTEGRATION_SERVICES " in *" $1 "*) return 0 ;; *) return 1 ;; esac; }
pe_python_version() {
  if pe_is_integration_service "${1:-}"; then echo "${PE_INTEGRATION_PYTHON%.*}"; return; fi
  case "${1:-}" in
    insar)    echo "3.12" ;;
    mobility) echo "3.12" ;;
    tools)    echo "3.12" ;;
    *) pe_die "no Python is recorded for '${1:-}' (ci/lib.sh pe_python_version)" ;;
  esac
}

# pe_base_python [SVC] → an interpreter of exactly that service's version. Looked for, in order: $PE_PYTHON (when it
# is that version), pythonX.Y on PATH (hosted CI: actions/setup-python installs it), python3, and a
# project-local interpreter under $PE_WORK/python/ (a developer machine without that version — see ci/README.md;
# nothing is installed system-wide). For an integration service the PATCH release must match ci/python-version too:
# "3.12" on two machines is not one environment.
pe_base_python() {
  local want py full exact=""; want="$(pe_python_version "${1:-}")"
  pe_is_integration_service "${1:-}" && exact="$PE_INTEGRATION_PYTHON"
  for py in "${PE_PYTHON:-}" "python$want" python3 "$PE_WORK"/python/cpython-"$want"*/bin/python"$want"; do
    [ -n "$py" ] && command -v "$py" >/dev/null 2>&1 || continue
    full="$("$py" -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])')"
    [ "${full%.*}" = "$want" ] || continue
    if [ -z "$exact" ] || [ "$full" = "$exact" ]; then echo "$py"; return; fi
  done
  pe_die "Python ${exact:-$want} not found (the lock of ${1:-this job} is for ${exact:-$want}; see ci/README.md)"
}

# pe_venv SVC → path of that service's CI virtualenv (created + lock-checked by pe_setup_venv).
pe_venv() { echo "$PE_WORK/venvs/$1"; }

pe_setup_venv() {
  local svc="$1" venv req con stamp want
  venv="$(pe_venv "$svc")"; req="$(pe_requirements "$svc")"; con="$(pe_constraints "$svc")"
  [ -f "$con" ] || pe_die "no lock for $svc at $con (generate with ci/lock-python.sh $svc)"
  local pyver; pyver="$(pe_python_version "$svc")"
  # a lock is for ONE Python: installing it on another would be an environment nobody proved
  head -1 "$con" | grep -q -- "— Python $pyver\. " \
    || pe_die "ci/constraints/$svc.txt is not a lock for Python $pyver (its first line says: $(head -1 "$con" | cut -c1-90))"
  want="$(cat "$req" "$con" | sha256sum | cut -c1-16)-$pyver"
  stamp="$venv/.pe-lock"
  if [ ! -f "$stamp" ] || [ "$(cat "$stamp")" != "$want" ]; then
    pe_log "creating $svc virtualenv from $(basename "$req") + ci/constraints/$svc.txt"
    rm -rf "$venv"
    "$(pe_base_python "$svc")" -m venv "$venv"
    # A failed install is never stamped: pe_step runs its command with errexit off, so the failure is handled
    # here. (Until 2026-12-02 a network timeout left an EMPTY environment that was stamped and passed the lock
    # check — the next step then died on a missing program.)
    if ! "$venv/bin/python" -m pip install --quiet --disable-pip-version-check --no-input -r "$req" -c "$con"; then
      rm -rf "$venv"
      pe_die "pip install failed for $svc (network?): no virtualenv was kept — run again"
    fi
    echo "$want" > "$stamp"
  fi
  # The lock must describe EXACTLY what is installed: nothing unpinned, nothing drifted, nothing required missing.
  if ! "$venv/bin/python" "$PE_REPO_ROOT/ci/scripts/check_python_lock.py" "$venv" "$con" "$req"; then
    rm -f "$stamp"                       # the next run rebuilds it instead of trusting it
    pe_die "the $svc virtualenv does not match its lock"
  fi
  if pe_is_integration_service "$svc"; then
    # One environment: the exact interpreter of ci/python-version (a virtualenv made before a patch update is
    # rebuilt), and every package shared with the other integration services at the same version in every lock.
    local got; got="$("$venv/bin/python" -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])')"
    if [ "$got" != "$PE_INTEGRATION_PYTHON" ]; then
      pe_log "$svc virtualenv runs Python $got, not $PE_INTEGRATION_PYTHON: rebuilding it"
      rm -rf "$venv"; pe_setup_venv "$svc"; return
    fi
    # shellcheck disable=SC2086
    python3 "$PE_REPO_ROOT/ci/scripts/check_shared_pins.py" "$PE_INTEGRATION_PYTHON" $PE_INTEGRATION_SERVICES
  fi
}

# ---- steps --------------------------------------------------------------------------------------
# pe_step NAME CMD… : run CMD with its output kept in $PE_REPORTS/NAME.log (and shown), record
# status + duration in steps.tsv, and carry on; pe_finish fails the job if any step failed.
pe_step() {
  local name="$1"; shift
  local log="$PE_REPORTS/$name.log" start rc
  pe_group "$name"
  start=$(date +%s)
  set +e
  ( "$@" ) 2>&1 | tee "$log"
  rc=${PIPESTATUS[0]}
  set -e
  local secs=$(( $(date +%s) - start ))
  printf '%s\t%s\t%s\n' "$name" "$([ "$rc" -eq 0 ] && echo pass || echo "FAIL($rc)")" "$secs" >> "$PE_REPORTS/steps.tsv"
  pe_endgroup
  if [ "$rc" -ne 0 ]; then _PE_FAILED+=("$name"); pe_error "$name failed (exit $rc) after ${secs}s — log: $log"
  else pe_log "$name passed in ${secs}s"; fi
  return 0
}

# pe_not_run NAME REASON… : a check that this run did NOT perform (its tool is absent and the check is optional on
# this machine). It is recorded as its own row — `NOT RUN`, never `pass` — with its reason in $PE_REPORTS/NAME.log, so
# that neither the step table nor summary.json can be read as "NAME passed". It does not fail the job: whether a
# check may be absent is decided by the caller, before calling this.
pe_not_run() {
  local name="$1"; shift
  printf 'NOT RUN: %s\n' "$*" > "$PE_REPORTS/$name.log"
  printf '%s\t%s\t%s\n' "$name" "NOT RUN" 0 >> "$PE_REPORTS/steps.tsv"
  _PE_NOT_RUN+=("$name")
  if [ "$PE_IN_GHA" = "true" ]; then echo "::warning::$name NOT RUN: $*" >&2
  else printf '\033[1;33m[ci] NOT RUN\033[0m %s: %s\n' "$name" "$*" >&2; fi
}

pe_finish() {
  python3 "$PE_REPO_ROOT/ci/scripts/report.py" "$PE_REPORTS" || true
  if [ ${#_PE_FAILED[@]} -gt 0 ]; then pe_die "failed: ${_PE_FAILED[*]}"; fi
  if [ ${#_PE_NOT_RUN[@]} -gt 0 ]; then pe_log "every step that ran passed — NOT RUN (no result, not a pass): ${_PE_NOT_RUN[*]}"
  else pe_log "all steps passed"; fi
}

# pe_floor SUITE REPORT [user-args…] — the suite executed at least its recorded number of tests
# (ci/baselines/test-floors.json). Only for a full run: extra arguments (a local -k / file filter)
# make the count meaningless, so they skip the floor, saying so.
pe_floor() {
  local suite="$1" report="$2"; shift 2
  if [ $# -gt 0 ]; then pe_log "test floor for $suite not checked (filtered run: $*)"; return 0; fi
  pe_step "$suite-floor" python3 "$PE_REPO_ROOT/ci/scripts/test_floor.py" "$suite" "$report"
}

# pe_pytest NAME SVC DIR [pytest args…] — one backend suite, guarded (no skips, this checkout's
# code), with a JUnit report and the slowest tests listed.
pe_pytest() {
  local name="$1" svc="$2" dir="$3"; shift 3
  pe_step "$name" env PE_CI_GUARD=1 bash -c 'cd "$0" && exec "$@"' "$dir" \
    "$(pe_venv "$svc")/bin/python" -m pytest -p pytest_pe_guard -p no:cacheprovider \
      -rfEs --durations=15 --junitxml="$PE_REPORTS/$name.junit.xml" -o junit_family=xunit2 "$@"
}
