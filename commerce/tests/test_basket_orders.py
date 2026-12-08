"""M9 / WP-C9 — baskets and shop orders (F-23). AC-C9-4 (first half): a basket with ≥ 3 lines becomes ONE order,
created atomically and idempotently, priced by the server, with the stock of every line decremented.

Runs on SQLite and — with COMMERCE_TEST_DB=postgres — on PostgreSQL as the restricted runtime role under the
production row-level security (the customer's checkout writes stock, ledger rows and the order under ITS OWN verified
principal: the policies and guards of core/rls_operations.py are what let it, and bound it).
"""
from datetime import datetime, timedelta, timezone

import pytest

from PE.commerce.main import app
from PE.commerce.models.operations import Basket, InventoryLedger, ShopOrder, ShopOrderLine
from PE.commerce.services import inventory

from .governance_support import API, auth, idem
from .operations_support import (  # noqa: I001
    ops_client,
    add_variant, basket_put, build_world, checkout, create_item, detail_code, ledger, ok, stock_of, variant_ids,
)


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def world(client):
    w = build_world(client, "bo")
    w["rice"] = create_item(client, w["manager"], w["a"], "Rice 2kg", price_cents=30000, stock_qty=10)["id"]
    w["oil"] = create_item(client, w["manager"], w["a"], "Cooking oil", price_cents=45000, stock_qty=5)["id"]
    shirt = create_item(client, w["manager"], w["a"], "T-shirt", price_cents=120000, publish=False)
    for name, price, stock in (("S", 110000, 3), ("M", 120000, 4), ("L", 130000, 2)):
        shirt = add_variant(client, w["manager"], w["a"], shirt["id"], name, price_cents=price, stock_qty=stock)
    ok(client.post(f"{API}/shops/{w['a']}/catalogue/items/{shirt['id']}/publish", headers=auth(w["manager"])))
    w["shirt"], w["variants"] = shirt["id"], variant_ids(shirt)
    return w


def _fill(client, w, who=None):
    who = who or w["customer"]
    basket_put(client, who, w["a"], w["rice"], 2)
    basket_put(client, who, w["a"], w["oil"], 1)
    return basket_put(client, who, w["a"], w["shirt"], 2, w["variants"]["M"])


def test_one_active_basket_per_customer_per_shop_with_server_prices(client, world, db_session):
    w = world
    empty = ok(client.get(f"{API}/shops/{w['a']}/basket", headers=auth(w["customer"])))
    assert empty["basket_id"] is None and empty["status"] == "none" and empty["lines"] == []
    basket = _fill(client, w)
    assert basket["status"] == "active" and basket["line_count"] == 3
    by_item = {(ln["listing_id"], ln["variant_id"]): ln for ln in basket["lines"]}
    assert by_item[(w["rice"], None)]["line_total_cents"] == 60000
    assert by_item[(w["shirt"], w["variants"]["M"])]["unit_price_cents"] == 120000
    assert basket["subtotal_cents"] == basket["total_cents"] == 60000 + 45000 + 240000
    assert all(ln["available"] and ln["problem"] is None for ln in basket["lines"])
    # the same item again REPLACES the quantity of its line — still one basket, three lines
    again = basket_put(client, w["customer"], w["a"], w["rice"], 5)
    assert again["basket_id"] == basket["basket_id"] and again["line_count"] == 3
    assert db_session.query(Basket).filter(Basket.customer_uuid == w["customer"], Basket.status == "active").count() == 1
    db_session.rollback()
    # another shop: another basket; another customer: its own
    in_b = create_item(client, w["manager"], w["b"], "Rice B", price_cents=31000, stock_qty=4)["id"]
    other = basket_put(client, w["customer"], w["b"], in_b, 1)
    assert other["basket_id"] != basket["basket_id"] and other["shop_id"] == w["b"]
    mine = ok(client.get(f"{API}/me/baskets", headers=auth(w["customer"])))["baskets"]
    assert {b["shop_id"] for b in mine} == {w["a"], w["b"]}
    assert ok(client.get(f"{API}/me/baskets", headers=auth(w["customer2"])))["baskets"] == []
    # quantity 0 removes the line; DELETE abandons the basket
    assert basket_put(client, w["customer"], w["a"], w["oil"], 0)["line_count"] == 2
    assert client.delete(f"{API}/shops/{w['a']}/basket", headers=auth(w["customer"])).status_code == 204
    assert ok(client.get(f"{API}/shops/{w['a']}/basket", headers=auth(w["customer"])))["basket_id"] is None


