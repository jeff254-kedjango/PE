"""M9 / WP-C9 — catalogue items and variants (F-19). AC-C9-2: a product with ≥ 3 variants is priced and stocked per
variant; a sold variant decrements its own stock only; overselling is refused.

A catalogue item IS the existing listing: a listing without variants behaves as before; variants are child rows with
their own price and stock, and the listing's ``stock_qty`` is then the sum of its active variants.
Runs on SQLite and on PostgreSQL (restricted runtime role, production row-level security).
"""
import pytest

from PE.commerce.main import app
from PE.commerce.services import inventory

from .governance_support import API, auth, idem
from .operations_support import (  # noqa: I001
    ops_client,
    add_variant, adjust, basket_put, build_world, checkout, create_item, detail_code, ledger, ok, stock_of,
    variant_ids,
)

SIZES = (("S / Blue", 110000, 3, {"size": "S", "colour": "Blue"}),
         ("M / Blue", 120000, 4, {"size": "M", "colour": "Blue"}),
         ("L / Blue", 130000, 2, {"size": "L", "colour": "Blue"}),
         ("Pack of 3", 300000, 1, {"pack": "3"}))


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def world(client):
    w = build_world(client, "cv")
    shirt = create_item(client, w["manager_a"], w["a"], "T-shirt", price_cents=120000, publish=False,
                        description="cotton", media_urls=["/uploads/shirt.jpg"], product_category="clothing")
    for name, price, stock, attributes in SIZES:
        shirt = add_variant(client, w["manager_a"], w["a"], shirt["id"], name, price_cents=price, stock_qty=stock,
                            attributes=attributes, sku=f"TS-{name[:1]}")
    shirt = ok(client.post(f"{API}/shops/{w['a']}/catalogue/items/{shirt['id']}/publish", headers=auth(w["manager_a"])))
    w["shirt"], w["v"] = shirt, variant_ids(shirt)
    return w


def test_ac_c9_2_a_product_with_variants_is_priced_and_stocked_per_variant(client, world, db_session):
    w = world
    shirt = w["shirt"]
    assert shirt["has_variants"] is True and len(shirt["variants"]) == 4
    assert {v["name"]: (v["price_cents"], v["stock_qty"]) for v in shirt["variants"]} == {
        name: (price, stock) for name, price, stock, _a in SIZES}
    assert shirt["variants"][1]["attributes"] == {"size": "M", "colour": "Blue"}
    assert shirt["stock_qty"] == 3 + 4 + 2 + 1                               # the sum of its variants
    # each variant has its own opening balance in the ledger
    opening = [e for e in ledger(client, w["manager_a"], w["a"], listing_id=shirt["id"]) if e["variant_id"]]
    assert sorted((e["reason"], e["delta"], e["balance_after"]) for e in opening) == sorted(
        ("opening_balance", stock, stock) for _n, _p, stock, _a in SIZES)
    assert all(e["actor_user_uuid"] == w["manager_a"] for e in opening)
    # the public item: each variant's own price and availability — never a quantity
    public = ok(client.get(f"{API}/catalogue/items/{shirt['id']}", headers=auth(w["customer"])))
    assert {v["name"]: (v["price_cents"], v["in_stock"]) for v in public["variants"]} == {
        name: (price, True) for name, price, _s, _a in SIZES}
    assert public["has_variants"] is True and public["in_stock"] is True
    assert "stock_qty" not in str(public) and "sku" not in str(public)
    assert inventory.reconcile(db_session, w["a"]) == []
    db_session.rollback()


def test_ac_c9_2_a_sold_variant_decrements_its_own_stock_only(client, world, db_session):
    w = world
    shirt, v = w["shirt"], w["v"]
    basket_put(client, w["customer"], w["a"], shirt["id"], 2, v["M / Blue"])
    order = checkout(client, w["customer"], w["a"]).json()
    (line,) = order["lines"]
    assert (line["variant_id"], line["variant_name"], line["unit_price_cents"], line["line_total_cents"]) == (
        v["M / Blue"], "M / Blue", 120000, 240000)
    stock = stock_of(client, w["manager_a"], w["a"])
    assert stock[(shirt["id"], v["M / Blue"])] == 2                          # 4 − 2
    assert stock[(shirt["id"], v["S / Blue"])] == 3 and stock[(shirt["id"], v["L / Blue"])] == 2
    assert stock[(shirt["id"], v["Pack of 3"])] == 1                         # the others: untouched
    item = ok(client.get(f"{API}/shops/{w['a']}/catalogue/items/{shirt['id']}", headers=auth(w["manager_a"])))
    assert item["stock_qty"] == 8                                            # the listing shows the new sum
    sales = ledger(client, w["manager_a"], w["a"], reason="sale")
    assert [(e["variant_id"], e["delta"], e["balance_after"]) for e in sales] == [(v["M / Blue"], -2, 2)]
    assert inventory.reconcile(db_session, w["a"]) == []
    db_session.rollback()


