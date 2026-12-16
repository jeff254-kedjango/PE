"""M11 / WP-C11 — the public discovery contract ``pe-commerce-discovery/1`` (AC-C11-1, AC-C11-2, the building rule,
linked vs unlinked shops, verified ratings only, comparison, the contract document).

SYNTHETIC TEST FIXTURE (tests/discovery_support.py): made-up businesses, shops and canonical-form building identities
in a disposable test database. Runs on SQLite and — in the PostgreSQL pass — as the restricted runtime role
(commerce_app) under the real row-level security policies (every request binds its principal; no shop context).
"""
import pytest

from PE.commerce.main import app
from PE.commerce.services import discovery

from .discovery_support import (
    KILIMANI, WSP_EIGHT, WSP_EMPTY, WSP_ONE, WSP_REVIEW, WSP_THREE, build_market, by_id, drop_provenance, get,
    place_simulated, record_synthetic,
)
from .governance_support import API, auth
from .operations_support import basket_put, checkout, ok, ops_client

FORMAT = "pe-commerce-discovery/1"


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def market(request, client, db_session):
    return build_market(client, db_session, request)


def _buildings(client, *wsp_ids):
    body = ok(get(client, "/discovery/buildings", wsp_id=list(wsp_ids)))
    assert body["format"] == FORMAT and body["building_rule"] == "linked_by_twin_reference_only"
    return {b["wsp_id"]: b["shops"] for b in body["buildings"]}, body


def test_synthetic_identities_are_canonical_form():
    from PE.commerce.services.building_identity import is_canonical_wsp_id
    assert all(is_canonical_wsp_id(w) for w in (WSP_ONE, WSP_THREE, WSP_EIGHT, WSP_EMPTY, WSP_REVIEW))


# ----------------------------- AC-C11-1: one marker per building, exactly N separate cards -----------------------------

def test_ac_c11_1_a_building_with_n_eligible_shops_answers_exactly_n_separate_cards(client, market):
    got, body = _buildings(client, WSP_ONE, WSP_THREE, WSP_EIGHT, WSP_EMPTY)
    assert body["truncated"] is False
    # one entry per building that has shops (the marker), none for the building without
    assert set(got) == {WSP_ONE, WSP_THREE, WSP_EIGHT}
    assert [len(got[w]) for w in (WSP_ONE, WSP_THREE, WSP_EIGHT)] == [1, 3, 8]
    assert {c["shop_id"] for c in got[WSP_ONE]} == set(market["one"])
    assert {c["shop_id"] for c in got[WSP_THREE]} == set(market["three"])
    assert {c["shop_id"] for c in got[WSP_EIGHT]} == set(market["eight"])
    # every card is its own shop with its own business: never collapsed by building
    for wsp, cards in got.items():
        assert len({c["shop_id"] for c in cards}) == len(cards)
        assert all(c["building"]["wsp_id"] == wsp for c in cards)
    assert {c["business_id"] for c in got[WSP_THREE]} == {market["meats"], market["bakes"]}
    assert {c["business_id"] for c in got[WSP_EIGHT]} == {market["meats"], market["bakes"], market["pharma"]}
    assert {c["trading_name"] for c in got[WSP_EIGHT]} == {"Kilimani Meats", "Kilimani Bakes", "CBD Pharma"}
    # published location details ride along
    floors = {c["name"]: (c["building"]["floor"], c["building"]["unit"]) for c in got[WSP_THREE]}
    assert floors["Meats Three A"] == ("G", "1") and floors["Meats Three B"] == ("1", "7")


def test_ac_c11_1_a_building_with_none_answers_nothing_and_an_empty_building_is_not_an_error(client, market):
    got, body = _buildings(client, WSP_EMPTY)
    assert got == {} and body["buildings"] == []


