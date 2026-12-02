"""The session authority's consistency guarantee on REAL PostgreSQL: genuine concurrency, the
linearization point observed directly, and every race the milestone lists.

The property asserted throughout: a decision taken after a revocation's commit refuses the
session — for Weespas (get_current_user) and for commerce / InSAR (POST /internal/auth/
introspect, which is what they ask on every request) — and no interleaving of sign-in, mint,
reissue, retry or concurrent revocation makes a revoked session acceptable again.
"""
from __future__ import annotations

import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
import jwt as pyjwt
from sqlalchemy import text

from PE.weespas.core.config import settings
from PE.weespas.core.database import get_authority_db, get_db
from PE.weespas.main import app
from PE.weespas.models.auth_session import AuthSession
from PE.weespas.models.revocation_outbox import RevocationEvent
from PE.weespas.models.user import User
from PE.weespas.services import session_authority, session_service
from PE.weespas.services.auth_service import (
    create_access_token, create_commerce_token, create_insar_telemetry_token, revoke_all_tokens,
)
from tests.auth_helpers import PASSWORD, make_user

API = "/api/v1"
C_SECRET = "commerce-introspection-secret-for-pg-tests-0123456"
I_SECRET = "insar-introspection-secret-for-pg-tests-0123456789"


@pytest.fixture
def api(pg, auth_redis, monkeypatch):
    _, _, SM = pg

    def _override():
        db = SM()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override
    app.dependency_overrides[get_authority_db] = _override
    monkeypatch.setattr(settings, "commerce_introspection_secret", C_SECRET)
    monkeypatch.setattr(settings, "insar_introspection_secret", I_SECRET)
    yield
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(get_authority_db, None)


@pytest.fixture
def account(pg, api):
    """One verified user with three device sessions A, B, C."""
    url, engine, SM = pg
    with SM() as db:
        uid = make_user(db).id
        sids = {k: session_service.create_session(db, uid, user_agent=f"device-{k}").id for k in "ABC"}
    return dict(url=url, engine=engine, SM=SM, uid=uid, sids=sids)


def _tok(uid, sid, epoch=0):
    return create_access_token(uid, "user", epoch, sid)


def _h(tok):
    return {"Authorization": f"Bearer {tok}"}


def _downstream(client, uid, sid, epoch=0) -> tuple[str, str]:
    """What commerce and InSAR are told about tokens of (uid, sid, epoch)."""
    out = []
    for tok, secret in ((create_commerce_token(uid, epoch=epoch, sid=sid), C_SECRET),
                        (create_insar_telemetry_token(uid, epoch=epoch, sid=sid), I_SECRET)):
        r = client.post("/internal/auth/introspect", json={"token": tok},
                        headers={"X-Service-Secret": secret})
        out.append("unavailable" if r.status_code != 200 else ("accept" if r.json()["active"] else "refuse"))
    return tuple(out)


def _decide(SM, uid, sid, epoch=0) -> str:
    with SM() as db:
        try:
            session_authority.decide(db, {"sub": uid, "sid": sid, "ae": epoch})
            return "accept"
        except session_authority.SessionRejected:
            return "refuse"


# ---- the linearization point, observed ---------------------------------------------------

def test_the_linearization_point_is_the_commit(account):
    """While the revoking transaction is open (row updated, NOT committed) every decision still
    accepts — and is not blocked by the row lock (MVCC): those requests are in flight, ordered
    before the revocation. The first decision after COMMIT refuses, with nothing in between."""
    SM, uid, b = account["SM"], account["uid"], account["sids"]["B"]
    client = TestClient(app)
    revoker = SM()
    revoker.query(AuthSession).filter(AuthSession.id == b).update(
        {AuthSession.revoked_at: text("now()")}, synchronize_session=False)
    revoker.flush()
    t0 = time.monotonic()
    assert _decide(SM, uid, b) == "accept"
    assert _downstream(client, uid, b) == ("accept", "accept")
    assert time.monotonic() - t0 < 1.0                    # never waited on the uncommitted row
    revoker.commit()
    revoker.close()
    assert _decide(SM, uid, b) == "refuse"
    assert _downstream(client, uid, b) == ("refuse", "refuse")
    assert client.get(f"{API}/auth/me", headers=_h(_tok(uid, b))).status_code == 401


