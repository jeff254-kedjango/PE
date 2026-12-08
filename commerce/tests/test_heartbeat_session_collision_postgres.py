"""The storefront heartbeat when two visitors use the SAME ``session_id`` (engineering correction, 2026-12-07).

The defect (docs/commerce/wp-c8-acceptance-record.md §4 no. 2): ``shop_view_events`` was unique per
(shop_id, session_id), while row-level security shows a visitor only the row of its heartbeat session that is
anonymous or its own (core/rls.py ``shop_view_events``). A visitor whose heartbeat reused a session id that ANOTHER
signed-in person had used for the same shop — the ordinary case is a shared browser: the session id lives in
localStorage and survives a logout and the next person's login — could not see that row, its INSERT hit the unique
index, the retry found no row, and the route answered 500. The same happened to an anonymous heartbeat after a
logout.

The correction: one row per (shop, session id, viewer) — the anonymous viewer being one more viewer — enforced by
``ux_shop_view_events_shop_session_viewer``. Every visitor gets, reads and refreshes a row of its own; no policy
changed; nobody reads, changes or is attributed another person's row; and the second visitor's answer is exactly a
first visit's (nothing about the other person is observable).

Every test runs in BOTH passes of the Commerce suite (ci/test-backend.sh commerce): on SQLite, and — with
COMMERCE_TEST_DB=postgres — on PostgreSQL through the HTTP routes as the restricted runtime role (commerce_app) under
the production policies (tests/conftest.py: a request binds its principal, and the harness's seeding policy is off).
The assertions that are about PostgreSQL itself (what the runtime role can read and write under a visitor's database
context; requests racing on separate connections) run in the PostgreSQL pass; the SQLite pass then checks the same
outcome through the application alone (it has no row security, and one connection: its racing requests take turns).
"""
from __future__ import annotations

import threading
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from PE.commerce.core import database as cdb
from PE.commerce.core import tenancy
from PE.commerce.core.database import get_db
from PE.commerce.main import app
from PE.commerce.services import live_viewers as live_svc
from PE.commerce.services import reverse_geocode as geo

from .conftest import owner_engine_for
from .governance_support import API, auth

OWNER_1, OWNER_2 = "hb-owner-one", "hb-owner-two"
ANNE, BEN, CARL, DINA = "hb-anne", "hb-ben", "hb-carl", "hb-dina"
SHARED = "shared-browser-visit-01"                 # the session id two people end up using
_KILIMANI = (-1.2900, 36.7870)
_CBD = (-1.2860, 36.8220)
NEW_INDEX = "ux_shop_view_events_shop_session_viewer"
OLD_INDEX = "ux_shop_view_events_shop_session"
_SELECT_ROWS = text("SELECT id, shop_id, viewer_uuid, session_id, viewed_at, last_heartbeat_at, source, "
                    "viewing_listing_id, last_lat, last_lng FROM shop_view_events WHERE :s IS NULL OR shop_id = :s")


def _postgres(db_session) -> bool:
    return db_session.get_bind().dialect.name == "postgresql"


@pytest.fixture
def client(db_session, monkeypatch):
    app.dependency_overrides.clear()
    geo.ensure_seeded(db_session)
    # The identity bridge to Weespas is not the subject: every signed-in viewer is an unnamed one.
    monkeypatch.setattr(live_svc.weespas_client, "lookup_user_summaries", lambda uuids: {})

    def _override_db():
        yield db_session
    app.dependency_overrides[get_db] = _override_db
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def _open_shop(client, owner: str, name: str) -> str:
    r = client.post(f"{API}/shops", json={"name": name, "lat": -1.2920, "lng": 36.8219, "display_name": owner},
                    headers=auth(owner))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _beat(client, shop_id: str, session_id: str, who: str | None = None, **body):
    return client.post(f"{API}/shops/{shop_id}/heartbeat", json={"session_id": session_id, **body},
                       headers=auth(who) if who else {})


