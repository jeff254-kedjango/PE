"""AC-C8-3 — public discovery works WITHOUT any shop context and carries no private field.

Every route that declares ``discovery`` (core/permissions.py) is called by a signed-in person who owns no business
and holds no membership — there is no shop context to resolve, and none is needed. For each response:

  * it answers (200);
  * its FIELD SET is exactly the reviewed one below (``PUBLISHED``) — a field added to a public response fails this
    test until it is reviewed against the published-field list (15-commerce-development-plan §14.2);
  * no NEVER-PUBLIC field appears: stock quantities, supplier data, sales and finance figures, staff and membership
    data, customer records, conversations, presence entries, registration references — by field name AND by value
    (the private values of the business are seeded and searched for in every response).

What this suite does NOT claim (reported, not hidden): several fields that were public before WP-C8 are not named
in §14.2's list — ``BEYOND_14_2`` enumerates them per route. Removing one changes a customer-facing response and is
the Owner's decision (OD-25 for the WeesStock figures of consenting sellers); this suite pins them so that the set
cannot grow silently.
"""
import pytest

from PE.commerce.core import permissions as perms
from PE.commerce.main import app
from PE.commerce.models.governance import Membership
from PE.commerce.models.business import Business

from .governance_support import (
    API, LEGAL_NAME, PRIVATE_INQUIRY, REGISTRATION, auth, build_business, make_client,
)
from .test_tenant_isolation_api import _private_values, _request

OWNER, MANAGER, STAFF, INVITED, BUYER, VISITOR = "pub-owner", "pub-mgr", "pub-staff", "pub-inv", "pub-buyer", "pub-visitor"

# Field NAMES that must never be in a public response (§14.2 "Never public").
NEVER_PUBLIC = {
    # stock quantities
    "stock_qty", "low_stock_threshold", "is_low_stock", "stock", "quantity",
    # supplier data and prices
    "supplier", "supplier_id", "supplier_price_cents", "cost_cents",
    # staff and membership data
    "membership_id", "memberships", "members", "duty_profile", "invited_by", "invitee_user_uuid", "granted_by",
    "revoked_by", "invitation_id", "approval_id", "approver_user_uuid", "actor_user_uuid",
    # customer records and conversations
    "buyer_uuid", "from_user_uuid", "from_user_name", "reviewer_uuid", "viewer_uuid", "message", "order_id",
    # presence entries
    "session_id", "last_heartbeat_at", "last_lat", "last_lng", "viewing_listing_id",
    # registration references and the private business record
    "registration_reference", "registration_reference_key", "legal_name", "owner_user_uuid", "user_uuid",
}
# Sales and finance figures: never public — except, for a seller who CONSENTED to the WeesStock market, on the two
# WeesStock routes (the consent is enforced by the database; whether those figures stay published is OD-25).
FINANCE = {"revenue_cents", "recent_revenue_cents", "avg_order_value_cents", "settled_orders", "failed_orders",
           "gross_cents", "commission_cents", "net_to_seller_cents", "series_cents", "unique_buyers", "repeat_buyers",
           "fulfilment_rate", "repeat_rate", "inquiries"}
WEESSTOCK = ("/api/v1/weesstock/markets", "/api/v1/weesstock/markets/{seller_id}")

SHOP_CARD = {"id", "seller_id", "business_id", "name", "description", "contact", "avatar_url", "banner_url",
             "category", "handle", "property_uuid", "wsp_id", "building_identity_status", "location_status", "lat",
             "lng", "created_at"}
PUBLIC_LISTING = {"id", "shop_id", "seller_id", "title", "description", "price_cents", "currency", "media_urls",
                  "pricing_mode", "post_kind", "lat", "lng", "created_at"}
STOREFRONT = SHOP_CARD | PUBLIC_LISTING | {"shops", "shop", "listings", "display_name", "rating", "review_count"}
# M9 / WP-C9: the public catalogue item (schemas/operations.py PublicItemOut, its variants and the applied offer)
PUBLIC_ITEM = {"id", "shop_id", "business_id", "title", "description", "media_urls", "item_kind", "product_category",
               "currency", "pricing_mode", "price_cents", "effective_price_cents", "offer", "in_stock",
               "has_variants", "variants", "name", "attributes", "kind", "percent_off", "amount_off_cents",
               "ends_at"}
# M11 / WP-C11 (schemas/discovery.py): the shop card of the public discovery contract
DISCOVERY_CARD = {"shop_id", "business_id", "trading_name", "name", "shop_category", "description", "media",
                  "avatar_url", "banner_url", "location", "status", "lat", "lng", "basis", "building", "wsp_id",
                  "floor", "unit", "shop_number", "entrance", "wayfinding", "neighbourhood", "slug", "rating",
                  "average", "count", "available", "scope",
                  # 2026-12-17 (WP-C11): synthetic provenance of the card — development-generated or not (no person)
                  "provenance", "development_data"}
