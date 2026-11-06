"""Per-account rate limiting against a REAL Redis.

test_ratelimit.py proves the limiter's decisions with an in-memory stand-in. Rate limiting is the
InSAR data API's only Redis-dependent production path, so this file proves the same contract
against a real redis-server: a private one on a unix socket in pytest's tmp dir (nothing shared, no
TCP port), reached through the module's OWN client construction from REDIS_URL — the INCR + EXPIRE
pipeline, the per-account buckets, the window's TTL actually set in Redis — and the fail-OPEN
posture when that Redis goes away mid-life (requests keep being served, in bounded time).
"""
from __future__ import annotations

import shutil
import subprocess
import time

import pytest


def _auth(tok: str) -> dict:
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture
def real_redis(tmp_path):
    if not shutil.which("redis-server"):
        pytest.skip("redis-server not installed")      # CI refuses this skip (ci/pytest_pe_guard.py)
    import redis

    sock = tmp_path / "r.sock"
    proc = subprocess.Popen(["redis-server", "--port", "0", "--unixsocket", str(sock), "--dir", str(tmp_path),
                             "--save", "", "--appendonly", "no"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    client = redis.Redis(unix_socket_path=str(sock))
    for _ in range(200):
        try:
            if client.ping():
                break
        except redis.RedisError:
            time.sleep(0.025)
    else:
        proc.kill()
        pytest.fail("private redis-server did not start")
    yield proc, client, f"unix://{sock}"
    client.close()
    if proc.poll() is None:
        proc.terminate()
        proc.wait(timeout=10)


def _arm(monkeypatch, url: str, limit: int, window: int) -> None:
    """Configure the (already reloaded) app the way REDIS_URL / INSAR_RATE_* would, and let the
    limiter build its client from that URL on the next request."""
    import app.config as cfg
    import app.ratelimit as rl

    monkeypatch.setattr(cfg, "REDIS_URL", url)
    monkeypatch.setattr(cfg, "INSAR_RATE_LIMIT", limit)
    monkeypatch.setattr(cfg, "INSAR_RATE_WINDOW_S", window)
    monkeypatch.setattr(rl, "_redis", None)
    monkeypatch.setattr(rl, "_redis_init", False)


def test_real_redis_throttles_each_account_in_its_own_window(auth_app, make_token, monkeypatch, real_redis):
    _proc, client, url = real_redis
    _arm(monkeypatch, url, limit=3, window=60)
    a, b = make_token(sub="rl-user-A"), make_token(sub="rl-user-B")
    assert [auth_app.get("/aois", headers=_auth(a)).status_code for _ in range(4)] == [200, 200, 200, 429]
    over = auth_app.get("/aois", headers=_auth(a))
    assert over.status_code == 429 and over.headers["Retry-After"] == "60"
    assert auth_app.get("/aois", headers=_auth(b)).status_code == 200          # its own bucket

    keys = sorted(k.decode() for k in client.keys("insar:rl:*"))
    assert [k.rsplit(":", 1)[0] for k in keys] == ["insar:rl:rl-user-A", "insar:rl:rl-user-B"]
    by_sub = {k.rsplit(":", 1)[0]: k for k in keys}
    assert int(client.get(by_sub["insar:rl:rl-user-A"])) == 5                    # every request counted
    assert 0 < client.ttl(by_sub["insar:rl:rl-user-A"]) <= 60                    # the window expires


def test_real_redis_going_away_fails_open_in_bounded_time(auth_app, make_token, monkeypatch, real_redis):
    proc, _client, url = real_redis
    _arm(monkeypatch, url, limit=2, window=60)
    tok = make_token(sub="rl-user-C")
    assert [auth_app.get("/aois", headers=_auth(tok)).status_code for _ in range(3)] == [200, 200, 429]

    proc.terminate()
    proc.wait(timeout=10)
    t0 = time.monotonic()
    # Over the limit a moment ago — but with the limiter's Redis gone the API keeps serving
    # (authentication still gates access), and each request waits at most the client timeout.
    assert [auth_app.get("/aois", headers=_auth(tok)).status_code for _ in range(3)] == [200, 200, 200]
    assert time.monotonic() - t0 < 5