def _ok(response, *, new: bool) -> dict:
    assert response.status_code == 200, (response.status_code, response.text)
    body = response.json()
    assert set(body) == {"ok", "was_new_visit", "last_heartbeat_at"}
    assert body["ok"] is True and body["was_new_visit"] is new
    return body


def _rows(db_session, shop_id: str | None = None) -> dict:
    """Every stored view row (of one shop), read by the harness outside any request: {(viewer, session, shop): row}."""
    db_session.rollback()
    rows = db_session.execute(_SELECT_ROWS, {"s": shop_id}).all()
    db_session.rollback()
    out = {(r.viewer_uuid, r.session_id, r.shop_id): tuple(r) for r in rows}
    assert len(out) == len(rows), "two rows for one (shop, session, viewer)"
    return out


@contextmanager
def _database_as(db_session, principal: str | None, view_session: str | None):
    """PostgreSQL: a transaction of the RUNTIME role carrying exactly the database context the heartbeat route gives
    a visitor — its verified principal (or none) and its heartbeat session — and nothing of the test harness."""
    from PE.ops.db import assertions as A
    db_session.rollback()
    conn = db_session.get_bind().connect()
    tx = conn.begin()
    try:
        if principal:
            A.establish(conn, tenancy.ASSERTION_SOURCE(principal), A.AUD_COMMERCE)
        conn.execute(text("SELECT set_config('pe.view_session', :v, true)"), {"v": view_session or ""})
        role, elevated = conn.execute(text(
            "SELECT current_user, (SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user)")).one()
        assert role.endswith("commerce_app") and elevated is False
        assert (conn.execute(text("SELECT current_setting('pe.test_fixture', true)")).scalar() or "") == ""
        forced = conn.execute(text("SELECT relrowsecurity AND relforcerowsecurity FROM pg_class "
                                   "WHERE oid = 'shop_view_events'::regclass")).scalar()
        assert forced is True
        yield conn
    finally:
        tx.rollback()
        conn.close()


def _visible(conn) -> list[tuple]:
    return sorted(((r.viewer_uuid or "", r.session_id, r.shop_id) for r in
                   conn.execute(text("SELECT viewer_uuid, session_id, shop_id FROM shop_view_events"))))


def _owner_views(client, shop_id: str, owner: str) -> tuple[int, list[dict], list[dict]]:
    count = client.get(f"{API}/shops/{shop_id}/live-count", headers=auth(owner))
    live = client.get(f"{API}/shops/{shop_id}/live-viewers", headers=auth(owner))
    history = client.get(f"{API}/shops/{shop_id}/view-history", headers=auth(owner))
    assert (count.status_code, live.status_code, history.status_code) == (200, 200, 200), \
        (count.text, live.text, history.text)
    assert live.json()["count"] == len(live.json()["items"])
    return count.json()["live_count"], live.json()["items"], history.json()["items"]


# ----------------------------- the defect: two signed-in visitors, one shop, one session id -----------------------------

