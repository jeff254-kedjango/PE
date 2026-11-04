"""Every protected InSAR data route refuses a token whose Weespas device session was signed
out, an account-revoked token, an expired one, a forged one and a token of the wrong
audience — and keeps serving an active one. /health stays public.

Route inventory (app/main.py; every data route depends on rate_limit → require_telemetry_token,
the single enforcement point): GET /aois, /aoi/{code}/bundle, /buildings,
/buildings/at-date, /buildings/{id}/timeseries, /risk-summary. Trailing-slash variants and
other methods are checked too: none of them may serve data without the same check.

The epoch / session store is faked at its client seam (no Redis needed), like test_auth_epoch.
"""
import time

import jwt
import pytest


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
    monkeypatch.delenv("INSAR_LEGACY_SESSIONLESS_TOKENS_UNTIL", raising=False)
    import app.auth_epoch as ae
    s = _Store()
    s.data["pe:auth_store:checkpoint"] = "ok"         # the store is verified whole
    monkeypatch.setattr(ae, "_get_client", lambda: s)
    return s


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
]


def _call(client, method, path, headers):
    return client.request(method, path, headers=headers)


@pytest.mark.parametrize("method,path", ROUTES)
def test_active_session_is_served_and_revoked_session_is_refused(store, auth_app, rsa_keypair, method, path):
    store.data["pe:auth_session:dev-a"] = "active"
    store.data["pe:auth_session:dev-c"] = "active"
    a, c = _tok(rsa_keypair, sid="dev-a"), _tok(rsa_keypair, sid="dev-c")
    ok = _call(auth_app, method, path, a)
    assert ok.status_code not in (401, 403, 503), (path, ok.status_code, ok.text[:200])

    store.data["pe:auth_session:dev-a"] = "revoked"         # Weespas: "Sign out" on device A
    refused = _call(auth_app, method, path, a)
    assert refused.status_code == 401
    assert b"huruma" not in refused.content                 # no data in the refusal
    # The account's other device (same user, same epoch) is untouched.
    assert _call(auth_app, method, path, c).status_code == ok.status_code


