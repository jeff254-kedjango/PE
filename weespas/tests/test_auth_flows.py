"""Authentication, sign-up and account-lifecycle journeys through the real HTTP API.

Every test drives the FastAPI app with TestClient against a private in-memory
database and a real Redis (production Lua). The SMS provider is replaced by an
in-memory recorder; nothing else is stubbed — code generation, hashing, limits,
token minting and `get_current_user` are the shipped code.

`conftest.py` runs the whole suite with DEBUG=true, so every assertion below that a
code is absent from a response or a log is also an assertion that the debug flag
no longer exposes it.
"""
from __future__ import annotations

import logging
import re
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from PE.weespas.core.config import settings
from PE.weespas.core.database import get_authority_db, get_db
from PE.weespas.main import app
from PE.weespas.models.user import User, UserRole
from PE.weespas.services import otp_service, sms_service
from PE.weespas.services import auth_service
from PE.weespas.services.auth_service import (
    UNUSABLE_PASSWORD, create_access_token, get_current_user, get_current_user_optional,
    verify_password,
)
from tests.auth_helpers import (
    device_token,
    PASSWORD, all_redis_text, make_user, memory_sessionmaker, unique_email, unique_phone,
)

API = "/api/v1"


@pytest.fixture
def ctx(auth_redis, sms_outbox):
    SM = memory_sessionmaker()

    def _override_db():
        db = SM()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    # The session authority's own pool (commerce / InSAR introspection, /health/authority).
    app.dependency_overrides[get_authority_db] = _override_db
    try:
        yield SimpleNamespace(client=TestClient(app), SM=SM, sms=sms_outbox, redis=auth_redis)
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_authority_db, None)


# ── helpers ───────────────────────────────────────────────────────────────────

def _signup_payload(**overrides) -> dict:
    data = {"name": "Amina Otieno", "email": unique_email("signup"),
            "phone": unique_phone(), "password": PASSWORD}
    data.update(overrides)
    return data


def _last_code(ctx, phone: str) -> str:
    for to, code in reversed(ctx.sms):
        if to == phone:
            return code
    raise AssertionError(f"no code was delivered to {phone}")


def _wrong(code: str) -> str:
    return f"{(int(code) + 1) % 1_000_000:06d}"


def _bearer(user_or_id) -> dict:
    uid = user_or_id if isinstance(user_or_id, str) else user_or_id.id
    return {"Authorization": f"Bearer {device_token(uid)}"}


def _err(resp) -> dict:
    detail = resp.json()["detail"]
    assert isinstance(detail, dict), detail
    return detail


def _user_by_phone(ctx, phone: str):
    with ctx.SM() as db:
        return db.query(User).filter(User.phone == phone).first()


def _signup(ctx, **overrides) -> tuple[dict, dict]:
    """Complete a sign-up; returns (payload, auth_response_json)."""
    payload = _signup_payload(**overrides)
    start = ctx.client.post(f"{API}/auth/register", json=payload)
    assert start.status_code == 202, start.text
    done = ctx.client.post(f"{API}/auth/register/verify", json={
        "registration_id": start.json()["registration_id"],
        "otp": _last_code(ctx, payload["phone"]),
    })
    assert done.status_code == 201, done.text
    return payload, done.json()


# A handful of endpoints behind get_current_user, across routers.
PROTECTED_GETS = [
    f"{API}/auth/me",
    f"{API}/favorites/me",
    f"{API}/me/sessions",
    f"{API}/notifications",
    f"{API}/commerce/session-token",
    f"{API}/insar/session-token",
    f"{API}/reveal/entitlement/me",
]


# ══════════════════════════════════════════════════════════════════════════════
# Sign-up
# ══════════════════════════════════════════════════════════════════════════════

def test_signup_start_creates_no_account_no_session_and_returns_no_code(ctx):
    payload = _signup_payload()
    resp = ctx.client.post(f"{API}/auth/register", json=payload)

    assert resp.status_code == 202
    body = resp.json()
    assert body["verification_required"] is True
    assert "token" not in body and "user" not in body and "otp" not in body
    assert body["expires_in"] == settings.otp_ttl_s
    assert body["resend_after"] == settings.otp_send_cooldown_s
    # the phone is echoed only as a masked hint
    assert payload["phone"] not in resp.text
    assert body["phone_hint"].endswith(payload["phone"][-3:])

    code = _last_code(ctx, payload["phone"])            # delivered to the phone…
    assert code not in resp.text                        # …and to nowhere else
    assert _user_by_phone(ctx, payload["phone"]) is None  # no row until verified


def test_signup_completes_only_with_the_code_and_yields_a_verified_account(ctx):
    payload = _signup_payload()
    start = ctx.client.post(f"{API}/auth/register", json=payload).json()
    code = _last_code(ctx, payload["phone"])

    wrong = ctx.client.post(f"{API}/auth/register/verify",
                            json={"registration_id": start["registration_id"], "otp": _wrong(code)})
    assert wrong.status_code == 401
    assert _err(wrong)["code"] == "invalid_code"
    assert _user_by_phone(ctx, payload["phone"]) is None

    done = ctx.client.post(f"{API}/auth/register/verify",
                           json={"registration_id": start["registration_id"], "otp": code})
    assert done.status_code == 201
    body = done.json()
    assert body["user"]["phone_verified"] is True
    assert body["user"]["role"] == "user" and body["user"]["roles"] == ["user"]

    user = _user_by_phone(ctx, payload["phone"])
    assert user is not None and user.phone_verified_at is not None and user.is_active
    assert verify_password(PASSWORD, user.hashed_password)

    me = ctx.client.get(f"{API}/auth/me", headers={"Authorization": f"Bearer {body['token']}"})
    assert me.status_code == 200 and me.json()["phone_verified"] is True


def test_signup_code_and_session_are_single_use(ctx):
    payload = _signup_payload()
    start = ctx.client.post(f"{API}/auth/register", json=payload).json()
    code = _last_code(ctx, payload["phone"])
    verify = {"registration_id": start["registration_id"], "otp": code}

    assert ctx.client.post(f"{API}/auth/register/verify", json=verify).status_code == 201
    again = ctx.client.post(f"{API}/auth/register/verify", json=verify)
    assert again.status_code == 410                      # the pending sign-up is gone
    with ctx.SM() as db:
        assert db.query(User).filter(User.phone == payload["phone"]).count() == 1


def test_signup_session_expires_and_must_be_restarted(ctx, monkeypatch):
    monkeypatch.setattr(settings, "registration_pending_ttl_s", 1)
    payload = _signup_payload()
    start = ctx.client.post(f"{API}/auth/register", json=payload).json()
    code = _last_code(ctx, payload["phone"])
    time.sleep(1.3)

    verify = ctx.client.post(f"{API}/auth/register/verify",
                             json={"registration_id": start["registration_id"], "otp": code})
    assert verify.status_code == 410 and _err(verify)["code"] == "registration_expired"
    resend = ctx.client.post(f"{API}/auth/register/resend",
                             json={"registration_id": start["registration_id"]})
    assert resend.status_code == 410
    assert _user_by_phone(ctx, payload["phone"]) is None


def test_unknown_registration_id_is_rejected(ctx):
    resp = ctx.client.post(f"{API}/auth/register/verify",
                           json={"registration_id": "x" * 43, "otp": "123456"})
    assert resp.status_code == 410


