"""Per-device sign-out is real (services/session_service.py, routers/me.py), and enforced by
the session authority for all three services (services/session_authority.py).

Devices A, B and C of one account sign in independently through the API. Signing ONE out:
its Weespas token, and the commerce / InSAR tokens minted from it, are refused — the latter
by POST /internal/auth/introspect, exactly what commerce / InSAR ask on every request — from
the revocation's commit on; it cannot mint new ones; the other devices and the account epoch
are untouched. Plus: the session list, ownership, idempotency, the current device signing
itself out, races forced at the worst instants, uncertain commits, an unavailable authority
(503, never admitted), Redis having no say at all, and every Weespas endpoint that accepts the
InSAR telemetry token (/insar/verify, shops/near, contact, contact/stream, the metering sink)
— including that a refused request has no side effect. There are no refresh tokens in this
system: the token exchanges are the commerce and InSAR session-token mints, covered here.
Truly concurrent requests on real PostgreSQL: tests/postgres/test_authority_concurrency.py."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
import jwt as pyjwt

from PE.weespas.core.config import settings
from PE.weespas.main import app
from PE.weespas.models.auth_session import AuthSession
from PE.weespas.models.user import User
from PE.weespas.services import session_service
from tests.auth_helpers import PASSWORD
from tests.test_auth_flows import API, ctx, _signup  # noqa: F401  (ctx: fixture)


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _me(ctx, token):
    return ctx.client.get(f"{API}/auth/me", headers=_auth(token))


def _sign_in(ctx, email, agent):
    r = ctx.client.post(f"{API}/auth/login", json={"email": email, "password": PASSWORD},
                        headers={"User-Agent": agent})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _claims(token):
    return pyjwt.decode(token, options={"verify_signature": False})


def _epoch(ctx, uid):
    with ctx.SM() as db:
        return db.get(User, uid).auth_epoch


@pytest.fixture
def three(ctx):
    """One account signed in on three devices (A = the sign-up itself)."""
    payload, signed_up = _signup(ctx)
    a = signed_up["token"]
    b = _sign_in(ctx, payload["email"], "Device-B Firefox")
    c = _sign_in(ctx, payload["email"], "Device-C Safari")
    return dict(uid=signed_up["user"]["id"], email=payload["email"], a=a, b=b, c=c)


def _sid(token):
    return _claims(token)["sid"]


def _commerce(ctx, token):
    return ctx.client.get(f"{API}/commerce/session-token", headers=_auth(token))


def _insar(ctx, token):
    return ctx.client.get(f"{API}/insar/session-token", headers=_auth(token))


COMMERCE_SECRET = "commerce-introspection-secret-for-tests-0123456789"
INSAR_SECRET = "insar-introspection-secret-for-tests-0123456789abc"


@pytest.fixture(autouse=True)
def _introspection_secrets(monkeypatch):
    monkeypatch.setattr(settings, "commerce_introspection_secret", COMMERCE_SECRET)
    monkeypatch.setattr(settings, "insar_introspection_secret", INSAR_SECRET)


def _introspect(ctx, token, caller="commerce"):
    """What commerce (caller="commerce") / InSAR ("insar") are told about `token`."""
    secret = COMMERCE_SECRET if caller == "commerce" else INSAR_SECRET
    r = ctx.client.post("/internal/auth/introspect", json={"token": token},
                        headers={"X-Service-Secret": secret})
    return r


def _downstream(ctx, commerce_token, insar_token):
    """(commerce decision, InSAR decision): "accept", "refuse" or "unavailable"."""
    out = []
    for tok, caller in ((commerce_token, "commerce"), (insar_token, "insar")):
        r = _introspect(ctx, tok, caller)
        out.append("unavailable" if r.status_code != 200 else
                   ("accept" if r.json()["active"] else "refuse"))
    return tuple(out)


def _tokens(ctx, token):
    return _commerce(ctx, token).json()["token"], _insar(ctx, token).json()["token"]


# ---- identity ----------------------------------------------------------------------------

def test_each_sign_in_is_its_own_server_controlled_session(ctx, three):
    sids = {_sid(three[k]) for k in "abc"}
    assert len(sids) == 3
    for k in "abc":
        assert _me(ctx, three[k]).status_code == 200
    with ctx.SM() as db:
        rows = db.query(AuthSession).filter(AuthSession.user_id == three["uid"]).all()
    assert {r.id for r in rows} == sids and all(r.revoked_at is None for r in rows)
    for k in "abc":
        assert _downstream(ctx, *_tokens(ctx, three[k])) == ("accept", "accept")
    # Downstream tokens carry the session of the device that minted them.
    assert _claims(_commerce(ctx, three["b"]).json()["token"])["sid"] == _sid(three["b"])
    assert _claims(_insar(ctx, three["b"]).json()["token"])["sid"] == _sid(three["b"])


def test_the_session_list_shows_every_device_and_marks_the_current_one(ctx, three):
    r = ctx.client.get(f"{API}/me/sessions", headers=_auth(three["b"]))
    assert r.status_code == 200
    rows = {s["id"]: s for s in r.json()}
    assert set(rows) == {_sid(three[k]) for k in "abc"}
    assert [s["id"] for s in r.json() if s["is_current"]] == [_sid(three["b"])]
    assert rows[_sid(three["b"])]["user_agent"] == "Device-B Firefox"


# ---- one device ---------------------------------------------------------------------------

def test_signing_out_device_b_ends_b_only(ctx, three):
    commerce_b = _commerce(ctx, three["b"]).json()["token"]
    insar_b = _insar(ctx, three["b"]).json()["token"]
    commerce_a = _commerce(ctx, three["a"]).json()["token"]
    epoch_before = _epoch(ctx, three["uid"])

    r = ctx.client.delete(f"{API}/me/sessions/{_sid(three['b'])}", headers=_auth(three["a"]))
    assert r.status_code == 200
    assert r.json() == {"status": "revoked", "propagation": "complete",
                        "message": "Signed out on every service."}

    # B: Weespas refuses it, as a revoked session.
    me = _me(ctx, three["b"])
    assert me.status_code == 401 and me.json()["detail"]["code"] == "session_revoked"
    # B cannot exchange its revoked token for new downstream credentials.
    assert _commerce(ctx, three["b"]).status_code == 401
    assert _insar(ctx, three["b"]).status_code == 401
    # B's EXISTING downstream tokens: the authority tells commerce and InSAR "inactive" — the
    # very next decision after the commit, with nothing propagated — and InSAR's gate refuses.
    assert _claims(commerce_b)["sid"] == _claims(insar_b)["sid"] == _sid(three["b"])
    assert _downstream(ctx, commerce_b, insar_b) == ("refuse", "refuse")
    assert ctx.client.get(f"{API}/insar/verify", headers=_auth(insar_b)).status_code == 401

    # A and C are untouched, downstream included; the epoch did not move.
    for k in "ac":
        assert _me(ctx, three[k]).status_code == 200
        assert _commerce(ctx, three[k]).status_code == 200
        assert ctx.client.get(f"{API}/insar/verify",
                              headers=_auth(_insar(ctx, three[k]).json()["token"])).status_code == 200
        assert _downstream(ctx, *_tokens(ctx, three[k])) == ("accept", "accept")
    assert _claims(commerce_a)["sid"] == _sid(three["a"])
    assert _epoch(ctx, three["uid"]) == epoch_before

    # The device list no longer shows B; signing in again on B is a NEW session.
    listed = {s["id"] for s in ctx.client.get(f"{API}/me/sessions", headers=_auth(three["a"])).json()}
    assert _sid(three["b"]) not in listed
    again = _sign_in(ctx, three["email"], "Device-B Firefox")
    assert _sid(again) != _sid(three["b"]) and _me(ctx, again).status_code == 200
    assert _me(ctx, three["b"]).status_code == 401          # the old one stays dead


def test_revoking_the_current_device_ends_this_session(ctx, three):
    r = ctx.client.delete(f"{API}/me/sessions/{_sid(three['c'])}", headers=_auth(three["c"]))
    assert r.status_code == 200 and r.json()["propagation"] == "complete"
    assert _me(ctx, three["c"]).json()["detail"]["code"] == "session_revoked"
    assert _me(ctx, three["a"]).status_code == 200


def test_repeated_revocation_is_consistent(ctx, three):
    url = f"{API}/me/sessions/{_sid(three['b'])}"
    assert ctx.client.delete(url, headers=_auth(three["a"])).status_code == 200
    with ctx.SM() as db:
        first = db.get(AuthSession, _sid(three["b"])).revoked_at
    again = ctx.client.delete(url, headers=_auth(three["a"]))
    assert again.status_code == 200 and again.json()["propagation"] == "complete"
    from PE.weespas.models.revocation_outbox import RevocationEvent
    with ctx.SM() as db:                                     # still exactly one event
        assert db.query(RevocationEvent).filter(RevocationEvent.sid == _sid(three["b"])).count() == 1
    with ctx.SM() as db:
        assert db.get(AuthSession, _sid(three["b"])).revoked_at == first   # unchanged
    assert _me(ctx, three["a"]).status_code == 200 and _me(ctx, three["c"]).status_code == 200


@pytest.mark.parametrize("bogus", ["does-not-exist", "0" * 36, "x" * 400, "%2e%2e", "'; DROP TABLE auth_sessions;--"])
def test_unknown_ids_revoke_nothing(ctx, three, bogus):
    r = ctx.client.delete(f"{API}/me/sessions/{bogus}", headers=_auth(three["a"]))
    assert r.status_code in (404, 405)
    for k in "abc":
        assert _me(ctx, three[k]).status_code == 200


def test_another_user_cannot_revoke_your_sessions(ctx, three):
    _, mallory = _signup(ctx)
    r = ctx.client.delete(f"{API}/me/sessions/{_sid(three['b'])}", headers=_auth(mallory["token"]))
    assert r.status_code == 404                              # same answer as "does not exist"
    assert _me(ctx, three["b"]).status_code == 200
    assert _downstream(ctx, *_tokens(ctx, three["b"])) == ("accept", "accept")
    # ...and their list never shows your devices.
    theirs = {s["id"] for s in ctx.client.get(f"{API}/me/sessions", headers=_auth(mallory["token"])).json()}
    assert not theirs & {_sid(three[k]) for k in "abc"}


def test_a_token_naming_another_accounts_session_is_refused(ctx, three):
    """A server-signed token whose sid belongs to a different account (never minted, but the
    binding is checked anyway) is not honoured."""
    from PE.weespas.services.auth_service import create_access_token
    _, other = _signup(ctx)
    crossed = create_access_token(other["user"]["id"], "user", 0, _sid(three["a"]))
    assert _me(ctx, crossed).status_code == 401


@pytest.mark.parametrize("sid", ["", 7, None, ["x"], "x" * 37])
def test_a_malformed_sid_is_refused(ctx, three, sid):
    claims = {"sub": three["uid"], "role": "user", "ae": 0, "sid": sid,
              "exp": datetime.now(timezone.utc) + timedelta(minutes=5)}
    tok = pyjwt.encode(claims, settings.secret_key, algorithm="HS256")
    assert _me(ctx, tok).status_code == 401


def test_an_expired_token_of_an_active_session_is_refused(ctx, three):
    claims = {**_claims(three["a"]), "exp": datetime.now(timezone.utc) - timedelta(minutes=1)}
    tok = pyjwt.encode(claims, settings.secret_key, algorithm="HS256")
    assert _me(ctx, tok).status_code == 401
    assert _me(ctx, three["a"]).status_code == 200


def test_a_session_less_token_is_refused_outside_the_transition_window(ctx, three, monkeypatch):
    claims = {k: v for k, v in _claims(three["a"]).items() if k != "sid"}
    legacy = pyjwt.encode(claims, settings.secret_key, algorithm="HS256")
    assert _me(ctx, legacy).status_code == 401
    monkeypatch.setattr(settings, "legacy_sessionless_tokens_until",
                        (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat())
    assert _me(ctx, legacy).status_code == 200
    monkeypatch.setattr(settings, "legacy_sessionless_tokens_until", "not-a-date")
    assert _me(ctx, legacy).status_code == 401


# ---- account-wide revocation keeps its semantics -----------------------------------------

def test_sign_out_other_devices_keeps_this_session_and_ends_the_rest(ctx, three):
    epoch = _epoch(ctx, three["uid"])
    r = ctx.client.delete(f"{API}/me/sessions", headers=_auth(three["a"]))
    assert r.status_code == 200
    fresh = r.json()["token"]
    assert _epoch(ctx, three["uid"]) == epoch + 1           # account-wide, as before
    assert _sid(fresh) == _sid(three["a"])                  # same device, same session
    assert _me(ctx, fresh).status_code == 200
    for k in "abc":                                         # every earlier token, A's too
        assert _me(ctx, three[k]).status_code == 401
    listed = [s["id"] for s in ctx.client.get(f"{API}/me/sessions", headers=_auth(fresh)).json()]
    assert listed == [_sid(three["a"])]
    assert _commerce(ctx, fresh).status_code == 200


def test_password_change_keeps_this_session(ctx, three):
    r = ctx.client.post(f"{API}/auth/change-password", headers=_auth(three["b"]),
                        json={"old_password": PASSWORD, "new_password": "brand-new-pass-9"})
    assert r.status_code == 200
    assert _sid(r.json()["token"]) == _sid(three["b"])
    assert _me(ctx, r.json()["token"]).status_code == 200
    assert _me(ctx, three["a"]).status_code == 401 and _me(ctx, three["c"]).status_code == 401


def test_per_device_revocation_never_moves_the_epoch(ctx, three):
    before = _epoch(ctx, three["uid"])
    for k in "bc":
        ctx.client.delete(f"{API}/me/sessions/{_sid(three[k])}", headers=_auth(three["a"]))
    assert _epoch(ctx, three["uid"]) == before
    assert _downstream(ctx, *_tokens(ctx, three["a"])) == ("accept", "accept")


# ---- account-wide revocation, downstream ------------------------------------------------

def test_account_wide_sign_out_ends_every_devices_downstream_tokens_at_once(ctx, three):
    before = {k: _tokens(ctx, three[k]) for k in "abc"}
    r = ctx.client.delete(f"{API}/me/sessions", headers=_auth(three["a"]))
    assert r.status_code == 200
    for k in "abc":                                         # A's earlier tokens too (epoch)
        assert _downstream(ctx, *before[k]) == ("refuse", "refuse"), k
    assert _downstream(ctx, *_tokens(ctx, r.json()["token"])) == ("accept", "accept")


# ---- races, forced at the worst instant ------------------------------------------------------

def test_a_mint_racing_a_revocation_hands_out_a_token_that_is_already_dead(ctx, three, monkeypatch):
    """The worst interleaving, forced: B's mint has passed get_current_user (session active),
    THEN B is signed out (committed), THEN the token is signed and returned. The token names a
    revoked session, so its very first use is refused — by commerce and by InSAR. Nothing the
    mint did can make the session acceptable again."""
    import PE.weespas.routers.commerce as commerce_router
    import PE.weespas.routers.insar as insar_router
    sid = _sid(three["b"])
    fired = []

    def revoking(real):
        def mint(*a, **k):
            if not fired:
                fired.append(True)
                with ctx.SM() as db:
                    assert session_service.revoke(db, three["uid"], sid).outcome == session_service.REVOKED
            return real(*a, **k)
        return mint

    monkeypatch.setattr(commerce_router, "create_commerce_token", revoking(commerce_router.create_commerce_token))
    r = _commerce(ctx, three["b"])
    assert fired and r.status_code == 200                   # handed out mid-race...
    assert _introspect(ctx, r.json()["token"], "commerce").json() == {"active": False}   # ...dead
    fired.clear()
    sid = _sid(three["c"])
    monkeypatch.setattr(insar_router, "create_insar_telemetry_token",
                        revoking(insar_router.create_insar_telemetry_token))
    r = _insar(ctx, three["c"])
    assert fired and r.status_code == 200
    assert _introspect(ctx, r.json()["token"], "insar").json() == {"active": False}
    assert ctx.client.get(f"{API}/insar/verify", headers=_auth(r.json()["token"])).status_code == 401
    assert _commerce(ctx, three["a"]).status_code == 200


def test_the_database_refuses_to_resurrect_a_revoked_session(ctx, three):
    """Not even a direct UPDATE can clear revoked_at, move a session to another account, or
    lower the epoch (models/auth_invariants.py) — the authority's refusal is permanent."""
    from sqlalchemy import text
    from sqlalchemy.exc import DatabaseError
    sid = _sid(three["b"])
    ctx.client.delete(f"{API}/me/sessions/{sid}", headers=_auth(three["a"]))
    with ctx.SM() as db:
        for stmt in ("UPDATE auth_sessions SET revoked_at = NULL WHERE id = :s",
                     "UPDATE auth_sessions SET revoked_at = CURRENT_TIMESTAMP WHERE id = :s"):
            with pytest.raises(DatabaseError, match="stays revoked"):
                db.execute(text(stmt), {"s": sid})
            db.rollback()
        with pytest.raises(DatabaseError, match="never changes id or owner"):
            db.execute(text("UPDATE auth_sessions SET user_id = 'someone-else' WHERE id = :s"),
                       {"s": _sid(three["a"])})
        db.rollback()
        db.execute(text("UPDATE users SET auth_epoch = auth_epoch + 2 WHERE id = :u"), {"u": three["uid"]})
        db.commit()
        with pytest.raises(DatabaseError, match="only ever advances"):
            db.execute(text("UPDATE users SET auth_epoch = auth_epoch - 1 WHERE id = :u"), {"u": three["uid"]})
        db.rollback()
        assert db.get(AuthSession, sid).revoked_at is not None


