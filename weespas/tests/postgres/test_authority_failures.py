"""The session authority under failure, on REAL PostgreSQL: it refuses (503) whenever it cannot
decide from the primary, promptly, and never answers from anything else.

  * a real hot standby (pg_basebackup + streaming replication), with replay PAUSED so it is
    demonstrably stale: a decision there would accept a revoked session — the authority refuses
    to decide on it at all;
  * the decision statement blocked (an ACCESS EXCLUSIVE lock) → statement_timeout → 503;
  * the authority pool exhausted → bounded wait → 503, then recovery;
  * PostgreSQL stopped (a private cluster) → 503 at once; restarted → the revocation is still
    there, and the healthy session works again.
"""
from __future__ import annotations

import shutil
import subprocess
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from PE.weespas.core.config import settings
from PE.weespas.core.database import Base, get_authority_db, get_db, make_authority_engine
from PE.weespas.main import app
from PE.weespas.services import session_authority, session_service
from PE.weespas.services.auth_service import create_commerce_token
from tests.auth_helpers import make_user
from tests.postgres.conftest import PgCluster, _free_port, _pg_bin, _require_or_skip

C_SECRET = "commerce-introspection-secret-for-pg-tests-0123456"


def _decide(SM, uid, sid) -> str:
    with SM() as db:
        try:
            session_authority.decide(db, {"sub": uid, "sid": sid, "ae": 0})
            return "accept"
        except session_authority.SessionRejected:
            return "refuse"
        except session_authority.AuthorityUnavailable:
            return "unavailable"


@pytest.fixture
def world(pg):
    url, engine, SM = pg
    with SM() as db:
        uid = make_user(db).id
        a = session_service.create_session(db, uid).id
        b = session_service.create_session(db, uid).id
    return dict(url=url, SM=SM, uid=uid, a=a, b=b)


def _introspect_via(SM, token):
    """POST /internal/auth/introspect with the authority pointed at `SM`."""
    def _override():
        db = SM()
        try:
            yield db
        finally:
            db.close()
    app.dependency_overrides[get_authority_db] = _override
    try:
        settings.commerce_introspection_secret = C_SECRET
        return TestClient(app).post("/internal/auth/introspect", json={"token": token},
                                    headers={"X-Service-Secret": C_SECRET})
    finally:
        settings.commerce_introspection_secret = ""
        app.dependency_overrides.pop(get_authority_db, None)


# ---- a hot standby is never an authority ---------------------------------------------------

@pytest.fixture
def standby(pg_cluster, world):
    """A streaming replica of the test cluster, on its own port."""
    bin_ = _pg_bin()
    if not shutil.which(str(bin_ / "pg_basebackup")):
        _require_or_skip("pg_basebackup not installed")
    data = pg_cluster.dir / f"standby-{time.monotonic_ns()}"
    port = _free_port()
    r = subprocess.run([bin_ / "pg_basebackup", "-h", "127.0.0.1", "-p", str(pg_cluster.port), "-U", "pgtest",
                        "-D", data, "-R", "-X", "stream"], capture_output=True, text=True)
    if r.returncode != 0:
        _require_or_skip(f"pg_basebackup failed: {r.stderr[-300:]}")
    started = subprocess.run([bin_ / "pg_ctl", "-D", data, "-w", "-l", pg_cluster.dir / f"{data.name}.log",
                              "-o", f"-p {port} -c listen_addresses=127.0.0.1 -k {pg_cluster.dir} -c hot_standby=on -c max_connections=200",
                              "start"], capture_output=True, text=True)
    if started.returncode != 0:
        raise AssertionError((pg_cluster.dir / f"{data.name}.log").read_text()[-2000:])
    db_name = world["url"].rsplit("/", 1)[1]
    yield f"postgresql+psycopg2://pgtest@127.0.0.1:{port}/{db_name}"
    subprocess.run([bin_ / "pg_ctl", "-D", data, "-m", "immediate", "stop"], capture_output=True)
    shutil.rmtree(data, ignore_errors=True)


def test_a_lagging_standby_would_accept_a_revoked_session_so_it_is_never_asked(world, standby):
    uid, b = world["uid"], world["b"]
    raw = create_engine(standby, isolation_level="AUTOCOMMIT")       # no guard: what a replica says
    deadline = time.time() + 30
    while time.time() < deadline:                                   # caught up with the setup
        with raw.connect() as c:
            if c.execute(text("SELECT count(*) FROM auth_sessions WHERE id = :b"), {"b": b}).scalar():
                break
        time.sleep(0.1)
    with raw.connect() as c:
        assert c.execute(text("SELECT pg_is_in_recovery()")).scalar() is True
        c.execute(text("SELECT pg_wal_replay_pause()"))             # the standby falls behind

    with world["SM"]() as db:                                       # revoked on the PRIMARY
        assert session_service.revoke(db, uid, b).outcome == session_service.REVOKED
    with raw.connect() as c:                                        # the standby still says active
        assert c.execute(text("SELECT revoked_at FROM auth_sessions WHERE id = :b"), {"b": b}).scalar() is None

    # The authority's engine refuses the standby at connect: no decision, 503 — not "accept".
    guarded = sessionmaker(bind=make_authority_engine(standby))
    assert _decide(guarded, uid, b) == "unavailable"
    assert _decide(guarded, uid, world["a"]) == "unavailable"       # not even for a live session
    r = _introspect_via(guarded, create_commerce_token(uid, sid=b))
    assert r.status_code == 503
    # The primary decides correctly.
    assert _decide(world["SM"], uid, b) == "refuse" and _decide(world["SM"], uid, world["a"]) == "accept"
    with raw.connect() as c:
        c.execute(text("SELECT pg_wal_replay_resume()"))
    raw.dispose()