def test_building_rule_only_linked_shops_never_conflict_review_unmapped_or_proximity(client, market, db_session):
    s = market["shops"]
    got, _ = _buildings(client, WSP_ONE, WSP_THREE, WSP_EIGHT, WSP_REVIEW)
    in_buildings = {c["shop_id"] for cards in got.values() for c in cards}
    # the shop the twin answered 'conflict' holds WSP_REVIEW as its stored reference — and is in NO building
    assert WSP_REVIEW not in got and s["pconf"] not in in_buildings
    # shops at the SAME point as the WSP_EIGHT shops but never linked are not placed there (no proximity)
    assert s["pcbd"] not in in_buildings
    # unlinked / unmapped shops are in no building
    assert s["mw"] not in in_buildings and s["mnone"] not in in_buildings
    # a shop the twin linked but whose owner then removed the point: out of the building at once
    ok(client.patch(f"{API}/shops/{s['m3b']}/location", json={"unmapped": True}, headers=auth(market["own1"])))
    got, _ = _buildings(client, WSP_THREE)
    assert {c["shop_id"] for c in got[WSP_THREE]} == {s["m3a"], s["b3"]}


def test_buildings_refuses_non_canonical_or_too_many_identities(client, market):
    r = get(client, "/discovery/buildings", wsp_id=["building-7"])
    assert r.status_code == 422 and r.json()["detail"]["code"] == "wsp-id-not-canonical"
    too_many = [f"wsp:building:01J0C11TEST00000000000{n:04d}" for n in range(51)]
    r = get(client, "/discovery/buildings", wsp_id=too_many)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "wsp-id-count"


def test_buildings_of_a_suspended_business_are_not_discoverable(client, market, db_session):
    from PE.commerce.models.business import Business
    biz = db_session.get(Business, market["pharma"])
    biz.status = "suspended"
    db_session.commit()
    got, _ = _buildings(client, WSP_EIGHT)
    assert len(got[WSP_EIGHT]) == 5 and market["pharma"] not in {c["business_id"] for c in got[WSP_EIGHT]}
    r = get(client, f"/discovery/shops/{market['shops']['p8']}")
    assert r.status_code == 404


# ----------------------------- unlinked shops: discoverable, never under a building -----------------------------

def test_unlinked_shops_stay_discoverable_with_their_own_point_only(client, market):
    s = market["shops"]
    cards = by_id(ok(get(client, "/discovery/shops", limit=50))["shops"])
    # every shop of an active business is a card — linked, unlinked, unmapped and disputed alike
    assert set(s.values()) <= set(cards)
    west = cards[s["mw"]]
    assert west["building"] is None
    assert west["location"] == {"status": "mapped", "lat": -1.26, "lng": 36.805, "basis": "shop_published_point"}
    assert west["neighbourhood"] == {"slug": "westlands", "name": "Westlands"}
    nowhere = cards[s["mnone"]]
    assert nowhere["building"] is None and nowhere["neighbourhood"] is None
    assert nowhere["location"] == {"status": "unmapped", "lat": None, "lng": None, "basis": "shop_published_point"}
    disputed = cards[s["pconf"]]
    assert disputed["building"] is None                  # a conflict is never presented as the shop's building
    linked = cards[s["m1"]]
    assert linked["building"]["wsp_id"] == WSP_ONE


def test_one_business_with_branches_in_many_buildings(client, market):
    cards = ok(get(client, "/discovery/shops", limit=50))["shops"]
    meats = [c for c in cards if c["business_id"] == market["meats"]]
    assert len(meats) == 8
    assert {c["building"]["wsp_id"] for c in meats if c["building"]} == {WSP_ONE, WSP_THREE, WSP_EIGHT}
    assert sum(1 for c in meats if c["building"] is None) == 2


# ----------------------------- ratings: the existing verified mechanism, genuine only -----------------------------

def test_cards_carry_the_verified_rating_without_synthetic_demo_reviews(client, market):
    card = ok(get(client, f"/discovery/shops/{market['shops']['m1']}"))["shop"]
    # the two genuine verified purchases (5, 4) — the demo-seeder review (1) is not counted
    assert card["rating"] == {"average": 4.5, "count": 2, "available": True, "basis": "verified_purchase",
                              "scope": "seller"}
    # the existing seller rating counts all three (the mechanism itself is unchanged)
    legacy = ok(get(client, f"/shops/{market['shops']['m1']}/profile"))
    assert legacy["review_count"] == 3
    other = ok(get(client, f"/discovery/shops/{market['shops']['p8']}"))["shop"]
    assert other["rating"] == {"average": None, "count": 0, "available": True, "basis": "verified_purchase",
                               "scope": "seller"}


