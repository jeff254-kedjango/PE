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
exec "$INSAR_VENV/uvicorn" app.main:app --reload --port "$PORT"
