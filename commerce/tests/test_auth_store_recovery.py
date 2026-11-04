"""Commerce fails CLOSED whenever the shared auth store cannot be shown to be whole.

Against a REAL, private redis-server started by this module (its own unix socket and data
directory — nothing shared), so the failure modes are the real ones, not mocks:

  * the store is unreachable, or goes away in the middle of the suite        → 503
  * the store restarts empty (data lost)                                     → 503 (no checkpoint)
  * the store is restored from an older RDB snapshot that still marks a since-revoked session
    "active"                                                                  → 503: the restored
    checkpoint carries its original expiry and is already gone
  * malformed / unexpected values for the checkpoint, the epoch or the session → refused
  * the checkpoint present again (Weespas' worker rebuilt and verified the store) → served

503 is an outage answer, never a revocation: the web app keeps the user signed in.
"""
import shutil
import subprocess
import time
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


class PrivateRedis:
    """A redis-server we own: start, stop, snapshot, restore."""

    def __init__(self, workdir: Path):
        self.dir = workdir
        self.sock = workdir / "r.sock"
        self.proc = None

    def start(self):
        self.proc = subprocess.Popen(
            ["redis-server", "--port", "0", "--unixsocket", str(self.sock), "--dir", str(self.dir),
             "--dbfilename", "dump.rdb", "--save", "", "--appendonly", "no"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                if self.client().ping():
                    return
            except redis.RedisError:
                time.sleep(0.05)
        raise RuntimeError("private redis-server did not start")

    def client(self):
        return redis.Redis(unix_socket_path=str(self.sock), decode_responses=True,
                           socket_connect_timeout=1, socket_timeout=1)

    def url(self):
        return f"unix://{self.sock}?db=0"

    def snapshot(self, name):
        self.client().save()
        shutil.copy(self.dir / "dump.rdb", self.dir / name)

    def stop(self):
        if self.proc:
            self.proc.terminate()
            self.proc.wait(timeout=10)
            self.proc = None

    def restart_from(self, name=None):
        self.stop()
        (self.dir / "dump.rdb").unlink(missing_ok=True)
        if name:
            shutil.copy(self.dir / name, self.dir / "dump.rdb")
        self.start()


@pytest.fixture
def store(tmp_path, monkeypatch):
    if not shutil.which("redis-server"):
        pytest.skip("redis-server not installed")
    r = PrivateRedis(tmp_path)
    r.start()
    monkeypatch.setattr(settings, "commerce_auth_epoch_redis_url", r.url())
    monkeypatch.setattr(settings, "commerce_legacy_sessionless_tokens_until", "")
    monkeypatch.setattr(auth_epoch, "_client", None)
    yield r
    r.stop()


@pytest.fixture(autouse=True)
def _db(db_session):
    def _override():
        yield db_session
    app.dependency_overrides[get_db] = _override
    yield
    app.dependency_overrides.pop(get_db, None)


def _tok(sub, sid, **extra):
    claims = {"sub": sub, "role": "user", "scope": "commerce_trade", "scopes": ["read:feed"],
              "sid": sid, "exp": datetime.now(timezone.utc) + timedelta(minutes=5), **extra}
    return {"Authorization": "Bearer " + jwt.encode(claims, _PRIVATE, algorithm="RS256")}


def _saves(headers):
    return TestClient(app).get("/api/v1/me/saves", headers=headers).status_code


def _verified(c, ttl_ms=30_000):
    c.set("pe:auth_store:checkpoint", "ok", px=ttl_ms)


def test_explicit_states(store):
    c = store.client()
    _verified(c)
    a, b = str(uuid.uuid4()), str(uuid.uuid4())
    c.set(f"pe:auth_session:{a}", "active")
    c.set(f"pe:auth_session:{b}", "revoked")
    assert _saves(_tok("u-1", a)) == 200
    assert _saves(_tok("u-1", b)) == 401
    assert _saves(_tok("u-1", str(uuid.uuid4()))) == 401          # missing marker
    c.set(f"pe:auth_session:{a}", "ACTIVE ")                       # unexpected value
    assert _saves(_tok("u-1", a)) == 401
    c.set(f"pe:auth_session:{a}", "active")
    c.set("pe:auth_epoch:u-1", "not-a-number")                     # corrupt epoch
    assert _saves(_tok("u-1", a)) == 503
    c.delete("pe:auth_epoch:u-1")
    c.set("pe:auth_store:checkpoint", "yes")                       # unexpected checkpoint
    assert _saves(_tok("u-1", a)) == 503
    c.delete("pe:auth_store:checkpoint")                           # no checkpoint
    assert _saves(_tok("u-1", a)) == 503
    _verified(c)
    assert _saves(_tok("u-1", a)) == 200


def test_unreachable_and_interrupted_store_is_503(store):
    c = store.client()
    _verified(c)
    s = str(uuid.uuid4())
    c.set(f"pe:auth_session:{s}", "active")
    assert _saves(_tok("u-2", s)) == 200
    store.stop()                                                   # the store goes away
    assert _saves(_tok("u-2", s)) == 503
    store.start()                                                  # back, but EMPTY
    assert _saves(_tok("u-2", s)) == 503                           # reachable ≠ trustworthy
    c = store.client()
    c.set(f"pe:auth_session:{s}", "active")                        # the web app re-mints…
    assert _saves(_tok("u-2", s)) == 503                           # …still refused until verified
    _verified(c)                                                   # Weespas' worker verified it
    assert _saves(_tok("u-2", s)) == 200


def test_a_restored_stale_snapshot_cannot_reauthorise_a_revoked_session(store):
    """Snapshot while B is active, revoke B, restore the snapshot: the snapshot still says
    "active" for B — and it is refused, because the restored checkpoint is expired."""
    c = store.client()
    b = str(uuid.uuid4())
    _verified(c, ttl_ms=1500)
    c.set(f"pe:auth_session:{b}", "active")
    assert _saves(_tok("u-3", b)) == 200
    store.snapshot("before-revocation.rdb")
    c.set(f"pe:auth_session:{b}", "revoked")                       # Weespas revoked B
    assert _saves(_tok("u-3", b)) == 401
    time.sleep(1.6)                                                # the snapshot ages past its checkpoint
    store.restart_from("before-revocation.rdb")
    c = store.client()
    assert c.get(f"pe:auth_session:{b}") == "active"               # the stale marker IS back…
    assert c.get("pe:auth_store:checkpoint") is None               # …but its checkpoint expired
    assert _saves(_tok("u-3", b)) == 503                           # refused: never 200


def test_the_viewer_heartbeat_folds_an_unverified_store_into_anonymous(store):
    from fastapi.security import HTTPAuthorizationCredentials
    from PE.commerce.routers.shop_views import _optional_principal
    c = store.client()
    s = str(uuid.uuid4())
    c.set(f"pe:auth_session:{s}", "active")
    creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=_tok("u-4", s)["Authorization"][7:])
    assert _optional_principal(creds) is None                      # no checkpoint → not an identity
    _verified(c)
    assert _optional_principal(creds) is not None
