"""Prometheus metrics of one Weespas process (GET /metrics, token-gated: config.py metrics_token).

  weespas_http_requests_total{method,route,status}        every request (route = the TEMPLATE)
  weespas_http_request_duration_seconds{method,route}     latency histogram
  weespas_db_pool_connections{pool,state}                 request / authority pool: size, checked_out,
                                                          overflow, checked_in — read at scrape time
  weespas_readiness_up{check}                             last /health/ready result per check (1/0)
  process_* / python_*                                    the standard process collectors

Per process: with `uvicorn --workers N` each scrape reaches one worker (scrape each, or run one
worker per container). Multi-process aggregation is NOT configured (ops/README.md, "Monitoring").
"""
from __future__ import annotations

from prometheus_client import (CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, Histogram,
                               PlatformCollector, ProcessCollector, generate_latest)
from prometheus_client.core import GaugeMetricFamily

REGISTRY = CollectorRegistry(auto_describe=True)
ProcessCollector(registry=REGISTRY)
PlatformCollector(registry=REGISTRY)

_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})

HTTP_REQUESTS = Counter("weespas_http_requests_total", "HTTP requests by route template and status",
                        ("method", "route", "status"), registry=REGISTRY)
HTTP_LATENCY = Histogram("weespas_http_request_duration_seconds", "HTTP request duration",
                         ("method", "route"), registry=REGISTRY,
                         buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0))
READINESS = Gauge("weespas_readiness_up", "Last /health/ready result per dependency (1 ok, 0 failing)",
                  ("check",), registry=REGISTRY)


def observe_request(method: str, route: str, status: int, seconds: float) -> None:
    m = method if method in _METHODS else "OTHER"          # no client-controlled label values
    HTTP_REQUESTS.labels(m, route, str(status)).inc()
    HTTP_LATENCY.labels(m, route).observe(seconds)


class _PoolCollector:
    def collect(self):
        from PE.weespas.core.database import authority_engine, engine
        g = GaugeMetricFamily("weespas_db_pool_connections", "SQLAlchemy pool state", labels=("pool", "state"))
        for name, eng in (("request", engine), ("authority", authority_engine)):
            pool = eng.pool
            for state, fn in (("size", "size"), ("checked_out", "checkedout"), ("overflow", "overflow"),
                              ("checked_in", "checkedin")):
                f = getattr(pool, fn, None)
                if f is not None:
                    g.add_metric((name, state), float(f()))
        yield g


REGISTRY.register(_PoolCollector())


def render() -> tuple[bytes, str]:
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST


def metrics_endpoint(authorization: str | None):
    """The body of GET /metrics: 404 when METRICS_TOKEN is unset (off), 401 without the exact
    bearer token (constant-time compare), else the exposition."""
    import hmac

    from fastapi import HTTPException
    from fastapi.responses import Response

    from PE.weespas.core.config import settings
    token = settings.metrics_token or ""
    if not token:
        raise HTTPException(status_code=404, detail="Not Found")
    if not hmac.compare_digest((authorization or "").encode(), f"Bearer {token}".encode()):
        raise HTTPException(status_code=401, detail="Unauthorized")
    body, ctype = render()
    return Response(content=body, media_type=ctype)
