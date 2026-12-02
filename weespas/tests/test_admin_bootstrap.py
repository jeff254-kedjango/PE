"""Administrator privileges: startup grants none; the bootstrap script is the only
way to create the first admin, and only under its stated preconditions.

History: `main.py` used to promote whichever account held one hard-coded personal
email address to admin on every boot. Emails are unverified, so on any database
where that address was unclaimed the first person to register it became admin at
the next restart.
"""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

import PE.weespas.core.database as database
import PE.weespas.main as main_module
from PE.weespas.core.database import get_db
from PE.weespas.main import app
from PE.weespas.models.user import User, UserRole, UserRoleRow
from PE.weespas.scripts import bootstrap_admin as script
from PE.weespas.scripts.bootstrap_admin import BootstrapError, active_admin_count, bootstrap_admin
from tests.auth_helpers import device_token
from tests.auth_helpers import make_user, memory_sessionmaker, unique_email

API = "/api/v1"
_MAIN_SOURCE = Path(main_module.__file__).read_text()


@pytest.fixture
def SM():
    return memory_sessionmaker()


@pytest.fixture
def http(SM, auth_redis):
    def _override_db():
        db = SM()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_db, None)


def _bearer(user_id: str) -> dict:
    return {"Authorization": f"Bearer {device_token(user_id)}"}


def _admins(SM) -> int:
    with SM() as db:
        return active_admin_count(db)


# ── startup grants nothing ────────────────────────────────────────────────────

def test_startup_issues_no_write_to_users_or_roles():
    """Address-agnostic regression test for the old seed: whatever email a future
    change might hard-code, promoting it needs an UPDATE on `users` or an INSERT on
    `user_roles` during startup.

    Runs the REAL startup against the app's own configured engine and SessionLocal —
    exactly the objects `main.py` would use, however it imports them (the removed seed
    did `from core.database import SessionLocal`, which a monkeypatched module
    attribute would not have redirected) — with real users present, and records every
    statement."""
    database.create_tables()
    made: list[str] = []
    with database.SessionLocal() as db:
        for i in range(4):
            made.append(make_user(db, email=unique_email(f"member{i}")).id)
        made.append(make_user(db, verified=False).id)
        made.append(make_user(db, active=False).id)

    statements: list[str] = []

    @event.listens_for(database.engine, "before_cursor_execute")
    def _record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    try:
        with TestClient(app):          # the real startup + shutdown handlers
            pass
        with TestClient(app):          # …and a second boot, as on every restart
            pass
    finally:
        event.remove(database.engine, "before_cursor_execute", _record)

    try:
        writes = [s for s in statements
                  if re.match(r"\s*(UPDATE|INSERT|DELETE)\b", s, re.I)
                  and re.search(r"\b(users|user_roles)\b", s)]
        assert writes == []
        with database.SessionLocal() as db:
            rows = db.query(User).filter(User.id.in_(made)).all()
            assert len(rows) == len(made)
            assert {u.role for u in rows} == {UserRole.USER}
            assert db.query(UserRoleRow).filter(UserRoleRow.user_id.in_(made)).count() == 0
    finally:
        with database.SessionLocal() as db:
            db.query(User).filter(User.id.in_(made)).delete(synchronize_session=False)
            db.commit()


def test_startup_code_contains_no_identity_or_role_logic():
    assert not hasattr(main_module, "_seed_admin")
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", _MAIN_SOURCE), "an email literal is back in main.py"
    assert "UserRole" not in _MAIN_SOURCE and "SessionLocal" not in _MAIN_SOURCE
    assert "ADMIN" not in _MAIN_SOURCE


