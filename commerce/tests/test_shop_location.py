"""M7 / WP-C7 — the shop location: floor, unit, shop number, entrance, bounded wayfinding text, and a
point that may not exist yet (F-04, F-05; AC-C7-4).

``PATCH /api/v1/shops/{shop_id}/location`` is the owner's edit. It never takes a building: ``wsp_id``
is the twin's, established by a reference round. A new point therefore ENDS the association derived
from the old one (visibly: "unchecked") instead of keeping a building the shop may have left.
"""
import pytest

from PE.commerce.models.business import BusinessIdentityEvent, ShopBuildingReview
from PE.commerce.models.listing import Listing
from PE.commerce.models.seller import ENTRANCE_MAX, FLOOR_MAX, SHOP_NUMBER_MAX, UNIT_MAX, WAYFINDING_MAX, Shop
from PE.commerce.services import building_identity as bi

from tests.test_business_identity import (  # noqa: F401  (client is a fixture)
    API, READER, WSP_A, WSP_B, _auth, _business, _by_building, _link, _listing, _shop, _twin_result, client,
)


def _patch(client, sub, shop_id, **body):
    return client.patch(f"{API}/shops/{shop_id}/location", json=body, headers=_auth(sub))


def _row(db, shop_id) -> Shop:
    db.expire_all()
    return db.query(Shop).filter(Shop.id == shop_id).one()


# ----------------------------- F-05: the details -----------------------------

def test_the_owner_sets_floor_unit_shop_number_entrance_and_wayfinding(client, db_session):
    shop = _shop(client, "owner-1", "Duka")
    r = _patch(client, "owner-1", shop["id"], floor=" 2 ", unit="B14", shop_number="214",
               entrance="Kenyatta Avenue entrance", wayfinding="Up the  escalator,\n second  door on the left")
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["shop_id"], body["business_id"]) == (shop["id"], shop["business_id"])
    assert (body["floor"], body["unit"], body["shop_number"], body["entrance"]) == \
        ("2", "B14", "214", "Kenyatta Avenue entrance")
    assert body["wayfinding"] == "Up the escalator, second door on the left"      # one line, trimmed
    assert (body["location_status"], body["lat"], body["lng"]) == ("mapped", -1.29, 36.82)
    row = _row(db_session, shop["id"])
    assert (row.floor, row.unit, row.shop_number, row.entrance) == ("2", "B14", "214", "Kenyatta Avenue entrance")
    # only the fields sent change; null or blank clears one
    r = _patch(client, "owner-1", shop["id"], unit=None, entrance="   ")
    assert r.status_code == 200
    assert (r.json()["floor"], r.json()["unit"], r.json()["entrance"], r.json()["shop_number"]) == ("2", None, None, "214")


def test_location_details_can_be_given_when_the_shop_is_created(client, db_session):
    shop = _shop(client, "owner-1", "Duka", floor="G", unit="7", shop_number="G7", entrance="rear",
                 wayfinding="next to the lifts")
    row = _row(db_session, shop["id"])
    assert (row.floor, row.unit, row.shop_number, row.entrance, row.wayfinding) == \
        ("G", "7", "G7", "rear", "next to the lifts")


@pytest.mark.parametrize("field, limit", [("floor", FLOOR_MAX), ("unit", UNIT_MAX), ("shop_number", SHOP_NUMBER_MAX),
                                          ("entrance", ENTRANCE_MAX), ("wayfinding", WAYFINDING_MAX)])
def test_every_location_text_is_bounded(client, db_session, field, limit):
    shop = _shop(client, "owner-1", "Duka")
    assert _patch(client, "owner-1", shop["id"], **{field: "x" * limit}).status_code == 200
    assert _patch(client, "owner-1", shop["id"], **{field: "x" * (limit + 1)}).status_code == 422
    assert len(getattr(_row(db_session, shop["id"]), field)) == limit
    create = client.post(f"{API}/shops", headers=_auth("owner-1"), json={
        "name": "Too long", "display_name": "x", "lat": -1.29, "lng": 36.82, field: "x" * (limit + 1)})
    assert create.status_code == 422


@pytest.mark.parametrize("body", [
    {},                                             # nothing to change
    {"lat": -1.3},                                  # half a point
    {"lat": None, "lng": None},                     # removing the point is explicit
    {"lat": -1.3, "lng": 36.8, "unmapped": True},   # both at once
    {"unmapped": False},
    {"lat": 91, "lng": 36.8},
    {"wsp_id": "wsp:building:01HZX3KQ8RM5T7V9W2Y4A6B8CD"},   # the building is not the owner's to set
])
def test_malformed_location_updates_are_422_and_change_nothing(client, db_session, body):
    shop = _shop(client, "owner-1", "Duka", floor="1")
    r = client.patch(f"{API}/shops/{shop['id']}/location", json=body, headers=_auth("owner-1"))
    assert r.status_code == 422
    row = _row(db_session, shop["id"])
    assert (row.floor, row.lat, row.lng, row.wsp_id, row.location_status) == ("1", -1.29, 36.82, None, "mapped")


