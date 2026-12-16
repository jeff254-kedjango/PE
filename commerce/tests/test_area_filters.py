"""M11 / WP-C11 — AC-C11-3: shop-category × neighbourhood ("butchers in Kilimani"), product-category and combined
filters return EXACTLY the fixture's matching shops / products; official wards are UNAVAILABLE (not zero); street
exploration orders the shops along a supplied centreline.

The neighbourhoods are the existing Commerce rectangles (services/reverse_geocode.py) — development / reverse-geocode
areas, never official wards. SYNTHETIC TEST FIXTURE: tests/discovery_support.py.
"""
import pytest

from PE.commerce.main import app

from .discovery_support import CBD, KILIMANI, STREET_LINE, build_market, get
from .operations_support import ok, ops_client


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def market(request, client, db_session):
    return build_market(client, db_session, request)


def _ids(body, key="shops"):
    return {c["shop_id"] for c in body[key]}


def test_ac_c11_3_butchers_in_kilimani(client, market):
    s = market["shops"]
    body = ok(get(client, "/discovery/shops", shop_category="butchery", neighbourhood="kilimani", limit=50))
    # exactly the three Kilimani butcheries (one in WSP_ONE, two in WSP_THREE) — not the Westlands branch, not the
    # CBD butchery, not the shop without a point, not the bakery next door
    assert _ids(body) == {s["m1"], s["m3a"], s["m3b"]}
    assert all(c["neighbourhood"]["slug"] == "kilimani" for c in body["shops"])
    assert "not an official ward" in body["neighbourhood_basis"]


def test_ac_c11_3_shop_category_alone_and_neighbourhood_alone(client, market):
    s = market["shops"]
    butchers = _ids(ok(get(client, "/discovery/shops", shop_category="butchery", limit=50)))
    assert butchers == {s["m1"], s["m3a"], s["m3b"], s["m80"], s["m81"], s["m82"], s["mw"], s["mnone"], s["pcbd"]}
    kilimani = _ids(ok(get(client, "/discovery/shops", neighbourhood="kilimani", limit=50)))
    assert kilimani == {s["m1"], s["m3a"], s["m3b"], s["b3"]}


def test_ac_c11_3_product_category_and_combined(client, market):
    s = market["shops"]
    # shops with a PUBLISHED, IN-STOCK item of the category: the draft and the sold-out item do not count
    meat = _ids(ok(get(client, "/discovery/shops", product_category="meat-fish", limit=50)))
    assert meat == {s["m1"], s["mw"]}
    assert _ids(ok(get(client, "/discovery/shops", product_category="meat-fish", neighbourhood="kilimani"))) == {s["m1"]}
    assert _ids(ok(get(client, "/discovery/shops", product_category="health", shop_category="butchery"))) == {s["pcbd"]}
    assert _ids(ok(get(client, "/discovery/shops", product_category="health", shop_category="pharmacy"))) == set()
    # products: the same filters
    products = ok(get(client, "/discovery/products", product_category="meat-fish", limit=50))["products"]
    assert {p["id"] for p in products} == {market["steak"], market["mince"]}
    kil = ok(get(client, "/discovery/products", product_category="meat-fish", neighbourhood="kilimani"))["products"]
    assert [p["id"] for p in kil] == [market["steak"]]
    assert kil[0]["shop"]["shop_id"] == s["m1"] and kil[0]["in_stock"] is True
    bakery = ok(get(client, "/discovery/products", shop_category="bakery"))["products"]
    assert [p["title"] for p in bakery] == ["Sourdough loaf"]
    found = ok(get(client, "/discovery/products", q="sourdough"))["products"]
    assert [p["id"] for p in found] == [market["bread"]]


