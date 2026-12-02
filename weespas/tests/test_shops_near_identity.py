"""GET /insar/shops/near and the permanent building identity (M5.2 Workstream 2).

The property stitch (BuildingLink → commerce /shops/by-property) is unchanged. Added on top:
a guard — when BOTH the shop's `wsp_id` per commerce and the stitched listing's own established
identity (status `linked`, listing active) are known and DIFFER, the shop is not placed on that
building: the pin is withheld and counted in `identity_conflicts`. No `wsp_id` is returned by the
route at all: a pin names its listing, and a kept pin's shop identity equals the listing's, so
returning it would say which permanent building a listing is in. Properties under test:

  1. legacy behaviour is unchanged when identities are unknown (a commerce that predates the
     field, a null shop identity, a listing without an established identity);
  2. conflicting identities are dropped and counted; matching ones are kept;
  3. only an ESTABLISHED listing identity takes part (not conflict / unresolved, not a withdrawn
     listing), and a malformed shop identity counts as unknown;
  4. the change is additive: the existing fields are exactly as before;
  5. the listing's identity is never returned.
"""
import json
import pytest
from fastapi.testclient import TestClient

from PE.weespas.core.database import get_db
from PE.weespas.main import app
from PE.weespas.models.insar_link import BuildingLink, StructuralFlag, FLAG_UNSAFE
from PE.weespas.services import commerce_read_client, entitlement_service
from PE.weespas.services.auth_service import TelemetryPrincipal, require_insar_telemetry_principal

from tests.building_identity_helpers import make_listing, memory_db, set_identity, wsp

URL = "/api/v1/insar/shops/near"
LISTING_B, SHOP_B, OTHER_B = wsp(1), wsp(1), wsp(2)
LEGACY_PIN_FIELDS = {"property_uuid", "insar_building_id", "shop_id", "name", "category", "confirmed"}


@pytest.fixture
def env(monkeypatch):
    engine, Session = memory_db()
    db = Session()

    def _override_db():
        yield db

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[require_insar_telemetry_principal] = \
        lambda: TelemetryPrincipal(sub="user-1", sid="sid-1", epoch=0)
    monkeypatch.setattr(entitlement_service, "check_rate_limit", lambda *a, **k: True)
    yield db
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(require_insar_telemetry_principal, None)
    db.close()
    engine.dispose()


def _stitched(db, building: int, *, active: bool = True, aoi: str = "huruma"):
    listing = make_listing(db, active=active)
    db.add(BuildingLink(listing_id=listing.id, aoi_code=aoi, insar_building_id=building,
                        match_method="pip", match_confidence=1.0))
    db.commit()
    return listing


def _shop(listing, shop_id, **extra):
    return {"property_uuid": listing.id, "shop_id": shop_id, "name": f"Shop {shop_id}",
            "category": "grocery", **extra}


def _near(monkeypatch, rows):
    monkeypatch.setattr(commerce_read_client, "shops_by_property",
                        lambda user_id, role, uuids, *, sid=None, epoch=0:
                        [r for r in rows if r["property_uuid"] in set(uuids)])
    r = TestClient(app).get(URL, params={"aoi": "huruma"})
    assert r.status_code == 200
    return r


# ---- 1. unknown identities: exactly the legacy answer --------------------------------------------

@pytest.mark.parametrize("shop_extra,listing_identity", [
    ({}, None),                                  # commerce predates the field; listing unchecked
    ({"wsp_id": None}, None),
    ({}, ("linked", LISTING_B)),                 # only the listing's is known
    ({"wsp_id": None}, ("linked", LISTING_B)),
    ({"wsp_id": OTHER_B}, None),                 # only the shop's is known
], ids=["legacy-commerce", "both-unknown", "listing-only-legacy", "listing-only", "shop-only"])
def test_legacy_behaviour_is_unchanged_when_an_identity_is_unknown(env, monkeypatch, shop_extra, listing_identity):
    listing = _stitched(env, 100)
    env.add(StructuralFlag(aoi_code="huruma", insar_building_id=100, state=FLAG_UNSAFE, source="engineer"))
    env.commit()
    if listing_identity:
        set_identity(env, listing.id, *listing_identity)

    body = _near(monkeypatch, [_shop(listing, "s1", **shop_extra)]).json()
    assert body["aoi_code"] == "huruma" and body["partial"] is False and body["identity_conflicts"] == 0
    assert len(body["shops"]) == 1
    pin = body["shops"][0]
    assert {k: pin[k] for k in LEGACY_PIN_FIELDS} == {
        "property_uuid": listing.id, "insar_building_id": 100, "shop_id": "s1",
        "name": "Shop s1", "category": "grocery", "confirmed": True}
    assert "wsp_id" not in pin and "wsp:" not in json.dumps(body)


# ---- 2. the guard --------------------------------------------------------------------------------

