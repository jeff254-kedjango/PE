"""M7 / WP-C7 — building, business and shop location are three identities (AC-C7-1 … AC-C7-5).

    building        wsp_id       the twin's; commerce stores a reference applied from a twin result
    business        business_id  an independent commercial entity, owned by one Weespas account
    shop location   shop_id      one outlet of exactly one business, optionally in a building

Real RS256 tokens (no principal override): the owner is the token ``sub`` and nothing else, so the
owner-only rule and the cross-owner refusals are exercised end to end. Buildings are named by fixed
canonical identifiers and linked through the SAME path production uses — a twin reference result
applied by services/building_identity.py — never by writing ``wsp_id`` from a request.

Runs on SQLite and, in the second pass of ``ci/test-backend.sh commerce``, on PostgreSQL + PostGIS
as the restricted runtime role (so every write here needs no more than ``commerce_app`` has).
"""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from PE.commerce.core.database import get_db
from PE.commerce.main import app
from PE.commerce.models.business import Business, BusinessIdentityEvent
from PE.commerce.models.listing import Listing
from PE.commerce.models.seller import Seller, Shop
from PE.commerce.services import building_identity as bi
from PE.commerce.services import businesses, proximity

_KEYS = Path(__file__).resolve().parents[2] / "dev" / "keys"
_PRIVATE = (_KEYS / "insar_jwt_private.pem").read_text()

WSP_A = "wsp:building:01HZX3KQ8RM5T7V9W2Y4A6B8CD"
WSP_B = "wsp:building:01HZX3KQ8RM5T7V9W2Y4A6B8CE"
API = "/api/v1"
SELLER = ("read:feed", "create:trades")
READER = ("read:feed",)
REGISTRATION = "PVT-2024/001"
PRIVATE_VALUES = (REGISTRATION, "PVT2024001", "Alpha Holdings Limited")     # must never leave the owner


def _auth(sub, scopes=SELLER):
    token = jwt.encode({"sub": sub, "role": "user", "scope": "commerce_trade", "scopes": list(scopes),
                        "exp": datetime.now(timezone.utc) + timedelta(minutes=10)}, _PRIVATE, algorithm="RS256")
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def client(db_session):
    app.dependency_overrides.clear()

    def _override_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_db
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def _business(client, sub, **body):
    body = {"trading_name": f"{sub} trading", **body}
    r = client.post(f"{API}/businesses", json=body, headers=_auth(sub))
    assert r.status_code == 201, r.text
    return r.json()


def _shop(client, sub, name, *, business_id=None, lat=-1.29, lng=36.82, **over):
    body = {"name": name, "display_name": f"storefront {sub[-1]}", **over}      # never the owner's id
    if lat is not None:
        body.update(lat=lat, lng=lng)
    if business_id is not None:
        body["business_id"] = business_id
    r = client.post(f"{API}/shops", json=body, headers=_auth(sub))
    assert r.status_code == 201, r.text
    return r.json()


def _listing(client, sub, shop_id, title):
    r = client.post(f"{API}/shops/{shop_id}/listings", json={"title": title, "price_cents": 5000, "stock_qty": 4},
                    headers=_auth(sub))
    assert r.status_code == 201, r.text
    return r.json()


def _twin_result(entries) -> dict:
    """A ``pe-identity-reference-result/1`` exactly as the twin writes it (twin/identity/references.py),
    each entry echoing its reference's ``action`` and ``source_state``. The default state is that of a
    shop whose point never changed (revision 0); a test that moved the shop names the state itself."""
    results = [{"action": "link", "wsp_id": None, **e} for e in entries]
    for r in results:
        r.setdefault("source_state", "unmapped:0" if r["action"] == "unlink" else "mapped:0")
    doc = {"format": "pe-identity-reference-result/1", "bundle_sha256": "0" * 64, "source_id": "commerce.shop",
           "source_version": "UNKNOWN", "producer": "commerce", "dry_run": False, "replace": False,
           "references": len(results), "counts": {}, "changed": 0, "results": results}
    body = json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    doc["result_sha256"] = hashlib.sha256(body).hexdigest()
    return doc