def test_redis_has_no_say_in_any_decision(ctx, three):
    """The shared Redis holding pre-M3-style "active" markers, an epoch of 0 and a valid
    checkpoint for a REVOKED session changes nothing; flushing it changes nothing either."""
    sid_b = _sid(three["b"])
    toks_b = _tokens(ctx, three["b"])
    ctx.client.delete(f"{API}/me/sessions/{sid_b}", headers=_auth(three["a"]))
    ctx.redis.mset({f"pe:auth_session:{sid_b}": "active", f"pe:auth_epoch:{three['uid']}": "0",
                    "pe:auth_store:checkpoint": "ok"})
    assert _downstream(ctx, *toks_b) == ("refuse", "refuse")
    assert _me(ctx, three["b"]).status_code == 401
    ctx.redis.flushdb()
    assert _downstream(ctx, *toks_b) == ("refuse", "refuse")
    restarted = TestClient(app)                              # a fresh client: same answers
    assert restarted.get(f"{API}/commerce/session-token", headers=_auth(three["b"])).status_code == 401
    assert _downstream(ctx, *_tokens(ctx, three["a"])) == ("accept", "accept")


# ---- uncertain commits and an unavailable authority ----------------------------------------

def test_a_revocation_that_cannot_be_recorded_is_a_503_and_revokes_nothing(ctx, three, monkeypatch):
    from sqlalchemy.exc import OperationalError
    from PE.weespas.services import revocation_outbox
    sid = _sid(three["b"])

    def db_down(db, user_id, s):
        raise OperationalError("INSERT", {}, Exception("connection lost (injected)"))

    monkeypatch.setattr(revocation_outbox, "record_session_revoked", db_down)
    r = ctx.client.delete(f"{API}/me/sessions/{sid}", headers=_auth(three["a"]))
    assert r.status_code == 503 and r.json()["detail"]["code"] == "revocation_not_recorded"
    with ctx.SM() as db:
        assert db.get(AuthSession, sid).revoked_at is None   # rolled back with its record
    assert _me(ctx, three["b"]).status_code == 200