DISCOVERY_PAGE = DISCOVERY_CARD | {"format", "shops", "next_cursor", "neighbourhood_basis"}
DISCOVERY_DETAIL = DISCOVERY_CARD | {"format", "hours", "state", "open_now", "next_change_at", "fulfilment",
                                     "collection_offered", "delivery_offered"}
DISCOVERY_NEIGHBOURHOODS = {"format", "neighbourhoods", "slug", "name", "neighbourhood_basis", "wards", "available",
                            "reason"}
PUBLISHED = {
    "/api/v1/boosts/tiers": {"tiers", "tier", "scope_kind", "radius_m", "daily_free_cap", "duration_default_seconds",
                             "price_kes"},
    "/api/v1/feed": {"items", "next_cursor", "widened", "immediate_count", "nearest_distance_m", "id", "shop_id",
                     "seller_id", "title", "description", "price_cents", "currency", "media_urls", "created_at",
                     "distance_m", "score", "save_count", "saved_by_me", "comment_count", "is_promoted",
                     "is_sponsored", "boost_tier", "is_short_video", "post_kind", "property_uuid", "seller_rating",
                     "seller_review_count", "shop_name", "shop_avatar_url", "shop_category"},
    "/api/v1/flash-sales": None,                 # empty in this fixture: checked by the never-public rules only
    "/api/v1/quick-buys": None,
    "/api/v1/trending": None,
    "/api/v1/search": None,
    "/api/v1/listings/{listing_id}/comments": {"items", "next_cursor", "id", "listing_id", "author_uuid",
                                               "author_name", "body", "created_at", "like_count", "liked_by_me"},
    "/api/v1/permissions/catalogue": None,       # reference data about no business (tests/test_permission_engine.py)
    "/api/v1/sellers/{seller_id}/reviews": {"items", "next_cursor", "summary", "average", "count", "id", "seller_id",
                                            "listing_id", "rating", "body", "created_at"},
    "/api/v1/sellers/{seller_id}/storefront": STOREFRONT,
    "/api/v1/shops/@{handle}/storefront": STOREFRONT,
    "/api/v1/shops/by-building": {"shops", "truncated"},
    "/api/v1/shops/by-property": {"shops"},
    "/api/v1/shops/handle-available": {"handle", "available", "reason"},
    "/api/v1/shops/{shop_id}/building": {"shop_id", "wsp_id", "status"},
    "/api/v1/shops/{shop_id}/profile": {"shop_id", "seller_id", "name", "description", "contact", "avatar_url",
                                        "banner_url", "category", "property_uuid", "follower_count", "following",
                                        "rating", "review_count",
                                        # 2026-12-19: the storefront hero slides — published shop MEDIA (§14.2)
                                        "hero_media", "kind", "url", "alt"},
    "/api/v1/weesstock/markets": None,
    "/api/v1/weesstock/markets/{seller_id}": None,
    # --- M9 / WP-C9 (reviewed 2026-12-07 against §14.2: published name, description, media, category, variant
    # names, public price, availability as in / out of stock — never the quantity; opening hours) ---
    "/api/v1/catalogue/categories": {"categories", "slug", "name", "kind"},
    "/api/v1/catalogue/items/{listing_id}": PUBLIC_ITEM,
    "/api/v1/shops/{shop_id}/items": PUBLIC_ITEM | {"items", "next_cursor"},
    "/api/v1/shops/{shop_id}/hours": {"shop_id", "timezone", "weekly", "exceptions", "status", "fulfilment",
                                      "date", "closed", "opens", "closes", "note", "weekday", "overnight", "state",
                                      "open_now", "next_change_at", "next_change_local", "evaluated_at",
                                      "collection_offered", "delivery_offered", "preparation_minutes"},
    # --- M11 / WP-C11: the public discovery contract pe-commerce-discovery/1 (reviewed against §14.2 and OD-25;
    # the full allow-list and its proofs: tests/test_discovery_public_fields.py) ---
    "/api/v1/discovery/contract": None,          # reference data about no business
    "/api/v1/discovery/neighbourhoods": DISCOVERY_NEIGHBOURHOODS,
    "/api/v1/discovery/shops": DISCOVERY_PAGE,
    "/api/v1/discovery/shops/{shop_id}": DISCOVERY_DETAIL | {"shop"},
    "/api/v1/discovery/products": DISCOVERY_PAGE | PUBLIC_ITEM | {"products", "shop"},
    "/api/v1/discovery/buildings": DISCOVERY_CARD | {"format", "buildings", "shops", "truncated", "building_rule"},
    "/api/v1/discovery/street": DISCOVERY_CARD | {"format", "shops", "truncated", "street", "along_m", "offset_m",
                                                  "length_m", "width_m", "points"},
    "/api/v1/discovery/compare/{shop_id}": DISCOVERY_DETAIL | {"shops", "catalogue", "published_items",
                                                               "product_categories", "price_range_cents", "min",
                                                               "max", "currency"},
    # DEVELOPMENT ONLY (404 in production and unless COMMERCE_DISCOVERY_DEV_PLACEMENTS=1): labelled simulated
    # placements of seeded shops — no M4 candidate id, tile reference or run id
    "/api/v1/discovery/dev/placements": {"format", "simulated", "label", "statement", "placements", "shop_id", "name",
                                         "lat", "lng", "county_code", "truncated"},
}
# Public before WP-C8 and NOT named in §14.2's published list — pinned, reported, not removed here.
BEYOND_14_2 = {
    "shop card / storefront": ["seller_id", "contact", "handle", "lat", "lng", "created_at", "property_uuid",
                               "building_identity_status", "location_status", "display_name"],
    "listing": ["seller_id", "pricing_mode", "post_kind", "lat", "lng", "created_at", "currency"],
    "feed": ["distance_m", "score", "save_count", "comment_count", "boost_tier", "is_sponsored", "is_promoted"],
    "shop profile": ["follower_count", "following", "contact"],
    "comment thread": ["author_uuid", "author_name"],
    "WeesStock market (consenting sellers only; OD-25)": sorted(FINANCE),
    # M9 / WP-C9 — NEW public fields that §14.2's list does not name literally (it names "public price",
    # "category", "variant names", "availability", "opening hours"): reported for the Owner, not hidden
    "M9 public item": ["item_kind", "pricing_mode", "currency", "effective_price_cents", "offer", "has_variants",
                       "attributes", "percent_off", "amount_off_cents", "ends_at"],
    "M9 public hours": ["timezone", "status", "fulfilment", "collection_offered", "delivery_offered",
                        "preparation_minutes", "note"],
    # M11 / WP-C11 — discovery card fields §14.2 does not name literally: the shop's own published point (public on
    # the shop card since before WP-C8), its neighbourhood (a Commerce rectangle, NOT a ward), the rating's basis
    # and scope words, the street position along a client-supplied line, and the PUBLIC catalogue summary of the
    # comparison (a count and a price range of items anybody can list) — reported for the Owner, not hidden
    "M11 discovery card": ["location (status, lat, lng, basis)", "neighbourhood", "rating.basis", "rating.scope",
                           "street (along_m, offset_m)", "catalogue (published_items, product_categories, "
                           "price_range_cents, currency)", "fulfilment"],
}


