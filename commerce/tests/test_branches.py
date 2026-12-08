"""M9 / WP-C9 — branches of one business (F-18, F-24). AC-C9-1: two branches of one business keep separate staff,
stock, hours and fulfilment; a transfer moves stock between them with two linked ledger rows and the person recorded.

Identities (binding): ``business_id`` is the business, ``shop_id`` a branch, ``wsp_id`` the building. A profile edit
never alters the building association; a building may hold shops of different businesses.
Runs on SQLite and on PostgreSQL (restricted runtime role, production row-level security and guards).
"""
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.commerce.main import app
from PE.commerce.models.operations import InventoryLedger, StockTransfer
from PE.commerce.models.seller import Shop
from PE.commerce.services import inventory

from .governance_support import API, auth, business, idem, shop
from .operations_support import (  # noqa: I001
    ops_client,
    PG_MODE, adjust, basket_put, build_world, checkout, create_item, detail_code, key, ledger, move, ok, stock_of,
)

WSP = "wsp:building:01HZX3KQ8RM5T7V9W2Y4A6B8CD"


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def world(client):
    w = build_world(client, "br")
    w["item_a"] = create_item(client, w["manager_a"], w["a"], "Unga 2kg", price_cents=20000, stock_qty=12)["id"]
    w["item_b"] = create_item(client, w["manager_b"], w["b"], "Unga 2kg", price_cents=21000, stock_qty=3)["id"]
    return w


def _transfer(client, who, w, quantity, *, source="a", headers=None, expect=None, **override):
    target = "b" if source == "a" else "a"
    body = {"from": {"listing_id": w[f"item_{source}"]},
            "to": {"shop_id": w[target], "listing_id": w[f"item_{target}"]}, "quantity": quantity,
            "note": "restock"}
    body.update(override)
    r = client.post(f"{API}/shops/{w[source]}/inventory/transfers", json=body,
                    headers={**auth(who), **(headers or key())})
    if expect is not None:
        assert r.status_code == expect, f"{r.status_code}: {r.text}"
    return r


def _hours(client, who, shop_id, weekly):
    return ok(client.put(f"{API}/shops/{shop_id}/hours", json={"weekly": weekly}, headers=auth(who)))


