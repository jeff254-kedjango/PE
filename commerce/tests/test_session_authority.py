"""Commerce authorizes every protected request with the weespas session authority
(services/session_authority.py, core/auth.py; SECURITY.md §11.12).

The authority here is a REAL HTTP server on a local port speaking weespas' introspection
contract — real sockets, real timeouts, real connection failures — whose answers each test
controls. (Against the real weespas and its database, with revocations, Redis outages and
restored snapshots: dev/e2e/downstream_revocation_e2e.py.)

Pinned: a valid signature never suffices; inactive → 401; every way of not getting a clear
answer → 503 (never admitted, never cached); the answer must be about THIS token; the
heartbeat's optional identity follows the same decision; Redis plays no part; production
refuses to start without the authority.
"""
from __future__ import annotations

import json
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

from PE.commerce.core.config import settings
from PE.commerce.core.database import get_db
from PE.commerce.main import app
from PE.commerce.services import session_authority

_PRIVATE = (Path(__file__).resolve().parents[2] / "dev" / "keys" / "insar_jwt_private.pem").read_text()
SECRET = "commerce-introspection-secret-for-tests-0123456789"


def _token(sub="user-1", sid="sid-1", *, scope="commerce_trade", role="user", exp_min=5, **extra):
    claims = {"sub": sub, "role": role, "scope": scope, "scopes": ["read:feed", "create:trades"],
              "ae": 0, "exp": datetime.now(timezone.utc) + timedelta(minutes=exp_min), **extra}
    if sid is not None:
        claims["sid"] = sid
    return jwt.encode(claims, _PRIVATE, algorithm="RS256")


