"""M9 / WP-C9 — the inventory ledger (F-22): every stock change is a row (delta, resulting balance, reason from a
fixed vocabulary, the acting person, time, an optional reference); the ledger is append-only (a correction is a
compensating row); stock never goes negative; suppliers are private to the business; the EXISTING stock endpoints
and the bulk CSV keep working and now write ledger rows; existing stock gets an opening balance, never a reset.

Runs on SQLite and on PostgreSQL (restricted runtime role, production row-level security and guards). The
database-enforced half (no UPDATE / DELETE for any role, the balance guard) is asserted where the engine has it and
in tests/test_operations_isolation_postgres.py with the real roles.
"""
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.commerce.main import app
from PE.commerce.models.listing import Listing
from PE.commerce.models.operations import LEDGER_REASONS, InventoryLedger, Supplier
from PE.commerce.services import inventory

from .governance_support import API, auth, idem
from .operations_support import (  # noqa: I001
    ops_client,
    PG_MODE, adjust, build_world, create_item, detail_code, ledger, ok, stock_of,
)


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def world(client):
    w = build_world(client, "il")
    w["item"] = create_item(client, w["manager_a"], w["a"], "Unga 2kg", price_cents=20000, stock_qty=10)["id"]
    return w


def test_every_stock_change_is_a_ledger_row_with_reason_person_and_balance(client, world, db_session):
    w = world
    item = w["item"]
    steps = [({"delta": 20, "reason": "received", "note": "delivery note 114"}, 30),
             ({"delta": -3, "reason": "damaged"}, 27), ({"delta": -1, "reason": "lost"}, 26),
             ({"delta": 2, "reason": "found"}, 28), ({"delta": -5, "reason": "returned_to_supplier"}, 23),
             ({"set_to": 25, "reason": "stock_take"}, 25), ({"delta": -1, "reason": "correction"}, 24)]
    for body, balance in steps:
        got = adjust(client, w["manager_a"], w["a"], item, **body).json()
        assert got["stock_qty"] == balance == got["entry"]["balance_after"] == got["item"]["stock_qty"]
    rows = list(reversed(ledger(client, w["manager_a"], w["a"], listing_id=item)))
    assert [(r["reason"], r["delta"], r["balance_after"]) for r in rows] == [
        ("opening_balance", 10, 10), ("received", 20, 30), ("damaged", -3, 27), ("lost", -1, 26), ("found", 2, 28),
        ("returned_to_supplier", -5, 23), ("stock_take", 2, 25), ("correction", -1, 24)]
    assert all(r["actor_user_uuid"] == w["manager_a"] and r["actor_kind"] == "manager" and r["created_at"]
               and r["shop_id"] == w["a"] for r in rows)
    assert rows[1]["note"] == "delivery note 114"
    assert {r["reason"] for r in rows} <= set(LEDGER_REASONS)
    # each row continues the previous one, and the last balance IS the balance
    for previous, row in zip(rows, rows[1:]):
        assert previous["balance_after"] + row["delta"] == row["balance_after"]
    assert stock_of(client, w["manager_a"], w["a"])[(item, None)] == 24
    assert inventory.reconcile(db_session, w["a"]) == []
    db_session.rollback()
    # filters and paging
    assert [r["reason"] for r in ledger(client, w["manager_a"], w["a"], reason="damaged")] == ["damaged"]
    page = ok(client.get(f"{API}/shops/{w['a']}/inventory/ledger", params={"limit": 3}, headers=auth(w["manager_a"])))
    assert len(page["entries"]) == 3 and page["next_cursor"]
    rest = ok(client.get(f"{API}/shops/{w['a']}/inventory/ledger", params={"limit": 50, "cursor": page["next_cursor"]},
                         headers=auth(w["manager_a"])))
    assert len(rest["entries"]) == 5 and rest["next_cursor"] is None
    assert {e["id"] for e in page["entries"]}.isdisjoint({e["id"] for e in rest["entries"]})


