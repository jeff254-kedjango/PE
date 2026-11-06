"""Weespas' OWN routes fail closed in bounded time, on REAL PostgreSQL.

Commerce and InSAR are decided on the authority pool (test_authority_failures.py). Weespas' own
routes — /auth/me and every other get_current_user route — decide on the REQUEST pool
(core/database.make_request_engine), behind the analytics session middleware, which writes on
the same pool before the route runs. That pool used to have no connect bound and no statement
bound, so (the downstream_revocation_e2e.py ReadTimeout):

  * a primary that stops answering (host down, partition, SYNs dropped — on WSL2's mirrored
    networking even a stopped local PostgreSQL) held each connection attempt for the kernel's
    SYN retries, ~130 s: /auth/me hung instead of answering 503;
  * a lock on users (DDL, a migration) held the analytics INSERT and the decision for as long
    as the lock was held.

A primary that accepts TCP and never speaks stands in for an unreachable one deterministically:
libpq's connect_timeout covers the whole handshake. Every request below runs in a thread with a
deadline, so a regression fails here instead of hanging the suite.
"""
from __future__ import annotations

import socket
import subprocess
import threading
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from PE.weespas.core.config import settings
from PE.weespas.core.database import (
    Base, get_db, make_authority_engine, make_request_engine,
)
from PE.weespas.main import app
from PE.weespas.middleware import session as analytics_middleware
from PE.weespas.services import session_authority, session_service
from PE.weespas.services.auth_service import create_access_token
from tests.auth_helpers import make_user
from tests.postgres.conftest import PgCluster, _pg_bin, _require_or_skip
from tests.postgres.test_authority_failures import _decide, world  # noqa: F401  (fixture)


def _within(seconds: float, fn):
    """fn()'s result, or fail if it has not returned after `seconds` (it is left running)."""
    out: dict = {}

    def run():
        try:
            out["value"] = fn()
        except BaseException as exc:   # re-raised below, in the test's thread
            out["error"] = exc
    t0 = time.monotonic()
    th = threading.Thread(target=run, daemon=True)
    th.start()
    th.join(seconds)
    assert not th.is_alive(), f"still waiting after {seconds}s — unbounded"
    if "error" in out:
        raise out["error"]
    return out["value"], time.monotonic() - t0


