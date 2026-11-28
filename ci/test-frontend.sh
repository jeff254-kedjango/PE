#!/usr/bin/env bash
# One frontend's checks, exactly as CI runs them.
#
#   ci/test-frontend.sh weespas-frontend   (Weespas + the commerce /trade UI)
#     npm ci (lockfile must match package.json) · tsc --noEmit · ESLint ratchet · vitest ·
#     a deployment-shaped production build + the image-CSP deployability check on that artifact
#   ci/test-frontend.sh insar-frontend     (the twin web client: the InSAR risk map + the identity-review workbench)
#     npm ci · vitest (the identity workbench against a mocked twin API) · the production build script
#     (tsc -b && vite build). The workbench in a real browser against the real API: ci/test-twin-e2e.sh
#
# PE_SKIP_NPM_CI=1 reuses an existing node_modules (quick local iteration only — CI never sets it).
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

app="${1:?usage: ci/test-frontend.sh <weespas-frontend|insar-frontend>}"
case "$app" in
  weespas-frontend) dir="$PE_REPO_ROOT/weespas-frontend" ;;
  insar-frontend) dir="$PE_REPO_ROOT/InSAR-Final-main/frontend" ;;
  *) pe_die "unknown frontend '$app'" ;;
esac
cd "$dir"
pe_log "node $(node --version), npm $(npm --version)"

if [ "${PE_SKIP_NPM_CI:-0}" = "1" ]; then
  pe_log "PE_SKIP_NPM_CI=1: reusing node_modules (lockfile consistency NOT checked)"
else
  pe_step "$app-npm-ci" npm ci --no-audit --no-fund
fi

# Placeholder production origins: `.example` never resolves, and the build refuses loopback.
API_ORIGIN="https://api.weespas.example"
MEDIA_ORIGIN="https://media.weespas.example"

case "$app" in
  weespas-frontend)
    pe_step "$app-typecheck" npx --no-install tsc --noEmit
    lint() {
      # ESLint exits 1 whenever there are findings; the ratchet decides. Exit 2 = could not lint.
      local rc=0
      npx --no-install eslint . --ext ts,tsx --report-unused-disable-directives \
        -f json -o "$PE_REPORTS/$app-eslint.json" || rc=$?
      [ "$rc" -le 1 ] || return "$rc"
      python3 "$PE_REPO_ROOT/ci/scripts/ratchet.py" eslint "$PE_REPORTS/$app-eslint.json" \
        "$PE_REPO_ROOT/ci/baselines/eslint-weespas-frontend.json" "$dir"
    }
    pe_step "$app-lint" lint
    pe_step "$app-unit" npx --no-install vitest run --reporter=default --reporter=junit \
      --outputFile.junit="$PE_REPORTS/$app-unit.junit.xml"
    pe_floor "$app-unit" "$PE_REPORTS/$app-unit.junit.xml"
    build() {
      VITE_API_BASE_URL="$API_ORIGIN/api/v1" VITE_MEDIA_ORIGINS="$MEDIA_ORIGIN" \
        node node_modules/vite/bin/vite.js build --outDir "$PE_TMP/$app-dist" --emptyOutDir --logLevel warn
      # The deployment check, on this artifact, WITHOUT --allow-loopback: exactly one img-src policy
      # naming exactly the configured API + media origins, no wildcard, no loopback.
      node scripts/image-csp.mjs verify --dist "$PE_TMP/$app-dist" \
        --expect-api-origin "$API_ORIGIN" --expect-media-origins "$MEDIA_ORIGIN"
      du -sh "$PE_TMP/$app-dist"
    }
    pe_step "$app-build" build
    ;;
  insar-frontend)
    pe_step "$app-unit" npx --no-install vitest run --reporter=default --reporter=junit \
      --outputFile.junit="$PE_REPORTS/$app-unit.junit.xml"
    pe_floor "$app-unit" "$PE_REPORTS/$app-unit.junit.xml"
    pe_step "$app-build" npm run build -- --outDir "$PE_TMP/$app-dist" --emptyOutDir
    ;;
esac
PE_JOB_TITLE="$app" pe_finish
