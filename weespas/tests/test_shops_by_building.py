"""GET /insar/shops/by-building — the shops in ONE building, by its permanent identity
(M5.2 Workstream 2), and the commerce read client behind it.

A building is named by exactly one of `wsp_id`, `listing_id` (owner only) or `shop_id`. The
commerce S2S reads are monkeypatched (as in tests/test_shops_on_map.py): this suite asserts the
RESOLUTION and its guarantees. Properties under test:

  1. the same building gives the same shops whichever way it is named; two shops in one building
     are both returned;
  2. only `resolved` asks commerce: an unresolved / ambiguous / conflict / invalid / unchecked
     listing returns no shops and makes NO commerce call — there is no fallback by proximity, AOI
     or the property stitch;
  3. a listing_id from anyone but its owning agent (another agent, an ordinary user, an admin) is
     answered exactly like an unknown listing, and so is a withdrawn listing;
  4. an unknown shop is unresolved; a shop commerce did not link is not a building;
  5. a non-canonical wsp_id, and zero or several references, are 422;
  6. a commerce failure degrades to `shops: []`, `partial: true`;
  7. telemetry-gated and rate-limited like /insar/shops/near;
  8. the client: paths, bodies, the 404 → None rule, the batch cap, and errors that never carry an
     identifier.
"""
import logging

import pytest
import requests
from fastapi.testclient import TestClient

from PE.weespas.core.database import get_db
from PE.weespas.main import app
from PE.weespas.models.insar_link import BuildingLink
from PE.weespas.models.user import UserRole
from PE.weespas.services import commerce_read_client, entitlement_service
from PE.weespas.services.auth_service import TelemetryPrincipal, require_insar_telemetry_principal

from tests.building_identity_helpers import (
    make_agent, make_listing, make_user, memory_db, set_identity, wsp,
)

URL = "/api/v1/insar/shops/by-building"
B1, B2 = wsp(1), wsp(2)


class Commerce:
    """A stand-in for commerce: which shop is in which building, and every call made to it."""

    def __init__(self):
        # shop_id -> (wsp_id | None, status, name, category)
        self.shops = {
            "shop-a": (B1, "linked", "Duka la Juma", "grocery"),
            "shop-b": (B1, "linked", "Salon Pendo", None),
            "shop-c": (B2, "linked", "Other building", "hardware"),
            "shop-unresolved": (None, "unresolved", "Nowhere", None),
            "shop-conflict": (B1, "conflict", "Disputed", None),
            "shop-unchecked": (None, "unchecked", "New", None),
        }
        self.by_building_calls: list = []
        self.shop_calls: list = []
        self.fail_by_building = False
        self.fail_shop = False

    def shops_by_building(self, user_id, role, wsp_ids, *, sid=None, epoch=0):
        self.by_building_calls.append((user_id, role, list(wsp_ids), sid, epoch))
        if self.fail_by_building:
            raise commerce_read_client.CommerceReadError("shops_by_building request failed: Timeout")
        return [{"wsp_id": w, "shop_id": sid_, "name": name, "category": cat, "property_uuid": None}
                for sid_, (w, status, name, cat) in self.shops.items()
                if status == "linked" and w in wsp_ids]

    def shop_building(self, user_id, role, shop_id, *, sid=None, epoch=0):
        self.shop_calls.append((user_id, role, shop_id, sid, epoch))
        if self.fail_shop:
            raise commerce_read_client.CommerceReadError("shop_building request failed: Timeout")
        if shop_id not in self.shops:
            return None
        w, status, _name, _cat = self.shops[shop_id]
        return {"shop_id": shop_id, "wsp_id": w, "status": status}

    @property
    def calls(self) -> int:
        return len(self.by_building_calls) + len(self.shop_calls)


