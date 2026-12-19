"""Platform memos — routers/memos.py, models/memo.py (SQLite path; the PostgreSQL path is
tests/postgres/test_memos_postgres.py).

Load-bearing properties:
  1. AUTHORITY: only platform staff / admin create, list-all and withdraw (403 for a plain user or an agent);
     the read and the dismiss need a signed-in user (401 without one).
  2. VALIDATION (server-side): lengths, enum values, link_url (relative "/…" or https only), ends_at > starts_at.
  3. ACTIVE = started, not ended, not withdrawn, not dismissed by the CALLER; placement filter; newest first; max 5.
  4. Dismissal is per user and idempotent.
"""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from PE.weespas.main import app
from PE.weespas.core.database import Base, get_db
from PE.weespas.models.memo import Memo, MemoDismissal
from PE.weespas.models.user import User, UserRole
from PE.weespas.services.auth_service import get_current_user

API = "/api/v1"


@pytest.fixture
def env():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()

    def _override_db():
        yield db

    app.dependency_overrides[get_db] = _override_db
    yield db, TestClient(app)
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(get_current_user, None)
    db.close()
    engine.dispose()


def _user(db, name="u", role=UserRole.USER):
    u = User(id=str(uuid.uuid4()), name=name, email=f"{name}-{uuid.uuid4().hex[:6]}@t.co",
             phone=f"+2547{uuid.uuid4().int % 100000000:08d}", hashed_password="x", role=role)
    db.add(u)
    db.commit()
    return u


def _as(user):
    app.dependency_overrides[get_current_user] = lambda: user


def _iso(dt: datetime) -> str:
    return dt.isoformat()


NOW = lambda: datetime.now(timezone.utc)  # noqa: E731


def _create(client, **kw):
    body = {"title": "Maintenance tonight", "body": "Payments pause 01:00–02:00.", **kw}
    return client.post(f"{API}/admin/memos", json=body)


# ---- authority ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("role", [UserRole.USER, UserRole.AGENT])
def test_non_staff_cannot_create_list_or_withdraw(env, role):
    db, client = env
    staff = _user(db, "staff", UserRole.STAFF)
    _as(staff)
    memo_id = _create(client).json()["id"]
    _as(_user(db, "plain", role))
    assert _create(client).status_code == 403
    assert client.get(f"{API}/admin/memos").status_code == 403
    assert client.post(f"{API}/admin/memos/{memo_id}/withdraw").status_code == 403
    assert db.query(Memo).count() == 1 and db.query(Memo).one().withdrawn_at is None


@pytest.mark.parametrize("role", [UserRole.STAFF, UserRole.ADMIN])
def test_staff_and_admin_create_list_and_withdraw(env, role):
    db, client = env
    author = _user(db, "author", role)
    _as(author)
    r = _create(client, severity="critical", placement="workspace", link_url="/shops/ops", link_label="Open")
    assert r.status_code == 201, r.text
    m = r.json()
    assert m["severity"] == "critical" and m["placement"] == "workspace" and m["status"] == "active"
    assert m["created_by"] == author.id and m["withdrawn_at"] is None and m["link_url"] == "/shops/ops"
    w = client.post(f"{API}/admin/memos/{m['id']}/withdraw")
    assert w.status_code == 200 and w.json()["status"] == "withdrawn"
    first = w.json()["withdrawn_at"]
    again = client.post(f"{API}/admin/memos/{m['id']}/withdraw")            # idempotent
    assert again.status_code == 200 and again.json()["withdrawn_at"] == first
    listed = client.get(f"{API}/admin/memos").json()
    assert [x["id"] for x in listed] == [m["id"]] and listed[0]["status"] == "withdrawn"
    assert client.post(f"{API}/admin/memos/nope/withdraw").status_code == 404


def test_signed_out_is_refused(env):
    _db, client = env
    assert client.get(f"{API}/memos").status_code == 401
    assert client.post(f"{API}/memos/x/dismiss").status_code == 401
    assert client.post(f"{API}/admin/memos", json={"title": "t", "body": "b"}).status_code == 401


# ---- validation --------------------------------------------------------------------------------------

@pytest.mark.parametrize("override", [
    {"title": ""},
    {"title": "   "},
    {"title": "x" * 121},
    {"body": ""},
    {"body": "x" * 1001},
    {"severity": "urgent"},
    {"placement": "home"},
    {"link_url": "http://example.com/x"},
    {"link_url": "javascript:alert(1)"},
    {"link_url": "//evil.example/x"},
    {"link_url": "relative/path"},
    {"link_url": "https://"},
    {"link_url": "https://user:pw@example.com/"},
    {"link_url": "/path with space"},
    {"link_url": "/" + "x" * 500},
    {"link_label": "Open"},                                   # a label without a link
    {"link_url": "/x", "link_label": "x" * 61},
    {"starts_at": "2027-01-02T00:00:00Z", "ends_at": "2027-01-01T00:00:00Z"},
    {"starts_at": "2027-01-01T00:00:00Z", "ends_at": "2027-01-01T00:00:00Z"},
    {"surprise": 1},
])
def test_validation_errors(env, override):
    db, client = env
    _as(_user(db, "staff", UserRole.STAFF))
    r = _create(client, **override)
    assert r.status_code == 422, (override, r.text)
    assert db.query(Memo).count() == 0


