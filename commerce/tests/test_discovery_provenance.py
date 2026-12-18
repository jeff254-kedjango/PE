"""WP-C11 (2026-12-17) — SYNTHETIC PROVENANCE end to end, Commerce side, and THE TWO-TAP RULE of discovery.

Every shop card and product card of ``pe-commerce-discovery/1`` carries ``provenance.development_data``:
``true`` (the shop / its business — for a product also its listing — is recorded in ``synthetic_provenance``),
``false`` (not recorded) or ``null`` (the provenance could not be read: unknown, never genuine).

  DEVELOPMENT tap (COMMERCE_ENV not production): development-generated shops and products are served, flagged.
  PRODUCTION tap: they are excluded from EVERY answer (lists, one shop, catalogue, buildings, street, comparison,
  product comparison) in the query itself, whatever a flag says; unreadable provenance → 503 on every route.

SYNTHETIC TEST FIXTURE (tests/discovery_support.py): made-up businesses, shops, canonical-FORM building identities,
in a disposable test database (SQLite; and — in the PostgreSQL pass — as ``commerce_app``). The provenance rows are
written as the seeder would, with the owner credential. The production tap is switched by the service's own
environment predicate (the rest of a production configuration is proven elsewhere).
"""
from types import SimpleNamespace

import pytest

from PE.commerce.main import app
from PE.commerce.routers import discovery as discovery_router
from PE.commerce.services import discovery

from .discovery_support import (
    CBD, KILIMANI, STREET_LINE, WSP_EIGHT, WSP_ONE, WSP_THREE, build_market, by_id, drop_provenance, get, place_simulated,
    record_synthetic,
)
from .operations_support import ok, ops_client


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def market(request, client, db_session):
    return build_market(client, db_session, request)


@pytest.fixture
def production(monkeypatch):
    """The PRODUCTION tap of discovery: the service's and the router's environment predicate say production."""
    def on():
        fake = SimpleNamespace(is_production=lambda: True)
        monkeypatch.setattr(discovery, "settings", fake)
        monkeypatch.setattr(discovery_router, "settings", fake)
    return on


def _shops(client, **params):
    return by_id(ok(get(client, "/discovery/shops", limit=50, **params))["shops"])


def _products(client, **params):
    return {p["id"]: p for p in ok(get(client, "/discovery/products", limit=50, **params))["products"]}


# ----------------------------- the indicator -----------------------------

def test_every_card_and_product_carries_the_provenance_indicator_false_when_nothing_is_recorded(client, market):
    s = market["shops"]
    for card in _shops(client).values():
        assert card["provenance"] == {"development_data": False, "basis": "synthetic_provenance"}
    for p in _products(client).values():
        assert p["provenance"] == {"development_data": False, "basis": "synthetic_provenance"}
        assert p["shop"]["provenance"]["development_data"] is False
    assert ok(get(client, f"/discovery/shops/{s['m1']}"))["shop"]["provenance"]["development_data"] is False
    body = ok(get(client, "/discovery/contract"))
    assert body["provenance"]["environment"] == "development" and body["provenance"]["basis"] == "synthetic_provenance"


def test_development_tap_serves_development_shops_and_products_flagged_on_every_route(request, client, market,
                                                                                    db_session):
    s = market["shops"]
    record_synthetic(request, db_session, "shop", s["m1"])                   # a development shop (linked to WSP_ONE)
    record_synthetic(request, db_session, "business", market["bakes"])       # a development BUSINESS: all its shops
    record_synthetic(request, db_session, "listing", market["pills"])        # a development listing in a genuine shop
    shops = _shops(client)
    dev = {sid for sid, c in shops.items() if c["provenance"]["development_data"] is True}
    assert dev == {s["m1"], s["b3"], s["b80"], s["b81"]}
    assert all(c["provenance"]["development_data"] is False for sid, c in shops.items() if sid not in dev)
    # one shop, the comparison, the street, the building answer: the same flag on the same shop
    assert ok(get(client, f"/discovery/shops/{s['m1']}"))["shop"]["provenance"]["development_data"] is True
    compared = by_id(ok(get(client, f"/discovery/compare/{s['m1']}", **{"with": [s["mw"], s["b3"]]}))["shops"])
    assert [compared[k]["provenance"]["development_data"] for k in (s["m1"], s["mw"], s["b3"])] == [True, False, True]
    street = by_id(ok(get(client, "/discovery/street", line=STREET_LINE, width_m=100))["shops"])
    assert street[s["m1"]]["provenance"]["development_data"] is True
    buildings = {b["wsp_id"]: by_id(b["shops"]) for b in
                 ok(get(client, "/discovery/buildings", wsp_id=[WSP_ONE, WSP_THREE, WSP_EIGHT]))["buildings"]}
    assert buildings[WSP_ONE][s["m1"]]["provenance"]["development_data"] is True
    assert {sid: c["provenance"]["development_data"] for sid, c in buildings[WSP_THREE].items()} == {
        s["m3a"]: False, s["m3b"]: False, s["b3"]: True}                       # mixed in one building, each its own
    # products: by the listing, or by the shop
    products = _products(client)
    assert products[market["steak"]]["provenance"]["development_data"] is True       # its shop is development
    assert products[market["bread"]]["provenance"]["development_data"] is True       # its business is development
    assert products[market["pills"]]["provenance"]["development_data"] is True       # the listing itself
    assert products[market["pills"]]["shop"]["provenance"]["development_data"] is False
    assert products[market["mince"]]["provenance"]["development_data"] is False