def test_adjustment_rules(client, world):
    w = world
    item = w["item"]
    bad = [({"delta": 5, "reason": "sale"}, 422, "reason-invalid"),               # not an adjustment reason
           ({"delta": 5, "reason": "gift"}, 422, "reason-invalid"),
           ({"delta": -5, "reason": "received"}, 422, "reason-sign-mismatch"),
           ({"delta": 5, "reason": "damaged"}, 422, "reason-sign-mismatch"),
           ({"set_to": 5, "reason": "received"}, 422, "reason-invalid"),
           ({"set_to": 10, "reason": "stock_take"}, 409, "no-change"),
           ({"delta": -11, "reason": "lost"}, 409, "insufficient-stock"),         # never negative
           ({"delta": 1, "reason": "received", "supplier_id": "no-such"}, 404, "supplier-not-found"),
           ({"delta": 1, "reason": "found", "variant_id": "no-such"}, 404, "variant-not-found")]
    for body, status, code in bad:
        r = adjust(client, w["manager_a"], w["a"], item, expect=status, **body)
        assert detail_code(r) == code, (body, r.text)
    for body in ({"delta": 0, "reason": "correction"}, {"delta": 1, "set_to": 2, "reason": "correction"},
                 {"reason": "correction"}, {"delta": 1, "reason": "found", "balance_after": 99}):
        assert adjust(client, w["manager_a"], w["a"], item, expect=None, **body).status_code == 422, body
    r = client.post(f"{API}/shops/{w['a']}/inventory/adjustments", headers=auth(w["manager_a"]),
                    json={"listing_id": item, "delta": 1, "reason": "found"})
    assert r.status_code == 422 and detail_code(r) == "idempotency-key-required"
    assert stock_of(client, w["manager_a"], w["a"])[(item, None)] == 10            # nothing above changed it
    assert len(ledger(client, w["manager_a"], w["a"], listing_id=item)) == 1
    # idempotent: the same key replays the first result and moves nothing again
    headers = idem("il-adjust-1")
    first = adjust(client, w["manager_a"], w["a"], item, headers=headers, delta=4, reason="received")
    again = adjust(client, w["manager_a"], w["a"], item, headers=headers, delta=4, reason="received", expect=200)
    assert again.json()["entry"]["id"] == first.json()["entry"]["id"]
    assert stock_of(client, w["manager_a"], w["a"])[(item, None)] == 14


def test_the_ledger_is_append_only_a_correction_is_a_compensating_entry(client, world, db_session):
    w = world
    item = w["item"]
    wrong = adjust(client, w["manager_a"], w["a"], item, delta=50, reason="received").json()["entry"]
    fix = adjust(client, w["manager_a"], w["a"], item, delta=-45, reason="correction",
                 note=f"entry {wrong['id']} should have been 5").json()["entry"]
    rows = ledger(client, w["manager_a"], w["a"], listing_id=item)
    assert [(r["id"], r["delta"], r["balance_after"]) for r in rows[:2]] == [
        (fix["id"], -45, 15), (wrong["id"], 50, 60)]                               # the wrong row is still there
    # no route edits or deletes a ledger row
    for method in ("PATCH", "PUT", "DELETE"):
        r = client.request(method, f"{API}/shops/{w['a']}/inventory/ledger/{wrong['id']}", headers=auth(w["owner"]))
        assert r.status_code in (404, 405)
    if PG_MODE:
        # the DATABASE refuses it for the runtime role (no grant) — whatever policy would show it the row
        for statement in ("UPDATE inventory_ledger SET delta = 5, balance_after = 15 WHERE id = :i",
                          "DELETE FROM inventory_ledger WHERE id = :i"):
            with pytest.raises(DBAPIError, match="permission denied|append-only"):
                db_session.execute(text(statement), {"i": wrong["id"]})
            db_session.rollback()
        with pytest.raises(DBAPIError, match="permission denied|append-only"):
            db_session.execute(text("TRUNCATE inventory_ledger"))
        db_session.rollback()
        # … and a row whose balance is not the item's balance, or that names another shop's item
        with pytest.raises(DBAPIError, match="balance_after is not the balance"):
            db_session.execute(text(
                "INSERT INTO inventory_ledger (id, business_id, shop_id, listing_id, delta, balance_after, reason, "
                "actor_user_uuid, actor_kind) VALUES (999001, :b, :s, :l, 1, 999, 'found', 'x', 'owner')"),
                {"b": w["business_id"], "s": w["a"], "l": item})
        db_session.rollback()
        with pytest.raises(DBAPIError, match="not an item of the shop"):
            db_session.execute(text(
                "INSERT INTO inventory_ledger (id, business_id, shop_id, listing_id, delta, balance_after, reason, "
                "actor_user_uuid, actor_kind) VALUES (999002, :b, :s, :l, 1, 15, 'found', 'x', 'owner')"),
                {"b": w["business_id"], "s": w["b"], "l": item})
        db_session.rollback()
        with pytest.raises(DBAPIError, match="ck_inventory_ledger_reason"):
            db_session.execute(text(
                "INSERT INTO inventory_ledger (id, business_id, shop_id, listing_id, delta, balance_after, reason, "
                "actor_user_uuid, actor_kind) VALUES (999003, :b, :s, :l, 1, 15, 'gift', 'x', 'owner')"),
                {"b": w["business_id"], "s": w["a"], "l": item})
        db_session.rollback()
    assert db_session.query(InventoryLedger).filter(InventoryLedger.id == wrong["id"]).one().delta == 50
    db_session.rollback()


