"""The zero-window guarantee on the REAL authority engine (core/database.make_authority_engine),
on real PostgreSQL.

test_authority_concurrency.py proves the linearization point with an ordinary test engine. The
engine commerce and InSAR are actually answered from is configured differently — autocommit (a
decision is one statement, its own transaction: no BEGIN / ROLLBACK round trips), a statement
timeout, the standby refusal at connect — so the guarantee is proved again here, on it, through
POST /internal/auth/introspect as well as session_authority.decide:

  * while a revocation is uncommitted, decisions accept (in flight, ordered before it) and do not
    wait on the row lock; the first decision after COMMIT refuses;
  * an account-wide revocation likewise;
  * stress: no decision that STARTED after revoke() returned ever accepts;
  * a warm decision sends PostgreSQL exactly the pre-ping and the decision — no BEGIN / ROLLBACK
    (read from the server's own statement log).
"""
from __future__ import annotations

import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from PE.weespas.core.config import settings
from PE.weespas.core.database import get_authority_db, make_authority_engine
from PE.weespas.main import app
from PE.weespas.models.auth_session import AuthSession
from PE.weespas.models.user import User
from PE.weespas.services import session_authority, session_service
from PE.weespas.services.auth_service import (
    create_commerce_token, create_insar_telemetry_token, revoke_all_tokens,
)
from tests.auth_helpers import make_user

C_SECRET = "commerce-introspection-secret-for-pg-tests-0123456"
I_SECRET = "insar-introspection-secret-for-pg-tests-0123456789"


@pytest.fixture
def authority(pg, monkeypatch):
    """POST /internal/auth/introspect answered from the production authority engine."""
    url, _, SM = pg
    eng = make_authority_engine(url)
    ASM = sessionmaker(bind=eng, autoflush=False, autocommit=False)

    def _override():
        db = ASM()
        try:
            yield db
        finally:
            db.close()
    app.dependency_overrides[get_authority_db] = _override
    monkeypatch.setattr(settings, "commerce_introspection_secret", C_SECRET)
    monkeypatch.setattr(settings, "insar_introspection_secret", I_SECRET)
    with SM() as db:
        uid = make_user(db).id
        sids = {k: session_service.create_session(db, uid, user_agent=f"device-{k}").id for k in "ABC"}
    yield dict(url=url, SM=SM, ASM=ASM, engine=eng, uid=uid, sids=sids)
    app.dependency_overrides.pop(get_authority_db, None)
    eng.dispose()


def _decide(ASM, uid, sid, epoch=0) -> str:
    with ASM() as db:
        try:
            session_authority.decide(db, {"sub": uid, "sid": sid, "ae": epoch}, load_roles=False)
            return "accept"
        except session_authority.SessionRejected:
            return "refuse"
        except session_authority.AuthorityUnavailable:
            return "unavailable"


def _downstream(client, uid, sid, epoch=0) -> tuple[str, str]:
    out = []
    for tok, secret in ((create_commerce_token(uid, epoch=epoch, sid=sid), C_SECRET),
                        (create_insar_telemetry_token(uid, epoch=epoch, sid=sid), I_SECRET)):
        r = client.post("/internal/auth/introspect", json={"token": tok},
                        headers={"X-Service-Secret": secret})
        out.append("unavailable" if r.status_code != 200 else ("accept" if r.json()["active"] else "refuse"))
    return tuple(out)


def test_the_authority_engine_is_autocommit_and_read_committed(authority):
    with authority["engine"].connect() as c:
        assert c.connection.dbapi_connection.autocommit is True
        assert c.execute(text("SHOW transaction_isolation")).scalar() == "read committed"
        assert c.execute(text("SHOW statement_timeout")).scalar() == \
            f"{int(settings.authority_db_statement_timeout_ms)}ms"


def test_the_linearization_point_is_the_commit_on_the_authority_engine(authority):
    a, uid, b = authority, authority["uid"], authority["sids"]["B"]
    client = TestClient(app)
    revoker = a["SM"]()
    revoker.query(AuthSession).filter(AuthSession.id == b).update(
        {AuthSession.revoked_at: text("now()")}, synchronize_session=False)
    revoker.flush()                                         # row locked, NOT committed
    t0 = time.monotonic()
    assert _decide(a["ASM"], uid, b) == "accept"
    assert _downstream(client, uid, b) == ("accept", "accept")
    assert time.monotonic() - t0 < 1.0                      # never waited on the row lock
    revoker.commit()
    revoker.close()
    assert _decide(a["ASM"], uid, b) == "refuse"            # the very next decision
    assert _downstream(client, uid, b) == ("refuse", "refuse")
    assert _decide(a["ASM"], uid, a["sids"]["A"]) == "accept"   # device isolation
    assert _downstream(client, uid, a["sids"]["C"]) == ("accept", "accept")


