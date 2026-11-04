"""Commerce honours weespas revocations immediately (services/auth_epoch.py).

The real cross-service flow (sign-up → mint → phone change → same token refused) is
dev/e2e/downstream_revocation_e2e.py; these pin the commerce-side rules against a real
Redis (REDIS_URL, as the denylist tests use)."""
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
import pytest
import redis
from fastapi.testclient import TestClient

from PE.commerce.core.config import settings
from PE.commerce.core.database import get_db
from PE.commerce.main import app
from PE.commerce.services import auth_epoch

_PRIVATE = (Path(__file__).resolve().parents[2] / "dev" / "keys" / "insar_jwt_private.pem").read_text()
_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/3")


_SID = "epoch-test-session"   # a device session the `store` fixture marks active


def _tok(sub, **extra):
    claims = {"sub": sub, "role": "user", "scope": "commerce_trade", "scopes": ["read:feed"],
              "sid": _SID, "exp": datetime.now(timezone.utc) + timedelta(minutes=5), **extra}
    return {"Authorization": "Bearer " + jwt.encode(claims, _PRIVATE, algorithm="RS256")}


@pytest.fixture(autouse=True)
def _db(db_session):
    def _override():
        yield db_session
    app.dependency_overrides[get_db] = _override
    yield
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def store(monkeypatch):
    r = redis.Redis.from_url(_URL, decode_responses=True, socket_connect_timeout=1)
    try:
        r.ping()
    except redis.RedisError as exc:
        pytest.skip(f"Redis not reachable: {exc}")
    monkeypatch.setattr(settings, "commerce_auth_epoch_redis_url", _URL)
    monkeypatch.setattr(auth_epoch, "_client", None)
    r.set(f"pe:auth_session:{_SID}", "active")
    r.set("pe:auth_store:checkpoint", "ok")   # the store is verified whole (Weespas' worker)
    yield r
    r.delete("pe:auth_store:checkpoint")
    for k in [*r.scan_iter("pe:auth_epoch:epoch-test-*"), *r.scan_iter("pe:auth_session:epoch-test-*")]:
        r.delete(k)


def _saves(client, headers):
    return client.get("/api/v1/me/saves", headers=headers).status_code


def test_token_below_published_epoch_is_refused_on_a_protected_endpoint(store):
    c = TestClient(app)
    old = _tok("epoch-test-a", ae=0)
    assert _saves(c, old) == 200
    store.set("pe:auth_epoch:epoch-test-a", 1)           # weespas revoked the account
    assert _saves(c, old) == 401
    assert _saves(c, _tok("epoch-test-a", ae=1)) == 200    # a token minted after it
    assert _saves(c, _tok("epoch-test-b", ae=0)) == 200    # another account is untouched


def test_pre_release_token_without_claim_counts_as_epoch_zero(store):
    c = TestClient(app)
    assert _saves(c, _tok("epoch-test-c")) == 200
    store.set("pe:auth_epoch:epoch-test-c", 1)
    assert _saves(c, _tok("epoch-test-c")) == 401


@pytest.mark.parametrize("claim", ["1", 1.5, True, -1, [0]])
def test_malformed_epoch_claim_is_refused(store, claim):
    assert _saves(TestClient(app), _tok("epoch-test-d", ae=claim)) == 401


def test_unreachable_store_fails_closed(monkeypatch):
    monkeypatch.setattr(settings, "commerce_auth_epoch_redis_url", "redis://127.0.0.1:1/0")
    monkeypatch.setattr(auth_epoch, "_client", None)
    assert _saves(TestClient(app), _tok("epoch-test-e", ae=0)) == 503


def test_inert_without_a_store(monkeypatch):
    monkeypatch.setattr(settings, "commerce_auth_epoch_redis_url", "")
    assert _saves(TestClient(app), _tok("epoch-test-f", ae=0)) == 200


def test_production_refuses_to_start_without_the_store(monkeypatch):
    monkeypatch.setattr(settings, "commerce_env", "production")
    monkeypatch.setattr(settings, "commerce_auth_epoch_redis_url", "")
    with pytest.raises(RuntimeError, match="COMMERCE_AUTH_EPOCH_REDIS_URL"):
        with TestClient(app):
            pass
