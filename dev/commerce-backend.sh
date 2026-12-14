#!/usr/bin/env bash
# Commerce backend — FastAPI on :8003 (the trading layer's social marketplace service).
# Same constraint pair as weespas: imports are rooted at PE.commerce.* (repo root on
# PYTHONPATH) while pydantic-settings reads commerce/.env relative to CWD. So: cd into
# commerce/ AND put the repo root on PYTHONPATH.
. "$(dirname "$0")/lib.sh"

PORT="${COMMERCE_PORT:-8003}"
require_port_free "$PORT" "commerce backend"
banner "Commerce backend → http://127.0.0.1:$PORT  (docs: /docs)"
cd "$COMMERCE_DIR"
export PYTHONPATH="$REPO_ROOT${PYTHONPATH:+:$PYTHONPATH}"
pe_require_tool "$COMMERCE_VENV" uvicorn commerce COMMERCE_VENV
pe_commerce_env         # DATABASE_URL: commerce/.env, else PE_COMMERCE_DATABASE_URL of dev/dev.env

# Identity bridge (§8 Chunk C+): commerce → weespas POST /commerce/users/lookup, which puts real
# names + profile pictures on the seller console's Viewing Card. One PE_USERS_LOOKUP_SECRET in
# dev/dev.env feeds BOTH services under their own peer-named variables (weespas-backend.sh exports
# the mirror). Only exported when actually set, so an absent dev.env leaves the fail-closed default
# ("" ⇒ no call, every viewer 'Guest') rather than an empty override.
if [ -n "${PE_USERS_LOOKUP_SECRET:-}" ]; then
  export WEESPAS_USERS_LOOKUP_SECRET="$PE_USERS_LOOKUP_SECRET"
else
  echo "  ⓘ PE_USERS_LOOKUP_SECRET unset in dev/dev.env — live-viewer names/avatars will show" >&2
  echo "    as 'Guest' (identity bridge disabled). See dev/dev.env.example." >&2
fi

# Session authority (SECURITY.md §11.12): every protected request asks weespas whether the
# token's session is still signed in. Unset ⇒ every authenticated request is refused (503).
export WEESPAS_AUTHORITY_URL="${PE_WEESPAS_INTERNAL_URL:-http://127.0.0.1:8000}"
if [ -n "${PE_COMMERCE_INTROSPECTION_SECRET:-}" ]; then
  export WEESPAS_INTROSPECTION_SECRET="$PE_COMMERCE_INTROSPECTION_SECRET"
else
  echo "  ⓘ PE_COMMERCE_INTROSPECTION_SECRET unset in dev/dev.env — every authenticated commerce" >&2
  echo "    request will answer 503 (fail closed). See dev/dev.env.example." >&2
fi

# The PUBLIC key that verifies Weespas-minted commerce tokens (dev/keys/, see lib.sh). An inline key or a path in
# the environment or in commerce/.env wins.
if [ -z "${COMMERCE_JWT_PUBLIC_KEY_INLINE:-}" ] \
   && ! pe_default_key_path COMMERCE_JWT_PUBLIC_KEY_PATH "$PE_DEV_JWT_PUBLIC_KEY" "$COMMERCE_DIR/.env"; then
  echo "  ⓘ COMMERCE_JWT_PUBLIC_KEY_PATH unset and dev/keys/insar_jwt_public.pem absent — every protected commerce" >&2
  echo "    request will answer 503 (fail closed). Create the pair once as dev/keys/.gitignore describes." >&2
fi

mapfile -t RELOAD < <(pe_reload_args "$COMMERCE_DIR")   # PE_DEV_RELOAD=1 for auto-reload (dev/lib.sh)
exec "$COMMERCE_VENV/uvicorn" PE.commerce.main:app --port "$PORT" "${RELOAD[@]}"