def test_the_linearization_point_of_an_account_wide_revocation(account):
    SM, uid, sids = account["SM"], account["uid"], account["sids"]
    client = TestClient(app)
    revoker = SM()
    user = revoker.get(User, uid)
    session_service.end_other_sessions(revoker, uid, sids["A"])
    revoke_all_tokens(revoker, user)
    revoker.flush()
    assert all(_decide(SM, uid, s) == "accept" for s in sids.values())
    revoker.commit()
    revoker.close()
    for s in sids.values():                               # every earlier token, A's included
        assert _decide(SM, uid, s, epoch=0) == "refuse"
        assert _downstream(client, uid, s, epoch=0) == ("refuse", "refuse")
    assert _decide(SM, uid, sids["A"], epoch=1) == "accept"   # A's fresh token
    assert _decide(SM, uid, sids["B"], epoch=1) == "refuse"   # B ended with it


def test_no_decision_started_after_the_revocation_returned_ever_accepts(account):
    """Stress: 8 threads decide B's session (commerce, InSAR and Weespas paths, each on its own
    PostgreSQL connection) as fast as they can while B is revoked. Every decision that STARTED
    after revoke() returned — i.e. after the commit — refused; repeated over many trials."""
    SM, uid = account["SM"], account["uid"]
    client = TestClient(app)
    violations, total_after = [], 0
    for trial in range(15):
        with SM() as db:
            sid = session_service.create_session(db, uid, user_agent=f"trial-{trial}").id
        stop = threading.Event()
        committed_at = [None]
        records = []
        lock = threading.Lock()

        def decider(kind):
            while not stop.is_set():
                start = time.monotonic()
                if kind == "weespas":
                    res = "accept" if client.get(f"{API}/auth/me", headers=_h(_tok(uid, sid))).status_code == 200 else "refuse"
                elif kind == "direct":
                    res = _decide(SM, uid, sid)
                else:
                    res = _downstream(client, uid, sid)[0 if kind == "commerce" else 1]
                with lock:
                    records.append((start, res))

        kinds = ["commerce", "insar", "weespas", "direct"] * 2
        with ThreadPoolExecutor(len(kinds)) as pool:
            futs = [pool.submit(decider, k) for k in kinds]
            time.sleep(0.15)
            with SM() as db:
                assert session_service.revoke(db, uid, sid).outcome == session_service.REVOKED
            committed_at[0] = time.monotonic()
            time.sleep(0.25)
            stop.set()
            for f in futs:
                f.result()
        after = [r for (t, r) in records if t > committed_at[0]]
        total_after += len(after)
        violations += [r for r in after if r != "refuse"]
        assert any(r == "accept" for (t, r) in records if t < committed_at[0])   # it WAS active
    print(f"\n[linearization stress] 15 trials, {total_after} decisions started after the commit, "
          f"{len(violations)} accepted")
    assert total_after > 100
    assert violations == []


# ---- concurrent revocations ------------------------------------------------------------------

def test_concurrent_revocations_of_one_session_are_one_revocation(account):
    SM, uid, b = account["SM"], account["uid"], account["sids"]["B"]
    barrier = threading.Barrier(8, timeout=60)

    def go(_):
        with SM() as db:
            barrier.wait()
            return session_service.revoke(db, uid, b)

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(go, range(8)))
    assert all(r.found and r.outcome == session_service.REVOKED for r in results)
    assert sum(r.newly_revoked for r in results) == 1
    with SM() as db:
        assert db.query(RevocationEvent).filter(RevocationEvent.sid == b).count() == 1
    assert _decide(SM, uid, b) == "refuse"
    assert _decide(SM, uid, account["sids"]["A"]) == "accept"