def test_unreadable_provenance_is_unknown_in_development_never_genuine(request, client, market, db_session):
    drop_provenance(request, db_session)
    for card in _shops(client).values():
        assert card["provenance"] == {"development_data": None, "basis": "synthetic_provenance"}
        assert card["rating"]["available"] is False
    assert all(p["provenance"]["development_data"] is None for p in _products(client).values())
    app.dependency_overrides.clear()


# ----------------------------- the production tap -----------------------------

def test_production_tap_excludes_development_shops_and_products_from_every_answer(request, client, market, db_session,
                                                                                production, monkeypatch):
    s = market["shops"]
    record_synthetic(request, db_session, "shop", s["m1"])
    record_synthetic(request, db_session, "business", market["bakes"])
    record_synthetic(request, db_session, "listing", market["pills"])
    place_simulated(request, db_session, s["mw"], KILIMANI[0] + 0.001, KILIMANI[1] + 0.001)
    monkeypatch.setenv("COMMERCE_DISCOVERY_DEV_PLACEMENTS", "1")          # a flag changes nothing in production
    gone = {s["m1"], s["b3"], s["b80"], s["b81"]}
    assert gone <= set(_shops(client))                                    # development tap: served
    production()
    shops = _shops(client)
    assert not gone & set(shops) and s["mw"] in shops and s["m3a"] in shops
    assert all(c["provenance"]["development_data"] is False for c in shops.values())
    # one shop / comparison: not discoverable
    assert get(client, f"/discovery/shops/{s['m1']}").status_code == 404
    assert get(client, f"/discovery/compare/{s['mw']}", **{"with": [s["m1"]]}).status_code == 404
    assert ok(get(client, f"/discovery/compare/{s['mw']}", **{"with": [s["m3a"]]}))["shops"]
    # buildings: WSP_ONE held only the development shop → absent; WSP_THREE keeps its two genuine shops
    buildings = {b["wsp_id"]: set(by_id(b["shops"])) for b in
                 ok(get(client, "/discovery/buildings", wsp_id=[WSP_ONE, WSP_THREE, WSP_EIGHT]))["buildings"]}
    assert WSP_ONE not in buildings and buildings[WSP_THREE] == {s["m3a"], s["m3b"]}
    assert not gone & buildings[WSP_EIGHT] and len(buildings[WSP_EIGHT]) == 6
    # street, products, catalogue, product-category filter, catalogue summary
    assert not gone & set(by_id(ok(get(client, "/discovery/street", line=STREET_LINE, width_m=100))["shops"]))
    products = _products(client)
    assert set(products) == {market["mince"]}                              # steak / bread / pills are development
    assert ok(get(client, "/discovery/products", shop_id=s["m1"]))["products"] == []
    assert ok(get(client, "/discovery/products", id=[market["steak"], market["mince"]]))["products"][0]["id"] == market["mince"]
    assert s["pcbd"] not in _shops(client, product_category="health")      # its only public item is a development listing
    row = ok(get(client, f"/discovery/compare/{s['pcbd']}"))["shops"][0]
    assert row["catalogue"]["published_items"] == 0
    # the development-only placements: refused whatever the flag says
    assert get(client, "/discovery/dev/placements", bbox="36.70,-1.35,36.90,-1.20").status_code == 404
    with pytest.raises(discovery.OperationError) as exc:
        discovery.dev_placements(db_session, "36.70,-1.35,36.90,-1.20")
    assert exc.value.status_code == 404
    db_session.rollback()
    assert ok(get(client, "/discovery/contract"))["provenance"]["environment"] == "production"


