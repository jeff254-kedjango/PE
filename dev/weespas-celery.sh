#!/usr/bin/env bash
# Weespas Celery workers — broker redis://localhost:6379/1.
# The celery_app `include=` list uses short module names (services.*), so the
# worker MUST run from inside weespas/ (this is what scripts/run_workers.sh does).
# This wrapper just runs that existing script with the right venv on PATH.
. "$(dirname "$0")/lib.sh"

banner "Weespas Celery workers (auth/analytics/feeds/media + default)"
cd "$WEESPAS_DIR"
pe_require_tool "$WEESPAS_VENV" celery weespas WEESPAS_VENV
pe_weespas_env          # the workers import the same settings as the API (DATABASE_URL, SECRET_KEY, …)

# The workers' OWN database identity (ops/db/privileges.py WEESPAS: weespas_worker — the same table rights as the API,
# a separate credential) and their OWN document-assertion key (issuer weespas-worker, purposes retention and
# listing_state, presented by weespas_worker only: ops/db/assertions.py PROFILES). Exported explicitly — an
# environment variable wins over weespas/.env, which carries the API's credential and the API's key.
#   PE_WEESPAS_WORKER_DATABASE_URL           …://weespas_worker@host:port/<db>   (password: ~/.pgpass or the URL)
#   PE_WEESPAS_WORKER_DB_ASSERTION_KEY_PATH  the worker's PRIVATE key            (default: dev/keys/weespas-worker-db-assertion.pem)
#   PE_WEESPAS_WORKER_DB_ASSERTION_KID       its registered key id
# Not configured: the workers run with the API's credential and key, as before, and every task that acts as the
# worker in the database (the property-document retention sweep) is refused by the database — fail closed.
if [ -n "${PE_WEESPAS_WORKER_DATABASE_URL:-}" ]; then
  key="${PE_WEESPAS_WORKER_DB_ASSERTION_KEY_PATH:-$PE_ROOT/dev/keys/weespas-worker-db-assertion.pem}"
  if [ ! -f "$key" ] || [ -z "${PE_WEESPAS_WORKER_DB_ASSERTION_KID:-}" ]; then
    echo "✗ PE_WEESPAS_WORKER_DATABASE_URL is set, but the worker's assertion key is not configured" >&2
    echo "  (PE_WEESPAS_WORKER_DB_ASSERTION_KID, and the private key at $key). Refusing to start the workers" >&2
    echo "  with a credential whose document assertions the database would refuse." >&2
    exit 1
  fi
  export DATABASE_URL="$PE_WEESPAS_WORKER_DATABASE_URL"
  export DB_ASSERTION_KEY_PATH="$key" DB_ASSERTION_KID="$PE_WEESPAS_WORKER_DB_ASSERTION_KID" DB_ASSERTION_ISSUER=weespas-worker
  echo "  ⓘ weespas workers: own database identity and assertion key (weespas-worker)." >&2
else
  echo "  ⚠ weespas workers: no PE_WEESPAS_WORKER_DATABASE_URL — running with the API's credential; the document" >&2
  echo "    retention sweep will be refused by the database (fail closed). See dev/dev.env.example." >&2
fi
pe_require_redis_for_celery "${CELERY_BROKER_URL:-redis://localhost:6379/1}"
export PATH="$WEESPAS_VENV:$PATH"
# Development pool sizes (measured 2026-12-14: the production 4 / 2 / 4 / 2 = 12 pool processes + 4 parents took
# 842 MB on a 7.8 GB WSL machine for queues that are idle in development). Each is overridable.
export WEESPAS_CELERY_AUTH_CONCURRENCY="${WEESPAS_CELERY_AUTH_CONCURRENCY:-1}"
export WEESPAS_CELERY_ANALYTICS_CONCURRENCY="${WEESPAS_CELERY_ANALYTICS_CONCURRENCY:-1}"
export WEESPAS_CELERY_FEEDS_CONCURRENCY="${WEESPAS_CELERY_FEEDS_CONCURRENCY:-1}"
export WEESPAS_CELERY_MEDIA_CONCURRENCY="${WEESPAS_CELERY_MEDIA_CONCURRENCY:-1}"
exec bash scripts/run_workers.sh