@pytest.fixture
def silent_primary():
    """A 'PostgreSQL' that completes the TCP handshake and then never says a word."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(64)                     # never accept()ed: the kernel queues, nobody answers
    yield f"postgresql+psycopg2://nobody@127.0.0.1:{srv.getsockname()[1]}/weespas"
    srv.close()


@pytest.fixture
def on_request_pool(monkeypatch):
    """Point get_db AND the analytics middleware at a request-pool engine for `url`, exactly as
    production builds it (make_request_engine)."""
    engines = []

    def use(url: str):
        eng = make_request_engine(url)
        engines.append(eng)
        SM = sessionmaker(bind=eng, autoflush=False, autocommit=False)

        def _db():
            db = SM()
            try:
                yield db
            finally:
                db.close()
        app.dependency_overrides[get_db] = _db
        monkeypatch.setattr(analytics_middleware, "SessionLocal", SM)
        return SM
    yield use
    app.dependency_overrides.pop(get_db, None)
    for eng in engines:
        eng.dispose()


def _me(client: TestClient, uid: str, sid: str):
    return client.get("/api/v1/auth/me",
                      headers={"Authorization": f"Bearer {create_access_token(uid, 'user', 0, sid)}"})


# ---- the request pool's connect is bounded -----------------------------------------------------

def test_a_decision_on_the_request_pool_against_a_silent_primary_is_a_prompt_unavailable(
        silent_primary):
    SM = sessionmaker(bind=make_request_engine(silent_primary))
    answer, took = _within(10, lambda: _decide(SM, "any-user", "any-sid"))
    assert answer == "unavailable" and took < 5, (answer, took)


def test_auth_me_against_a_silent_primary_is_a_prompt_503_not_a_hang(silent_primary, on_request_pool):
    """The E2E failure itself: the analytics write, then the decision, each one connection
    attempt — each bounded (DB_CONNECT_TIMEOUT_S, default 2 s), so the request answers 503."""
    on_request_pool(silent_primary)
    client = TestClient(app)
    r, took = _within(15, lambda: _me(client, "any-user", "any-sid"))
    assert r.status_code == 503 and r.json()["detail"]["code"] == "authorization_unavailable", r.text
    assert r.headers.get("retry-after") == "2"
    assert took < 7, took                         # two connection attempts of ~2 s, not ~130 s


# ---- the request pool's decision is bounded, and only the decision ------------------------------

def test_the_decision_on_the_request_pool_is_statement_bounded_and_the_bound_is_released(world):
    SM = sessionmaker(bind=make_request_engine(world["url"]))
    with SM() as db:
        assert session_authority._needs_decision_bound(db)
        session_authority.decide(db, {"sub": world["uid"], "sid": world["a"], "ae": 0})
        # Same transaction, after the decision: the route's own statements are not bounded.
        assert db.execute(text("SHOW statement_timeout")).scalar() == "0"
    auth = make_authority_engine(world["url"])
    with sessionmaker(bind=auth)() as db:
        assert not session_authority._needs_decision_bound(db)   # already bounded: no extra SET
    auth.dispose()


def test_a_request_pool_decision_blocked_by_a_lock_is_a_bounded_unavailable(world, monkeypatch):
    monkeypatch.setattr(settings, "authority_db_statement_timeout_ms", 300)
    SM = sessionmaker(bind=make_request_engine(world["url"]))
    locker = create_engine(world["url"]).connect()
    tx = locker.begin()
    locker.execute(text("LOCK TABLE users IN ACCESS EXCLUSIVE MODE"))
    try:
        answer, took = _within(10, lambda: _decide(SM, world["uid"], world["a"]))
    finally:
        tx.rollback()
        locker.close()
    assert answer == "unavailable" and took < 2, (answer, took)
    assert _decide(SM, world["uid"], world["a"]) == "accept"


def test_the_analytics_write_blocked_by_a_lock_is_skipped_in_bounded_time(world, monkeypatch):
    """It runs before every route: a lock on users (its FK) must not hold the request."""
    monkeypatch.setattr(analytics_middleware, "SessionLocal",
                        sessionmaker(bind=make_request_engine(world["url"])))
    locker = create_engine(world["url"]).connect()
    tx = locker.begin()
    locker.execute(text("LOCK TABLE users IN ACCESS EXCLUSIVE MODE"))
    try:
        out, took = _within(10, lambda: analytics_middleware._upsert_session(
            "a-new-visitor-token", "127.0.0.1", "pytest", world["uid"]))
    finally:
        tx.rollback()
        locker.close()
    assert out == (None, False) and took < 3, (out, took)


def test_auth_me_under_a_lock_on_users_is_a_bounded_503_then_recovers(world, on_request_pool,
                                                                      monkeypatch):
    monkeypatch.setattr(settings, "authority_db_statement_timeout_ms", 300)
    on_request_pool(world["url"])
    with world["SM"]() as db:
        session_service.revoke(db, world["uid"], world["b"])
    client = TestClient(app)                       # no analytics cookie: the INSERT path
    locker = create_engine(world["url"]).connect()
    tx = locker.begin()
    locker.execute(text("LOCK TABLE users IN ACCESS EXCLUSIVE MODE"))
    try:
        for sid in (world["a"], world["b"]):
            r, took = _within(10, lambda: _me(client, world["uid"], sid))
            assert r.status_code == 503 and took < 4, (sid, r.status_code, took)
    finally:
        tx.rollback()
        locker.close()
    assert _me(client, world["uid"], world["a"]).status_code == 200
    assert _me(client, world["uid"], world["b"]).status_code == 401


# ---- PostgreSQL stopped and restarted, through the request pool --------------------------------

def test_request_pool_outage_is_503_for_everyone_and_recovery_keeps_the_revocation(on_request_pool):
    if _pg_bin() is None:
        _require_or_skip("PostgreSQL not installed")
    cluster = PgCluster()
    cluster.start()
    try:
        cluster.admin("CREATE DATABASE solo")
        url = cluster.url("solo")
        setup = create_engine(url)
        Base.metadata.create_all(setup)
        with sessionmaker(bind=setup)() as db:
            uid = make_user(db).id
            live = session_service.create_session(db, uid).id
            dead = session_service.create_session(db, uid).id
            session_service.revoke(db, uid, dead)
        setup.dispose()

        on_request_pool(url)
        client = TestClient(app)
        assert _me(client, uid, live).status_code == 200
        assert _me(client, uid, dead).status_code == 401

        subprocess.run([cluster.bin / "pg_ctl", "-D", cluster.dir / "data", "-m", "immediate", "stop"],
                       check=True, capture_output=True)
        for sid in (live, dead, live):             # the pool's dead connections, then reconnects
            r, took = _within(15, lambda: _me(client, uid, sid))
            assert r.status_code == 503 and r.json()["detail"]["code"] == "authorization_unavailable"
            assert took < 7, took

        cluster.start_existing()
        r, _ = _within(15, lambda: _me(client, uid, live))
        assert r.status_code == 200, r.text
        assert _me(client, uid, dead).status_code == 401
    finally:
        cluster.stop()


# ---- established connections: a vanished primary is an error in seconds ----------------------

@pytest.mark.parametrize("factory", [make_request_engine, make_authority_engine])
def test_established_connections_carry_tcp_liveness_bounds(world, factory):
    """A primary that vanishes WITHOUT a reset (host crash, partition, failover) leaves a query in
    flight waiting for TCP retransmission to give up (~15 min); statement_timeout cannot help, the
    server is gone. libpq's keepalives + tcp_user_timeout bound it (measured with real packet loss:
    dev/e2e/db_partition_check.py). Read back from libpq on a real connection: it accepted them."""
    eng = factory(world["url"])
    try:
        with eng.connect() as c:
            dsn = c.connection.dbapi_connection.get_dsn_parameters()
        expected = (settings.db_tcp_user_timeout_ms if factory is make_request_engine
                    else settings.authority_db_tcp_user_timeout_ms)
        assert dsn.get("keepalives") == "1"
        assert int(dsn.get("keepalives_idle", 0)) >= 1 and int(dsn.get("keepalives_interval", 0)) >= 1
        assert int(dsn.get("tcp_user_timeout", 0)) == expected > 0
    finally:
        eng.dispose()


def test_sign_in_with_the_database_unreachable_is_a_503_not_a_500(silent_primary, on_request_pool):
    """A route that queries the database directly (sign-in) answers the same way an authorization
    decision does when the database cannot be reached: 503 + Retry-After, in bounded time. It
    used to be an unhandled OperationalError — a 500 (measured during an outage under load)."""
    on_request_pool(silent_primary)
    client = TestClient(app)
    r, took = _within(15, lambda: client.post("/api/v1/auth/login",
                                              json={"email": "someone@example.org", "password": "x" * 12}))
    assert r.status_code == 503, (r.status_code, r.text)
    assert r.json()["detail"]["code"] == "service_unavailable" and r.headers.get("retry-after") == "2"
    assert took < 7, took