def test_two_signed_in_visitors_with_the_same_session_id_each_get_their_own_row(client, db_session):
    """THE regression test of the defect: on the code before the correction the second visitor's heartbeat is 500
    on PostgreSQL (and, on SQLite — no row security — silently refreshed the FIRST visitor's row)."""
    shop = _open_shop(client, OWNER_1, "Collision Shop")

    _ok(_beat(client, shop, SHARED, ANNE, last_lat=_KILIMANI[0], last_lng=_KILIMANI[1]), new=True)
    anne_before = _rows(db_session, shop)[(ANNE, SHARED, shop)]

    second = _beat(client, shop, SHARED, BEN, last_lat=_CBD[0], last_lng=_CBD[1], viewing_listing_id="listing-ben")
    assert second.status_code != 500, "the documented defect: the second visitor's heartbeat failed"
    _ok(second, new=True)                                  # a first visit of his own — not a refresh of hers

    rows = _rows(db_session, shop)
    assert set(rows) == {(ANNE, SHARED, shop), (BEN, SHARED, shop)}
    assert rows[(ANNE, SHARED, shop)] == anne_before       # her row: not read into his answer, not changed
    assert rows[(BEN, SHARED, shop)][0] != anne_before[0]

    # Each of them refreshes its OWN row from then on; the other's stays byte for byte what it was.
    ben_before = rows[(BEN, SHARED, shop)]
    _ok(_beat(client, shop, SHARED, ANNE, viewing_listing_id="listing-anne"), new=False)
    rows = _rows(db_session, shop)
    assert rows[(BEN, SHARED, shop)] == ben_before
    anne_now = rows[(ANNE, SHARED, shop)]
    assert anne_now[:5] == anne_before[:5] and anne_now[7] == "listing-anne"     # same row, same first-seen instant
    assert anne_now[5] >= anne_before[5] and anne_now[8:] == (None, None)        # latest wins: coordinates cleared
    _ok(_beat(client, shop, SHARED, BEN), new=False)
    rows = _rows(db_session, shop)
    assert rows[(ANNE, SHARED, shop)] == anne_now
    assert rows[(BEN, SHARED, shop)][:5] == ben_before[:5] and rows[(BEN, SHARED, shop)][7] is None
    assert len(rows) == 2

    # The shop's owner sees two viewers — each with its own attributes (the area label is each row's own).
    _beat(client, shop, SHARED, ANNE, last_lat=_KILIMANI[0], last_lng=_KILIMANI[1])
    _beat(client, shop, SHARED, BEN, last_lat=_CBD[0], last_lng=_CBD[1])
    count, live, history = _owner_views(client, shop, OWNER_1)
    assert count == 2
    assert sorted(v["viewer_uuid"] for v in live) == [ANNE, BEN]
    assert {v["session_id"] for v in live} == {SHARED}
    areas = {v["viewer_uuid"]: v["area_label"] for v in live}
    assert areas[ANNE] == "Kilimani" and areas[BEN] not in (None, "Kilimani")
    assert sorted(h["viewer_uuid"] for h in history) == [ANNE, BEN]

    if _postgres(db_session):
        # What PostgreSQL lets each visitor's own database context reach: its row, and only its row.
        for me, other in ((ANNE, BEN), (BEN, ANNE)):
            with _database_as(db_session, me, SHARED) as c:
                assert _visible(c) == [(me, SHARED, shop)]
                assert c.execute(text("UPDATE shop_view_events SET viewing_listing_id = 'probe'")).rowcount == 1
                assert c.execute(text("UPDATE shop_view_events SET viewing_listing_id = 'probe' "
                                      "WHERE viewer_uuid = :o"), {"o": other}).rowcount == 0
                assert c.execute(text("DELETE FROM shop_view_events")).rowcount == 0      # no visitor deletes
                with pytest.raises(DBAPIError) as refused:                                # nor writes as the other
                    with c.begin_nested():
                        c.execute(text("INSERT INTO shop_view_events (id, shop_id, viewer_uuid, session_id) "
                                       "VALUES ('forged-row', :s, :o, 'another-visit')"), {"s": shop, "o": other})
                assert refused.value.orig.pgcode == "42501"
                with pytest.raises(DBAPIError) as refused:
                    with c.begin_nested():
                        c.execute(text("INSERT INTO shop_view_events (id, shop_id, viewer_uuid, session_id) "
                                       "VALUES ('forged-row', :s, :o, :v)"), {"s": shop, "o": other, "v": SHARED})
                assert refused.value.orig.pgcode == "42501"                               # refused by the POLICY
        assert _rows(db_session, shop).keys() == rows.keys()                              # the probes rolled back


