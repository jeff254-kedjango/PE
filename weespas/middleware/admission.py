"""Admission control: a bounded number of requests in the application per worker; beyond it, a fast
503 instead of an unbounded queue.

Without it, a worker offered more than it can serve queues every excess request — in the
threadpool, in pool-checkout waits — until latency passes the clients' timeouts; it then spends its
CPU on requests nobody is waiting for any more, and goodput collapses (measured on the dev host at
1.45× its saturation throughput: ~12 % of requests still served; dev/bench/RESULTS.md). With a
bound, the requests it admits keep their latency and the rest are told at once to come back
(`Retry-After`).

A refused request has done nothing — no database, no session decision — so shedding never admits
anything: on the authority (`/internal/auth/introspect`) it is a 503, which commerce / InSAR turn
into their own fail-closed 503. Health endpoints are exempt (probes must see the worker).

The count is touched only on the event loop's thread, so it needs no lock; a request that finds no
slot re-checks every few ms until its wait runs out (no semaphore: a timed-out acquire can leak a
permit on Python 3.10, and a leaked permit here would shed everything, eventually).
"""
from __future__ import annotations

import asyncio
import json

_BODY = json.dumps({"detail": {"code": "overloaded",
                               "message": "We're very busy right now. Please try again in a moment."}}).encode()
_POLL_S = 0.005


class AdmissionLimit:
    def __init__(self, app, *, max_inflight: int, max_wait_s: float, exempt: tuple[str, ...] = ("/health",)):
        self.app, self.max_inflight, self.max_wait_s, self.exempt = app, int(max_inflight), float(max_wait_s), exempt
        self.inflight = 0
        self.shed = 0

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or self.max_inflight <= 0 or scope["path"].startswith(self.exempt):
            return await self.app(scope, receive, send)
        if self.inflight >= self.max_inflight:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + self.max_wait_s
            while self.inflight >= self.max_inflight:
                if loop.time() >= deadline:
                    self.shed += 1
                    await send({"type": "http.response.start", "status": 503,
                                "headers": [(b"content-type", b"application/json"), (b"retry-after", b"1"),
                                            (b"content-length", str(len(_BODY)).encode())]})
                    await send({"type": "http.response.body", "body": _BODY})
                    return
                await asyncio.sleep(_POLL_S)
        self.inflight += 1
        try:
            await self.app(scope, receive, send)
        finally:
            self.inflight -= 1