def test_stock_is_never_negative_in_the_database(client, world, db_session):
    w = world
    with pytest.raises(DBAPIError):
        db_session.execute(text("UPDATE listings SET stock_qty = -1 WHERE id = :i"), {"i": w["item"]})
        db_session.commit()
    db_session.rollback()
    assert db_session.query(Listing.stock_qty).filter(Listing.id == w["item"]).scalar() == 10
    db_session.rollback()


def test_the_existing_stock_endpoints_and_bulk_csv_keep_working_and_write_ledger_rows(client, world, db_session):
    """Backward compatibility: same requests, same responses — and now a ledger row for every change."""
    w = world
    legacy = ok(client.post(f"{API}/shops/{w['a']}/listings", headers=auth(w["owner"]),
                            json={"title": "Legacy sukuma", "price_cents": 3000, "stock_qty": 7}), 201)
    other = ok(client.post(f"{API}/shops/{w['a']}/listings", headers=auth(w["owner"]),
                           json={"title": "Legacy kale", "price_cents": 2500, "stock_qty": 4}), 201)
    lid = legacy["id"]
    assert ok(client.patch(f"{API}/listings/{lid}/stock", json={"stock_qty": 12}, headers=auth(w["owner"])))[
        "stock_qty"] == 12
    assert ok(client.patch(f"{API}/listings/{lid}/stock", json={"delta": -2}, headers=auth(w["owner"])))[
        "stock_qty"] == 10
    assert ok(client.patch(f"{API}/listings/{lid}/stock", json={"delta": -50}, headers=auth(w["owner"])))[
        "stock_qty"] == 0                                                           # the legacy clamp at 0
    assert ok(client.patch(f"{API}/listings/{lid}/stock", json={"stock_qty": 0}, headers=auth(w["owner"])))[
        "stock_qty"] == 0                                                           # no change: no row
    bulk = ok(client.post(f"{API}/sellers/me/stock/bulk-csv", headers=auth(w["owner"]),
                          json={"csv": f"listing_id,stock_qty\n{lid},9\n{other['id']},4\nnot-mine,3\n"}))
    assert (bulk["updated_count"], bulk["skipped_count"]) == (2, 1)
    rows = list(reversed(ledger(client, w["owner"], w["a"], listing_id=lid)))
    assert [(r["reason"], r["delta"], r["balance_after"]) for r in rows] == [
        ("opening_balance", 7, 7), ("manual_adjustment", 5, 12), ("manual_adjustment", -2, 10),
        ("manual_adjustment", -10, 0), ("bulk_update", 9, 9)]
    assert all(r["actor_user_uuid"] == w["owner"] and r["actor_kind"] == "owner" for r in rows)
    # the listing whose count the CSV did not change got no row
    assert [r["reason"] for r in ledger(client, w["owner"], w["a"], listing_id=other["id"])] == ["opening_balance"]
    # a legacy single-listing order: the unit its settlement takes is a ledger row too
    r = client.post(f"{API}/orders", json={"listing_id": lid}, headers={**auth(w["customer"]), **idem("il-open")})
    order = ok(r, 201)
    settled = ok(client.post(f"{API}/orders/{order['id']}/settle", headers={**auth(w["customer"]), **idem("il-settle")}))
    assert settled["status"] == "SETTLED"
    sale = ledger(client, w["owner"], w["a"], listing_id=lid, reason="sale")
    assert [(e["delta"], e["balance_after"], e["reference_type"], e["reference_id"], e["actor_user_uuid"],
             e["actor_kind"]) for e in sale] == [(-1, 8, "order", order["id"], w["customer"], "customer")]
    assert inventory.reconcile(db_session, w["a"]) == []
    db_session.rollback()
    # the low-stock list and the owner storefront read as before
    low = ok(client.get(f"{API}/sellers/me/low-stock", params={"floor": 8}, headers=auth(w["owner"])))
    assert sorted(li["title"] for g in low["groups"] for li in g["items"]) == ["Legacy kale", "Legacy sukuma"]