def test_signup_resend_issues_a_fresh_code_and_respects_the_cooldown(ctx, monkeypatch):
    payload = _signup_payload()
    start = ctx.client.post(f"{API}/auth/register", json=payload).json()
    first = _last_code(ctx, payload["phone"])
    rid = {"registration_id": start["registration_id"]}

    too_soon = ctx.client.post(f"{API}/auth/register/resend", json=rid)
    assert too_soon.status_code == 429
    assert _err(too_soon)["reason"] == "cooldown"
    assert 0 < int(too_soon.headers["Retry-After"]) <= settings.otp_send_cooldown_s
    assert len(ctx.sms) == 1                              # nothing was texted

    monkeypatch.setattr(settings, "otp_send_cooldown_s", 0)
    ctx.redis.delete(otp_service._cooldown_key(payload["phone"]))
    monkeypatch.setattr(otp_service, "generate_code", lambda: _wrong(first))
    ok = ctx.client.post(f"{API}/auth/register/resend", json=rid)
    assert ok.status_code == 200 and "otp" not in ok.json()
    second = _last_code(ctx, payload["phone"])
    assert second != first and second not in ok.text

    stale = ctx.client.post(f"{API}/auth/register/verify", json={**rid, "otp": first})
    assert stale.status_code == 401                       # the old code died
    assert ctx.client.post(f"{API}/auth/register/verify",
                           json={**rid, "otp": second}).status_code == 201


def test_signup_validation(ctx):
    short_pw = ctx.client.post(f"{API}/auth/register", json=_signup_payload(password="seven77"))
    assert short_pw.status_code == 422
    bad_phone = ctx.client.post(f"{API}/auth/register", json=_signup_payload(phone="12345"))
    assert bad_phone.status_code == 422
    bad_code = ctx.client.post(f"{API}/auth/register/verify",
                               json={"registration_id": "x" * 43, "otp": "12ab56"})
    assert bad_code.status_code == 422
    assert ctx.sms == []


def test_local_format_phone_is_accepted_and_normalised(ctx):
    local = "07" + unique_phone()[5:]                    # 07XXXXXXXX
    canonical = "+254" + local[1:]
    start = ctx.client.post(f"{API}/auth/register", json=_signup_payload(phone=local))
    assert start.status_code == 202
    done = ctx.client.post(f"{API}/auth/register/verify", json={
        "registration_id": start.json()["registration_id"], "otp": _last_code(ctx, canonical)})
    assert done.status_code == 201 and done.json()["user"]["phone"] == canonical


def test_signup_for_someone_elses_phone_cannot_plant_a_password(ctx, monkeypatch):
    """Pre-hijack: an attacker starts a sign-up for the VICTIM's phone with the
    attacker's password and waits. The victim then signs up for real. The account
    must be created from the victim's details only."""
    monkeypatch.setattr(settings, "otp_send_cooldown_s", 0)
    phone = unique_phone()
    attacker = _signup_payload(phone=phone, password="attacker-chosen-pw")
    victim = _signup_payload(phone=phone)

    codes = iter(["333333", "444444"])
    monkeypatch.setattr(otp_service, "generate_code", lambda: next(codes))
    a_start = ctx.client.post(f"{API}/auth/register", json=attacker).json()
    attacker_era_code = _last_code(ctx, phone)            # texted to the victim, not the attacker
    v_start = ctx.client.post(f"{API}/auth/register", json=victim).json()
    victim_code = _last_code(ctx, phone)
    assert (attacker_era_code, victim_code) == ("333333", "444444")

    # The attacker's pending sign-up cannot be completed with a superseded code.
    stale = ctx.client.post(f"{API}/auth/register/verify", json={
        "registration_id": a_start["registration_id"], "otp": attacker_era_code})
    assert stale.status_code == 401

    done = ctx.client.post(f"{API}/auth/register/verify", json={
        "registration_id": v_start["registration_id"], "otp": victim_code})
    assert done.status_code == 201

    user = _user_by_phone(ctx, phone)
    assert user.email == victim["email"]
    assert verify_password(PASSWORD, user.hashed_password)
    assert not verify_password("attacker-chosen-pw", user.hashed_password)
    bad = ctx.client.post(f"{API}/auth/login",
                          json={"phone": phone, "password": "attacker-chosen-pw"})
    assert bad.status_code == 401
    # …and the attacker's parked details can no longer become an account.
    late = ctx.client.post(f"{API}/auth/register/verify", json={
        "registration_id": a_start["registration_id"], "otp": victim_code})
    assert late.status_code in (401, 409)
    with ctx.SM() as db:
        assert db.query(User).filter(User.phone == phone).count() == 1


def test_signup_conflict_message_is_generic_and_sends_nothing(ctx):
    with ctx.SM() as db:
        active = make_user(db)
        deactivated = make_user(db, active=False)
        emails = (active.email, deactivated.email)
        phones = (active.phone, deactivated.phone)

    keys_before = set(ctx.redis.scan_iter("*"))
    bodies = []
    for kwargs in ({"email": emails[0]}, {"phone": phones[0]},
                   {"email": emails[1]}, {"phone": phones[1]}):
        resp = ctx.client.post(f"{API}/auth/register", json=_signup_payload(**kwargs))
        assert resp.status_code == 409
        bodies.append(resp.json())
    # One answer for: email taken / phone taken / belongs to a deactivated account.
    assert all(b == bodies[0] for b in bodies)
    assert _err(resp)["code"] == "registration_unavailable"
    assert "deactivat" not in resp.text.lower()
    assert ctx.sms == []                                   # no SMS to the real owners
    # nothing parked, no code stored, no send budget or cooldown charged to anyone
    assert set(ctx.redis.scan_iter("*")) == keys_before


def test_signup_code_completes_only_the_signup_that_requested_it(ctx, monkeypatch):
    """Two sign-ups parked for one phone: the code texted for the second cannot be used
    to complete the first."""
    monkeypatch.setattr(settings, "otp_send_cooldown_s", 0)
    phone = unique_phone()
    first = ctx.client.post(f"{API}/auth/register", json=_signup_payload(phone=phone)).json()
    second = ctx.client.post(f"{API}/auth/register", json=_signup_payload(phone=phone)).json()
    code_for_second = _last_code(ctx, phone)

    crossed = ctx.client.post(f"{API}/auth/register/verify", json={
        "registration_id": first["registration_id"], "otp": code_for_second})
    assert crossed.status_code == 401
    assert _user_by_phone(ctx, phone) is None
    ok = ctx.client.post(f"{API}/auth/register/verify", json={
        "registration_id": second["registration_id"], "otp": code_for_second})
    assert ok.status_code == 201


def test_resend_stops_once_the_identity_has_been_registered(ctx, monkeypatch):
    monkeypatch.setattr(settings, "otp_send_cooldown_s", 0)
    payload = _signup_payload()
    start = ctx.client.post(f"{API}/auth/register", json=payload).json()
    with ctx.SM() as db:                       # the phone's owner completes another way
        make_user(db, phone=payload["phone"])
    sent = len(ctx.sms)

    resend = ctx.client.post(f"{API}/auth/register/resend",
                             json={"registration_id": start["registration_id"]})
    assert resend.status_code == 409 and _err(resend)["code"] == "registration_unavailable"
    assert len(ctx.sms) == sent                # the owner is not texted again
    again = ctx.client.post(f"{API}/auth/register/resend",
                            json={"registration_id": start["registration_id"]})
    assert again.status_code == 410            # and the parked details are gone


