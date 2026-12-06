"""Test support of the twin API: a TEST authorization context.

No Weespas runs in these tests. What stands in for it is stated here and nowhere hidden:

  * tokens are RS256 tokens minted by THIS file with a key pair generated for the test session — the API only ever
    holds the public half, exactly as in a deployment;
  * `FakeAuthority` answers `introspect()` the way the Weespas session authority does (active / inactive, the
    subject, the session and the account's CURRENT role) from a table the test controls, so that a revoked
    session, a withdrawn role and an authority outage can be produced on demand;
  * the wire protocol of the real client (twin/api/session_authority.py) is tested separately against a transport
    that speaks the contract of weespas/routers/internal_auth.py; the Weespas side of that contract (the twin
    caller and its credential) is tested in weespas/tests/test_internal_auth.py.
"""
from __future__ import annotations

import datetime as dt
import threading
import time
from pathlib import Path

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from PE.twin.api.app import create_app
from PE.twin.api.session_authority import AuthorityUnavailable
from PE.twin.identity import adjudication as J

from .operations_support import reviewer_engine

SCOPE = "insar_telemetry"


@pytest.fixture(scope="session")
def keys(tmp_path_factory):
    """An RSA key pair for the session: the private key signs test tokens; the API gets the public key file."""
    d = tmp_path_factory.mktemp("twin-api-keys")
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub = d / "public.pem"
    pub.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    pem = lambda k: k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,   # noqa: E731
                                    serialization.NoEncryption()).decode()
    return {"private": pem(key), "public_path": pub, "public": pub.read_text(), "foreign_private": pem(other)}


def mint(keys, sub: str = "weespas-user-0042", *, role: str = "staff", scope: str = SCOPE, sid: str | None = "sess-1",
         ttl_s: int = 600, key: str | None = None, alg: str = "RS256", **extra) -> str:
    claims = {"sub": sub, "role": role, "scope": scope, "ae": 0,
              "exp": dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=ttl_s), **extra}
    if sid is not None:
        claims["sid"] = sid
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, key or keys["private"], algorithm=alg)


class FakeAuthority:
    """The Weespas session authority, as far as the API can tell. `accounts[sub]` = {"role", "active", "sid"}."""
    required = True

    def __init__(self):
        self.accounts: dict[str, dict] = {}
        self.down = False
        self.calls = 0

    def account(self, sub: str, role: str, *, active: bool = True, sid: str = "sess-1") -> None:
        self.accounts[sub] = {"role": role, "active": active, "sid": sid}

    def introspect(self, token: str, payload: dict):
        self.calls += 1
        if self.down:
            raise AuthorityUnavailable("test: authority down")
        acc = self.accounts.get(payload.get("sub"))
        if acc is None or not acc["active"] or acc["sid"] != payload.get("sid"):
            return None
        # M7: the authority's database assertion for the twin database (twin 0021), as Weespas returns it
        from .conftest import twin_assertion
        return {"sub": payload["sub"], "sid": payload.get("sid"), "role": acc["role"], "authority": "weespas",
                "db_assertion": twin_assertion(payload["sub"], acc["role"], sid=payload.get("sid"))}

    def health(self):
        return (not self.down), ("ok" if not self.down else "unreachable (test)")


class Api:
    def __init__(self, ops, keys, *, review: bool = True, env: dict | None = None):
        self.ops, self.keys, self.authority = ops, keys, FakeAuthority()
        self.authority.account("weespas-user-0042", "staff")
        self.authority.account("weespas-admin-0001", "admin")
        self.authority.account("weespas-user-0007", "user")
        self.authority.account("weespas-pro-0003", "user")              # holds the admin-granted 'professional' extra role
        self.read_engine = ops.db.api()
        self.review_engine = reviewer_engine(ops.db) if review else None
        self.env = {"TWIN_ENV": "development", "TWIN_JWT_PUBLIC_KEY_PATH": str(keys["public_path"]), "TWIN_JWT_SCOPE": SCOPE,
                    "TWIN_API_DECISION_WAIT_S": "8", **(env or {})}
        self.app = create_app(self.env, read_engine=self.read_engine, review_engine=self.review_engine, authority=self.authority)
        self.client = TestClient(self.app)
        self._stop = threading.Event()
        self._worker = None

    # -- who is asking
    def staff(self) -> dict:
        return {"Authorization": "Bearer " + mint(self.keys)}

    def admin(self) -> dict:
        return {"Authorization": "Bearer " + mint(self.keys, "weespas-admin-0001", role="admin")}

    def user(self) -> dict:
        return {"Authorization": "Bearer " + mint(self.keys, "weespas-user-0007", role="user")}

    def get(self, path: str, headers: dict | None = None, **params):
        return self.client.get(path, headers=self.staff() if headers is None else headers, params=params or None)

    def post(self, path: str, body: dict, headers: dict | None = None, **extra):
        return self.client.post(path, json=body, headers={**(self.staff() if headers is None else headers), **extra})

    # -- the worker that applies what the API files (twin_worker): a real loop in a thread, as in a deployment
    def start_worker(self) -> None:
        eng = self.ops.worker()
        self._worker = threading.Thread(target=J.serve, kwargs={"engine": eng, "poll_s": 0.05, "stop": self._stop.is_set},
                                        daemon=True)
        self._worker.start()
        self._worker_engine = eng

    def close(self) -> None:
        self._stop.set()
        if self._worker is not None:
            self._worker.join(timeout=10)
            self._worker_engine.dispose()
        self.client.close()
        self.read_engine.dispose()
        if self.review_engine is not None:
            self.review_engine.dispose()


@pytest.fixture
def api(ops, keys):
    a = Api(ops, keys)
    yield a
    a.close()


def wait_for(fn, timeout: float = 10.0, every: float = 0.05):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        out = fn()
        if out:
            return out
        time.sleep(every)
    raise AssertionError("timed out")


__all__ = ["Api", "FakeAuthority", "Path", "SCOPE", "api", "keys", "mint", "wait_for"]