def test_existing_stock_gets_an_opening_balance_and_is_never_reset(client, world, db_session, request):
    """The upgrade (core/database.py — here its SQLite spelling, or the PostgreSQL statement run as the owner):
    a listing that existed before the ledger keeps its quantity and gets ONE opening-balance row equal to it."""
    from PE.commerce.core import database
    from PE.commerce.services import proximity
    from PE.commerce.models.seller import Shop

    from .conftest import owner_engine_for
    w = world
    shop = db_session.get(Shop, w["a"])
    old = Listing(id="il-pre-m9", shop_id=shop.id, seller_id=shop.seller_id, title="Pre-M9 beans", price_cents=900,
                  currency="KES", stock_qty=37)
    gone = Listing(id="il-pre-m9-deleted", shop_id=shop.id, seller_id=shop.seller_id, title="Deleted before M9",
                   price_cents=900, currency="KES", stock_qty=2, is_active=False)
    for row in (old, gone):
        proximity.set_location(row, shop.lat, shop.lng)
        db_session.add(row)
    db_session.commit()
    before = {r.id: r.stock_qty for r in db_session.query(Listing.id, Listing.stock_qty)}
    db_session.rollback()

    def upgrade():
        engine = owner_engine_for(request, db_session)
        if PG_MODE:
            with engine.begin() as c:
                for statement in database._ADDITIVE_DDL:
                    c.execute(text(statement))
        else:
            database._upgrade_sqlite_operations(engine)

    upgrade()
    upgrade()                                                                       # idempotent
    db_session.expire_all()
    assert {r.id: r.stock_qty for r in db_session.query(Listing.id, Listing.stock_qty)} == before   # no reset
    rows = db_session.query(InventoryLedger).filter(InventoryLedger.listing_id == "il-pre-m9").all()
    assert [(r.reason, r.delta, r.balance_after, r.actor_kind, r.actor_user_uuid) for r in rows] == [
        ("opening_balance", 37, 37, "migration", "commerce schema upgrade (M9)")]
    assert db_session.query(InventoryLedger).filter(InventoryLedger.listing_id == w["item"]).count() == 1
    statuses = dict(db_session.query(Listing.id, Listing.catalogue_status))
    assert statuses["il-pre-m9"] == "published" and statuses["il-pre-m9-deleted"] == "removed"
    assert statuses[w["item"]] == "published"
    db_session.rollback()
    # the pre-existing listing is a normal stock-holding unit from here on
    got = adjust(client, w["manager_a"], w["a"], "il-pre-m9", delta=-7, reason="damaged").json()
    assert got["stock_qty"] == 30
    assert inventory.reconcile(db_session, w["a"]) == []
    db_session.rollback()


