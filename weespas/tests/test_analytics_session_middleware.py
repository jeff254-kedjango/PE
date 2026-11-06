"""The analytics session middleware (middleware/session.py) writes at most once a minute per visitor.

It runs before every route. Writing `user_sessions.last_seen_at` on every request made every page
view a committed transaction (a WAL flush) before the route — and its authorization — even ran
(dev/bench/RESULTS.md). What must stay true: a new visitor gets a row and a cookie at once; the
anonymous → signed-in link is written on the first signed-in request, never throttled; presence
still advances, at minute granularity (as users.last_seen_at and the device list already do).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from PE.weespas.main import app
from PE.weespas.middleware import session as mw
from PE.weespas.models.analytics import UserSession
from PE.weespas.services.auth_service import create_access_token
from tests.auth_helpers import make_user, memory_sessionmaker


@pytest.fixture
def SM(monkeypatch):
    sm = memory_sessionmaker()
    monkeypatch.setattr(mw, "SessionLocal", sm)
    return sm


def _row(SM, token: str) -> UserSession:
    with SM() as db:
        return db.query(UserSession).filter(UserSession.session_token == token).one()


def _aware(dt):
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def test_a_new_visitor_gets_a_row_and_a_cookie(SM):
    client = TestClient(app)
    r = client.get("/")
    token = r.cookies.get(mw.COOKIE_NAME)
    assert token and _row(SM, token).last_seen_at is not None


def test_a_returning_visitor_within_the_minute_is_not_written(SM):
    client = TestClient(app)
    token = client.get("/").cookies.get(mw.COOKIE_NAME)
    first = _row(SM, token).last_seen_at
    for _ in range(3):
        client.get("/", cookies={mw.COOKIE_NAME: token})
    assert _row(SM, token).last_seen_at == first          # no write inside the window


def test_presence_advances_once_the_minute_has_passed(SM):
    client = TestClient(app)
    token = client.get("/").cookies.get(mw.COOKIE_NAME)
    old = datetime.now(timezone.utc) - timedelta(seconds=120)
    with SM() as db:
        db.query(UserSession).filter(UserSession.session_token == token).update({"last_seen_at": old})
        db.commit()
    client.get("/", cookies={mw.COOKIE_NAME: token})
    assert _aware(_row(SM, token).last_seen_at) > old + timedelta(seconds=60)


def test_signing_in_links_the_visitor_at_once_even_inside_the_minute(SM):
    client = TestClient(app)
    token = client.get("/").cookies.get(mw.COOKIE_NAME)    # anonymous, just written
    with SM() as db:
        uid = make_user(db).id
        db.commit()
    client.get("/", cookies={mw.COOKIE_NAME: token},
               headers={"Authorization": f"Bearer {create_access_token(uid, 'user', 0)}"})
    assert _row(SM, token).user_id == uid


def test_the_row_id_is_reported_without_a_second_read(SM, monkeypatch):
    """The id is taken before commit (commit expires the object; reading it after re-SELECTs)."""
    client = TestClient(app)
    token = client.get("/").cookies.get(mw.COOKIE_NAME)
    with SM() as db:
        expected = db.query(UserSession.id).filter(UserSession.session_token == token).scalar()
    sid, is_new = mw._upsert_session(token, "127.0.0.1", "pytest", None)
    assert (sid, is_new) == (expected, False)
    sid2, is_new2 = mw._upsert_session("brand-new-visitor-token", "127.0.0.1", "pytest", None)
    assert is_new2 and sid2 == _row(SM, "brand-new-visitor-token").id
