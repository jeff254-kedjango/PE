"""M9 / WP-C9 — AC-C9-6: no public response carries stock levels, supplier data, supplier prices or sales figures.

Two proofs, over the whole route table (the framework's iterator: a route added later is covered or the suite fails):

  SCHEMA LEVEL   the OpenAPI document of the application. For every route that declares ``discovery`` or ``public``
                 every property name reachable from its response models is checked against the never-public names
                 (plan 15 §14.2). The same for every CUSTOMER (``self``) route for the names that are another
                 party's secret (stock quantities, supplier data, the ledger): a customer reads its OWN quantities
                 and totals, never the shop's stock.
  LIVE           a business with distinctive private values — a stock level, a reorder threshold, a supplier with a
                 name, a contact and a cost price, sales — and every discovery route and every customer GET called
                 by a visitor: no forbidden key and none of the values in any response.

WHAT THIS DOES NOT CLAIM (reported, not hidden — the WP-C8 finding, AC-C8-3): pre-existing public fields outside
plan §14.2 (``PRE_EXISTING_BEYOND_14_2`` of tests/test_public_discovery_fields.py: seller_id, lat / lng, counts of
saves / comments / followers …) are unchanged by M9; and the WeesStock market publishes sales figures of sellers who
CONSENTED (OD-25) — those two routes are the one pinned exception to "sales figures", exactly as in WP-C8.
One pre-existing leak WAS closed here: ``GET /me/saves`` returned another seller's ``stock_qty`` /
``low_stock_threshold`` / ``is_low_stock`` / ``intent_weight`` (``test_me_saves_no_longer_carries_…``).
"""
import re

import pytest

from PE.commerce.core import permissions as perms
from PE.commerce.main import app
from PE.commerce.models.listing import Listing

from .governance_support import API, auth, idem
from .operations_support import (
    add_variant, adjust, basket_put, build_world, checkout, create_item, json_keys, ok, ops_client, sweep_discovery,
    sweep_queries,
)

# --- never public (plan 15 §14.2): by field NAME -------------------------------------------------------------------
STOCK = {"stock_qty", "low_stock_threshold", "is_low_stock", "stock", "stock_level", "balance_after", "delta",
         "on_hand", "reorder_level"}
SUPPLIER = {"supplier", "suppliers", "supplier_id", "supplier_name", "supplier_price_cents", "cost_cents", "cost",
            "contact_name", "prices"}
LEDGER = {"reference_type", "reference_id", "actor_kind", "transfers", "sku", "ledger"}
SALES = {"revenue_cents", "recent_revenue_cents", "avg_order_value_cents", "settled_orders", "failed_orders",
         "gross_cents", "commission_cents", "net_to_seller_cents", "series_cents", "unique_buyers", "repeat_buyers",
         "fulfilment_rate", "repeat_rate", "inquiries", "units_sold", "sales_count", "orders_count", "sold_qty",
         "total_sales_cents"}
# the consent-gated WeesStock market (OD-25; unchanged since WP-C8): the pinned exception for SALES only
WEESSTOCK = {"/api/v1/weesstock/markets", "/api/v1/weesstock/markets/{seller_id}"}
# customer routes are the customer's OWN records: `quantity` (its own), `reason` (its own cancellation / the
# shop's), `reference…` never. Another party's secrets stay forbidden:
SELF_FORBIDDEN = STOCK | SUPPLIER | LEDGER

HANDLE = "m9-disclosure-shop"
SUPPLIER_NAME, SUPPLIER_CONTACT, SUPPLIER_PHONE = "Zebra Supplies M9", "Wanjiku Private Contact", "0799 123 987"
SKU = "SKU-PRIVATE-M9"
STOCK_LEVEL, THRESHOLD, COST = 7919, 6143, 5527                 # distinctive numbers (as JSON values)


def _spec_properties(spec: dict, node, seen: set, out: set) -> set:
    """Every property name reachable from ``node`` through the component schemas."""
    if isinstance(node, dict):
        ref = node.get("$ref")
        if ref:
            name = ref.rsplit("/", 1)[1]
            if name not in seen:
                seen.add(name)
                _spec_properties(spec, spec["components"]["schemas"][name], seen, out)
        for k, v in node.items():
            if k == "properties" and isinstance(v, dict):
                out |= set(v)
            _spec_properties(spec, v, seen, out)
    elif isinstance(node, list):
        for v in node:
            _spec_properties(spec, v, seen, out)
    return out