def test_account_wide_and_device_revocations_racing(account):
    """A signs everything else out WHILE C is revoked individually, many times over HTTP: the
    end state is always consistent — B and C refused, one record per ended session, the epoch
    advanced exactly once, A's fresh token valid, every earlier token refused."""
    SM, uid = account["SM"], account["uid"]
    for trial in range(8):
        with SM() as db:
            sids = {k: session_service.create_session(db, uid, user_agent=f"{k}-{trial}").id for k in "ABC"}
            epoch = int(db.get(User, uid).auth_epoch)
        barrier = threading.Barrier(2, timeout=60)
        ca, cc = TestClient(app), TestClient(app)

        def all_others():
            barrier.wait()
            return ca.delete(f"{API}/me/sessions", headers=_h(_tok(uid, sids["A"], epoch)))

        def just_c():
            barrier.wait()
            return cc.delete(f"{API}/me/sessions/{sids['C']}", headers=_h(_tok(uid, sids["B"], epoch)))

        with ThreadPoolExecutor(2) as pool:
            fa, fc = pool.submit(all_others), pool.submit(just_c)
            ra, rc = fa.result(), fc.result()
        assert ra.status_code == 200, ra.text
        assert rc.status_code in (200, 401), rc.text       # 401: B was already signed out by A
        fresh = ra.json()["token"]
        assert pyjwt.decode(fresh, options={"verify_signature": False})["ae"] == epoch + 1
        with SM() as db:
            assert int(db.get(User, uid).auth_epoch) == epoch + 1
            for k in "BC":
                assert db.get(AuthSession, sids[k]).revoked_at is not None
                assert db.query(RevocationEvent).filter(RevocationEvent.sid == sids[k]).count() == 1
        for k in "ABC":
            assert _decide(SM, uid, sids[k], epoch) == "refuse"
        assert _decide(SM, uid, sids["A"], epoch + 1) == "accept"
        assert TestClient(app).get(f"{API}/auth/me", headers=_h(fresh)).status_code == 200


def test_two_devices_signing_each_other_out_at_once_are_serialized(account):
    """A and B both press "sign out other devices" at the same instant. The session fence
    serializes them: exactly one wins (200) and the other — whose own session the winner ended
    — is refused (401), never a second "success" handing out a token for a dead session."""
    SM, uid = account["SM"], account["uid"]
    for trial in range(8):
        with SM() as db:
            sids = {k: session_service.create_session(db, uid, user_agent=f"{k}-{trial}").id for k in "AB"}
            epoch = int(db.get(User, uid).auth_epoch)
        barrier = threading.Barrier(2, timeout=60)
        clients = {k: TestClient(app) for k in "AB"}

        def go(k):
            barrier.wait()
            return clients[k].delete(f"{API}/me/sessions", headers=_h(_tok(uid, sids[k], epoch)))

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(go, "AB"))
        codes = sorted(r.status_code for r in results)
        assert codes == [200, 401], [r.text for r in results]
        winner = next(r for r in results if r.status_code == 200)
        assert TestClient(app).get(f"{API}/auth/me", headers=_h(winner.json()["token"])).status_code == 200
        with SM() as db:
            assert int(db.get(User, uid).auth_epoch) == epoch + 1


def test_a_password_change_racing_its_own_revocation_never_commits_after_it(account):
    """The stolen-device case: B's change-password runs while A signs B out. Whatever the
    interleaving, either the change committed BEFORE the revocation, or it is refused — never a
    password set by a session whose revocation had already committed (session fence)."""
    SM = account["SM"]
    outcomes = set()
    for trial in range(16):
        with SM() as db:
            u = make_user(db)
            uid, pw = u.id, u.hashed_password
            b = session_service.create_session(db, uid, user_agent=f"B-{trial}").id
        barrier = threading.Barrier(2, timeout=60)
        client = TestClient(app)

        def change():
            barrier.wait()
            return client.post(f"{API}/auth/change-password", headers=_h(_tok(uid, b)),
                                        json={"old_password": PASSWORD, "new_password": f"new-{trial}-pass"})

        def revoke():
            barrier.wait()
            # 0–0.8 s: the change spends ~0.2–0.5 s in bcrypt before its fence, so both orders occur.
            time.sleep(random.uniform(0, 0.8))
            with SM() as db:
                return session_service.revoke(db, uid, b)

        with ThreadPoolExecutor(2) as pool:
            fc, fr = pool.submit(change), pool.submit(revoke)
            rc, rr = fc.result(), fr.result()
        assert rr.outcome == session_service.REVOKED
        with SM() as db:
            changed = db.get(User, uid).hashed_password != pw
        if rc.status_code == 200:
            outcomes.add("change committed first")
            assert changed
        else:
            outcomes.add("revocation committed first")
            assert rc.status_code == 401 and not changed, rc.text
        for e in (0, 1):
            assert _decide(SM, uid, b, e) == "refuse"
    print(f"\n[password-change race] 16 trials, interleavings observed: {sorted(outcomes)}")
    assert outcomes