def test_a_database_level_conflict_at_completion_is_a_clean_409(ctx, monkeypatch):
    """The uniqueness pre-check can be raced; the unique index is the backstop. Simulate
    the race by blinding the pre-check and make sure the IntegrityError is handled."""
    payload = _signup_payload()
    start = ctx.client.post(f"{API}/auth/register", json=payload).json()
    code = _last_code(ctx, payload["phone"])
    with ctx.SM() as db:
        make_user(db, email=payload["email"])                      # the competing winner
    monkeypatch.setattr(auth_service, "_identity_taken", lambda db, email, phone: False)

    resp = ctx.client.post(f"{API}/auth/register/verify",
                           json={"registration_id": start["registration_id"], "otp": code})
    assert resp.status_code == 409 and _err(resp)["code"] == "registration_unavailable"
    assert "token" not in resp.text
    with ctx.SM() as db:
        assert db.query(User).filter(User.email == payload["email"]).count() == 1
        assert db.query(User).filter(User.phone == payload["phone"]).count() == 0
    # the session is usable afterwards (the failed insert was rolled back)
    assert ctx.client.post(f"{API}/auth/register", json=_signup_payload()).status_code == 202


# ══════════════════════════════════════════════════════════════════════════════
# Deactivated accounts
# ══════════════════════════════════════════════════════════════════════════════

def test_public_registration_cannot_reactivate_a_deactivated_account(ctx):
    """The old behaviour: registering a deactivated account's email or phone flipped
    it back to active with a new password — and its roles."""
    with ctx.SM() as db:
        ghost = make_user(db, active=False, role=UserRole.ADMIN, roles=["admin", "agent"],
                          name="Former Admin")
        ghost_id, email, phone, old_hash = ghost.id, ghost.email, ghost.phone, ghost.hashed_password

    for kwargs in ({"email": email}, {"phone": phone}, {"email": email, "phone": phone}):
        resp = ctx.client.post(f"{API}/auth/register",
                               json=_signup_payload(password="new-owner-password", **kwargs))
        assert resp.status_code == 409
        assert "token" not in resp.text

    with ctx.SM() as db:
        row = db.query(User).filter(User.id == ghost_id).one()
        assert row.is_active is False                       # still deactivated
        assert row.hashed_password == old_hash              # password not replaced
        assert row.name == "Former Admin"
        assert row.role == UserRole.ADMIN and sorted(row.roles) == ["admin", "agent"]
        assert db.query(User).count() == 1                  # and no second account

    # The would-be new owner cannot sign in with the password they chose.
    login = ctx.client.post(f"{API}/auth/login",
                            json={"email": email, "password": "new-owner-password"})
    assert login.status_code == 401


def test_deactivated_account_cannot_sign_in_by_any_route(ctx):
    with ctx.SM() as db:
        user = make_user(db, active=False)
        uid, email, phone = user.id, user.email, user.phone

    # Correct password → told plainly (they proved the password), but no session.
    pw = ctx.client.post(f"{API}/auth/login", json={"email": email, "password": PASSWORD})
    assert pw.status_code == 403 and _err(pw)["code"] == "account_deactivated"
    assert "token" not in pw.text
    # Wrong password → indistinguishable from any other bad login.
    bad = ctx.client.post(f"{API}/auth/login", json={"email": email, "password": "nope-nope"})
    assert bad.status_code == 401 and _err(bad)["code"] == "invalid_credentials"

    # Phone code → the uniform answer, and nothing is texted.
    code_req = ctx.client.post(f"{API}/auth/login", json={"phone": phone})
    assert code_req.status_code == 200 and ctx.sms == []
    verify = ctx.client.post(f"{API}/auth/verify-otp", json={"phone": phone, "otp": "123456"})
    assert verify.status_code == 401

    # A token minted before deactivation stops working immediately.
    for url in PROTECTED_GETS:
        assert ctx.client.get(url, headers=_bearer(uid)).status_code == 401, url


def test_only_an_admin_can_reactivate_and_it_is_explicit(ctx):
    with ctx.SM() as db:
        admin = make_user(db, role=UserRole.ADMIN, roles=["admin"])
        plain = make_user(db)
        target = make_user(db, active=False, role=UserRole.AGENT, roles=["agent"])
        admin_id, plain_id = admin.id, plain.id
        tid, temail = target.id, target.email
    url = f"{API}/admin/users/{tid}/status"

    assert ctx.client.patch(url, json={"active": True}).status_code in (401, 403)       # anonymous
    assert ctx.client.patch(url, json={"active": True},
                            headers=_bearer(plain_id)).status_code == 403               # non-admin
    with ctx.SM() as db:
        assert db.query(User).filter(User.id == tid).one().is_active is False

    ok = ctx.client.patch(url, json={"active": True}, headers=_bearer(admin_id))
    assert ok.status_code == 200 and ok.json()["is_active"] is True

    login = ctx.client.post(f"{API}/auth/login", json={"email": temail, "password": PASSWORD})
    assert login.status_code == 200
    assert login.json()["user"]["roles"] == ["agent"]       # exactly what it had; nothing added


def test_reactivation_does_not_mark_an_unverified_phone_as_verified(ctx):
    with ctx.SM() as db:
        admin = make_user(db, role=UserRole.ADMIN, roles=["admin"])
        target = make_user(db, active=False, verified=False)
        admin_id, tid, temail = admin.id, target.id, target.email

    assert ctx.client.patch(f"{API}/admin/users/{tid}/status", json={"active": True},
                            headers=_bearer(admin_id)).status_code == 200
    login = ctx.client.post(f"{API}/auth/login", json={"email": temail, "password": PASSWORD})
    assert login.status_code == 403 and _err(login)["code"] == "phone_verification_required"


# ══════════════════════════════════════════════════════════════════════════════
# Unverified accounts
# ══════════════════════════════════════════════════════════════════════════════

def test_unverified_account_gets_no_session_from_a_correct_password(ctx):
    with ctx.SM() as db:
        user = make_user(db, verified=False)
        email, phone = user.email, user.phone

    for creds in ({"email": email, "password": PASSWORD}, {"phone": phone, "password": PASSWORD}):
        resp = ctx.client.post(f"{API}/auth/login", json=creds)
        assert resp.status_code == 403
        detail = _err(resp)
        assert detail["code"] == "phone_verification_required"
        assert "token" not in resp.text
        assert phone not in resp.text                       # only a masked hint
        assert detail["phone_hint"].endswith(phone[-3:])
    assert ctx.sms == []                                    # a password login never texts