class Authority:
    """A real HTTP server answering POST /internal/auth/introspect as the test decides."""

    def __init__(self):
        self.mode = "active"           # active | inactive | 503 | slow | malformed | other_sid | role:<r>
        self.calls: list[dict] = []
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
                self._send(200 if outer.mode != "503" else 503, {"status": "ok"})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.calls.append({"secret": self.headers.get("X-Service-Secret"), **body})
                if self.headers.get("X-Service-Secret") != SECRET:
                    return self._send(401, {"detail": "Invalid service credentials"})
                claims = jwt.decode(body["token"], options={"verify_signature": False})
                mode = outer.mode
                if mode == "slow":
                    time.sleep(3)
                    mode = "active"
                if mode == "503":
                    return self._send(503, {"detail": "Session authority unavailable"})
                if mode == "malformed":
                    return self._send(200, b"{not json")
                if mode == "inactive":
                    return self._send(200, {"active": False})
                sid = "someone-elses" if mode == "other_sid" else claims.get("sid")
                role = mode.split(":", 1)[1] if mode.startswith("role:") else claims.get("role", "user")
                self._send(200, {"active": True, "sub": claims["sub"], "sid": sid, "ae": 0, "role": role})

        # A listen backlog sized like a real server's (uvicorn: 2048). The stdlib default is 5: with the 12
        # concurrent first connections of test_concurrent_requests_… a slow accept loop (a loaded CPU) overflowed it,
        # the dropped SYNs were retried after ~1 s — past commerce's 0.5 s fail-closed connect timeout — and the test
        # failed with ConnectTimeout → 503 for a reason the real authority does not have (2026-12-05).
        class _Server(ThreadingHTTPServer):
            request_queue_size = 128
        self.server = _Server(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def authority(monkeypatch, db_session):
    a = Authority()
    monkeypatch.setattr(settings, "session_authority_mode", "required")
    monkeypatch.setattr(settings, "weespas_authority_url", a.url)
    monkeypatch.setattr(settings, "weespas_introspection_secret", SECRET)
    monkeypatch.setattr(settings, "session_authority_timeout_s", 0.5)
    monkeypatch.setattr(settings, "session_authority_connect_timeout_s", 0.5)
    # No Redis anywhere: the decision must not need one.
    monkeypatch.setattr(settings, "commerce_auth_epoch_redis_url", "redis://127.0.0.1:1/0")
    monkeypatch.setattr(session_authority, "_local", threading.local())   # fresh per-thread clients

    # ONE db_session — one SQLite connection — serves every request of a test, also the 12 threads of
    # test_concurrent_requests_…. A connection is not for concurrent use: Python 3.10's sqlite3 happened to
    # tolerate it, 3.12's answers "bad parameter or other API misuse" (→ 503 database.unavailable), as psycopg2
    # always did. So the requests take turns on the DATABASE; what these tests are about — every request being
    # decided by the session authority — is unaffected, and the authority is still called from all threads.
    db_turn = threading.Lock()

    def _override():
        with db_turn:
            yield db_session
    app.dependency_overrides[get_db] = _override
    yield a
    app.dependency_overrides.pop(get_db, None)
    a.close()
    monkeypatch.setattr(session_authority, "_local", threading.local())   # fresh per-thread clients


def _saves(token):
    return TestClient(app).get("/api/v1/me/saves", headers={"Authorization": f"Bearer {token}"})


def test_an_active_session_is_served_and_the_authority_saw_the_token(authority):
    tok = _token()
    r = _saves(tok)
    assert r.status_code == 200, r.text
    # M7: the request also carries THIS process's presenter key, which the authority binds into the database assertion
    from PE.ops.db import assertions
    assert authority.calls == [{"secret": SECRET, "token": tok, "cnf": assertions.process_presenter().jwk()}]


def test_a_revoked_session_is_refused_although_the_signature_is_valid(authority):
    authority.mode = "inactive"
    r = _saves(_token())
    assert r.status_code == 401 and r.json()["detail"] == "Session revoked"


def test_every_request_asks_again_nothing_is_cached(authority):
    tok = _token()
    assert _saves(tok).status_code == 200
    authority.mode = "inactive"                      # revoked between two requests
    assert _saves(tok).status_code == 401
    authority.mode = "active"
    assert _saves(tok).status_code == 200
    assert len(authority.calls) == 3


@pytest.mark.parametrize("mode", ["503", "malformed", "other_sid"])
def test_no_clear_answer_is_503_never_admitted(authority, mode):
    authority.mode = mode
    r = _saves(_token())
    assert r.status_code == 503 and r.headers.get("Retry-After") == "2"


def test_a_slow_authority_times_out_into_a_503_within_the_bound(authority):
    authority.mode = "slow"
    t0 = time.monotonic()
    r = _saves(_token())
    assert r.status_code == 503
    assert time.monotonic() - t0 < 2.0


def test_an_unreachable_authority_is_503(authority, monkeypatch):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()                                        # nothing listens there
    monkeypatch.setattr(settings, "weespas_authority_url", f"http://127.0.0.1:{port}")
    t0 = time.monotonic()
    assert _saves(_token()).status_code == 503
    assert time.monotonic() - t0 < 2.0


def test_a_missing_or_wrong_credential_is_503(authority, monkeypatch):
    monkeypatch.setattr(settings, "weespas_introspection_secret", "")
    assert _saves(_token()).status_code == 503
    monkeypatch.setattr(settings, "weespas_introspection_secret", "wrong")
    assert _saves(_token()).status_code == 503       # the authority said 401 to US: not an answer


def test_offline_checks_still_come_first(authority):
    for bad in (_token(exp_min=-1), _token(scope="insar_telemetry"),
                jwt.encode({"sub": "u", "scope": "commerce_trade", "exp": 9999999999}, "x", algorithm="HS256")):
        assert _saves(bad).status_code == 401
    assert authority.calls == []                     # never asked about a token that fails offline


def test_a_role_the_account_no_longer_holds_is_not_honoured(authority):
    staff = _token(role="staff")
    authority.mode = "role:staff"
    assert TestClient(app).get("/api/v1/admin/sponsored-caps",
                               headers={"Authorization": f"Bearer {staff}"}).status_code == 200
    authority.mode = "role:user"                     # demoted in weespas
    assert TestClient(app).get("/api/v1/admin/sponsored-caps",
                               headers={"Authorization": f"Bearer {staff}"}).status_code == 403


def test_the_heartbeat_identity_follows_the_same_decision(authority, db_session):
    """Optional identity on POST /shops/{id}/heartbeat: an identity only for a token the
    authority accepts; revoked, wrong-audience or undecidable → anonymous (no identity)."""
    from PE.commerce.routers import shop_views
    from fastapi.security import HTTPAuthorizationCredentials

    def ident(tok):
        p = shop_views._optional_principal(HTTPAuthorizationCredentials(scheme="Bearer", credentials=tok))
        return p.sub if p else None

    assert ident(_token(sub="viewer-1")) == "viewer-1"
    assert ident(_token(sub="viewer-1", scope="insar_telemetry")) is None    # the InSAR token
    authority.mode = "inactive"
    assert ident(_token(sub="viewer-1")) is None
    authority.mode = "503"
    assert ident(_token(sub="viewer-1")) is None


def test_health_reports_the_authority(authority):
    c = TestClient(app)
    assert c.get("/health").json()["authorization"] == "session_authority"
    assert c.get("/health/authority").status_code == 200
    authority.mode = "503"
    r = c.get("/health/authority")
    assert r.status_code == 503 and "decisions" in r.json()


def test_production_refuses_to_start_without_the_authority(monkeypatch):
    monkeypatch.setattr(settings, "commerce_env", "production")
    for mode, secret in (("disabled", SECRET), ("required", "")):
        monkeypatch.setattr(settings, "session_authority_mode", mode)
        monkeypatch.setattr(settings, "weespas_introspection_secret", secret)
        with pytest.raises(RuntimeError, match="session authority"):
            with TestClient(app):
                pass


def test_each_request_thread_has_its_own_client(authority):
    """One client per thread (services/session_authority._http) — not one shared pool, whose lock
    and per-request select() over every pooled connection was the largest single cost of the call
    under concurrency (dev/bench/RESULTS.md)."""
    got = {}

    def grab(k):
        got[k] = (session_authority._http(), session_authority._http())
    ts = [threading.Thread(target=grab, args=(k,)) for k in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert all(a is b for a, b in got.values())                 # reused within its thread
    assert len({id(a) for a, _ in got.values()}) == 4           # never shared across threads


def test_concurrent_requests_are_each_decided_by_the_authority(authority):
    tok = _token()
    results = []

    def go():
        for _ in range(5):
            results.append(_saves(tok).status_code)
    ts = [threading.Thread(target=go) for _ in range(12)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert results == [200] * 60
    assert len(authority.calls) == 60                            # every one asked, none cached
    authority.mode = "inactive"                                  # revoked: every thread refuses
    results.clear()
    ts = [threading.Thread(target=go) for _ in range(12)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert results == [401] * 60