def _keys(value) -> set:
    out = set()
    if isinstance(value, dict):
        for k, v in value.items():
            out.add(k)
            out |= _keys(v)
    elif isinstance(value, list):
        for v in value:
            out |= _keys(v)
    return out


@pytest.fixture
def client(db_session):
    yield make_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def business(client, db_session):
    w = build_business(client, db_session, "B", OWNER, MANAGER, STAFF, INVITED, BUYER)
    r = client.post(f"{API}/weesstock/me/listing", json={"listed": True}, headers=auth(OWNER))    # the Owner consents
    assert r.status_code == 200, r.text
    r = client.post(f"{API}/orders/{w['settled_order_id']}/review", json={"rating": 5, "body": "a public review"},
                    headers=auth(BUYER))                                                      # a verified review
    assert r.status_code == 201, r.text
    return w


def test_ac_c8_3_public_discovery_works_without_shop_context_and_carries_no_private_field(client, business,
                                                                                         db_session, monkeypatch):
    # the development-only simulated placements route is swept too (enabled, in a development configuration)
    monkeypatch.setenv("COMMERCE_DISCOVERY_DEV_PLACEMENTS", "1")
    # the caller has NO shop context of any kind: it owns nothing and is a member of nothing
    assert db_session.query(Business).filter(Business.owner_user_uuid == VISITOR).count() == 0
    assert db_session.query(Membership).filter(Membership.user_uuid == VISITOR).count() == 0
    db_session.rollback()
    assert client.get(f"{API}/me/memberships", headers=auth(VISITOR)).json()["authorities"] == []

    private_values = _private_values(business) + [REGISTRATION, LEGAL_NAME, PRIVATE_INQUIRY, business["buyer"]]
    discovery = [(m, t) for m, t, d in perms.route_declarations(app) if d.permission == perms.DISCOVERY]
    assert len(discovery) >= 18
    assert {t for _m, t in discovery} == set(PUBLISHED), "a discovery route without a reviewed public field set"
    problems, seen_data = [], 0
    for method, template in discovery:
        response, _params = _request(client, VISITOR, method, template, business)
        where = f"{method} {template}"
        if response.status_code != 200:
            problems.append(f"{where}: {response.status_code} without a shop context ({response.text[:160]})")
            continue
        keys = _keys(response.json())
        forbidden = keys & NEVER_PUBLIC
        if forbidden:
            problems.append(f"{where}: never-public field(s) {sorted(forbidden)}")
        if template not in WEESSTOCK and keys & FINANCE:
            problems.append(f"{where}: sales / finance figure(s) {sorted(keys & FINANCE)}")
        if PUBLISHED[template] is not None:
            seen_data += 1
            extra = keys - PUBLISHED[template]
            if extra:
                problems.append(f"{where}: field(s) not in the reviewed public set: {sorted(extra)}")
        for value in private_values:
            if value in response.text and not (value == business["buyer"]
                                               and template == "/api/v1/listings/{listing_id}/comments"):
                problems.append(f"{where}: carries the private value {value!r}")
    assert problems == []
    assert seen_data >= 11


