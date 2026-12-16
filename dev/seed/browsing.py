"""The OPT-IN storefront browsing simulator — off by default, never started by --apply, bounded, self-cleaning.

It reuses the platform's own visitor telemetry: ``POST /api/v1/shops/{shop_id}/heartbeat`` (routers/shop_views.py →
services/shop_views.record_heartbeat), the event the storefront page sends every few seconds and that the Viewing
Card, the view history and the trending signals read. No parallel event system, no raw SQL on the write path.

A FIXED, DURABLE POOL of synthetic visits. Visited shops are seeded shops spread over the three counties
(``--shops`` in total, an equal share per county, evenly spaced through each county's shops). Each shop has
``--sessions`` synthetic sessions ``pe-demo-sim-<shop index>-<k>``; each session is either anonymous or ONE fixed
synthetic customer (deterministic). A ``shop_view_events`` row is one (shop, session, viewer) visit, refreshed in place
by later heartbeats, so the simulator occupies at most shops × sessions rows however long it runs. Every row's id is
deterministic (the in-process id hook: operation ``view:<shop>:<session>:<viewer>``), and BEFORE the first heartbeat
the whole pool is registered in ``synthetic_provenance`` (kinds 'browsing_session' and 'view_event') through the
migration credential (devdata.py).

RETENTION. ``--retain-seconds`` (default 3600): at the start and at the end of a run, and with ``--simulator-cleanup``
alone, devdata.cleanup_simulator_views deletes (bounded per call) simulator rows not refreshed for that long — a row
qualifies only with the simulator prefix AND both provenance records AND the database's disposable marker, checked by
the database in the DELETE itself. A genuine viewer's row (no provenance) is never touched. The deletion runs through
the migration credential of a DISPOSABLE database only (the runtime role has no delete policy on the table); it is
refused in production (safety / devdata) and by the marker condition.

Start / stop: ``--simulate-browsing --duration S`` runs for at most S seconds (≤ 3600) with ``--concurrency`` threads
(≤ 8, each with its own client) at ``--rate`` heartbeats per second in total (≤ 50); SIGINT / SIGTERM stops it.
"""
from __future__ import annotations

import signal
import threading
import time

from PE.dev.seed import ids
from PE.dev.seed.config import COUNTIES

SESSION_PREFIX = "pe-demo-sim-"
MAX_DURATION, MAX_CONCURRENCY, MAX_RATE = 3600, 8, 50.0
CLEANUP_BATCH = 5000


def pool(layout, *, shops: int, sessions: int) -> list:
    """[(shop index g, county, session id, viewer uuid or None)] — the simulator's whole, fixed pool."""
    from PE.dev.seed.commerce import shop_id
    by_county = {c: [] for c in COUNTIES}
    for g in range(layout.shops):
        by_county[layout.shop_county(g)].append(g)
    present = [c for c in COUNTIES if by_county[c]]
    if not present:
        return []
    per = max(1, shops // len(present))
    customers = layout.accounts.get("customer", 0)
    out = []
    for c in present:
        gs = by_county[c]
        step = max(1, len(gs) // per)
        for g in gs[::step][:per]:
            for k in range(sessions):
                h = ids._h("browse-session", g, k)
                viewer = ids.account_id("customer", (h >> 1) % customers) if customers and h % 2 else None
                out.append((g, c, shop_id(*layout.shop_of(g)), f"{SESSION_PREFIX}{g}-{k}", viewer))
    return out


def view_op(sid: str, session: str, viewer) -> str:
    return f"view:{sid}:{session}:{viewer or ''}"


def view_id(sid: str, session: str, viewer) -> str:
    return ids.entity_id(view_op(sid, session, viewer), "shop_view_events")


def register(dev, visits) -> dict:
    sessions = dev.provenance("browsing_session", sorted({v[3] for v in visits}))
    events = dev.provenance("view_event", [view_id(v[2], v[3], v[4]) for v in visits])
    return {"browsing_session_rows_inserted": sessions, "view_event_rows_inserted": events}


def cleanup(dev, retain_seconds: float, max_rows: int = 100_000) -> int:
    n = 0
    while n < max_rows:
        k = dev.cleanup_simulator_views(prefix=SESSION_PREFIX, older_than_s=retain_seconds,
                                        limit=min(CLEANUP_BATCH, max_rows - n))
        n += k
        if k == 0:
            break
    return n


def run(run_obj, *, duration: float, concurrency: int, rate: float, sessions: int = 3, shops: int = 60,
        retain_seconds: float = 3600.0, log=print) -> dict:
    if not 0 < duration <= MAX_DURATION:
        raise ValueError(f"--duration must be 1..{MAX_DURATION} s")
    if not 1 <= concurrency <= MAX_CONCURRENCY:
        raise ValueError(f"--concurrency must be 1..{MAX_CONCURRENCY}")
    if not 0 < rate <= MAX_RATE:
        raise ValueError(f"--rate must be in (0, {MAX_RATE}]")
    if not 1 <= sessions <= 20 or not 1 <= shops <= 3000:
        raise ValueError("--sessions must be 1..20 and --shops 1..3000")
    visits = pool(run_obj.layout, shops=shops, sessions=sessions)
    if not visits:
        return {"status": "nothing to visit (no demo shop locations planned)", "heartbeats": 0}
    dev = run_obj.dev
    registered = register(dev, visits)
    cleaned_before = cleanup(dev, retain_seconds)
    stop = threading.Event()
    counts = {"ok": 0, "refused": 0, "errors": 0, "by_status": {}, "by_county": {c: 0 for c in COUNTIES}}
    lock = threading.Lock()

    def on_signal(_sig, _frm):
        stop.set()
    previous = {}
    if threading.current_thread() is threading.main_thread():
        previous = {s: signal.signal(s, on_signal) for s in (signal.SIGINT, signal.SIGTERM)}
    interval = concurrency / rate
    deadline = time.monotonic() + duration
    app = run_obj.app

    def worker(w: int):
        client = app.new_client()
        k = 0
        while not stop.is_set() and time.monotonic() < deadline:
            t0 = time.monotonic()
            _g, county, sid, session, viewer = visits[ids._h("browse", w, k) % len(visits)]
            try:
                st, _body = app.call("POST", f"/shops/{sid}/heartbeat", viewer, op=view_op(sid, session, viewer),
                                     json={"session_id": session}, client=client)
                with lock:
                    counts["by_status"][st] = counts["by_status"].get(st, 0) + 1
                    counts["ok" if st == 200 else "refused"] += 1
                    if st == 200:
                        counts["by_county"][county] += 1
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
    cleaned_after = cleanup(dev, retain_seconds)
    out = {"status": "stopped" if stop.is_set() else "completed", "seconds": round(time.monotonic() - started, 1),
           "heartbeats": counts["ok"], "refused": counts["refused"], "errors": counts["errors"],
           "by_status": {str(k): v for k, v in counts["by_status"].items()},
           "heartbeats_by_county": counts["by_county"],
           "shops_visited_pool": len({v[0] for v in visits}), "session_pool": len(visits),
           "max_rows_bound": len(visits), "session_prefix": SESSION_PREFIX, "provenance": registered,
           "retain_seconds": retain_seconds, "cleaned_before": cleaned_before, "cleaned_after": cleaned_after}
    log(f"browsing: {out}")
    return out
