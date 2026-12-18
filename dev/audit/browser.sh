#!/usr/bin/env bash
# dev/audit/browser.sh — one real-browser (Playwright) run for the audit tool, through the repository's OWN runners:
#   browser.sh weespas-e2e <log> <playwright-json> <pr|release> [spec …]   → ci/test-e2e.sh <tier> [spec …]
#   browser.sh twin-e2e    <log> <playwright-json> -            [spec …]   → ci/test-twin-e2e.sh [spec …]
# (called by `pe-audit run`, already under the shared flock). The stacks are DISPOSABLE (initdb clusters, Redis, real
# service processes on free ports). Keys: a THROWAWAY RS256 pair is generated in a private temp directory OUTSIDE the
# checkout and handed to the Weespas stack through E2E_JWT_KEY_DIR (weespas-frontend/e2e/run-auth-e2e.sh) — nothing is
# ever written into dev/keys and PE_ALLOW_DEV_KEYGEN is never set. node_modules is reused when present
# (PE_SKIP_NPM_CI=1: an `npm ci` would rewrite directories other sessions on this host are using).
set -uo pipefail
profile="${1:?profile}"; log="${2:?log}"; out="${3:?playwright json}"; tier="${4:?tier}"; shift 4
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
tmp="$(mktemp -d /tmp/pe-audit-browser.XXXXXX)"; trap 'rm -rf "$tmp"' EXIT
unset PE_ALLOW_DEV_KEYGEN
export PE_REPORTS="${PE_WORK:-$repo/.ci-work}/reports/audit-browser/$$"
{
  echo "# audit-browser: profile=$profile tier=$tier specs: $* ; started $(date -Is)"
  echo "# evidence class: BROWSER — real Chromium against real service processes on a disposable stack"
} > "$log"
skip_npm=1
case "$profile" in
  weespas-e2e)
    for d in ci/e2e-tools weespas-frontend InSAR-Final-main/frontend; do [ -d "$repo/$d/node_modules" ] || skip_npm=0; done
    mkdir -m 700 "$tmp/keys"
    openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$tmp/keys/insar_jwt_private.pem" 2>>"$log" \
      && openssl rsa -in "$tmp/keys/insar_jwt_private.pem" -pubout -out "$tmp/keys/insar_jwt_public.pem" 2>>"$log" \
      || { echo "# audit-browser: could not generate the throwaway key pair" >> "$log"; exit 97; }
    chmod 600 "$tmp/keys/insar_jwt_private.pem"
    export E2E_JWT_KEY_DIR="$tmp/keys"
    cmd=("$repo/ci/test-e2e.sh" "$tier" "$@"); report="$PE_REPORTS/e2e-$tier.playwright.json"
    echo "# keys: throwaway pair in a private temp dir via E2E_JWT_KEY_DIR (dev/keys untouched)" >> "$log"
    ;;
  twin-e2e)
    for d in ci/e2e-tools InSAR-Final-main/frontend; do [ -d "$repo/$d/node_modules" ] || skip_npm=0; done
    cmd=("$repo/ci/test-twin-e2e.sh" "$@"); report="$PE_REPORTS/twin-e2e.playwright.json"
    ;;
  *) echo "# audit-browser: unknown profile '$profile'" >> "$log"; exit 97 ;;
esac
[ "$skip_npm" = 1 ] && export PE_SKIP_NPM_CI=1
{
  echo "# command: PE_SKIP_NPM_CI=${PE_SKIP_NPM_CI:-0} ${cmd[*]}"
  echo "# audit-runner: setup complete"
} >> "$log"
"${cmd[@]}" >> "$log" 2>&1
rc=$?
[ -f "$report" ] && cp "$report" "$out"
echo "# audit-runner: exit=$rc finished $(date -Is)" >> "$log"
rm -rf "$PE_REPORTS"
exit $rc
