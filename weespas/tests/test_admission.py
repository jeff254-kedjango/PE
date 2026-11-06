"""Admission control (middleware/admission.py): bounded requests in flight, a fast 503 beyond.

Without it an overloaded worker queues every excess request past the clients' timeouts and
goodput collapses (dev/bench/RESULTS.md). Pinned here: requests within the bound are served; the
next one waits at most the configured time and is answered 503 + Retry-After; health is never
shed; and a slot is always given back — after any burst, the worker serves normally again.
"""
from __future__ import annotations

import asyncio
import time

import httpx

from PE.weespas.middleware.admission import AdmissionLimit


async def _slow_app(scope, receive, send):
    await asyncio.sleep(0.3 if scope["path"] == "/slow" else 0)
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


def _run(coro):
    return asyncio.run(coro)


def test_within_the_bound_everything_is_served():
    mw = AdmissionLimit(_slow_app, max_inflight=4, max_wait_s=0.05)

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mw), base_url="http://t") as c:
            return [r.status_code for r in await asyncio.gather(*(c.get("/slow") for _ in range(4)))]
    assert _run(go()) == [200] * 4 and mw.shed == 0 and mw.inflight == 0


def test_beyond_the_bound_a_prompt_503_with_retry_after_and_health_is_never_shed():
    mw = AdmissionLimit(_slow_app, max_inflight=2, max_wait_s=0.05)

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mw), base_url="http://t") as c:
            slow = [asyncio.create_task(c.get("/slow")) for _ in range(2)]
            await asyncio.sleep(0.02)                       # both slots now taken
            t0 = time.monotonic()
            extra = await c.get("/slow")
            waited = time.monotonic() - t0
            health = await c.get("/health/authority")
            done = await asyncio.gather(*slow)
            return extra, waited, health.status_code, [r.status_code for r in done]
    extra, waited, health, done = _run(go())
    assert extra.status_code == 503 and extra.headers["retry-after"] == "1"
    assert extra.json()["detail"]["code"] == "overloaded"
    assert waited < 0.25                                    # the wait bound, not the slow request
    assert health == 200 and done == [200, 200]
    assert mw.shed == 1 and mw.inflight == 0


def test_a_burst_never_leaks_a_slot():
    mw = AdmissionLimit(_slow_app, max_inflight=3, max_wait_s=0.02)

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mw), base_url="http://t") as c:
            burst = await asyncio.gather(*(c.get("/slow") for _ in range(30)))
            after = await asyncio.gather(*(c.get("/slow") for _ in range(3)))
            return [r.status_code for r in burst], [r.status_code for r in after]
    burst, after = _run(go())
    assert burst.count(200) == 3 and burst.count(503) == 27
    assert after == [200, 200, 200] and mw.inflight == 0      # every slot came back


def test_zero_switches_it_off():
    mw = AdmissionLimit(_slow_app, max_inflight=0, max_wait_s=0.0)

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mw), base_url="http://t") as c:
            return [r.status_code for r in await asyncio.gather(*(c.get("/slow") for _ in range(10)))]
    assert _run(go()) == [200] * 10