def test_a_commit_whose_acknowledgement_is_lost_is_reported_from_the_database(ctx, three, monkeypatch):
    """The server committed but the client saw an error: the revocation IS in force, and the
    response says so (re-read on a new connection) instead of "nothing changed"."""
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import Session as OrmSession
    sid = _sid(three["b"])
    real_commit = OrmSession.commit
    state = {"armed": True}

    def commit_then_fail(self):
        real_commit(self)
        if state["armed"] and self.get(AuthSession, sid).revoked_at is not None:
            state["armed"] = False
            raise OperationalError("COMMIT", {}, Exception("connection reset after commit (injected)"))

    monkeypatch.setattr(OrmSession, "commit", commit_then_fail)
    r = ctx.client.delete(f"{API}/me/sessions/{sid}", headers=_auth(three["a"]))
    monkeypatch.setattr(OrmSession, "commit", real_commit)
    assert not state["armed"]
    assert r.status_code == 200 and r.json()["status"] == "revoked"
    assert _me(ctx, three["b"]).status_code == 401


def test_an_unknowable_commit_outcome_is_never_reported_as_done(ctx, three, monkeypatch):
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import Session as OrmSession
    from PE.weespas.services import session_service as ss
    sid = _sid(three["b"])

    def commit_fails(self):
        raise OperationalError("COMMIT", {}, Exception("connection reset (injected)"))

    real_commit, real_recheck = OrmSession.commit, ss._recheck_committed
    monkeypatch.setattr(OrmSession, "commit", commit_fails)
    monkeypatch.setattr(ss, "_recheck_committed", lambda bind, s: None)
    r = ctx.client.delete(f"{API}/me/sessions/{sid}", headers=_auth(three["a"]))
    monkeypatch.setattr(OrmSession, "commit", real_commit)
    monkeypatch.setattr(ss, "_recheck_committed", real_recheck)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "revocation_outcome_unknown"
    # ...and the retry the message asks for is safe and conclusive.
    r = ctx.client.delete(f"{API}/me/sessions/{sid}", headers=_auth(three["a"]))
    assert r.status_code == 200 and r.json()["status"] == "revoked"


