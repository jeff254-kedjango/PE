"""Revocation durability on REAL PostgreSQL + REAL Redis: genuine concurrency, dropped
connections, killed processes, store outages.

The property every race test asserts is the milestone's: once a device revocation has been
reported COMPLETE, no credential of that session is accepted by anyone — Weespas (database),
commerce / InSAR (the store, checked exactly as they check it). The PENDING state is asserted
separately, and never passes as complete.
"""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from PE.weespas.core.config import settings
from PE.weespas.core.database import get_db
from PE.weespas.main import app
from PE.weespas.models.auth_session import AuthSession
from PE.weespas.models.revocation_outbox import KIND_SESSION_REVOKED, RevocationEvent
from PE.weespas.models.user import User
from PE.weespas.services import revocation_outbox as outbox
from PE.weespas.services import session_service
from PE.weespas.services.auth_service import create_access_token
from tests.auth_helpers import PASSWORD, make_user
from tests.postgres.conftest import downstream_accepts, reconnect

REPO_ROOT = Path(__file__).resolve().parents[3]   # the repository (…/weespas/tests/postgres/x.py)
API = "/api/v1"


def _drain_all(SM, worker="t-worker"):
    """Make every pending event due now and drain until nothing is left (bounded)."""
    for _ in range(50):
        with SM() as db:
            db.query(RevocationEvent).filter(RevocationEvent.published_at.is_(None)).update(
                {RevocationEvent.next_attempt_at: datetime.now(timezone.utc),
                 RevocationEvent.locked_until: None})
            db.commit()
            res = outbox.drain_once(db, worker)
            if res.claimed == 0:
                return
    raise AssertionError("outbox did not drain")


def _verify(SM):
    with SM() as db:
        return outbox.verify_and_checkpoint(db, worker_id="t-verify")


@pytest.fixture
def account(pg, store):
    """One verified user with three device sessions A, B, C (each marked active)."""
    url, engine, SM = pg
    with SM() as db:
        u = make_user(db)
        uid = u.id
        sids = {k: session_service.create_session(db, uid, user_agent=f"device-{k}").id for k in "ABC"}
    _verify(SM)          # first cycle: establishes the store's incarnation + checkpoint
    return dict(url=url, SM=SM, uid=uid, sids=sids, store=store)


@pytest.fixture
def api(pg):
    _, _, SM = pg

    def _override():
        db = SM()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override
    yield
    app.dependency_overrides.pop(get_db, None)


def _token(uid, sid, epoch=0):
    return create_access_token(uid, "user", epoch, sid)


def _h(tok):
    return {"Authorization": f"Bearer {tok}"}


# ---- one session, two revocations -------------------------------------------------------------

def test_two_concurrent_revocations_of_one_session_are_one_revocation(account):
    SM, uid, b = account["SM"], account["uid"], account["sids"]["B"]
    barrier = threading.Barrier(8, timeout=60)

    def go(_):
        with SM() as db:
            barrier.wait()
            return session_service.revoke(db, uid, b)

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(go, range(8)))
    assert all(r.found for r in results)
    assert sum(r.newly_revoked for r in results) == 1           # exactly one changed the row
    with SM() as db:
        assert db.query(RevocationEvent).filter(RevocationEvent.sid == b).count() == 1
        assert db.get(AuthSession, b).revoked_at is not None
    _drain_all(SM)
    assert downstream_accepts(account["store"].client(), uid, b) == "refuse"


# ---- revocation racing the downstream mint and the token reissue ------------------------------

def test_revocation_racing_downstream_mints_never_leaves_a_usable_token(account, api):
    """Many trials: B mints commerce tokens over HTTP while A revokes B, on separate PG
    connections, lined up by a barrier. After the revocation is COMPLETE: no token minted for
    B in the race is accepted downstream, and Weespas refuses B."""
    SM, uid, store = account["SM"], account["uid"], account["store"]
    for trial in range(12):
        with SM() as db:
            sid = session_service.create_session(db, uid, user_agent=f"race-{trial}").id
        tok_b = _token(uid, sid)
        barrier = threading.Barrier(5, timeout=60)

        def mint(_):
            c = TestClient(app)
            barrier.wait()
            r = c.get(f"{API}/commerce/session-token", headers=_h(tok_b))
            return r.status_code

        def revoke():
            with SM() as db:
                barrier.wait()
                return session_service.revoke(db, uid, sid)

        with ThreadPoolExecutor(5) as pool:
            mints = [pool.submit(mint, i) for i in range(4)]
            rv = pool.submit(revoke).result()
            codes = [m.result() for m in mints]
        assert rv.found
        _drain_all(SM)                                            # → complete
        with SM() as db:
            assert session_service.revocation_status(db, uid, sid)["propagation"] == "complete"
        assert set(codes) <= {200, 401}
        assert downstream_accepts(store.client(), uid, sid) == "refuse", (trial, codes)
        assert TestClient(app).get(f"{API}/auth/me", headers=_h(tok_b)).status_code == 401


