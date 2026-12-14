#!/usr/bin/env bash
# Weespas backend — FastAPI on :8000 (ngrok forwards here for the M-Pesa callback).
# Two constraints pull in opposite directions:
#   • imports are rooted at PE.weespas.* → the parent of this checkout must be on
#     PYTHONPATH, and
#   • pydantic-settings reads weespas/.env relative to the CWD → we must run from
#     inside weespas/.
# So: cd into weespas/ AND put the repo root on PYTHONPATH.
. "$(dirname "$0")/lib.sh"

PORT="${WEESPAS_PORT:-8000}"
require_port_free "$PORT" "weespas backend"
banner "Weespas backend → http://127.0.0.1:$PORT  (docs: /docs)"
cd "$WEESPAS_DIR"
export PYTHONPATH="$REPO_ROOT${PYTHONPATH:+:$PYTHONPATH}"
pe_require_tool "$WEESPAS_VENV" uvicorn weespas WEESPAS_VENV
# DATABASE_URL, SECRET_KEY, APP_ENV, SMS_PROVIDER, SMS_TEST_OUTBOX_PATH: weespas/.env, else PE_WEESPAS_* of dev/dev.env.
pe_weespas_env
# The InSAR DuckDB behind the listing risk pill: an explicit INSAR_DUCKDB_PATH (environment, dev.env, weespas/.env)
# wins; otherwise the active dataset generation of THIS checkout, when there is one. None ⇒ "Risk data unavailable".
pe_default_env INSAR_DUCKDB_PATH "$(pe_insar_duckdb_path)" "$WEESPAS_DIR/.env"

# Serving side of the identity bridge (§8 Chunk C+): weespas OWNS user names/avatars, commerce
# calls POST /commerce/users/lookup to resolve them for the Viewing Card. Same single
# PE_USERS_LOOKUP_SECRET as commerce-backend.sh, under this service's peer-named variable — a
# MISMATCH fails closed (401), which on the card is indistinguishable from unset, so both
# launchers must read the one value. Unset ⇒ endpoint stays 503 (fail-closed by design).
if [ -n "${PE_USERS_LOOKUP_SECRET:-}" ]; then
  export COMMERCE_USERS_LOOKUP_SECRET="$PE_USERS_LOOKUP_SECRET"
fi

# Session authority (SECURITY.md §11.12): commerce and InSAR authenticate to
# /internal/auth/introspect with their own credential — the same values their launchers export.
if [ -n "${PE_COMMERCE_INTROSPECTION_SECRET:-}" ]; then
  export COMMERCE_INTROSPECTION_SECRET="$PE_COMMERCE_INTROSPECTION_SECRET"
fi
if [ -n "${PE_INSAR_INTROSPECTION_SECRET:-}" ]; then
  export INSAR_INTROSPECTION_SECRET="$PE_INSAR_INTROSPECTION_SECRET"
fi
if [ -n "${PE_TWIN_INTROSPECTION_SECRET:-}" ]; then
  export TWIN_INTROSPECTION_SECRET="$PE_TWIN_INTROSPECTION_SECRET"
fi

# RS256 signing key pair for the tokens Commerce, Mobility, InSAR and the twin API verify (dev/keys/, see lib.sh).
# Without the PRIVATE key Weespas falls back to HS256 for those tokens — and every downstream service refuses them.
if ! pe_default_key_path INSAR_JWT_PRIVATE_KEY_PATH "$PE_DEV_JWT_PRIVATE_KEY" "$WEESPAS_DIR/.env" \
   || ! pe_default_key_path INSAR_JWT_PUBLIC_KEY_PATH "$PE_DEV_JWT_PUBLIC_KEY" "$WEESPAS_DIR/.env"; then
  echo "  ⓘ no RS256 key pair (INSAR_JWT_PRIVATE_KEY_PATH / INSAR_JWT_PUBLIC_KEY_PATH unset and dev/keys/*.pem absent):" >&2
  echo "    downstream tokens are signed HS256 and commerce / InSAR / mobility / the twin API will refuse them." >&2
  echo "    Create the pair once as dev/keys/.gitignore describes." >&2
fi

mapfile -t RELOAD < <(pe_reload_args "$WEESPAS_DIR")   # PE_DEV_RELOAD=1 for auto-reload (dev/lib.sh)
exec "$WEESPAS_VENV/uvicorn" PE.weespas.main:app --port "$PORT" "${RELOAD[@]}"
