# Sourced by doctor.sh / upgrade.sh. Finds an interpreter (any of the three service environments can run the
# orchestrator: it needs SQLAlchemy + psycopg2 only; each service's own checks run in that service's environment) and
# makes `PE` importable whatever the checkout directory is called. dev/dev.env is PARSED by the tool (dev/env/config.py)
# — it is not sourced here, so nothing in it reaches a process that does not need it.
set -euo pipefail
PE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
pe_env_run() {
  local py="" c
  for c in "${TWIN_VENV:-}" "$PE_ROOT/twin/.venv/bin" "$PE_ROOT/.ci-work/venvs/twin/bin" \
           "${COMMERCE_VENV:-}" "$PE_ROOT/commerce/.venv/bin" "$PE_ROOT/.ci-work/venvs/commerce/bin" \
           "${WEESPAS_VENV:-}" "$PE_ROOT/weespas/.venv/bin" "$PE_ROOT/.ci-work/venvs/weespas/bin"; do
    if [ -n "$c" ] && [ -x "$c/python" ]; then py="$c/python"; break; fi
  done
  if [ -z "$py" ]; then
    echo "✗ no Python environment found (twin / commerce / weespas)." >&2
    echo "  Build the locked ones:  ci/test-backend.sh twin   (also: commerce, weespas) — or set TWIN_VENV=/path/bin." >&2
    exit 2
  fi
  local root="$(dirname "$PE_ROOT")" alias=""
  if [ "$(basename "$PE_ROOT")" != "PE" ]; then
    alias="$(mktemp -d)"; ln -s "$PE_ROOT" "$alias/PE"; root="$alias"; trap 'rm -rf "$alias"' EXIT
  fi
  PYTHONPATH="$root" PYTHONDONTWRITEBYTECODE=1 "$py" -m PE.dev.env "$@"
}
