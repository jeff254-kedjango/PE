"""A listing's permanent building identity is as private as its exact location (M5.2 Workstream 2).

Which building a listing is in pins its exact coordinates, so its `wsp_id` follows the same rule
as the coordinates: public responses never carry it, and only the listing's OWNING AGENT may read
it — GET /properties/{id}/building-identity. Properties under test:

  1. the owner reads the identity (and "unchecked" / "unresolved" honestly, with no wsp_id);
  2. another agent, an ordinary user, staff, an ADMIN (no bypass) and an unauthenticated caller
     do not — with the refusals of the owner-only InSAR candidates route (404 unknown, 403 other);
  3. no public listing response (detail, search, nearby, filter, featured, related, an agent's
     public listings) contains the wsp_id or the string "wsp:" for a linked listing, and the
     listing schemas have no such field;
  4. GET /insar/shops/near does not return the listing's wsp_id;
  5. nothing about the identity is logged.
"""
import logging

import pytest
from fastapi.testclient import TestClient

from PE.weespas.core.database import get_db
from PE.weespas.main import app
from PE.weespas.models.insar_link import BuildingLink
from PE.weespas.models.user import UserRole
from PE.weespas.schemas.property import PropertyListResponse, PropertyResponse, PropertyShortResponse
from PE.weespas.services import commerce_read_client, entitlement_service
from PE.weespas.services.auth_service import (
    TelemetryPrincipal, get_current_user, require_insar_telemetry_principal,
    verify_property_owner_only,
)

from tests.building_identity_helpers import (
    make_agent, make_listing, make_user, memory_db, set_identity, wsp,
)

API = "/api/v1"
SECRET = wsp(42)


@pytest.fixture
def env(monkeypatch):
    engine, Session = memory_db()
    db = Session()

    def _override_db():
        yield db

    app.dependency_overrides[get_db] = _override_db
    monkeypatch.setattr(entitlement_service, "check_rate_limit", lambda *a, **k: True)
    owner_agent, other_agent = make_agent(db), make_agent(db)
    listing = make_listing(db, agent=owner_agent, title="Linked home")
    set_identity(db, listing.id, "linked", SECRET)
    ctx = dict(
        db=db, listing=listing, owner_agent=owner_agent,
        owner=make_user(db, UserRole.AGENT, agent=owner_agent),
        other_agent=make_user(db, UserRole.AGENT, agent=other_agent),
        user=make_user(db, UserRole.USER),
        staff=make_user(db, UserRole.STAFF),
        admin=make_user(db, UserRole.ADMIN),
        client=TestClient(app),
    )
    yield ctx
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(require_insar_telemetry_principal, None)
    db.close()
    engine.dispose()


def _as(user):
    app.dependency_overrides[get_current_user] = lambda: user


def _identity(env, listing_id=None):
    return env["client"].get(f"{API}/properties/{listing_id or env['listing'].id}/building-identity")


# ---- 1. the owner -------------------------------------------------------------------------------

def test_owner_reads_the_identity(env):
    _as(env["owner"])
    r = _identity(env)
    assert r.status_code == 200
    assert r.json() == {"listing_id": env["listing"].id, "status": "linked", "wsp_id": SECRET}
    assert r.headers["cache-control"] == "no-store"


def test_owner_sees_unchecked_and_unestablished_outcomes_without_an_identity(env):
    _as(env["owner"])
    db = env["db"]
    unchecked = make_listing(db, agent=env["owner_agent"])
    assert _identity(env, unchecked.id).json() == {
        "listing_id": unchecked.id, "status": "unchecked", "wsp_id": None}
    for status, stored in (("unresolved", None), ("ambiguous", None), ("invalid", None),
                           ("unlinked", None), ("conflict", wsp(7))):
        p = make_listing(db, agent=env["owner_agent"])
        set_identity(db, p.id, status, stored)
        # `conflict` holds the disputed open reference locally; it is not the listing's building.
        assert _identity(env, p.id).json() == {"listing_id": p.id, "status": status, "wsp_id": None}


# ---- 2. everyone else ---------------------------------------------------------------------------

@pytest.mark.parametrize("who", ["other_agent", "user", "staff", "admin"])
def test_nobody_but_the_owner_reads_it(env, who):
    _as(env[who])
    r = _identity(env)
    assert r.status_code == 403
    assert "wsp:" not in r.text and SECRET not in r.text


def test_an_admin_has_no_bypass_but_still_updates_the_listing(env):
    """The admin bypass of update / delete is unchanged; it simply does not extend to the identity."""
    _as(env["admin"])
    assert _identity(env).status_code == 403
    r = env["client"].put(f"{API}/properties/{env['listing'].id}", json={"title": "Renamed"})
    assert r.status_code == 200 and r.json()["title"] == "Renamed"
    assert "wsp:" not in r.text


def test_an_admin_who_is_the_owning_agent_reads_it_as_the_owner(env):
    owner_admin = env["owner"]                 # one account per agent (users.agent_id is unique)
    owner_admin.role = UserRole.ADMIN
    env["db"].commit()
    _as(owner_admin)
    assert _identity(env).json()["wsp_id"] == SECRET


def test_unauthenticated_caller_is_refused(env):
    app.dependency_overrides.pop(get_current_user, None)
    r = _identity(env)
    assert r.status_code in (401, 403) and "wsp:" not in r.text
    r = env["client"].get(f"{API}/properties/{env['listing'].id}/building-identity",
                          headers={"Authorization": "Bearer not-a-token"})
    assert r.status_code == 401 and "wsp:" not in r.text


