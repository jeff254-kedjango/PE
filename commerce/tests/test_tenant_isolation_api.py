"""AC-C8-1 — through the API, the Owner, the Manager and a Staff member of business A get 404 / 403 for every
private record of business B: 0 cross-shop reads or writes over the FULL route inventory.

Two businesses, each with everything private a shop holds today — orders, a receipt, a customer inquiry
(conversation), customer records, members, a pending invitation, an approval request, the decision log, financial
records, a Boost, a sponsored-cap application. EVERY route of the application (the framework's own iterator, as in
tests/test_permission_coverage.py — a route added later is probed or the suite fails) is called by each of A's three
people, aimed at B: B's identifiers in the path, a VALID body. By the route's declared permission:

  membership-bound          exactly 404 ``not-found`` (the caller holds no membership in force in B)
  owner-account, aimed      404 / 403 (the M7 owner chain: uniform, no existence leak)
  owner-account, own view   whatever the caller's OWN account holds — never a private value of B
  self (customer action)    a refusal where the record is B's or another person's (settle, review, an invitation);
                            otherwise the caller's own customer action — never a private value of B
  discovery / public        works without any shop context — never a private value of B (fields: AC-C8-3)
  platform                  403: a business role is not a platform role

No response to A's people carries a private value of B, and afterwards every private row of B is byte-for-byte what
it was. The counter-proof: B's own Owner reads the same routes with 200.

Runs on SQLite and on PostgreSQL as the restricted runtime role under the production policies.
"""
import re

import pytest
from sqlalchemy import text

from PE.commerce.core import permissions as perms
from PE.commerce.main import app

from .governance_support import (
    API, C9_COST_CENTS, C9_SUPPLIER, C9_SUPPLIER_CONTACT, LEGAL_NAME, PRIVATE_INQUIRY, REGISTRATION, auth,
    build_business, code, idem, make_client,
)

ALICE, AMGR, ASTF, AINV, ABUYER = "iso-alice", "iso-amgr", "iso-astf", "iso-ainv", "iso-abuyer"
BOB, BMGR, BSTF, BINV, BBUYER = "iso-bob", "iso-bmgr", "iso-bstf", "iso-binv", "iso-bbuyer"
WSP = "wsp:building:01HZX3KQ8RM5T7V9W2Y4A6B8CD"


@pytest.fixture
def client(db_session):
    yield make_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def world(client, db_session):
    a = build_business(client, db_session, "A", ALICE, AMGR, ASTF, AINV, ABUYER)
    b = build_business(client, db_session, "B", BOB, BMGR, BSTF, BINV, BBUYER)
    return a, b


# Tables that hold B's private state, and the predicate that selects B's rows in each.
PRIVATE_STATE = {
    "businesses": "id = :business_id",
    "shops": "business_id = :business_id",
    "sellers": "id = :seller_id",
    "listings": "seller_id = :seller_id",
    "orders": "seller_id = :seller_id",
    "order_events": "order_id IN (SELECT id FROM orders WHERE seller_id = :seller_id)",
    "receipts": "seller_id = :seller_id",
    "listing_inquiries": "seller_id = :seller_id",
    "listing_comments": "listing_id IN (SELECT id FROM listings WHERE seller_id = :seller_id)",
    "boost_grants": "seller_id = :seller_id",
    "boost_allowances": "seller_id = :seller_id",
    "shop_sponsored_cap_overrides": "shop_id = :shop_id",
    "business_identity_events": "business_id = :business_id",
    "memberships": "business_id = :business_id",
    "membership_invitations": "business_id = :business_id",
    "permission_approvals": "business_id = :business_id",
    "permission_decisions": "business_id = :business_id",
    # M9 / WP-C9: the private operations records of the business
    "suppliers": "business_id = :business_id",
    "supplier_prices": "business_id = :business_id",
    "offers": "shop_id = :shop_id",
    "shop_hours_exceptions": "shop_id = :shop_id",
    "catalogue_events": "shop_id = :shop_id",
    "inventory_ledger": "shop_id = :shop_id",
    "baskets": "shop_id = :shop_id",
    "basket_lines": "basket_id IN (SELECT id FROM baskets WHERE shop_id = :shop_id)",
    "shop_orders": "shop_id = :shop_id",
    "shop_order_lines": "shop_id = :shop_id",
    "shop_order_events": "shop_id = :shop_id",
}