def test_production_tap_fails_closed_on_every_route_when_the_provenance_cannot_be_read(request, client, market,
                                                                                     db_session, production):
    s = market["shops"]
    drop_provenance(request, db_session)
    production()
    calls = [("/discovery/shops", {}), (f"/discovery/shops/{s['mw']}", {}), ("/discovery/products", {}),
             ("/discovery/buildings", {"wsp_id": [WSP_EIGHT]}), ("/discovery/street", {"line": STREET_LINE}),
             (f"/discovery/compare/{s['mw']}", {}), ("/discovery/products", {"id": [market["mince"]]})]
    for path, params in calls:
        r = get(client, path, **params)
        assert r.status_code == 503 and r.json()["detail"]["code"] == "provenance-unavailable", (path, r.text)
    app.dependency_overrides.clear()


# ----------------------------- product comparison, continued browsing -----------------------------

def test_product_comparison_by_ids_returns_exactly_the_discoverable_ones(client, market):
    ids = [market["steak"], market["bread"], market["draft"], market["empty"], "no-such-product"]
    got = ok(get(client, "/discovery/products", id=ids))["products"]
    assert {p["id"] for p in got} == {market["steak"], market["bread"]}          # never a draft, never sold out
    for p in got:
        assert p["shop"]["shop_id"] == p["shop_id"] and "stock_qty" not in p
        assert set(p["provenance"]) == {"development_data", "basis"}
    assert get(client, "/discovery/products", id=[f"x{i}" for i in range(51)]).status_code == 422


def test_pagination_walks_every_shop_and_product_once(client, market):
    seen, cursor, pages = [], None, 0
    while True:
        body = ok(get(client, "/discovery/shops", limit=4, **({"cursor": cursor} if cursor else {})))
        seen += [c["shop_id"] for c in body["shops"]]
        pages += 1
        cursor = body["next_cursor"]
        if not cursor:
            break
    assert pages >= 4 and len(seen) == len(set(seen)) == len(market["shops"])
    seen, cursor = [], None
    while True:
        body = ok(get(client, "/discovery/products", limit=1, **({"cursor": cursor} if cursor else {})))
        seen += [p["id"] for p in body["products"]]
        cursor = body["next_cursor"]
        if not cursor:
            break
    assert sorted(seen) == sorted([market["steak"], market["mince"], market["bread"], market["pills"]])


# ----------------------------- simulated placements are superseded by a link -----------------------------

def test_a_simulated_placement_is_superseded_once_the_shop_is_linked_to_a_building(request, client, market, db_session,
                                                                                 monkeypatch):
    s = market["shops"]
    monkeypatch.setenv("COMMERCE_DISCOVERY_DEV_PLACEMENTS", "1")
    place_simulated(request, db_session, s["mw"], CBD[0], CBD[1])               # unlinked: its placement is served
    place_simulated(request, db_session, s["p8"], CBD[0], CBD[1])               # LINKED to WSP_EIGHT: superseded
    body = ok(get(client, "/discovery/dev/placements", bbox="36.70,-1.35,36.90,-1.20"))
    assert [p["shop_id"] for p in body["placements"]] == [s["mw"]]
    in_eight = by_id(ok(get(client, "/discovery/buildings", wsp_id=[WSP_EIGHT]))["buildings"][0]["shops"])
    assert s["p8"] in in_eight


# ----------------------------- synthetic activity never counts as genuine -----------------------------

def test_synthetic_reviews_orders_and_accounts_never_count_in_the_verified_rating(request, client, market, db_session):
    s = market["shops"]
    before = ok(get(client, f"/discovery/shops/{s['m1']}"))["shop"]["rating"]
    assert before == {"average": 4.5, "count": 2, "available": True, "basis": "verified_purchase", "scope": "seller"}
    record_synthetic(request, db_session, "order", market["steak_orders"][0])       # a synthetic order's review
    after = ok(get(client, f"/discovery/shops/{s['m1']}"))["shop"]["rating"]
    assert (after["count"], after["available"]) == (1, True)
    record_synthetic(request, db_session, "account", market["buyer2"])              # a synthetic reviewer account
    assert ok(get(client, f"/discovery/shops/{s['m1']}"))["shop"]["rating"]["count"] == 0
    # no discovery document carries an order, sale or customer count at all
    text = get(client, "/discovery/shops", limit=50).text + get(client, "/discovery/products", limit=50).text
    for word in ("orders", "sales", "customers", "simulated_paid"):
        assert f'"{word}' not in text