def test_unknown_filters_are_refused_not_ignored(client, market):
    for params, code in (({"shop_category": "casino"}, "shop-category-unknown"),
                         ({"product_category": "weapons"}, "product-category-unknown"),
                         ({"neighbourhood": "atlantis"}, "neighbourhood-unknown"),
                         ({"bbox": "1,2,3"}, "bbox-invalid"),
                         ({"bbox": "36.0,-2.0,37.5,-0.5"}, "bbox-too-large")):
        r = get(client, "/discovery/shops", **params)
        assert r.status_code == 422 and r.json()["detail"]["code"] == code, (params, r.text)


def test_official_ward_filter_is_unavailable_not_zero(client, market):
    for path in ("/discovery/shops", "/discovery/products"):
        r = get(client, path, ward="Kilimani")
        assert r.status_code == 409 and r.json()["detail"]["code"] == "ward-boundaries-unavailable"
    areas = ok(get(client, "/discovery/neighbourhoods"))
    assert areas["wards"]["available"] is False and "unavailable is not zero" in areas["wards"]["reason"]
    assert {"slug": "kilimani", "name": "Kilimani"} in areas["neighbourhoods"]
    assert "not an official ward" in areas["neighbourhood_basis"]


def test_bbox_filter(client, market):
    s = market["shops"]
    lat, lng = CBD
    body = ok(get(client, "/discovery/shops", bbox=f"{lng - 0.001},{lat - 0.001},{lng + 0.001},{lat + 0.001}",
                  limit=50))
    assert _ids(body) == {s[k] for k in ("m80", "m81", "m82", "b80", "b81", "p8", "p8b", "p8c", "pcbd", "pconf")}


def test_pagination_is_complete_and_disjoint(client, market):
    seen, cursor = [], None
    while True:
        params = {"limit": 4}
        if cursor:
            params["cursor"] = cursor
        body = ok(get(client, "/discovery/shops", **params))
        seen += [c["shop_id"] for c in body["shops"]]
        cursor = body["next_cursor"]
        if not cursor:
            break
    assert len(seen) == len(set(seen)) == len(market["shops"])


def test_street_exploration_orders_shops_along_the_line(client, market):
    s = market["shops"]
    # a street through the two Kilimani points (KILIMANI on its first leg, KILIMANI_2 on its third)
    body = ok(get(client, "/discovery/street", line=STREET_LINE, width_m=100))
    order = [c["shop_id"] for c in body["shops"]]
    assert set(order) == {s["m1"], s["m3a"], s["m3b"], s["b3"]}
    assert order[0] == s["m1"]                              # the western one first
    alongs = [c["street"]["along_m"] for c in body["shops"]]
    assert alongs == sorted(alongs) and all(c["street"]["offset_m"] <= 100 for c in body["shops"])
    assert body["street"]["basis"] == "client_supplied_centreline" and body["street"]["points"] == 4
    # combined with a shop category; an unlinked shop is found the same way as a linked one
    bakes = ok(get(client, "/discovery/street", line=STREET_LINE, width_m=100,
                   shop_category="bakery"))
    assert [c["shop_id"] for c in bakes["shops"]] == [s["b3"]]
    west = ok(get(client, "/discovery/street", line="36.8000,-1.2600;36.8100,-1.2600", width_m=50))
    assert [c["shop_id"] for c in west["shops"]] == [s["mw"]] and west["shops"][0]["building"] is None
    # a narrow corridor that misses them: nothing
    assert ok(get(client, "/discovery/street", line=f"36.7800,{KILIMANI[0] - 0.01};36.7950,{KILIMANI[0] - 0.01}",
                  width_m=20))["shops"] == []


def test_street_input_is_bounded(client, market):
    for params, code in (({"line": "36.78,-1.29"}, "line-invalid"),
                         ({"line": "x,y;1,2"}, "line-invalid"),
                         ({"line": "36.70,-1.29;36.80,-1.29"}, "line-too-long"),
                         ({"line": "36.780,-1.29;36.781,-1.29", "width_m": 500}, "width-invalid")):
        r = get(client, "/discovery/street", **params)
        assert r.status_code == 422 and r.json()["detail"]["code"] == code, (params, r.text)