def test_a_basket_response_carries_no_stock_quantity(client, world):
    w = world
    basket_put(client, w["customer"], w["a"], w["shirt"], 9, w["variants"]["L"])      # 2 in stock
    basket = ok(client.get(f"{API}/shops/{w['a']}/basket", headers=auth(w["customer"])))
    (line,) = basket["lines"]
    assert line["available"] is False and line["problem"] == "insufficient-stock"
    assert "stock_qty" not in str(basket) and "low_stock" not in str(basket)


def test_what_cannot_be_put_in_a_basket(client, world):
    w = world
    put = lambda who, shop, body: client.put(f"{API}/shops/{shop}/basket/items", json=body, headers=auth(who))  # noqa: E731
    r = put(w["customer"], w["a"], {"listing_id": w["shirt"], "quantity": 1})
    assert r.status_code == 409 and detail_code(r) == "variant-required"
    r = put(w["customer"], w["a"], {"listing_id": w["rice"], "variant_id": w["variants"]["M"], "quantity": 1})
    assert r.status_code == 404 and detail_code(r) == "variant-not-found"
    r = put(w["customer"], w["b"], {"listing_id": w["rice"], "quantity": 1})          # an item of ANOTHER shop
    assert r.status_code == 404 and detail_code(r) == "item-not-found"
    r = put(w["customer"], "no-such-shop", {"listing_id": w["rice"], "quantity": 1})
    assert r.status_code == 404 and detail_code(r) == "not-found"
    r = put(w["owner"], w["a"], {"listing_id": w["rice"], "quantity": 1})             # the Owner's own shop
    assert r.status_code == 403 and detail_code(r) == "own-shop"
    bargain = create_item(client, w["manager"], w["a"], "Bargain rug", price_cents=90000, stock_qty=1,
                          pricing_mode="bargain")["id"]
    r = put(w["customer"], w["a"], {"listing_id": bargain, "quantity": 1})
    assert r.status_code == 409 and detail_code(r) == "item-not-basketable"
    r = put(w["customer"], w["a"], {"listing_id": w["rice"], "quantity": 1, "unit_price_cents": 1})
    assert r.status_code == 422                                                       # a client sends no price
    r = put(w["customer"], w["a"], {"listing_id": w["rice"], "quantity": 1000})
    assert r.status_code == 422


def test_ac_c9_4_a_three_line_basket_becomes_one_order_atomically(client, world, db_session):
    w = world
    _fill(client, w)
    before = stock_of(client, w["manager"], w["a"])
    order = checkout(client, w["customer"], w["a"], note="after 5 pm").json()
    assert order["fulfilment_status"] == "placed" and order["fulfilment_method"] == "collection"
    assert order["line_count"] == 3 and len(order["lines"]) == 3
    assert order["total_cents"] == 60000 + 45000 + 240000 == sum(ln["line_total_cents"] for ln in order["lines"])
    assert order["customer_note"] == "after 5 pm" and order["financial_state"] == "none"
    assert [h["event"] for h in order["history"]] == ["placed"] and order["history"][0]["actor_role"] == "customer"
    assert order["allowed_transitions"] == ["cancelled"]
    # ONE order row, three line rows — and the basket is closed
    assert db_session.query(ShopOrder).filter(ShopOrder.buyer_uuid == w["customer"]).count() == 1
    assert db_session.query(ShopOrderLine).filter(ShopOrderLine.order_id == order["id"]).count() == 3
    db_session.rollback()
    assert ok(client.get(f"{API}/shops/{w['a']}/basket", headers=auth(w["customer"])))["basket_id"] is None
    # every line's stock was decremented — its own unit only
    after = stock_of(client, w["manager"], w["a"])
    assert after[(w["rice"], None)] == before[(w["rice"], None)] - 2
    assert after[(w["oil"], None)] == before[(w["oil"], None)] - 1
    assert after[(w["shirt"], w["variants"]["M"])] == before[(w["shirt"], w["variants"]["M"])] - 2
    assert after[(w["shirt"], w["variants"]["S"])] == before[(w["shirt"], w["variants"]["S"])]
    assert after[(w["shirt"], w["variants"]["L"])] == before[(w["shirt"], w["variants"]["L"])]
    # … with one `sale` ledger row per line, attributed to the customer and referencing the order
    sales = [e for e in ledger(client, w["manager"], w["a"], reason="sale")]
    assert sorted((e["listing_id"], e["variant_id"], e["delta"]) for e in sales) == sorted([
        (w["rice"], None, -2), (w["oil"], None, -1), (w["shirt"], w["variants"]["M"], -2)])
    assert all(e["actor_user_uuid"] == w["customer"] and e["actor_kind"] == "customer"
               and e["reference_type"] == "shop_order" and e["reference_id"] == order["id"] for e in sales)
    assert inventory.reconcile(db_session, w["a"]) == []
    db_session.rollback()
    # the customer reads it back; nobody else does
    assert ok(client.get(f"{API}/me/shop-orders/{order['id']}", headers=auth(w["customer"])))["id"] == order["id"]
    listed = ok(client.get(f"{API}/me/shop-orders", headers=auth(w["customer"])))["items"]
    assert [o["id"] for o in listed] == [order["id"]] and listed[0]["lines"] is None
    r = client.get(f"{API}/me/shop-orders/{order['id']}", headers=auth(w["customer2"]))
    assert r.status_code == 404 and detail_code(r) == "order-not-found"