def test_an_account_wide_sign_out_that_cannot_be_committed_is_a_503_not_a_fresh_token(ctx, three, monkeypatch):
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import Session as OrmSession

    def commit_fails(self):
        raise OperationalError("COMMIT", {}, Exception("connection reset (injected)"))

    epoch = _epoch(ctx, three["uid"])
    real_commit = OrmSession.commit
    monkeypatch.setattr(OrmSession, "commit", commit_fails)
    r = ctx.client.delete(f"{API}/me/sessions", headers=_auth(three["a"]))
    monkeypatch.setattr(OrmSession, "commit", real_commit)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "revocation_not_recorded"
    assert "token" not in r.text
    assert _epoch(ctx, three["uid"]) == epoch
    assert _me(ctx, three["b"]).status_code == 200


def test_an_unavailable_authority_is_503_everywhere_never_admitted(ctx, three, monkeypatch):
    """The decision cannot be taken (database down / pool exhausted / timeout — all surface as
    SQLAlchemyError): Weespas, the telemetry routes and the introspection endpoint answer 503,
    and none of them falls back to anything cached. Not a sign-out: 503, not 401."""
    from sqlalchemy.exc import OperationalError
    from PE.weespas.services import session_authority
    toks = _tokens(ctx, three["a"])
    real = session_authority.Session.execute

    def down(self, *a, **k):
        raise OperationalError("SELECT", {}, Exception("could not connect (injected)"))

    monkeypatch.setattr(session_authority.Session, "execute", down)
    try:
        me = _me(ctx, three["a"])
        assert me.status_code == 503 and me.json()["detail"]["code"] == "authorization_unavailable"
        assert ctx.client.get(f"{API}/insar/verify", headers=_auth(toks[1])).status_code == 503
        assert _introspect(ctx, toks[0], "commerce").status_code == 503
        assert _introspect(ctx, toks[1], "insar").status_code == 503
        # Optional-auth routes too: a token that cannot be decided is not quietly anonymous.
        assert ctx.client.get(f"{API}/properties/shorts", headers=_auth(three["a"])).status_code == 503
    finally:
        monkeypatch.setattr(session_authority.Session, "execute", real)
    assert _me(ctx, three["a"]).status_code == 200
    assert _downstream(ctx, *toks) == ("accept", "accept")


