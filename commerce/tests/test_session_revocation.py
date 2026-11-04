"""Commerce honours a Weespas sign-out of ONE device (services/auth_epoch.py).

A commerce token names the Weespas device session it was minted for (`sid`); Weespas keeps
`pe:auth_session:{sid}` = "active" | "revoked" in the shared store. These pin the commerce
side against a real Redis (REDIS_URL, as the epoch tests use): only an "active" session is
honoured, a revoked one is refused on every protected request (and on the optional-identity
heartbeat), the account's other sessions and the epoch are untouched, a missing marker
refuses, and a session-less token is admitted only inside the configured transition window.
The full cross-service journey is dev/e2e/downstream_revocation_e2e.py."""
import os
import uuid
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
_PREFIX = "sess-test-"


def _tok(sub, sid=None, *, exp_min=5, **extra):
    claims = {"sub": sub, "role": "user", "scope": "commerce_trade", "scopes": ["read:feed"],
              "exp": datetime.now(timezone.utc) + timedelta(minutes=exp_min), **extra}
    if sid is not None:
        claims["sid"] = sid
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
    monkeypatch.setattr(settings, "commerce_legacy_sessionless_tokens_until", "")
    monkeypatch.setattr(auth_epoch, "_client", None)
    r.set("pe:auth_store:checkpoint", "ok")   # the store is verified whole (Weespas' worker)
    yield r
    r.delete("pe:auth_store:checkpoint")
    for k in [*r.scan_iter(f"pe:auth_session:{_PREFIX}*"), *r.scan_iter(f"pe:auth_epoch:{_PREFIX}*")]:
        r.delete(k)


def _sid():
    return _PREFIX + uuid.uuid4().hex[:20]


def _saves(client, headers):
    return client.get("/api/v1/me/saves", headers=headers).status_code


def test_one_device_signed_out_others_keep_working(store):
    """Devices A, B, C of one account: revoking B ends B's token only; the epoch is untouched."""
    c = TestClient(app)
    user = _PREFIX + "alice"
    a, b, cc = _sid(), _sid(), _sid()
    for s in (a, b, cc):
        store.set(f"pe:auth_session:{s}", "active")
    tok_a, tok_b, tok_c = _tok(user, a), _tok(user, b), _tok(user, cc)
    assert [_saves(c, t) for t in (tok_a, tok_b, tok_c)] == [200, 200, 200]

    store.set(f"pe:auth_session:{b}", "revoked")          # Weespas: "Sign out" on device B
    assert _saves(c, tok_b) == 401
    assert _saves(c, tok_a) == 200 and _saves(c, tok_c) == 200
    assert store.get(f"pe:auth_epoch:{user}") is None       # no account-wide revocation happened


def test_a_revoked_session_stays_refused_for_a_newly_minted_token(store):
    """Even a fresh token for the revoked session (a mint racing the sign-out) is refused."""
    c = TestClient(app)
    s = _sid()
    store.set(f"pe:auth_session:{s}", "revoked")
    assert _saves(c, _tok(_PREFIX + "bob", s, exp_min=120)) == 401


def test_a_missing_session_marker_refuses(store):
    """Store lost its data / marker expired: refuse (the web app re-mints through Weespas)."""
    c = TestClient(app)
    assert _saves(c, _tok(_PREFIX + "carol", _sid())) == 401


def test_another_accounts_sessions_are_independent(store):
    c = TestClient(app)
    mine, theirs = _sid(), _sid()
    store.set(f"pe:auth_session:{mine}", "active")
    store.set(f"pe:auth_session:{theirs}", "revoked")
    assert _saves(c, _tok(_PREFIX + "dan", mine)) == 200
    assert _saves(c, _tok(_PREFIX + "erin", theirs)) == 401


def test_epoch_revocation_still_applies_to_an_active_session(store):
    c = TestClient(app)
    s, user = _sid(), _PREFIX + "fay"
    store.set(f"pe:auth_session:{s}", "active")
    assert _saves(c, _tok(user, s, ae=0)) == 200
    store.set(f"pe:auth_epoch:{user}", 1)                   # account-wide revocation
    assert _saves(c, _tok(user, s, ae=0)) == 401
    assert _saves(c, _tok(user, s, ae=1)) == 200


@pytest.mark.parametrize("sid", ["", 7, None, ["x"], "x" * 37])
def test_a_malformed_sid_is_refused(store, sid):
    c = TestClient(app)
    claims = {"sub": _PREFIX + "gus", "role": "user", "scope": "commerce_trade", "sid": sid,
              "exp": datetime.now(timezone.utc) + timedelta(minutes=5)}
    tok = {"Authorization": "Bearer " + jwt.encode(claims, _PRIVATE, algorithm="RS256")}
    assert _saves(c, tok) == 401


def test_a_session_less_token_only_inside_the_transition_window(store, monkeypatch):
    c = TestClient(app)
    legacy = _tok(_PREFIX + "hal")
    assert _saves(c, legacy) == 401                         # window unset: refused
    monkeypatch.setattr(settings, "commerce_legacy_sessionless_tokens_until",
                        (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat())
    assert _saves(c, legacy) == 200
    store.set(f"pe:auth_epoch:{_PREFIX}hal", 1)             # account-wide revocation still ends it
    assert _saves(c, legacy) == 401
    monkeypatch.setattr(settings, "commerce_legacy_sessionless_tokens_until",
                        (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat())
    assert _saves(c, _tok(_PREFIX + "ivy")) == 401          # window closed


def test_an_expired_token_of_an_active_session_is_refused(store):
    c = TestClient(app)
    s = _sid()
    store.set(f"pe:auth_session:{s}", "active")
    assert _saves(c, _tok(_PREFIX + "jo", s, exp_min=-1)) == 401


def test_unreachable_store_fails_closed_not_as_a_revocation(monkeypatch):
    monkeypatch.setattr(settings, "commerce_auth_epoch_redis_url", "redis://127.0.0.1:1/0")
    monkeypatch.setattr(auth_epoch, "_client", None)
    assert _saves(TestClient(app), _tok(_PREFIX + "kim", _sid())) == 503


def test_revoked_session_is_not_an_identity_on_the_viewer_heartbeat(store):
    """shop_views._optional_principal folds a revoked session into anonymous (it would
    otherwise put the account's name on a seller's live-viewer card)."""
    from PE.commerce.routers.shop_views import _optional_principal
    from fastapi.security import HTTPAuthorizationCredentials
    s = _sid()
    store.set(f"pe:auth_session:{s}", "active")
    creds = HTTPAuthorizationCredentials(
        scheme="Bearer", credentials=_tok(_PREFIX + "lee", s)["Authorization"][7:])
    assert _optional_principal(creds) is not None
    store.set(f"pe:auth_session:{s}", "revoked")
    assert _optional_principal(creds) is None