def test_refusals_mirror_the_owner_only_candidates_route(env):
    """Same answers as GET /insar/listing/{id}/candidates: 404 for an unknown listing, 403 for a
    listing that is not the caller's."""
    _as(env["other_agent"])
    client, lid = env["client"], env["listing"].id
    assert client.get(f"{API}/insar/listing/no-such-listing/candidates").status_code == 404
    assert _identity(env, "no-such-listing").status_code == 404
    theirs = client.get(f"{API}/insar/listing/{lid}/candidates")
    ours = _identity(env)
    assert theirs.status_code == ours.status_code == 403
    assert theirs.json() == ours.json()


def test_owner_check_has_no_admin_bypass_unit():
    import types
    from fastapi import HTTPException
    from PE.weespas.models.user import User

    def user(role, agent_id=None):
        return User(name="t", email="t@e.com", phone="1", hashed_password="x", role=role, agent_id=agent_id)

    prop = types.SimpleNamespace(agent_id="agent-1")
    verify_property_owner_only(user(UserRole.AGENT, "agent-1"), prop)          # the owner: no raise
    for other in (user(UserRole.ADMIN), user(UserRole.STAFF), user(UserRole.AGENT, "agent-2"),
                  user(UserRole.USER), user(UserRole.ADMIN, "agent-2")):
        with pytest.raises(HTTPException) as exc:
            verify_property_owner_only(other, prop)
        assert exc.value.status_code == 403
    with pytest.raises(HTTPException):          # an unowned listing has no owner to match
        verify_property_owner_only(user(UserRole.AGENT, None), types.SimpleNamespace(agent_id=None))


# ---- 3. public responses ------------------------------------------------------------------------

def test_listing_schemas_have_no_identity_field():
    for model in (PropertyResponse, PropertyListResponse, PropertyShortResponse):
        fields = set(getattr(model, "model_fields", None) or model.__fields__)
        assert not {f for f in fields if "wsp" in f or "building_identity" in f}, model.__name__


def _public_calls(env):
    client, listing = env["client"], env["listing"]
    lat, lon = float(listing.address.latitude), float(listing.address.longitude)
    return {
        "detail": client.get(f"{API}/properties/{listing.id}"),
        "search": client.get(f"{API}/properties/search/query", params={"q": "Linked"}),
        "nearby": client.get(f"{API}/properties/nearby",
                             params={"latitude": lat, "longitude": lon, "radius": 5}),
        "filter": client.post(f"{API}/properties/filter", json={}),
        "filter-geo": client.post(f"{API}/properties/filter",
                                  json={"latitude": lat, "longitude": lon, "radius": 5}),
        "featured": client.get(f"{API}/properties/featured"),
        "related": client.post(f"{API}/properties/related", json={"source_ids": [listing.id]}),
        "agent-public": client.get(f"{API}/agents/public/{env['owner_agent'].id}/properties"),
    }


@pytest.mark.parametrize("caller", ["anonymous", "user", "other_agent", "admin", "owner"])
def test_no_public_listing_response_carries_the_identity(env, caller):
    """Not even to the owner: the identity leaves only through the owner route."""
    app.dependency_overrides.pop(get_current_user, None)
    if caller != "anonymous":
        _as(env[caller])
    # A second linked listing nearby, so `related` / list payloads have something to show.
    neighbour = make_listing(env["db"], agent=env["owner_agent"], title="Linked neighbour",
                             lat=-1.283999, lon=36.823999)
    set_identity(env["db"], neighbour.id, "linked", wsp(43))

    seen_listing = set()
    for name, r in _public_calls(env).items():
        assert r.status_code == 200, (name, r.status_code, r.text[:300])
        assert "wsp:" not in r.text and "wsp_id" not in r.text, name
        if env["listing"].id in r.text or neighbour.id in r.text:
            seen_listing.add(name)
    # The check is not vacuous: the linked listings really are in these payloads.
    assert {"detail", "search", "nearby", "filter", "filter-geo"} <= seen_listing


def test_public_detail_still_fuzzes_the_coordinates(env):
    """The premise this privacy rule extends: the exact point is not in the public detail."""
    body = env["client"].get(f"{API}/properties/{env['listing'].id}").json()
    exact = (float(env["listing"].address.latitude), float(env["listing"].address.longitude))
    assert (body["address"]["latitude"], body["address"]["longitude"]) != exact


# ---- 4. shops on the map ------------------------------------------------------------------------

def test_shops_near_does_not_return_the_listings_identity(env, monkeypatch):
    db, listing = env["db"], env["listing"]
    db.add(BuildingLink(listing_id=listing.id, aoi_code="huruma", insar_building_id=100,
                        match_method="pip", match_confidence=1.0))
    db.commit()
    app.dependency_overrides[require_insar_telemetry_principal] = \
        lambda: TelemetryPrincipal(sub=env["user"].id, sid="sid-1", epoch=0)
    # A commerce that does not know the shop's building: the listing's identity must not fill in.
    monkeypatch.setattr(commerce_read_client, "shops_by_property", lambda *a, **k: [
        {"property_uuid": listing.id, "shop_id": "shop-1", "name": "Duka", "category": "grocery"}])

    r = env["client"].get(f"{API}/insar/shops/near", params={"aoi": "huruma"})
    assert r.status_code == 200
    body = r.json()
    assert len(body["shops"]) == 1 and "wsp_id" not in body["shops"][0]      # the route returns no identity at all
    assert SECRET not in r.text and "wsp:" not in r.text


# ---- 5. logs ------------------------------------------------------------------------------------

def test_nothing_about_the_identity_is_logged(env, caplog):
    caplog.set_level(logging.DEBUG)
    _as(env["owner"])
    assert _identity(env).status_code == 200
    _as(env["admin"])
    assert _identity(env).status_code == 403
    assert _identity(env, "no-such-listing").status_code == 404
    logged = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "wsp:" not in logged