@pytest.fixture
def env(monkeypatch):
    engine, Session = memory_db()
    db = Session()

    def _override_db():
        yield db

    app.dependency_overrides[get_db] = _override_db
    monkeypatch.setattr(entitlement_service, "check_rate_limit", lambda *a, **k: True)
    commerce = Commerce()
    monkeypatch.setattr(commerce_read_client, "shops_by_building", commerce.shops_by_building)
    monkeypatch.setattr(commerce_read_client, "shop_building", commerce.shop_building)

    def _no_stitch(*a, **k):                    # the property stitch must never be a fallback
        raise AssertionError("shops_by_property must not be called by /shops/by-building")
    monkeypatch.setattr(commerce_read_client, "shops_by_property", _no_stitch)

    owner_agent, other_agent = make_agent(db), make_agent(db)
    listing = make_listing(db, agent=owner_agent)
    set_identity(db, listing.id, "linked", B1)
    ctx = dict(
        db=db, commerce=commerce, listing=listing, owner_agent=owner_agent,
        owner=make_user(db, UserRole.AGENT, agent=owner_agent),
        other_agent=make_user(db, UserRole.AGENT, agent=other_agent),
        user=make_user(db, UserRole.USER),
        admin=make_user(db, UserRole.ADMIN),
        client=TestClient(app),
    )
    _as(ctx["owner"])
    yield ctx
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(require_insar_telemetry_principal, None)
    db.close()
    engine.dispose()


def _as(user):
    app.dependency_overrides[require_insar_telemetry_principal] = \
        lambda: TelemetryPrincipal(sub=user.id, sid="sid-1", epoch=3)


def _get(env, **params):
    return env["client"].get(URL, params=params)


EXPECTED_B1 = [
    {"shop_id": "shop-a", "name": "Duka la Juma", "category": "grocery", "wsp_id": B1},
    {"shop_id": "shop-b", "name": "Salon Pendo", "category": None, "wsp_id": B1},
]


# ---- 1. one building, three ways to name it ------------------------------------------------------

def test_the_three_reference_kinds_agree_for_one_building(env):
    by_wsp = _get(env, wsp_id=B1).json()
    by_listing = _get(env, listing_id=env["listing"].id).json()
    by_shop = _get(env, shop_id="shop-a").json()
    by_other_shop = _get(env, shop_id="shop-b").json()

    assert by_wsp == {"reference": {"kind": "wsp_id", "id": B1}, "resolution": "resolved",
                      "wsp_id": B1, "shops": EXPECTED_B1, "partial": False}
    assert by_listing["reference"] == {"kind": "listing", "id": env["listing"].id}
    assert by_shop["reference"] == {"kind": "shop", "id": "shop-a"}
    for body in (by_listing, by_shop, by_other_shop):
        assert body["resolution"] == "resolved" and body["wsp_id"] == B1 and body["partial"] is False
        assert body["shops"] == EXPECTED_B1          # both shops of the building, same order
    # Every lookup asked commerce about exactly that one building.
    assert [c[2] for c in env["commerce"].by_building_calls] == [[B1]] * 4


def test_another_building_gives_its_own_shops_and_an_empty_building_none(env):
    assert [s["shop_id"] for s in _get(env, wsp_id=B2).json()["shops"]] == ["shop-c"]
    empty = _get(env, wsp_id=wsp(30)).json()
    assert empty["resolution"] == "resolved" and empty["shops"] == [] and empty["partial"] is False


def test_the_s2s_read_is_least_privilege_and_bound_to_the_callers_session(env):
    _get(env, shop_id="shop-a")
    assert env["commerce"].shop_calls == [(env["owner"].id, "user", "shop-a", "sid-1", 3)]
    assert env["commerce"].by_building_calls == [(env["owner"].id, "user", [B1], "sid-1", 3)]


