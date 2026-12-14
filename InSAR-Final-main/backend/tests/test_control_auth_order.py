"""The control API authenticates BEFORE it validates (regression, 2026-12-14).

An anonymous POST to /admin/refresh with a malformed body used to receive HTTP 422 with the request model's field
errors — the API's input contract, disclosed to an unauthenticated caller — because FastAPI validates the body before
the handler's token check runs. Every state-changing /admin/ route must now answer 401 (bad/missing token) or 503 (no
token configured) whatever the body, and only an authenticated caller reaches validation. No task is enqueued here:
every request that would pass authentication carries an INVALID body.
"""
import pytest
from fastapi.testclient import TestClient

from scripts.pipeline import control_api

TOKEN = "test-admin-token-" + "x" * 24
BODIES = [None, {}, {"aoi": 7}, {"unexpected": True}, "not json"]


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("INSAR_ADMIN_TOKEN", TOKEN)
    monkeypatch.setattr(control_api.reconcile_flags, "reconcile_on_startup", lambda: [])
    with TestClient(control_api.app) as c:
        yield c


def _post(client, path, body, headers=None):
    if isinstance(body, str):
        return client.post(path, content=body, headers={"content-type": "application/json", **(headers or {})})
    return client.post(path, json=body, headers=headers or {})


@pytest.mark.parametrize("path", ["/admin/refresh", "/admin/request-rebuild"])
@pytest.mark.parametrize("body", BODIES)
@pytest.mark.parametrize("headers", [None, {"X-Admin-Token": "wrong"}, {"X-Admin-Token": ""}])
def test_an_unauthenticated_caller_gets_401_and_never_the_validation_errors(client, path, body, headers):
    r = _post(client, path, body, headers)
    assert r.status_code == 401
    assert r.json() == {"detail": "invalid or missing X-Admin-Token"}
    assert "loc" not in r.text and "aoi" not in r.text


@pytest.mark.parametrize("path", ["/admin/refresh", "/admin/request-rebuild"])
def test_without_a_configured_token_every_admin_post_is_503_before_validation(monkeypatch, path):
    monkeypatch.delenv("INSAR_ADMIN_TOKEN", raising=False)
    monkeypatch.setattr(control_api.reconcile_flags, "reconcile_on_startup", lambda: [])
    with TestClient(control_api.app) as c:
        r = c.post(path, json={})
    assert r.status_code == 503 and "aoi" not in r.text


@pytest.mark.parametrize("path", ["/admin/refresh", "/admin/request-rebuild"])
def test_an_authenticated_caller_reaches_validation(client, path):
    r = client.post(path, json={"aoi": 7, "track": ["not", "a", "string"]}, headers={"X-Admin-Token": TOKEN})
    assert r.status_code == 422                                  # validated only after authentication


def test_health_and_status_reads_stay_open(client):
    assert client.get("/health").status_code == 200
