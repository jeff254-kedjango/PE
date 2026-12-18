#!/usr/bin/env bash
# Twin API — FastAPI on :8005 (PE/twin/api): permanent identity, spatial lookup, match evidence, reviewer decisions.
# Reads with the twin_api credential; files reviewer decisions with twin_reviewer. Start the worker that applies
# them beside it:  dev/twin-adjudications.sh
#
# Needs a LOCAL, DISPOSABLE twin database (dev/dev.env: PE_TWIN_API_DATABASE_URL, PE_TWIN_REVIEW_DATABASE_URL) —
# never a live one — and the Weespas session authority (dev/weespas-backend.sh) with PE_TWIN_INTROSPECTION_SECRET.
. "$(dirname "$0")/lib.sh"

PORT="${TWIN_API_PORT:-8005}"
require_port_free "$PORT" "twin API"
: "${PE_TWIN_API_DATABASE_URL:?set PE_TWIN_API_DATABASE_URL in dev/dev.env (a disposable twin database, role twin_api)}"
pe_require_tool "$TWIN_VENV" python twin TWIN_VENV
ALIAS="$(mktemp -d)"; ln -s "$PE_ROOT" "$ALIAS/PE"; trap 'rm -rf "$ALIAS"' EXIT     # PE importable as a package
export PYTHONPATH="$ALIAS"
export TWIN_ENV=development
export TWIN_DATABASE_URL="$PE_TWIN_API_DATABASE_URL"
[ -n "${PE_TWIN_REVIEW_DATABASE_URL:-}" ] && export TWIN_REVIEW_DATABASE_URL="$PE_TWIN_REVIEW_DATABASE_URL"
# M7 CSV contribution (optional): the twin_contributor credential and the Weespas subjects granted contribution.
[ -n "${PE_TWIN_CONTRIBUTION_DATABASE_URL:-}" ] && export TWIN_CONTRIBUTION_DATABASE_URL="$PE_TWIN_CONTRIBUTION_DATABASE_URL"
[ -n "${PE_TWIN_CONTRIBUTOR_SUBJECTS:-}" ] && export TWIN_CONTRIBUTOR_SUBJECTS="$PE_TWIN_CONTRIBUTOR_SUBJECTS"
export TWIN_JWT_PUBLIC_KEY_PATH="${TWIN_JWT_PUBLIC_KEY_PATH:-$PE_DEV_JWT_PUBLIC_KEY}"
[ -f "$TWIN_JWT_PUBLIC_KEY_PATH" ] || { echo "✗ $TWIN_JWT_PUBLIC_KEY_PATH does not exist — the twin API verifies every token with the Weespas PUBLIC key (dev/keys/.gitignore says how the pair is created)." >&2; exit 1; }
export TWIN_JWT_SCOPE="${TWIN_JWT_SCOPE:-insar_telemetry}"
export TWIN_WEESPAS_URL="${PE_WEESPAS_INTERNAL_URL:-http://127.0.0.1:8000}"
[ -n "${PE_TWIN_INTROSPECTION_SECRET:-}" ] && export TWIN_WEESPAS_INTROSPECTION_SECRET="$PE_TWIN_INTROSPECTION_SECRET"
# M6 3D content (optional): a COMPLETE tile output of PE/twin/tiles3d and the terrain output, served to signed-in
# sessions under /v1/3d (dev/m6/README.md). Unset: the 3D view says that no tiles are available.
[ -n "${PE_TWIN_TILES3D_ROOT:-}" ] && export TWIN_TILES3D_ROOT="$PE_TWIN_TILES3D_ROOT"
[ -n "${PE_TWIN_TERRAIN_ROOT:-}" ] && export TWIN_TERRAIN_ROOT="$PE_TWIN_TERRAIN_ROOT"
# M12 building condition / BIM (optional): a DEVELOPMENT-ONLY directory OUTSIDE the repository that holds the accepted
# BIM products (one sub-directory per product). Unset: the BIM routes answer 503. The launcher never creates it.
[ -n "${PE_TWIN_BIM_ROOT:-}" ] && export TWIN_BIM_ROOT="$PE_TWIN_BIM_ROOT"
[ -n "${PE_TWIN_CONDITION_OWNER_LINK_S:-}" ] && export TWIN_CONDITION_OWNER_LINK_S="$PE_TWIN_CONDITION_OWNER_LINK_S"
banner "twin API → http://127.0.0.1:$PORT  (health: /healthz, contract: /docs)"
"$TWIN_VENV/python" -m PE.twin.api --port "$PORT"