def test_ac_c9_2_overselling_a_variant_is_refused(client, world, db_session):
    w = world
    shirt, v = w["shirt"], w["v"]
    basket_put(client, w["customer"], w["a"], shirt["id"], 3, v["L / Blue"])           # only 2 in stock
    r = checkout(client, w["customer"], w["a"], expect=409)
    assert detail_code(r) == "insufficient-stock"
    assert r.json()["detail"]["lines"][0]["variant_id"] == v["L / Blue"]
    assert stock_of(client, w["manager_a"], w["a"])[(shirt["id"], v["L / Blue"])] == 2
    # exactly the stock: accepted; one more by anybody: refused; the other variants are still for sale
    basket_put(client, w["customer"], w["a"], shirt["id"], 2, v["L / Blue"])
    checkout(client, w["customer"], w["a"])
    basket_put(client, w["customer2"], w["a"], shirt["id"], 1, v["L / Blue"])
    assert detail_code(checkout(client, w["customer2"], w["a"], expect=409)) == "insufficient-stock"
    public = ok(client.get(f"{API}/catalogue/items/{shirt['id']}", headers=auth(w["customer2"])))
    assert {x["name"]: x["in_stock"] for x in public["variants"]}["L / Blue"] is False
    assert public["in_stock"] is True
    basket_put(client, w["customer2"], w["a"], shirt["id"], 0, v["L / Blue"])
    basket_put(client, w["customer2"], w["a"], shirt["id"], 1, v["S / Blue"])
    checkout(client, w["customer2"], w["a"])
    # an adjustment below zero is refused as well, and the database holds the same rule
    r = adjust(client, w["manager_a"], w["a"], shirt["id"], variant_id=v["Pack of 3"], delta=-2, reason="damaged",
               expect=409)
    assert detail_code(r) == "insufficient-stock"
    assert inventory.reconcile(db_session, w["a"]) == []
    db_session.rollback()


def test_variant_management(client, world):
    w = world
    shirt, v = w["shirt"], w["v"]
    base = f"{API}/shops/{w['a']}/catalogue/items/{shirt['id']}/variants"
    r = client.post(base, json={"name": "m / blue", "price_cents": 1000}, headers=auth(w["manager_a"]))
    assert r.status_code == 409 and detail_code(r) == "variant-name-taken"
    r = client.post(base, json={"name": "XL", "price_cents": 0}, headers=auth(w["manager_a"]))
    assert r.status_code == 422
    r = client.post(base, json={"name": "XL", "price_cents": 100, "attributes": {str(i): "x" for i in range(7)}},
                    headers=auth(w["manager_a"]))
    assert r.status_code == 422 and detail_code(r) == "attributes-invalid"
    got = ok(client.patch(f"{base}/{v['S / Blue']}", json={"price_cents": 99000, "name": "S / Navy", "position": 9},
                          headers=auth(w["manager_a"])))
    small = next(x for x in got["variants"] if x["id"] == v["S / Blue"])
    assert (small["name"], small["price_cents"], small["stock_qty"], small["position"]) == ("S / Navy", 99000, 3, 9)
    r = client.patch(f"{base}/{v['S / Blue']}", json={"stock_qty": 50}, headers=auth(w["manager_a"]))
    assert r.status_code == 422                                              # stock is never edited here
    r = client.patch(f"{base}/no-such-variant", json={"price_cents": 5}, headers=auth(w["manager_a"]))
    assert r.status_code == 404 and detail_code(r) == "variant-not-found"
    # archiving: only without stock; an archived variant leaves the public item and cannot be basketed
    r = client.delete(f"{base}/{v['Pack of 3']}", headers=auth(w["manager_a"]))
    assert r.status_code == 409 and detail_code(r) == "variant-has-stock"
    adjust(client, w["manager_a"], w["a"], shirt["id"], variant_id=v["Pack of 3"], set_to=0, reason="stock_take")
    archived = ok(client.delete(f"{base}/{v['Pack of 3']}", headers=auth(w["manager_a"])))
    assert next(x for x in archived["variants"] if x["id"] == v["Pack of 3"])["is_active"] is False
    assert archived["stock_qty"] == 3 + 4 + 2
    public = ok(client.get(f"{API}/catalogue/items/{shirt['id']}", headers=auth(w["customer"])))
    assert "Pack of 3" not in [x["name"] for x in public["variants"]]
    r = client.put(f"{API}/shops/{w['a']}/basket/items", headers=auth(w["customer"]),
                   json={"listing_id": shirt["id"], "variant_id": v["Pack of 3"], "quantity": 1})
    assert r.status_code == 404 and detail_code(r) == "variant-not-found"
    # a variant of another branch's path, and Staff, are refused
    r = client.post(f"{API}/shops/{w['b']}/catalogue/items/{shirt['id']}/variants",
                    json={"name": "XL", "price_cents": 100}, headers=auth(w["manager_b"]))
    assert r.status_code == 404 and detail_code(r) == "item-not-found"
    r = client.post(base, json={"name": "XL", "price_cents": 100}, headers=auth(w["staff_a"]))
    assert r.status_code == 403 and detail_code(r) == "permission-denied"