# ---- token issuance racing revocation ------------------------------------------------------

def test_mints_racing_a_revocation_never_yield_a_working_token(account):
    """Many trials: B mints commerce and InSAR tokens over HTTP while A revokes B, on separate
    PostgreSQL connections, lined up by a barrier. Mints may succeed or be refused; every token
    handed out is refused by commerce and InSAR (and B by Weespas) once the revocation returned."""
    SM, uid = account["SM"], account["uid"]
    minted = refused_mints = 0
    for trial in range(12):
        with SM() as db:
            sid = session_service.create_session(db, uid, user_agent=f"race-{trial}").id
        tok_b = _tok(uid, sid)
        barrier = threading.Barrier(7, timeout=60)
        clients = [TestClient(app) for _ in range(6)]       # built BEFORE the race: they start together

        def mint(i_path):
            i, path = i_path
            barrier.wait()
            r = clients[i].get(f"{API}/{path}/session-token", headers=_h(tok_b))
            return path, (r.json()["token"] if r.status_code == 200 else None)

        def revoke():
            barrier.wait()
            # A random head start for the mints (0–60 ms ≈ one mint's processing time here), so
            # the trials cover both orders: mints decided before the commit, and after it.
            time.sleep(random.uniform(0, 0.06))
            with SM() as db:
                return session_service.revoke(db, uid, sid)

        with ThreadPoolExecutor(7) as pool:
            mints = [pool.submit(mint, ip) for ip in enumerate(["commerce", "insar"] * 3)]
            rv = pool.submit(revoke)
            tokens = [f.result() for f in mints]
            assert rv.result().outcome == session_service.REVOKED
        refused_mints += sum(1 for _, t in tokens if t is None)
        client = TestClient(app)
        for path, tok in tokens:
            if tok is None:
                continue
            minted += 1
            secret = C_SECRET if path == "commerce" else I_SECRET
            r = client.post("/internal/auth/introspect", json={"token": tok}, headers={"X-Service-Secret": secret})
            assert r.status_code == 200 and r.json() == {"active": False}, (trial, path)
        assert client.get(f"{API}/auth/me", headers=_h(tok_b)).status_code == 401
    print(f"\n[mint race] 12 trials × 6 concurrent mints: {minted} handed out (every one refused "
          f"afterwards by commerce / InSAR), {refused_mints} refused at mint")
    # Which side wins each trial is up to the scheduler; what is asserted is that no outcome —
    # either side winning, in any mix — leaves a token that works after the revocation returned.
    assert minted + refused_mints == 72


def test_a_sign_in_racing_an_account_wide_sign_out_never_outlives_it(account, pg):
    """Device D signs in (password) while A signs everything else out. D's token is either
    minted under the new epoch (a sign-in AFTER the sign-out: legitimately valid) or under the
    old one — and then refused everywhere. No token minted before the sign-out survives it."""
    SM, uid = account["SM"], account["uid"]
    with SM() as db:
        email = db.get(User, uid).email
    for trial in range(8):
        with SM() as db:
            a = session_service.create_session(db, uid, user_agent=f"A-{trial}").id
            epoch = int(db.get(User, uid).auth_epoch)
        barrier = threading.Barrier(2, timeout=60)
        cd, co = TestClient(app), TestClient(app)

        def sign_in():
            barrier.wait()
            r = cd.post(f"{API}/auth/login", json={"email": email, "password": PASSWORD})
            assert r.status_code == 200, r.text
            return r.json()["token"]

        def sign_out_others():
            barrier.wait()
            return co.delete(f"{API}/me/sessions", headers=_h(_tok(uid, a, epoch)))

        with ThreadPoolExecutor(2) as pool:
            fd, fo = pool.submit(sign_in), pool.submit(sign_out_others)
            d_tok, ro = fd.result(), fo.result()
        assert ro.status_code == 200
        claims = pyjwt.decode(d_tok, options={"verify_signature": False})
        with SM() as db:
            final = int(db.get(User, uid).auth_epoch)
        expect = "accept" if claims["ae"] == final else "refuse"
        assert _decide(SM, uid, claims["sid"], claims["ae"]) == expect
        client = TestClient(app)
        assert _downstream(client, uid, claims["sid"], claims["ae"]) == (expect, expect)