def test_a_shop_that_is_not_the_callers_is_404_like_one_that_does_not_exist(client, db_session):
    shop = _shop(client, "owner-1", "Duka")
    other = _patch(client, "owner-2", shop["id"], floor="9")
    ghost = _patch(client, "owner-2", "00000000-0000-4000-8000-000000000000", floor="9")
    assert other.status_code == ghost.status_code == 404 and other.json() == ghost.json()
    assert _row(db_session, shop["id"]).floor is None


# ----------------------------- who sees the details -----------------------------

def test_location_details_are_public_only_through_building_discovery_of_a_linked_shop(client, db_session):
    shop = _shop(client, "owner-1", "Duka", floor="3", unit="C2", entrance="north gate", wayfinding="by the bank")
    _listing(client, "owner-1", shop["id"], "sukuma")
    reader = _auth("a-customer", READER)
    # not linked: the public shop reads do not carry the details
    for path in (f"/shops/{shop['id']}/profile", f"/sellers/{shop['seller_id']}/storefront"):
        text = client.get(f"{API}{path}", headers=reader).text
        assert "north gate" not in text and "by the bank" not in text and '"unit"' not in text
    assert _by_building(client, [WSP_A]) == []
    # linked by the twin: building discovery lists the shop with them
    _link(db_session, {shop["id"]: WSP_A})
    found = _by_building(client, [WSP_A])
    assert [(s["shop_id"], s["floor"], s["unit"], s["entrance"], s["wayfinding"]) for s in found] == \
        [(shop["id"], "3", "C2", "north gate", "by the bank")]


# ----------------------------- F-04: the point -----------------------------

def test_a_shop_without_a_point_is_created_listed_to_its_owner_and_placed_later(client, db_session):
    business = _business(client, "owner-1", trading_name="Alpha")
    shop = _shop(client, "owner-1", "Coming soon", business_id=business["business_id"], lat=None)
    row = _row(db_session, shop["id"])
    assert (row.location_status, row.lat, row.lng, row.geog) == ("unmapped", None, None, None)
    # no listing yet: a listing carries its shop's position
    r = client.post(f"{API}/shops/{shop['id']}/listings", json={"title": "x", "price_cents": 100, "stock_qty": 1},
                    headers=_auth("owner-1"))
    assert r.status_code == 409 and r.json()["detail"] == "shop-location-unmapped"
    assert db_session.query(Listing).count() == 0
    # the storefront and the feed keep working with a shop that has no point
    assert client.get(f"{API}/shops/mine", headers=_auth("owner-1")).status_code == 200
    feed = client.get(f"{API}/feed", params={"lat": -1.29, "lng": 36.82}, headers=_auth("a-customer", READER))
    assert feed.status_code == 200
    # placed: mapped, and now it can sell
    placed = _patch(client, "owner-1", shop["id"], lat=-1.2921, lng=36.8219)
    assert placed.status_code == 200 and placed.json()["location_status"] == "mapped"
    row = _row(db_session, shop["id"])
    assert (row.lat, row.lng, row.location_status) == (-1.2921, 36.8219, "mapped") and row.geog is not None
    assert _listing(client, "owner-1", shop["id"], "now open")["shop_id"] == shop["id"]


def test_half_a_point_at_creation_is_422(client):
    r = client.post(f"{API}/shops", headers=_auth("owner-1"),
                    json={"name": "x", "display_name": "x", "lat": -1.29})
    assert r.status_code == 422