def test_unverified_account_cannot_use_protected_operations_even_with_a_valid_token(ctx):
    """A token that predates verification (or any future mint path that forgets the
    check) is refused by the server on every protected route."""
    with ctx.SM() as db:
        legacy_admin = make_user(db, verified=False, role=UserRole.ADMIN, roles=["admin"])
        uid = legacy_admin.id
    headers = _bearer(uid)

    for url in PROTECTED_GETS:
        resp = ctx.client.get(url, headers=headers)
        assert resp.status_code == 401, url
    assert _err(ctx.client.get(f"{API}/auth/me", headers=headers))["code"] == "phone_verification_required"

    # state-changing calls too — including admin ones the account's role would allow
    assert ctx.client.patch(f"{API}/auth/me", json={"name": "x"}, headers=headers).status_code == 401
    assert ctx.client.post(f"{API}/auth/change-password", headers=headers,
                           json={"old_password": PASSWORD, "new_password": "another-pass-1"}).status_code == 401
    assert ctx.client.get(f"{API}/admin/users", headers=headers).status_code == 401
    assert ctx.client.post(f"{API}/me/phone/start-change", headers=headers,
                           json={"new_phone": unique_phone()}).status_code == 401
    with ctx.SM() as db:
        assert db.query(User).filter(User.id == uid).one().name == "Test User"


def _routes_behind_get_current_user():
    """Every (method, path) in the app whose dependency tree includes get_current_user —
    discovered from the router, not hand-picked, so a new protected route is covered the
    day it is added."""
    from fastapi.routing import APIRoute

    def uses(dependant) -> bool:
        return dependant.call is get_current_user or any(uses(d) for d in dependant.dependencies)

    found = []
    from tests.route_inventory import api_routes
    for methods, route_path, dependant in api_routes(app):
        if uses(dependant):
            path = re.sub(r"\{[^}]+\}", "1", route_path)
            for method in sorted(methods - {"HEAD", "OPTIONS"}):
                found.append((method, path))
    return found


def test_every_protected_route_refuses_unverified_and_deactivated_accounts(ctx):
    routes = _routes_behind_get_current_user()
    assert len(routes) > 60, "expected to discover the app's protected routes"
    with ctx.SM() as db:
        tokens = {
            "unverified": _bearer(make_user(db, verified=False, role=UserRole.ADMIN, roles=["admin"])),
            "deactivated": _bearer(make_user(db, active=False, role=UserRole.ADMIN, roles=["admin"])),
        }
    leaks = []
    for method, path in routes:
        for state, headers in tokens.items():
            resp = ctx.client.request(method, path, headers=headers, json={})
            if resp.status_code != 401:
                leaks.append((state, method, path, resp.status_code))
    assert leaks == []


def test_unverified_token_degrades_to_anonymous_on_optional_auth(ctx):
    from fastapi.security import HTTPAuthorizationCredentials

    with ctx.SM() as db:
        unverified = make_user(db, verified=False)
        verified = make_user(db)
        for user, expect_identity in ((unverified, False), (verified, True)):
            creds = HTTPAuthorizationCredentials(scheme="Bearer",
                                                 credentials=device_token(user.id, db=db))
            resolved = get_current_user_optional(credentials=creds, db=db)
            assert (resolved is not None) is expect_identity


def test_phone_code_sign_in_verifies_a_legacy_account(ctx):
    with ctx.SM() as db:
        user = make_user(db, verified=False)
        uid, phone = user.id, user.phone

    assert ctx.client.post(f"{API}/auth/login", json={"phone": phone}).status_code == 200
    resp = ctx.client.post(f"{API}/auth/verify-otp",
                           json={"phone": phone, "otp": _last_code(ctx, phone)})
    assert resp.status_code == 200 and resp.json()["user"]["phone_verified"] is True
    with ctx.SM() as db:
        assert db.query(User).filter(User.id == uid).one().phone_verified_at is not None
    assert ctx.client.get(f"{API}/auth/me", headers=_bearer(uid)).status_code == 200


def test_legacy_password_does_not_survive_verification_by_someone_who_did_not_prove_it(ctx):
    """The old sign-up let anyone register ANY phone with a password of their choosing.
    When the phone's real owner later verifies that account by code, the password the
    stranger planted must stop working — otherwise they simply share the account."""
    with ctx.SM() as db:
        squat = make_user(db, verified=False, password="planted-by-a-stranger")
        uid, email, phone = squat.id, squat.email, squat.phone

    # The stranger knows the password but cannot verify (no access to the phone).
    blocked = ctx.client.post(f"{API}/auth/login",
                              json={"email": email, "password": "planted-by-a-stranger"})
    assert blocked.status_code == 403

    # The phone's owner signs in with a code — no password involved.
    ctx.client.post(f"{API}/auth/login", json={"phone": phone})
    owner = ctx.client.post(f"{API}/auth/verify-otp",
                            json={"phone": phone, "otp": _last_code(ctx, phone)})
    assert owner.status_code == 200
    assert owner.json()["password_cleared"] is True
    with ctx.SM() as db:
        row = db.query(User).filter(User.id == uid).one()
        assert row.phone_verified_at is not None
        assert row.hashed_password == UNUSABLE_PASSWORD

    # The account is verified now, yet the planted password is dead — for every route.
    for creds in ({"email": email, "password": "planted-by-a-stranger"},
                  {"phone": phone, "password": "planted-by-a-stranger"},
                  {"email": email, "password": UNUSABLE_PASSWORD},
                  {"email": email, "password": ""}):
        resp = ctx.client.post(f"{API}/auth/login", json=creds)
        assert resp.status_code in (400, 401), creds
        assert "token" not in resp.text
    # The owner still gets in with their phone.
    ctx.redis.delete(otp_service._cooldown_key(phone))
    ctx.client.post(f"{API}/auth/login", json={"phone": phone})
    again = ctx.client.post(f"{API}/auth/verify-otp",
                            json={"phone": phone, "otp": _last_code(ctx, phone)})
    assert again.status_code == 200 and again.json()["password_cleared"] is False


def test_legacy_password_is_kept_when_the_same_request_proves_it(ctx):
    """A genuine legacy user knows the password AND holds the phone: presenting both in
    the verifying request keeps their password."""
    with ctx.SM() as db:
        user = make_user(db, verified=False)
        uid, email, phone = user.id, user.email, user.phone

    ctx.client.post(f"{API}/auth/login", json={"phone": phone})
    resp = ctx.client.post(f"{API}/auth/verify-otp", json={
        "phone": phone, "otp": _last_code(ctx, phone), "password": PASSWORD})
    assert resp.status_code == 200 and resp.json()["password_cleared"] is False
    pw = ctx.client.post(f"{API}/auth/login", json={"email": email, "password": PASSWORD})
    assert pw.status_code == 200 and pw.json()["user"]["id"] == uid


def test_a_wrong_password_alongside_a_valid_code_clears_it_too(ctx):
    with ctx.SM() as db:
        user = make_user(db, verified=False)
        email, phone = user.email, user.phone
    ctx.client.post(f"{API}/auth/login", json={"phone": phone})
    resp = ctx.client.post(f"{API}/auth/verify-otp", json={
        "phone": phone, "otp": _last_code(ctx, phone), "password": "not-the-password"})
    assert resp.status_code == 200 and resp.json()["password_cleared"] is True
    assert ctx.client.post(f"{API}/auth/login",
                           json={"email": email, "password": PASSWORD}).status_code == 401


def test_the_password_field_cannot_be_used_to_guess_passwords_without_the_code(ctx):
    """`password` on verify-otp is only looked at AFTER the code checks out."""
    with ctx.SM() as db:
        user = make_user(db, verified=False)
        uid, phone, old_hash = user.id, user.phone, user.hashed_password
    ctx.client.post(f"{API}/auth/login", json={"phone": phone})
    wrong_code = _wrong(_last_code(ctx, phone))
    for guess in (PASSWORD, "something-else"):
        resp = ctx.client.post(f"{API}/auth/verify-otp",
                               json={"phone": phone, "otp": wrong_code, "password": guess})
        assert resp.status_code == 401 and _err(resp)["code"] == "invalid_code"
    with ctx.SM() as db:
        row = db.query(User).filter(User.id == uid).one()
        assert row.hashed_password == old_hash and row.phone_verified_at is None