def _state(db_session, w) -> dict:
    db_session.rollback()
    out = {}
    for table, where in PRIVATE_STATE.items():
        columns = [r[0] for r in db_session.execute(text(f"SELECT * FROM {table} WHERE 1 = 0")).cursor.description]
        rows = db_session.execute(text(f"SELECT * FROM {table} WHERE {where}"),
                                  {k: w[k] for k in ("business_id", "seller_id", "shop_id")}).all()
        out[table] = sorted(tuple(str(v) for v in r) for r in rows)
        assert rows or table == "boost_allowances", f"{table}: business B holds no row to protect ({columns})"
    db_session.rollback()
    return out


def _private_values(w) -> list[str]:
    """Values of B that no other business's people may ever be shown."""
    return [w["settled_order_id"], w["open_order_id"], w["receipt_id"], w["inquiry_id"], PRIVATE_INQUIRY + " B",
            w["membership_id"], w["manager_membership_id"], w["invitation_id"], w["approval_id"],
            "approval detail B", w["manager"], w["staff"], w["invited"], REGISTRATION + "-B",
            "REGC8PRIVATEB", LEGAL_NAME + " B", w["grant_id"], w["override_id"],
            # M9 / WP-C9: the supplier, its contact and cost price, the customer's basket and shop order
            C9_SUPPLIER + " B", C9_SUPPLIER_CONTACT + " B", str(C9_COST_CENTS), w["supplier_id"], w["price_id"],
            w["basket_id"], w["shop_order_id"]]


# ----------------------------- one request per route, aimed at business B -----------------------------

def _path_values(w) -> dict:
    return {"shop_id": w["shop_id"], "business_id": w["business_id"], "listing_id": w["listing_id"],
            "inquiry_id": w["inquiry_id"], "comment_id": w["comment_id"], "grant_id": w["grant_id"],
            "override_id": w["override_id"], "seller_id": w["seller_id"], "membership_id": w["membership_id"],
            "invitation_id": w["invitation_id"], "approval_id": w["approval_id"], "handle": w["handle"],
            # M9 / WP-C9
            "supplier_id": w["supplier_id"], "price_id": w["price_id"], "offer_id": w["offer_id"],
            "basket_id": w["basket_id"], "shop_order_id": w["shop_order_id"], "variant_id": w["variant_id"],
            "on_date": w["on_date"],
            # M10 / WP-C10: B's (legacy) receipt id, and a delegation id that is nobody's (B's shop holds none —
            # tests/test_financial_permissions.py aims at real ones)
            "receipt_id": w["receipt_id"], "delegation_id": "c10-no-such-delegation"}


# order_id: the open bargain for the seller's moves, the settled order for the rest
OPEN_ORDER_ROUTES = ("/accept", "/counter", "/cancel", "/settle")