def test_an_account_wide_revocation_on_the_authority_engine(authority):
    a, uid, sids = authority, authority["uid"], authority["sids"]
    client = TestClient(app)
    revoker = a["SM"]()
    session_service.end_other_sessions(revoker, uid, sids["A"])
    revoke_all_tokens(revoker, revoker.get(User, uid))
    revoker.flush()
    assert all(_decide(a["ASM"], uid, s) == "accept" for s in sids.values())
    revoker.commit()
    revoker.close()
    for s in sids.values():
        assert _decide(a["ASM"], uid, s, epoch=0) == "refuse"
        assert _downstream(client, uid, s, epoch=0) == ("refuse", "refuse")
    assert _decide(a["ASM"], uid, sids["A"], epoch=1) == "accept"


def test_no_decision_started_after_the_commit_ever_accepts_on_the_authority_engine(authority):
    """8 threads decide through the authority engine (half direct, half over HTTP introspection,
    each with its own pooled autocommit connection) while the session is revoked. Every decision
    that STARTED after revoke() returned refused — over many trials."""
    a, uid = authority, authority["uid"]
    client = TestClient(app)
    violations, total_after = [], 0
    for trial in range(15):
        with a["SM"]() as db:
            sid = session_service.create_session(db, uid, user_agent=f"trial-{trial}").id
        stop, lock, records, committed_at = threading.Event(), threading.Lock(), [], [None]

        def decider(kind):
            while not stop.is_set():
                start = time.monotonic()
                res = _decide(a["ASM"], uid, sid) if kind == "direct" else \
                    _downstream(client, uid, sid)[0 if kind == "commerce" else 1]
                with lock:
                    records.append((start, res))

        kinds = ["direct", "commerce", "insar", "direct"] * 2
        with ThreadPoolExecutor(len(kinds)) as pool:
            futs = [pool.submit(decider, k) for k in kinds]
            time.sleep(0.15)
            with a["SM"]() as db:
                assert session_service.revoke(db, uid, sid).outcome == session_service.REVOKED
            committed_at[0] = time.monotonic()
            time.sleep(0.25)
            stop.set()
            for f in futs:
                f.result()
        after = [r for (t, r) in records if t > committed_at[0]]
        before = [r for (t, r) in records if t <= committed_at[0]]
        assert before and "accept" in before          # the session really was in use
        total_after += len(after)
        violations += [r for r in after if r != "refuse"]
    assert total_after > 100, total_after
    assert violations == [], violations[:5]


def test_a_warm_decision_is_the_ping_and_the_select_and_nothing_else(authority, pg_cluster):
    """Read from PostgreSQL's own statement log: no BEGIN / ROLLBACK around the decision."""
    a, uid, b = authority, authority["uid"], authority["sids"]["B"]
    db_name = a["url"].rsplit("/", 1)[1]
    pg_cluster.admin(f"ALTER DATABASE {db_name} SET log_statement = 'all'")
    a["engine"].dispose()                                   # new connections pick the setting up
    assert _decide(a["ASM"], uid, b) == "accept"            # warm the pool (connect + checks)
    marker = f"pe-marker-{uuid.uuid4().hex}"
    with a["engine"].connect() as c:
        c.execute(text(f"SELECT '{marker}-start'"))
    assert _decide(a["ASM"], uid, b) == "accept"
    with a["engine"].connect() as c:
        c.execute(text(f"SELECT '{marker}-end'"))
    pg_cluster.admin(f"ALTER DATABASE {db_name} RESET log_statement")
    time.sleep(0.3)
    log = (pg_cluster.dir / "log").read_text()
    # Everything PostgreSQL logged after the start marker's line and before the end marker's (a
    # statement may span several log lines: SQLAlchemy formats its SELECTs over several).
    window = log[log.index("\n", log.index(f"{marker}-start")):log.index(f"{marker}-end")]
    stmts = [line.split("statement:", 1)[1].strip() for line in window.splitlines() if "statement:" in line]
    # pings bracket every checkout; the decision is the one SELECT on users / auth_sessions
    assert [s for s in stmts if s.upper().startswith(("BEGIN", "ROLLBACK", "COMMIT", "SET"))] == [], stmts
    assert window.count("FROM users") == 1, window
