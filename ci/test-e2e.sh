#!/usr/bin/env bash
# The Playwright browser suites (weespas-frontend/e2e/) against a throwaway full stack, as CI runs them.
#
#   ci/test-e2e.sh pr        desktop project — every spec: sign-up / sign-in / account security,
#                            multi-device sign-out, commerce + InSAR from a signed-in browser,
#                            map-popup XSS, image privacy + CSP
#   ci/test-e2e.sh release   both projects (desktop + mobile)
#
# The stack (weespas-frontend/e2e/run-auth-e2e.sh): Redis, PostgreSQL (+ PostGIS for commerce) made
# with initdb — REQUIRED, never the SQLite fallback — Weespas (2 workers), commerce, the InSAR read
# API on a no-data fixture copy of the synthetic demo DB, both SPAs as production builds. Codes go
# to the test-only SMS outbox; no payment provider, no public host is contacted. Every port is a
# free one, so two runs on one machine cannot collide. Extra arguments go to Playwright.
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

tier="${1:?usage: ci/test-e2e.sh <pr|release> [playwright args…]}"; shift
pe_forbid_live_providers
pe_dev_keys
pe_pg_setup
for svc in weespas commerce insar; do pe_step "lock-$svc" pe_setup_venv "$svc"; done
[ ${#_PE_FAILED[@]} -eq 0 ] || pe_finish

npm_ci() { ( cd "$1" && npm ci --no-audit --no-fund ); }
if [ "${PE_SKIP_NPM_CI:-0}" != "1" ]; then
  pe_step e2e-npm-ci bash -c "$(declare -f npm_ci); npm_ci '$PE_REPO_ROOT/ci/e2e-tools' && npm_ci '$PE_REPO_ROOT/weespas-frontend' && npm_ci '$PE_REPO_ROOT/InSAR-Final-main/frontend'"
fi
export NODE_PATH="$PE_REPO_ROOT/ci/e2e-tools/node_modules"
# The browser build matching the locked @playwright/test (cached by version; CI adds --with-deps).
pe_step e2e-browser "$NODE_PATH/.bin/playwright" install ${PE_PLAYWRIGHT_WITH_DEPS:+--with-deps} chromium

insar_dir="$(pe_service_dir insar)"
# The InSAR read app serves the ACTIVE dataset generation (data/active.json) and refuses to start without one. Seed and
# PUBLISH a synthetic generation when there is none (the same rule as ci/test-backend.sh insar) — an existing active
# generation, or a legacy data/demo.duckdb, is used as it is and never clobbered. (Seeding without --publish, as this
# script did, leaves an unpublished candidate: the stack then cannot start. Found 2026-12-01, the first run of this
# suite since the generation model, which the missing dev key pair had hidden.)
if { [ ! -f "$insar_dir/data/active.json" ] && [ ! -f "$insar_dir/data/demo.duckdb" ]; } || [ "${PE_INSAR_RESEED:-0}" = "1" ]; then
  pe_step insar-seed bash -c 'cd "$0" && exec "$1" -m scripts.seed_synthetic --publish' "$insar_dir" "$(pe_venv insar)/bin/python"
fi
[ ${#_PE_FAILED[@]} -eq 0 ] || pe_finish

port_vars=(E2E_API_PORT E2E_WEB_PORT E2E_REDIS_PORT E2E_PG_PORT E2E_MEDIA_PORT E2E_UNTRUSTED_PORT
           E2E_COMMERCE_PORT E2E_INSAR_API_PORT E2E_INSAR_WEB_PORT)
mapfile -t ports < <(pe_free_ports "${#port_vars[@]}")      # distinct, allocated together
for i in "${!port_vars[@]}"; do export "${port_vars[$i]}=${ports[$i]}"; done
WEESPAS_PYTHON="$(pe_venv weespas)/bin/python"; COMMERCE_PYTHON="$(pe_venv commerce)/bin/python"
INSAR_PYTHON="$(pe_venv insar)/bin/python"
export WEESPAS_PYTHON COMMERCE_PYTHON INSAR_PYTHON
export E2E_DOWNSTREAM=1 E2E_REQUIRE_POSTGRES=1 E2E_OUTPUT_DIR="$PE_REPORTS/playwright"
# axe-core is in the locked tooling, so the accessibility scan runs (its skip is refused anyway).
case "$tier" in
  pr) projects=(--project=desktop) ;;
  release) projects=() ;;
  *) pe_die "unknown tier '$tier' (pr|release)" ;;
esac

pe_step "e2e-$tier" "$PE_REPO_ROOT/weespas-frontend/e2e/run-auth-e2e.sh" "${projects[@]}" "$@"
gate() {
  [ -f "$E2E_OUTPUT_DIR/results.json" ] || { echo "no Playwright report at $E2E_OUTPUT_DIR/results.json"; return 1; }
  cp "$E2E_OUTPUT_DIR/results.json" "$PE_REPORTS/e2e-$tier.playwright.json"
  python3 "$PE_REPO_ROOT/ci/scripts/playwright_gate.py" "$E2E_OUTPUT_DIR/results.json" "$PE_REPO_ROOT/ci/skip-allowlist.txt"
}
pe_step "e2e-$tier-gate" gate
pe_floor "e2e-$tier" "$PE_REPORTS/e2e-$tier.playwright.json" "$@"
PE_JOB_TITLE="browser e2e ($tier)" pe_finish