# ---- Weespas endpoints that accept the InSAR telemetry token -----------------------------

@pytest.fixture
def telemetry(ctx, three, monkeypatch):
    """B's InSAR token, the endpoints it may reach, and recorders for their side effects."""
    import PE.weespas.routers.insar_telemetry as itr
    import PE.weespas.routers.insar as insar_router
    effects = {"metering": [], "contact": [], "stream": []}
    monkeypatch.setattr(itr, "safe_delay", lambda fn, *a, **k: effects["metering"].append(k))
    real_fp = insar_router.contact_service.shop_footprint_exists

    def fp(*a, **k):
        effects["contact"].append(a)
        return real_fp(*a, **k)

    monkeypatch.setattr(insar_router.contact_service, "shop_footprint_exists", fp)
    return dict(tok=_insar(ctx, three["b"]).json()["token"], effects=effects)


def _telemetry_calls(ctx, tok):
    h = _auth(tok)
    return {
        "GET /insar/verify": ctx.client.get(f"{API}/insar/verify", headers=h),
        "GET /insar/shops/near": ctx.client.get(f"{API}/insar/shops/near?aoi=huruma", headers=h),
        "POST /insar/contact": ctx.client.post(f"{API}/insar/contact", headers=h,
                                               json={"shop_id": "s1", "aoi": "huruma", "shop_building_id": 1}),
        "POST /insar-telemetry/event": ctx.client.post(f"{API}/insar-telemetry/event", headers=h,
                                                       json={"action": "insar_building_view",
                                                             "building_id": 1, "aoi_code": "huruma"}),
    }