def test_ac_c9_1_two_branches_keep_separate_staff_stock_hours_and_fulfilment(client, world):
    w = world
    at = {"at": "2026-12-07T09:00:00Z"}                                    # Monday 12:00 in Nairobi
    untouched_b = ok(client.get(f"{API}/shops/{w['b']}/hours", params=at, headers=auth(w["customer"])))
    branch_b_before = ok(client.get(f"{API}/shops/{w['b']}/branch", headers=auth(w["manager_b"])))

    # --- STAFF: each branch has its own people. A's Manager and A's Staff are nobody in B, and vice versa -----
    for who, mine, other in ((w["manager_a"], w["a"], w["b"]), (w["manager_b"], w["b"], w["a"]),
                             (w["staff_a"], w["a"], w["b"])):
        assert ok(client.get(f"{API}/shops/{mine}/permissions/mine", headers=auth(who)))["shop_id"] == mine
        r = client.get(f"{API}/shops/{other}/branch", headers=auth(who))
        assert r.status_code == 404 and detail_code(r) == "not-found"
    members = ok(client.get(f"{API}/businesses/{w['business_id']}/members", headers=auth(w["owner"])))["members"]
    scopes = {m["user_uuid"]: m["shop_id"] for m in members if m["role"] != "owner"}
    assert scopes == {w["manager"]: None, w["manager_a"]: w["a"], w["manager_b"]: w["b"], w["staff_a"]: w["a"]}

    # --- HOURS: branch A sets a week and an exception; branch B's are untouched ------------------------------
    _hours(client, w["manager_a"], w["a"], [{"weekday": d, "opens": "08:00", "closes": "18:00"} for d in range(5)])
    ok(client.put(f"{API}/shops/{w['a']}/hours/exceptions/2026-12-25", json={"closed": True, "note": "Christmas"},
                  headers=auth(w["manager_a"])))
    a = ok(client.get(f"{API}/shops/{w['a']}/hours", params=at, headers=auth(w["customer"])))
    assert a["status"]["state"] == "open" and len(a["weekly"]) == 5 and len(a["exceptions"]) == 1
    assert ok(client.get(f"{API}/shops/{w['b']}/hours", params=at, headers=auth(w["customer"]))) == untouched_b
    assert untouched_b["status"]["state"] == "unknown" and untouched_b["weekly"] == []
    _hours(client, w["manager_b"], w["b"], [{"weekday": 5, "opens": "10:00", "closes": "14:00"}])
    assert len(ok(client.get(f"{API}/shops/{w['a']}/hours", params=at, headers=auth(w["customer"])))["weekly"]) == 5

    # --- FULFILMENT: branch A offers delivery with 30 minutes preparation; branch B keeps its defaults -------
    got = ok(client.patch(f"{API}/shops/{w['a']}/settings", headers=auth(w["manager_a"]),
                          json={"delivery_offered": True, "preparation_minutes": 30}))
    assert got["settings"]["delivery_offered"] is True and got["settings"]["preparation_minutes"] == 30
    b_now = ok(client.get(f"{API}/shops/{w['b']}/branch", headers=auth(w["manager_b"])))
    assert b_now["settings"] == branch_b_before["settings"] == {
        "collection_offered": True, "delivery_offered": False, "preparation_minutes": None,
        "timezone": "Africa/Nairobi", "updated_at": None}
    basket_put(client, w["customer"], w["b"], w["item_b"], 1)
    r = checkout(client, w["customer"], w["b"], method="delivery", expect=409)      # B does not deliver
    assert detail_code(r) == "fulfilment-method-not-offered"
    basket_put(client, w["customer"], w["a"], w["item_a"], 1)
    order_a = checkout(client, w["customer"], w["a"], method="delivery").json()     # A does

    # --- STOCK: each branch's stock and ledger are its own -----------------------------------------------
    assert stock_of(client, w["manager_a"], w["a"]) == {(w["item_a"], None): 11}
    assert stock_of(client, w["manager_b"], w["b"]) == {(w["item_b"], None): 3}
    adjust(client, w["manager_a"], w["a"], w["item_a"], delta=-1, reason="damaged")
    assert stock_of(client, w["manager_b"], w["b"]) == {(w["item_b"], None): 3}
    assert {e["shop_id"] for e in ledger(client, w["manager_a"], w["a"])} == {w["a"]}
    assert {e["shop_id"] for e in ledger(client, w["manager_b"], w["b"])} == {w["b"]}
    r = adjust(client, w["manager_a"], w["b"], w["item_b"], delta=5, reason="received", expect=404)
    assert detail_code(r) == "not-found"                                             # not its branch
    r = adjust(client, w["manager_a"], w["a"], w["item_b"], delta=5, reason="received", expect=404)
    assert detail_code(r) == "item-not-found"                                        # B's item through A's path

    # --- OPERATIONAL RECORDS: A's order is A's ------------------------------------------------------------
    assert ok(client.get(f"{API}/shops/{w['b']}/shop-orders", headers=auth(w["manager_b"])))["items"] == []
    r = client.get(f"{API}/shops/{w['a']}/shop-orders/{order_a['id']}", headers=auth(w["manager_b"]))
    assert r.status_code == 404
    move(client, w["manager_a"], w["a"], order_a["id"], "accepted")


def test_ac_c9_1_a_transfer_creates_two_linked_ledger_rows_with_the_responsible_person(client, world, db_session):
    w = world
    r = _transfer(client, w["manager"], w, 5, expect=201)                     # the business-wide Manager
    t = r.json()
    assert (t["from_shop_id"], t["to_shop_id"], t["quantity"]) == (w["a"], w["b"], 5)
    assert t["business_id"] == w["business_id"] and t["actor_user_uuid"] == w["manager"]
    assert t["actor_kind"] == "manager" and t["note"] == "restock"
    out, into = t["entries"]
    assert (out["reason"], out["shop_id"], out["listing_id"], out["delta"], out["balance_after"]) == (
        "transfer_out", w["a"], w["item_a"], -5, 7)
    assert (into["reason"], into["shop_id"], into["listing_id"], into["delta"], into["balance_after"]) == (
        "transfer_in", w["b"], w["item_b"], 5, 8)
    # LINKED: the same transfer id, the same responsible person, on both rows
    assert out["reference_type"] == into["reference_type"] == "transfer"
    assert out["reference_id"] == into["reference_id"] == t["id"]
    assert out["actor_user_uuid"] == into["actor_user_uuid"] == w["manager"]
    assert stock_of(client, w["manager"], w["a"]) == {(w["item_a"], None): 7}
    assert stock_of(client, w["manager"], w["b"]) == {(w["item_b"], None): 8}
    rows = db_session.query(InventoryLedger).filter(InventoryLedger.reference_id == t["id"]).all()
    assert sorted((r.shop_id, r.delta) for r in rows) == sorted([(w["a"], -5), (w["b"], 5)])
    assert db_session.query(StockTransfer).count() == 1
    db_session.rollback()
    # each branch reads the transfer; each sees only the ledger row of the shop it may read
    seen_a = ok(client.get(f"{API}/shops/{w['a']}/inventory/transfers", headers=auth(w["manager_a"])))["transfers"]
    assert [x["id"] for x in seen_a] == [t["id"]] and [e["shop_id"] for e in seen_a[0]["entries"]] == [w["a"]]
    seen_b = ok(client.get(f"{API}/shops/{w['b']}/inventory/transfers", headers=auth(w["manager_b"])))["transfers"]
    assert [x["id"] for x in seen_b] == [t["id"]] and [e["shop_id"] for e in seen_b[0]["entries"]] == [w["b"]]
    assert inventory.reconcile(db_session, w["a"]) == [] and inventory.reconcile(db_session, w["b"]) == []
    db_session.rollback()