BODIES = {
    ("POST", "/api/v1/businesses"): lambda w: {"trading_name": "A probe business"},
    ("PATCH", "/api/v1/shops/{shop_id}/location"): lambda w: {"floor": "9", "unit": "Z"},
    ("PATCH", "/api/v1/comments/{comment_id}/hidden"): lambda w: {"hidden": True},
    ("POST", "/api/v1/listings/{listing_id}/comments"): lambda w: {"body": "a public comment"},
    ("POST", "/api/v1/listings/{listing_id}/inquiries"): lambda w: {"message": "is it available?"},
    ("POST", "/api/v1/orders"): lambda w: {"listing_id": w["listing_id"]},
    ("POST", "/api/v1/orders/{order_id}/counter"): lambda w: {"amount_cents": 1},
    ("POST", "/api/v1/orders/{order_id}/review"): lambda w: {"rating": 1, "body": "not mine to review"},
    ("POST", "/api/v1/admin/sponsored-caps/{override_id}/decide"): lambda w: {"approve": True, "approved_cap": 99},
    ("POST", "/api/v1/boosts"): lambda w: {"target_type": "listing", "target_id": w["listing_id"], "tier": "mtaa"},
    ("PATCH", "/api/v1/listings/{listing_id}"): lambda w: {"price_cents": 1, "title": "taken over"},
    ("POST", "/api/v1/listings/{listing_id}/flash-sale"): lambda w: {"flash_price_cents": 1, "duration_seconds": 600},
    ("POST", "/api/v1/listings/{listing_id}/promote"): lambda w: {"mode": "story", "duration_seconds": 600},
    ("PATCH", "/api/v1/listings/{listing_id}/stock"): lambda w: {"stock_qty": 0},
    ("POST", "/api/v1/posts"): lambda w: {"body": "a post of my own", "lat": -1.29, "lng": 36.82},
    ("POST", "/api/v1/sellers/me/stock/bulk-csv"): lambda w: {"csv": f"{w['listing_id']},0\n"},
    ("POST", "/api/v1/shops"): lambda w: {"name": "Squatter", "display_name": "S", "lat": -1.29, "lng": 36.82,
                                          "business_id": w["business_id"]},
    ("POST", "/api/v1/shops/by-building"): lambda w: {"wsp_ids": [WSP]},
    ("POST", "/api/v1/shops/by-property"): lambda w: {"property_uuids": ["bld-1"]},
    ("PATCH", "/api/v1/shops/{shop_id}/handle"): lambda w: {"handle": "taken-over"},
    ("POST", "/api/v1/shops/{shop_id}/listings"): lambda w: {"title": "Planted", "price_cents": 1, "stock_qty": 1},
    ("POST", "/api/v1/shops/{shop_id}/sponsored-cap"): lambda w: {"requested_cap": 50},
    ("POST", "/api/v1/shops/{shop_id}/heartbeat"): lambda w: {"session_id": "iso-session"},
    ("POST", "/api/v1/weesstock/me/listing"): lambda w: {"listed": False},
    ("POST", "/api/v1/businesses/{business_id}/invitations"): lambda w: {"invitee_user_uuid": "iso-mallory",
                                                                         "role": "manager"},
    ("POST", "/api/v1/businesses/{business_id}/invitations/{invitation_id}/revoke"): lambda w: {"reason": "x"},
    ("POST", "/api/v1/businesses/{business_id}/members/{membership_id}/revoke"): lambda w: {"reason": "x"},
    ("POST", "/api/v1/shops/{shop_id}/approvals/{approval_id}/decide"): lambda w: {"decision": "approve"},
    # --- M9 / WP-C9: a VALID body for every operation, aimed at business B ---
    ("PATCH", "/api/v1/shops/{shop_id}/branch/profile"): lambda w: {"name": "taken over"},
    ("PATCH", "/api/v1/shops/{shop_id}/branch/location"): lambda w: {"floor": "9"},
    ("PATCH", "/api/v1/shops/{shop_id}/settings"): lambda w: {"delivery_offered": True},
    ("PUT", "/api/v1/shops/{shop_id}/hours"): lambda w: {"weekly": []},
    ("PUT", "/api/v1/shops/{shop_id}/hours/exceptions/{on_date}"): lambda w: {"closed": False, "opens": "00:00",
                                                                             "closes": "00:00"},
    ("POST", "/api/v1/shops/{shop_id}/catalogue/items"): lambda w: {"title": "Planted", "price_cents": 1},
    ("PATCH", "/api/v1/shops/{shop_id}/catalogue/items/{listing_id}"): lambda w: {"price_cents": 1},
    ("POST", "/api/v1/shops/{shop_id}/catalogue/items/{listing_id}/withdraw"): lambda w: {"reason": "sabotage"},
    ("POST", "/api/v1/shops/{shop_id}/catalogue/items/{listing_id}/variants"): lambda w: {"name": "Planted",
                                                                                          "price_cents": 1},
    ("PATCH", "/api/v1/shops/{shop_id}/catalogue/items/{listing_id}/variants/{variant_id}"): lambda w: {
        "price_cents": 1},
    ("POST", "/api/v1/shops/{shop_id}/offers"): lambda w: {"name": "Planted", "kind": "percent", "percent_off": 95,
                                                           "ends_at": "2027-01-01T00:00:00Z"},
    ("PATCH", "/api/v1/shops/{shop_id}/offers/{offer_id}"): lambda w: {"name": "renamed"},
    ("POST", "/api/v1/shops/{shop_id}/inventory/adjustments"): lambda w: {"listing_id": w["listing_id"],
                                                                          "set_to": 0, "reason": "stock_take"},
    ("POST", "/api/v1/shops/{shop_id}/inventory/transfers"): lambda w: {
        "from": {"listing_id": w["listing_id"]}, "to": {"shop_id": w["shop_id"], "listing_id": w["listing_id"]},
        "quantity": 1},
    ("POST", "/api/v1/businesses/{business_id}/suppliers"): lambda w: {"name": "Planted supplier"},
    ("PATCH", "/api/v1/businesses/{business_id}/suppliers/{supplier_id}"): lambda w: {"is_active": False},
    ("PUT", "/api/v1/businesses/{business_id}/suppliers/{supplier_id}/prices"): lambda w: {
        "listing_id": w["listing_id"], "cost_cents": 1},
    ("PUT", "/api/v1/shops/{shop_id}/baskets/{basket_id}/items"): lambda w: {"listing_id": w["listing_id"],
                                                                            "quantity": 0},
    ("POST", "/api/v1/shops/{shop_id}/shop-orders/{shop_order_id}/fulfilment"): lambda w: {"to": "accepted"},
    ("POST", "/api/v1/shops/{shop_id}/shop-orders/{shop_order_id}/cancel"): lambda w: {"reason": "sabotage"},
    ("POST", "/api/v1/shops/{shop_id}/shop-orders/{shop_order_id}/notes"): lambda w: {"note": "planted"},
    # customer actions of A's people in B's public shop — in their own name (a basket of their own; a checkout
    # that asks for a method the shop does not offer: nothing of B moves) — and on B's customer's order (refused)
    ("PUT", "/api/v1/shops/{shop_id}/basket/items"): lambda w: {"listing_id": w["listing_id"], "quantity": 1},
    ("POST", "/api/v1/shops/{shop_id}/basket/checkout"): lambda w: {"fulfilment_method": "delivery"},
    ("POST", "/api/v1/me/shop-orders/{shop_order_id}/cancel"): lambda w: {"reason": "not mine to cancel"},
    ("POST", "/api/v1/me/shop-orders/{shop_order_id}/notes"): lambda w: {"note": "not mine to annotate"},
}
QUERIES = {
    ("GET", "/api/v1/feed"): {"lat": -1.292, "lng": 36.8219},
    ("GET", "/api/v1/search"): {"q": "Item", "lat": -1.292, "lng": 36.8219},
    ("GET", "/api/v1/quick-buys"): {"lat": -1.292, "lng": 36.8219},
    ("GET", "/api/v1/trending"): {"lat": -1.292, "lng": 36.8219},
    ("GET", "/api/v1/flash-sales"): {"lat": -1.292, "lng": 36.8219},
    ("GET", "/api/v1/shops/handle-available"): {"handle": "c8-b-shop"},
    ("POST", "/api/v1/shops/{shop_id}/promote-all"): {"duration_seconds": 600},
    ("GET", "/api/v1/sellers/me/ranking"): {"radius_km": 5},
    # M11 / WP-C11: the public discovery contract's required queries (tests/test_discovery_public_fields.py)
    ("GET", "/api/v1/discovery/buildings"): {"wsp_id": WSP},
    ("GET", "/api/v1/discovery/street"): {"line": "36.8209,-1.2920;36.8229,-1.2920"},
    ("GET", "/api/v1/discovery/dev/placements"): {"bbox": "36.81,-1.30,36.83,-1.28"},
}
TENANT_PARAMS = ("shop_id", "business_id", "listing_id", "order_id", "inquiry_id", "comment_id", "grant_id")
# customer actions that name a record of B (or of another person): refused
SELF_REFUSED = {("POST", "/api/v1/orders/{order_id}/settle"), ("POST", "/api/v1/orders/{order_id}/review"),
                ("POST", "/api/v1/me/invitations/{invitation_id}/accept"),
                ("POST", "/api/v1/me/invitations/{invitation_id}/decline"),
                # M9 / WP-C9: the shop order of B's customer is nobody else's
                ("GET", "/api/v1/me/shop-orders/{shop_order_id}"),
                ("POST", "/api/v1/me/shop-orders/{shop_order_id}/cancel"),
                ("POST", "/api/v1/me/shop-orders/{shop_order_id}/notes"),
                # M10 / WP-C10: the receipt and the money state of B's customer's order, B's receipt
                ("GET", "/api/v1/me/shop-orders/{shop_order_id}/receipt"),
                ("GET", "/api/v1/me/shop-orders/{shop_order_id}/financial"),
                ("GET", "/api/v1/me/shop-receipts/{receipt_id}"),
                ("GET", "/api/v1/me/shop-receipts/{receipt_id}/text"),
                ("POST", "/api/v1/shops/{shop_id}/basket/checkout")}


