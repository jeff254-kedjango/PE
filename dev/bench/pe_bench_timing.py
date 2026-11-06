"""Benchmark-only ASGI wrapper: server-side timing for any of the services, at any commit.

    BENCH_INNER_APP=PE.weespas.main:app  uvicorn pe_bench_timing:app ...

Loaded ONLY by dev/bench/product_bench.py (this directory on PYTHONPATH). It changes nothing the
application decides; it observes, per request, and reports in a `Server-Timing` response header:

  app    time from the request reaching the application to the response start (server-side
         processing — excludes the client and the network; includes queueing for the threadpool)
  db     time inside SQLAlchemy cursor executions, and `dbq` the statement count
  pool   time waiting in SQLAlchemy QueuePool checkouts (a new connection's connect included)
  authz  time in HTTP calls to the session authority (/internal/auth/*) — commerce / InSAR
  ext    time in other outbound HTTP calls
  redis  time in Redis commands, and `rq` their count (pre-M3 commerce / InSAR decided here)
  tp     threadpool tokens in use when the request arrived (of the default 40)

It is the same file for every commit benchmarked, so a historical tree is measured exactly like
the current one. Never deploy it: it exists to make the benchmark's numbers attributable.
"""
from __future__ import annotations

import contextvars
import importlib
import os
import time

_m: contextvars.ContextVar = contextvars.ContextVar("pe_bench_metrics", default=None)


def _add(key: str, dt: float, count_key: str | None = None) -> None:
    m = _m.get()
    if m is not None:
        m[key] = m.get(key, 0.0) + dt
        if count_key:
            m[count_key] = m.get(count_key, 0) + 1


def _patch_sqlalchemy() -> None:
    try:
        from sqlalchemy import event
        from sqlalchemy.engine import Engine
        from sqlalchemy.pool import QueuePool
    except ImportError:
        return

    @event.listens_for(Engine, "before_cursor_execute")
    def _before(conn, cursor, statement, params, context, executemany):
        conn.info.setdefault("pe_bench_t0", []).append(time.perf_counter())

    @event.listens_for(Engine, "after_cursor_execute")
    def _after(conn, cursor, statement, params, context, executemany):
        stack = conn.info.get("pe_bench_t0")
        if stack:
            _add("db", time.perf_counter() - stack.pop(), "dbq")

    @event.listens_for(Engine, "handle_error")
    def _error(ctx):
        stack = ctx.connection.info.get("pe_bench_t0") if ctx.connection is not None else None
        if stack:
            _add("db", time.perf_counter() - stack.pop(), "dbq")

    orig = QueuePool._do_get

    def _do_get(self):
        t0 = time.perf_counter()
        try:
            return orig(self)
        finally:
            _add("pool", time.perf_counter() - t0, "poolq")
    QueuePool._do_get = _do_get


def _patch_httpx() -> None:
    try:
        import httpx
    except ImportError:
        return
    orig = httpx.Client.send

    def send(self, request, *a, **kw):
        t0 = time.perf_counter()
        try:
            return orig(self, request, *a, **kw)
        finally:
            key = "authz" if "/internal/auth/" in request.url.path else "ext"
            _add(key, time.perf_counter() - t0, key + "q")
    httpx.Client.send = send


def _patch_redis() -> None:
    try:
        import redis.client
    except ImportError:
        return
    orig = redis.client.Redis.execute_command

    def execute_command(self, *a, **kw):
        t0 = time.perf_counter()
        try:
            return orig(self, *a, **kw)
        finally:
            _add("redis", time.perf_counter() - t0, "rq")
    redis.client.Redis.execute_command = execute_command


_patch_sqlalchemy()
_patch_httpx()
_patch_redis()

_mod, _, _attr = os.environ["BENCH_INNER_APP"].partition(":")
_inner = getattr(importlib.import_module(_mod), _attr)


def _tp_in_use() -> int:
    try:
        import anyio.to_thread
        return int(anyio.to_thread.current_default_thread_limiter().borrowed_tokens)
    except Exception:
        return -1


async def app(scope, receive, send):
    if scope["type"] != "http":
        return await _inner(scope, receive, send)
    m: dict = {"tp": _tp_in_use()}
    token = _m.set(m)
    t0 = time.perf_counter()

    async def _send(message):
        if message["type"] == "http.response.start":
            m["app"] = time.perf_counter() - t0
            parts = [f"app;dur={m['app'] * 1000:.3f}", f"tp;desc={m['tp']}"]
            for k in ("db", "pool", "authz", "ext", "redis"):
                if k in m:
                    parts.append(f"{k};dur={m[k] * 1000:.3f}")
            for k in ("dbq", "poolq", "authzq", "extq", "rq"):
                if k in m:
                    parts.append(f"{k};desc={m[k]}")
            headers = list(message.get("headers", []))
            headers.append((b"server-timing", ", ".join(parts).encode()))
            message = {**message, "headers": headers}
        await send(message)
    try:
        await _inner(scope, receive, _send)
    finally:
        _m.reset(token)