def _link(db, links: dict) -> dict:
    """Link shops to buildings the way production does: apply a twin result."""
    return bi.apply_result(db, _twin_result(
        [{"external_id": shop_id, "status": "linked", "wsp_id": wsp_id} for shop_id, wsp_id in links.items()]))


def _by_building(client, wsp_ids, sub="a-customer"):
    r = client.post(f"{API}/shops/by-building", json={"wsp_ids": wsp_ids}, headers=_auth(sub, READER))
    assert r.status_code == 200, r.text
    return r.json()["shops"]


@pytest.fixture
def market(client, db_session):
    """ONE building (WSP_A) holding FOUR shop locations of THREE businesses of TWO owners; one of the
    businesses also has a branch in a second building (WSP_B)."""
    alpha = _business(client, "owner-1", trading_name="Alpha Butchery", legal_name="Alpha Holdings Limited",
                      registration_reference=REGISTRATION)
    bakery = _business(client, "owner-1", trading_name="Alpha Bakery")           # same owner, another business
    beta = _business(client, "owner-2", trading_name="Beta Pharmacy")
    shops = {
        "alpha_g": _shop(client, "owner-1", "Alpha Butchery — ground", business_id=alpha["business_id"],
                         floor="G", unit="3"),
        "alpha_1": _shop(client, "owner-1", "Alpha Butchery — first", business_id=alpha["business_id"],
                         floor="1", unit="12"),
        "bakery": _shop(client, "owner-1", "Alpha Bakery", business_id=bakery["business_id"], floor="G", unit="4"),
        "beta": _shop(client, "owner-2", "Beta Pharmacy", business_id=beta["business_id"], floor="G", unit="3"),
        "alpha_branch": _shop(client, "owner-1", "Alpha Butchery — Westlands", business_id=alpha["business_id"],
                              lat=-1.26, lng=36.80),
    }
    summary = _link(db_session, {shops[k]["id"]: WSP_A for k in ("alpha_g", "alpha_1", "bakery", "beta")}
                    | {shops["alpha_branch"]["id"]: WSP_B})
    assert summary["counts"] == {"linked": 5} and summary["review_required"] == 0
    return {"alpha": alpha, "bakery": bakery, "beta": beta, "shops": shops}


# ----------------------------- F-01: three entities, three identifiers -----------------------------

def test_building_business_and_shop_are_three_identifiers(client, db_session, market):
    shop = market["shops"]["alpha_g"]
    row = db_session.query(Shop).filter(Shop.id == shop["id"]).one()
    assert (row.id, row.business_id, row.wsp_id) == (shop["id"], market["alpha"]["business_id"], WSP_A)
    assert len({row.id, row.business_id, row.wsp_id, row.seller_id}) == 4          # none stands in for another
    assert bi.is_canonical_wsp_id(row.wsp_id) and not bi.is_canonical_wsp_id(row.business_id)
    # the shop keeps its own id; the business has its own table and its own key
    assert db_session.query(Business).filter(Business.id == row.business_id).count() == 1


def test_the_schema_has_no_building_ownership_and_wsp_id_is_never_unique():
    """F-06 / F-07: nothing in commerce can say who owns a building, and the building reference is not
    a key of anything."""
    for table in (Business.__table__, Shop.__table__):
        assert not [c.name for c in table.columns if "building_owner" in c.name or "landlord" in c.name]
    assert not Shop.__table__.c.wsp_id.unique and not Shop.__table__.c.wsp_id.primary_key
    assert "wsp_id" not in {c.name for c in Business.__table__.columns}           # a business is in no building
    for index in Shop.__table__.indexes:                                           # no unique index on wsp_id alone
        if index.unique:
            assert [getattr(e, "name", None) for e in index.expressions] != ["wsp_id"], index.name
    location = next(i for i in Shop.__table__.indexes if i.name == "uq_shops_business_location")
    assert [getattr(e, "name", None) for e in location.expressions][:2] == ["business_id", "wsp_id"]
    assert Shop.__table__.c.business_id.nullable is False                          # exactly one business


# ----------------------------- AC-C7-1: one building, many independent shops -----------------------------

