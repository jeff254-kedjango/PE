"""Per-device sign-out is real (services/session_service.py, routers/me.py).

Devices A, B and C of one account sign in independently through the API. Signing ONE out:
its Weespas token, and the commerce / InSAR tokens minted from it, stop working; it cannot
mint new ones; the other devices and the account epoch are untouched. Plus: the session list,
ownership (another user cannot revoke yours, ids are not guessable into someone else's),
idempotency, the current device signing itself out, races, a lost shared store, and every
Weespas endpoint that accepts the InSAR telemetry token (/insar/verify, shops/near, contact,
contact/stream, the metering sink) — including that a refused request has no side effect.
There are no refresh tokens in this system: the token exchanges are the commerce and InSAR
session-token mints, covered here."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from jose import jwt as pyjwt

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
    return pyjwt.get_unverified_claims(token)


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


def _marker(ctx, sid):
    return ctx.redis.get(f"{session_service.KEY_PREFIX}{sid}")


# ---- identity ----------------------------------------------------------------------------

def test_each_sign_in_is_its_own_server_controlled_session(ctx, three):
    sids = {_sid(three[k]) for k in "abc"}
    assert len(sids) == 3
    for k in "abc":
        assert _me(ctx, three[k]).status_code == 200
    with ctx.SM() as db:
        rows = db.query(AuthSession).filter(AuthSession.user_id == three["uid"]).all()
    assert {r.id for r in rows} == sids and all(r.revoked_at is None for r in rows)
    for s in sids:
        assert _marker(ctx, s) == "active"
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
    assert r.json()["status"] == "revoked" and r.json()["propagation"] == "complete"

    # B: Weespas refuses it, as a revoked session.
    me = _me(ctx, three["b"])
    assert me.status_code == 401 and me.json()["detail"]["code"] == "session_revoked"
    # B cannot exchange its revoked token for new downstream credentials.
    assert _commerce(ctx, three["b"]).status_code == 401
    assert _insar(ctx, three["b"]).status_code == 401
    # B's EXISTING downstream tokens: their session reads "revoked" in the shared store, which
    # is what commerce / InSAR check (their own tests pin that rule), and InSAR's gate refuses.
    assert _claims(commerce_b)["sid"] == _claims(insar_b)["sid"] == _sid(three["b"])
    assert _marker(ctx, _sid(three["b"])) == "revoked"
    assert ctx.client.get(f"{API}/insar/verify", headers=_auth(insar_b)).status_code == 401

    # A and C are untouched, downstream included; the epoch did not move.
    for k in "ac":
        assert _me(ctx, three[k]).status_code == 200
        assert _commerce(ctx, three[k]).status_code == 200
        assert ctx.client.get(f"{API}/insar/verify",
                              headers=_auth(_insar(ctx, three[k]).json()["token"])).status_code == 200
        assert _marker(ctx, _sid(three[k])) == "active"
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
    assert _marker(ctx, _sid(three["b"])) == "active"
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
    assert ctx.redis.get(f"pe:auth_epoch:{three['uid']}") in (None, str(before))


# ---- races and persistence ---------------------------------------------------------------

def test_a_mint_racing_a_revocation_cannot_resurrect_the_session(ctx, three, monkeypatch):
    """The worst interleaving, forced: B's mint has passed the database check, then B is
    signed out (committed + tombstoned), THEN the mint writes its marker. The marker write is
    refused by the tombstone and the mint's re-read sees the revocation: no token is handed
    out, and the session stays revoked everywhere. (Truly concurrent requests on Postgres:
    tests/postgres/test_revocation_concurrency.py.)"""
    sid = _sid(three["b"])
    real = session_service.publish_active
    fired = []

    def revoke_in_the_middle(s):
        if s == sid and not fired:
            fired.append(True)
            with ctx.SM() as db:
                assert session_service.revoke(db, three["uid"], sid).propagation == "complete"
        return real(s)

    monkeypatch.setattr(session_service, "publish_active", revoke_in_the_middle)
    r = _commerce(ctx, three["b"])
    assert fired
    assert r.status_code == 401 and r.json()["detail"]["code"] == "session_revoked"
    assert _marker(ctx, sid) == "revoked"
    with ctx.SM() as db:
        assert db.get(AuthSession, sid).revoked_at is not None
    assert _commerce(ctx, three["a"]).status_code == 200


def test_a_mint_whose_marker_lands_before_the_revocation_commits_is_refused_by_the_reread(ctx, three, monkeypatch):
    """The other interleaving: the marker is written, THEN the revocation commits (its
    tombstone not yet published), THEN the mint re-reads the session — it must refuse."""
    sid = _sid(three["b"])
    real = session_service.publish_active

    def revoke_after_marking(s):
        out = real(s)
        if s == sid:
            with ctx.SM() as db:
                db.query(AuthSession).filter(AuthSession.id == sid).update(
                    {AuthSession.revoked_at: datetime.now(timezone.utc)})
                db.commit()
        return out

    monkeypatch.setattr(session_service, "publish_active", revoke_after_marking)
    r = _commerce(ctx, three["b"])
    assert r.status_code == 401


def test_the_tombstone_is_never_overwritten_by_a_late_mint(ctx, three):
    sid = _sid(three["b"])
    with ctx.SM() as db:
        assert session_service.revoke(db, three["uid"], sid).propagation == "complete"
    assert session_service.publish_active(sid) is False      # a mint that lost the race
    assert _marker(ctx, sid) == "revoked"


def test_revocation_survives_a_lost_shared_store_and_a_restart(ctx, three):
    """The database is the authority: after the shared store loses everything (flush) and
    a fresh app/DB session (restart), B stays signed out everywhere and A recovers."""
    sid_b = _sid(three["b"])
    ctx.client.delete(f"{API}/me/sessions/{sid_b}", headers=_auth(three["a"]))
    ctx.redis.flushdb()
    assert _marker(ctx, sid_b) is None and _marker(ctx, _sid(three["a"])) is None
    # Downstream now refuses everything (missing marker = refused); the web app re-mints:
    restarted = TestClient(app)
    assert restarted.get(f"{API}/commerce/session-token", headers=_auth(three["b"])).status_code == 401
    assert _marker(ctx, sid_b) is None                      # a revoked session never re-marks
    assert restarted.get(f"{API}/commerce/session-token", headers=_auth(three["a"])).status_code == 200
    assert _marker(ctx, _sid(three["a"])) == "active"       # the healthy device heals itself
    assert restarted.get(f"{API}/auth/me", headers=_auth(three["b"])).status_code == 401


def test_store_down_on_revoke_is_202_pending_and_the_worker_completes_it(ctx, three, monkeypatch):
    """The store refuses the write: the revocation is still durable (Weespas refuses B at
    once) and reported as PENDING — never as done — until the outbox worker delivers it."""
    from redis.exceptions import ConnectionError as RedisConnectionError
    from PE.weespas.services import revocation_outbox
    sid = _sid(three["b"])
    real = revocation_outbox.apply_to_store

    def down(client, ev):
        raise RedisConnectionError("store unreachable (injected)")

    monkeypatch.setattr(revocation_outbox, "apply_to_store", down)
    r = ctx.client.delete(f"{API}/me/sessions/{sid}", headers=_auth(three["a"]))
    assert r.status_code == 202
    assert r.json() == {"status": "revoked", "propagation": "pending",
                        "message": "Signed out of Weespas. Finishing on Trade and the risk map…"}
    assert _me(ctx, three["b"]).status_code == 401           # Weespas already refuses it
    listed = {x["id"]: x["state"] for x in ctx.client.get(f"{API}/me/sessions", headers=_auth(three["a"])).json()}
    assert listed[sid] == "revoking"                         # a reload shows it unfinished
    st = ctx.client.get(f"{API}/me/sessions/{sid}/revocation", headers=_auth(three["a"]))
    assert st.status_code == 202 and st.json()["propagation"] == "pending"
    # A retry while the store is still down: same honest answer, nothing duplicated.
    assert ctx.client.delete(f"{API}/me/sessions/{sid}", headers=_auth(three["a"])).status_code == 202

    monkeypatch.setattr(revocation_outbox, "apply_to_store", real)
    with ctx.SM() as db:
        from PE.weespas.models.revocation_outbox import RevocationEvent
        db.query(RevocationEvent).update({RevocationEvent.next_attempt_at: datetime.now(timezone.utc)})
        db.commit()
        res = revocation_outbox.drain_once(db, "test-worker")
    assert res.published == 1
    assert _marker(ctx, sid) == "revoked"
    st = ctx.client.get(f"{API}/me/sessions/{sid}/revocation", headers=_auth(three["a"]))
    assert st.status_code == 200 and st.json()["propagation"] == "complete"
    listed = {x["id"] for x in ctx.client.get(f"{API}/me/sessions", headers=_auth(three["a"])).json()}
    assert sid not in listed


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
        assert db.get(AuthSession, sid).revoked_at is None   # rolled back with the event
    assert _me(ctx, three["b"]).status_code == 200


def test_store_down_on_mint_is_503_not_a_sign_out(ctx, three, monkeypatch):
    def down(_sid):
        raise session_service.SessionStoreUnavailable()
    monkeypatch.setattr(session_service, "publish_active", down)
    r = _commerce(ctx, three["a"])
    assert r.status_code == 503 and r.json()["detail"]["code"] == "session_store_unavailable"
    assert _me(ctx, three["a"]).status_code == 200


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


def test_contact_stream_is_refused_before_any_header_and_ends_on_revocation(ctx, three, monkeypatch):
    """A refused token gets a 401 and no stream at all; an OPEN stream ends shortly after
    its device is signed out (re-checked at most every heartbeat)."""
    import PE.weespas.routers.insar as insar_router
    opened = []

    def fake_subscribe(channel, *, is_disconnected, heartbeat_s, max_connection_s):
        opened.append(channel)

        async def gen():
            yield ": connected\n\n"
            for i in range(200):
                if await is_disconnected():
                    return
                yield f"data: {i}\n\n"
                await asyncio.sleep(0.05)
        return gen()

    monkeypatch.setattr(insar_router.event_bus, "sse_subscribe", fake_subscribe)
    monkeypatch.setattr(settings, "contact_sse_heartbeat_s", 1.0)
    tok = _insar(ctx, three["b"]).json()["token"]

    # Open, read a little, sign the device out from A, and the stream ends well before 200 frames.
    frames = 0
    with ctx.client.stream("GET", f"{API}/insar/contact/stream", headers=_auth(tok)) as r:
        assert r.status_code == 200
        for line in r.iter_lines():
            if line.startswith("data:"):
                frames += 1
                if frames == 3:
                    revoker = TestClient(app)
                    assert revoker.delete(f"{API}/me/sessions/{_sid(three['b'])}",
                                          headers=_auth(three["a"])).status_code == 200
    assert 3 <= frames < 200
    assert len(opened) == 1

    # A new attempt with the revoked token: 401, and the subscription is never opened.
    r = ctx.client.get(f"{API}/insar/contact/stream", headers=_auth(tok))
    assert r.status_code == 401 and "text/event-stream" not in r.headers.get("content-type", "")
    assert len(opened) == 1