def test_the_second_visitor_cannot_tell_a_used_session_id_from_a_fresh_one(client, db_session):
    """Nothing about the first visitor is observable: the answer to a heartbeat on a session id somebody else uses
    is field for field the answer to a heartbeat on a session id nobody uses — first ping and refresh alike."""
    shop = _open_shop(client, OWNER_1, "Oracle Shop")
    _ok(_beat(client, shop, SHARED, ANNE), new=True)

    for who, fresh_id in ((BEN, "nobody-used-this-one"), (None, "nor-this-one")):    # a signed-in person; a signed-out browser
        used_first, fresh_first = _beat(client, shop, SHARED, who), _beat(client, shop, fresh_id, who)
        used_again, fresh_again = _beat(client, shop, SHARED, who), _beat(client, shop, fresh_id, who)
        for used, fresh, new in ((used_first, fresh_first, True), (used_again, fresh_again, False)):
            a, b = _ok(used, new=new), _ok(fresh, new=new)
            assert used.status_code == fresh.status_code and set(a) == set(b)
            assert {k: v for k, v in a.items() if k != "last_heartbeat_at"} == \
                {k: v for k, v in b.items() if k != "last_heartbeat_at"}
            assert dict(used.headers).keys() == dict(fresh.headers).keys()
    assert set(_rows(db_session, shop)) == {
        (ANNE, SHARED, shop), (BEN, SHARED, shop), (None, SHARED, shop),
        (BEN, "nobody-used-this-one", shop), (None, "nor-this-one", shop)}


def test_an_anonymous_heartbeat_after_a_logout_reuses_the_session_id_without_touching_the_account_row(client, db_session):
    """A shared browser, second half: Anne logs out (or her token expires — an unverifiable token is an anonymous
    heartbeat) and the page keeps pinging with the same session id. Before the correction: 500 on PostgreSQL."""
    shop = _open_shop(client, OWNER_1, "Logout Shop")
    _ok(_beat(client, shop, SHARED, ANNE, viewing_listing_id="listing-anne"), new=True)
    anne = _rows(db_session, shop)[(ANNE, SHARED, shop)]

    signed_out = _beat(client, shop, SHARED)
    assert signed_out.status_code != 500, "the documented defect, anonymous variant"
    _ok(signed_out, new=True)
    rows = _rows(db_session, shop)
    assert set(rows) == {(ANNE, SHARED, shop), (None, SHARED, shop)}
    assert rows[(ANNE, SHARED, shop)] == anne              # the signed-out browser neither reads nor refreshes it
    guest = rows[(None, SHARED, shop)]

    _ok(_beat(client, shop, SHARED), new=False)            # the guest row is the guest's from then on
    rows = _rows(db_session, shop)
    assert rows[(ANNE, SHARED, shop)] == anne and rows[(None, SHARED, shop)][:5] == guest[:5]

    # Anne signs in again: her OWN row is refreshed; the guest row gains no identity and is not refreshed by her.
    guest = rows[(None, SHARED, shop)]
    _ok(_beat(client, shop, SHARED, ANNE), new=False)
    rows = _rows(db_session, shop)
    assert set(rows) == {(ANNE, SHARED, shop), (None, SHARED, shop)}
    assert rows[(None, SHARED, shop)] == guest
    assert rows[(ANNE, SHARED, shop)][:5] == anne[:5] and rows[(ANNE, SHARED, shop)][7] is None

    count, live, _history = _owner_views(client, shop, OWNER_1)
    assert count == 2 and sorted(v["viewer_uuid"] or "" for v in live) == ["", ANNE]

    if _postgres(db_session):
        with _database_as(db_session, None, SHARED) as c:              # the signed-out browser's context
            assert _visible(c) == [("", SHARED, shop)]
            assert c.execute(text("UPDATE shop_view_events SET last_lat = 0")).rowcount == 1
        with _database_as(db_session, ANNE, SHARED) as c:              # Anne's: her row and the guest row of the session
            assert _visible(c) == [("", SHARED, shop), (ANNE, SHARED, shop)]
        with _database_as(db_session, BEN, SHARED) as c:               # anyone else's: the guest row only
            assert _visible(c) == [("", SHARED, shop)]


# ----------------------------- what must stay as it was -----------------------------

