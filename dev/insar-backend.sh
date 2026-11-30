#!/usr/bin/env bash
# InSAR read app — FastAPI on :8002 (moved off :8000 to avoid the Weespas clash).
# Read-only over data/demo.duckdb; no live network. Uses InSAR's OWN venv
# (fastapi>=0.110, separate from weespas's fastapi==0.104.1).
. "$(dirname "$0")/lib.sh"

PORT="${INSAR_PORT:-8002}"
require_port_free "$PORT" "InSAR read app"
banner "InSAR read app → http://127.0.0.1:$PORT  (health: /health)"
cd "$INSAR_DIR"
# Session authority (SECURITY.md §11.12) — only consulted when a telemetry public key is set
# (INSAR_JWT_PUBLIC_KEY[_PATH]); without a key the dev data API stays public, as before.
export INSAR_WEESPAS_URL="${PE_WEESPAS_INTERNAL_URL:-http://127.0.0.1:8000}"
if [ -n "${PE_INSAR_INTROSPECTION_SECRET:-}" ]; then
  export INSAR_WEESPAS_INTROSPECTION_SECRET="$PE_INSAR_INTROSPECTION_SECRET"
fi
# The PUBLIC key that verifies the telemetry token (dev/keys/, see lib.sh). The InSAR app reads no .env file: the
# environment is its only configuration. Verification is switched on by this launcher only together with the session
# authority's credential — with a key and no credential every data request would answer 503. An explicit
# INSAR_JWT_PUBLIC_KEY / INSAR_JWT_PUBLIC_KEY_PATH in the environment is always honoured.
if [ -z "${INSAR_JWT_PUBLIC_KEY:-}" ] && [ -z "${INSAR_JWT_PUBLIC_KEY_PATH:-}" ]; then
  if [ -n "${INSAR_WEESPAS_INTROSPECTION_SECRET:-}" ] && pe_default_key_path INSAR_JWT_PUBLIC_KEY_PATH "$PE_DEV_JWT_PUBLIC_KEY"; then
    :
  else
    echo "  ⚠ no telemetry public key in use (needs dev/keys/insar_jwt_public.pem AND PE_INSAR_INTROSPECTION_SECRET in" >&2
    echo "    dev/dev.env): this DEVELOPMENT data API is running WITHOUT authentication. Never deploy it like this —" >&2
    echo "    production (INSAR_ENV=production) refuses to start without the key." >&2
  fi
fi
exec "$INSAR_VENV/uvicorn" app.main:app --reload --port "$PORT"