def test_checkout_is_idempotent_a_retry_returns_the_same_order(client, world, db_session):
    w = world
    _fill(client, w)
    headers = idem("bo-retry-1")
    first = checkout(client, w["customer"], w["a"], headers=headers)
    stock = stock_of(client, w["manager"], w["a"])
    again = checkout(client, w["customer"], w["a"], headers=headers, expect=200)
    assert again.json()["id"] == first.json()["id"]
    assert stock_of(client, w["manager"], w["a"]) == stock                    # nothing moved twice
    assert db_session.query(ShopOrder).count() == 1
    assert db_session.query(InventoryLedger).filter(InventoryLedger.reason == "sale").count() == 3
    db_session.rollback()
    # the key is required; another key with an empty basket is refused — not a second order
    r = client.post(f"{API}/shops/{w['a']}/basket/checkout", json={"fulfilment_method": "collection"},
                    headers=auth(w["customer"]))
    assert r.status_code == 422 and detail_code(r) == "idempotency-key-required"
    r = checkout(client, w["customer"], w["a"], expect=409)
    assert detail_code(r) == "basket-empty"


def test_overselling_is_refused_and_nothing_of_the_checkout_stays(client, world, db_session):
    """AC-C9-2 (as test_order_integrity): two customers want the last units — the second checkout is refused as a
    whole: no order, no line, no stock moved, the basket still active."""
    w = world
    basket_put(client, w["customer"], w["a"], w["shirt"], 2, w["variants"]["L"])       # all of L
    basket_put(client, w["customer2"], w["a"], w["rice"], 1)
    basket_put(client, w["customer2"], w["a"], w["shirt"], 1, w["variants"]["L"])
    checkout(client, w["customer"], w["a"])
    before = stock_of(client, w["manager"], w["a"])
    r = checkout(client, w["customer2"], w["a"], expect=409)
    assert detail_code(r) == "insufficient-stock"
    assert [(ln["listing_id"], ln["variant_id"], ln["problem"]) for ln in r.json()["detail"]["lines"]] == [
        (w["shirt"], w["variants"]["L"], "insufficient-stock")]
    assert stock_of(client, w["manager"], w["a"]) == before                   # the rice line was not taken either
    assert before[(w["shirt"], w["variants"]["L"])] == 0
    assert db_session.query(ShopOrder).filter(ShopOrder.buyer_uuid == w["customer2"]).count() == 0
    db_session.rollback()
    still = ok(client.get(f"{API}/shops/{w['a']}/basket", headers=auth(w["customer2"])))
    assert still["status"] == "active" and still["line_count"] == 2
    assert inventory.reconcile(db_session, w["a"]) == []
    db_session.rollback()