def test_an_anonymous_session_stays_anonymous_when_the_browser_signs_in(client, db_session):
    """The attribution rule: a visit that BEGAN anonymously never acquires an identity because the browser logged in
    — whoever logs in. No second row appears, and the live count stays one."""
    shop = _open_shop(client, OWNER_1, "Attribution Shop")
    _ok(_beat(client, shop, SHARED), new=True)
    first = _rows(db_session, shop)[(None, SHARED, shop)]

    for who in (ANNE, ANNE, BEN, None):
        _ok(_beat(client, shop, SHARED, who, viewing_listing_id=f"seen-by-{who}"), new=False)
        rows = _rows(db_session, shop)
        assert set(rows) == {(None, SHARED, shop)}, "the anonymous visit acquired an identity or a second row"
        assert rows[(None, SHARED, shop)][:5] == first[:5]              # same row, viewer still NULL, same first-seen
        assert rows[(None, SHARED, shop)][7] == f"seen-by-{who}"

    count, live, history = _owner_views(client, shop, OWNER_1)
    assert count == 1 and [v["viewer_uuid"] for v in live] == [None] and [h["viewer_uuid"] for h in history] == [None]


def test_repeat_heartbeats_of_one_signed_in_visitor_refresh_one_row(client, db_session):
    shop = _open_shop(client, OWNER_1, "Repeat Shop")
    first = _ok(_beat(client, shop, "anne-own-visit", ANNE, last_lat=_KILIMANI[0], last_lng=_KILIMANI[1]), new=True)
    created = _rows(db_session, shop)[(ANNE, "anne-own-visit", shop)]
    last = first
    for i in range(4):
        body = _ok(_beat(client, shop, "anne-own-visit", ANNE, viewing_listing_id=f"listing-{i}"), new=False)
        assert body["last_heartbeat_at"] >= last["last_heartbeat_at"]
        last = body
    rows = _rows(db_session, shop)
    assert set(rows) == {(ANNE, "anne-own-visit", shop)}
    row = rows[(ANNE, "anne-own-visit", shop)]
    assert row[:5] == created[:5] and row[5] >= created[5]
    assert row[7] == "listing-3" and row[8:] == (None, None)

    _ok(_beat(client, shop, "anne-second-tab", ANNE), new=True)          # another session id: another visit
    count, live, history = _owner_views(client, shop, OWNER_1)
    assert count == 2 and len(history) == 2 and {v["viewer_uuid"] for v in live} == {ANNE}


def test_the_same_session_id_in_two_shops_is_two_independent_visits(client, db_session):
    shop_1, shop_2 = _open_shop(client, OWNER_1, "First Shop"), _open_shop(client, OWNER_2, "Second Shop")
    for shop in (shop_1, shop_2):
        _ok(_beat(client, shop, SHARED, ANNE), new=True)
        _ok(_beat(client, shop, SHARED, BEN), new=True)
        _ok(_beat(client, shop, SHARED, ANNE), new=False)
    _ok(_beat(client, shop_2, SHARED), new=True)
    rows = _rows(db_session)
    assert set(rows) == {(ANNE, SHARED, shop_1), (BEN, SHARED, shop_1),
                         (ANNE, SHARED, shop_2), (BEN, SHARED, shop_2), (None, SHARED, shop_2)}
    before = dict(rows)
    _ok(_beat(client, shop_1, SHARED, BEN, viewing_listing_id="only-in-shop-one"), new=False)
    after = _rows(db_session)
    assert {k for k in after if after[k] != before[k]} == {(BEN, SHARED, shop_1)}

    assert _owner_views(client, shop_1, OWNER_1)[0] == 2
    assert _owner_views(client, shop_2, OWNER_2)[0] == 3


# ----------------------------- row security and tenant isolation are what they were -----------------------------

