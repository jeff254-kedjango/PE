"""A phone change (and a password change, and "sign out other devices") must leave no
earlier credential usable.

Access tokens are stateless JWTs; until now nothing could end one before it expired, so
a token copied off a device kept working after the owner changed their phone number —
and the token ALONE was enough to change the number (handing the account over for good,
since the phone is the login factor). Now:

  * every access token carries the account's credential epoch (`ae`) and is honoured
    only while it equals users.auth_epoch — checked in get_current_user (401
    session_revoked) and get_current_user_optional (anonymous);
  * a confirmed phone change, a password change and "sign out other devices" advance
    the epoch IN THE SAME TRANSACTION as the change, and return a fresh token to the
    device that made it;
  * starting a phone change requires re-authentication: the current password, or (for
    an account without one) a code sent to the CURRENT phone.

Runs against a real Redis (one-time codes are Lua scripts), like test_auth_flows.
"""
from jose import jwt as pyjwt
import pytest
from datetime import datetime, timedelta, timezone
from fastapi.security import HTTPAuthorizationCredentials

from PE.weespas.core.config import settings
from PE.weespas.models.user import User
from PE.weespas.services import otp_service
from PE.weespas.services.auth_service import (
    UNUSABLE_PASSWORD, create_access_token, get_current_user_optional, revoke_all_tokens,
)

from tests.auth_helpers import PASSWORD, device_token, make_user, unique_phone
from tests.test_auth_flows import API, ctx, _err, _last_code, _signup, _wrong  # noqa: F401  (ctx: fixture)


def _skip_cooldown(ctx, monkeypatch, *phones):
    """Same convention as test_auth_flows: these tests re-text a number within the
    60 s resend cooldown on purpose; the cooldown itself is covered there."""
    monkeypatch.setattr(settings, "otp_send_cooldown_s", 0)
    for p in phones:
        ctx.redis.delete(otp_service._cooldown_key(p))


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _me(ctx, token: str):
    return ctx.client.get(f"{API}/auth/me", headers=_auth(token))


def _epoch(ctx, user_id: str) -> int:
    with ctx.SM() as db:
        return db.query(User).filter(User.id == user_id).one().auth_epoch


def _change_phone(ctx, token: str, *, password=PASSWORD) -> tuple[str, dict]:
    new_phone = unique_phone()
    start = ctx.client.post(f"{API}/me/phone/start-change", headers=_auth(token),
                            json={"new_phone": new_phone, "current_password": password})
    assert start.status_code == 200, start.text
    ok = ctx.client.post(f"{API}/me/phone/confirm", headers=_auth(token),
                         json={"otp": _last_code(ctx, new_phone)})
    assert ok.status_code == 200, ok.text
    return new_phone, ok.json()


# ══════════════════════════════════════════════════════════════════════════════
# A successful phone change revokes every earlier credential
# ══════════════════════════════════════════════════════════════════════════════

def test_phone_change_revokes_every_earlier_token_and_returns_a_fresh_one(ctx):
    payload, signed_up = _signup(ctx)
    device_a = signed_up["token"]
    stolen = device_a                                    # an attacker copied this token
    uid = signed_up["user"]["id"]
    assert _me(ctx, stolen).status_code == 200

    new_phone, confirmed = _change_phone(ctx, device_a)
    assert confirmed["phone"] == new_phone
    assert _epoch(ctx, uid) == 1

    # The stolen copy — and the device's own old token — no longer authenticate anything.
    revoked = _me(ctx, stolen)
    assert revoked.status_code == 401 and _err(revoked)["code"] == "session_revoked"
    for path in ("/favorites/me", "/me/sessions", "/insar/session-token", "/commerce/session-token"):
        assert ctx.client.get(f"{API}{path}", headers=_auth(stolen)).status_code == 401, path
    # ...including the paths that would let it mint a replacement or move the phone back.
    assert ctx.client.post(f"{API}/me/phone/start-change", headers=_auth(stolen),
                           json={"new_phone": unique_phone(), "current_password": PASSWORD}).status_code == 401
    assert ctx.client.post(f"{API}/auth/change-password", headers=_auth(stolen),
                           json={"old_password": PASSWORD, "new_password": "brand-new-pass-1"}).status_code == 401

    # The device that made the change carries on with the fresh token.
    fresh = confirmed["token"]
    me = _me(ctx, fresh)
    assert me.status_code == 200 and me.json()["phone"] == new_phone