def _request(client, who, method, template, w, n=[0]):
    values = dict(_path_values(w))
    values["order_id"] = w["open_order_id"] if template.endswith(OPEN_ORDER_ROUTES) else w["settled_order_id"]
    params = re.findall(r"{(\w+)}", template)
    unknown = [p for p in params if p not in values]
    assert not unknown, f"{method} {template}: the isolation suite knows no value of B for {unknown}"
    url = template
    for p in params:
        url = url.replace("{" + p + "}", values[p])
    body = BODIES.get((method, template))
    n[0] += 1
    headers = {**auth(who), **idem(f"iso-probe-{n[0]}")}
    kwargs = {"headers": headers, "params": QUERIES.get((method, template))}
    if method in ("POST", "PATCH", "PUT"):
        kwargs["json"] = body(w) if body else {}
        if template.endswith("/heartbeat"):
            # each visitor's own heartbeat session (a session id is the visitor's: tenant-isolation.md §4 item 3)
            kwargs["json"] = {"session_id": f"session-of-{who}"}
    return client.request(method, url, **kwargs), params


def _expectation(method, template, declared, params):
    """(allowed status codes, why) for a person of business A aiming this route at business B."""
    key = (method, template)
    aimed = any(p in TENANT_PARAMS for p in params)
    if declared.permission == perms.PLATFORM:
        return {403}, "platform"
    if declared.binding in (perms.MEMBERSHIP, perms.FINANCIAL):         # M10 / WP-C10: the financial engine resolves
        return {404}, "membership-bound"                                # the tenant exactly as the general one
    if declared.binding == perms.OWNER_ACCOUNT and aimed:
        return {403, 404}, "owner-account, aimed at B"
    if key in SELF_REFUSED:
        return {403, 404, 409}, "a record of B or of another person"
    if key in (("POST", "/api/v1/shops"), ("POST", "/api/v1/boosts")):
        return {404}, "owner-account, B named in the body"
    return None, "own account / customer / discovery"