def test_the_order_keeps_its_price_snapshot(client, world):
    w = world
    offer = ok(client.post(f"{API}/shops/{w['a']}/offers", headers=auth(w["manager"]),
                           json={"name": "Rice week", "kind": "percent", "percent_off": 10, "listing_id": w["rice"],
                                 "ends_at": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()}), 201)
    basket = _fill(client, w)
    rice = next(ln for ln in basket["lines"] if ln["listing_id"] == w["rice"])
    assert rice["list_price_cents"] == 30000 and rice["unit_price_cents"] == 27000
    assert basket["discount_cents"] == 6000
    order = checkout(client, w["customer"], w["a"]).json()
    line = next(ln for ln in order["lines"] if ln["listing_id"] == w["rice"])
    assert (line["list_price_cents"], line["unit_price_cents"], line["discount_cents"], line["line_total_cents"]) == (
        30000, 27000, 3000, 54000)
    assert line["offer"] == {"kind": "offer", "id": offer["id"], "name": "Rice week"}
    assert order["subtotal_cents"] - order["discount_cents"] == order["total_cents"]
    # afterwards the shop ends the offer and doubles the price: the order does not change
    ok(client.post(f"{API}/shops/{w['a']}/offers/{offer['id']}/end", headers=auth(w["manager"])))
    ok(client.patch(f"{API}/shops/{w['a']}/catalogue/items/{w['rice']}", json={"price_cents": 60000},
                    headers=auth(w["manager"])))
    assert ok(client.get(f"{API}/me/shop-orders/{order['id']}", headers=auth(w["customer"]))) == order


def test_checkout_refusals(client, world):
    w = world
    basket_put(client, w["customer"], w["a"], w["rice"], 1)
    r = checkout(client, w["customer"], w["a"], method="delivery", expect=409)         # not offered by default
    assert detail_code(r) == "fulfilment-method-not-offered"
    r = client.post(f"{API}/shops/{w['a']}/basket/checkout", headers={**auth(w["customer"]), **idem("bo-x")},
                    json={"fulfilment_method": "collection", "total_cents": 1})
    assert r.status_code == 422                                                        # the totals are the server's
    # the item is withdrawn while it sits in the basket: the checkout is refused, naming the line
    ok(client.post(f"{API}/shops/{w['a']}/catalogue/items/{w['rice']}/withdraw", headers=auth(w["manager"])))
    basket = ok(client.get(f"{API}/shops/{w['a']}/basket", headers=auth(w["customer"])))
    assert basket["lines"][0]["problem"] == "unavailable"
    r = checkout(client, w["customer"], w["a"], expect=409)
    assert detail_code(r) == "basket-unavailable" and r.json()["detail"]["lines"][0]["listing_id"] == w["rice"]


def test_a_member_assists_a_customers_basket(client, world):
    """F-25: a member with sales.basket.manage sees the shop's active baskets and sets a line; the customer then
    places the order itself."""
    w = world
    basket = basket_put(client, w["customer"], w["a"], w["rice"], 1)
    listed = ok(client.get(f"{API}/shops/{w['a']}/baskets", headers=auth(w["manager_a"])))["baskets"]
    assert [b["basket_id"] for b in listed] == [basket["basket_id"]]
    r = client.put(f"{API}/shops/{w['a']}/baskets/{basket['basket_id']}/items", headers=auth(w["manager_a"]),
                   json={"listing_id": w["shirt"], "variant_id": w["variants"]["S"], "quantity": 1})
    assisted = ok(r)
    assert {ln["listing_id"]: ln["assisted"] for ln in assisted["lines"]} == {w["rice"]: False, w["shirt"]: True}
    # the Manager of branch B is nobody in branch A; a basket is not reachable through another shop's path
    r = client.get(f"{API}/shops/{w['a']}/baskets", headers=auth(w["manager_b"]))
    assert r.status_code == 404 and detail_code(r) == "not-found"
    r = client.get(f"{API}/shops/{w['b']}/baskets/{basket['basket_id']}", headers=auth(w["manager_b"]))
    assert r.status_code == 404 and detail_code(r) == "basket-not-found"
    order = checkout(client, w["customer"], w["a"]).json()
    assert order["line_count"] == 2
    r = client.put(f"{API}/shops/{w['a']}/baskets/{basket['basket_id']}/items", headers=auth(w["manager_a"]),
                   json={"listing_id": w["rice"], "quantity": 3})
    assert r.status_code == 409 and detail_code(r) == "basket-not-active"
