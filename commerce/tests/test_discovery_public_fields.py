"""M11 / WP-C11 — AC-C11-4 and OD-25: 0 private fields in any discovery response.

Three proofs over EVERY route of the contract (found by the framework's iterator — a discovery route added later is
covered or this suite fails):

  SCHEMA   the OpenAPI document: every property name reachable from each discovery route's success response is in the
           reviewed allow-list below, and none is a never-public name (plan 15 §14.2) or a WeeStock credit / finance
           name (OD-25: credit profile, limits, status, balances, exposure, sales figures).
  LIVE     a market whose Owner CONSENTED to the WeeStock market (its sales figures are public THERE — the pinned
           exception of tests/test_public_discovery_fields.py — and must not leak HERE), with a legal name, a
           registration reference, a distinctive stock level, a draft item, settled sales, reviews and a buyer: every
           discovery route — shops, one shop, products, buildings, street, comparison, neighbourhoods, contract — is
           called and no forbidden key and none of the private VALUES (legal name, registration reference, the
           revenue total, stock levels, the buyer's id, the draft's title, the WeeStock score) is in any response.
  CARDS    the building answer (popup cards), the comparison and the street answer carry exactly the card fields.

SYNTHETIC TEST FIXTURE: tests/discovery_support.py.
"""
import re

import pytest

from PE.commerce.core import permissions as perms
from PE.commerce.main import app
from PE.commerce.models.listing import Listing

from .discovery_support import (
    ITEM_PRICE, LEGAL, REGISTRATION, REVENUE, STREET_LINE, WSP_EIGHT, WSP_ONE, WSP_THREE, build_market, get,
)
from .governance_support import API, auth
from .operations_support import json_keys, ok, ops_client

PREFIX = "/api/v1/discovery"

CARD = {"shop_id", "business_id", "trading_name", "name", "shop_category", "description", "media", "avatar_url",
        "banner_url", "location", "status", "lat", "lng", "basis", "building", "wsp_id", "floor", "unit",
        "shop_number", "entrance", "wayfinding", "neighbourhood", "slug", "rating", "average", "count", "available",
        "scope",
        # 2026-12-17: synthetic provenance — whether the card is development-generated (true / false / null = unknown)
        "provenance", "development_data"}
DETAIL = CARD | {"hours", "state", "open_now", "next_change_at", "fulfilment", "collection_offered",
                 "delivery_offered"}
PRODUCT = {"id", "title", "media_urls", "item_kind", "product_category", "currency", "pricing_mode", "price_cents",
           "effective_price_cents", "offer", "in_stock", "has_variants", "variants", "attributes", "kind",
           "percent_off", "amount_off_cents", "ends_at", "shop"} | CARD
WRAPPER = {"format", "shops", "next_cursor", "neighbourhood_basis", "products", "shop", "buildings", "truncated",
           "building_rule", "street", "along_m", "offset_m", "length_m", "width_m", "points", "catalogue",
           "published_items", "product_categories", "price_range_cents", "min", "max", "neighbourhoods", "wards",
           "available", "reason",
           # the DEVELOPMENT-ONLY simulated placements (404 in production): labelled rows, no candidate / tile / run id
           "simulated", "label", "statement", "placements", "county_code"}
CONTRACT = {"document", "scope", "routes", "identities", "building_rule", "rating", "never_public", "limits",
            "provenance"}
ALLOWED = CARD | DETAIL | PRODUCT | WRAPPER | CONTRACT

# plan 15 §14.2 "Never public" — by name
NEVER_PUBLIC = {
    "stock_qty", "low_stock_threshold", "is_low_stock", "stock", "stock_level", "quantity", "on_hand", "reorder_level",
    "supplier", "suppliers", "supplier_id", "supplier_name", "supplier_price_cents", "cost_cents", "cost", "sku",
    "membership_id", "memberships", "members", "duty_profile", "invited_by", "granted_by", "role", "staff",
    "buyer_uuid", "reviewer_uuid", "viewer_uuid", "from_user_uuid", "customer", "customers", "order_id", "message",
    "body", "conversation", "session_id", "last_heartbeat_at", "last_lat", "last_lng", "viewing_listing_id",
    "registration_reference", "registration_reference_key", "legal_name", "owner_user_uuid", "user_uuid", "seller_id",
    "contact", "handle", "property_uuid",
}
# OD-25 / PRIV-SHOP-04: WeeStock credit profile, limits, status, balances, exposure, private financial figures
OD25 = {
    "score", "is_scoreable", "missing_for_score", "orders_needed", "days_needed", "components", "credit_profile",
    "credit_limit", "credit_limit_cents", "limit_cents", "credit_status", "weesstock_listed", "weesstock", "listed",
    "balance", "balance_cents", "balances", "exposure", "exposure_cents", "outstanding_cents", "revenue_cents",
    "recent_revenue_cents", "avg_order_value_cents", "revenue_trend", "settled_orders", "failed_orders",
    "fulfilment_rate", "unique_buyers", "repeat_buyers", "repeat_rate", "rating_count", "inquiries", "tenure_days",
    "series", "series_cents", "gross_cents", "commission_cents", "net_to_seller_cents", "units_sold", "sales_count",
    "orders_count", "total_sales_cents", "amount_cents", "paid_cents",
}


def _spec_properties(spec, node, seen, out):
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


def _discovery_routes():
    return [(m, t) for m, t, d in perms.route_declarations(app) if t.startswith(PREFIX)]


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def market(request, client, db_session):
    return build_market(client, db_session, request)


