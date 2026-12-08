#!/usr/bin/env bash
# One backend test suite, exactly as CI runs it (locally too — see ci/README.md).
#
#   ci/test-backend.sh <suite>
#
#   weespas            weespas/tests minus tests/postgres: auth + device sessions (real Redis, the
#                      production Lua scripts), RBAC, billing state machine, internal introspection,
#                      the route-authorization table, event bus (real Redis Pub/Sub), …
#   weespas-postgres   weespas/tests/postgres: the session authority on real PostgreSQL + Redis
#                      (races, standby, outage, pool bounds), the M2 → M3 upgrade from git history,
#                      the fresh install and its parity with an upgraded database
#   commerce           commerce/tests incl. the PostGIS suites (proximity, schema install/upgrade)
#   insar              InSAR backend tests on a freshly seeded synthetic demo.duckdb, incl. the production mosaic path
#                      on real GDAL GeoTIFFs (system python3-gdal: INSAR_GDAL_PYTHON)
#   mobility           mobility/tests against a real Redis (GEO + Pub/Sub dispatch spine)
#   twin               twin/tests: the digital-twin spatial core on real PostgreSQL + PostGIS —
#                      provisioning, privileges, migrations, PostGIS capability, CRS accuracy, the
#                      InSAR publication boundary (generations built by the InSAR seeder), backup + drill,
#                      M3 ingestion (synthetic validator bundle); plus the dev/m3qa validator's offline tests,
#                      the M3 input downloader's network-policy tests (dev/scripts/tests/test_download_m3_inputs.py),
#                      the rainfall providers' tests (dev/rainfall/tests: TAMSAT 3.1, NASA GPM IMERG V07B),
#                      the M8 flood screening tests (dev/flood/tests: terrain indices, scenario contract, CSI harness),
#                      the M9 landslide screening tests (dev/landslide/tests: terrain factors, the run, AUC harness)
#                      and the M4 building inventory (twin/inventory: DuckDB + spatial/h3 extensions, artificial fixtures);
#                      M5.1 identity (twin/identity): evidence import (repeat, resume, replay, refusal), source-record
#                      keys, controlled admission (idempotency, 25 concurrent attempts), lifecycle and lineage safeguards
#
# Every suite: its own throwaway services, no skips (ci/pytest_pe_guard.py), a JUnit report and logs
# in $PE_REPORTS. Exit status is the suite's.
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

suite="${1:?usage: ci/test-backend.sh <weespas|weespas-postgres|commerce|insar|mobility|twin> [pytest args…]}"
shift
pe_forbid_live_providers
pe_dev_keys

case "$suite" in
  weespas|weespas-postgres) svc=weespas ;;
  *) svc="$suite" ;;