# ---- retries and uncertain outcomes ----------------------------------------------------------

def test_a_lost_response_is_retried_safely(account):
    SM, uid, b = account["SM"], account["uid"], account["sids"]["B"]
    client = TestClient(app)
    tok_a = _tok(uid, account["sids"]["A"])
    first = client.delete(f"{API}/me/sessions/{b}", headers=_h(tok_a))
    with SM() as db:
        when = db.get(AuthSession, b).revoked_at
    for _ in range(3):
        again = client.delete(f"{API}/me/sessions/{b}", headers=_h(tok_a))
        assert again.status_code == first.status_code == 200 and again.json() == first.json()
    with SM() as db:
        assert db.get(AuthSession, b).revoked_at == when
        assert db.query(RevocationEvent).filter(RevocationEvent.sid == b).count() == 1


def test_a_connection_killed_inside_the_revoking_transaction_revokes_nothing(account, monkeypatch):
    """The backend serving the revocation is terminated (pg_terminate_backend) between the
    UPDATE and the COMMIT: the revocation is rolled back, re-read on a NEW connection, and
    reported as not recorded (503) — never as done; B stays signed in; the retry works."""
    SM, uid, b = account["SM"], account["uid"], account["sids"]["B"]
    from PE.weespas.services import revocation_outbox as log
    real = log.record_session_revoked

    def kill_my_backend(db, user_id, sid):
        ev = real(db, user_id, sid)
        pid = db.execute(text("SELECT pg_backend_pid()")).scalar()
        with SM() as killer:
            killer.execute(text("SELECT pg_terminate_backend(:p)"), {"p": pid})
        return ev

    monkeypatch.setattr(log, "record_session_revoked", kill_my_backend)
    client = TestClient(app)
    r = client.delete(f"{API}/me/sessions/{b}", headers=_h(_tok(uid, account["sids"]["A"])))
    assert r.status_code == 503 and r.json()["detail"]["code"] == "revocation_not_recorded", r.text
    assert _decide(SM, uid, b) == "accept"
    monkeypatch.setattr(log, "record_session_revoked", real)
    assert client.delete(f"{API}/me/sessions/{b}", headers=_h(_tok(uid, account["sids"]["A"]))).status_code == 200
    assert _decide(SM, uid, b) == "refuse"


# ---- the invariants, enforced by PostgreSQL ----------------------------------------------------

def test_postgres_refuses_every_resurrection(account):
    from sqlalchemy.exc import DatabaseError
    SM, uid, b = account["SM"], account["uid"], account["sids"]["B"]
    with SM() as db:
        session_service.revoke(db, uid, b)
    with SM() as db:
        for stmt, params in (("UPDATE auth_sessions SET revoked_at = NULL WHERE id = :s", {"s": b}),
                             ("UPDATE auth_sessions SET revoked_at = now() - interval '1 day' WHERE id = :s", {"s": b}),
                             ("UPDATE auth_sessions SET user_id = 'x' WHERE id = :s", {"s": account["sids"]["A"]}),
                             ("UPDATE users SET auth_epoch = -1 WHERE id = :u", {"u": uid}),
                             ("UPDATE users SET auth_epoch = NULL WHERE id = :u", {"u": uid})):
            with pytest.raises(DatabaseError) as ei:
                db.execute(text(stmt), params)
            assert ei.value.orig.pgcode in ("23514", "23502"), stmt   # check_violation / not-null
            db.rollback()
    assert _decide(SM, uid, b) == "refuse"