def test_ac_c8_3_the_public_shop_and_product_carry_the_published_identifiers(client, business):
    """What §14.2 publishes IS there: shop_id, business_id, the trading / shop name, category, description, media,
    the building (wsp_id) — and for a product its name, description, media and public price."""
    r = client.get(f"{API}/shops/@{business['handle']}/storefront", headers=auth(VISITOR))
    assert r.status_code == 200
    (entry,) = r.json()["shops"]
    shop, listings = entry["shop"], entry["listings"]
    assert shop["id"] == business["shop_id"] and shop["business_id"] == business["business_id"]
    assert shop["name"] == "Shop B" and "wsp_id" in shop and "category" in shop and "description" in shop
    assert {item["title"] for item in listings} == {"Item B fixed", "Item B bargain"}
    for item in listings:
        assert item["price_cents"] == 10000 and item["description"] == "published description B"
        assert "media_urls" in item
        assert not set(item) & {"stock_qty", "low_stock_threshold", "is_low_stock"}       # never the quantity
    profile = client.get(f"{API}/shops/{business['shop_id']}/profile", headers=auth(VISITOR)).json()
    assert profile["shop_id"] == business["shop_id"] and "rating" in profile and "review_count" in profile


def test_ac_c8_3_weesstock_figures_are_published_only_for_a_seller_who_consented(client, business, db_session):
    """Sales figures are never public — the one existing exception is the WeesStock market of CONSENTING sellers
    (PRIV-SHOP-04 / OD-25, unchanged here): consent off → the seller is not in the market and its detail is 404."""
    seller = business["seller_id"]
    listed = client.get(f"{API}/weesstock/markets", headers=auth(VISITOR)).json()["entries"]
    assert [e["seller_id"] for e in listed] == [seller]
    assert client.get(f"{API}/weesstock/markets/{seller}", headers=auth(VISITOR)).status_code == 200
    r = client.post(f"{API}/weesstock/me/listing", json={"listed": False}, headers=auth(OWNER))
    assert r.status_code == 200
    assert client.get(f"{API}/weesstock/markets", headers=auth(VISITOR)).json()["entries"] == []
    assert client.get(f"{API}/weesstock/markets/{seller}", headers=auth(VISITOR)).status_code == 404
    # and no public route but those two ever carries a finance figure (asserted route by route above)
    assert set(BEYOND_14_2) and all(BEYOND_14_2.values())


def test_ac_c8_3_no_governance_response_model_is_reachable_from_a_discovery_route():
    """Schema-level: the response models of the discovery routes do not contain staff / membership / approval
    shapes (the OpenAPI document of the application)."""
    spec = app.openapi()
    governance = {"MemberOut", "MembersOut", "InvitationOut", "InvitationsOut", "ApprovalOut", "ApprovalsOut",
                  "DecisionOut", "DecisionsOut", "AuthorityOut", "MyMembershipsOut", "PermissionsMineOut"}
    assert governance <= set(spec["components"]["schemas"])

    def refs(node, seen):
        if isinstance(node, dict):
            ref = node.get("$ref")
            if ref:
                name = ref.rsplit("/", 1)[1]
                if name not in seen:
                    seen.add(name)
                    refs(spec["components"]["schemas"][name], seen)
            for v in node.values():
                refs(v, seen)
        elif isinstance(node, list):
            for v in node:
                refs(v, seen)
        return seen

    checked = 0
    for method, template, declared in perms.route_declarations(app):
        if declared.permission not in (perms.DISCOVERY, perms.PUBLIC):
            continue
        operation = spec["paths"][template][method.lower()]
        reachable = refs(operation.get("responses", {}), set())
        assert not reachable & governance, f"{method} {template} can return {sorted(reachable & governance)}"
        checked += 1
    assert checked >= 20