esac
pe_step "lock-$svc" pe_setup_venv "$svc"
[ ${#_PE_FAILED[@]} -eq 0 ] || pe_finish

dir="$(pe_service_dir "$svc")"
case "$suite" in
  weespas)
    # Auth tests start their own private redis-server (conftest.py); the event bus uses REDIS_URL.
    pe_start_redis bus
    export REDIS_URL="redis://127.0.0.1:$PE_REDIS_PORT_bus/0"
    export WEESPAS_REQUIRE_AUTH_TESTS=1
    pe_pytest "$suite" weespas "$dir" tests --ignore=tests/postgres "$@"
    pe_floor "$suite" "$PE_REPORTS/$suite.junit.xml" "$@"
    ;;
  weespas-postgres)
    pe_pg_setup                                 # conftest starts its own clusters with these binaries
    export WEESPAS_REQUIRE_PG_TESTS=1 WEESPAS_REQUIRE_AUTH_TESTS=1
    export WEESPAS_PG_KEEP_LOG="$PE_REPORTS/weespas-postgres-cluster.log"
    git -C "$PE_REPO_ROOT" cat-file -e 5653671^{commit} 2>/dev/null \
      || pe_die "git history incomplete: the migration tests need c6d44bd, fd5a483, 5653671 (fetch-depth: 0)"
    pe_pytest "$suite" weespas "$dir" tests/postgres "$@"
    pe_floor "$suite" "$PE_REPORTS/$suite.junit.xml" "$@"
    ;;
  commerce)
    # Money actions check the denylist in Redis and fail CLOSED (503) without it; the settlement,
    # order, receipt and review suites exercise exactly that, against a real Redis.
    pe_start_redis denylist
    export REDIS_URL="redis://127.0.0.1:$PE_REDIS_PORT_denylist/0"
    pe_start_pg commerce
    export COMMERCE_TEST_PG_URL
    COMMERCE_TEST_PG_URL="$(pe_pg_createdb commerce commerce_test postgis)"
    # Pass 1 — the suite as developers run it (SQLite), plus the PostGIS-only suites.
    pe_pytest "$suite" commerce "$dir" tests "$@"
    pe_floor "$suite" "$PE_REPORTS/$suite.junit.xml" "$@"
    # Pass 2 — the SAME suite on PostgreSQL + PostGIS (COMMERCE_TEST_DB=postgres, tests/conftest.py):
    # every db_session is a fresh database with the production schema. SQLite results are never
    # evidence for PostgreSQL. Not run here — each ran in pass 1 — are three tests whose subject is
    # SQLite itself or a SQLite-only harness:
    #   test_sqlite_tz_parity          tests the SQLite timestamptz shim in conftest.py
    #   test_shop_ranking (2 tests)    their fixture writes reviews for an order id that does not
    #                                  exist; SQLite does not enforce the foreign key, PostgreSQL does
    # (Until 2026-12-02 a fourth was deselected: test_concurrent_requests_…, whose 12 threads shared ONE
    # db_session. Its fixture now makes the requests take turns on that connection — Python 3.12's sqlite3
    # refuses concurrent use of a connection as psycopg2 always did — so it runs in both passes.)
    COMMERCE_TEST_DB=postgres pe_pytest "$suite-postgres" commerce "$dir" tests \
      --deselect tests/test_sqlite_tz_parity.py::test_datetime_reads_back_tz_aware_utc \
      --deselect tests/test_shop_ranking.py::TestComputeShopScores::test_sales_dominates_composite \
      --deselect tests/test_shop_ranking.py::TestComputeShopScores::test_composite_settles_ties_when_no_sales \
      "$@"
    pe_floor "$suite-postgres" "$PE_REPORTS/$suite-postgres.junit.xml" "$@"
    ;;
  insar)
    # The pipeline control API reads task state from Celery's result backend — Redis at REDIS_URL
    # (scripts/pipeline/celery_app.py; default localhost:6379/2, i.e. whatever a developer runs).
    # Provide a private one. (auth_app unsets REDIS_URL for the rate-limit suites' own scope.)
    pe_start_redis celery
    export REDIS_URL="redis://127.0.0.1:$PE_REDIS_PORT_celery/2"
    # The classification / uncertainty suites read the ACTIVE dataset generation (data/active.json).
    # CI seeds one from the deterministic synthetic seed and publishes it; a local run keeps an
    # existing active generation (or a legacy data/demo.duckdb) — never clobbers a developer's data.
    if { [ ! -f "$dir/data/active.json" ] && [ ! -f "$dir/data/demo.duckdb" ]; } || [ "${PE_INSAR_RESEED:-0}" = "1" ]; then
      pe_step insar-seed bash -c 'cd "$0" && exec "$1" -m scripts.seed_synthetic --publish' "$dir" "$(pe_venv insar)/bin/python"
    else
      pe_log "using the existing InSAR dataset under $dir/data (PE_INSAR_RESEED=1 seeds a new generation)"
    fi
    # The production mosaic path (scripts/mosaic_slices.py) is tested with REAL GDAL GeoTIFFs: the insar venv has no
    # GDAL bindings, so tests/test_mosaic_gdal.py runs this interpreter (the system python3-gdal that
    # ci/install-system-deps.sh installs, as the twin's dev/m3qa does). Required: without it the tests fail, never skip.
    export INSAR_GDAL_PYTHON="${INSAR_GDAL_PYTHON:-/usr/bin/python3}" INSAR_REQUIRE_GDAL_TESTS=1
    pe_pytest "$suite" insar "$dir" tests "$@"
    pe_floor "$suite" "$PE_REPORTS/$suite.junit.xml" "$@"
    ;;
  mobility)
    pe_start_redis dispatch
    export REDIS_URL="redis://127.0.0.1:$PE_REDIS_PORT_dispatch/15"
    pe_pytest "$suite" mobility "$dir" tests "$@"
    pe_floor "$suite" "$PE_REPORTS/$suite.junit.xml" "$@"
    ;;
  twin)
    # Throwaway clusters started by twin/tests/conftest.py with these binaries (never a developer's
    # database). The publication tests read dataset generations built by the InSAR system's OWN seeder
    # and join helpers, in the insar virtualenv (twin/tests/insar_fixture_builder.py).
    pe_pg_setup
    pe_step "lock-insar" pe_setup_venv insar
    [ ${#_PE_FAILED[@]} -eq 0 ] || pe_finish
    export TWIN_REQUIRE_PG_TESTS=1 TWIN_INSAR_PYTHON="$(pe_venv insar)/bin/python" TWIN_M3_PYTHON=/usr/bin/python3
    # dev/m3qa runs on the system Python's GDAL bindings (no virtualenv); stdlib unittest, synthetic fixtures only.
    # -X faulthandler: a native crash prints the Python stack of every thread before the process dies (SIGSEGV = 139).
    # The step crashed once with 139 and no trace (M5.2 WS1; not reproduced in later repetitions): the next occurrence
    # must name its test and frame. -v names each test as it starts. Outcome and coverage are unchanged.
    pe_step m3qa-unittest env PYTHONPATH="$PE_REPO_ROOT/dev" /usr/bin/python3 -X faulthandler -m unittest discover -v -s "$PE_REPO_ROOT/dev/m3qa/tests" -t "$PE_REPO_ROOT/dev"
    # The M3 input downloader's network-policy regression tests (dev/scripts/download_m3_inputs.py: HTTPS-only
    # allowlist, redirect and resolved-address checks, timeouts, size limits). Standard library only, a local server
    # on 127.0.0.1, no external DNS or network. -p: the sibling environmental-downloader suite needs GDAL and is not part of this step.
    pe_step m3-downloader-unittest /usr/bin/python3 -X faulthandler -m unittest discover -v -s "$PE_REPO_ROOT/dev/scripts/tests" -p test_download_m3_inputs.py
    # The rainfall providers (dev/rainfall: TAMSAT 3.1, NASA GPM IMERG V07B; ADR-0013): HTTPS policy, Earthdata Login
    # flow, resume and size limits against a local server; reading, orientation and cropping of provider-structured
    # SYNTHETIC files with the system GDAL; validation and bundles. No external network, DNS or credentials.
    pe_step rainfall-unittest env PYTHONPATH="$PE_REPO_ROOT/dev" /usr/bin/python3 -X faulthandler -m unittest discover -v -s "$PE_REPO_ROOT/dev/rainfall/tests" -t "$PE_REPO_ROOT/dev"
    # M8 flood-hazard regional screening (dev/flood): terrain indices, the run's determinism and scenario contract, upstream
    # catchment handling, and the CSI validation harness — on SYNTHETIC rasters with the system GDAL. No network, no real data.
    pe_step flood-unittest env PYTHONPATH="$PE_REPO_ROOT/dev" /usr/bin/python3 -X faulthandler -m unittest discover -v -s "$PE_REPO_ROOT/dev/flood/tests" -t "$PE_REPO_ROOT/dev"
    # M9 landslide terrain screening (dev/landslide): factor math on analytic surfaces, NoData and CRS refusals, the run's
    # determinism and its REGIONAL / PROVISIONAL / UNVALIDATED contract, the ROC AUC harness (fail closed) and the blocked
    # train / calibrate / validate split — on SYNTHETIC rasters and invented labels with the system GDAL. No network, no
    # real data; synthetic results are software tests, never accuracy.
    pe_step landslide-unittest env PYTHONPATH="$PE_REPO_ROOT/dev" /usr/bin/python3 -X faulthandler -m unittest discover -v -s "$PE_REPO_ROOT/dev/landslide/tests" -t "$PE_REPO_ROOT/dev"
    export TWIN_PG_KEEP_LOG="$PE_REPORTS/twin-cluster.log"
    pe_pytest "$suite" twin "$dir" tests "$@"
    pe_floor "$suite" "$PE_REPORTS/$suite.junit.xml" "$@"
    ;;
  *) pe_die "unknown suite '$suite'" ;;
esac
pe_finish
