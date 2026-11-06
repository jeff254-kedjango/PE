"""Shared fixtures for the InSAR read-app security tests.

These prove the data API is auth-gated WITHOUT needing a running Weespas — the test
generates its own throwaway RSA keypair, configures the app to verify with the public half,
and signs tokens with the private half. So the test owns both ends of the trust boundary and
never imports anything from the weespas/ tree.
"""
from __future__ import annotations

import importlib
import json
import os
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import jwt  # PyJWT
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


@pytest.fixture(scope="session")
def rsa_keypair() -> tuple[str, str]:
    """A throwaway 2048-bit RSA keypair as (private_pem, public_pem) strings."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    public_pem = key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    return private_pem, public_pem


@pytest.fixture
def make_token(rsa_keypair):
    """Factory signing an RS256 telemetry token with the test PRIVATE key.

    Defaults produce a valid, unexpired, correctly-scoped token; override kwargs to forge
    the negative cases (wrong scope, expired, different key, HS256, …).
    """
    private_pem, _ = rsa_keypair

    def _make(
        sub: str = "user-1",
        scope: str = "insar_telemetry",
        exp_delta_min: int = 5,
        alg: str = "RS256",
        key: str | None = None,
        include_exp: bool = True,
    ) -> str:
        payload: dict = {"sub": sub, "role": "user", "scope": scope}
        if include_exp:
            payload["exp"] = datetime.now(timezone.utc) + timedelta(minutes=exp_delta_min)
        signing_key = key if key is not None else (private_pem if alg == "RS256" else "some-hmac-secret")
        return jwt.encode(payload, signing_key, algorithm=alg)

    return _make


@pytest.fixture
def auth_app(rsa_keypair, monkeypatch):
    """Import the app with auth ENABLED (public key configured) and return a TestClient.

    Env is set BEFORE importing app.config so its module-level reads pick up the key; the
    config caches are cleared and modules reloaded so each test starts from a clean state.
    """
    from fastapi.testclient import TestClient

    _, public_pem = rsa_keypair
    monkeypatch.setenv("INSAR_JWT_PUBLIC_KEY", public_pem)
    monkeypatch.delenv("INSAR_JWT_PUBLIC_KEY_PATH", raising=False)
    monkeypatch.setenv("INSAR_ALLOWED_ORIGINS", "http://localhost:5174,http://localhost:3000")
    # Token-verification suites run without the Weespas session authority (non-production
    # only); the `authority` fixture below turns it on against a real HTTP authority.
    if not os.environ.get("INSAR_WEESPAS_URL"):
        monkeypatch.setenv("INSAR_SESSION_AUTHORITY", "disabled")
    monkeypatch.delenv("REDIS_URL", raising=False)  # rate-limit inert unless a test opts in

    import app.config as cfg
    importlib.reload(cfg)
    cfg.jwt_public_key.cache_clear()
    import app.auth as auth
    importlib.reload(auth)
    import app.ratelimit as rl
    importlib.reload(rl)
    import app.main as main
    importlib.reload(main)

    with TestClient(main.app) as client:
        yield client


@pytest.fixture
def public_app(monkeypatch):
    """Import the app with auth DISABLED (no key) — proves the inert/dev fallback."""
    from fastapi.testclient import TestClient

    monkeypatch.delenv("INSAR_JWT_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("INSAR_JWT_PUBLIC_KEY_PATH", raising=False)
    monkeypatch.delenv("REDIS_URL", raising=False)

    import app.config as cfg
    importlib.reload(cfg)
    cfg.jwt_public_key.cache_clear()
    import app.auth as auth
    importlib.reload(auth)
    import app.ratelimit as rl
    importlib.reload(rl)
    import app.main as main
    importlib.reload(main)

    with TestClient(main.app) as client:
        yield client


AUTHORITY_SECRET = "insar-introspection-secret-for-tests-0123456789abc"


class Authority:
    """A REAL HTTP server answering Weespas' POST /internal/auth/introspect from the state the
    test sets: `sessions[sid]` ("active" | "revoked"; unknown = refused) and `epochs[sub]`
    (current account epoch, default 0). `fail` = "503" | "malformed" | "other_sid" | None."""

    def __init__(self):
        self.sessions: dict[str, str] = {}
        self.epochs: dict[str, int] = {}
        self.fail = None
        self.calls = 0
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body):
                raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                self._send(503 if outer.fail == "503" else 200, {"status": "ok"})

            def do_POST(self):
                outer.calls += 1
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.headers.get("X-Service-Secret") != AUTHORITY_SECRET:
                    return self._send(401, {"detail": "Invalid service credentials"})
                if outer.fail == "503":
                    return self._send(503, {"detail": "unavailable"})
                if outer.fail == "malformed":
                    return self._send(200, b"<html>")
                c = jwt.decode(body["token"], options={"verify_signature": False})
                sid, sub = c.get("sid"), c.get("sub")
                ok = (c.get("scope") == "insar_telemetry" and isinstance(sid, str)
                      and outer.sessions.get(sid) == "active"
                      and c.get("ae", 0) == outer.epochs.get(sub, 0))
                if not ok:
                    return self._send(200, {"active": False})
                self._send(200, {"active": True, "sub": sub,
                                 "sid": "someone-else" if outer.fail == "other_sid" else sid,
                                 "ae": c.get("ae", 0), "role": "user"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def authority(monkeypatch):
    """Turn the session authority ON for the app fixtures, pointed at a real HTTP authority.
    Request it BEFORE auth_app so the app is (re)loaded with it."""
    a = Authority()
    monkeypatch.setenv("INSAR_WEESPAS_URL", a.url)
    monkeypatch.setenv("INSAR_WEESPAS_INTROSPECTION_SECRET", AUTHORITY_SECRET)
    monkeypatch.setenv("INSAR_SESSION_AUTHORITY", "required")
    monkeypatch.setenv("INSAR_SESSION_AUTHORITY_TIMEOUT_S", "0.5")
    monkeypatch.delenv("INSAR_AUTH_EPOCH_REDIS_URL", raising=False)     # no Redis anywhere
    import app.session_authority as sa
    monkeypatch.setattr(sa, "_local", threading.local())   # fresh per-thread clients
    yield a
    a.close()
    monkeypatch.setattr(sa, "_local", threading.local())   # fresh per-thread clients