def test_rows_commerce_attributes_to_another_building_or_malformed_rows_are_dropped(env, monkeypatch):
    monkeypatch.setattr(commerce_read_client, "shops_by_building", lambda *a, **k: [
        {"wsp_id": B1, "shop_id": "shop-a", "name": "Duka", "category": "grocery"},
        {"wsp_id": B2, "shop_id": "shop-x", "name": "Wrong building"},
        {"shop_id": "shop-y", "name": "No building"},
        {"wsp_id": B1, "shop_id": None, "name": "No id"},
        {"wsp_id": B1, "shop_id": "shop-z"},
        {"wsp_id": B1, "shop_id": "shop-a", "name": "Duplicate"},
    ])
    assert _get(env, wsp_id=B1).json()["shops"] == [
        {"shop_id": "shop-a", "name": "Duka", "category": "grocery", "wsp_id": B1}]


def test_m7_every_shop_is_a_separate_item_with_its_own_business_and_nothing_private(env, monkeypatch):
    """M7 / WP-C7: commerce attributes each shop of a building to ITS business. Three shops of two
    businesses stay three items; the published location details ride along; a field commerce never
    sends (a registration reference, an owner) cannot appear — only the named fields are passed."""
    monkeypatch.setattr(commerce_read_client, "shops_by_building", lambda *a, **k: [
        {"wsp_id": B1, "shop_id": "shop-a", "business_id": "biz-1", "name": "Duka", "category": "grocery",
         "floor": "G", "unit": "3", "shop_number": None, "entrance": None, "wayfinding": None},
        {"wsp_id": B1, "shop_id": "shop-b", "business_id": "biz-1", "name": "Duka annex", "category": None,
         "floor": "1", "unit": "12", "entrance": "north gate"},
        {"wsp_id": B1, "shop_id": "shop-z", "business_id": "biz-2", "name": "Chemist", "category": None,
         "floor": "G", "unit": "3", "registration_reference": "PVT-1", "owner_user_uuid": "user-9",
         "legal_name": "Chemist Limited"},
    ])
    body = _get(env, wsp_id=B1).json()
    assert body["shops"] == [
        {"shop_id": "shop-a", "name": "Duka", "category": "grocery", "wsp_id": B1, "business_id": "biz-1",
         "floor": "G", "unit": "3"},
        {"shop_id": "shop-b", "name": "Duka annex", "category": None, "wsp_id": B1, "business_id": "biz-1",
         "floor": "1", "unit": "12", "entrance": "north gate"},
        {"shop_id": "shop-z", "name": "Chemist", "category": None, "wsp_id": B1, "business_id": "biz-2",
         "floor": "G", "unit": "3"},
    ]
    assert "PVT-1" not in str(body) and "user-9" not in str(body) and "Limited" not in str(body)


def test_m7_a_shop_held_for_building_review_is_not_a_building(env):
    env["commerce"].shops["shop-review"] = (B1, "review", "Under review", None)
    body = _get(env, shop_id="shop-review").json()
    assert body["resolution"] == "conflict" and body["wsp_id"] is None and body["shops"] == []
    assert env["commerce"].by_building_calls == []


# ---- 2. nothing established → nothing returned, nothing asked ------------------------------------

@pytest.mark.parametrize("status,stored,resolution", [
    ("unresolved", None, "unresolved"),
    ("ambiguous", None, "ambiguous"),
    ("conflict", B1, "conflict"),              # holds the disputed open reference — not a building
    ("invalid", None, "invalid"),
    ("unlinked", None, "unchecked"),
    (None, None, "unchecked"),                 # no twin result was ever applied
    ("linked", "wsp:building:not-canonical", "invalid"),
])
def test_an_unestablished_listing_returns_no_shops_and_makes_no_commerce_call(env, status, stored, resolution):
    db = env["db"]
    p = make_listing(db, agent=env["owner_agent"])       # same point as the linked listing
    if status is not None:
        set_identity(db, p.id, status, stored)
    # Temptations for a fallback: the listing is stitched to an InSAR building in an AOI.
    db.add(BuildingLink(listing_id=p.id, aoi_code="huruma", insar_building_id=100,
                        match_method="pip", match_confidence=1.0))
    db.commit()

    body = _get(env, listing_id=p.id).json()
    assert body == {"reference": {"kind": "listing", "id": p.id}, "resolution": resolution,
                    "wsp_id": None, "shops": [], "partial": False}
    assert env["commerce"].calls == 0


