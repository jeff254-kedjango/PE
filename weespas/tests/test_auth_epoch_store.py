"""Publishing the credential epoch for InSAR / commerce (services/auth_epoch_store.py).

The cross-service flow — the SAME downstream token refused right after a phone change — is
dev/e2e/downstream_revocation_e2e.py. These pin the publisher: the value only rises,
downstream tokens carry `ae`, and an unreachable store never breaks the committed change."""
import os

import pytest
import redis
from jose import jwt

from PE.weespas.core.config import settings
from PE.weespas.services import auth_epoch_store as store
from PE.weespas.services.auth_service import create_commerce_token, create_insar_telemetry_token

_URL = os.environ.get("WEESPAS_TEST_EPOCH_REDIS_URL") or os.environ.get("REDIS_URL", "")


@pytest.fixture
def r(monkeypatch):
    if not _URL:
        pytest.skip("no Redis URL for the epoch-store test")
    client = redis.Redis.from_url(_URL, decode_responses=True, socket_connect_timeout=1)
    try:
        client.ping()
    except redis.RedisError as exc:
        pytest.skip(f"Redis not reachable: {exc}")
    monkeypatch.setattr(settings, "auth_epoch_redis_url", _URL)
    monkeypatch.setattr(store, "_client", None)
    yield client
    client.delete("pe:auth_epoch:pub-test")


def test_published_epoch_only_ever_rises(r):
    assert store.publish("pub-test", 2)
    assert store.publish("pub-test", 1)          # stale / out-of-order publish
    assert r.get("pe:auth_epoch:pub-test") == "2"
    assert store.publish("pub-test", 3)
    assert r.get("pe:auth_epoch:pub-test") == "3"
    assert 0 < r.ttl("pe:auth_epoch:pub-test") <= store._ttl_seconds()


def test_unreachable_store_reports_failure_without_raising(monkeypatch):
    monkeypatch.setattr(settings, "auth_epoch_redis_url", "redis://127.0.0.1:1/0")
    monkeypatch.setattr(store, "_client", None)
    assert store.publish("pub-test", 1) is False


def test_downstream_tokens_carry_the_epoch():
    for tok in (create_commerce_token("u", epoch=4), create_insar_telemetry_token("u", epoch=4)):
        assert jwt.get_unverified_claims(tok)["ae"] == 4
