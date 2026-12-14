#!/usr/bin/env bash
# Run all four Celery worker pools — one per queue class.
#
# Why split: a 30-second `compute_listing_benchmarks` job must NEVER delay a
# 200ms `send_otp`. Each queue gets its own concurrency budget tuned to the
# expected job profile (short/IO-bound → more workers; heavy/CPU-bound → fewer).
#
# Run in foreground in dev; in prod use a process manager (systemd / supervisord)
# and point each unit at the matching `celery ... worker -Q <queue>` line.

set -euo pipefail

# The package is imported as PE.weespas.*, so the app must be loaded as
# `PE.weespas.core.celery_app` (NOT the bare `core.celery_app` — that both fails to
# import `from PE.weespas...` AND would register tasks on a different module object
# than the worker runs). For that import to resolve, the repo root (the parent of
# PE/, i.e. /home/jeff) must be on PYTHONPATH. WEESPAS_DIR = scripts/.. ; REPO_ROOT
# is two levels above that.
#
# The same "one module, one identity" rule applies to `celery_app.include`, which now
# lists fully-qualified `PE.weespas.services.*` paths. It used to list bare
# `services.*`, which loaded each file a SECOND time under a different module name —
# duplicating module-level state and registering unnamed tasks under whichever
# identity imported them first. That is what produced
# "Received unregistered task of type 'PE.weespas.services.personalization_tasks...'".
# Because the include list is now absolute, task discovery no longer depends on cwd.
# The `cd` below is still load-bearing for a different reason: core/config.py sets
# `env_file=".env"` (a RELATIVE path), so the worker must start in weespas/ or
# Settings() raises "database_url Field required" at import time.
WEESPAS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
REPO_ROOT="$(cd "$WEESPAS_DIR/../.." && pwd)"
export PYTHONPATH="$REPO_ROOT${PYTHONPATH:+:$PYTHONPATH}"
cd "$WEESPAS_DIR"

APP="PE.weespas.core.celery_app"
LOGLEVEL=${LOGLEVEL:-info}
# Pool sizes: WEESPAS_CELERY_{AUTH,ANALYTICS,FEEDS,MEDIA}_CONCURRENCY. Unset = the sizes this script has always used
# (4 / 2 / 4 / 2). dev/weespas-celery.sh lowers them for a development machine.

# The pools' PIDs. A supervisor (systemd, supervisord, `docker stop`) signals THIS script only; a
# background job does not receive that signal. See the end of the file.
pids=()

# auth: OTP send, last_seen touch — short, latency-sensitive, retry-friendly.
celery -A "$APP" worker -Q auth -c "${WEESPAS_CELERY_AUTH_CONCURRENCY:-4}" -n auth@%h --loglevel="$LOGLEVEL" &
pids+=($!)

# analytics: log writes + Beat aggregators — mixed; cap concurrency so a slow
# nightly benchmark doesn't run 8 wide and exhaust DB connections.
celery -A "$APP" worker -Q analytics -c "${WEESPAS_CELERY_ANALYTICS_CONCURRENCY:-2}" -n analytics@%h --loglevel="$LOGLEVEL" &
pids+=($!)

# feeds: cache warmers, invalidations, prewarms — short, Redis-heavy.
celery -A "$APP" worker -Q feeds -c "${WEESPAS_CELERY_FEEDS_CONCURRENCY:-4}" -n feeds@%h --loglevel="$LOGLEVEL" &
pids+=($!)

# media: image WebP conversion, ffmpeg thumbnails — CPU-bound, keep narrow.
celery -A "$APP" worker -Q media,default -c "${WEESPAS_CELERY_MEDIA_CONCURRENCY:-2}" -n media@%h --loglevel="$LOGLEVEL" &
pids+=($!)

# Catch-all for the `default` queue and anything the router missed.
# Combined with media above so the legacy image tasks (default queue in older
# code) still get picked up during the rollout phase.

# Shutdown. SIGTERM / SIGINT to this script is passed to every pool as SIGTERM (Celery's warm shutdown:
# running tasks finish, prefetched messages go back to the queue), and the script exits once all of
# them have. One pool exiting on its own (e.g. refusing to start: core/celery_app.py worker_init)
# stops the others and the script exits with that pool's status, so the supervisor sees the failure.
# Until 2026-12-06 this was a bare `wait`: a SIGTERM killed only this shell and left all four pools
# running as orphans, and a pool that died went unnoticed (found by dev/e2e/celery_worker_check.py).
stopping=0
stop_pools() { stopping=1; kill -TERM "${pids[@]}" 2>/dev/null || true; }
trap stop_pools TERM INT
status=0
wait -n || status=$?
if [ "$stopping" = 0 ]; then
  echo "run_workers.sh: a worker pool exited (status $status); stopping the others" >&2
  stop_pools
  stopping=2
fi
for pid in "${pids[@]}"; do
  while kill -0 "$pid" 2>/dev/null; do wait "$pid" || true; done
done
[ "$stopping" = 1 ] && exit 0
[ "$status" -ne 0 ] || status=1       # a pool that stopped by itself is a failure of the set
exit "$status"