@pytest.mark.parametrize("url", ["/shops/abc/operations?tab=pos", "https://weespas.example/help#memo"])
def test_accepted_links(env, url):
    db, client = env
    _as(_user(db, "staff", UserRole.STAFF))
    r = _create(client, link_url=url, link_label="More", title="x" * 120, body="y" * 1000)
    assert r.status_code == 201, r.text
    assert r.json()["link_url"] == url


def test_defaults_and_naive_times_are_utc(env):
    db, client = env
    _as(_user(db, "staff", UserRole.STAFF))
    r = _create(client, starts_at="2030-01-01T10:00:00", ends_at="2030-01-01T13:00:00+02:00")
    assert r.status_code == 201, r.text
    m = r.json()
    assert m["severity"] == "info" and m["placement"] == "everywhere" and m["status"] == "scheduled"
    assert datetime.fromisoformat(m["starts_at"]) == datetime(2030, 1, 1, 10, tzinfo=timezone.utc)
    assert datetime.fromisoformat(m["ends_at"]) == datetime(2030, 1, 1, 11, tzinfo=timezone.utc)


# ---- active window, placement, dismissal ------------------------------------------------------------

def test_active_window_placement_and_withdrawn(env):
    db, client = env
    staff = _user(db, "staff", UserRole.STAFF)
    _as(staff)
    now = NOW()
    ids = {}
    ids["live"] = _create(client, title="live").json()["id"]
    ids["live_ws"] = _create(client, title="live-ws", placement="workspace").json()["id"]
    ids["future"] = _create(client, title="future", starts_at=_iso(now + timedelta(hours=1))).json()["id"]
    ids["ended"] = _create(client, title="ended", starts_at=_iso(now - timedelta(hours=2)),
                           ends_at=_iso(now - timedelta(hours=1))).json()["id"]
    ids["window"] = _create(client, title="window", starts_at=_iso(now - timedelta(hours=1)),
                            ends_at=_iso(now + timedelta(hours=1))).json()["id"]
    ids["withdrawn"] = _create(client, title="withdrawn").json()["id"]
    assert client.post(f"{API}/admin/memos/{ids['withdrawn']}/withdraw").status_code == 200

    _as(_user(db, "reader"))
    everywhere = client.get(f"{API}/memos", params={"placement": "everywhere"})
    assert everywhere.status_code == 200
    got = {m["title"] for m in everywhere.json()}
    assert got == {"live", "window"}
    assert set(everywhere.json()[0]) == {"id", "title", "body", "severity", "placement", "link_url", "link_label",
                                         "starts_at", "ends_at"}
    workspace = client.get(f"{API}/memos", params={"placement": "workspace"}).json()
    assert [m["title"] for m in workspace] == ["live-ws"]
    assert client.get(f"{API}/memos").json() == everywhere.json()        # default placement: everywhere
    assert client.get(f"{API}/memos", params={"placement": "home"}).status_code == 422
    # all memos visible to staff, newest created first
    _as(staff)
    assert len(client.get(f"{API}/admin/memos").json()) == 6


def test_newest_first_and_at_most_five(env):
    db, client = env
    _as(_user(db, "staff", UserRole.STAFF))
    now = NOW()
    for i in range(7):
        assert _create(client, title=f"m{i}", starts_at=_iso(now - timedelta(minutes=10 - i))).status_code == 201
    _as(_user(db, "reader"))
    got = [m["title"] for m in client.get(f"{API}/memos").json()]
    assert got == ["m6", "m5", "m4", "m3", "m2"]


def test_dismissal_hides_only_for_that_user_and_is_idempotent(env):
    db, client = env
    _as(_user(db, "staff", UserRole.STAFF))
    a_id = _create(client, title="A").json()["id"]
    _create(client, title="B")
    alice, bob = _user(db, "alice"), _user(db, "bob")

    _as(alice)
    assert client.post(f"{API}/memos/{a_id}/dismiss").status_code == 204
    assert client.post(f"{API}/memos/{a_id}/dismiss").status_code == 204          # idempotent
    assert [m["title"] for m in client.get(f"{API}/memos").json()] == ["B"]
    assert db.query(MemoDismissal).filter_by(memo_id=a_id).count() == 1
    assert client.post(f"{API}/memos/does-not-exist/dismiss").status_code == 404

    _as(bob)
    assert {m["title"] for m in client.get(f"{API}/memos").json()} == {"A", "B"}


def test_erasing_a_user_removes_their_dismissals_and_keeps_staff_memos(env):
    """The ORM erasure path (routers/admin.py: db.delete(user)) on SQLite with foreign keys enforced."""
    db, client = env
    db.execute(__import__("sqlalchemy").text("PRAGMA foreign_keys=ON"))
    staff = _user(db, "staff", UserRole.STAFF)
    _as(staff)
    memo_id = _create(client).json()["id"]
    reader = _user(db, "reader")
    _as(reader)
    assert client.post(f"{API}/memos/{memo_id}/dismiss").status_code == 204
    db.delete(reader)
    db.commit()
    assert db.query(MemoDismissal).count() == 0
    db.delete(staff)
    db.commit()
    db.expire_all()
    assert db.query(Memo).one().created_by is None