# ---- 3. a listing is its owner's reference only --------------------------------------------------

@pytest.mark.parametrize("who", ["other_agent", "user", "admin"])
def test_a_non_owner_listing_id_is_indistinguishable_from_an_unknown_listing(env, who):
    _as(env[who])
    theirs = _get(env, listing_id=env["listing"].id)
    unknown = _get(env, listing_id="no-such-listing")

    def shape(r):
        body = r.json()
        body["reference"]["id"] = "<id>"
        return r.status_code, body

    assert shape(theirs) == shape(unknown) == (200, {
        "reference": {"kind": "listing", "id": "<id>"}, "resolution": "unresolved",
        "wsp_id": None, "shops": [], "partial": False})
    assert B1 not in theirs.text and "wsp:" not in theirs.text
    assert env["commerce"].calls == 0


def test_a_withdrawn_listing_is_ignored_even_for_its_owner(env):
    env["listing"].is_active = False
    env["db"].commit()
    body = _get(env, listing_id=env["listing"].id).json()
    assert body["resolution"] == "unresolved" and body["wsp_id"] is None and body["shops"] == []
    assert env["commerce"].calls == 0


def test_the_owner_is_told_their_listings_building(env):
    assert _get(env, listing_id=env["listing"].id).json()["wsp_id"] == B1


# ---- 4. shops ------------------------------------------------------------------------------------

def test_an_unknown_shop_is_unresolved(env):
    body = _get(env, shop_id="no-such-shop").json()
    assert body == {"reference": {"kind": "shop", "id": "no-such-shop"}, "resolution": "unresolved",
                    "wsp_id": None, "shops": [], "partial": False}
    assert env["commerce"].by_building_calls == []


@pytest.mark.parametrize("shop_id,resolution", [
    ("shop-unresolved", "unresolved"), ("shop-conflict", "conflict"), ("shop-unchecked", "unchecked")])
def test_a_shop_commerce_did_not_link_is_not_a_building(env, shop_id, resolution):
    body = _get(env, shop_id=shop_id).json()
    assert body["resolution"] == resolution and body["wsp_id"] is None and body["shops"] == []
    assert env["commerce"].by_building_calls == []


def test_a_linked_shop_without_a_canonical_identity_is_invalid(env):
    env["commerce"].shops["shop-odd"] = ("building-17", "linked", "Odd", None)
    body = _get(env, shop_id="shop-odd").json()
    assert body["resolution"] == "invalid" and body["wsp_id"] is None and body["shops"] == []
    assert env["commerce"].by_building_calls == []


def test_a_shop_id_that_is_not_an_identifier_is_unresolved_without_a_call(env):
    for bad in ("../by-building", "a/b", "shop a", "."):
        body = _get(env, shop_id=bad).json()
        assert body["resolution"] == "unresolved" and body["shops"] == []
    assert env["commerce"].calls == 0


# ---- 5. 422 --------------------------------------------------------------------------------------

@pytest.mark.parametrize("bad", [
    "wsp:building:01HZX5K3QJ8M9N2P4R6S7T8V0", "wsp:building:81HZX5K3QJ8M9N2P4R6S7T8V01",
    "wsp:building:01hzx5k3qj8m9n2p4r6s7t8v01", "building-17", "wsp:building:01HZX5K3QJ8M9N2P4R6S7T8VIL",
])
def test_a_non_canonical_wsp_id_is_422(env, bad):
    assert _get(env, wsp_id=bad).status_code == 422
    assert env["commerce"].calls == 0