def test_a_transfer_is_idempotent_atomic_and_never_goes_negative(client, world, db_session):
    w = world
    headers = idem("br-transfer-1")
    first = _transfer(client, w["owner"], w, 4, headers=headers, expect=201).json()
    again = _transfer(client, w["owner"], w, 4, headers=headers, expect=200).json()
    assert again["id"] == first["id"] and again["entries"] == first["entries"]
    assert stock_of(client, w["owner"], w["a"]) == {(w["item_a"], None): 8}           # moved once
    assert db_session.query(StockTransfer).count() == 1
    assert db_session.query(InventoryLedger).filter(InventoryLedger.reference_type == "transfer").count() == 2
    db_session.rollback()
    r = client.post(f"{API}/shops/{w['a']}/inventory/transfers", headers=auth(w["owner"]),
                    json={"from": {"listing_id": w["item_a"]},
                          "to": {"shop_id": w["b"], "listing_id": w["item_b"]}, "quantity": 1})
    assert r.status_code == 422 and detail_code(r) == "idempotency-key-required"
    # more than the source holds: refused as a whole — no transfer row, no ledger row, no balance moved
    r = _transfer(client, w["owner"], w, 9, expect=409)
    assert detail_code(r) == "insufficient-stock"
    assert stock_of(client, w["owner"], w["a"]) == {(w["item_a"], None): 8}
    assert stock_of(client, w["owner"], w["b"]) == {(w["item_b"], None): 7}
    assert db_session.query(StockTransfer).count() == 1
    db_session.rollback()
    assert _transfer(client, w["owner"], w, 0).status_code == 422
    r = _transfer(client, w["owner"], w, 1, to={"shop_id": w["a"], "listing_id": w["item_a"]}, expect=409)
    assert detail_code(r) == "transfer-same-shop"
    r = _transfer(client, w["owner"], w, 1, to={"shop_id": w["b"], "listing_id": w["item_a"]}, expect=404)
    assert detail_code(r) == "item-not-found"                                         # not an item of the destination


def test_a_transfer_is_refused_across_businesses_and_outside_the_callers_scope(client, world, db_session):
    w = world
    # the SAME person owns a second business: authority in both shops, and still refused
    other = business(client, w["owner"], "Second business of the same owner")["business_id"]
    foreign = shop(client, w["owner"], "Other business branch", other, lat=-1.30, lng=36.80)["id"]
    foreign_item = create_item(client, w["owner"], foreign, "Unga 2kg", price_cents=20000, stock_qty=1)["id"]
    r = _transfer(client, w["owner"], w, 1, to={"shop_id": foreign, "listing_id": foreign_item}, expect=409)
    assert detail_code(r) == "transfer-cross-business"
    # a Manager of branch A only has no authority in branch B: the uniform 404 (B may as well not exist)
    r = _transfer(client, w["manager_a"], w, 1, expect=404)
    assert detail_code(r) == "not-found"
    r = _transfer(client, w["manager_a"], w, 1, to={"shop_id": "no-such-shop", "listing_id": "x"}, expect=404)
    assert detail_code(r) == "not-found"
    # … and a stranger's shop is the same 404
    stranger = business(client, "br-stranger", "Stranger Ltd")["business_id"]
    strange_shop = shop(client, "br-stranger", "Stranger shop", stranger)["id"]
    strange_item = create_item(client, "br-stranger", strange_shop, "Unga", price_cents=1000, stock_qty=1)["id"]
    r = _transfer(client, w["owner"], w, 1, to={"shop_id": strange_shop, "listing_id": strange_item}, expect=404)
    assert detail_code(r) == "not-found"
    assert db_session.query(StockTransfer).count() == 0
    assert stock_of(client, w["owner"], w["a"]) == {(w["item_a"], None): 12}
    if PG_MODE:
        # the DATABASE refuses a transfer row that joins two businesses, whoever writes it
        with pytest.raises(DBAPIError, match="same business"):
            db_session.execute(text(
                "INSERT INTO stock_transfers (id, business_id, from_shop_id, to_shop_id, from_listing_id, "
                "to_listing_id, quantity, actor_user_uuid, actor_kind) VALUES ('t-x', :b, :a, :f, :ia, :if, 1, "
                "'someone', 'owner')"), {"b": w["business_id"], "a": w["a"], "f": foreign, "ia": w["item_a"],
                                         "if": foreign_item})
        db_session.rollback()