def test_each_principal_still_sees_only_what_the_policy_allows(client, db_session):
    shop_1, shop_2 = _open_shop(client, OWNER_1, "Tenant One"), _open_shop(client, OWNER_2, "Tenant Two")
    _ok(_beat(client, shop_1, SHARED, ANNE), new=True)
    _ok(_beat(client, shop_1, SHARED, BEN), new=True)
    _ok(_beat(client, shop_1, "guest-visit", None), new=True)
    _ok(_beat(client, shop_2, SHARED, ANNE), new=True)
    _ok(_beat(client, shop_2, SHARED, CARL), new=True)

    # The owner's view of its viewers: its own shop, every viewer; the other shop: 404, uniformly.
    count, live, history = _owner_views(client, shop_1, OWNER_1)
    assert count == 3 and sorted(v["viewer_uuid"] or "" for v in live) == ["", ANNE, BEN] and len(history) == 3
    count, live, history = _owner_views(client, shop_2, OWNER_2)
    assert count == 2 and sorted(v["viewer_uuid"] for v in live) == [ANNE, CARL] and len(history) == 2
    for stranger, shop in ((OWNER_2, shop_1), (OWNER_1, shop_2), (ANNE, shop_1), (BEN, shop_1)):
        for route in ("live-count", "live-viewers", "view-history"):
            r = client.get(f"{API}/shops/{shop}/{route}", headers=auth(stranger))
            assert r.status_code == 404, (stranger, route, r.status_code, r.text)
    for route in ("live-count", "live-viewers", "view-history"):
        assert client.get(f"{API}/shops/{shop_1}/{route}").status_code in (401, 403)

    if not _postgres(db_session):
        return
    everything = sorted([("", "guest-visit", shop_1), (ANNE, SHARED, shop_1), (BEN, SHARED, shop_1),
                         (ANNE, SHARED, shop_2), (CARL, SHARED, shop_2)])
    expected = {
        # (principal, heartbeat session) → the rows PostgreSQL shows the runtime role
        (None, None): [],                                                        # no context: nothing
        (None, SHARED): [],                                                      # a guest on the shared id: no guest row
        (None, "guest-visit"): [("", "guest-visit", shop_1)],
        (ANNE, None): [(ANNE, SHARED, shop_1), (ANNE, SHARED, shop_2)],          # a signed-in viewer: its own rows
        (ANNE, SHARED): [(ANNE, SHARED, shop_1), (ANNE, SHARED, shop_2)],
        (BEN, SHARED): [(BEN, SHARED, shop_1)],
        (CARL, SHARED): [(CARL, SHARED, shop_2)],
        (DINA, SHARED): [],                                                      # a person who never visited
        (DINA, "guest-visit"): [("", "guest-visit", shop_1)],
        (OWNER_1, None): [r for r in everything if r[2] == shop_1],              # the owner: its shop's viewers
        (OWNER_2, None): [r for r in everything if r[2] == shop_2],
        (OWNER_2, SHARED): [r for r in everything if r[2] == shop_2],
    }
    for (principal, session), rows in expected.items():
        with _database_as(db_session, principal, session) as c:
            assert _visible(c) == sorted(rows), (principal, session)
            # A visitor updates only what the visitor policy admits: never a row of another person, and an owner
            # (no heartbeat session) none at all.
            may_update = sorted(r for r in rows if session is not None and r[1] == session
                                and r[0] in ("", principal or ""))
            changed = c.execute(text("UPDATE shop_view_events SET viewing_listing_id = 'probe' "
                                     "RETURNING viewer_uuid, session_id, shop_id")).all()
            assert sorted((r[0] or "", r[1], r[2]) for r in changed) == may_update, (principal, session)
    assert sorted((k[0] or "", k[1], k[2]) for k in _rows(db_session)) == everything


# ----------------------------- racing first heartbeats -----------------------------