def test_ac_c7_1_one_building_three_shops_two_businesses_stay_separate(client, db_session, market):
    ids = {k: v["id"] for k, v in market["shops"].items()}
    in_a = db_session.query(Shop).filter(Shop.wsp_id == WSP_A, Shop.building_identity_status == "linked").all()
    assert len(in_a) == 4 >= 3
    assert len({s.business_id for s in in_a}) == 3 >= 2                # three businesses …
    owners = {b.owner_user_uuid for b in db_session.query(Business).filter(
        Business.id.in_([s.business_id for s in in_a]))}
    assert owners == {"owner-1", "owner-2"}                            # … of two independent owners
    assert len({s.id for s in in_a}) == 4                              # four separate shop rows, none shared

    # each shop has its own catalogue: no listing row is shared between shops or businesses
    mine = {k: _listing(client, "owner-2" if k == "beta" else "owner-1", ids[k], f"item of {k}")
            for k in ("alpha_g", "alpha_1", "bakery", "beta")}
    for key, listing in mine.items():
        rows = db_session.query(Listing).filter(Listing.shop_id == ids[key]).all()
        assert [r.title for r in rows] == [f"item of {key}"] and listing["shop_id"] == ids[key]

    # the owner of one business reads nothing private of the other, though they share the building
    beta_view = client.get(f"{API}/shops/mine", headers=_auth("owner-2")).json()
    assert [s["shop"]["id"] for s in beta_view["shops"]] == [ids["beta"]]
    assert [li["title"] for s in beta_view["shops"] for li in s["listings"]] == ["item of beta"]
    alpha_view = client.get(f"{API}/shops/mine", headers=_auth("owner-1")).json()
    assert ids["beta"] not in [s["shop"]["id"] for s in alpha_view["shops"]]
    for other in (market["alpha"], market["bakery"]):
        for path in (f"/businesses/{other['business_id']}", f"/businesses/{other['business_id']}/shops"):
            assert client.get(f"{API}{path}", headers=_auth("owner-2")).status_code == 404
    # … and writes nothing there either
    assert client.post(f"{API}/shops/{ids['alpha_g']}/listings", json={"title": "x", "price_cents": 1, "stock_qty": 1},
                       headers=_auth("owner-2")).status_code == 404
    assert client.patch(f"{API}/shops/{ids['alpha_g']}/location", json={"floor": "9"},
                        headers=_auth("owner-2")).status_code == 404
    assert client.post(f"{API}/shops", json={"name": "squat", "display_name": "x", "lat": -1.29, "lng": 36.82,
                                             "business_id": market["alpha"]["business_id"]},
                       headers=_auth("owner-2")).status_code == 404
    db_session.expire_all()
    assert db_session.query(Shop).filter(Shop.id == ids["alpha_g"]).one().floor == "G"
    assert db_session.query(Shop).filter(Shop.business_id == market["alpha"]["business_id"]).count() == 3


def test_ac_c7_1_an_order_in_one_shop_is_invisible_to_the_other_business_of_the_building(client, market):
    """Customers and finances: the buyer and the selling business are the parties; the neighbour is not."""
    ids = {k: v["id"] for k, v in market["shops"].items()}
    listing = _listing(client, "owner-1", ids["alpha_g"], "nyama 1kg")
    opened = client.post(f"{API}/orders", json={"listing_id": listing["id"]},
                         headers={**_auth("a-buyer", READER), "Idempotency-Key": "ac-c7-1"})
    assert opened.status_code in (200, 201), opened.text
    order_id = opened.json()["id"]
    assert client.get(f"{API}/orders/{order_id}", headers=_auth("a-buyer", READER)).status_code == 200
    assert client.get(f"{API}/orders/{order_id}", headers=_auth("owner-1")).status_code == 200
    assert client.get(f"{API}/orders/{order_id}", headers=_auth("owner-2")).status_code == 404


# ----------------------------- AC-C7-2: one business, many branches -----------------------------