@pytest.mark.parametrize("method,path", ROUTES)
def test_every_kind_of_bad_credential_is_refused(store, auth_app, rsa_keypair, method, path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    store.data["pe:auth_session:dev-a"] = "active"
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
def test_account_wide_revocation_still_applies(store, auth_app, rsa_keypair, method, path):
    store.data["pe:auth_session:dev-a"] = "active"
    assert _call(auth_app, method, path, _tok(rsa_keypair, ae=0)).status_code not in (401, 503)
    store.data["pe:auth_epoch:u-1"] = "1"
    assert _call(auth_app, method, path, _tok(rsa_keypair, ae=0)).status_code == 401
    assert _call(auth_app, method, path, _tok(rsa_keypair, ae=1)).status_code not in (401, 503)


def test_store_down_is_503_not_a_revocation(store, auth_app, rsa_keypair):
    store.data["pe:auth_session:dev-a"] = "active"
    store.fail = True
    assert auth_app.get("/aois", headers=_tok(rsa_keypair)).status_code == 503


def test_session_less_token_inside_the_transition_window(store, auth_app, rsa_keypair, monkeypatch):
    from datetime import datetime, timedelta, timezone
    monkeypatch.setenv("INSAR_LEGACY_SESSIONLESS_TOKENS_UNTIL",
                       (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat())
    assert auth_app.get("/aois", headers=_tok(rsa_keypair, sid=None)).status_code == 200
    store.data["pe:auth_epoch:u-1"] = "1"                    # still account-revocable
    assert auth_app.get("/aois", headers=_tok(rsa_keypair, sid=None)).status_code == 401


@pytest.mark.parametrize("path", ["/aois/", "/risk-summary/?aoi=huruma", "/aoi/huruma/bundle/"])
def test_trailing_slash_aliases_never_serve_without_auth(store, auth_app, path):
    """Starlette redirects (307) a trailing-slash alias to the canonical route — which then
    enforces the check. The alias itself must not answer with data."""
    r = auth_app.get(path, follow_redirects=False)
    assert r.status_code in (307, 401, 404)
    if r.status_code == 307:
        assert auth_app.get(path, follow_redirects=True).status_code == 401


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_other_methods_are_not_routes(store, auth_app, rsa_keypair, method):
    store.data["pe:auth_session:dev-a"] = "active"
    for path in ("/aois", "/aoi/huruma/bundle", "/risk-summary?aoi=huruma"):
        assert _call(auth_app, method, path, {}).status_code == 405


def test_health_stays_public(store, auth_app):
    assert auth_app.get("/health").status_code == 200


def test_no_checkpoint_is_503_on_every_route(store, auth_app, rsa_keypair):
    """A store not (yet) verified whole — flushed, restored, worker down — is an outage for
    every protected route: 503, never data, never read as "still valid"."""
    store.data["pe:auth_session:dev-a"] = "active"
    del store.data["pe:auth_store:checkpoint"]
    for method, path in ROUTES:
        r = _call(auth_app, method, path, _tok(rsa_keypair))
        assert r.status_code == 503, path
        assert b"huruma" not in r.content
    store.data["pe:auth_store:checkpoint"] = "garbage"
    assert _call(auth_app, "GET", "/aois", _tok(rsa_keypair)).status_code == 503
    store.data["pe:auth_store:checkpoint"] = "ok"
    assert _call(auth_app, "GET", "/aois", _tok(rsa_keypair)).status_code == 200


def test_a_real_redis_restart_and_stale_restore_fail_closed(auth_app, rsa_keypair, monkeypatch, tmp_path):
    """Real redis-server (private socket): revoked after a snapshot, then the stale snapshot
    restored — its "active" marker is back but the expired checkpoint keeps it refused."""
    import shutil, subprocess
    import redis
    if not shutil.which("redis-server"):
        pytest.skip("redis-server not installed")
    sock = tmp_path / "r.sock"

    def start():
        p = subprocess.Popen(["redis-server", "--port", "0", "--unixsocket", str(sock), "--dir",
                              str(tmp_path), "--save", "", "--appendonly", "no"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                if redis.Redis(unix_socket_path=str(sock)).ping():
                    return p
            except redis.RedisError:
                time.sleep(0.05)
        raise RuntimeError("redis-server did not start")

    import app.auth_epoch as ae
    monkeypatch.setenv("INSAR_AUTH_EPOCH_REDIS_URL", f"unix://{sock}?db=0")
    monkeypatch.setattr(ae, "_client", None)
    proc = start()
    try:
        c = redis.Redis(unix_socket_path=str(sock), decode_responses=True)
        c.set("pe:auth_store:checkpoint", "ok", px=1500)
        c.set("pe:auth_session:dev-a", "active")
        assert auth_app.get("/aois", headers=_tok(rsa_keypair)).status_code == 200
        c.save()
        shutil.copy(tmp_path / "dump.rdb", tmp_path / "stale.rdb")
        c.set("pe:auth_session:dev-a", "revoked")
        assert auth_app.get("/aois", headers=_tok(rsa_keypair)).status_code == 401
        proc.terminate(); proc.wait(10)
        monkeypatch.setattr(ae, "_client", None)
        assert auth_app.get("/aois", headers=_tok(rsa_keypair)).status_code == 503   # down
        time.sleep(1.6)
        shutil.copy(tmp_path / "stale.rdb", tmp_path / "dump.rdb")
        proc = start()
        monkeypatch.setattr(ae, "_client", None)
        c = redis.Redis(unix_socket_path=str(sock), decode_responses=True)
        assert c.get("pe:auth_session:dev-a") == "active"                # stale marker restored
        assert auth_app.get("/aois", headers=_tok(rsa_keypair)).status_code == 503
    finally:
        proc.terminate(); proc.wait(10)