def _race(db_session, calls: list[tuple]) -> list[tuple[int, object]]:
    """Run ``calls`` — (shop, session id, who) — at once, one thread and one HTTP client each. PostgreSQL: every
    request on its OWN request session and connection, as production serves them (core/database.get_db), as the
    runtime role. SQLite (one connection): the requests take turns on the fixture session."""
    barrier = threading.Barrier(len(calls))
    results: list = [None] * len(calls)
    engine = None
    if _postgres(db_session):
        db_session.rollback()
        engine = create_engine(db_session.get_bind().url, pool_size=len(calls), max_overflow=0)

        def _override_db():
            db = tenancy.mark_request_session(Session(bind=engine, autoflush=False))
            try:
                yield db
            finally:
                db.close()
    else:
        turn = threading.Lock()

        def _override_db():
            with turn:
                yield db_session
    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = _override_db

    def _one(i: int, shop: str, session_id: str, who: str | None) -> None:
        http = TestClient(app, raise_server_exceptions=False)
        headers = auth(who) if who else {}
        barrier.wait(timeout=30)
        try:
            r = http.post(f"{API}/shops/{shop}/heartbeat", json={"session_id": session_id}, headers=headers)
            results[i] = (r.status_code, r.json().get("was_new_visit") if r.status_code == 200 else r.text)
        except Exception as exc:  # the assertion below reports it
            results[i] = (-1, repr(exc))

    threads = [threading.Thread(target=_one, args=(i, *call)) for i, call in enumerate(calls)]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=120)
        assert not any(t.is_alive() for t in threads), "a heartbeat request did not return"
    finally:
        app.dependency_overrides[get_db] = previous
        if engine is not None:
            engine.dispose()
    return results


@pytest.mark.parametrize("who", [ANNE, None], ids=["signed-in", "anonymous"])
def test_concurrent_first_heartbeats_of_one_visitor_make_exactly_one_row(client, db_session, who):
    shop = _open_shop(client, OWNER_1, "Race Shop")
    for attempt in range(3):
        session_id = f"race-one-visitor-{attempt}"
        results = _race(db_session, [(shop, session_id, who)] * 10)
        assert [r[0] for r in results] == [200] * 10, results           # no 500, no refusal
        assert sorted(r[1] for r in results) == [False] * 9 + [True], results   # one first visit; nine refreshes
        rows = _rows(db_session, shop)
        assert [k for k in rows if k[1] == session_id] == [(who, session_id, shop)]   # no duplicate, no lost row
    assert _owner_views(client, shop, OWNER_1)[0] == 3


def test_concurrent_first_heartbeats_of_several_visitors_on_one_session_id(client, db_session):
    shop_1, shop_2 = _open_shop(client, OWNER_1, "Race One"), _open_shop(client, OWNER_2, "Race Two")
    # Twelve requests at once: the application's admission limit (core/config.py admission_max_inflight = 12 — a
    # request beyond it is shed with a deliberate 503 "overloaded", which is not this test's subject).
    people = [ANNE, BEN, CARL]
    calls = [(shop, SHARED, who) for shop in (shop_1, shop_2) for who in people for _ in range(2)]
    results = _race(db_session, calls)
    assert [r[0] for r in results] == [200] * len(calls), results
    rows = _rows(db_session)
    assert set(rows) == {(who, SHARED, shop) for shop in (shop_1, shop_2) for who in people}   # one each, none lost
    # Each (shop, person) had exactly one first visit; nobody's ping was answered from another person's row.
    firsts: dict = {}
    for (shop, _sid, who), (_status, new) in zip(calls, results):
        firsts[(shop, who)] = firsts.get((shop, who), 0) + (1 if new else 0)
    assert firsts == {(shop, who): 1 for shop in (shop_1, shop_2) for who in people}
    assert _owner_views(client, shop_1, OWNER_1)[0] == 3 and _owner_views(client, shop_2, OWNER_2)[0] == 3

    # A second wave refreshes: no new row, every row still its person's.
    results = _race(db_session, calls)
    assert [r for r in results] == [(200, False)] * len(calls), results
    after = _rows(db_session)
    assert set(after) == set(rows) and all(after[k][:5] == rows[k][:5] for k in rows)


# ----------------------------- the schema: one unique key, and an existing database -----------------------------