def test_telemetry_endpoints_accept_an_active_session(ctx, three, telemetry):
    for name, r in _telemetry_calls(ctx, telemetry["tok"]).items():
        assert r.status_code in (200, 202), (name, r.status_code, r.text[:200])
    assert len(telemetry["effects"]["metering"]) == 1 and len(telemetry["effects"]["contact"]) == 1


def test_telemetry_endpoints_refuse_a_signed_out_device_with_no_side_effect(ctx, three, telemetry):
    ctx.client.delete(f"{API}/me/sessions/{_sid(three['b'])}", headers=_auth(three["a"]))
    for name, r in _telemetry_calls(ctx, telemetry["tok"]).items():
        assert r.status_code == 401, (name, r.status_code)
        assert r.json()["detail"]["code"] == "session_revoked"
    assert telemetry["effects"]["metering"] == [] and telemetry["effects"]["contact"] == []


def test_telemetry_endpoints_refuse_an_account_wide_revocation(ctx, three, telemetry):
    ctx.client.post(f"{API}/auth/change-password", headers=_auth(three["a"]),
                    json={"old_password": PASSWORD, "new_password": "brand-new-pass-9"})
    for name, r in _telemetry_calls(ctx, telemetry["tok"]).items():
        assert r.status_code == 401, name
    assert telemetry["effects"]["metering"] == []