def _response_properties(spec: dict, method: str, template: str) -> set:
    operation = spec["paths"][template][method.lower()]
    success = {code: r for code, r in operation.get("responses", {}).items() if code.startswith("2")}
    return _spec_properties(spec, success, set(), set())


def test_ac_c9_6_schema_no_public_response_model_carries_stock_supplier_or_sales_fields():
    spec = app.openapi()
    routes = perms.route_declarations(app)
    checked, problems = 0, []
    for method, template, declared in routes:
        if declared.permission not in (perms.DISCOVERY, perms.PUBLIC):
            continue
        names = _response_properties(spec, method, template)
        forbidden = names & (STOCK | SUPPLIER | LEDGER)
        if template not in WEESSTOCK:
            forbidden |= names & SALES
        if forbidden:
            problems.append(f"{method} {template}: {sorted(forbidden)}")
        checked += 1
    assert problems == []
    assert checked >= 25
    # the M9 public models exist and are what the M9 discovery routes return
    schemas = spec["components"]["schemas"]
    assert {"PublicItemOut", "PublicVariantOut", "PublicHoursOut", "PublicOfferOut"} <= set(schemas)
    for name in ("PublicItemOut", "PublicVariantOut", "PublicOfferOut", "PublicHoursOut", "BasketOut",
                 "BasketLineOut"):
        assert not set(schemas[name]["properties"]) & (STOCK | SUPPLIER | LEDGER | SALES), name
    assert "in_stock" in schemas["PublicItemOut"]["properties"]              # availability: a boolean
    assert schemas["PublicItemOut"]["properties"]["in_stock"]["type"] == "boolean"
    # … and the PRIVATE models that do carry those fields are reachable from NO public or customer route
    private = {"ItemOut", "VariantOut", "InventoryOut", "InventoryRowOut", "LedgerOut", "LedgerEntryOut",
               "AdjustmentOut", "TransferOut", "TransfersOut", "SupplierOut", "SuppliersOut", "SupplierPriceOut",
               "OfferOut", "BranchOut"}
    assert private <= set(schemas)
    for method, template, declared in routes:
        if declared.permission not in (perms.DISCOVERY, perms.PUBLIC, perms.SELF):
            continue
        operation = spec["paths"][template][method.lower()]
        reachable: set = set()
        _spec_properties(spec, operation.get("responses", {}), reachable, set())
        assert not reachable & private, f"{method} {template} can return {sorted(reachable & private)}"


def test_ac_c9_6_schema_no_customer_response_model_carries_the_shops_stock_or_supplier_data():
    spec = app.openapi()
    checked, problems = 0, []
    for method, template, declared in perms.route_declarations(app):
        if declared.permission != perms.SELF:
            continue
        names = _response_properties(spec, method, template)
        forbidden = names & SELF_FORBIDDEN
        if forbidden:
            problems.append(f"{method} {template}: {sorted(forbidden)}")
        checked += 1
    assert problems == []
    assert checked >= 20


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def world(client, db_session):
    w = build_world(client, "dis")
    ok(client.patch(f"{API}/shops/{w['a']}/handle", json={"handle": HANDLE}, headers=auth(w["owner"])))
    w["item"] = create_item(client, w["owner"], w["a"], "Disclosure unga", price_cents=20000, stock_qty=STOCK_LEVEL,
                            low_stock_threshold=THRESHOLD)["id"]
    shirt = create_item(client, w["owner"], w["a"], "Disclosure shirt", price_cents=90000, publish=False)
    shirt = add_variant(client, w["owner"], w["a"], shirt["id"], "M", price_cents=90000, stock_qty=STOCK_LEVEL,
                        sku=SKU)
    ok(client.post(f"{API}/shops/{w['a']}/catalogue/items/{shirt['id']}/publish", headers=auth(w["owner"])))
    w["shirt"], w["variant"] = shirt["id"], shirt["variants"][0]["id"]
    supplier = ok(client.post(f"{API}/businesses/{w['business_id']}/suppliers", headers=auth(w["owner"]), json={
        "name": SUPPLIER_NAME, "contact_name": SUPPLIER_CONTACT, "phone": SUPPLIER_PHONE}), 201)
    ok(client.put(f"{API}/businesses/{w['business_id']}/suppliers/{supplier['id']}/prices", headers=auth(w["owner"]),
                  json={"listing_id": w["item"], "cost_cents": COST}))
    adjust(client, w["owner"], w["a"], w["item"], delta=1, reason="received", supplier_id=supplier["id"])
    # sales: a shop order of two lines, and a legacy order settled
    basket_put(client, w["customer"], w["a"], w["item"], 3)
    basket_put(client, w["customer"], w["a"], w["shirt"], 2, w["variant"])
    w["order"] = checkout(client, w["customer"], w["a"]).json()["id"]
    legacy = ok(client.post(f"{API}/orders", json={"listing_id": w["item"]},
                            headers={**auth(w["customer"]), **idem("dis-open")}), 201)
    ok(client.post(f"{API}/orders/{legacy['id']}/settle", headers={**auth(w["customer"]), **idem("dis-settle")}))
    w["seller_id"] = db_session.query(Listing.seller_id).filter(Listing.id == w["item"]).scalar()
    db_session.rollback()
    # a visitor's own customer records in this shop (a save, a basket, an order)
    v = w["outsider"]
    assert client.post(f"{API}/listings/{w['item']}/save", headers=auth(v)).status_code == 200
    basket_put(client, v, w["a"], w["item"], 1)
    w["visitor_order"] = checkout(client, v, w["a"]).json()["id"]
    basket_put(client, v, w["a"], w["shirt"], 1, w["variant"])
    return w