def test_replaying_an_old_token_never_restores_access(ctx, monkeypatch):
    payload, signed_up = _signup(ctx)
    old = signed_up["token"]
    _, confirmed = _change_phone(ctx, old)
    _skip_cooldown(ctx, monkeypatch, confirmed["phone"])
    # Re-using the old token over and over, before and after the new one is used, and
    # after a further sign-in: the epoch only moves forward.
    for _ in range(3):
        assert _me(ctx, old).status_code == 401
        assert _me(ctx, confirmed["token"]).status_code == 200
    login = ctx.client.post(f"{API}/auth/login", json={"phone": confirmed["phone"]})
    assert login.status_code == 200
    relogin = ctx.client.post(f"{API}/auth/verify-otp",
                              json={"phone": confirmed["phone"], "otp": _last_code(ctx, confirmed["phone"])})
    assert relogin.status_code == 200
    assert _me(ctx, relogin.json()["token"]).status_code == 200      # fresh sign-in works
    assert _me(ctx, old).status_code == 401


def test_revoked_token_is_anonymous_on_optional_auth_endpoints(ctx):
    payload, signed_up = _signup(ctx)
    old = signed_up["token"]
    _, confirmed = _change_phone(ctx, old)
    with ctx.SM() as db:
        as_old = get_current_user_optional(
            HTTPAuthorizationCredentials(scheme="Bearer", credentials=old), db)
        as_new = get_current_user_optional(
            HTTPAuthorizationCredentials(scheme="Bearer", credentials=confirmed["token"]), db)
    assert as_old is None
    assert as_new is not None and as_new.id == signed_up["user"]["id"]