def test_ac_c7_2_one_business_operates_shops_in_two_buildings(client, db_session, market):
    r = client.get(f"{API}/businesses/{market['alpha']['business_id']}/shops", headers=_auth("owner-1"))
    assert r.status_code == 200
    shops = r.json()["shops"]
    assert len(shops) == 3 >= 2
    assert {s["business_id"] for s in shops} == {market["alpha"]["business_id"]}
    assert len({s["shop_id"] for s in shops}) == 3
    assert {s["wsp_id"] for s in shops} == {WSP_A, WSP_B}              # ≥ 2 different buildings
    assert all(s["building_identity_status"] == "linked" for s in shops)
    listed = client.get(f"{API}/businesses", headers=_auth("owner-1")).json()["businesses"]
    assert {b["business_id"]: b["shop_count"] for b in listed}[market["alpha"]["business_id"]] == 3


# ----------------------------- AC-C7-3: discovery lists every eligible shop separately -----------------------------

def test_ac_c7_3_building_discovery_returns_each_shop_with_its_own_business_and_shop_id(client, market):
    shops = _by_building(client, [WSP_A])
    ids = market["shops"]
    assert sorted(s["shop_id"] for s in shops) == sorted(ids[k]["id"] for k in ("alpha_g", "alpha_1", "bakery", "beta"))
    by_shop = {s["shop_id"]: s for s in shops}
    assert by_shop[ids["alpha_g"]["id"]]["business_id"] == by_shop[ids["alpha_1"]["id"]]["business_id"] \
        == market["alpha"]["business_id"]
    assert by_shop[ids["bakery"]["id"]]["business_id"] == market["bakery"]["business_id"]
    assert by_shop[ids["beta"]["id"]]["business_id"] == market["beta"]["business_id"]
    assert len({s["business_id"] for s in shops}) == 3                 # never collapsed by building
    assert all(s["wsp_id"] == WSP_A for s in shops)
    assert (by_shop[ids["alpha_1"]["id"]]["floor"], by_shop[ids["alpha_1"]["id"]]["unit"]) == ("1", "12")
    # the branch in the other building is listed there, and only there
    assert [s["shop_id"] for s in _by_building(client, [WSP_B])] == [ids["alpha_branch"]["id"]]
    both = _by_building(client, [WSP_A, WSP_B])
    assert len(both) == 5 and len({s["shop_id"] for s in both}) == 5


def test_discovery_and_public_shop_reads_disclose_no_private_business_record(client, market):
    """Registration reference, legal name and the owner's user id are private to the business."""
    shop = market["shops"]["alpha_g"]
    seller_id = shop["seller_id"]
    _listing(client, "owner-1", shop["id"], "nyama")
    reader = _auth("a-customer", READER)
    public = [
        client.post(f"{API}/shops/by-building", json={"wsp_ids": [WSP_A, WSP_B]}, headers=reader),
        client.get(f"{API}/shops/{shop['id']}/profile", headers=reader),
        client.get(f"{API}/shops/{shop['id']}/building", headers=reader),
        client.get(f"{API}/sellers/{seller_id}/storefront", headers=reader),
    ]
    for r in public:
        assert r.status_code == 200, r.text
        for private in PRIVATE_VALUES + ("owner-1",):
            assert private not in r.text, (r.request.url.path, private)
        assert "registration" not in r.text and "legal_name" not in r.text and "owner_user_uuid" not in r.text
    item = public[0].json()["shops"][0]
    assert set(item) == {"wsp_id", "shop_id", "business_id", "name", "category",
                         "floor", "unit", "shop_number", "entrance", "wayfinding"}
    # the owner — and only the owner — reads the private record
    own = client.get(f"{API}/businesses/{market['alpha']['business_id']}", headers=_auth("owner-1")).json()
    assert (own["registration_reference"], own["legal_name"], own["owner_user_uuid"]) == \
        (REGISTRATION, "Alpha Holdings Limited", "owner-1")


def test_another_owners_business_is_answered_exactly_as_one_that_does_not_exist(client, market):
    theirs = market["alpha"]["business_id"]
    for suffix in ("", "/shops"):
        other = client.get(f"{API}/businesses/{theirs}{suffix}", headers=_auth("owner-2"))
        ghost = client.get(f"{API}/businesses/00000000-0000-4000-8000-000000000000{suffix}", headers=_auth("owner-2"))
        assert other.status_code == ghost.status_code == 404 and other.json() == ghost.json()
    listed = client.get(f"{API}/businesses", headers=_auth("owner-2")).json()["businesses"]
    assert [b["business_id"] for b in listed] == [market["beta"]["business_id"]]