def test_a_verified_account_keeps_its_password_on_phone_code_sign_in(ctx):
    payload, _ = _signup(ctx)
    ctx.redis.delete(otp_service._cooldown_key(payload["phone"]))
    ctx.client.post(f"{API}/auth/login", json={"phone": payload["phone"]})
    resp = ctx.client.post(f"{API}/auth/verify-otp", json={
        "phone": payload["phone"], "otp": _last_code(ctx, payload["phone"])})
    assert resp.status_code == 200 and resp.json()["password_cleared"] is False
    assert ctx.client.post(f"{API}/auth/login",
                           json={"email": payload["email"], "password": PASSWORD}).status_code == 200


def test_a_wrong_code_does_not_verify_the_account(ctx):
    with ctx.SM() as db:
        user = make_user(db, verified=False)
        uid, phone = user.id, user.phone
    ctx.client.post(f"{API}/auth/login", json={"phone": phone})
    bad = ctx.client.post(f"{API}/auth/verify-otp",
                          json={"phone": phone, "otp": _wrong(_last_code(ctx, phone))})
    assert bad.status_code == 401
    with ctx.SM() as db:
        assert db.query(User).filter(User.id == uid).one().phone_verified_at is None


# ══════════════════════════════════════════════════════════════════════════════
# Phone-code login
# ══════════════════════════════════════════════════════════════════════════════

def test_code_request_never_returns_the_code_even_in_debug(ctx, monkeypatch):
    monkeypatch.setattr(settings, "debug", True)
    with ctx.SM() as db:
        phone = make_user(db).phone
    resp = ctx.client.post(f"{API}/auth/login", json={"phone": phone})
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"otp_sent", "message", "expires_in", "resend_after"}
    code = _last_code(ctx, phone)
    assert code not in resp.text

    resend_blocked = ctx.client.post(f"{API}/auth/resend-otp", json={"phone": phone})
    assert resend_blocked.status_code == 429 and code not in resend_blocked.text


def test_code_request_is_identical_for_real_unknown_and_deactivated_numbers(ctx):
    with ctx.SM() as db:
        real = make_user(db).phone
        dead = make_user(db, active=False).phone
    unknown = unique_phone()

    answers = {p: ctx.client.post(f"{API}/auth/login", json={"phone": p}) for p in (real, unknown, dead)}
    assert {r.status_code for r in answers.values()} == {200}
    assert answers[real].json() == answers[unknown].json() == answers[dead].json()
    assert [to for to, _ in ctx.sms] == [real]             # only the real account is texted

    # …and the limits behave identically too (no oracle via the 429 either).
    again = {p: ctx.client.post(f"{API}/auth/login", json={"phone": p}) for p in (real, unknown, dead)}
    assert {r.status_code for r in again.values()} == {429}
    assert again[real].json() == again[unknown].json() == again[dead].json()

    # A wrong guess reads the same whether or not the number has an account.
    wrong = {p: ctx.client.post(f"{API}/auth/verify-otp", json={"phone": p, "otp": "000000"})
             for p in (unknown, dead)}
    real_wrong = ctx.client.post(f"{API}/auth/verify-otp",
                                 json={"phone": real, "otp": _wrong(_last_code(ctx, real))})
    assert real_wrong.status_code == wrong[unknown].status_code == wrong[dead].status_code == 401
    assert real_wrong.json() == wrong[unknown].json() == wrong[dead].json()


def test_code_sms_is_sent_after_the_response_not_during_it(ctx):
    """If the SMS went out inside the request, a real number would answer measurably
    slower than an unknown one. The service must hand delivery to the caller's deferral
    hook (FastAPI BackgroundTasks) and send nothing itself."""
    with ctx.SM() as db:
        real = make_user(db).phone
        unknown = unique_phone()
        deferred = []
        defer = lambda fn, *args: deferred.append((fn, args))

        auth_service.request_login_code(db, real, defer=defer)
        auth_service.request_login_code(db, unknown, defer=defer)

    assert ctx.sms == []                                   # nothing sent synchronously
    assert len(deferred) == 1                              # only the real number is queued
    fn, args = deferred[0]
    assert fn is otp_service.deliver_code and args[0] == real
    fn(*args)
    assert [to for to, _ in ctx.sms] == [real]


def test_login_code_works_once(ctx):
    with ctx.SM() as db:
        phone = make_user(db).phone
    ctx.client.post(f"{API}/auth/login", json={"phone": phone})
    payload = {"phone": phone, "otp": _last_code(ctx, phone)}
    first = ctx.client.post(f"{API}/auth/verify-otp", json=payload)
    assert first.status_code == 200 and first.json()["token"]
    replay = ctx.client.post(f"{API}/auth/verify-otp", json=payload)
    assert replay.status_code == 401 and "token" not in replay.text


def test_expired_login_code_is_rejected(ctx, monkeypatch):
    monkeypatch.setattr(settings, "otp_ttl_s", 1)
    with ctx.SM() as db:
        phone = make_user(db).phone
    ctx.client.post(f"{API}/auth/login", json={"phone": phone})
    code = _last_code(ctx, phone)
    time.sleep(1.3)
    resp = ctx.client.post(f"{API}/auth/verify-otp", json={"phone": phone, "otp": code})
    assert resp.status_code == 401
    assert _err(resp)["code"] == "invalid_code"
    assert "expired" in _err(resp)["message"]


def test_brute_force_is_stopped_and_the_right_code_no_longer_works(ctx):
    with ctx.SM() as db:
        phone = make_user(db).phone
    ctx.client.post(f"{API}/auth/login", json={"phone": phone})
    code = _last_code(ctx, phone)

    statuses, remaining = [], []
    for _ in range(settings.otp_max_failures):
        r = ctx.client.post(f"{API}/auth/verify-otp", json={"phone": phone, "otp": _wrong(code)})
        statuses.append(r.status_code)
        remaining.append(_err(r).get("remaining_attempts"))
    assert statuses == [401, 401, 401, 401, 429]
    assert remaining[:4] == [4, 3, 2, 1]

    locked = ctx.client.post(f"{API}/auth/verify-otp", json={"phone": phone, "otp": code})
    assert locked.status_code == 429
    assert _err(locked)["code"] == "rate_limited" and _err(locked)["reason"] == "locked"
    assert int(locked.headers["Retry-After"]) > 0
    assert "token" not in locked.text


def test_requesting_new_codes_cannot_extend_a_brute_force(ctx, monkeypatch):
    monkeypatch.setattr(settings, "otp_send_cooldown_s", 0)
    with ctx.SM() as db:
        phone = make_user(db).phone

    def miss() -> int:
        return ctx.client.post(f"{API}/auth/verify-otp",
                               json={"phone": phone, "otp": _wrong(_last_code(ctx, phone))}).status_code

    ctx.client.post(f"{API}/auth/login", json={"phone": phone})
    assert [miss(), miss(), miss()] == [401, 401, 401]
    assert ctx.client.post(f"{API}/auth/resend-otp", json={"phone": phone}).status_code == 200
    assert miss() == 401                                   # 4th overall — NOT reset to 1st
    assert miss() == 429                                   # 5th overall → locked

    # While locked: no new code is issued or texted, by either endpoint.
    sent_before = len(ctx.sms)
    assert ctx.client.post(f"{API}/auth/resend-otp", json={"phone": phone}).status_code == 429
    assert ctx.client.post(f"{API}/auth/login", json={"phone": phone}).status_code == 429
    assert len(ctx.sms) == sent_before