def _private_values() -> list[str]:
    return [SUPPLIER_NAME, SUPPLIER_CONTACT, SUPPLIER_PHONE, SKU]


def _numbers(value) -> set:
    out = set()
    if isinstance(value, dict):
        for v in value.values():
            out |= _numbers(v)
    elif isinstance(value, list):
        for v in value:
            out |= _numbers(v)
    elif isinstance(value, int) and not isinstance(value, bool):
        out.add(value)
    return out


def _stock_numbers(db_session) -> set:
    """The stock quantities and thresholds the shop holds right now (they move with every sale)."""
    from PE.commerce.models.operations import ListingVariant
    out = {THRESHOLD, COST}
    out |= {q for (q,) in db_session.query(Listing.stock_qty)}
    out |= {q for (q,) in db_session.query(ListingVariant.stock_qty)}
    db_session.rollback()
    return {n for n in out if n > 1000}                       # the distinctive ones (never a price or a small count)


def test_ac_c9_6_live_no_public_response_carries_stock_supplier_or_sales(client, world, db_session):
    w = world
    stock = _stock_numbers(db_session)
    assert len(stock) >= 4
    values = {"shop_id": w["a"], "listing_id": w["item"], "seller_id": w["seller_id"], "handle": HANDLE}
    problems, with_data = [], 0
    responses = sweep_discovery(client, w["outsider"], values, sweep_queries("unga", HANDLE))
    for template, response in sorted(responses.items()):
        where = f"{template} -> {response.status_code}"
        if template in WEESSTOCK and response.status_code == 404:
            continue                                          # the seller did not consent: nothing is published
        if response.status_code != 200:
            problems.append(f"{where}: {response.text[:160]}")
            continue
        body = response.json()
        keys = json_keys(body)
        forbidden = keys & (STOCK | SUPPLIER | LEDGER)
        if template not in WEESSTOCK:
            forbidden |= keys & SALES
        if forbidden:
            problems.append(f"{where}: field(s) {sorted(forbidden)}")
        for value in _private_values():
            if value in response.text:
                problems.append(f"{where}: carries {value!r}")
        leaked = _numbers(body) & stock
        if leaked:
            problems.append(f"{where}: carries a stock / threshold / cost number {sorted(leaked)}")
        if "Disclosure" in response.text:
            with_data += 1
    assert problems == []
    assert with_data >= 6                                     # feed, search, two storefronts, shop items, the item