def test_the_authority_engine_runs_read_committed_on_the_primary(world):
    eng = make_authority_engine(world["url"])
    with sessionmaker(bind=eng)() as db:
        assert session_authority.primary_reachable(db) == {
            "database": "ok", "primary": True, "isolation": "read committed"}
    eng.dispose()


# ---- blocked statements and an exhausted pool ------------------------------------------------

def test_a_blocked_decision_times_out_into_a_503(world, monkeypatch):
    monkeypatch.setattr(settings, "authority_db_statement_timeout_ms", 300)
    eng = make_authority_engine(world["url"])
    SM = sessionmaker(bind=eng)
    locker = create_engine(world["url"]).connect()
    tx = locker.begin()
    locker.execute(text("LOCK TABLE users IN ACCESS EXCLUSIVE MODE"))
    t0 = time.monotonic()
    assert _decide(SM, world["uid"], world["a"]) == "unavailable"
    took = time.monotonic() - t0
    tx.rollback()
    locker.close()
    assert took < 2.0, took
    assert _decide(SM, world["uid"], world["a"]) == "accept"
    eng.dispose()


def test_an_exhausted_authority_pool_refuses_within_its_bound(world, monkeypatch):
    monkeypatch.setattr(settings, "authority_db_pool_size", 2)
    monkeypatch.setattr(settings, "authority_db_max_overflow", 0)
    monkeypatch.setattr(settings, "authority_db_pool_timeout_s", 0.3)
    eng = make_authority_engine(world["url"])
    SM = sessionmaker(bind=eng)
    held = [eng.connect() for _ in range(2)]
    t0 = time.monotonic()
    assert _decide(SM, world["uid"], world["a"]) == "unavailable"
    r = _introspect_via(SM, create_commerce_token(world["uid"], sid=world["a"]))
    took = time.monotonic() - t0
    assert r.status_code == 503 and took < 2.0, (r.status_code, took)
    for c in held:
        c.close()
    assert _decide(SM, world["uid"], world["a"]) == "accept"
    eng.dispose()


# ---- PostgreSQL down, and back -----------------------------------------------------------------

def test_postgres_down_is_503_everywhere_and_a_restart_changes_nothing(monkeypatch):
    if _pg_bin() is None:
        _require_or_skip("PostgreSQL not installed")
    cluster = PgCluster()
    cluster.start()
    try:
        cluster.admin("CREATE DATABASE solo")
        url = cluster.url("solo")
        setup = create_engine(url)
        Base.metadata.create_all(setup)
        SetupSM = sessionmaker(bind=setup)
        with SetupSM() as db:
            uid = make_user(db).id
            a = session_service.create_session(db, uid).id
            b = session_service.create_session(db, uid).id
            session_service.revoke(db, uid, b)
        setup.dispose()

        monkeypatch.setattr(settings, "authority_db_connect_timeout_s", 1.0)
        eng = make_authority_engine(url)
        SM = sessionmaker(bind=eng)
        assert _decide(SM, uid, a) == "accept" and _decide(SM, uid, b) == "refuse"

        def _req_db():
            db = SM()
            try:
                yield db
            finally:
                db.close()
        app.dependency_overrides[get_db] = _req_db
        try:
            from PE.weespas.services.auth_service import create_access_token
            client = TestClient(app)
            assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {create_access_token(uid, 'user', 0, a)}"}).status_code == 200

            subprocess.run([cluster.bin / "pg_ctl", "-D", cluster.dir / "data", "-m", "immediate", "stop"],
                           check=True, capture_output=True)
            t0 = time.monotonic()
            for sid in (a, b):
                assert _decide(SM, uid, sid) == "unavailable"
                me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {create_access_token(uid, 'user', 0, sid)}"})
                assert me.status_code == 503 and me.json()["detail"]["code"] == "authorization_unavailable"
            assert _introspect_via(SM, create_commerce_token(uid, sid=a)).status_code == 503
            assert time.monotonic() - t0 < 10

            cluster.start_existing()
            assert _decide(SM, uid, a) == "accept"
            assert _decide(SM, uid, b) == "refuse"                   # durable across the restart
        finally:
            app.dependency_overrides.pop(get_db, None)
        eng.dispose()
    finally:
        cluster.stop()