def test_the_database_keeps_point_and_status_consistent(db_session):
    """ck_shops_location_status: a mapped shop always has its point; an unmapped one has none."""
    from sqlalchemy.exc import IntegrityError

    from PE.commerce.models.seller import Seller
    seller = Seller(user_uuid="u", display_name="U")
    db_session.add(seller)
    db_session.flush()
    db_session.add(Shop(seller_id=seller.id, name="mapped without a point"))        # default 'mapped', no lat / lng
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()
    seller = Seller(user_uuid="u", display_name="U")
    db_session.add(seller)
    db_session.flush()
    db_session.add(Shop(seller_id=seller.id, name="unmapped with a point", location_status="unmapped",
                        lat=-1.29, lng=36.82))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_moving_the_point_ends_the_old_building_association_and_moves_the_listings(client, db_session):
    shop = _shop(client, "owner-1", "Duka", floor="1", unit="5")
    listing = _listing(client, "owner-1", shop["id"], "unga")
    _link(db_session, {shop["id"]: WSP_A})
    assert [s["shop_id"] for s in _by_building(client, [WSP_A])] == [shop["id"]]

    # a detail edit leaves the building alone
    r = _patch(client, "owner-1", shop["id"], entrance="east")
    assert (r.json()["wsp_id"], r.json()["building_identity_status"]) == (WSP_A, "linked")
    # the same point again is not a move
    r = _patch(client, "owner-1", shop["id"], lat=-1.29, lng=36.82)
    assert (r.json()["wsp_id"], r.json()["building_identity_status"]) == (WSP_A, "linked")

    moved = _patch(client, "owner-1", shop["id"], lat=-1.2650, lng=36.8040)
    assert moved.status_code == 200
    assert (moved.json()["wsp_id"], moved.json()["building_identity_status"]) == (None, "unchecked")
    row = _row(db_session, shop["id"])
    assert (row.wsp_id, row.building_identity_status, row.lat, row.lng) == (None, None, -1.2650, 36.8040)
    assert (row.floor, row.unit, row.business_id) == ("1", "5", shop["business_id"])     # nothing else changed
    li = db_session.query(Listing).filter(Listing.id == listing["id"]).one()
    assert (li.lat, li.lng) == (-1.2650, 36.8040)
    assert _by_building(client, [WSP_A]) == []                         # no longer shown in the old building
    event = db_session.query(BusinessIdentityEvent).filter(
        BusinessIdentityEvent.shop_id == shop["id"], BusinessIdentityEvent.event == "shop_location_updated").all()[-1]
    assert event.actor == "owner-1" and "building_association_cleared" in event.detail
    # the next reference round establishes the new building — a first link, not a move by the twin
    summary = bi.apply_result(db_session, _twin_result(
        [{"external_id": shop["id"], "status": "relinked", "wsp_id": WSP_B, "previous": WSP_A,
          "source_state": "mapped:1"}]))                               # the answer for the NEW point
    assert summary["review_required"] == 0 and summary["counts"] == {"linked": 1}
    assert [s["shop_id"] for s in _by_building(client, [WSP_B])] == [shop["id"]]


def test_removing_the_point_unmaps_the_shop_but_not_one_with_listings(client, db_session):
    shop = _shop(client, "owner-1", "Duka")
    _link(db_session, {shop["id"]: WSP_A})
    r = _patch(client, "owner-1", shop["id"], unmapped=True)
    assert r.status_code == 200
    assert (r.json()["location_status"], r.json()["lat"], r.json()["wsp_id"], r.json()["building_identity_status"]) == \
        ("unmapped", None, None, "unchecked")
    assert _by_building(client, [WSP_A]) == []
    bundle, _ = bi.export_bundle(db_session)
    assert bundle["references"] == [{"external_id": shop["id"], "action": "unlink", "source_state": "unmapped:1"}]
    # the twin's answer is stored as "no building"; a second round changes nothing
    doc = _twin_result([{"external_id": shop["id"], "action": "unlink", "status": "unlinked", "wsp_id": WSP_A,
                         "source_state": "unmapped:1"}])
    assert bi.apply_result(db_session, doc)["counts"] == {"unlinked": 1}
    assert bi.apply_result(db_session, doc)["changed"] == 0

    selling = _shop(client, "owner-1", "Selling")
    _listing(client, "owner-1", selling["id"], "unga")
    r = _patch(client, "owner-1", selling["id"], unmapped=True, floor="4")
    assert r.status_code == 409 and r.json()["detail"] == "shop-has-listings"
    row = _row(db_session, selling["id"])
    assert (row.location_status, row.lat, row.floor) == ("mapped", -1.29, None)       # nothing written


def test_an_owner_move_supersedes_an_open_building_review(client, db_session):
    shop = _shop(client, "owner-1", "Duka")
    _link(db_session, {shop["id"]: WSP_A})
    bi.apply_result(db_session, _twin_result([{"external_id": shop["id"], "status": "relinked", "wsp_id": WSP_B}]))
    assert db_session.query(ShopBuildingReview).filter(ShopBuildingReview.state == "open").count() == 1
    assert _patch(client, "owner-1", shop["id"], lat=-1.4, lng=36.9).status_code == 200
    db_session.expire_all()
    review = db_session.query(ShopBuildingReview).one()
    assert (review.state, review.resolved_by) == ("superseded", "owner-1")
    assert _row(db_session, shop["id"]).building_identity_status is None
