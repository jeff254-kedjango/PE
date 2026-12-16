"""The OPT-IN storefront browsing simulator — off by default, never started by --apply, bounded, cleanly stoppable.

It reuses the platform's own visitor telemetry: ``POST /api/v1/shops/{shop_id}/heartbeat`` (routers/shop_views.py →
services/shop_views.record_heartbeat), the event the storefront page sends every few seconds and that the Viewing
Card, the view history and the trending signals read. No parallel event system, no new table, no raw SQL.

Synthetic identification: every heartbeat's ``session_id`` starts with ``pe-demo-sim-`` (the platform's visitor
session id is an opaque client string — the same convention as the viewer demo's ``demo-viewer-``); a signed-in
visitor is always a synthetic demo customer account; only demo shops (deterministic demo ids) are visited.

Bounded retention: a ``shop_view_events`` row is one (shop, session, viewer) visit, refreshed in place by later
heartbeats. The simulator draws session ids from a FIXED pool (``--sessions`` per shop, default 3), so however long it
runs it occupies at most shops × sessions × 2 rows (anonymous + signed-in). A row stops being "live" 60 s after its
last heartbeat (LIVE_WINDOW_SECONDS); the API offers no deletion and the seeder writes no SQL, so the bounded rows
stay as history — recognisable by the prefix.

Start / stop: ``--simulate-browsing --duration S`` runs for at most S seconds (≤ 3600) with ``--concurrency`` threads
(≤ 8) at ``--rate`` heartbeats per second in total (≤ 50); SIGINT / SIGTERM stops it at the next heartbeat.
"""
from __future__ import annotations

import signal
import threading
import time

from PE.dev.seed import ids

SESSION_PREFIX = "pe-demo-sim-"
MAX_DURATION, MAX_CONCURRENCY, MAX_RATE = 3600, 8, 50.0


def run(run_obj, *, duration: float, concurrency: int, rate: float, sessions: int = 3, shops: int = 50,
        log=print) -> dict:
    if not 0 < duration <= MAX_DURATION:
        raise ValueError(f"--duration must be 1..{MAX_DURATION} s")
    if not 1 <= concurrency <= MAX_CONCURRENCY:
        raise ValueError(f"--concurrency must be 1..{MAX_CONCURRENCY}")
    if not 0 < rate <= MAX_RATE:
        raise ValueError(f"--rate must be in (0, {MAX_RATE}]")
    L = run_obj.layout
    targets = [run_obj.shop_id(*L.shop_of(g)) for g in range(min(shops, L.shops))]
    customers = L.accounts.get("customer", 0)
    if not targets:
        return {"status": "nothing to visit (no demo shop locations planned)", "heartbeats": 0}
    stop = threading.Event()
    counts = {"ok": 0, "refused": 0, "errors": 0, "by_status": {}}
    lock = threading.Lock()

    def on_signal(_sig, _frm):
        stop.set()
    previous = {s: signal.signal(s, on_signal) for s in (signal.SIGINT, signal.SIGTERM)}
    interval = concurrency / rate
    deadline = time.monotonic() + duration

    def worker(w: int):
        from fastapi.testclient import TestClient
        client = TestClient(run_obj.app.app, raise_server_exceptions=False)
        k = 0
        while not stop.is_set() and time.monotonic() < deadline:
            t0 = time.monotonic()
            h = ids._h("browse", w, k)
            shop = targets[h % len(targets)]
            session = f"{SESSION_PREFIX}{h % len(targets)}-{(h >> 16) % sessions}"
            headers = {}
            if customers and (h >> 32) % 2:
                c = (h >> 33) % customers
                headers["Authorization"] = f"Bearer {run_obj.app.token(ids.account_id('customer', c))}"
            try:
                r = client.post(f"/api/v1/shops/{shop}/heartbeat", json={"session_id": session}, headers=headers)
                with lock:
                    counts["by_status"][r.status_code] = counts["by_status"].get(r.status_code, 0) + 1
                    counts["ok" if r.status_code == 200 else "refused"] += 1
            except Exception:                           # noqa: BLE001 — counted, the simulator keeps its pace
                with lock:
                    counts["errors"] += 1
            k += 1
            stop.wait(max(0.0, interval - (time.monotonic() - t0)))

    started = time.monotonic()
    threads = [threading.Thread(target=worker, args=(w,), daemon=True, name=f"pe-sim-{w}") for w in range(concurrency)]
    for t in threads:
        t.start()
    try:
        for t in threads:
            t.join()
    finally:
        for s, h in previous.items():
            signal.signal(s, h)
    out = {"status": "stopped" if stop.is_set() else "completed", "seconds": round(time.monotonic() - started, 1),
           "heartbeats": counts["ok"], "refused": counts["refused"], "errors": counts["errors"],
           "by_status": {str(k): v for k, v in counts["by_status"].items()}, "shops_visited_pool": len(targets),
           "session_pool_per_shop": sessions, "max_rows_bound": len(targets) * sessions * 2,
           "session_prefix": SESSION_PREFIX}
    log(f"browsing: {out}")
    return out
