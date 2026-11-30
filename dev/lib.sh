#!/usr/bin/env bash
# Shared helpers for the PE/dev launchers. Sourced, not executed.
set -euo pipefail

PE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"   # this checkout, wherever it is (…/PE)
REPO_ROOT="$(dirname "$PE_ROOT")"                            # its parent: `import PE.…` resolves from here
WEESPAS_DIR="$PE_ROOT/weespas"
WEESPAS_FE_DIR="$PE_ROOT/weespas-frontend"
INSAR_DIR="$PE_ROOT/InSAR-Final-main/backend"
INSAR_FE_DIR="$PE_ROOT/InSAR-Final-main/frontend"
COMMERCE_DIR="$PE_ROOT/commerce"
MOBILITY_DIR="$PE_ROOT/mobility"

WEESPAS_VENV="$WEESPAS_DIR/.venv/bin"
INSAR_VENV="$INSAR_DIR/.venv/bin"
COMMERCE_VENV="$COMMERCE_DIR/.venv/bin"
MOBILITY_VENV="$MOBILITY_DIR/.venv/bin"

# Optional shared dev env.
[ -f "$PE_ROOT/dev/dev.env" ] && set -a && . "$PE_ROOT/dev/dev.env" && set +a

# The development JWT key pair of THIS checkout (dev/keys/*.pem: git-ignored; created once by the developer as
# dev/keys/.gitignore says). A launcher never creates, copies, prints or replaces a key: it only hands the PATH of
# an existing file to the service that needs it. Weespas signs with the private key; Commerce, Mobility, InSAR and
# the twin API verify with the public key.
PE_DEV_JWT_PRIVATE_KEY="$PE_ROOT/dev/keys/insar_jwt_private.pem"
PE_DEV_JWT_PUBLIC_KEY="$PE_ROOT/dev/keys/insar_jwt_public.pem"

# pe_default_key_path VAR FILE [SERVICE_ENV_FILE] → 0 when VAR ends up configured, 1 when it does not.
# Exports VAR=FILE only when (a) VAR is not already in the environment, (b) the service's own .env — which the
# service reads itself — does not set VAR, and (c) FILE exists. An explicit setting always wins; nothing is printed
# but the path.
pe_default_key_path() {
  local var="$1" file="$2" envfile="${3:-}"
  [ -n "${!var:-}" ] && return 0
  if [ -n "$envfile" ] && [ -f "$envfile" ] && grep -qE "^[[:space:]]*(export[[:space:]]+)?${var}=" "$envfile"; then
    return 0
  fi
  if [ -f "$file" ]; then
    export "$var=$file"
    return 0
  fi
  return 1
}

# Refuse to start if a port is already taken — clearer than a uvicorn stacktrace.
require_port_free() {
  local port="$1" name="$2"
  if command -v ss >/dev/null 2>&1 && ss -ltn "( sport = :$port )" 2>/dev/null | grep -q ":$port"; then
    echo "✗ Port $port is already in use — cannot start $name." >&2
    echo "  Find it with:  ss -ltnp '( sport = :$port )'" >&2
    exit 1
  fi
}

banner() { echo "▶ $*"; }