def test_telemetry_endpoints_refuse_bad_tokens(ctx, three, telemetry):
    claims = _claims(telemetry["tok"])
    from PE.weespas.services.auth_service import create_access_token, create_commerce_token
    bad = {
        "expired": pyjwt.encode({**claims, "exp": datetime.now(timezone.utc) - timedelta(minutes=1)},
                                settings.secret_key, algorithm="HS256"),
        "forged": pyjwt.encode(claims, "not-the-secret", algorithm="HS256"),
        "access token (wrong audience)": three["b"],
        "commerce token (wrong audience)": create_commerce_token(three["uid"], sid=_sid(three["b"])),
        "deleted user": pyjwt.encode({**claims, "sub": "no-such-user"}, settings.secret_key, algorithm="HS256")
            if not settings.insar_jwt_rs256_enabled else create_access_token("no-such-user"),
    }
    for label, tok in bad.items():
        for name, r in _telemetry_calls(ctx, tok).items():
            assert r.status_code == 401, (label, name, r.status_code)
    assert telemetry["effects"]["metering"] == [] and telemetry["effects"]["contact"] == []


def test_contact_stream_is_refused_before_any_header_and_delivers_nothing_after_revocation(ctx, three, monkeypatch):
    """A refused token gets a 401 and no stream at all. An OPEN stream re-decides the session
    before EVERY data frame: the first event published after the device's sign-out commits is
    not delivered, and the stream ends — not "within a heartbeat". (The revocation is committed
    from inside the event source, between two events: TestClient buffers a streamed body, so
    the client cannot interleave it.)"""
    import PE.weespas.routers.insar as insar_router
    opened = []
    published = []
    revoke_at_event_3 = {"sid": _sid(three["b"])}

    def fake_subscribe(channel, *, is_disconnected, heartbeat_s, max_connection_s, may_deliver=None):
        opened.append(channel)

        async def gen():
            yield ": connected\n\n"
            for i in range(20):
                if await is_disconnected():
                    return
                if i == 3 and revoke_at_event_3["sid"]:      # B is signed out from device A
                    with ctx.SM() as db:
                        out = session_service.revoke(db, three["uid"], revoke_at_event_3["sid"])
                        assert out.outcome == session_service.REVOKED
                published.append(i)
                if may_deliver is not None and not await may_deliver():
                    return
                yield f"data: {i}\n\n"
        return gen()

    monkeypatch.setattr(insar_router.event_bus, "sse_subscribe", fake_subscribe)
    monkeypatch.setattr(settings, "contact_sse_heartbeat_s", 3600.0)   # heartbeat re-check out of the picture
    tok = _insar(ctx, three["b"]).json()["token"]

    r = ctx.client.get(f"{API}/insar/contact/stream", headers=_auth(tok))
    assert r.status_code == 200
    frames = [l for l in r.text.splitlines() if l.startswith("data:")]
    assert frames == ["data: 0", "data: 1", "data: 2"]   # event 3 was published, never delivered
    assert published == [0, 1, 2, 3] and len(opened) == 1

    # A new attempt with the revoked token: 401, and the subscription is never opened.
    r = ctx.client.get(f"{API}/insar/contact/stream", headers=_auth(tok))
    assert r.status_code == 401 and "text/event-stream" not in r.headers.get("content-type", "")
    assert len(opened) == 1
    # Another device's stream is unaffected: every event delivered.
    revoke_at_event_3["sid"] = None
    r = ctx.client.get(f"{API}/insar/contact/stream", headers=_auth(_insar(ctx, three["a"]).json()["token"]))
    assert r.status_code == 200
    assert len([l for l in r.text.splitlines() if l.startswith("data:")]) == 20