def test_revocation_racing_a_reissue_for_the_same_session(account, api):
    """'Refresh': B changes its password (fresh token for B's OWN session) while A revokes B.
    Whatever the order, B's session ends revoked and every token B holds is refused."""
    SM, uid = account["SM"], account["uid"]
    b = account["sids"]["B"]
    tok_b = _token(uid, b)
    barrier = threading.Barrier(2, timeout=60)

    def change_password():
        c = TestClient(app)
        barrier.wait()
        return c.post(f"{API}/auth/change-password", headers=_h(tok_b),
                      json={"old_password": PASSWORD, "new_password": "another-pass-77"})

    def revoke():
        with SM() as db:
            barrier.wait()
            return session_service.revoke(db, uid, b)

    with ThreadPoolExecutor(2) as pool:
        pw = pool.submit(change_password)
        rv = pool.submit(revoke).result()
        pw = pw.result()
    assert rv.found
    _drain_all(SM)
    tokens = [tok_b] + ([pw.json()["token"]] if pw.status_code == 200 else [])
    for t in tokens:
        assert TestClient(app).get(f"{API}/auth/me", headers=_h(t)).status_code == 401
    assert downstream_accepts(account["store"].client(), uid, b) == "refuse"


def test_account_wide_revocation_racing_an_individual_one(account, api):
    """A signs out ALL other devices while (concurrently) B is signed out on its own. B ends
    with exactly one event, the epoch moved exactly once, A keeps a working session."""
    SM, uid, s = account["SM"], account["uid"], account["sids"]
    tok_a = _token(uid, s["A"])
    barrier = threading.Barrier(2, timeout=60)

    def all_others():
        c = TestClient(app)
        barrier.wait()
        return c.delete(f"{API}/me/sessions", headers=_h(tok_a))

    def one():
        with SM() as db:
            barrier.wait()
            return session_service.revoke(db, uid, s["B"])

    with ThreadPoolExecutor(2) as pool:
        ra = pool.submit(all_others)
        rb = pool.submit(one).result()
        ra = ra.result()
    assert ra.status_code == 200 and rb.found
    _drain_all(SM)
    with SM() as db:
        assert db.query(RevocationEvent).filter(RevocationEvent.sid == s["B"]).count() == 1
        assert db.query(RevocationEvent).filter(RevocationEvent.sid == s["C"]).count() == 1
        assert db.get(User, uid).auth_epoch == 1
        assert db.get(AuthSession, s["A"]).revoked_at is None
    c = account["store"].client()
    assert downstream_accepts(c, uid, s["B"], ae=1) == "refuse"
    assert downstream_accepts(c, uid, s["C"], ae=1) == "refuse"
    assert downstream_accepts(c, uid, s["A"], ae=0) == "refuse"      # old epoch
    assert TestClient(app).get(f"{API}/auth/me", headers=_h(ra.json()["token"])).status_code == 200


# ---- workers --------------------------------------------------------------------------------

def test_concurrent_workers_never_claim_the_same_event_and_lose_none(account):
    SM, uid = account["SM"], account["uid"]
    with SM() as db:
        sids = [session_service.create_session(db, uid).id for _ in range(240)]
    with SM() as db:
        for sid in sids:
            db.query(AuthSession).filter(AuthSession.id == sid).update(
                {AuthSession.revoked_at: datetime.now(timezone.utc)})
            outbox.record_session_revoked(db, uid, sid)
        db.commit()
    claims: dict[str, list[int]] = {}
    barrier = threading.Barrier(6, timeout=60)

    def worker(n):
        wid = f"w{n}"
        mine = claims.setdefault(wid, [])
        barrier.wait()
        with SM() as db:
            while True:
                rows = outbox.claim(db, wid, limit=7)
                if not rows:
                    return
                mine.extend(r.id for r in rows)
                client = account["store"].client()
                for ev in rows:
                    inc, seq = outbox.apply_to_store(client, ev)
                    outbox._ack(db, ev.id, inc, seq)

    with ThreadPoolExecutor(6) as pool:
        list(pool.map(worker, range(6)))
    all_claimed = [i for ids in claims.values() for i in ids]
    assert len(all_claimed) == len(set(all_claimed)) == 240         # SKIP LOCKED: no overlap
    assert sum(1 for ids in claims.values() if ids) >= 2            # really shared the work
    with SM() as db:
        assert db.query(RevocationEvent).filter(RevocationEvent.published_at.is_(None)).count() == 0
        seqs = [s for (s,) in db.query(RevocationEvent.redis_write_seq).filter(
            RevocationEvent.sid.in_(sids)).all()]
    assert len(set(seqs)) == 240                                    # each write its own seq
    c = account["store"].client()
    assert all(c.get(f"pe:auth_session:{sid}") == "revoked" for sid in sids)


