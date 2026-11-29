#!/usr/bin/env bash
# Security and static checks, exactly as CI runs them.
#
#   ci/security.sh [secrets] [deps] [sast] [config] [workflows]      (no argument = all five)
#
#   secrets    gitleaks over the WHOLE git history and over the working tree (tracked + new files);
#              findings are redacted in every log. Verified false positives: .gitleaksignore.
#   deps       OSV-Scanner over every lock (ci/constraints/*.txt, each package-lock.json); new
#              CRITICAL/HIGH advisories fail — ci/scripts/vuln_gate.py, ci/security/vulnerability-baseline.json
#   sast       bandit (security) + ruff (syntax errors, undefined names) over the Python services,
#              each held to a ratchet (ci/baselines/) — no file may gain a finding
#   config     every env-template key is a real setting; production templates pin safe values; the
#              Weespas production boot guard refuses the template unfilled; media origins agree
#   workflows  actionlint over .github/workflows (+ shellcheck of run: blocks where installed),
#              bash -n over ci/*.sh
#
# Tools are pinned binaries, verified by SHA-256 before use, cached in $PE_WORK/tools.
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

GITLEAKS_VERSION=8.30.1
GITLEAKS_SHA256=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb
OSV_VERSION=2.7.0
OSV_SHA256=160c6253e2922e9e0a6a9771c5c4c40a4b3c6090b34a3cdd5e80c96cc2e4218b
ACTIONLINT_VERSION=1.7.12
ACTIONLINT_SHA256=8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8

# pe_tool NAME URL SHA256 [member-in-tarball] → path of the verified executable
pe_tool() {
  local name="$1" url="$2" sha="$3" member="${4:-}" dir="$PE_WORK/tools/$1-$3"
  if [ ! -x "$dir/$name" ]; then
    mkdir -p "$dir"
    curl -sSfL --retry 3 -o "$dir/download" "$url" || pe_die "download failed: $url"
    echo "$sha  $dir/download" | sha256sum -c --quiet - || { rm -rf "$dir"; pe_die "CHECKSUM MISMATCH for $url"; }
    if [ -n "$member" ]; then tar -xzf "$dir/download" -C "$dir" "$member"; rm "$dir/download"
    else mv "$dir/download" "$dir/$name"; fi
    chmod +x "$dir/$name"
  fi
  echo "$dir/$name"
}