# ---- Weespas → commerce S2S reads carry the caller's session ----------------------------------

def test_s2s_commerce_reads_are_bound_to_the_callers_session(ctx, three, monkeypatch):
    """/insar/shops/near and /insar/contact call commerce with a token Weespas mints for the
    caller. It carries the caller's sid and epoch, so commerce's session-authority check applies
    to it: accepted while the device is signed in, refused once it is signed out."""
    from PE.weespas.services import commerce_read_client
    sent = []

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"shops": [], "seller_uuid": None}

    def capture(url, json=None, headers=None, timeout=None):
        sent.append(headers["Authorization"][7:])
        return Resp()

    monkeypatch.setattr(commerce_read_client.requests, "post", capture)
    monkeypatch.setattr(commerce_read_client.requests, "get",
                        lambda url, headers=None, timeout=None: capture(url, headers=headers))
    sid = _sid(three["b"])
    commerce_read_client.shops_by_property(three["uid"], "user", ["p1"], sid=sid, epoch=0)
    commerce_read_client.seller_uuid_for_shop(three["uid"], "user", "s1", sid=sid, epoch=0)
    assert len(sent) == 2
    for tok in sent:
        assert _claims(tok)["sid"] == sid and _claims(tok)["ae"] == 0
        assert _introspect(ctx, tok, "commerce").json()["active"] is True
    ctx.client.delete(f"{API}/me/sessions/{sid}", headers=_auth(three["a"]))
    for tok in sent:
        assert _introspect(ctx, tok, "commerce").json() == {"active": False}


# ---- in-flight credential changes are serialized against revocation --------------------------

def test_a_password_change_cannot_commit_after_its_session_is_revoked(ctx, three, monkeypatch):
    """B's change-password was authorized at its start; B is signed out from A while it runs.
    The change re-decides B's session inside its own transaction (session fence): it is refused
    — the password, the epoch and the other devices are untouched."""
    import PE.weespas.routers.auth as auth_router
    real_verify = auth_router.verify_password
    sid_b = _sid(three["b"])
    epoch = _epoch(ctx, three["uid"])

    def verify_then_lose_the_race(plain, hashed):
        with ctx.SM() as db:
            assert session_service.revoke(db, three["uid"], sid_b).outcome == session_service.REVOKED
        return real_verify(plain, hashed)

    monkeypatch.setattr(auth_router, "verify_password", verify_then_lose_the_race)
    r = ctx.client.post(f"{API}/auth/change-password", headers=_auth(three["b"]),
                        json={"old_password": PASSWORD, "new_password": "attacker-chosen-9"})
    monkeypatch.setattr(auth_router, "verify_password", real_verify)
    assert r.status_code == 401 and r.json()["detail"]["code"] == "session_revoked"
    assert "token" not in r.text
    assert _epoch(ctx, three["uid"]) == epoch
    assert _me(ctx, three["a"]).status_code == 200 and _me(ctx, three["c"]).status_code == 200
    assert _sign_in(ctx, three["email"], "same password still works")


def test_sign_out_others_from_a_device_revoked_meanwhile_is_refused(ctx, three, monkeypatch):
    import PE.weespas.routers.me as me_router
    real_fence = me_router.fence_current_session
    sid_b = _sid(three["b"])

    def revoked_just_before(db, user):
        with ctx.SM() as other:
            session_service.revoke(other, three["uid"], sid_b)
        return real_fence(db, user)

    monkeypatch.setattr(me_router, "fence_current_session", revoked_just_before)
    r = ctx.client.delete(f"{API}/me/sessions", headers=_auth(three["b"]))
    assert r.status_code == 401 and r.json()["detail"]["code"] == "session_revoked"
    for k in "ac":                                        # nobody else was signed out by B
        assert _me(ctx, three[k]).status_code == 200