def test_a_poison_event_is_retained_retried_with_backoff_and_reported(account, monkeypatch):
    SM = account["SM"]
    monkeypatch.setattr(settings, "revocation_retry_base_s", 2.0)
    with SM() as db:
        db.add(RevocationEvent(kind="bogus_kind", user_id=account["uid"],
                               created_at=datetime.now(timezone.utc),
                               next_attempt_at=datetime.now(timezone.utc), attempts=0))
        db.commit()
    gaps = []
    for _ in range(4):
        with SM() as db:
            db.query(RevocationEvent).update({RevocationEvent.next_attempt_at: datetime.now(timezone.utc)})
            db.commit()
            assert outbox.drain_once(db, "w").failed == 1
            ev = db.query(RevocationEvent).one()
            gaps.append((outbox._aware(ev.next_attempt_at) - datetime.now(timezone.utc)).total_seconds())
            # Not claimable again before its backoff: no retry storm.
            assert outbox.drain_once(db, "w").claimed == 0
    with SM() as db:
        ev = db.query(RevocationEvent).one()
        assert ev.published_at is None and ev.attempts == 4 and "unknown event kind" in ev.last_error
        st = outbox.stats(db, client=account["store"].client())
    assert gaps[-1] > gaps[0]                                        # exponential
    assert st["stuck_events"] == 0 or st["pending_events"] == 1
    monkeypatch.setattr(settings, "revocation_stuck_after_attempts", 3)
    with SM() as db:
        assert outbox.stats(db, client=account["store"].client())["stuck_events"] == 1
        # Never silently discarded — and the store is not vouched for while it is overdue.
        db.query(RevocationEvent).update({RevocationEvent.created_at: datetime.now(timezone.utc) - timedelta(minutes=5)})
        db.commit()
        chk = outbox.verify_and_checkpoint(db, worker_id="w")
    assert chk.status == "pending_overdue" and not chk.checkpoint
    assert account["store"].client().get("pe:auth_store:checkpoint") is None


# ---- dropped connections, unknown commit outcome -------------------------------------------

def test_a_connection_dropped_inside_the_revoking_transaction_revokes_nothing(account, monkeypatch, api):
    """The server terminates the revoking transaction's connection after the UPDATE, before
    COMMIT: nothing is revoked, no event exists, and the API says so (503), never success."""
    SM, uid, b = account["SM"], account["uid"], account["sids"]["B"]
    real = outbox.record_session_revoked

    def drop_connection(db, user_id, sid):
        ev = real(db, user_id, sid)
        pid = db.execute(text("SELECT pg_backend_pid()")).scalar()
        with SM() as killer:
            killer.execute(text("SELECT pg_terminate_backend(:p)"), {"p": pid})
            killer.commit()
        return ev

    monkeypatch.setattr(outbox, "record_session_revoked", drop_connection)
    r = TestClient(app).delete(f"{API}/me/sessions/{b}", headers=_h(_token(uid, account["sids"]["A"])))
    assert r.status_code == 503 and r.json()["detail"]["code"] == "revocation_not_recorded"
    with SM() as db:
        assert db.get(AuthSession, b).revoked_at is None
        assert db.query(RevocationEvent).count() == 0
    monkeypatch.setattr(outbox, "record_session_revoked", real)
    r = TestClient(app).delete(f"{API}/me/sessions/{b}", headers=_h(_token(uid, account["sids"]["A"])))
    assert r.status_code == 200 and r.json()["propagation"] == "complete"


