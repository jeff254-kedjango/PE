#!/usr/bin/env bash
# Mobility backend — FastAPI on :8004 (the trading layer's realtime dispatch service).
# Same constraint pair as commerce/weespas: imports are rooted at PE.mobility.* (repo root on
# PYTHONPATH) while pydantic-settings reads mobility/.env relative to CWD. So: cd into mobility/
# AND put the repo root on PYTHONPATH.
. "$(dirname "$0")/lib.sh"

PORT="${MOBILITY_PORT:-8004}"
require_port_free "$PORT" "mobility backend"
banner "Mobility backend → http://127.0.0.1:$PORT  (docs: /docs)"
cd "$MOBILITY_DIR"
export PYTHONPATH="$REPO_ROOT${PYTHONPATH:+:$PYTHONPATH}"
pe_require_tool "$MOBILITY_VENV" uvicorn mobility MOBILITY_VENV
# The PUBLIC key that verifies mobility tokens (dev/keys/, see lib.sh). An inline key or a path in the environment
# or in mobility/.env wins.
if [ -z "${MOBILITY_JWT_PUBLIC_KEY_INLINE:-}" ] \
   && ! pe_default_key_path MOBILITY_JWT_PUBLIC_KEY_PATH "$PE_DEV_JWT_PUBLIC_KEY" "$MOBILITY_DIR/.env"; then
  echo "  ⓘ MOBILITY_JWT_PUBLIC_KEY_PATH unset and dev/keys/insar_jwt_public.pem absent — every protected mobility" >&2
  echo "    request will answer 503 (fail closed). Create the pair once as dev/keys/.gitignore describes." >&2
fi

mapfile -t RELOAD < <(pe_reload_args "$MOBILITY_DIR")   # PE_DEV_RELOAD=1 for auto-reload (dev/lib.sh)
exec "$MOBILITY_VENV/uvicorn" PE.mobility.main:app --port "$PORT" "${RELOAD[@]}"
