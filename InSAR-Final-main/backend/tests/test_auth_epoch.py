"""InSAR honours Weespas revocations immediately (app/auth_epoch.py) on the data API.

The real cross-service flow is dev/e2e/downstream_revocation_e2e.py; these pin the rules
here with the epoch store faked at its client seam (no Redis needed)."""
import importlib
import time

import jwt
import pytest
from fastapi.testclient import TestClient


class _Store:
    def __init__(self):
        self.data, self.fail = {}, False

    def get(self, key):
        if self.fail:
            raise ConnectionError("down")
        return self.data.get(key)

    def mget(self, *keys):
        return [self.get(k) for k in keys]


@pytest.fixture
def store(monkeypatch):
    monkeypatch.setenv("INSAR_AUTH_EPOCH_REDIS_URL", "redis://example.invalid/0")
    import app.auth_epoch as ae
    s = _Store()
    s.data["pe:auth_session:s-default"] = "active"   # the device session _tok's tokens name
    s.data["pe:auth_store:checkpoint"] = "ok"         # the store is verified whole
    monkeypatch.setattr(ae, "_get_client", lambda: s)
    return s


@pytest.fixture
def make_token(rsa_keypair):
    """Like conftest's factory, but able to carry an `ae` claim (signed with the same key)."""
    def _make(claims):
        return jwt.encode(claims, rsa_keypair[0], algorithm="RS256")
    return _make


def _tok(make_token, sub, **extra):
    return {"Authorization": "Bearer " + make_token(
        {"sub": sub, "role": "user", "scope": "insar_telemetry", "sid": "s-default",
         "exp": int(time.time()) + 300, **extra})}


def test_token_below_published_epoch_is_refused(store, auth_app, make_token):
    old = _tok(make_token, "u-a", ae=0)
    assert auth_app.get("/aois", headers=old).status_code == 200
    store.data["pe:auth_epoch:u-a"] = "1"                  # Weespas revoked the account
    assert auth_app.get("/aois", headers=old).status_code == 401
    assert auth_app.get("/aois", headers=_tok(make_token, "u-a", ae=1)).status_code == 200
    assert auth_app.get("/aois", headers=_tok(make_token, "u-b", ae=0)).status_code == 200


def test_pre_release_token_without_claim_counts_as_epoch_zero(store, auth_app, make_token):
    assert auth_app.get("/aois", headers=_tok(make_token, "u-c")).status_code == 200
    store.data["pe:auth_epoch:u-c"] = "1"
    assert auth_app.get("/aois", headers=_tok(make_token, "u-c")).status_code == 401


@pytest.mark.parametrize("claim", ["1", 1.5, True, -1])
def test_malformed_claim_is_refused(store, auth_app, make_token, claim):
    assert auth_app.get("/aois", headers=_tok(make_token, "u-d", ae=claim)).status_code == 401


def test_unreachable_store_fails_closed(store, auth_app, make_token):
    store.fail = True
    assert auth_app.get("/aois", headers=_tok(make_token, "u-e", ae=0)).status_code == 503


def test_production_refuses_to_start_without_the_store(rsa_keypair, monkeypatch):
    monkeypatch.setenv("INSAR_ENV", "production")
    monkeypatch.setenv("INSAR_JWT_PUBLIC_KEY", rsa_keypair[1])
    monkeypatch.delenv("INSAR_AUTH_EPOCH_REDIS_URL", raising=False)
    import app.config as cfg
    importlib.reload(cfg)
    cfg.jwt_public_key.cache_clear()
    import app.main as main
    importlib.reload(main)
    with pytest.raises(RuntimeError, match="INSAR_AUTH_EPOCH_REDIS_URL"):
        with TestClient(main.app):
            pass