def _review_of(db_session, order_id):
    from PE.commerce.models.review import Review
    r = db_session.query(Review).filter(Review.order_id == order_id).one()
    out = {"id": r.id, "order_id": r.order_id, "account": r.reviewer_uuid, "listing": r.listing_id}
    db_session.rollback()
    return out


@pytest.mark.parametrize("kind", ["review", "order", "account", "listing", "shop"])
def test_a_review_resting_on_any_synthetic_record_is_not_counted_durable_provenance(request, client, market,
                                                                                     db_session, kind):
    """The source of truth is synthetic_provenance (the seeder's durable record), not a reviewer-name prefix: the
    genuine-looking review by c11-buyer (rating 5) stops counting when its review / order / reviewer account / listing
    / shop is recorded as development-generated. Nothing is deleted; one review per settled order still holds."""
    from PE.commerce.models.review import Review
    first = _review_of(db_session, market["steak_orders"][0])
    ref = {"review": first["id"], "order": first["order_id"], "account": first["account"],
           "listing": first["listing"], "shop": market["shops"]["m1"]}[kind]
    record_synthetic(request, db_session, kind, ref)
    card = ok(get(client, f"/discovery/shops/{market['shops']['m1']}"))["shop"]
    if kind in ("listing", "shop"):          # every review of the steak rests on that listing / shop
        assert card["rating"] == {"average": None, "count": 0, "available": True, "basis": "verified_purchase",
                                  "scope": "seller"}
    else:                                    # only buyer2's genuine review (4) is left
        assert card["rating"]["average"] == 4.0 and card["rating"]["count"] == 1
    assert db_session.query(Review).count() == 3          # historical (synthetic) reviews are not deleted
    db_session.rollback()
    # one review per settled order: a second review of the same order is still refused
    r = client.post(f"{API}/orders/{market['steak_orders'][0]}/review", json={"rating": 5}, headers=auth(market["buyer"]))
    assert r.status_code == 409, r.text


def test_ratings_are_unavailable_never_computed_when_the_provenance_cannot_be_read(request, client, market,
                                                                                   db_session):
    """Fail safe: without a readable synthetic_provenance, no average and no count are published (available=false) —
    an unknown-provenance review is never counted, and 'no ratings yet' is never claimed either."""
    drop_provenance(request, db_session)
    for path in (f"/discovery/shops/{market['shops']['m1']}", f"/discovery/shops/{market['shops']['p8']}"):
        card = ok(get(client, path))["shop"]
        assert card["rating"] == {"average": None, "count": None, "available": False, "basis": "verified_purchase",
                                  "scope": "seller"}
    # the rest of the answer is unaffected (the failed provenance read does not abort the request)
    page = ok(get(client, "/discovery/shops", limit=50))
    assert page["shops"] and all(c["rating"]["available"] is False for c in page["shops"])
    prods = ok(get(client, "/discovery/products", q="steak"))["products"]
    assert prods and prods[0]["shop"]["rating"]["available"] is False


# ----------------------------- AC-C11-2: card → profile / catalogue → basket → order -----------------------------

