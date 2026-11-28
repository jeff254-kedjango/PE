#!/usr/bin/env bash
# Twin adjudication worker — applies the reviewer decisions the twin API filed (PE/twin/identity/adjudication.py).
# The API cannot change an identity; this process does, as twin_worker, under the database rules.
. "$(dirname "$0")/lib.sh"

: "${PE_TWIN_WORKER_DATABASE_URL:?set PE_TWIN_WORKER_DATABASE_URL in dev/dev.env (a disposable twin database, role twin_worker)}"
TWIN_VENV="${TWIN_VENV:-$PE_ROOT/.ci-work/venvs/twin/bin}"
ALIAS="$(mktemp -d)"; ln -s "$PE_ROOT" "$ALIAS/PE"; trap 'rm -rf "$ALIAS"' EXIT
export PYTHONPATH="$ALIAS"
export TWIN_ENV=development
export TWIN_DATABASE_URL="$PE_TWIN_WORKER_DATABASE_URL"
banner "twin adjudication worker (Ctrl-C to stop)"
"$TWIN_VENV/python" -m PE.twin.identity adjudications --watch