def test_registering_any_email_never_yields_admin(SM, http, sms_outbox):
    """End to end: sign up, restart the app, sign in — still an ordinary user."""
    payload = {"name": "Would-be Admin", "email": unique_email("owner"),
               "phone": "+254700" + "".join(str((i * 7) % 10) for i in range(6)),
               "password": "a-perfectly-fine-pw"}
    start = http.post(f"{API}/auth/register", json=payload)
    assert start.status_code == 202
    done = http.post(f"{API}/auth/register/verify", json={
        "registration_id": start.json()["registration_id"], "otp": sms_outbox[-1][1]})
    assert done.status_code == 201
    token = done.json()["token"]

    with TestClient(app):              # a restart
        pass
    me = http.get(f"{API}/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.json()["role"] == "user" and me.json()["roles"] == ["user"]
    assert http.get(f"{API}/admin/users",
                    headers={"Authorization": f"Bearer {token}"}).status_code == 403


# ── admin actions are refused without admin ───────────────────────────────────

ADMIN_CALLS = [
    ("get", "/admin/users", None),
    ("get", "/admin/deletion-requests", None),
    ("get", "/admin/role-applications", None),
    ("patch", "/admin/users/{uid}/roles", {"roles": ["admin"]}),
    ("patch", "/admin/users/{uid}/role", {"role": "admin"}),
    ("patch", "/admin/users/{uid}/status", {"active": False}),
    ("delete", "/admin/users/{uid}", None),
    ("post", "/admin/promote-agent/{uid}", None),
]


@pytest.mark.parametrize("method,path,body", ADMIN_CALLS)
def test_admin_endpoints_refuse_anonymous_and_non_admin_callers(SM, http, method, path, body):
    with SM() as db:
        victim = make_user(db)
        plain = make_user(db)
        staff = make_user(db, role=UserRole.STAFF, roles=["staff"])
        unverified_admin = make_user(db, verified=False, role=UserRole.ADMIN, roles=["admin"])
        dead_admin = make_user(db, active=False, role=UserRole.ADMIN, roles=["admin"])
        ids = SimpleNamespace(victim=victim.id, plain=plain.id, staff=staff.id,
                              unverified_admin=unverified_admin.id, dead_admin=dead_admin.id)
    url = f"{API}{path.format(uid=ids.victim)}"
    kwargs = {"json": body} if body is not None else {}
    call = getattr(http, method)

    assert call(url, **kwargs).status_code in (401, 403)                                   # no token
    assert call(url, headers={"Authorization": "Bearer not-a-jwt"}, **kwargs).status_code == 401
    assert call(url, headers=_bearer(ids.plain), **kwargs).status_code == 403              # ordinary user
    assert call(url, headers=_bearer(ids.staff), **kwargs).status_code == 403              # staff is not admin
    # An admin ROLE is not enough: the account must be active and phone-verified.
    assert call(url, headers=_bearer(ids.unverified_admin), **kwargs).status_code == 401
    assert call(url, headers=_bearer(ids.dead_admin), **kwargs).status_code == 401

    with SM() as db:
        row = db.query(User).filter(User.id == ids.victim).one()
        assert row.is_active is True and row.role == UserRole.USER and row.roles == ["user"]


def test_a_user_cannot_make_themselves_admin(SM, http):
    with SM() as db:
        uid = make_user(db).id
    for path, body in ((f"/admin/users/{uid}/roles", {"roles": ["admin"]}),
                       (f"/admin/users/{uid}/role", {"role": "admin"})):
        assert http.patch(f"{API}{path}", json=body, headers=_bearer(uid)).status_code == 403
    # mass-assignment through the profile endpoint is ignored, not honoured
    resp = http.patch(f"{API}/auth/me", json={"role": "admin", "roles": ["admin"], "name": "Me"},
                      headers=_bearer(uid))
    assert resp.status_code == 200 and resp.json()["role"] == "user"
    assert _admins(SM) == 0


# ── the bootstrap procedure ───────────────────────────────────────────────────

def test_bootstrap_grants_admin_to_a_verified_active_account(SM, http):
    with SM() as db:
        user = make_user(db, role=UserRole.AGENT)          # legacy row: role column only
        uid, email, phone = user.id, user.email, user.phone
    assert http.get(f"{API}/admin/users", headers=_bearer(uid)).status_code == 403

    with SM() as db:
        result = bootstrap_admin(db, email=email.upper(), phone_last4=phone[-4:], operator="pytest")
    assert result.already_admin is False
    assert sorted(result.roles) == ["admin", "agent"]        # added, nothing dropped

    with SM() as db:
        row = db.query(User).filter(User.id == uid).one()
        assert row.role == UserRole.ADMIN and sorted(row.roles) == ["admin", "agent"]
    assert _admins(SM) == 1
    listing = http.get(f"{API}/admin/users", headers=_bearer(uid))
    assert listing.status_code == 200                        # the grant is real


def test_bootstrap_is_idempotent(SM):
    with SM() as db:
        user = make_user(db)
        uid, last4 = user.id, user.phone[-4:]
        bootstrap_admin(db, user_id=uid, phone_last4=last4)
    with SM() as db:
        again = bootstrap_admin(db, user_id=uid, phone_last4=last4)
        assert again.already_admin is True
        assert db.query(UserRoleRow).filter(UserRoleRow.user_id == uid,
                                            UserRoleRow.role == "admin").count() == 1


@pytest.mark.parametrize("state,expected", [
    ({"verified": False}, "not verified"),
    ({"active": False}, "deactivated"),
])
def test_bootstrap_refuses_unverified_and_deactivated_accounts(SM, state, expected):
    with SM() as db:
        user = make_user(db, **state)
        uid, last4 = user.id, user.phone[-4:]
    with SM() as db:
        with pytest.raises(BootstrapError) as exc:
            bootstrap_admin(db, user_id=uid, phone_last4=last4)
        assert expected in str(exc.value)
    assert _admins(SM) == 0
    with SM() as db:
        assert db.query(User).filter(User.id == uid).one().role == UserRole.USER


def test_bootstrap_never_creates_an_account(SM):
    with SM() as db:
        before = db.query(User).count()
        with pytest.raises(BootstrapError):
            bootstrap_admin(db, email=unique_email("ghost"), phone_last4="1234")
        assert db.query(User).count() == before


def test_bootstrap_requires_exactly_one_target(SM):
    with SM() as db:
        uid = make_user(db).id
        with pytest.raises(BootstrapError):
            bootstrap_admin(db, phone_last4="1234")
        with pytest.raises(BootstrapError):
            bootstrap_admin(db, email="a@b.co", user_id=uid, phone_last4="1234")


def test_bootstrap_is_pinned_to_the_verified_phone_not_the_unverified_email(SM):
    """Emails are not verified. An attacker signs up with the intended owner's EMAIL and
    their own (verified) phone, hoping the operator runs `--email owner@…`. The operator
    supplies the real owner's phone digits, which the look-alike account cannot match."""
    owner_email = unique_email("owner")
    with SM() as db:
        lookalike = make_user(db, email=owner_email, phone="+254700001111", name="The Owner")
        uid = lookalike.id

    for wrong in ("9999", "", None, "111", "11111", "abcd"):
        with SM() as db:
            with pytest.raises(BootstrapError) as exc:
                bootstrap_admin(db, email=owner_email, phone_last4=wrong)
            assert "1111" not in str(exc.value)            # never reveals the real digits
    assert _admins(SM) == 0
    with SM() as db:
        assert db.query(User).filter(User.id == uid).one().role == UserRole.USER

    with SM() as db:                                        # the matching digits work
        assert bootstrap_admin(db, email=owner_email, phone_last4="1111").already_admin is False


def test_an_unusable_legacy_admin_does_not_block_the_first_real_admin(SM):
    """Seed scripts left admin rows that can never verify a phone. They cannot act, so
    they must not count as "an admin already exists" — or nobody could ever be one."""
    with SM() as db:
        make_user(db, verified=False, role=UserRole.ADMIN, roles=["admin"])
        make_user(db, active=False, role=UserRole.ADMIN, roles=["admin"])
        real = make_user(db)
        uid, last4 = real.id, real.phone[-4:]
        assert active_admin_count(db) == 0
    with SM() as db:
        assert "admin" in bootstrap_admin(db, user_id=uid, phone_last4=last4).roles
    assert _admins(SM) == 1


def test_bootstrap_refuses_once_an_admin_exists_unless_break_glass(SM):
    with SM() as db:
        make_user(db, role=UserRole.ADMIN, roles=["admin"])
        user = make_user(db)
        second, last4 = user.id, user.phone[-4:]
    with SM() as db:
        with pytest.raises(BootstrapError) as exc:
            bootstrap_admin(db, user_id=second, phone_last4=last4)
        assert "already exist" in str(exc.value)
    assert _admins(SM) == 1

    with SM() as db:
        result = bootstrap_admin(db, user_id=second, phone_last4=last4, allow_additional=True)
        assert "admin" in result.roles
    assert _admins(SM) == 2


def test_inactive_or_role_column_only_admins_are_counted_correctly(SM):
    with SM() as db:
        make_user(db, active=False, role=UserRole.ADMIN, roles=["admin"])   # deactivated: ignored
        make_user(db, verified=False, role=UserRole.ADMIN, roles=["admin"])  # unverified: ignored
        assert active_admin_count(db) == 0
        make_user(db, role=UserRole.ADMIN)                                   # column only
        make_user(db, role=UserRole.USER, roles=["user", "admin"])           # row only
        assert active_admin_count(db) == 2


# ── the command line ──────────────────────────────────────────────────────────

@pytest.fixture
def cli(SM, monkeypatch):
    monkeypatch.setattr(database, "SessionLocal", SM)
    return script.main


def test_cli_grants_with_yes_and_reports(SM, cli, capsys):
    with SM() as db:
        user = make_user(db)
        email, last4 = user.email, user.phone[-4:]
    assert cli(["--email", email, "--phone-last4", last4, "--yes"]) == 0
    assert "Granted" in capsys.readouterr().out
    assert _admins(SM) == 1
    assert cli(["--email", email, "--phone-last4", last4, "--yes"]) == 0
    assert "already an administrator" in capsys.readouterr().out


def test_cli_shows_the_account_and_requires_typed_confirmation(SM, cli, monkeypatch, capsys):
    with SM() as db:
        user = make_user(db)
        email, phone = user.email, user.phone
    args = ["--email", email, "--phone-last4", phone[-4:]]

    monkeypatch.setattr("builtins.input", lambda prompt="": "yes")
    assert cli(args) == 2
    out, err = capsys.readouterr()
    assert _admins(SM) == 0
    assert "Nothing was changed" in err
    assert email in out and "emails are NOT verified" in out
    assert phone not in out and phone[-3:] in out           # masked phone only

    monkeypatch.setattr("builtins.input", lambda prompt="": "CONFIRM")
    assert cli(args) == 0
    assert _admins(SM) == 1


def test_cli_refusals_exit_nonzero_and_change_nothing(SM, cli, capsys):
    with SM() as db:
        unverified = make_user(db, verified=False)
        verified = make_user(db)
        u_email, u_last4 = unverified.email, unverified.phone[-4:]
        v_email = verified.email
    assert cli(["--email", u_email, "--phone-last4", u_last4, "--yes"]) == 2
    assert cli(["--email", unique_email("nobody"), "--phone-last4", "1234", "--yes"]) == 2
    assert cli(["--email", v_email, "--phone-last4", "0000", "--yes"]) == 2    # wrong digits
    assert "Refused" in capsys.readouterr().err
    assert _admins(SM) == 0


def test_cli_needs_a_target_and_the_phone_digits(SM):
    with pytest.raises(SystemExit) as exc:
        script.main([])
    assert exc.value.code == 2
    with SM() as db:
        email = make_user(db).email
    with pytest.raises(SystemExit) as exc:
        script.main(["--email", email, "--yes"])                 # --phone-last4 is mandatory
    assert exc.value.code == 2


def test_script_exposes_no_http_route_and_no_credentials():
    from tests.route_inventory import all_paths
    routes = all_paths(app)
    assert len(routes) > 100                                   # the real route table, not an empty one
    assert not any("bootstrap" in p for p in routes)
    source = Path(script.__file__).read_text()
    assert "hash_password" not in source and "password=" not in source.replace(" ", "")