def test_ac_c11_4_schema_every_discovery_route_publishes_the_allow_list_only():
    spec = app.openapi()
    routes = _discovery_routes()
    assert len(routes) == 9
    for method, template in routes:
        op = spec["paths"][template][method.lower()]
        success = {c: r for c, r in op["responses"].items() if c.startswith("2")}
        props = _spec_properties(spec, success, set(), set())
        assert props, template
        assert not props & NEVER_PUBLIC, (template, sorted(props & NEVER_PUBLIC))
        assert not props & OD25, (template, sorted(props & OD25))
        assert props <= ALLOWED, (template, sorted(props - ALLOWED))


def _private_values(market, db_session, client) -> list[str]:
    stock = {str(q) for (q,) in db_session.query(Listing.stock_qty).filter(Listing.stock_qty > 1000)}
    draft = db_session.get(Listing, market["draft"]).title
    db_session.rollback()
    profile = ok(client.get(f"{API}/sellers/me/credit-profile", headers=auth(market["own1"])))
    values = [LEGAL, REGISTRATION, str(REVENUE), str(profile["revenue_cents"]), draft, market["buyer"], market["buyer2"], market["own1"],
              market["own2"], market["seller1"], market["seller2"], "demo-weesstock-buyer-c11", *stock]
    assert profile["revenue_cents"] >= REVENUE                       # the WeeStock figure exists …
    if profile.get("score") is not None:
        values.append(repr(profile["score"]))
    return values


def _calls(market):
    s = market["shops"]
    return [
        ("/contract", {}), ("/neighbourhoods", {}),
        ("/shops", {"limit": 50}), ("/shops", {"shop_category": "butchery", "neighbourhood": "kilimani"}),
        ("/shops", {"product_category": "meat-fish"}),
        (f"/shops/{s['m1']}", {}), (f"/shops/{s['mw']}", {}), (f"/shops/{s['mnone']}", {}),
        ("/products", {"limit": 50}), ("/products", {"q": "steak"}),
        ("/buildings", {"wsp_id": [WSP_ONE, WSP_THREE, WSP_EIGHT]}),
        ("/street", {"line": STREET_LINE, "width_m": 100}),
        (f"/compare/{s['m1']}", {"with": [s["b3"], s["mw"], s["pcbd"]]}),
        ("/products", {"shop_id": s["m1"]}),
        ("/dev/placements", {"bbox": "36.70,-1.35,36.90,-1.20"}),
    ]


def test_ac_c11_4_od_25_live_no_private_field_or_value_in_any_discovery_response(request, client, market, db_session,
                                                                                monkeypatch):
    # the development-only placements route is swept too (enabled here, in a development configuration)
    from .discovery_support import CBD, place_simulated
    monkeypatch.setenv("COMMERCE_DISCOVERY_DEV_PLACEMENTS", "1")
    place_simulated(request, db_session, market["shops"]["pcbd"], CBD[0], CBD[1])
    values = _private_values(market, db_session, client)
    # … and is public on the WeeStock market of the consenting seller (the pinned OD-25 exception, not discovery)
    assert get(client, "/weesstock/markets").status_code == 200
    called = set()
    problems = []
    for path, params in _calls(market):
        r = get(client, PREFIX.replace("/api/v1", "") + path, **params)
        where = f"GET {path} {params}"
        if r.status_code != 200:
            problems.append(f"{where}: {r.status_code} {r.text[:200]}")
            continue
        template = next(t for _m, t in _discovery_routes()
                        if re.fullmatch(re.sub(r"\{\w+\}", r"[^/]+", t), PREFIX + path))
        called.add(template)
        keys = json_keys(r.json())
        if keys & NEVER_PUBLIC:
            problems.append(f"{where}: never-public {sorted(keys & NEVER_PUBLIC)}")
        if keys & OD25:
            problems.append(f"{where}: OD-25 {sorted(keys & OD25)}")
        if path != "/contract" and keys - ALLOWED:
            problems.append(f"{where}: not in the allow-list {sorted(keys - ALLOWED)}")
        for v in values:
            if v and v in r.text:
                problems.append(f"{where}: carries the private value {v!r}")
    assert problems == []
    assert called == {t for _m, t in _discovery_routes()}, "every discovery route was called with data"


def test_popup_cards_comparison_and_street_carry_exactly_the_card_fields(client, market):
    s = market["shops"]
    buildings = ok(get(client, "/discovery/buildings", wsp_id=[WSP_EIGHT]))["buildings"]
    for card in buildings[0]["shops"]:
        assert set(card) == {"shop_id", "business_id", "trading_name", "name", "shop_category", "description",
                             "media", "location", "building", "neighbourhood", "rating", "provenance"}
        assert set(card["rating"]) == {"average", "count", "available", "basis", "scope"}
        assert set(card["provenance"]) == {"development_data", "basis"}
    compared = ok(get(client, f"/discovery/compare/{s['m1']}", **{"with": [s["b3"]]}))["shops"]
    for row in compared:
        assert set(row) - set(buildings[0]["shops"][0]) == {"hours", "fulfilment", "catalogue"}
        assert set(row["catalogue"]) == {"published_items", "product_categories", "price_range_cents", "currency"}
    street = ok(get(client, "/discovery/street", line=STREET_LINE, width_m=100))["shops"]
    assert street and all(set(c) - set(buildings[0]["shops"][0]) == {"street"} for c in street)


def test_products_show_availability_as_a_boolean_never_the_quantity_and_never_a_draft(client, market, db_session):
    products = ok(get(client, "/discovery/products", limit=50))["products"]
    titles = {p["title"] for p in products}
    assert "Secret draft cut" not in titles and "Sold out ribs" not in titles
    steak = next(p for p in products if p["id"] == market["steak"])
    assert steak["in_stock"] is True and steak["price_cents"] == ITEM_PRICE
    assert "stock_qty" not in steak and "quantity" not in steak
