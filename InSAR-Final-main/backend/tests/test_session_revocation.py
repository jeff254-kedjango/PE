"""Every protected InSAR data route asks the Weespas session authority on every request
(app/session_authority.py): it refuses a token whose device session was signed out, an
account-revoked token, an expired one, a forged one and a token of the wrong audience — and
keeps serving an active one. No answer → 503, never data. /health stays public.

Route inventory (app/main.py; every data route depends on rate_limit → require_telemetry_token,
the single enforcement point): GET /aois, /aoi/{code}/bundle, /buildings,
/buildings/at-date, /buildings/{id}/timeseries, /risk-summary. Trailing-slash variants and
other methods are checked too: none of them may serve data without the same check.

The authority is a REAL HTTP server (tests/conftest.py `authority`) holding the session and
epoch state; Redis is configured nowhere. Against the real Weespas:
dev/e2e/downstream_revocation_e2e.py.
"""
import threading
import time

import jwt
import pytest


def _tok(rsa_keypair, sub="u-1", sid="dev-a", *, key=None, exp=300, **extra):
    claims = {"sub": sub, "role": "user", "scope": "insar_telemetry",
              "exp": int(time.time()) + exp, **extra}
    if sid is not None:
        claims["sid"] = sid
    return {"Authorization": "Bearer " + jwt.encode(claims, key or rsa_keypair[0], algorithm="RS256")}


# (method, path) — a real AOI so an ACCEPTED request is a 200 with data, not a 4xx
ROUTES = [
    ("GET", "/aois"),
    ("GET", "/aoi/huruma/bundle"),
    ("GET", "/buildings?aoi=huruma&minlon=36.8&minlat=-1.3&maxlon=36.9&maxlat=-1.2&limit=5"),
    ("GET", "/buildings/at-date?aoi=huruma&date=2024-06-01&minlon=36.8&minlat=-1.3&maxlon=36.9&maxlat=-1.2"),
    ("GET", "/buildings/100000/timeseries?aoi=huruma"),
    ("GET", "/risk-summary?aoi=huruma"),
    ("GET", "/buildings/summaries?aoi=huruma&limit=5"),
]


def _call(client, method, path, headers):
    return client.request(method, path, headers=headers)


@pytest.mark.parametrize("method,path", ROUTES)
def test_active_session_is_served_and_revoked_session_is_refused(authority, auth_app, rsa_keypair, method, path):
    authority.sessions.update({"dev-a": "active", "dev-c": "active"})
    a, c = _tok(rsa_keypair, sid="dev-a"), _tok(rsa_keypair, sid="dev-c")
    ok = _call(auth_app, method, path, a)
    assert ok.status_code not in (401, 403, 503), (path, ok.status_code, ok.text[:200])

    authority.sessions["dev-a"] = "revoked"                 # Weespas: "Sign out" on device A
    refused = _call(auth_app, method, path, a)
    assert refused.status_code == 401
    assert b"huruma" not in refused.content                 # no data in the refusal
    # The account's other device (same user, same epoch) is untouched.
    assert _call(auth_app, method, path, c).status_code == ok.status_code


@pytest.mark.parametrize("method,path", ROUTES)
def test_every_kind_of_bad_credential_is_refused(authority, auth_app, rsa_keypair, method, path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    authority.sessions["dev-a"] = "active"
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()).decode()
    bad = {
        "missing": {},
        "expired": _tok(rsa_keypair, exp=-60),
        "forged signature": _tok(rsa_keypair, key=other_key),
        "wrong audience (commerce token)": _tok(rsa_keypair, scope="commerce_trade"),
        "unknown session": _tok(rsa_keypair, sid="never-issued"),
        "malformed sid": _tok(rsa_keypair, sid=""),
        "session-less (no transition window)": _tok(rsa_keypair, sid=None),
    }
    for label, headers in bad.items():
        r = _call(auth_app, method, path, headers)
        assert r.status_code == 401, (label, path, r.status_code)


@pytest.mark.parametrize("method,path", ROUTES)
def test_account_wide_revocation_still_applies(authority, auth_app, rsa_keypair, method, path):
    authority.sessions["dev-a"] = "active"
    assert _call(auth_app, method, path, _tok(rsa_keypair, ae=0)).status_code not in (401, 503)
    authority.epochs["u-1"] = 1
    assert _call(auth_app, method, path, _tok(rsa_keypair, ae=0)).status_code == 401
    assert _call(auth_app, method, path, _tok(rsa_keypair, ae=1)).status_code not in (401, 503)


@pytest.mark.parametrize("fail", ["503", "malformed", "other_sid"])
def test_no_clear_answer_is_503_on_every_route_never_data(authority, auth_app, rsa_keypair, fail):
    authority.sessions["dev-a"] = "active"
    authority.fail = fail
    for method, path in ROUTES:
        r = _call(auth_app, method, path, _tok(rsa_keypair))
        assert r.status_code == 503, (fail, path, r.status_code)
        assert b"huruma" not in r.content
    authority.fail = None
    assert _call(auth_app, "GET", "/aois", _tok(rsa_keypair)).status_code == 200