# ----------------------------- AC-C7-4: business without shop, shop without building -----------------------------

def test_ac_c7_4_a_business_exists_without_any_shop(client, db_session):
    business = _business(client, "owner-9", trading_name="Not open yet")
    assert business["shop_count"] == 0 and business["status"] == "active"
    r = client.get(f"{API}/businesses/{business['business_id']}/shops", headers=_auth("owner-9"))
    assert r.status_code == 200 and r.json() == {"business_id": business["business_id"], "shops": []}
    assert db_session.query(Seller).filter(Seller.user_uuid == "owner-9").count() == 0   # no shop, no storefront
    assert db_session.query(Shop).count() == 0


def test_ac_c7_4_shops_without_a_building_exist_and_are_not_discoverable(client, db_session, market):
    business_id = market["beta"]["business_id"]
    unmapped = _shop(client, "owner-2", "Beta — opening soon", business_id=business_id, lat=None, floor="2")
    unchecked = _shop(client, "owner-2", "Beta — not yet checked", business_id=business_id)
    assert (unmapped["location_status"], unmapped["lat"], unmapped["lng"]) == ("unmapped", None, None)
    assert (unchecked["location_status"], unchecked["wsp_id"], unchecked["building_identity_status"]) == \
        ("mapped", None, None)
    # an association that is not verified is no association: a stored wsp_id without "linked" is not listed
    disputed = _shop(client, "owner-2", "Beta — disputed", business_id=business_id)
    row = db_session.query(Shop).filter(Shop.id == disputed["id"]).one()
    row.wsp_id, row.building_identity_status = WSP_A, "conflict"
    db_session.commit()

    listed = {s["shop_id"] for s in _by_building(client, [WSP_A, WSP_B])}
    assert {unmapped["id"], unchecked["id"], disputed["id"]}.isdisjoint(listed)
    assert market["shops"]["beta"]["id"] in listed                     # the verified one still is
    # the owner still sees all of them under the business
    own = client.get(f"{API}/businesses/{business_id}/shops", headers=_auth("owner-2")).json()["shops"]
    by_id = {s["shop_id"]: s for s in own}
    assert by_id[unmapped["id"]]["location_status"] == "unmapped" and by_id[unmapped["id"]]["wsp_id"] is None
    assert by_id[unchecked["id"]]["building_identity_status"] == "unchecked"
    assert by_id[disputed["id"]]["wsp_id"] is None and by_id[disputed["id"]]["building_identity_status"] == "conflict"
    # an unmapped shop is told to the twin as "in no building" — never as a link
    bundle, _ = bi.export_bundle(db_session)
    refs = {r["external_id"]: r for r in bundle["references"]}
    # (WP-C7 hardening: + the location state the reference is exported for)
    assert refs[unmapped["id"]] == {"external_id": unmapped["id"], "action": "unlink", "source_state": "unmapped:0"}
    assert refs[unchecked["id"]]["action"] == "link"


def test_an_unmapped_shop_even_if_marked_linked_is_never_discoverable(db_session):
    """Defence in depth: discovery requires a point as well as a verified link."""
    seller = Seller(user_uuid="u", display_name="U")
    db_session.add(seller)
    db_session.flush()
    shop = Shop(seller_id=seller.id, name="ghost", location_status="unmapped", wsp_id=WSP_A,
                building_identity_status="linked")
    db_session.add(shop)
    db_session.commit()
    assert bi.shops_by_building(db_session, [WSP_A], limit=10) == ([], False)


# ----------------------------- AC-C7-5: duplicates by the entity's own key -----------------------------

@pytest.mark.parametrize("again", [REGISTRATION, "pvt 2024 001", " Pvt2024001 ", "PVT/2024/001"])
def test_ac_c7_5_a_duplicate_business_is_refused_by_owner_and_registration_reference(client, db_session, again):
    _business(client, "owner-1", trading_name="Alpha", registration_reference=REGISTRATION)
    r = client.post(f"{API}/businesses", json={"trading_name": "Alpha again", "registration_reference": again},
                    headers=_auth("owner-1"))
    assert r.status_code == 409 and r.json()["detail"] == "business-duplicate"
    assert db_session.query(Business).count() == 1