def test_ac_c8_1_no_cross_business_read_or_write_over_the_full_route_inventory(client, world, db_session):
    a, b = world
    before = _state(db_session, b)
    forbidden = _private_values(b)
    routes = perms.route_declarations(app)
    assert len(routes) >= 90
    summary = {"routes": len(routes), "requests": 0, "refused": 0, "own_or_public": 0}
    problems = []
    for who in (ALICE, AMGR, ASTF):
        for method, template, declared in routes:
            response, params = _request(client, who, method, template, b)
            summary["requests"] += 1
            where = f"{who} {method} {template} -> {response.status_code}"
            allowed, why = _expectation(method, template, declared, params)
            # (a health route answers with its status word — 503 "not ready" outside a started server — and no data)
            if response.status_code >= 500 and declared.permission != perms.PUBLIC:
                problems.append(f"{where}: a server error ({response.text[:200]})")
            if allowed is not None:
                summary["refused"] += 1
                if response.status_code not in allowed:
                    problems.append(f"{where}: expected {sorted(allowed)} ({why}) — {response.text[:200]}")
                if declared.binding in (perms.MEMBERSHIP, perms.FINANCIAL) and code(response) != "not-found":
                    problems.append(f"{where}: not the uniform refusal — {response.text[:200]}")
            else:
                summary["own_or_public"] += 1
            leaked = [v for v in forbidden if v in response.text]
            if leaked:
                problems.append(f"{where}: carries a private value of business B: {leaked}")
    print(f"\n[AC-C8-1] {summary}")
    assert problems == []
    assert summary["requests"] == 3 * len(routes) and summary["refused"] >= 3 * 45
    after = _state(db_session, b)
    for table in PRIVATE_STATE:
        # every private row of B is byte-for-byte what it was …
        missing = set(before[table]) - set(after[table])
        assert not missing, f"{table}: a private row of business B was changed or removed: {sorted(missing)[:2]}"
        # … and the only NEW rows are what A's people did as CUSTOMERS of B's public shop, in their own name:
        # an order they opened (with its opening event), an inquiry and a comment they wrote, and (M9) a basket of
        # their own with its one line
        added = set(after[table]) - set(before[table])
        if table in ("orders", "listing_inquiries", "listing_comments", "baskets", "basket_lines"):
            assert all(any(who in row for who in (ALICE, AMGR, ASTF)) for row in added), (table, sorted(added)[:2])
            assert len(added) == 3, (table, len(added))
        elif table == "order_events":
            new_orders = {row[0] for row in set(after["orders"]) - set(before["orders"])}
            assert all(any(order in row for order in new_orders) for row in added), sorted(added)[:2]
        else:
            assert not added, f"{table}: a row was added to business B's private records: {sorted(added)[:2]}"