def test_a_profile_edit_never_alters_the_building_association(client, world, db_session):
    w = world
    row = db_session.get(Shop, w["a"])
    row.wsp_id, row.building_identity_status = WSP, "linked"                         # the twin linked the shop
    db_session.commit()
    before = {c: getattr(row, c) for c in ("wsp_id", "building_identity_status", "lat", "lng", "location_status",
                                           "location_revision", "business_id", "seller_id", "handle")}
    db_session.rollback()
    got = ok(client.patch(f"{API}/shops/{w['a']}/branch/profile", headers=auth(w["manager_a"]),
                          json={"name": "Branch A renamed", "description": "fresh every day", "contact": "0700 000000",
                                "category": "greengrocer", "avatar_url": "/uploads/logo.png"}))
    assert got["profile"]["name"] == "Branch A renamed" and got["profile"]["category"] == "greengrocer"
    assert got["location"]["wsp_id"] == WSP and got["location"]["building_identity_status"] == "linked"
    got = ok(client.patch(f"{API}/shops/{w['a']}/branch/location", headers=auth(w["manager_a"]),
                          json={"floor": "1", "unit": "B4", "entrance": "North gate", "wayfinding": "past the lift"}))
    assert got["location"]["floor"] == "1" and got["location"]["wsp_id"] == WSP
    db_session.expire_all()
    row = db_session.get(Shop, w["a"])
    assert {c: getattr(row, c) for c in before} == before                             # nothing of it moved
    db_session.rollback()
    # the public card shows the published profile; branch B's is untouched
    card = ok(client.get(f"{API}/shops/{w['a']}/profile", headers=auth(w["customer"])))
    assert card["name"] == "Branch A renamed" and card["description"] == "fresh every day"
    assert ok(client.get(f"{API}/shops/{w['b']}/profile", headers=auth(w["customer"])))["name"] == "Branch B br"
    # the point, the building and the business are not accepted by a profile or location-detail edit
    for path, body in (("branch/profile", {"name": "x", "wsp_id": "wsp:building:OTHER"}),
                       ("branch/profile", {"business_id": "another"}),
                       ("branch/location", {"floor": "2", "lat": -1.0, "lng": 36.0}),
                       ("branch/location", {"wsp_id": "wsp:building:OTHER"})):
        r = client.patch(f"{API}/shops/{w['a']}/{path}", json=body, headers=auth(w["manager_a"]))
        assert r.status_code == 422, (path, body, r.text)
    assert client.patch(f"{API}/shops/{w['a']}/branch/profile", json={}, headers=auth(w["manager_a"])).status_code == 422
    r = client.patch(f"{API}/shops/{w['a']}/branch/profile", json={"category": "spaceships"},
                     headers=auth(w["manager_a"]))
    assert r.status_code == 422
    r = client.patch(f"{API}/shops/{w['a']}/branch/profile", json={"avatar_url": "https://evil.example/x.png"},
                     headers=auth(w["manager_a"]))
    assert r.status_code == 422                                                        # the media policy
    # another business's shop in the SAME building is untouched and unrelated (a building is not a business)
    other = business(client, "br-neighbour", "Neighbour Ltd")["business_id"]
    neighbour = shop(client, "br-neighbour", "Neighbour shop", other, lat=-1.2920, lng=36.8219)["id"]
    nrow = db_session.get(Shop, neighbour)
    nrow.wsp_id, nrow.building_identity_status = WSP, "linked"
    db_session.commit()
    r = client.get(f"{API}/shops/{neighbour}/branch", headers=auth(w["owner"]))
    assert r.status_code == 404 and detail_code(r) == "not-found"                     # same building ≠ same business


def test_duplicate_location_details_within_the_business_are_refused(client, world, db_session):
    w = world
    for sid in (w["a"], w["b"]):
        row = db_session.get(Shop, sid)
        row.wsp_id, row.building_identity_status = WSP, "linked"
    db_session.commit()
    ok(client.patch(f"{API}/shops/{w['a']}/branch/location", json={"floor": "1", "unit": "B4"},
                    headers=auth(w["manager"])))
    r = client.patch(f"{API}/shops/{w['b']}/branch/location", json={"floor": "1", "unit": "b4"},
                     headers=auth(w["manager"]))
    assert r.status_code == 409 and detail_code(r) == "shop-location-duplicate"
    ok(client.patch(f"{API}/shops/{w['b']}/branch/location", json={"floor": "2", "unit": "B4"},
                    headers=auth(w["manager"])))