def test_a_token_from_before_epochs_existed_works_until_the_first_revocation(ctx, monkeypatch):
    """A token with no `ae` claim counts as epoch 0. It also carries no `sid` (it predates
    device sessions), so it is admitted only inside the configured transition window."""
    monkeypatch.setattr(settings, "legacy_sessionless_tokens_until",
                        (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat())
    with ctx.SM() as db:
        user = make_user(db)
        uid = user.id
    legacy = pyjwt.encode(
        {"sub": uid, "role": "user", "exp": datetime.now(timezone.utc) + timedelta(minutes=5)},
        settings.secret_key, algorithm="HS256")
    assert _me(ctx, legacy).status_code == 200
    with ctx.SM() as db:
        revoke_all_tokens(db, db.query(User).filter(User.id == uid).one())
        db.commit()
    assert _me(ctx, legacy).status_code == 401


@pytest.mark.parametrize("claim", ["1", 1.0, True, None, [0]])
def test_a_malformed_epoch_claim_is_never_honoured(ctx, claim):
    with ctx.SM() as db:
        uid = make_user(db).id
    token = pyjwt.encode(
        {"sub": uid, "role": "user", "ae": claim,
         "exp": datetime.now(timezone.utc) + timedelta(minutes=5)},
        settings.secret_key, algorithm="HS256")
    assert _me(ctx, token).status_code == 401


def test_a_forged_future_epoch_cannot_outlive_a_revocation(ctx):
    """Only the server can mint `ae` (HS256 secret), but even its own token minted for
    epoch N dies when the account moves to N+1."""
    with ctx.SM() as db:
        uid = make_user(db).id
    current = device_token(uid, epoch=0)
    ahead = device_token(uid, epoch=1)
    assert _me(ctx, current).status_code == 200
    assert _me(ctx, ahead).status_code == 401          # not the current epoch
    with ctx.SM() as db:
        revoke_all_tokens(db, db.query(User).filter(User.id == uid).one())
        db.commit()
    assert _me(ctx, current).status_code == 401
    assert _me(ctx, ahead).status_code == 200


# ══════════════════════════════════════════════════════════════════════════════
# A stolen token alone cannot change the phone (step-up)
# ══════════════════════════════════════════════════════════════════════════════

def test_a_stolen_token_cannot_start_a_phone_change_without_the_password(ctx):
    payload, signed_up = _signup(ctx)
    stolen = signed_up["token"]
    attacker_phone = unique_phone()
    sent = len(ctx.sms)
    for body in ({"new_phone": attacker_phone},
                 {"new_phone": attacker_phone, "current_password": "guess-1234"}):
        r = ctx.client.post(f"{API}/me/phone/start-change", headers=_auth(stolen), json=body)
        # 403, not 401: the caller's session is valid — a 401 would sign the owner out.
        assert r.status_code == 403 and _err(r)["code"] == "reauthentication_required"
    assert len(ctx.sms) == sent                         # nothing texted anywhere
    with ctx.SM() as db:
        user = db.query(User).filter(User.id == signed_up["user"]["id"]).one()
        assert user.pending_phone is None and user.phone == payload["phone"]
        assert user.auth_epoch == 0
    assert _me(ctx, stolen).status_code == 200          # a refused attempt revokes nothing


def test_password_guessing_through_the_phone_change_is_attempt_limited(ctx, monkeypatch):
    monkeypatch.setattr(settings, "login_max_failures", 3)
    payload, signed_up = _signup(ctx)
    token = signed_up["token"]
    statuses = [ctx.client.post(f"{API}/me/phone/start-change", headers=_auth(token),
                                json={"new_phone": unique_phone(), "current_password": f"wrong-{i}"}
                                ).status_code for i in range(4)]
    assert statuses[:3] == [403, 403, 403] and statuses[3] == 429
    # Once the budget is spent even the right password is refused for the window.
    r = ctx.client.post(f"{API}/me/phone/start-change", headers=_auth(token),
                        json={"new_phone": unique_phone(), "current_password": PASSWORD})
    assert r.status_code == 429


def test_account_without_a_password_must_prove_the_current_phone(ctx, monkeypatch):
    """Accounts whose password was cleared (legacy, phone-only) re-authenticate with a
    code sent to the CURRENT phone; the two codes of one change are not interchangeable."""
    payload, signed_up = _signup(ctx)
    uid, old_phone = signed_up["user"]["id"], payload["phone"]
    with ctx.SM() as db:
        db.query(User).filter(User.id == uid).update({User.hashed_password: UNUSABLE_PASSWORD})
        db.commit()
    token = signed_up["token"]
    new_phone = unique_phone()
    # A legacy account was not texted seconds ago; this one was, at sign-up.
    _skip_cooldown(ctx, monkeypatch, old_phone)
    start = ctx.client.post(f"{API}/me/phone/start-change", headers=_auth(token),
                            json={"new_phone": new_phone})
    assert start.status_code == 200 and start.json()["current_phone_code_sent"] is True
    new_code, current_code = _last_code(ctx, new_phone), _last_code(ctx, old_phone)

    missing = ctx.client.post(f"{API}/me/phone/confirm", headers=_auth(token), json={"otp": new_code})
    assert missing.status_code == 400 and _err(missing)["code"] == "reauthentication_required"
    swapped = ctx.client.post(f"{API}/me/phone/confirm", headers=_auth(token),
                              json={"otp": current_code, "current_otp": new_code})
    assert swapped.status_code == 400
    assert _me(ctx, token).status_code == 200 and _epoch(ctx, uid) == 0   # nothing changed

    # Codes are single-use: a fresh start re-issues both.
    _skip_cooldown(ctx, monkeypatch, new_phone, old_phone)
    ctx.client.post(f"{API}/me/phone/start-change", headers=_auth(token), json={"new_phone": new_phone})
    ok = ctx.client.post(f"{API}/me/phone/confirm", headers=_auth(token),
                         json={"otp": _last_code(ctx, new_phone), "current_otp": _last_code(ctx, old_phone)})
    assert ok.status_code == 200 and ok.json()["phone"] == new_phone
    assert _me(ctx, token).status_code == 401
    assert _me(ctx, ok.json()["token"]).status_code == 200


# ══════════════════════════════════════════════════════════════════════════════
# A failed or incomplete change revokes nothing and changes nothing
# ══════════════════════════════════════════════════════════════════════════════

def test_wrong_code_leaves_the_session_and_epoch_untouched(ctx):
    payload, signed_up = _signup(ctx)
    token, uid = signed_up["token"], signed_up["user"]["id"]
    new_phone = unique_phone()
    ctx.client.post(f"{API}/me/phone/start-change", headers=_auth(token),
                    json={"new_phone": new_phone, "current_password": PASSWORD})
    bad = ctx.client.post(f"{API}/me/phone/confirm", headers=_auth(token),
                          json={"otp": _wrong(_last_code(ctx, new_phone))})
    assert bad.status_code == 400
    assert _epoch(ctx, uid) == 0 and _me(ctx, token).status_code == 200


def test_expired_change_leaves_the_session_and_epoch_untouched(ctx):
    payload, signed_up = _signup(ctx)
    token, uid = signed_up["token"], signed_up["user"]["id"]
    new_phone = unique_phone()
    ctx.client.post(f"{API}/me/phone/start-change", headers=_auth(token),
                    json={"new_phone": new_phone, "current_password": PASSWORD})
    with ctx.SM() as db:
        db.query(User).filter(User.id == uid).update(
            {User.pending_contact_expires_at: datetime.now(timezone.utc) - timedelta(seconds=1)})
        db.commit()
    gone = ctx.client.post(f"{API}/me/phone/confirm", headers=_auth(token),
                           json={"otp": _last_code(ctx, new_phone)})
    assert gone.status_code == 410
    assert _epoch(ctx, uid) == 0 and _me(ctx, token).status_code == 200


def test_number_taken_at_confirm_rolls_back_the_revocation_too(ctx):
    """The race the confirm step already handles (someone else claims the number between
    start and confirm → IntegrityError): the epoch bump is in the SAME transaction, so
    it rolls back with the phone update — no half-applied security state."""
    payload, signed_up = _signup(ctx)
    token, uid = signed_up["token"], signed_up["user"]["id"]
    new_phone = unique_phone()
    ctx.client.post(f"{API}/me/phone/start-change", headers=_auth(token),
                    json={"new_phone": new_phone, "current_password": PASSWORD})
    code = _last_code(ctx, new_phone)
    with ctx.SM() as db:
        make_user(db, phone=new_phone)                  # claimed in the meantime
    r = ctx.client.post(f"{API}/me/phone/confirm", headers=_auth(token), json={"otp": code})
    assert r.status_code == 409
    with ctx.SM() as db:
        user = db.query(User).filter(User.id == uid).one()
        assert user.phone == payload["phone"] and user.auth_epoch == 0
    assert _me(ctx, token).status_code == 200


# ══════════════════════════════════════════════════════════════════════════════
# Revocation is per account
# ══════════════════════════════════════════════════════════════════════════════

def test_one_accounts_revocation_never_touches_another_account(ctx):
    _, alice = _signup(ctx)
    _, bob = _signup(ctx)
    _change_phone(ctx, alice["token"])
    ctx.client.delete(f"{API}/me/sessions", headers=_auth(_me_token(ctx, alice)))
    assert _me(ctx, bob["token"]).status_code == 200
    assert _epoch(ctx, bob["user"]["id"]) == 0


def _me_token(ctx, signed_up) -> str:
    """Alice's current token after her phone change: sign in again with the password."""
    with ctx.SM() as db:
        user = db.query(User).filter(User.id == signed_up["user"]["id"]).one()
        return device_token(user.id, epoch=user.auth_epoch, db=db)


def test_concurrent_revocations_each_advance_the_epoch(ctx):
    """Two requests holding the same stale row both revoke: the SQL increment means
    neither is lost (a read-modify-write would leave the epoch at 1)."""
    with ctx.SM() as db:
        uid = make_user(db).id
    s1, s2 = ctx.SM(), ctx.SM()
    try:
        u1 = s1.query(User).filter(User.id == uid).one()
        u2 = s2.query(User).filter(User.id == uid).one()
        revoke_all_tokens(s1, u1); s1.commit()
        revoke_all_tokens(s2, u2); s2.commit()
    finally:
        s1.close(); s2.close()
    assert _epoch(ctx, uid) == 2


# ══════════════════════════════════════════════════════════════════════════════
# Password change and "sign out other devices" really revoke now
# ══════════════════════════════════════════════════════════════════════════════

def test_password_change_revokes_other_tokens_and_keeps_this_device_signed_in(ctx):
    payload, signed_up = _signup(ctx)
    old = signed_up["token"]
    r = ctx.client.post(f"{API}/auth/change-password", headers=_auth(old),
                        json={"old_password": PASSWORD, "new_password": "brand-new-pass-1"})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert _me(ctx, old).status_code == 401
    assert _me(ctx, r.json()["token"]).status_code == 200


def test_wrong_old_password_revokes_nothing(ctx):
    payload, signed_up = _signup(ctx)
    old = signed_up["token"]
    r = ctx.client.post(f"{API}/auth/change-password", headers=_auth(old),
                        json={"old_password": "not-it-at-all", "new_password": "brand-new-pass-1"})
    assert r.status_code == 401
    assert _me(ctx, old).status_code == 200 and _epoch(ctx, signed_up["user"]["id"]) == 0


def test_sign_out_other_devices_ends_their_tokens(ctx):
    payload, signed_up = _signup(ctx)
    this_device = signed_up["token"]
    other_device = device_token(signed_up["user"]["id"], epoch=0)   # a second sign-in
    assert _me(ctx, other_device).status_code == 200
    r = ctx.client.delete(f"{API}/me/sessions", headers=_auth(this_device))
    assert r.status_code == 200
    assert _me(ctx, other_device).status_code == 401
    assert _me(ctx, this_device).status_code == 401      # replaced by the fresh token below
    assert _me(ctx, r.json()["token"]).status_code == 200


def test_refused_current_phone_code_texts_nothing_to_the_new_number(ctx):
    """Passwordless step-up: when the CURRENT phone can't be texted right now (its
    resend cooldown — here, sign-up just texted it), the start is refused BEFORE the new
    number gets a code, and nothing is left pending."""
    payload, signed_up = _signup(ctx)
    uid = signed_up["user"]["id"]
    with ctx.SM() as db:
        db.query(User).filter(User.id == uid).update({User.hashed_password: UNUSABLE_PASSWORD})
        db.commit()
    new_phone = unique_phone()
    r = ctx.client.post(f"{API}/me/phone/start-change", headers=_auth(signed_up["token"]),
                        json={"new_phone": new_phone})
    assert r.status_code == 429
    assert new_phone not in [to for to, _ in ctx.sms]
    with ctx.SM() as db:
        assert db.query(User).filter(User.id == uid).one().pending_phone is None