def test_a_lost_response_is_retried_safely(account, api):
    """The commit succeeded but the client never saw the answer: it simply asks again. One
    revocation, one event, and an accurate answer."""
    SM, uid, b = account["SM"], account["uid"], account["sids"]["B"]
    with SM() as db:
        first = session_service.revoke(db, uid, b)               # "response lost"
    r = TestClient(app).delete(f"{API}/me/sessions/{b}", headers=_h(_token(uid, account["sids"]["A"])))
    assert first.newly_revoked and r.status_code == 200 and r.json()["propagation"] == "complete"
    with SM() as db:
        assert db.query(RevocationEvent).filter(RevocationEvent.sid == b).count() == 1


# ---- killed processes -----------------------------------------------------------------------

def _child(url: str, store_url: str, body: str) -> int:
    """Run `body` in a separate Python process against the same PG + Redis; return its exit code."""
    code = textwrap.dedent(f"""
        import os, sys
        from redis import Redis
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from PE.weespas.services import revocation_outbox as outbox, session_service
        session_service._client = Redis.from_url({store_url!r}, decode_responses=True)
        SM = sessionmaker(bind=create_engine({url!r}))
    """) + textwrap.dedent(body)
    env = dict(os.environ)          # same import root (PYTHONPATH) and settings as this run
    return subprocess.run([sys.executable, "-c", code], env=env, cwd=str(REPO_ROOT / "weespas"),
                          timeout=120).returncode


def test_a_process_killed_after_commit_before_publishing_loses_nothing(account):
    SM, uid, b = account["SM"], account["uid"], account["sids"]["B"]
    rc = _child(account["url"], account["store"].url(), f"""
        def die(client, ev):
            os._exit(9)                       # SIGKILL-equivalent: after COMMIT, before any write
        outbox.apply_to_store = die
        with SM() as db:
            session_service.revoke(db, {uid!r}, {b!r})
    """)
    assert rc == 9
    with SM() as db:
        assert db.get(AuthSession, b).revoked_at is not None           # the commit survived
        ev = db.query(RevocationEvent).filter(RevocationEvent.sid == b).one()
        assert ev.published_at is None                                 # …and its durable event
    assert account["store"].client().get(f"pe:auth_session:{b}") == "active"   # not yet told
    with SM() as db:
        assert outbox.drain_once(db, "recovering-worker").published == 1
    assert downstream_accepts(account["store"].client(), uid, b) == "refuse"


def test_a_worker_killed_after_publishing_before_acknowledging(account, monkeypatch):
    """The write reached Redis, the process died before marking the event published. The
    event keeps its lease until it expires, is then claimed again and re-published (harmless
    duplicate) and acknowledged."""
    SM, uid, b = account["SM"], account["uid"], account["sids"]["B"]
    with SM() as db:
        db.query(AuthSession).filter(AuthSession.id == b).update({AuthSession.revoked_at: datetime.now(timezone.utc)})
        outbox.record_session_revoked(db, uid, b)
        db.commit()
    rc = _child(account["url"], account["store"].url(), """
        from PE.weespas.core.config import settings
        settings.revocation_lease_s = 2
        def die(ev):
            os._exit(9)                       # after the Redis write, before the ack
        with SM() as db:
            outbox.drain_once(db, "doomed-worker", _after_apply=die)
    """)
    assert rc == 9
    c = account["store"].client()
    assert c.get(f"pe:auth_session:{b}") == "revoked"              # it did reach the store
    with SM() as db:
        ev = db.query(RevocationEvent).one()
        assert ev.published_at is None and ev.locked_by == "doomed-worker"
        assert outbox.drain_once(db, "w2").claimed == 0             # still leased: not stolen
    time.sleep(2.2)                                                 # the lease expires
    with SM() as db:
        res = outbox.drain_once(db, "w2")
        assert res.claimed == 1 and res.published == 1              # re-published, acknowledged
        ev = db.query(RevocationEvent).one()
        assert ev.published_at is not None and ev.attempts == 2
    assert downstream_accepts(c, uid, b) == "refuse"


# ---- store outages ------------------------------------------------------------------------