def test_the_first_variant_of_a_stocked_item_moves_its_stock_to_the_variants(client, world, db_session):
    """Conversion: the item's own stock is written off it with a ledger row — never silently dropped."""
    w = world
    item = create_item(client, w["manager_a"], w["a"], "Mug", price_cents=50000, stock_qty=6)
    converted = add_variant(client, w["manager_a"], w["a"], item["id"], "Red", price_cents=52000, stock_qty=6)
    assert converted["has_variants"] is True and converted["stock_qty"] == 6
    rows = sorted(((e["variant_id"] is not None, e["reason"], e["delta"], e["balance_after"])
                   for e in ledger(client, w["manager_a"], w["a"], listing_id=item["id"])))
    assert rows == [(False, "opening_balance", 6, 6), (False, "variant_conversion", -6, 0),
                    (True, "opening_balance", 6, 6)]
    assert inventory.reconcile(db_session, w["a"]) == []
    db_session.rollback()


def test_a_listing_with_variants_is_not_sold_or_stocked_through_the_single_listing_routes(client, world):
    """Compatibility: the legacy stock endpoint, the bulk CSV and the legacy single-listing order cannot say WHICH
    variant — they refuse a listing with variants, and keep working for every listing without."""
    w = world
    shirt = w["shirt"]
    r = client.patch(f"{API}/listings/{shirt['id']}/stock", json={"stock_qty": 99}, headers=auth(w["owner"]))
    assert r.status_code == 409 and r.json()["detail"] == "listing-has-variants"
    r = client.post(f"{API}/sellers/me/stock/bulk-csv", json={"csv": f"{shirt['id']},99\n"}, headers=auth(w["owner"]))
    assert r.status_code == 422 and "has variants" in r.json()["detail"]
    r = client.post(f"{API}/orders", json={"listing_id": shirt["id"]},
                    headers={**auth(w["customer"]), **idem("cv-legacy")})
    assert r.status_code == 409 and "variants" in r.json()["detail"]
    r = adjust(client, w["manager_a"], w["a"], shirt["id"], delta=1, reason="received", expect=409)
    assert detail_code(r) == "variant-required"
    assert ok(client.get(f"{API}/shops/{w['a']}/catalogue/items/{shirt['id']}",
                         headers=auth(w["manager_a"])))["stock_qty"] == 10
    # a bargain-priced item takes no variants
    rug = create_item(client, w["manager_a"], w["a"], "Rug", price_cents=90000, pricing_mode="bargain")
    r = client.post(f"{API}/shops/{w['a']}/catalogue/items/{rug['id']}/variants",
                    json={"name": "Large", "price_cents": 100}, headers=auth(w["manager_a"]))
    assert r.status_code == 409 and detail_code(r) == "item-not-variantable"
    r = client.patch(f"{API}/shops/{w['a']}/catalogue/items/{shirt['id']}", json={"pricing_mode": "bargain"},
                     headers=auth(w["manager_a"]))
    assert r.status_code == 409 and detail_code(r) == "pricing-mode-with-variants"


def test_categories_and_item_editing(client, world):
    w = world
    categories = ok(client.get(f"{API}/catalogue/categories", headers=auth(w["customer"])))["categories"]
    assert {"slug": "clothing", "name": "Clothing", "kind": "product"} in categories
    assert {c["kind"] for c in categories} == {"product", "service"}
    r = client.post(f"{API}/shops/{w['a']}/catalogue/items", headers=auth(w["manager_a"]),
                    json={"title": "X", "price_cents": 100, "product_category": "spaceships"})
    assert r.status_code == 422 and detail_code(r) == "category-unknown"
    r = client.post(f"{API}/shops/{w['a']}/catalogue/items", headers=auth(w["manager_a"]),
                    json={"title": "X", "price_cents": 100, "media_urls": ["https://evil.example/a.jpg"]})
    assert r.status_code == 422                                              # the existing media policy
    service = create_item(client, w["manager_a"], w["a"], "Phone repair", price_cents=150000, stock_qty=3,
                          item_kind="service", product_category="repair-services")
    assert service["item_kind"] == "service" and service["product_category"] == "repair-services"
    edited = ok(client.patch(f"{API}/shops/{w['a']}/catalogue/items/{service['id']}", headers=auth(w["manager_a"]),
                             json={"title": "Phone screen repair", "description": "same day", "price_cents": 160000,
                                   "low_stock_threshold": 5}))
    assert (edited["title"], edited["price_cents"], edited["is_low_stock"]) == ("Phone screen repair", 160000, True)
    assert edited["history"][-1]["event"] == "updated"
    r = client.patch(f"{API}/shops/{w['a']}/catalogue/items/{service['id']}", json={"stock_qty": 9},
                     headers=auth(w["manager_a"]))
    assert r.status_code == 422                                              # stock has its own, ledgered route
    public = ok(client.get(f"{API}/shops/{w['a']}/items", params={"category": "repair-services"},
                           headers=auth(w["customer"])))
    assert [i["title"] for i in public["items"]] == ["Phone screen repair"]
    assert ok(client.get(f"{API}/shops/{w['b']}/items", headers=auth(w["customer"])))["items"] == []
