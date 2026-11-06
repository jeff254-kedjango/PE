"""The DuckDB data routes run in the threadpool, not on the event loop.

Their queries are synchronous. As `async def` handlers they ran ON the event loop, so one query
stalled every other request of the worker — including requests only waiting for the session
authority (dev/bench/RESULTS.md: a viewport of buildings is tens of ms). Here a query is made
deliberately slow (0.6 s, blocking, as a real query blocks) and /health — a coroutine on the same
loop — must still answer at once.
"""
from __future__ import annotations

import inspect
import threading
import time

import pytest

DATA_ROUTES = ("list_aois", "buildings_in_bbox", "buildings_at_date", "building_timeseries", "risk_summary")


def test_the_data_handlers_are_not_coroutines():
    import app.main as main
    for name in DATA_ROUTES:
        assert not inspect.iscoroutinefunction(getattr(main, name)), name


class _SlowCursor:
    def __init__(self, cur, delay):
        self._cur, self._delay = cur, delay

    def execute(self, *a, **kw):
        time.sleep(self._delay)                  # blocks its thread, like a DuckDB query does
        self._cur.execute(*a, **kw)
        return self._cur

    def __getattr__(self, name):
        return getattr(self._cur, name)


@pytest.mark.parametrize("path", ["/aois", "/risk-summary?aoi=huruma"])
def test_a_slow_query_does_not_stall_the_event_loop(public_app, monkeypatch, path):
    import app.main as main
    real = main.db.cursor
    monkeypatch.setattr(main.db, "cursor", lambda: _SlowCursor(real(), 0.6))
    done = {}

    def slow():
        t0 = time.monotonic()
        done["status"] = public_app.get(path).status_code
        done["slow_s"] = time.monotonic() - t0
    t = threading.Thread(target=slow)
    t.start()
    time.sleep(0.15)                             # the slow query is now running
    t0 = time.monotonic()
    assert public_app.get("/health").status_code == 200
    health_s = time.monotonic() - t0
    t.join(10)
    assert done["status"] == 200 and done["slow_s"] >= 0.6
    assert health_s < 0.3, f"/health waited {health_s:.2f}s behind a data query"