def test_an_unreachable_or_slow_authority_is_503_within_the_bound(authority, auth_app, rsa_keypair, monkeypatch):
    import socket
    import app.session_authority as sa
    authority.sessions["dev-a"] = "active"
    s_ = socket.socket()
    s_.bind(("127.0.0.1", 0))
    port = s_.getsockname()[1]
    s_.close()
    monkeypatch.setenv("INSAR_WEESPAS_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setattr(sa, "_local", threading.local())   # fresh per-thread clients
    t0 = time.monotonic()
    assert auth_app.get("/aois", headers=_tok(rsa_keypair)).status_code == 503
    assert time.monotonic() - t0 < 2.0


def test_every_request_asks_again(authority, auth_app, rsa_keypair):
    authority.sessions["dev-a"] = "active"
    h = _tok(rsa_keypair)
    assert auth_app.get("/aois", headers=h).status_code == 200
    authority.sessions["dev-a"] = "revoked"
    assert auth_app.get("/aois", headers=h).status_code == 401
    assert authority.calls == 2


@pytest.mark.parametrize("path", ["/aois/", "/risk-summary/?aoi=huruma", "/aoi/huruma/bundle/"])
def test_trailing_slash_aliases_never_serve_without_auth(authority, auth_app, path):
    """Starlette redirects (307) a trailing-slash alias to the canonical route — which then
    enforces the check. The alias itself must not answer with data."""
    r = auth_app.get(path, follow_redirects=False)
    assert r.status_code in (307, 401, 404)
    if r.status_code == 307:
        assert auth_app.get(path, follow_redirects=True).status_code == 401


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_other_methods_are_not_routes(authority, auth_app, rsa_keypair, method):
    authority.sessions["dev-a"] = "active"
    for path in ("/aois", "/aoi/huruma/bundle", "/risk-summary?aoi=huruma"):
        assert _call(auth_app, method, path, {}).status_code == 405


def test_health_stays_public(authority, auth_app):
    r = auth_app.get("/health")
    assert r.status_code == 200 and r.json()["authorization"] == "session_authority"
    assert auth_app.get("/health/authority").status_code == 200
    authority.fail = "503"
    assert auth_app.get("/health/authority").status_code == 503


def test_a_real_redis_with_a_stale_active_marker_has_no_say(authority, auth_app, rsa_keypair, tmp_path):
    """A real redis-server holding exactly what the pre-M3 enforcement store would — an
    "active" marker for dev-a, epoch 0, a valid checkpoint — while the authority says revoked:
    refused. This app never reads Redis to authorize."""
    import shutil, subprocess
    import redis
    if not shutil.which("redis-server"):
        pytest.skip("redis-server not installed")
    sock = tmp_path / "r.sock"
    p = subprocess.Popen(["redis-server", "--port", "0", "--unixsocket", str(sock), "--dir",
                          str(tmp_path), "--save", "", "--appendonly", "no"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                if redis.Redis(unix_socket_path=str(sock)).ping():
                    break
            except redis.RedisError:
                time.sleep(0.05)
        c = redis.Redis(unix_socket_path=str(sock), decode_responses=True)
        c.mset({"pe:auth_store:checkpoint": "ok", "pe:auth_session:dev-a": "active", "pe:auth_epoch:u-1": "0"})
        authority.sessions["dev-a"] = "revoked"
        import os
        os.environ["INSAR_AUTH_EPOCH_REDIS_URL"] = f"unix://{sock}?db=0"   # even if (wrongly) still set
        try:
            assert auth_app.get("/aois", headers=_tok(rsa_keypair)).status_code == 401
        finally:
            del os.environ["INSAR_AUTH_EPOCH_REDIS_URL"]
    finally:
        p.terminate()
        p.wait(10)


def test_production_refuses_to_start_without_the_authority(rsa_keypair, monkeypatch):
    import importlib
    from fastapi.testclient import TestClient
    monkeypatch.setenv("INSAR_ENV", "production")
    monkeypatch.setenv("INSAR_JWT_PUBLIC_KEY", rsa_keypair[1])
    for env in ({"INSAR_SESSION_AUTHORITY": "disabled", "INSAR_WEESPAS_URL": "http://x", "INSAR_WEESPAS_INTROSPECTION_SECRET": "s"},
                {"INSAR_SESSION_AUTHORITY": "required", "INSAR_WEESPAS_URL": "", "INSAR_WEESPAS_INTROSPECTION_SECRET": "s"}):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        import app.config as cfg
        importlib.reload(cfg)
        cfg.jwt_public_key.cache_clear()
        import app.main as main
        importlib.reload(main)
        with pytest.raises(RuntimeError, match="session authority"):
            with TestClient(main.app):
                pass
