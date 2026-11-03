"""Smoke tests: the app imports, boots, and serves liveness routes.

These exercise the full FastAPI app object (routers, middleware) via
TestClient without touching the real database — the session middleware
skips /health and swallows analytics-write failures on /.
"""

from fastapi.testclient import TestClient

from PE.weespas.main import app

client = TestClient(app)


def test_health_ok():
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"


def test_root_metadata():
    resp = client.get("/")
    assert resp.status_code == 200
    assert resp.json()["name"] == "Weespas API"


def test_shared_redis_client_fails_fast():
    """The shared cache client must have socket timeouts: every caller treats a Redis
    error as a defined degraded outcome, which only works if a black-holed Redis
    errors quickly instead of pinning the request thread."""
    from PE.weespas.services.cache import redis_client
    kw = redis_client.connection_pool.connection_kwargs
    assert 0 < kw.get("socket_connect_timeout") <= 5
    assert 0 < kw.get("socket_timeout") <= 5
