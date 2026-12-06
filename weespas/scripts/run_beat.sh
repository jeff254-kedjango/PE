#!/usr/bin/env bash
# Run the Celery Beat scheduler with a Redis leader-lease.
#
# Why the lease: Beat is single-leader-by-design. Running it twice double-fires
# every aggregation. In multi-replica deployments, this wrapper makes losing
# replicas wait until the current leader's lease expires (see
# services/celery_helpers.py:acquire_beat_lease).
#
# Schedule file lives outside the deploy unit so a redeploy doesn't blow away
# the last-fire timestamps and trigger every task on startup.

set -euo pipefail

# Package is imported as PE.weespas.* — load the app by its full path and put the
# repo root (parent of PE/) on PYTHONPATH so it resolves. (See run_workers.sh.)
WEESPAS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
REPO_ROOT="$(cd "$WEESPAS_DIR/../.." && pwd)"
export PYTHONPATH="$REPO_ROOT${PYTHONPATH:+:$PYTHONPATH}"
cd "$WEESPAS_DIR"

SCHEDULE_FILE=${BEAT_SCHEDULE_FILE:-/var/lib/celery/beat-schedule}
PIDFILE=${BEAT_PIDFILE:-/tmp/celerybeat.pid}
LOGLEVEL=${LOGLEVEL:-info}

mkdir -p "$(dirname "$SCHEDULE_FILE")"

# Acquire-or-wait, then run beat IN THE SAME PROCESS as the thread that renews the lease
# (scripts/beat_leader.py). In dev we usually run a single Beat so it leads at once; in prod
# replicas idle until the leader's lease lapses. (Until 2026-12-06 a separate `python -` process
# took the lease and then exited before `exec celery beat`: nothing renewed it, so after 60 s a
# standby replica started a second beat.)
exec python -m PE.weespas.scripts.beat_leader \
    -s "$SCHEDULE_FILE" \
    --pidfile="$PIDFILE" \
    --loglevel="$LOGLEVEL"