checks=("$@"); [ ${#checks[@]} -gt 0 ] || checks=(secrets deps sast config workflows)
cd "$PE_REPO_ROOT"

for check in "${checks[@]}"; do
  case "$check" in
    secrets)
      gl="$(pe_tool gitleaks "https://github.com/gitleaks/gitleaks/releases/download/v$GITLEAKS_VERSION/gitleaks_${GITLEAKS_VERSION}_linux_x64.tar.gz" "$GITLEAKS_SHA256" gitleaks)"
      git rev-parse --is-shallow-repository | grep -q false || pe_die "shallow clone: the secret scan needs the full history (fetch-depth: 0)"
      pe_step secrets-history "$gl" git "$PE_REPO_ROOT" --redact --no-banner --log-level warn \
        --gitleaks-ignore-path "$PE_REPO_ROOT/.gitleaksignore" -f json -r "$PE_REPORTS/gitleaks-history.json"
      tree() {
        # The files a commit of this working tree would contain (tracked + new, minus ignored).
        mkdir -p "$PE_TMP/tree"
        git ls-files -z -co --exclude-standard | tar --null -T - -cf - 2>/dev/null | tar -xf - -C "$PE_TMP/tree"
        # Scanned from INSIDE the copy, so that a finding's fingerprint is the repository-relative path
        # (file:rule:line) — the same in every run, and therefore recordable in .gitleaksignore. Scanned by its
        # absolute temporary path, every fingerprint began with a random /tmp directory and a verified false
        # positive could never be recorded (M5.2 WS1 acceptance-gap closure). The files scanned are unchanged.
        (cd "$PE_TMP/tree" && "$gl" dir . --redact --no-banner --log-level warn \
          --gitleaks-ignore-path "$PE_REPO_ROOT/.gitleaksignore" -f json -r "$PE_REPORTS/gitleaks-tree.json")
      }
      pe_step secrets-working-tree tree
      ;;
    deps)
      osv="$(pe_tool osv-scanner "https://github.com/google/osv-scanner/releases/download/v$OSV_VERSION/osv-scanner_linux_amd64" "$OSV_SHA256")"
      deps() {
        local args=() f rc=0
        for f in ci/constraints/*.txt; do args+=(-L "requirements.txt:$f"); done
        for f in $(git ls-files '*package-lock.json'); do args+=(-L "package-lock.json:$f"); done
        # osv-scanner exits 1 when it finds anything; the gate decides. >1 = it could not scan.
        "$osv" scan source --format json --output-file "$PE_REPORTS/osv-scanner.json" "${args[@]}" || rc=$?
        [ "$rc" -le 1 ] || { echo "osv-scanner failed (exit $rc)"; return "$rc"; }
        python3 ci/scripts/vuln_gate.py "$PE_REPORTS/osv-scanner.json" ci/security/vulnerability-baseline.json \
          "$PE_REPO_ROOT" "$PE_REPORTS"
      }
      pe_step deps-vulnerabilities deps
      ;;
    sast)
      pe_step lock-tools pe_setup_venv tools
      tools="$(pe_venv tools)/bin"
      py_targets=(weespas commerce mobility InSAR-Final-main/backend twin dev ops)
      bandit_run() {
        local rc=0
        "$tools/bandit" -q -r "${py_targets[@]}" -x '*/.venv/*,*/node_modules/*,*/tests/*,*/e2e/*' \
          -f json -o "$PE_REPORTS/bandit.json" || rc=$?
        [ "$rc" -le 1 ] || return "$rc"          # 1 = findings (the ratchet decides)
        python3 ci/scripts/ratchet.py bandit "$PE_REPORTS/bandit.json" ci/baselines/bandit.json "$PE_REPO_ROOT"
      }
      pe_step sast-bandit bandit_run
      ruff_run() {
        local rc=0
        "$tools/ruff" check --no-cache --select E9,F63,F7,F82 --output-format json \
          --exclude '.venv,node_modules,.ci-work' "${py_targets[@]}" > "$PE_REPORTS/ruff.json" || rc=$?
        [ "$rc" -le 1 ] || return "$rc"
        python3 ci/scripts/ratchet.py ruff "$PE_REPORTS/ruff.json" ci/baselines/ruff.json "$PE_REPO_ROOT"
      }
      pe_step sast-ruff ruff_run
      ;;
    config)
      pe_step lock-weespas pe_setup_venv weespas
      pe_step lock-commerce pe_setup_venv commerce
      W="$(pe_venv weespas)/bin/python"; C="$(pe_venv commerce)/bin/python"; CC=ci/scripts/check_config.py
      pe_step config-weespas-keys "$W" $CC settings PE.weespas.core.config weespas deploy/weespas.env.prod.example weespas/.env.example
      pe_step config-commerce-keys "$C" $CC settings PE.commerce.core.config commerce commerce/.env.example
      pe_step config-insar-keys python3 $CC referenced deploy/insar.env.prod.example InSAR-Final-main/backend/app InSAR-Final-main/backend/scripts
      pe_step config-twin-keys python3 $CC referenced deploy/twin.env.prod.example twin
      pe_step config-frontend-keys bash -c "python3 $CC referenced deploy/weespas-frontend.env.prod.example weespas-frontend/src weespas-frontend/vite.config.ts \
        && python3 $CC referenced weespas-frontend/.env.example weespas-frontend/src weespas-frontend/vite.config.ts \
        && python3 $CC referenced InSAR-Final-main/frontend/.env.example InSAR-Final-main/frontend/src InSAR-Final-main/frontend/vite.config.ts"
      pe_step config-dev-keys python3 $CC referenced dev/dev.env.example dev weespas/core/config.py commerce/core/config.py InSAR-Final-main/backend/app
      pe_step config-production-pins bash -c "python3 $CC production deploy/weespas.env.prod.example \
          APP_ENV=production DEBUG=false COOKIE_SECURE=true SMS_PROVIDER=africastalking INSAR_JWT_ALGORITHM=RS256 \
        && python3 $CC production deploy/insar.env.prod.example INSAR_ENV=production INSAR_JWT_ALGORITHM=RS256 \
        && python3 $CC production deploy/twin.env.prod.example TWIN_ENV=production TWIN_DATABASE_SSLMODE=verify-full"
      pe_step config-weespas-boot-guard "$W" $CC weespas-boot-guard deploy/weespas.env.prod.example
      pe_step config-media-origins "$W" -m PE.weespas.scripts.check_media_origins \
        --frontend deploy/weespas-frontend.env.prod.example --weespas deploy/weespas.env.prod.example --commerce commerce/.env.example
      ;;
    workflows)
      al="$(pe_tool actionlint "https://github.com/rhysd/actionlint/releases/download/v$ACTIONLINT_VERSION/actionlint_${ACTIONLINT_VERSION}_linux_amd64.tar.gz" "$ACTIONLINT_SHA256" actionlint)"
      command -v shellcheck >/dev/null || pe_log "shellcheck not installed: actionlint checks workflow syntax/expressions only (GitHub runners have it)"
      pe_step workflows-actionlint "$al" -color
      pe_step lock-tools pe_setup_venv tools
      pe_step workflows-gate-parity "$(pe_venv tools)/bin/python" ci/scripts/pipeline_jobs.py --check
      pe_step ci-scripts-syntax bash -c 'for f in ci/*.sh weespas-frontend/e2e/run-auth-e2e.sh; do bash -n "$f" || exit 1; done; echo "bash -n: ok"'
      if command -v shellcheck >/dev/null; then
        pe_step ci-scripts-shellcheck shellcheck -x -S warning ci/*.sh
      else
        pe_log "shellcheck not installed: ci/*.sh checked with bash -n only (CI runners have shellcheck)"
      fi
      ;;
    *) pe_die "unknown check '$check' (secrets deps sast config workflows)" ;;
  esac
done
PE_JOB_TITLE="security: ${checks[*]}" pe_finish