def test_ac_c11_2_a_card_opens_the_shop_its_catalogue_and_an_order_is_placed_by_the_existing_path(client, market,
                                                                                                  db_session):
    got, _ = _buildings(client, WSP_ONE)
    (card,) = got[WSP_ONE]
    shop_id = card["shop_id"]
    detail = ok(get(client, f"/discovery/shops/{shop_id}"))["shop"]
    assert detail["shop_id"] == shop_id and detail["hours"]["state"] in ("open", "closed", "unknown")
    assert set(detail["fulfilment"]) == {"collection_offered", "delivery_offered"}
    items = ok(get(client, f"/shops/{shop_id}/items"))["items"]          # the existing public catalogue
    assert [i["title"] for i in items] == ["Sirloin steak"]
    item = items[0]
    customer = "c11-customer"
    basket_put(client, customer, shop_id, item["id"], 2)
    order = ok(checkout(client, customer, shop_id), 201)
    assert order["shop_id"] == shop_id
    mine = ok(client.get(f"{API}/me/shop-orders", headers=auth(customer)))
    assert [o["id"] for o in mine["items"]] == [order["id"]]
    # discovery itself wrote nothing: no payment, settlement or receipt came from it
    from PE.commerce.models.receipt import Receipt
    from PE.commerce.models.order import Order
    db_session.rollback()
    assert db_session.query(Order).filter(Order.buyer_uuid == customer).count() == 0
    assert db_session.query(Receipt).filter(Receipt.buyer_uuid == customer).count() == 0


def test_discovery_routes_are_reads_only():
    from PE.commerce.core import permissions as perms
    routes = [(m, t) for m, t, d in perms.route_declarations(app) if t.startswith("/api/v1/discovery")]
    assert len(routes) == 9           # the 8 contract routes + the development-only simulated placements
    assert {m for m, _t in routes} == {"GET"}
    for m, t, d in perms.route_declarations(app):
        if t.startswith("/api/v1/discovery"):
            assert d.permission == perms.DISCOVERY, t


def test_discovery_needs_a_signed_in_person_and_no_shop_context(client, market):
    r = client.get(f"{API}/discovery/shops")
    assert r.status_code in (401, 403)
    # a person who owns nothing and is a member of nothing reads every route
    assert get(client, "/discovery/shops", who="c11-nobody").status_code == 200


# ----------------------------- comparison -----------------------------

def test_comparison_side_by_side_public_catalogue_only(client, market):
    s = market["shops"]
    body = ok(get(client, f"/discovery/compare/{s['m1']}", **{"with": [s["b3"], s["pcbd"]]}))
    assert body["format"] == FORMAT
    assert [c["shop_id"] for c in body["shops"]] == [s["m1"], s["b3"], s["pcbd"]]
    m1 = body["shops"][0]
    # the published, in-stock catalogue only: the draft is not counted
    assert m1["catalogue"] == {"published_items": 1, "product_categories": ["meat-fish"],
                               "price_range_cents": {"min": 12345, "max": 12345}, "currency": "KES"}
    assert body["shops"][1]["catalogue"]["product_categories"] == ["bakery-goods"]
    # an unlinked shop compares like any other (no building)
    assert body["shops"][2]["building"] is None
    r = get(client, f"/discovery/compare/{s['m1']}", **{"with": ["no-such-shop"]})
    assert r.status_code == 404
    r = get(client, f"/discovery/compare/{s['m1']}", **{"with": [s["b3"], s["pcbd"], s["mw"], s["p8"]]})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "compare-count"


# ----------------------------- the contract document -----------------------------

def test_the_contract_summary_and_its_document(client):
    body = ok(get(client, "/discovery/contract"))
    assert body["format"] == FORMAT and body["wards"]["available"] is False
    assert "OD-39" in body["scope"] and "third-party" in body["scope"]
    from pathlib import Path
    doc = (Path(__file__).resolve().parents[2] / discovery.CONTRACT_DOC).read_text(encoding="utf-8")
    assert FORMAT in doc
    for route in body["routes"]:
        assert route.split(" ", 1)[1] in doc, route


# ----------------------------- least privilege: the read scope -----------------------------

def _token(sub: str, scopes):
    from datetime import datetime, timedelta, timezone

    import jwt

    from .governance_support import _KEYS
    claims = {"sub": sub, "role": "user", "scope": "commerce_trade", "scopes": scopes,
              "exp": datetime.now(timezone.utc) + timedelta(minutes=2)}
    return {"Authorization": "Bearer " + jwt.encode(claims, (_KEYS / "insar_jwt_private.pem").read_text(),
                                                    algorithm="RS256")}