@pytest.mark.parametrize("params", [
    {}, {"wsp_id": B1, "shop_id": "shop-a"}, {"wsp_id": B1, "listing_id": "x"},
    {"listing_id": "x", "shop_id": "shop-a"}, {"wsp_id": B1, "listing_id": "x", "shop_id": "shop-a"},
    {"wsp_id": ""},
])
def test_zero_or_several_references_are_422(env, params):
    assert _get(env, **params).status_code == 422
    assert env["commerce"].calls == 0


# ---- 6. commerce failure -------------------------------------------------------------------------

@pytest.mark.parametrize("params", [{"wsp_id": B1}, {"shop_id": "shop-a"}, {"listing_id": "LISTING"}])
def test_a_commerce_failure_degrades_to_partial(env, params, caplog):
    caplog.set_level(logging.DEBUG)
    env["commerce"].fail_by_building = True
    if "listing_id" in params:
        params = {"listing_id": env["listing"].id}
    r = _get(env, **params)
    body = r.json()
    assert r.status_code == 200
    assert body["shops"] == [] and body["partial"] is True and body["resolution"] == "resolved"
    assert "wsp:" not in "\n".join(rec.getMessage() for rec in caplog.records)


def test_a_failed_shop_lookup_degrades_to_partial_and_asks_nothing_more(env):
    env["commerce"].fail_shop = True
    body = _get(env, shop_id="shop-a").json()
    assert body == {"reference": {"kind": "shop", "id": "shop-a"}, "resolution": "unresolved",
                    "wsp_id": None, "shops": [], "partial": True}
    assert env["commerce"].by_building_calls == []


# ---- 7. gate and throttle ------------------------------------------------------------------------

def test_requires_the_telemetry_token(env):
    app.dependency_overrides.pop(require_insar_telemetry_principal, None)
    assert _get(env, wsp_id=B1).status_code in (401, 403)
    assert env["commerce"].calls == 0


def test_rate_limit_refuses_before_any_work(env, monkeypatch):
    seen = {}

    def limited(action, identity, *, max_hits, window_seconds):
        seen.update(action=action, identity=identity)
        return False

    monkeypatch.setattr(entitlement_service, "check_rate_limit", limited)
    assert _get(env, wsp_id=B1).status_code == 429
    assert seen == {"action": "shops_by_building", "identity": env["owner"].id}
    assert env["commerce"].calls == 0


# ---- 8. the commerce read client -----------------------------------------------------------------

class _Resp:
    def __init__(self, status=200, body=None, text=None):
        self.status_code, self._body, self._text = status, body, text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} for url with wsp:building:SECRET")

    def json(self):
        if self._text is not None:
            raise ValueError("not json")
        return self._body


@pytest.fixture
def http(monkeypatch):
    sent = []
    state = {"resp": _Resp(body={"shops": []}), "exc": None}

    def _send(method):
        def call(url, **kw):
            sent.append((method, url, kw))
            if state["exc"] is not None:
                raise state["exc"]
            return state["resp"]
        return call

    monkeypatch.setattr(commerce_read_client.requests, "post", _send("POST"))
    monkeypatch.setattr(commerce_read_client.requests, "get", _send("GET"))
    monkeypatch.setattr(commerce_read_client, "create_commerce_token",
                        lambda user_id, role, scopes=None, epoch=0, sid=None:
                        f"tok:{user_id}:{role}:{','.join(scopes)}:{epoch}:{sid}")
    return sent, state


def test_client_shops_by_building_request_and_response(http):
    sent, state = http
    rows = [{"wsp_id": B1, "shop_id": "s1", "name": "N", "category": None, "property_uuid": None}, "junk"]
    state["resp"] = _Resp(body={"shops": rows, "truncated": False})
    out = commerce_read_client.shops_by_building("u1", "user", [B1, B2], sid="sid-9", epoch=4)

    assert out == rows[:1]
    method, url, kw = sent[0]
    assert method == "POST" and url.endswith("/api/v1/shops/by-building")
    assert kw["json"] == {"wsp_ids": [B1, B2]}
    assert kw["headers"] == {"Authorization": "Bearer tok:u1:user:read:feed:4:sid-9"}
    assert kw["timeout"] == commerce_read_client.settings.commerce_read_timeout_s