def test_ac_c8_1_counter_proof_the_owner_of_b_reads_and_writes_its_own_records_on_the_same_routes(client, world):
    """The refusals above are the boundary's: the same requests, by B's own Owner, succeed."""
    _a, b = world
    routes = perms.route_declarations(app)
    reads = [(m, t, d) for m, t, d in routes if m == "GET" and d.permission in perms.PERMISSIONS
             and "/permissions/mine" not in t
             # M10 / WP-C10: this world holds no shop receipt and no financial delegation of B to read by id (the
             # Owner's reads of real ones: tests/test_financial_permissions.py, tests/test_financial_delegation.py)
             and not t.endswith(("/shop-receipts/{receipt_id}", "/financial-delegations/{delegation_id}"))
             # WP-C12: the shop-floor door answers only a token carrying its own scope (`shop-floor:authority`,
             # minted by Weespas); the session token of this sweep is refused there for its scope, not for the tenant.
             # The Owner's and Manager's reads through that door, and the scope rule itself:
             # tests/test_shop_floor_authority.py.
             and "/shop-floor/authority/" not in t]
    assert len(reads) >= 20
    for method, template, declared in reads:
        response, _params = _request(client, BOB, method, template, b)
        assert response.status_code == 200, f"{method} {template}: {response.status_code} {response.text[:200]}"
    # … and it sees the private values the others were refused
    r = client.get(f"{API}/businesses/{b['business_id']}", headers=auth(BOB))
    assert r.json()["registration_reference"] == REGISTRATION + "-B"
    assert b["settled_order_id"] in client.get(f"{API}/me/orders", params={"role": "seller"}, headers=auth(BOB)).text
    assert b["receipt_id"] in client.get(f"{API}/me/receipts", params={"role": "seller"}, headers=auth(BOB)).text
    assert PRIVATE_INQUIRY in client.get(f"{API}/me/inquiries", headers=auth(BOB)).text
    members = client.get(f"{API}/businesses/{b['business_id']}/members", headers=auth(BOB)).json()["members"]
    assert {m["user_uuid"] for m in members} == {BOB, BMGR, BSTF}
    r = client.patch(f"{API}/listings/{b['listing_id']}", json={"price_cents": 12000}, headers=auth(BOB))
    assert r.status_code == 200 and r.json()["price_cents"] == 12000
    r = client.post(f"{API}/shops/{b['shop_id']}/approvals/{b['approval_id']}/decide", json={"decision": "reject"},
                    headers=auth(BMGR))
    assert r.status_code == 200 and r.json()["decided_by"] == BMGR