def test_store_down_during_revocation_is_pending_then_completes(account, api, monkeypatch):
    SM, uid, s, store = account["SM"], account["uid"], account["sids"], account["store"]
    store.stop()
    r = TestClient(app).delete(f"{API}/me/sessions/{s['B']}", headers=_h(_token(uid, s["A"])))
    assert r.status_code == 202 and r.json()["propagation"] == "pending"
    assert TestClient(app).get(f"{API}/auth/me", headers=_h(_token(uid, s["B"]))).status_code == 401
    assert downstream_accepts(store.client(), uid, s["B"]) == "unavailable"   # fails closed, not open
    store.start()                       # back — EMPTY (no persistence): reachable ≠ trustworthy
    reconnect(monkeypatch, store)
    assert downstream_accepts(store.client(), uid, s["B"]) == "unavailable"   # no checkpoint yet
    _drain_all(SM)
    assert _verify(SM).status == "recovered"   # worker: store lost data → rebuild + checkpoint
    r = TestClient(app).get(f"{API}/me/sessions/{s['B']}/revocation", headers=_h(_token(uid, s["A"])))
    assert r.status_code == 200 and r.json()["propagation"] == "complete"
    assert downstream_accepts(store.client(), uid, s["B"]) == "refuse"


def test_a_prolonged_outage_backlog_survives_and_drains(account, monkeypatch):
    """Store down for many cycles while revocations keep coming: every cycle fails, backs off
    (no spin), nothing is dropped; when the store returns the whole backlog drains."""
    from PE.weespas.workers.revocation_worker import run_cycle
    SM, uid, store = account["SM"], account["uid"], account["store"]
    monkeypatch.setattr(settings, "revocation_retry_base_s", 0.05)
    monkeypatch.setattr(settings, "revocation_retry_max_s", 0.2)
    with SM() as db:
        sids = [session_service.create_session(db, uid).id for _ in range(25)]
    store.stop()
    for sid in sids:
        with SM() as db:
            assert session_service.revoke(db, uid, sid).propagation == "pending"
    failures = 0
    for cycle in range(10):
        try:
            run_cycle(SM, "outage-worker", cycle_no=cycle + 1)
        except Exception:
            failures += 1
        time.sleep(0.05)
    assert failures == 10
    with SM() as db:
        assert db.query(RevocationEvent).filter(RevocationEvent.published_at.is_(None)).count() == 25
        evs = db.query(RevocationEvent).all()
        # An outage is not the events' fault: no per-event backoff piles up, none is "stuck",
        # every one is due the moment the store is back (only the request-path try counted).
        assert max(e.attempts for e in evs) <= 1
        assert all(outbox._aware(e.next_attempt_at) <= datetime.now(timezone.utc) for e in evs)
        assert outbox.stats(db, client=store.client())["stuck_events"] == 0
    store.start()
    reconnect(monkeypatch, store)
    first = run_cycle(SM, "outage-worker", cycle_no=20)
    assert first["published"] == 25                  # the whole backlog, in the first cycle back
    with SM() as db:
        assert db.query(RevocationEvent).filter(RevocationEvent.published_at.is_(None)).count() == 0
    c = store.client()
    assert all(downstream_accepts(c, uid, sid) == "refuse" for sid in sids)
    assert c.get("pe:auth_store:checkpoint") == "ok"


def test_an_account_wide_sign_out_with_the_store_down_answers_promptly(account, api):
    """Ending many sessions while the store is down: durable, honestly pending — and the
    request does not wait out a timeout per ended session."""
    SM, uid, s, store = account["SM"], account["uid"], account["sids"], account["store"]
    with SM() as db:
        for _ in range(12):
            session_service.create_session(db, uid)
    store.stop()
    t0 = time.monotonic()
    r = TestClient(app).delete(f"{API}/me/sessions", headers=_h(_token(uid, s["A"])))
    took = time.monotonic() - t0
    assert r.status_code == 200 and r.json()["propagation"] == "pending"
    assert took < 6, f"took {took:.1f}s"
    with SM() as db:
        assert db.query(RevocationEvent).filter(RevocationEvent.published_at.is_(None)).count() == 15  # 14 sessions + epoch


def test_concurrent_retries_for_a_pre_outbox_revocation_record_one_event(account):
    """A session revoked before the outbox existed (no event, not backfilled): two concurrent
    retries both try to add its event; the unique index keeps one, and neither reports failure."""
    SM, uid, b = account["SM"], account["uid"], account["sids"]["B"]
    with SM() as db:
        db.query(AuthSession).filter(AuthSession.id == b).update({AuthSession.revoked_at: datetime.now(timezone.utc)})
        db.commit()
    barrier = threading.Barrier(2, timeout=60)

    def go(_):
        with SM() as db:
            barrier.wait()
            return session_service.revoke(db, uid, b)

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(go, range(2)))
    assert all(r.found and not r.newly_revoked for r in results)
    with SM() as db:
        assert db.query(RevocationEvent).filter(RevocationEvent.sid == b).count() == 1