def test_ac_c9_6_live_no_customer_response_carries_the_shops_stock_or_supplier_data(client, world, db_session):
    """Every customer (``self``) GET, called by a customer of the shop: its own basket, orders and saves — and
    nothing of the shop's stock, ledger or suppliers."""
    w = world
    stock = _stock_numbers(db_session)
    v = w["outsider"]
    values = {"shop_id": w["a"], "shop_order_id": w["visitor_order"]}
    reads = [(m, t) for m, t, d in perms.route_declarations(app) if d.permission == perms.SELF and m == "GET"]
    assert len(reads) >= 6
    problems, seen = [], 0
    for method, template in reads:
        if any(p not in values for p in re.findall(r"{(\w+)}", template)):
            continue                                          # (an invitation / approval id: not a shop record)
        if template.endswith("/shop-orders/{shop_order_id}/receipt"):
            continue      # M10 / WP-C10: this order is unpaid — it has no receipt (404 by design; the paid case
                          # and what a customer's receipt carries: tests/test_financial_permissions.py)
        url = template
        for name, value in values.items():
            url = url.replace("{" + name + "}", value)
        response = client.get(url, headers=auth(v))
        where = f"{template} -> {response.status_code}"
        if response.status_code != 200:
            problems.append(f"{where}: {response.text[:160]}")
            continue
        body = response.json()
        forbidden = json_keys(body) & SELF_FORBIDDEN
        if forbidden:
            problems.append(f"{where}: field(s) {sorted(forbidden)}")
        problems += [f"{where}: carries {value!r}" for value in _private_values() if value in response.text]
        leaked = _numbers(body) & stock
        if leaked:
            problems.append(f"{where}: carries a stock / threshold / cost number {sorted(leaked)}")
        seen += 1
    assert problems == []
    assert seen >= 5
    # the customer DOES get its own data
    basket = ok(client.get(f"{API}/shops/{w['a']}/basket", headers=auth(v)))
    assert basket["lines"][0]["quantity"] == 1 and basket["lines"][0]["available"] is True
    order = ok(client.get(f"{API}/me/shop-orders/{w['visitor_order']}", headers=auth(v)))
    assert order["lines"][0]["quantity"] == 1 and order["total_cents"] == 20000


def test_me_saves_no_longer_carries_another_sellers_stock_levels(client, world):
    """The WP-C8 finding, closed: a saved listing is shown to its BUYER with availability as a boolean — not with the
    seller's stock quantity, reorder threshold or ranking weight. The seller's own console still shows them."""
    w = world
    saved = ok(client.get(f"{API}/me/saves", headers=auth(w["outsider"])))["items"]
    assert [s["listing"]["id"] for s in saved] == [w["item"]]
    listing = saved[0]["listing"]
    assert not set(listing) & {"stock_qty", "low_stock_threshold", "is_low_stock", "intent_weight",
                               "catalogue_status"}
    assert listing["is_out_of_stock"] is False and listing["title"] == "Disclosure unga"
    assert {"id", "shop_id", "seller_id", "title", "price_cents", "currency", "media_urls", "is_active",
            "pricing_mode", "post_kind", "is_out_of_stock", "created_at"} <= set(listing)
    # … while the Owner's console view is unchanged (and gained the three M9 fields)
    mine = ok(client.get(f"{API}/shops/mine", headers=auth(w["owner"])))
    own = next(li for s in mine["shops"] for li in s["listings"] if li["id"] == w["item"])
    assert own["low_stock_threshold"] == THRESHOLD and own["stock_qty"] > 1000
    assert {"catalogue_status", "product_category", "has_variants"} <= set(own)


def test_private_m9_records_are_reachable_only_with_authority(client, world):
    """Counter-proof: the same private values ARE served — to the business's own people, and to nobody else."""
    w = world
    base = f"{API}/businesses/{w['business_id']}/suppliers"
    assert SUPPLIER_NAME in client.get(base, headers=auth(w["owner"])).text
    assert SKU in client.get(f"{API}/shops/{w['a']}/inventory", headers=auth(w["manager_a"])).text
    for who in (w["outsider"], w["customer"]):
        for path in (base, f"{API}/shops/{w['a']}/inventory", f"{API}/shops/{w['a']}/inventory/ledger",
                     f"{API}/shops/{w['a']}/inventory/transfers", f"{API}/shops/{w['a']}/catalogue",
                     f"{API}/shops/{w['a']}/offers", f"{API}/shops/{w['a']}/baskets",
                     f"{API}/shops/{w['a']}/shop-orders", f"{API}/shops/{w['a']}/branch"):
            r = client.get(path, headers=auth(who))
            assert r.status_code == 404 and r.json()["detail"] == {"code": "not-found"}, (who, path)
