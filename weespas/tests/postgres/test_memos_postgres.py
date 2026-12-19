"""Platform memos on PostgreSQL under the REAL role model (revision f4a5b6c7d8e9; routers/memos.py, models/memo.py).

Each database is provisioned and installed by the project's migration process (owner / migrator / API / worker /
authority / backup — tests/postgres/test_privilege_separation.py), and the application statements run AS the API
credential, never as the owner:

  * a fresh install carries both tables, is at the head, starts (production schema verification), and the
    role-model audit is clean;
  * an upgrade from the previous revision (e3f4a5b6c7d8) with existing users creates exactly what a fresh install
    has (columns, constraints, indexes, owner) — and the revision is idempotent over a schema whose tables a
    development create_all already made;
  * the API on the runtime role: create, active window, placement, per-user dismissal (idempotent), withdraw;
  * account erasure: the memo foreign keys never refuse it — dismissals CASCADE, created_by is SET NULL (catalog),
    and a memo's dismissals go with it. Deleting a users row itself is refused on PostgreSQL by the payment_ledger
    STATEMENT guard for EVERY account (the pinned, pre-existing KNOWN GAP of
    test_property_document_events_guard.py); asserted here so the refusal is never a memo table's.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from PE.ops.db import privileges as P

from .test_privilege_separation import _boot, _drop, _env, _migrate, _run, fresh_separated  # noqa: F401

HEAD, PREVIOUS = "f4a5b6c7d8e9", "e3f4a5b6c7d8"
TABLES = ("memos", "memo_dismissals")


def _users(sep, *roles: str) -> list[str]:
    """Users written as the API credential (the way sign-up writes them)."""
    from PE.weespas.models.user import User, UserRole
    eng = create_engine(sep.url(sep.app))
    ids = []
    with sessionmaker(bind=eng)() as db:
        for role in roles:
            uid = f"memo-{role}-{uuid.uuid4().hex[:8]}"
            db.add(User(id=uid, name=uid, email=f"{uid}@memo.test", phone="+254188" + f"{uuid.uuid4().int % 10**6:06d}",
                        hashed_password="x", role=UserRole(role)))
            ids.append(uid)
        db.commit()
    eng.dispose()
    return ids


def _shape(sep):
    with create_engine(sep.admin_url).connect() as c:
        cols = c.execute(text("""SELECT table_name, column_name, data_type, is_nullable, column_default,
                                        character_maximum_length
                                   FROM information_schema.columns WHERE table_name = ANY(:t) ORDER BY 1, 2"""),
                         {"t": list(TABLES)}).all()
        cons = c.execute(text("""SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) FROM pg_constraint
                                  WHERE conrelid::regclass::text = ANY(:t) ORDER BY 1, 2"""), {"t": list(TABLES)}).all()
        idx = c.execute(text("""SELECT tablename, indexname, indexdef FROM pg_indexes WHERE tablename = ANY(:t)
                                 ORDER BY 1, 2"""), {"t": list(TABLES)}).all()
        owners = c.execute(text("""SELECT relname, pg_get_userbyid(relowner) FROM pg_class WHERE relname = ANY(:t)
                                    AND relkind = 'r' ORDER BY 1"""), {"t": list(TABLES)}).all()
    # owner: the role model's owner role (its name carries the database's own prefix)
    owners = [(t, o.endswith("_weespas_owner")) for t, o in owners]
    return [tuple(r) for r in cols], [tuple(r) for r in cons], [tuple(r) for r in idx], owners


def test_a_fresh_install_has_the_memo_tables_starts_and_complies_with_the_role_model(fresh_separated):
    sep = fresh_separated()
    with create_engine(sep.admin_url).connect() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD
        assert P.audit(c, sep.model) == []
    cols, cons, idx, owners = _shape(sep)
    assert {t for t, *_ in cols} == set(TABLES)
    assert owners == [("memo_dismissals", True), ("memos", True)]
    with create_engine(sep.admin_url).connect() as c:
        assert {r[0] for r in c.execute(text("SELECT DISTINCT tableowner FROM pg_tables WHERE tablename = ANY(:t)"),
                                       {"t": list(TABLES)})} == {sep.model.owner}
    names = {n for _t, n, _d in cons}
    assert {"ck_memos_severity", "ck_memos_placement", "ck_memos_window"} <= names
    fks = {d for _t, _n, d in cons if d.startswith("FOREIGN KEY")}
    assert "FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE SET NULL" in fks
    assert "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE" in fks
    assert "FOREIGN KEY (memo_id) REFERENCES memos(id) ON DELETE CASCADE" in fks
    r = _boot(sep)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]


def test_an_upgraded_database_equals_a_fresh_one_and_the_revision_is_idempotent(fresh_separated):
    fresh, upgraded = fresh_separated(), fresh_separated()
    existing = _users(upgraded, "user", "staff")
    with create_engine(upgraded.admin_url).begin() as c:
        c.execute(text("DROP TABLE memo_dismissals"))
        c.execute(text("DROP TABLE memos"))
        c.execute(text(f"UPDATE alembic_version SET version_num = '{PREVIOUS}'"))
    assert _boot(upgraded).returncode == 3                          # this release refuses the previous schema
    r = _migrate(upgraded, "upgrade")
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-3000:]
    assert _shape(upgraded) == _shape(fresh)
    with create_engine(upgraded.admin_url).connect() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD
        assert c.execute(text("SELECT count(*) FROM users WHERE id = ANY(:i)"), {"i": existing}).scalar() == 2
        assert P.audit(c, upgraded.model) == []
    assert _boot(upgraded).returncode == 0
    # the runtime role's privileges on the new tables came with the upgrade
    eng = create_engine(upgraded.url(upgraded.app))
    with eng.begin() as c:
        c.execute(text("INSERT INTO memos (id, title, body, severity, placement, starts_at, created_by) "
                       "VALUES ('m-up', 't', 'b', 'info', 'everywhere', now(), :u)"), {"u": existing[1]})
        c.execute(text("INSERT INTO memo_dismissals (memo_id, user_id) VALUES ('m-up', :u)"), {"u": existing[0]})
    eng.dispose()
    # a schema whose memo tables already exist (a development create_all) at the previous revision: the upgrade
    # completes and changes nothing
    with create_engine(upgraded.admin_url).begin() as c:
        c.execute(text(f"UPDATE alembic_version SET version_num = '{PREVIOUS}'"))
    r = _migrate(upgraded, "upgrade")
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-3000:]
    assert _shape(upgraded) == _shape(fresh)
    with create_engine(upgraded.admin_url).connect() as c:
        assert c.execute(text("SELECT count(*) FROM memo_dismissals")).scalar() == 1


def test_the_api_on_the_runtime_role_and_account_erasure(fresh_separated):
    from PE.weespas.core.database import get_db
    from PE.weespas.main import app
    from PE.weespas.models.user import User
    from PE.weespas.services.auth_service import get_current_user

    sep = fresh_separated()
    staff_id, alice_id, bob_id = _users(sep, "staff", "user", "user")
    eng = create_engine(sep.url(sep.app))
    Session = sessionmaker(bind=eng)
    db = Session()
    users = {u.id: u for u in db.query(User).filter(User.id.in_([staff_id, alice_id, bob_id]))}

    def _db():
        yield db

    app.dependency_overrides[get_db] = _db
    try:
        client = TestClient(app)

        def as_(uid):
            app.dependency_overrides[get_current_user] = lambda: users[uid]

        now = datetime.now(timezone.utc)
        as_(alice_id)
        assert client.post("/api/v1/admin/memos", json={"title": "t", "body": "b"}).status_code == 403
        as_(staff_id)
        made = {}
        for title, extra in (("live", {}), ("ws", {"placement": "workspace", "severity": "critical"}),
                             ("future", {"starts_at": (now + timedelta(hours=1)).isoformat()}),
                             ("ended", {"starts_at": (now - timedelta(hours=2)).isoformat(),
                                        "ends_at": (now - timedelta(hours=1)).isoformat()}),
                             ("gone", {})):
            r = client.post("/api/v1/admin/memos", json={"title": title, "body": "b", **extra})
            assert r.status_code == 201, r.text
            made[title] = r.json()["id"]
        assert client.post("/api/v1/admin/memos", json={"title": "t", "body": "b", "link_url": "http://x"}).status_code == 422
        assert client.post(f"/api/v1/admin/memos/{made['gone']}/withdraw").status_code == 200

        as_(alice_id)
        assert [m["title"] for m in client.get("/api/v1/memos?placement=everywhere").json()] == ["live"]
        assert [m["title"] for m in client.get("/api/v1/memos?placement=workspace").json()] == ["ws"]
        for _ in range(2):
            assert client.post(f"/api/v1/memos/{made['live']}/dismiss").status_code == 204
        assert client.get("/api/v1/memos?placement=everywhere").json() == []
        as_(bob_id)
        assert [m["title"] for m in client.get("/api/v1/memos?placement=everywhere").json()] == ["live"]
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)
        db.close()

    # account erasure, as the API credential (routers/admin.py deletes the users row): what refuses is the
    # payment_ledger guard (KNOWN GAP, pinned elsewhere) — never a memo foreign key
    from sqlalchemy.exc import DBAPIError
    with pytest.raises(DBAPIError) as exc:
        with eng.begin() as c:
            assert c.execute(text("SELECT count(*) FROM memo_dismissals WHERE user_id = :u"),
                             {"u": alice_id}).scalar() == 1
            c.execute(text("DELETE FROM users WHERE id = :u"), {"u": alice_id})
    assert "payment_ledger is append-only" in str(exc.value.orig)
    assert "memo_dismissals" not in str(exc.value.orig) and '"memos"' not in str(exc.value.orig)
    # a memo's dismissals go with it (ON DELETE CASCADE), as the API credential
    with eng.begin() as c:
        c.execute(text("DELETE FROM memos WHERE id = :m"), {"m": made["live"]})
    with eng.connect() as c:
        assert c.execute(text("SELECT count(*) FROM memo_dismissals")).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM memos")).scalar() == 4
    eng.dispose()