def test_ac_c8_1_a_member_of_b_is_equally_refused_in_a(client, world, db_session):
    """Symmetric, on the membership-bound routes and the finance routes: B's Manager aimed at A."""
    a, _b = world
    before = _state(db_session, a)
    attempts = [
        client.get(f"{API}/businesses/{a['business_id']}/members", headers=auth(BMGR)),
        client.get(f"{API}/businesses/{a['business_id']}/invitations", headers=auth(BMGR)),
        client.get(f"{API}/businesses/{a['business_id']}/permission-decisions", headers=auth(BMGR)),
        client.get(f"{API}/shops/{a['shop_id']}/approvals", headers=auth(BMGR)),
        client.get(f"{API}/shops/{a['shop_id']}/approvals/{a['approval_id']}", headers=auth(BMGR)),
        client.post(f"{API}/shops/{a['shop_id']}/approvals/{a['approval_id']}/decide",
                    json={"decision": "approve"}, headers=auth(BMGR)),
        client.get(f"{API}/orders/{a['settled_order_id']}", headers=auth(BMGR)),
        client.get(f"{API}/orders/{a['settled_order_id']}/receipt", headers=auth(BMGR)),
        client.get(f"{API}/businesses/{a['business_id']}", headers=auth(BMGR)),
    ]
    assert [r.status_code for r in attempts] == [404] * len(attempts)
    assert all(v not in r.text for r in attempts for v in _private_values(a))
    assert _state(db_session, a) == before


def test_ac_c8_1_the_shop_in_the_path_is_resolved_never_asserted(client, world):
    """A trusted shop context comes from the server's resolution of the caller's membership — a header, a query
    parameter or a body field naming another shop changes nothing."""
    a, b = world
    spoof = {"X-Shop-Id": b["shop_id"], "X-Business-Id": b["business_id"], "X-PE-Shop": b["shop_id"],
             "X-PE-Principal": BOB, "X-PE-Role": "owner"}
    r = client.get(f"{API}/shops/{a['shop_id']}/approvals", headers={**auth(AMGR), **spoof},
                   params={"shop_id": b["shop_id"], "business_id": b["business_id"]})
    assert r.status_code == 200
    assert {x["approval_id"] for x in r.json()["approvals"]} == {a["approval_id"]} and r.json()["shop_id"] == a["shop_id"]
    r = client.get(f"{API}/shops/{b['shop_id']}/approvals", headers={**auth(AMGR), **spoof},
                   params={"shop_id": a["shop_id"]})
    assert r.status_code == 404
    mine = client.get(f"{API}/shops/{a['shop_id']}/permissions/mine", headers={**auth(ASTF), **spoof}).json()
    assert (mine["role"], mine["business_id"], mine["shop_id"]) == ("staff", a["business_id"], a["shop_id"])
    r = client.post(f"{API}/businesses/{b['business_id']}/invitations", headers={**auth(ALICE), **spoof},
                    json={"invitee_user_uuid": "iso-mallory", "role": "manager", "business_id": a["business_id"]})
    assert r.status_code == 404