def test_conflicting_identities_are_dropped_and_counted_matching_ones_kept(env, monkeypatch):
    listing = _stitched(env, 100)
    set_identity(env, listing.id, "linked", LISTING_B)
    unknown_listing = _stitched(env, 101)

    r = _near(monkeypatch, [
        _shop(listing, "same", wsp_id=SHOP_B),            # the twin agrees: kept
        _shop(listing, "elsewhere", wsp_id=OTHER_B),      # the twin says another building: withheld
        _shop(listing, "elsewhere-2", wsp_id=wsp(3)),
        _shop(listing, "unknown", wsp_id=None),           # unknown: legacy behaviour
        _shop(unknown_listing, "free", wsp_id=OTHER_B),   # the listing's identity is unknown: kept
    ])
    body = r.json()
    assert body["identity_conflicts"] == 2 and body["partial"] is False
    assert {(p["shop_id"], p["insar_building_id"]) for p in body["shops"]} == {("same", 100), ("unknown", 100), ("free", 101)}
    assert "wsp:" not in r.text                          # a kept pin's identity would be its listing's


def test_a_conflict_is_counted_per_withheld_pin(env, monkeypatch):
    """One listing stitched to two footprints: the wrong shop is withheld from both."""
    listing = _stitched(env, 200)
    env.add(BuildingLink(listing_id=listing.id, aoi_code="huruma", insar_building_id=201,
                         match_method="pip", match_confidence=1.0))
    env.commit()
    set_identity(env, listing.id, "linked", LISTING_B)
    body = _near(monkeypatch, [_shop(listing, "elsewhere", wsp_id=OTHER_B)]).json()
    assert body["shops"] == [] and body["identity_conflicts"] == 2


# ---- 3. only an established listing identity takes part ------------------------------------------

@pytest.mark.parametrize("status,stored", [
    ("conflict", LISTING_B), ("unresolved", None), ("ambiguous", None), ("invalid", None),
    ("unlinked", None), ("linked", "wsp:building:not-canonical")])
def test_an_unestablished_listing_identity_does_not_trigger_the_guard(env, monkeypatch, status, stored):
    listing = _stitched(env, 100)
    set_identity(env, listing.id, status, stored)
    body = _near(monkeypatch, [_shop(listing, "s1", wsp_id=OTHER_B)]).json()
    assert [p["shop_id"] for p in body["shops"]] == ["s1"] and body["identity_conflicts"] == 0


def test_the_identity_of_a_withdrawn_listing_is_ignored(env, monkeypatch):
    listing = _stitched(env, 100, active=False)
    set_identity(env, listing.id, "linked", LISTING_B)
    body = _near(monkeypatch, [_shop(listing, "s1", wsp_id=OTHER_B)]).json()
    assert [p["shop_id"] for p in body["shops"]] == ["s1"] and body["identity_conflicts"] == 0


@pytest.mark.parametrize("junk", ["building-17", "wsp:building:01hzx5k3qj8m9n2p4r6s7t8v01", 17, ""])
def test_a_malformed_shop_identity_is_unknown_and_never_echoed(env, monkeypatch, junk):
    listing = _stitched(env, 100)
    set_identity(env, listing.id, "linked", LISTING_B)
    body = _near(monkeypatch, [_shop(listing, "s1", wsp_id=junk)]).json()
    assert len(body["shops"]) == 1 and "wsp_id" not in body["shops"][0]
    assert body["identity_conflicts"] == 0


# ---- 4. additive only ----------------------------------------------------------------------------

def test_the_response_only_gained_fields(env, monkeypatch):
    listing = _stitched(env, 100)
    body = _near(monkeypatch, [_shop(listing, "s1")]).json()
    assert set(body) == {"aoi_code", "shops", "partial", "identity_conflicts"}
    assert set(body["shops"][0]) == LEGACY_PIN_FIELDS            # a pin gained nothing

    # The early answers keep their shape too: empty AOI, no shops, commerce failure.
    empty = TestClient(app).get(URL, params={"aoi": "nowhere"}).json()
    assert empty == {"aoi_code": "nowhere", "shops": [], "partial": False, "identity_conflicts": 0}
    none = _near(monkeypatch, []).json()
    assert none == {"aoi_code": "huruma", "shops": [], "partial": False, "identity_conflicts": 0}

    def down(*a, **k):
        raise commerce_read_client.CommerceReadError("down")
    monkeypatch.setattr(commerce_read_client, "shops_by_property", down)
    failed = TestClient(app).get(URL, params={"aoi": "huruma"}).json()
    assert failed == {"aoi_code": "huruma", "shops": [], "partial": True, "identity_conflicts": 0}


# ---- 5. the listing's identity never leaves ------------------------------------------------------

def test_the_listings_identity_is_never_returned(env, monkeypatch):
    private = wsp(77)
    listing = _stitched(env, 100)
    set_identity(env, listing.id, "linked", private)
    r = _near(monkeypatch, [_shop(listing, "unknown", wsp_id=None), _shop(listing, "legacy"),
                            _shop(listing, "elsewhere", wsp_id=OTHER_B)])
    assert private not in r.text and "wsp:" not in r.text
    assert len(r.json()["shops"]) == 2
    assert r.json()["identity_conflicts"] == 1
