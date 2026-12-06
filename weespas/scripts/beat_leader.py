"""Celery beat behind the Redis leader lease — the process scripts/run_beat.sh runs.

    python -m PE.weespas.scripts.beat_leader -s <schedule file> --pidfile=<file> --loglevel=info

Beat is single-leader by design: two running beats fire every schedule entry twice. The lease
(services/celery_helpers.acquire_beat_lease / renew_beat_lease: a Redis key with a 60 s TTL) is taken
before beat starts and renewed every 30 s by a thread of THE PROCESS THAT RUNS BEAT, so the lease lives
exactly as long as this beat does: a standby replica waits until it lapses, and a leader that cannot
renew exits (its supervisor restarts it as a standby).

Until 2026-12-06 run_beat.sh took the lease in a separate `python -` process, started the renewal thread
there and then exec'd `celery beat`: the thread died with that process, the lease expired 60 s later and a
standby replica took it and started a second beat (found with real processes:
dev/e2e/celery_worker_check.py, M7 §12).
"""
from __future__ import annotations

import os
import sys
import threading
import time

RETRY_S = 15        # a standby re-tries for the lease this often
RENEW_S = 30        # must stay below the lease TTL (celery_helpers._BEAT_LEASE_TTL = 60 s)


def wait_for_leadership(acquire, *, sleep=time.sleep, out=print) -> None:
    while not acquire():
        out(f"BEAT: another replica holds the lease, retrying in {RETRY_S}s", flush=True)
        sleep(RETRY_S)
    out("BEAT: leadership acquired", flush=True)


def keep_leadership(renew, *, sleep=time.sleep, exit_=os._exit, out=print) -> None:
    while True:
        sleep(RENEW_S)
        if not renew():
            out("BEAT: lost leadership lease, exiting", flush=True)
            exit_(1)


def main(argv: list[str] | None = None) -> int:
    from PE.weespas.services.celery_helpers import acquire_beat_lease, renew_beat_lease

    wait_for_leadership(acquire_beat_lease)
    threading.Thread(target=keep_leadership, args=(renew_beat_lease,), name="beat-lease", daemon=True).start()
    from PE.weespas.core.celery_app import celery_app
    return celery_app.start(["beat", *(sys.argv[1:] if argv is None else argv)]) or 0


if __name__ == "__main__":
    raise SystemExit(main())
