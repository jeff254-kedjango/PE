"""A/B cost of the request-correlation / metrics middleware (ops/observability.py RequestContext +
core/metrics.py) on the Weespas request path — the one piece of the Production Readiness Baseline
that runs on every request (dev/bench/RESULTS.md, "Production Readiness Baseline").

    weespas venv:  APP_ENV=test DATABASE_URL=sqlite:///… SECRET_KEY=… \\
                   python dev/bench/observability_overhead.py --ops 2000 --reps 3

ONE process, ONE app object, the SAME database and token: variant B is the app as shipped, variant A
the identical app with RequestContext removed from its middleware list (the stack is rebuilt — no
setting, nothing deployable). Requests go through the full ASGI stack in-process (httpx ASGITransport:
no sockets, so the network is not part of the difference). Runs are interleaved A B A B … to spread
any drift of the host over both variants. Per run: --ops measured requests after 200 warm-up ones.

  /health            the cheapest route: the overhead at its largest RELATIVE size
  /api/v1/auth/me    an authenticated route: session-authority decision on the database, user load

Concurrency 1 (latency) and 8 (throughput, asyncio) — 8 stays under the admission limit (12 in flight
per worker), which otherwise sheds requests as 503 in both variants alike. Reported per variant:
median and P95 latency (ms), throughput (req/s), errors (non-2xx). Plus `--micro`: the middleware's
OWN cost — RequestContext around a no-op ASGI app vs the no-op app, the access record formatted as
JSON (JsonFormatter + both filters) into /dev/null as in production — in µs per request.
JSON on stdout.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import time


def _apps():
    import PE.weespas.main as m
    from starlette.middleware import Middleware  # noqa: F401  (type of user_middleware entries)

    from PE.ops.observability import RequestContext
    shipped = m.app
    shipped.middleware_stack = shipped.build_middleware_stack()
    from fastapi import FastAPI
    bare = FastAPI()
    bare.router = shipped.router                                  # same routes, same dependencies
    bare.exception_handlers = dict(shipped.exception_handlers)
    bare.user_middleware = [mw for mw in shipped.user_middleware if mw.cls is not RequestContext]
    bare.middleware_stack = bare.build_middleware_stack()
    if len(bare.user_middleware) != len(shipped.user_middleware) - 1:
        raise SystemExit("RequestContext not found in the shipped middleware list: nothing to compare")
    return {"A_without": bare, "B_with": shipped}


def _seed_token() -> str:
    from datetime import datetime, timezone

    from PE.weespas.core.database import SessionLocal, create_tables
    from PE.weespas.models.user import User
    from PE.weespas.services import session_service
    from PE.weespas.services.auth_service import create_access_token
    create_tables()
    with SessionLocal() as db:
        u = User(id="bench-user", name="Bench", email="bench@example.com", phone="+254700009999",
                 hashed_password="$2b$12$" + "x" * 53, phone_verified_at=datetime.now(timezone.utc))
        db.merge(u)
        db.commit()
        sess = session_service.create_session(db, "bench-user", user_agent="bench")
    return create_access_token("bench-user", epoch=0, sid=sess.id)


async def _run(app, path, headers, ops, conc):
    import httpx
    lat, errors = [], 0
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://bench") as c:
        for _ in range(200):
            await c.get(path, headers=headers)
        q = list(range(ops))

        async def worker():
            nonlocal errors
            while q:
                q.pop()
                t = time.perf_counter()
                r = await c.get(path, headers=headers)
                lat.append((time.perf_counter() - t) * 1000)
                if r.status_code >= 300:
                    errors += 1
        t0 = time.perf_counter()
        await asyncio.gather(*(worker() for _ in range(conc)))
        wall = time.perf_counter() - t0
    lat.sort()
    return {"median_ms": round(statistics.median(lat), 4), "p95_ms": round(lat[int(0.95 * len(lat)) - 1], 4),
            "rps": round(len(lat) / wall, 1), "errors": errors, "n": len(lat)}


def micro(n: int, reps: int) -> dict:
    """µs added per request by RequestContext (+ metrics hook + one JSON access record to /dev/null)."""
    import logging

    from PE.ops import observability as obs
    from PE.weespas.core import metrics

    async def noop(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    class _Route:
        path = "/health"

    wrapped = obs.RequestContext(noop, on_complete=metrics.observe_request)
    h = logging.StreamHandler(open(os.devnull, "w"))
    h.addFilter(obs.RequestIdFilter())
    h.addFilter(obs.RedactingFilter())
    h.setFormatter(obs.JsonFormatter("weespas"))
    acc = logging.getLogger("pe.access")
    acc.addHandler(h)
    acc.setLevel(logging.INFO)
    acc.propagate = False

    async def loop(app):
        async def receive():
            return {"type": "http.request", "body": b""}

        async def send(_m):
            pass
        t = time.perf_counter()
        for _ in range(n):
            await app({"type": "http", "method": "GET", "path": "/health", "headers": [], "route": _Route()},
                      receive, send)
        return (time.perf_counter() - t) / n * 1e6
    res = {"bare_us": [], "wrapped_us": []}
    for _ in range(reps):
        res["bare_us"].append(round(asyncio.run(loop(noop)), 2))
        res["wrapped_us"].append(round(asyncio.run(loop(wrapped)), 2))
    acc.removeHandler(h)
    acc.propagate = True                 # the A/B below logs through the root handler, as in production
    res["added_us_median"] = round(statistics.median(res["wrapped_us"]) - statistics.median(res["bare_us"]), 2)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ops", type=int, default=2000)
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--micro", type=int, default=20000, help="calls per micro run (0 = skip)")
    a = ap.parse_args()
    if a.micro:
        print("micro", json.dumps(micro(a.micro, a.reps)), flush=True)
    # Production logging in BOTH variants (main.py configures it when LOG_FORMAT is set): JSON to
    # stderr — run with 2>/dev/null. Variant B additionally writes its access record per request.
    os.environ.setdefault("LOG_FORMAT", "json")
    apps = _apps()
    token = _seed_token()
    targets = {"/health": {}, "/api/v1/auth/me": {"Authorization": f"Bearer {token}"}}
    out = {"env": {"python": os.sys.version.split()[0], "ops_per_run": a.ops, "reps": a.reps}, "results": {}}
    for path, headers in targets.items():
        for conc in (1, 8):
            key = f"{path} c{conc}"
            runs = {v: [] for v in apps}
            for _ in range(a.reps):
                for v, app in apps.items():
                    runs[v].append(asyncio.run(_run(app, path, headers, a.ops, conc)))
            summ = {}
            for v, rs in runs.items():
                summ[v] = {"median_ms": statistics.median(r["median_ms"] for r in rs),
                           "p95_ms": statistics.median(r["p95_ms"] for r in rs),
                           "rps": statistics.median(r["rps"] for r in rs),
                           "errors": sum(r["errors"] for r in rs), "runs": rs}
            A, B = summ["A_without"], summ["B_with"]
            summ["delta"] = {"p95_pct": round(100 * (B["p95_ms"] - A["p95_ms"]) / A["p95_ms"], 2),
                             "median_pct": round(100 * (B["median_ms"] - A["median_ms"]) / A["median_ms"], 2),
                             "rps_pct": round(100 * (B["rps"] - A["rps"]) / A["rps"], 2),
                             "p95_abs_ms": round(B["p95_ms"] - A["p95_ms"], 4)}
            out["results"][key] = summ
            print(key, json.dumps(summ["delta"]), flush=True)
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
