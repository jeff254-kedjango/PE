#!/usr/bin/env bash
# Twin CSV contribution worker (M7) — validates and registers the CSV submissions the twin API filed
# (PE/twin/contributions/service.py). The API files a submission as twin_contributor and can neither validate, accept
# nor read it back; this process does, as twin_worker. Optional: without it an upload stays "pending".
. "$(dirname "$0")/lib.sh"

: "${PE_TWIN_WORKER_DATABASE_URL:?set PE_TWIN_WORKER_DATABASE_URL in dev/dev.env (a disposable twin database, role twin_worker)}"
pe_require_tool "$TWIN_VENV" python twin TWIN_VENV
ALIAS="$(mktemp -d)"; ln -s "$PE_ROOT" "$ALIAS/PE"; trap 'rm -rf "$ALIAS"' EXIT
export PYTHONPATH="$ALIAS"
export TWIN_ENV=development
export TWIN_DATABASE_URL="$PE_TWIN_WORKER_DATABASE_URL"
banner "twin CSV contribution worker (Ctrl-C to stop)"
"$TWIN_VENV/python" -m PE.twin.contributions process --watch