def test_client_shops_by_building_bounds(http):
    sent, _ = http
    assert commerce_read_client.shops_by_building("u1", "user", []) == []
    with pytest.raises(ValueError):
        commerce_read_client.shops_by_building("u1", "user", [wsp(i) for i in range(51)])
    assert sent == []
    commerce_read_client.shops_by_building("u1", "user", [wsp(i) for i in range(50)])
    assert len(sent) == 1


@pytest.mark.parametrize("failure", ["timeout", "http-500", "non-json", "no-list", "not-object"])
def test_client_failures_raise_commerce_read_error_without_an_identifier(http, failure):
    _sent, state = http
    if failure == "timeout":
        state["exc"] = requests.Timeout(f"timed out asking about {B1}")
    else:
        state["resp"] = {"http-500": _Resp(500), "non-json": _Resp(text="<html>"),
                         "no-list": _Resp(body={"shops": None}), "not-object": _Resp(body=[1])}[failure]
    with pytest.raises(commerce_read_client.CommerceReadError) as exc:
        commerce_read_client.shops_by_building("u1", "user", [B1])
    assert "wsp:" not in str(exc.value)
    if failure != "no-list":
        with pytest.raises(commerce_read_client.CommerceReadError) as exc:
            commerce_read_client.shop_building("u1", "user", "shop-a")
        assert "wsp:" not in str(exc.value)


def test_client_shop_building(http):
    sent, state = http
    state["resp"] = _Resp(body={"shop_id": "shop-a", "wsp_id": B1, "status": "linked"})
    assert commerce_read_client.shop_building("u1", "user", "shop-a", sid="s", epoch=1) == {
        "shop_id": "shop-a", "wsp_id": B1, "status": "linked"}
    method, url, kw = sent[0]
    assert method == "GET" and url.endswith("/api/v1/shops/shop-a/building")
    assert kw["headers"] == {"Authorization": "Bearer tok:u1:user:read:feed:1:s"}

    state["resp"] = _Resp(body={"shop_id": "shop-a", "wsp_id": None, "status": "unchecked"})
    assert commerce_read_client.shop_building("u1", "user", "shop-a")["wsp_id"] is None
    state["resp"] = _Resp(404, body={"detail": "Shop not found"})
    assert commerce_read_client.shop_building("u1", "user", "gone") is None
    assert commerce_read_client.shop_building("u1", "user", "") is None
    assert len(sent) == 3                                  # the empty id made no call

    # The id is one path segment: it cannot address another commerce route.
    commerce_read_client.shop_building("u1", "user", "x/../../admin")
    assert sent[-1][1].endswith("/api/v1/shops/x%2F..%2F..%2Fadmin/building")

    for malformed in ({"wsp_id": 7, "status": "linked"}, {"wsp_id": B1}, {"wsp_id": B1, "status": None}):
        state["resp"] = _Resp(body=malformed)
        with pytest.raises(commerce_read_client.CommerceReadError):
            commerce_read_client.shop_building("u1", "user", "shop-a")


def test_client_shops_by_property_passes_the_shops_wsp_id_through_and_tolerates_its_absence(http):
    _sent, state = http
    with_id = {"property_uuid": "p1", "shop_id": "s1", "name": "N", "category": None, "wsp_id": B1}
    null_id = {"property_uuid": "p2", "shop_id": "s2", "name": "N", "category": None, "wsp_id": None}
    legacy = {"property_uuid": "p3", "shop_id": "s3", "name": "N", "category": None}   # older commerce
    state["resp"] = _Resp(body={"shops": [with_id, null_id, legacy]})
    assert commerce_read_client.shops_by_property("u1", "user", ["p1", "p2", "p3"]) == [with_id, null_id, legacy]