def test_ac_c7_5_business_identity_is_its_own_never_the_name_or_a_building(client, db_session):
    first = _business(client, "owner-1", trading_name="Alpha", registration_reference=REGISTRATION)
    # another reference: another business, even with the same name
    second = _business(client, "owner-1", trading_name="Alpha", registration_reference="PVT-2024/002")
    # no reference: nothing to compare — two businesses, not a guess that they are one
    third = _business(client, "owner-1", trading_name="Alpha")
    fourth = _business(client, "owner-1", trading_name="Alpha")
    assert len({b["business_id"] for b in (first, second, third, fourth)}) == 4
    r = client.post(f"{API}/businesses", json={"trading_name": "x", "registration_reference": " -/- "},
                    headers=_auth("owner-1"))
    assert r.status_code == 422                                        # punctuation only is not a reference


def test_ac_c7_5_the_database_refuses_a_duplicate_business_key_itself(db_session):
    key = businesses.registration_key(REGISTRATION)
    assert key == "PVT2024001"
    db_session.add(Business(owner_user_uuid="o", trading_name="A", registration_reference=REGISTRATION,
                            registration_reference_key=key))
    db_session.commit()
    db_session.add(Business(owner_user_uuid="o", trading_name="B", registration_reference="pvt2024001",
                            registration_reference_key=key))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()
    db_session.add(Business(owner_user_uuid="o", trading_name="C"))    # no key: never a collision
    db_session.add(Business(owner_user_uuid="o", trading_name="D"))
    db_session.commit()
    assert db_session.query(Business).count() == 3


def test_ac_c7_5_two_shops_in_one_building_are_not_duplicates(client, db_session, market):
    """Same building, same floor AND unit — but another business: not a duplicate. Same business,
    same building, another unit: not a duplicate. ``wsp_id`` alone decides nothing."""
    shops = _by_building(client, [WSP_A])
    same_unit = [s for s in shops if (s["floor"], s["unit"]) == ("G", "3")]
    assert len(same_unit) == 2 and len({s["business_id"] for s in same_unit}) == 2
    alpha = [s for s in shops if s["business_id"] == market["alpha"]["business_id"]]
    assert len(alpha) == 2 and {(s["floor"], s["unit"]) for s in alpha} == {("G", "3"), ("1", "12")}
    # shops with no floor / unit at all share a building freely, even within one business
    extra = [_shop(client, "owner-2", f"Beta kiosk {i}", business_id=market["beta"]["business_id"]) for i in (1, 2)]
    assert _link(db_session, {s["id"]: WSP_A for s in extra})["counts"] == {"linked": 2}
    assert len(_by_building(client, [WSP_A])) == 6


def test_ac_c7_5_a_duplicate_shop_location_is_refused_by_business_building_floor_unit(client, db_session, market):
    ids = {k: v["id"] for k, v in market["shops"].items()}
    # the same business, the same building, the floor / unit of its other shop — refused, nothing written
    r = client.patch(f"{API}/shops/{ids['alpha_1']}/location", json={"floor": "g", "unit": " 3 "},
                     headers=_auth("owner-1"))
    assert r.status_code == 409 and r.json()["detail"] == "shop-location-duplicate"
    db_session.expire_all()
    row = db_session.query(Shop).filter(Shop.id == ids["alpha_1"]).one()
    assert (row.floor, row.unit) == ("1", "12")
    # the database refuses it too (the unique index is scoped by business, not by building)
    row.floor, row.unit = "G", "3"
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()
    # another business of the same owner may use that very unit (it is another business's shop location)
    ok = client.patch(f"{API}/shops/{ids['bakery']}/location", json={"floor": "G", "unit": "3"},
                      headers=_auth("owner-1"))
    assert ok.status_code == 200, ok.text
    # the same floor / unit in ANOTHER building is another location of the same business
    ok = client.patch(f"{API}/shops/{ids['alpha_branch']}/location", json={"floor": "G", "unit": "3"},
                      headers=_auth("owner-1"))
    assert ok.status_code == 200, ok.text


# ----------------------------- F-08: the Owner owns the business account -----------------------------