def test_every_discovery_route_requires_the_read_scope_and_nothing_more(client, market):
    """The token Weespas mints for the Twin's discovery door carries ONLY read:feed — enough for every discovery read;
    a commerce token without it (e.g. another purpose's least-privilege token) is refused 403."""
    s = market["shops"]
    paths = [("/discovery/contract", {}), ("/discovery/neighbourhoods", {}), ("/discovery/shops", {}),
             (f"/discovery/shops/{s['m1']}", {}), ("/discovery/products", {}),
             ("/discovery/buildings", {"wsp_id": WSP_ONE}),
             ("/discovery/street", {"line": "36.7800,-1.2900;36.7870,-1.2900"}), (f"/discovery/compare/{s['m1']}", {})]
    for path, params in paths:
        assert client.get(f"{API}{path}", params=params, headers=_token("c11-reader", ["read:feed"])).status_code == 200, path
        r = client.get(f"{API}{path}", params=params, headers=_token("c11-reader", ["resolve:shop-owner"]))
        assert r.status_code == 403, (path, r.status_code)


# ----------------------------- one shop's catalogue (the Twin workbench) -----------------------------

def test_products_of_one_shop_are_its_published_in_stock_items_only(client, market):
    s = market["shops"]
    items = ok(get(client, "/discovery/products", shop_id=s["m1"], limit=50))["products"]
    assert [i["id"] for i in items] == [market["steak"]]                  # not the draft, not other shops
    assert ok(get(client, "/discovery/products", shop_id=s["m3a"]))["products"] == []     # sold out → not listed


# ----------------------------- development-only simulated placements -----------------------------

def test_dev_placements_are_refused_unless_development_and_enabled(request, client, market, db_session, monkeypatch):
    from types import SimpleNamespace

    from PE.commerce.routers import discovery as discovery_router
    place_simulated(request, db_session, market["shops"]["mw"], KILIMANI[0] + 0.001, KILIMANI[1] + 0.001)
    bbox = {"bbox": f"{KILIMANI[1] - 0.01},{KILIMANI[0] - 0.01},{KILIMANI[1] + 0.01},{KILIMANI[0] + 0.01}"}
    monkeypatch.delenv("COMMERCE_DISCOVERY_DEV_PLACEMENTS", raising=False)
    assert get(client, "/discovery/dev/placements", **bbox).status_code == 404          # not enabled
    monkeypatch.setenv("COMMERCE_DISCOVERY_DEV_PLACEMENTS", "1")
    # never in production, whatever the flag says (the route's own gate; the rest of the production configuration —
    # e.g. the database assertion every production request needs — is not what this proves)
    real = discovery_router.settings
    monkeypatch.setattr(discovery_router, "settings", SimpleNamespace(is_production=lambda: True))
    assert discovery_router.dev_placements_enabled() is False
    assert get(client, "/discovery/dev/placements", **bbox).status_code == 404
    monkeypatch.setattr(discovery_router, "settings", real)
    body = ok(get(client, "/discovery/dev/placements", **bbox))
    assert body["simulated"] is True and body["label"] == "simulated_development_placement"
    assert "simulated development placement" in body["statement"]
    assert [(p["shop_id"], p["label"]) for p in body["placements"]] == [(market["shops"]["mw"],
                                                                         "simulated_development_placement")]
    assert set(body["placements"][0]) == {"shop_id", "name", "lat", "lng", "county_code", "label"}  # no candidate id
    # a simulated placement is never a building link: the shop stays unlinked everywhere
    card = ok(get(client, f"/discovery/shops/{market['shops']['mw']}"))["shop"]
    assert card["building"] is None
    assert get(client, "/discovery/dev/placements").status_code == 422                 # a bbox is required


def test_dev_placements_unavailable_without_the_development_table(request, client, market, db_session, monkeypatch):
    monkeypatch.setenv("COMMERCE_DISCOVERY_DEV_PLACEMENTS", "1")
    from .discovery_support import drop_table
    drop_table(request, db_session, "dev_shop_placements")
    r = get(client, "/discovery/dev/placements", bbox="36.7,-1.4,36.9,-1.2")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "dev-placements-unavailable", r.text
