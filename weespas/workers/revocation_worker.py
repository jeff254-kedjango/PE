"""The revocation propagation worker (services/revocation_outbox.py; runbook: SECURITY.md §11.11).

One cycle, every `revocation_worker_interval_s`:

  1. heartbeat (auth_revocation_workers) — the health endpoint counts live workers by it
  2. drain: claim due outbox events (lease) and publish them to the shared store
  3. verify the store and refresh the checkpoint — or recover the store (new incarnation +
     replay) when it lost data; withhold the checkpoint while an event is overdue
  4. now and then: clean up events past the retention window

It runs as a daemon thread in every API process (settings.revocation_worker_enabled, the
default) and/or standalone:

    python -m PE.weespas.workers.revocation_worker            # until SIGTERM / SIGINT
    python -m PE.weespas.workers.revocation_worker --once     # one cycle, exit 0/1

Any number may run at once (row leases, SKIP LOCKED, a row lock for recovery). Nothing is lost
if one stops at any instant: claimed events are re-claimed when their lease expires, and a
publish whose acknowledgement was lost is simply published again (idempotent). Infrastructure
errors never kill the loop: it logs, records the error in its heartbeat, and backs off
(capped, jittered) instead of spinning.
"""
from __future__ import annotations

import argparse
import logging
import random
import signal
import threading
import time
from datetime import datetime, timezone

from PE.weespas.core.config import settings

logger = logging.getLogger(__name__)

_CLEANUP_EVERY = 300   # cycles


def run_cycle(SessionLocal, worker_id: str, *, started_at=None, cycle_no: int = 0) -> dict:
    """One full cycle. Raises on infrastructure failure (caller backs off)."""
    from PE.weespas.services import revocation_outbox as outbox
    db = SessionLocal()
    try:
        drained = outbox.drain_once(db, worker_id)
        check = outbox.verify_and_checkpoint(db, worker_id=worker_id)
        if cycle_no % _CLEANUP_EVERY == 0:
            outbox.cleanup(db)
        ok = check.status in ("verified", "recovered")
        outbox.heartbeat(db, worker_id, ok=ok and drained.failed == 0,
                         error=None if ok else f"store {check.status}: {check.detail}",
                         published=drained.published, started_at=started_at)
        return {"claimed": drained.claimed, "published": drained.published,
                "failed": drained.failed, "store": check.status, "checkpoint": check.checkpoint}
    finally:
        db.close()


class RevocationWorker(threading.Thread):
    def __init__(self, SessionLocal=None, *, interval_s: float | None = None, worker_id: str | None = None):
        super().__init__(name="revocation-worker", daemon=True)
        from PE.weespas.services import revocation_outbox as outbox
        if SessionLocal is None:
            from PE.weespas.core.database import SessionLocal as _SL
            SessionLocal = _SL
        self.SessionLocal = SessionLocal
        self.interval_s = float(interval_s if interval_s is not None else settings.revocation_worker_interval_s)
        self.worker_id = worker_id or outbox.new_worker_id("api" if __name__ != "__main__" else "standalone")
        self.started_at = datetime.now(timezone.utc)
        self._stop_event = threading.Event()
        self.last_result: dict | None = None

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        if self.is_alive():
            self.join(timeout)

    def run(self) -> None:
        logger.info("revocation_worker.started worker_id=%s interval_s=%s", self.worker_id, self.interval_s)
        failures, cycle = 0, 0
        while not self._stop_event.is_set():
            try:
                self.last_result = run_cycle(self.SessionLocal, self.worker_id,
                                             started_at=self.started_at, cycle_no=cycle)
                failures = 0
                delay = self.interval_s
            except Exception as exc:   # DB down, store down, anything: never die, never spin
                failures += 1
                # Capped low on purpose: when the store / database is back, pending revocations
                # must go out within seconds (each attempt is cheap and logged).
                cap = float(settings.revocation_worker_max_backoff_s)
                delay = min(cap, self.interval_s * (2 ** min(failures, 5))) * random.uniform(0.5, 1.0)
                logger.error("revocation_worker.cycle_failed worker_id=%s consecutive=%s err=%s: %s "
                             "next_try_s=%.1f", self.worker_id, failures, type(exc).__name__,
                             str(exc)[:200], delay)
                self._record_failure(exc)
            cycle += 1
            self._stop_event.wait(delay)
        logger.info("revocation_worker.stopped worker_id=%s", self.worker_id)

    def _record_failure(self, exc: Exception) -> None:
        from PE.weespas.services import revocation_outbox as outbox
        try:
            db = self.SessionLocal()
            try:
                outbox.heartbeat(db, self.worker_id, ok=False,
                                 error=f"{type(exc).__name__}: {exc}", started_at=self.started_at)
            finally:
                db.close()
        except Exception:
            pass   # the database itself is down: the stale heartbeat says so


_in_process: RevocationWorker | None = None


def start_in_process() -> RevocationWorker | None:
    """Called at API startup. One worker thread per process."""
    global _in_process
    if not settings.revocation_worker_enabled:
        logger.warning("revocation_worker.disabled — revocations stay pending (and commerce / InSAR "
                       "fail closed) unless a standalone worker runs")
        return None
    if _in_process is None or not _in_process.is_alive():
        _in_process = RevocationWorker()
        _in_process.start()
    return _in_process


def stop_in_process() -> None:
    global _in_process
    if _in_process is not None:
        _in_process.stop()
        _in_process = None


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--once", action="store_true", help="run one cycle and exit (0 = store verified)")
    p.add_argument("--interval", type=float, default=None)
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    from PE.weespas.core.database import SessionLocal
    from PE.weespas.services import revocation_outbox as outbox
    if args.once:
        try:
            res = run_cycle(SessionLocal, outbox.new_worker_id("once"))
        except Exception as exc:
            logger.error("revocation_worker.once_failed err=%s: %s", type(exc).__name__, exc)
            return 1
        print(res)
        return 0 if res["store"] in ("verified", "recovered") and res["failed"] == 0 else 1
    worker = RevocationWorker(SessionLocal, interval_s=args.interval, worker_id=outbox.new_worker_id("standalone"))
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    worker.start()
    while not stop.is_set() and worker.is_alive():
        stop.wait(1.0)
    worker.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