def test_the_owner_is_the_authenticated_caller_and_cannot_be_named_by_the_request(client, db_session):
    r = client.post(f"{API}/businesses", headers=_auth("owner-1"), json={
        "trading_name": "Alpha", "owner_user_uuid": "someone-else", "owner": "someone-else",
        "building_owner": "someone-else", "wsp_id": WSP_A})
    assert r.status_code == 201, r.text
    row = db_session.query(Business).one()
    assert row.owner_user_uuid == "owner-1" == r.json()["owner_user_uuid"]
    assert "wsp_id" not in r.json() and "building_owner" not in r.json()


def test_business_routes_are_owner_writes_scope_and_token_required(client):
    body = {"trading_name": "Alpha"}
    assert client.post(f"{API}/businesses", json=body).status_code == 401
    assert client.post(f"{API}/businesses", json=body, headers=_auth("reader", READER)).status_code == 403
    assert client.get(f"{API}/businesses", headers=_auth("reader", READER)).status_code == 403
    assert client.get(f"{API}/businesses/x", headers=_auth("reader", READER)).status_code == 403
    assert client.get(f"{API}/businesses/x/shops").status_code == 401
    assert client.patch(f"{API}/shops/x/location", json={"floor": "1"}, headers=_auth("reader", READER)).status_code == 403
    assert client.post(f"{API}/businesses", json={"trading_name": "   "}, headers=_auth("o")).status_code == 422


def test_a_shop_created_without_naming_a_business_joins_the_callers_initial_business(client, db_session):
    """What every pre-M7 caller of POST /shops gets — and the same rule the migration applied."""
    first = _shop(client, "owner-5", "Duka one")
    second = _shop(client, "owner-5", "Duka two")
    other = _shop(client, "owner-6", "Their duka")
    assert first["business_id"] == second["business_id"] != other["business_id"]
    initial = db_session.query(Business).filter(Business.id == first["business_id"]).one()
    seller = db_session.query(Seller).filter(Seller.user_uuid == "owner-5").one()
    assert (initial.owner_user_uuid, initial.origin_seller_id, initial.trading_name) == \
        ("owner-5", seller.id, "storefront 5")
    assert initial.legal_name is None and initial.registration_reference is None     # nothing invented
    assert db_session.query(Business).filter(Business.origin_seller_id == seller.id).count() == 1


def test_a_shop_written_through_the_orm_without_a_business_gets_its_sellers(db_session):
    seller = Seller(user_uuid="orm-user", display_name="ORM")
    db_session.add(seller)
    db_session.flush()
    for name in ("one", "two"):
        shop = Shop(seller_id=seller.id, name=name)
        proximity.set_location(shop, -1.29, 36.82)
        db_session.add(shop)
    db_session.commit()
    rows = db_session.query(Shop).all()
    assert len({s.business_id for s in rows}) == 1 and rows[0].business_id
    assert db_session.query(Business).one().origin_seller_id == seller.id


# ----------------------------- attribution -----------------------------

def test_every_identity_write_is_attributed_to_its_actor(client, db_session, market):
    def events(**where):
        q = db_session.query(BusinessIdentityEvent)
        for k, v in where.items():
            q = q.filter(getattr(BusinessIdentityEvent, k) == v)
        return q.all()

    created = events(business_id=market["alpha"]["business_id"], event="business_created")
    assert [(e.actor, e.actor_kind) for e in created] == [("owner-1", "owner")]
    assert json.loads(created[0].detail) == {"origin": "registered", "has_registration_reference": True}
    shop_id = market["shops"]["beta"]["id"]
    assert [(e.actor, e.actor_kind) for e in events(shop_id=shop_id, event="shop_created")] == [("owner-2", "owner")]
    r = client.patch(f"{API}/shops/{shop_id}/location", json={"entrance": "Moi Avenue side"}, headers=_auth("owner-2"))
    assert r.status_code == 200
    db_session.expire_all()
    updated = events(shop_id=shop_id, event="shop_location_updated")
    assert [(e.actor, json.loads(e.detail)) for e in updated] == [("owner-2", {"fields": ["entrance"]})]
    # the log never carries the private business record
    everything = " ".join((e.detail or "") + e.actor for e in events())
    for private in PRIVATE_VALUES:
        assert private not in everything