def test_resend_cooldown_and_send_cap_over_http(ctx, monkeypatch):
    with ctx.SM() as db:
        phone = make_user(db).phone
    assert ctx.client.post(f"{API}/auth/login", json={"phone": phone}).status_code == 200
    first = _last_code(ctx, phone)

    blocked = ctx.client.post(f"{API}/auth/resend-otp", json={"phone": phone})
    assert blocked.status_code == 429 and _err(blocked)["reason"] == "cooldown"
    assert len(ctx.sms) == 1
    # the refused resend did not disturb the code the user already has
    assert ctx.client.post(f"{API}/auth/verify-otp",
                           json={"phone": phone, "otp": first}).status_code == 200

    monkeypatch.setattr(settings, "otp_send_cooldown_s", 0)
    ctx.redis.delete(otp_service._cooldown_key(phone))
    statuses = [ctx.client.post(f"{API}/auth/resend-otp", json={"phone": phone}).status_code
                for _ in range(settings.otp_send_max)]
    assert statuses == [200, 200, 429]                      # 3 per window in total
    assert len(ctx.sms) == settings.otp_send_max


def test_per_ip_limit_cannot_be_evaded_by_spoofing_the_forwarded_header(ctx, monkeypatch):
    monkeypatch.setattr(settings, "trusted_proxy_hops", 1)
    monkeypatch.setattr(settings, "otp_ip_send_max", 2)
    real_client = "41.90.64.50"

    def ask(spoofed_first_hop: str) -> int:
        return ctx.client.post(
            f"{API}/auth/login", json={"phone": unique_phone()},
            headers={"X-Forwarded-For": f"{spoofed_first_hop}, {real_client}"},
        ).status_code

    assert [ask("1.1.1.1"), ask("2.2.2.2"), ask("3.3.3.3")] == [200, 200, 429]
    # a different real client is unaffected
    other = ctx.client.post(f"{API}/auth/login", json={"phone": unique_phone()},
                            headers={"X-Forwarded-For": "1.1.1.1, 41.90.64.7"})
    assert other.status_code == 200


def test_one_client_cannot_spread_guesses_across_many_numbers_or_accounts(ctx, monkeypatch):
    """Each phone/account has its own small guess budget; a per-client budget bounds a
    single address walking across many of them — on code verification, sign-up
    verification and password sign-in alike."""
    monkeypatch.setattr(settings, "trusted_proxy_hops", 1)
    monkeypatch.setattr(settings, "auth_ip_attempt_max", 4)
    attacker = {"X-Forwarded-For": "41.90.64.60"}

    statuses = [
        ctx.client.post(f"{API}/auth/verify-otp", headers=attacker,
                        json={"phone": unique_phone(), "otp": "000000"}).status_code,
        ctx.client.post(f"{API}/auth/verify-otp", headers=attacker,
                        json={"phone": unique_phone(), "otp": "000000"}).status_code,
        ctx.client.post(f"{API}/auth/register/verify", headers=attacker,
                        json={"registration_id": "x" * 43, "otp": "000000"}).status_code,
        ctx.client.post(f"{API}/auth/login", headers=attacker,
                        json={"email": unique_email(), "password": "guess-guess"}).status_code,
    ]
    assert statuses == [401, 401, 410, 401]
    for path, body in (("/auth/verify-otp", {"phone": unique_phone(), "otp": "000000"}),
                       ("/auth/register/verify", {"registration_id": "x" * 43, "otp": "000000"}),
                       ("/auth/login", {"email": unique_email(), "password": "guess-guess"})):
        blocked = ctx.client.post(f"{API}{path}", headers=attacker, json=body)
        assert blocked.status_code == 429 and _err(blocked)["reason"] == "ip_limit", path
    # Someone else, elsewhere, is unaffected.
    fine = ctx.client.post(f"{API}/auth/verify-otp", headers={"X-Forwarded-For": "41.90.64.61"},
                           json={"phone": unique_phone(), "otp": "000000"})
    assert fine.status_code == 401


def test_auth_is_refused_not_bypassed_when_code_storage_is_down(ctx, monkeypatch, tmp_path):
    from redis import Redis

    with ctx.SM() as db:
        phone = make_user(db).phone
    ctx.client.post(f"{API}/auth/login", json={"phone": phone})
    code = _last_code(ctx, phone)

    dead = Redis.from_url(f"unix://{tmp_path}/down.sock", decode_responses=True,
                          socket_connect_timeout=1, socket_timeout=1)
    monkeypatch.setattr(otp_service, "_client", dead)
    with ctx.SM() as db:
        signed_in = _bearer(db.query(User).filter(User.phone == phone).one())
    for resp in (
        ctx.client.post(f"{API}/auth/verify-otp", json={"phone": phone, "otp": code}),
        ctx.client.post(f"{API}/auth/login", json={"phone": phone}),
        ctx.client.post(f"{API}/auth/resend-otp", json={"phone": phone}),
        ctx.client.post(f"{API}/auth/register", json=_signup_payload()),
        ctx.client.post(f"{API}/auth/register/verify",
                        json={"registration_id": "x" * 43, "otp": "123456"}),
        ctx.client.post(f"{API}/auth/register/resend", json={"registration_id": "x" * 43}),
        ctx.client.post(f"{API}/me/phone/start-change", headers=signed_in,
                        json={"new_phone": unique_phone(), "current_password": PASSWORD}),
        ctx.client.post(f"{API}/me/email/start-change", headers=signed_in,
                        json={"new_email": unique_email("x")}),
    ):
        assert resp.status_code == 503
        assert _err(resp)["code"] == "verification_unavailable"
        assert "token" not in resp.text
    # Password sign-in does not depend on the code store and keeps working.
    with ctx.SM() as db:
        email = db.query(User).filter(User.phone == phone).one().email
    assert ctx.client.post(f"{API}/auth/login",
                           json={"email": email, "password": PASSWORD}).status_code == 200


# ══════════════════════════════════════════════════════════════════════════════
# Password login
# ══════════════════════════════════════════════════════════════════════════════

def test_password_login_still_works_for_a_verified_account(ctx):
    payload, signed_up = _signup(ctx)
    by_email = ctx.client.post(f"{API}/auth/login",
                               json={"email": payload["email"].upper(), "password": PASSWORD})
    by_phone = ctx.client.post(f"{API}/auth/login",
                               json={"phone": payload["phone"], "password": PASSWORD})
    for resp in (by_email, by_phone):
        assert resp.status_code == 200
        assert resp.json()["user"]["id"] == signed_up["user"]["id"]
        assert ctx.client.get(f"{API}/auth/me",
                              headers={"Authorization": f"Bearer {resp.json()['token']}"}).status_code == 200