def _unique_indexes(bind) -> dict:
    with bind.connect() as c:
        if bind.dialect.name == "postgresql":
            return dict(c.execute(text("SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public' "
                                       "AND tablename = 'shop_view_events' AND indexdef LIKE 'CREATE UNIQUE%' "
                                       "AND indexname NOT LIKE '%_pkey'")).all())
        names = [r[1] for r in c.execute(text("PRAGMA index_list('shop_view_events')")) if r[2] and r[3] == "c"]
        return {n: c.execute(text("SELECT sql FROM sqlite_master WHERE name = :n"), {"n": n}).scalar() for n in names}


def _upgrade(bind) -> None:
    """The schema step an existing database receives: the additive DDL as the owner (PostgreSQL: what
    scripts/db_migrate.py → create_tables runs), the SQLite upgrade of a development database."""
    if bind.dialect.name == "postgresql":
        cdb._apply_additive_columns(bind)
    else:
        cdb._upgrade_sqlite_shop_view_key(bind)


def test_the_unique_key_is_per_shop_session_and_viewer(client, db_session):
    indexes = _unique_indexes(db_session.get_bind())
    assert list(indexes) == [NEW_INDEX], indexes
    definition = " ".join(indexes[NEW_INDEX].split()).lower()
    assert "shop_id, session_id, coalesce(viewer_uuid, ''" in definition, definition

    # The database refuses a second row of one (shop, session, viewer) — a NULL viewer included.
    shop = _open_shop(client, OWNER_1, "Key Shop")
    _ok(_beat(client, shop, SHARED, ANNE), new=True)
    _ok(_beat(client, shop, SHARED), new=True)
    for n, viewer in enumerate((ANNE, None)):
        db_session.rollback()
        with pytest.raises(DBAPIError):
            db_session.execute(text("INSERT INTO shop_view_events (id, shop_id, viewer_uuid, session_id, viewed_at, "
                                    "last_heartbeat_at, source) VALUES (:i, :s, :v, :sid, CURRENT_TIMESTAMP, "
                                    "CURRENT_TIMESTAMP, 'storefront_page')"),
                               {"i": f"duplicate-{n}", "s": shop, "v": viewer, "sid": SHARED})
        db_session.rollback()
    assert len(_rows(db_session, shop)) == 2


def test_an_existing_database_keeps_its_rows_and_gets_the_new_key(request, client, db_session):
    """Forward-only, on a database that already holds view history under the OLD key: the rows are untouched, the
    old index is gone, the new one enforces, a second run changes nothing — and the collision then works."""
    shop = _open_shop(client, OWNER_1, "Existing Shop")
    _ok(_beat(client, shop, SHARED, ANNE, viewing_listing_id="listing-anne"), new=True)
    _ok(_beat(client, shop, "guest-visit", None, last_lat=_CBD[0], last_lng=_CBD[1]), new=True)
    _ok(_beat(client, shop, "ben-visit", BEN), new=True)
    history = _rows(db_session, shop)

    owner = owner_engine_for(request, db_session)
    with owner.begin() as c:                                # the database as the release before this one left it
        c.execute(text(f"DROP INDEX {NEW_INDEX}"))
        c.execute(text(f"CREATE UNIQUE INDEX {OLD_INDEX} ON shop_view_events (shop_id, session_id)"))
    assert list(_unique_indexes(owner)) == [OLD_INDEX]

    _upgrade(owner)
    first = _unique_indexes(owner)
    assert list(first) == [NEW_INDEX], first
    assert _rows(db_session, shop) == history               # every row, every value
    _upgrade(owner)                                         # every later boot / migration run: nothing changes
    assert _unique_indexes(owner) == first and _rows(db_session, shop) == history

    _ok(_beat(client, shop, SHARED, BEN), new=True)         # the collision on the upgraded database
    _ok(_beat(client, shop, SHARED, ANNE), new=False)
    rows = _rows(db_session, shop)
    assert set(rows) == set(history) | {(BEN, SHARED, shop)}
    assert all(rows[k] == history[k] for k in history if k != (ANNE, SHARED, shop))
    assert rows[(ANNE, SHARED, shop)][:5] == history[(ANNE, SHARED, shop)][:5]