def test_suppliers_are_private_business_records(client, world, db_session):
    w = world
    base = f"{API}/businesses/{w['business_id']}/suppliers"
    supplier = ok(client.post(base, headers=auth(w["manager"]), json={
        "name": "Fresh Farms Ltd", "contact_name": "W. Kamau", "phone": "0711 000000", "notes": "Tuesdays"}), 201)
    assert supplier["business_id"] == w["business_id"] and supplier["prices"] == []
    r = client.post(base, json={"name": "fresh farms  ltd"}, headers=auth(w["owner"]))
    assert r.status_code == 409 and detail_code(r) == "supplier-name-taken"
    priced = ok(client.put(f"{base}/{supplier['id']}/prices", headers=auth(w["owner"]),
                           json={"listing_id": w["item"], "cost_cents": 15500, "note": "per bale"}))
    assert [(p["listing_id"], p["cost_cents"], p["currency"]) for p in priced["prices"]] == [(w["item"], 15500, "KES")]
    priced = ok(client.put(f"{base}/{supplier['id']}/prices", headers=auth(w["owner"]),
                           json={"listing_id": w["item"], "cost_cents": 16000}))            # upsert
    assert [p["cost_cents"] for p in priced["prices"]] == [16000]
    listed = ok(client.get(base, headers=auth(w["manager"])))["suppliers"]
    assert [s["name"] for s in listed] == ["Fresh Farms Ltd"] and listed[0]["prices"] is None
    # goods received from the supplier: the ledger row references it
    got = adjust(client, w["manager"], w["a"], w["item"], delta=6, reason="received",
                 supplier_id=supplier["id"]).json()
    assert (got["entry"]["reference_type"], got["entry"]["reference_id"]) == ("supplier", supplier["id"])
    r = adjust(client, w["manager"], w["a"], w["item"], delta=-1, reason="damaged", supplier_id=supplier["id"],
               expect=422)
    assert detail_code(r) == "supplier-not-applicable"
    # a Manager of ONE branch cannot read the business's suppliers — so it cannot name one either
    r = adjust(client, w["manager_a"], w["a"], w["item"], delta=1, reason="received", supplier_id=supplier["id"],
               expect=404)
    assert detail_code(r) == "supplier-not-found"
    # business-level: a member whose membership is limited to ONE shop is refused; Staff are refused; others 404
    for who in (w["manager_a"], w["manager_b"]):
        r = client.get(base, headers=auth(who))
        assert r.status_code == 403 and r.json()["detail"] == {
            "code": "permission-denied", "permission": "inventory.supplier.manage",
            "reason": "business-wide-membership-required"}
    r = client.get(base, headers=auth(w["staff_a"]))
    assert r.status_code == 403 and detail_code(r) == "permission-denied"
    for who in (w["customer"], w["outsider"]):
        r = client.get(f"{base}/{supplier['id']}", headers=auth(who))
        assert r.status_code == 404 and detail_code(r) == "not-found"
    # a price for an item that is not of this business; an unknown supplier
    r = client.put(f"{base}/{supplier['id']}/prices", json={"listing_id": "no-such", "cost_cents": 1},
                   headers=auth(w["owner"]))
    assert r.status_code == 404 and detail_code(r) == "item-not-found"
    r = client.get(f"{base}/no-such-supplier", headers=auth(w["owner"]))
    assert r.status_code == 404 and detail_code(r) == "supplier-not-found"
    # edit, deactivate, remove the price
    edited = ok(client.patch(f"{base}/{supplier['id']}", json={"is_active": False, "phone": None},
                             headers=auth(w["owner"])))
    assert edited["is_active"] is False and edited["phone"] is None
    assert ok(client.get(base, headers=auth(w["owner"])))["suppliers"] == []
    assert len(ok(client.get(base, params={"include_inactive": True}, headers=auth(w["owner"])))["suppliers"]) == 1
    price_id = priced["prices"][0]["id"]
    assert client.delete(f"{base}/{supplier['id']}/prices/{price_id}", headers=auth(w["owner"])).status_code == 204
    r = client.delete(f"{base}/{supplier['id']}/prices/{price_id}", headers=auth(w["owner"]))
    assert r.status_code == 404 and detail_code(r) == "price-not-found"
    assert db_session.query(Supplier).count() == 1
    db_session.rollback()
    # no public or customer response of the shop carries the supplier or its price
    for path in (f"/shops/{w['a']}/items", f"/catalogue/items/{w['item']}", f"/shops/{w['a']}/basket", "/feed"):
        r = client.get(f"{API}{path}", params={"lat": -1.292, "lng": 36.8219}, headers=auth(w["customer"]))
        assert r.status_code == 200 and "Fresh Farms" not in r.text and "16000" not in r.text
        assert "cost_cents" not in r.text and "supplier" not in r.text