def test_bad_password_and_unknown_account_are_indistinguishable(ctx):
    with ctx.SM() as db:
        email = make_user(db).email
    wrong = ctx.client.post(f"{API}/auth/login", json={"email": email, "password": "wrong-wrong"})
    unknown = ctx.client.post(f"{API}/auth/login",
                              json={"email": unique_email("nobody"), "password": "wrong-wrong"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


@pytest.mark.parametrize("password", ["has\x00nul", "x" * 5000, "x" * 129])
def test_hostile_passwords_get_the_same_answer_for_existing_and_unknown_accounts(ctx, password):
    """A NUL byte or an oversized password makes the hasher raise. That used to be a 500
    for accounts that exist (and a 401 for ones that don't): a one-request oracle."""
    with ctx.SM() as db:
        real_email, real_phone = make_user(db).email, make_user(db).phone
        dead_email = make_user(db, active=False).email
    answers = [
        ctx.client.post(f"{API}/auth/login", json={"email": e, "password": password})
        for e in (real_email, dead_email, unique_email("nobody"))
    ] + [ctx.client.post(f"{API}/auth/login", json={"phone": real_phone, "password": password}),
         ctx.client.post(f"{API}/auth/login", json={"phone": unique_phone(), "password": password})]
    assert {r.status_code for r in answers} == {422}
    assert all(r.status_code < 500 for r in answers)


def test_malformed_login_and_signup_bodies_are_rejected_not_crashed(ctx):
    keys_before = set(ctx.redis.scan_iter("*"))
    for body in ({"email": 1, "password": "x"}, {"email": ["a"], "password": "x"},
                 {"phone": 5}, {"email": "a@b.co", "password": 7}, {}):
        resp = ctx.client.post(f"{API}/auth/login", json=body)
        assert resp.status_code in (400, 422), body
    nul = ctx.client.post(f"{API}/auth/register", json=_signup_payload(password="abcdefgh\x00"))
    assert nul.status_code == 422
    assert ctx.sms == []
    assert set(ctx.redis.scan_iter("*")) == keys_before    # and no send budget was spent


def test_password_guessing_is_throttled_per_account(ctx, monkeypatch):
    monkeypatch.setattr(settings, "login_max_failures", 3)
    with ctx.SM() as db:
        victim, bystander = make_user(db).email, make_user(db).email

    def attempt(email: str, password: str):
        return ctx.client.post(f"{API}/auth/login", json={"email": email, "password": password})

    assert [attempt(victim, f"guess-{i}").status_code for i in range(3)] == [401, 401, 401]
    blocked = attempt(victim, PASSWORD)                     # even the right password, now
    assert blocked.status_code == 429 and _err(blocked)["reason"] == "password"
    assert int(blocked.headers["Retry-After"]) > 0 and "token" not in blocked.text
    assert attempt(bystander, PASSWORD).status_code == 200  # other accounts unaffected


def test_successful_login_clears_the_password_failure_count(ctx, monkeypatch):
    monkeypatch.setattr(settings, "login_max_failures", 3)
    with ctx.SM() as db:
        email = make_user(db).email
    post = lambda pw: ctx.client.post(f"{API}/auth/login", json={"email": email, "password": pw})
    assert [post("no-1").status_code, post("no-2").status_code] == [401, 401]
    assert post(PASSWORD).status_code == 200
    assert [post("no-3").status_code, post("no-4").status_code] == [401, 401]
    assert post(PASSWORD).status_code == 200


# ══════════════════════════════════════════════════════════════════════════════
# Codes never leave through a response or a log
# ══════════════════════════════════════════════════════════════════════════════

def test_no_code_appears_in_any_response_or_log_across_the_whole_journey(ctx, monkeypatch, caplog):
    """Run sign-up, login, resend, phone change and email change with every logger
    captured at DEBUG and debug mode ON. Collect every code the server minted and
    every byte it sent back; no code may appear in either."""
    monkeypatch.setattr(settings, "debug", True)
    monkeypatch.setattr(settings, "otp_send_cooldown_s", 0)
    monkeypatch.setattr(settings, "otp_send_max", 50)
    minted: list[str] = []
    real_generate = otp_service.generate_code

    def spy() -> str:
        code = real_generate()
        minted.append(code)
        return code

    monkeypatch.setattr(otp_service, "generate_code", spy)
    responses: list[str] = []

    def call(method: str, path: str, **kw):
        resp = getattr(ctx.client, method)(f"{API}{path}", **kw)
        responses.append(resp.text + repr(dict(resp.headers)))
        return resp

    caplog.set_level(logging.DEBUG)

    payload = _signup_payload()
    start = call("post", "/auth/register", json=payload).json()
    call("post", "/auth/register/resend", json={"registration_id": start["registration_id"]})
    call("post", "/auth/register/verify", json={"registration_id": start["registration_id"], "otp": "000000"})
    done = call("post", "/auth/register/verify",
                json={"registration_id": start["registration_id"], "otp": _last_code(ctx, payload["phone"])})
    assert done.status_code == 201
    auth = {"Authorization": f"Bearer {done.json()['token']}"}

    call("post", "/auth/login", json={"phone": payload["phone"]})
    call("post", "/auth/resend-otp", json={"phone": payload["phone"]})
    call("post", "/auth/verify-otp", json={"phone": payload["phone"], "otp": "000000"})
    assert call("post", "/auth/verify-otp",
                json={"phone": payload["phone"], "otp": _last_code(ctx, payload["phone"])}).status_code == 200

    new_phone = unique_phone()
    assert call("post", "/me/phone/start-change", json={"new_phone": new_phone, "current_password": PASSWORD}, headers=auth).status_code == 200
    confirmed = call("post", "/me/phone/confirm", json={"otp": _last_code(ctx, new_phone)}, headers=auth)
    assert confirmed.status_code == 200
    auth = {"Authorization": f"Bearer {confirmed.json()['token']}"}   # the change revoked the old one
    assert call("post", "/me/email/start-change", json={"new_email": unique_email("changed")}, headers=auth).status_code == 200
    assert call("post", "/me/email/confirm", json={"otp": _last_code(ctx, new_phone)}, headers=auth).status_code == 200

    assert len(minted) >= 6
    assert sorted(code for _, code in ctx.sms) == sorted(minted)   # every code went to SMS only
    everything_sent_back = "\n".join(responses)
    for code in set(minted):
        pattern = re.compile(rf"(?<!\d){code}(?!\d)")
        assert not pattern.search(everything_sent_back), "a code leaked into an HTTP response"
        assert not pattern.search(caplog.text), "a code leaked into the application log"
    # nor is it at rest anywhere in Redis
    dump = all_redis_text(ctx.redis)
    for code in set(minted):
        assert not re.search(rf"(?<!\d){code}(?!\d)", dump)


def test_real_sms_path_without_a_provider_logs_no_code(auth_redis, monkeypatch, caplog):
    """Same check through the REAL sms_service (not the recorder) in the most common
    misconfiguration — no API key — which used to print the code to the log."""
    monkeypatch.setattr(settings, "debug", True)
    monkeypatch.setattr(settings, "at_api_key", None)
    SM = memory_sessionmaker()

    def _override_db():
        db = SM()
        try:
            yield db
        finally:
            db.close()

    minted: list[str] = []
    real_generate = otp_service.generate_code
    monkeypatch.setattr(otp_service, "generate_code",
                        lambda: (minted.append(real_generate()) or minted[-1]))
    app.dependency_overrides[get_db] = _override_db
    try:
        with SM() as db:
            phone = make_user(db).phone
        caplog.set_level(logging.DEBUG)
        resp = TestClient(app).post(f"{API}/auth/login", json={"phone": phone})
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert resp.status_code == 200 and len(minted) == 1
    assert minted[0] not in resp.text
    assert not re.search(rf"(?<!\d){minted[0]}(?!\d)", caplog.text)
    assert phone not in caplog.text
    assert "NOT delivered" in caplog.text
    assert sms_service.mask_phone(phone) in caplog.text


# ══════════════════════════════════════════════════════════════════════════════
# Phone / email change
# ══════════════════════════════════════════════════════════════════════════════

def test_phone_change_requires_the_code_sent_to_the_new_number(ctx):
    payload, signed_up = _signup(ctx)
    auth = {"Authorization": f"Bearer {signed_up['token']}"}
    new_phone = unique_phone()

    start = ctx.client.post(f"{API}/me/phone/start-change", json={"new_phone": new_phone, "current_password": PASSWORD}, headers=auth)
    assert start.status_code == 200 and set(start.json()) == {"ok", "expires_in", "current_phone_code_sent"}
    assert start.json()["current_phone_code_sent"] is False   # password re-auth was enough
    code = _last_code(ctx, new_phone)                       # texted to the NEW number

    bad = ctx.client.post(f"{API}/me/phone/confirm", json={"otp": _wrong(code)}, headers=auth)
    # 400, deliberately not 401: the caller is authenticated, and a 401 would make the web
    # app treat the session as dead and sign the user out over a typo.
    assert bad.status_code == 400 and _err(bad)["code"] == "invalid_code"
    assert ctx.client.get(f"{API}/auth/me", headers=auth).status_code == 200
    assert _user_by_phone(ctx, new_phone) is None

    ok = ctx.client.post(f"{API}/me/phone/confirm", json={"otp": code}, headers=auth)
    assert ok.status_code == 200 and ok.json()["phone"] == new_phone
    assert ok.json()["phone_verified"] is True
    # The change revoked the old session; the fresh token in the response replaces it.
    fresh = {"Authorization": f"Bearer {ok.json()['token']}"}
    replay = ctx.client.post(f"{API}/me/phone/confirm", json={"otp": code}, headers=fresh)
    assert replay.status_code == 400                        # nothing pending any more


def test_a_code_for_one_number_cannot_confirm_a_different_number(ctx, monkeypatch):
    """Start a change to a number you control (A), then switch the pending change to
    a number you DON'T control (B) and try to confirm it with A's code."""
    payload, signed_up = _signup(ctx)
    auth = {"Authorization": f"Bearer {signed_up['token']}"}
    mine, not_mine = unique_phone(), unique_phone()

    codes = iter(["111111", "222222"])
    monkeypatch.setattr(otp_service, "generate_code", lambda: next(codes))
    ctx.client.post(f"{API}/me/phone/start-change", json={"new_phone": mine, "current_password": PASSWORD}, headers=auth)
    code_for_mine = _last_code(ctx, mine)
    assert ctx.client.post(f"{API}/me/phone/start-change",
                           json={"new_phone": not_mine, "current_password": PASSWORD}, headers=auth).status_code == 200
    assert (code_for_mine, _last_code(ctx, not_mine)) == ("111111", "222222")

    stolen = ctx.client.post(f"{API}/me/phone/confirm", json={"otp": code_for_mine}, headers=auth)
    assert stolen.status_code == 400
    assert _user_by_phone(ctx, not_mine) is None             # B was not claimed
    assert _user_by_phone(ctx, payload["phone"]) is not None  # the account is unchanged

    # The code actually texted to B (i.e. someone who really holds B) still works.
    assert ctx.client.post(f"{API}/me/phone/confirm",
                           json={"otp": "222222"}, headers=auth).status_code == 200
    assert _user_by_phone(ctx, not_mine) is not None


def test_phone_change_confirmation_is_attempt_limited(ctx):
    payload, signed_up = _signup(ctx)
    auth = {"Authorization": f"Bearer {signed_up['token']}"}
    new_phone = unique_phone()
    ctx.client.post(f"{API}/me/phone/start-change", json={"new_phone": new_phone, "current_password": PASSWORD}, headers=auth)
    code = _last_code(ctx, new_phone)

    statuses = [ctx.client.post(f"{API}/me/phone/confirm", json={"otp": _wrong(code)},
                                headers=auth).status_code for _ in range(settings.otp_max_failures)]
    assert statuses == [400, 400, 400, 400, 429]
    assert ctx.client.post(f"{API}/me/phone/confirm", json={"otp": code}, headers=auth).status_code == 429
    assert _user_by_phone(ctx, new_phone) is None


def test_phone_change_cannot_be_used_to_spam_a_number(ctx):
    payload, signed_up = _signup(ctx)
    auth = {"Authorization": f"Bearer {signed_up['token']}"}
    target = unique_phone()
    statuses = [ctx.client.post(f"{API}/me/phone/start-change", json={"new_phone": target, "current_password": PASSWORD},
                                headers=auth).status_code for _ in range(4)]
    assert statuses[0] == 200 and set(statuses[1:]) == {429}
    assert [to for to, _ in ctx.sms].count(target) == 1


def test_phone_change_starts_are_capped_per_account(ctx):
    payload, signed_up = _signup(ctx)
    auth = {"Authorization": f"Bearer {signed_up['token']}"}
    statuses = [ctx.client.post(f"{API}/me/phone/start-change", json={"new_phone": unique_phone(), "current_password": PASSWORD},
                                headers=auth).status_code for _ in range(7)]
    assert statuses[:5] == [200] * 5 and statuses[5:] == [429, 429]


def test_phone_change_refuses_a_number_held_by_any_account_including_deactivated(ctx):
    payload, signed_up = _signup(ctx)
    auth = {"Authorization": f"Bearer {signed_up['token']}"}
    with ctx.SM() as db:
        taken_active = make_user(db).phone
        taken_dead = make_user(db, active=False).phone
    sent = len(ctx.sms)
    for phone in (taken_active, taken_dead):
        resp = ctx.client.post(f"{API}/me/phone/start-change", json={"new_phone": phone, "current_password": PASSWORD}, headers=auth)
        assert resp.status_code == 409
    assert len(ctx.sms) == sent                              # the owners are not texted


def test_email_change_is_confirmed_with_a_code_to_the_account_phone(ctx, monkeypatch):
    # The code goes to the account's own phone, which was texted seconds ago for the
    # sign-up — lift the per-phone resend cooldown rather than sleep through it.
    monkeypatch.setattr(settings, "otp_send_cooldown_s", 0)
    payload, signed_up = _signup(ctx)
    auth = {"Authorization": f"Bearer {signed_up['token']}"}
    new_email = unique_email("new")
    start = ctx.client.post(f"{API}/me/email/start-change", json={"new_email": new_email}, headers=auth)
    assert start.status_code == 200
    code = _last_code(ctx, payload["phone"])
    assert ctx.client.post(f"{API}/me/email/confirm",
                           json={"otp": _wrong(code)}, headers=auth).status_code == 400
    ok = ctx.client.post(f"{API}/me/email/confirm", json={"otp": code}, headers=auth)
    assert ok.status_code == 200 and ok.json()["email"] == new_email
