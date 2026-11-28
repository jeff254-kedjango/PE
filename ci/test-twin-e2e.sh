#!/usr/bin/env bash
# The identity-review workbench in a real browser (twin/e2e/), against a throwaway full stack, as CI runs it.
#
#   ci/test-twin-e2e.sh [playwright args…]
#
# The stack (python -m PE.twin.e2e.stack): a PostgreSQL + PostGIS cluster made with initdb — never a live database —
# migrated as in production; a SYNTHETIC M4 run imported, registered and matched; the twin API (twin_api +
# twin_reviewer credentials, readiness gate on) and the adjudication worker (twin_worker); the twin web client
# (the InSAR frontend's dev server); and a TEST authority that stands in for Weespas. Every port is a free one.
# Nothing public is contacted. Extra arguments go to Playwright.
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

pe_forbid_live_providers
pe_pg_setup
pe_step lock-twin pe_setup_venv twin
[ ${#_PE_FAILED[@]} -eq 0 ] || pe_finish

npm_ci() { ( cd "$1" && npm ci --no-audit --no-fund ); }
if [ "${PE_SKIP_NPM_CI:-0}" != "1" ]; then
  pe_step twin-e2e-npm-ci bash -c "$(declare -f npm_ci); npm_ci '$PE_REPO_ROOT/ci/e2e-tools' && npm_ci '$PE_REPO_ROOT/InSAR-Final-main/frontend'"
fi
export NODE_PATH="$PE_REPO_ROOT/ci/e2e-tools/node_modules"
# The browser build matching the locked @playwright/test (cached by version; CI adds --with-deps).
pe_step twin-e2e-browser "$NODE_PATH/.bin/playwright" install ${PE_PLAYWRIGHT_WITH_DEPS:+--with-deps} chromium
[ ${#_PE_FAILED[@]} -eq 0 ] || pe_finish

export E2E_OUTPUT_DIR="$PE_REPORTS/playwright-twin"
export TWIN_PG_KEEP_LOG="$PE_REPORTS/twin-e2e-cluster.log"
pe_step twin-e2e "$(pe_venv twin)/bin/python" -m PE.twin.e2e.stack --output "$E2E_OUTPUT_DIR" "$@"
gate() {
  [ -f "$E2E_OUTPUT_DIR/results.json" ] || { echo "no Playwright report at $E2E_OUTPUT_DIR/results.json"; return 1; }
  cp "$E2E_OUTPUT_DIR/results.json" "$PE_REPORTS/twin-e2e.playwright.json"
  python3 "$PE_REPO_ROOT/ci/scripts/playwright_gate.py" "$E2E_OUTPUT_DIR/results.json" "$PE_REPO_ROOT/ci/skip-allowlist.txt"
}
pe_step twin-e2e-gate gate
pe_floor twin-e2e "$PE_REPORTS/twin-e2e.playwright.json" "$@"
PE_JOB_TITLE="twin browser e2e" pe_finish
