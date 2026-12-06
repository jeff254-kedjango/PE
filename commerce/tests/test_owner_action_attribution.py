"""M8 / WP-C8 (F-12) — every sensitive action records the acting person, the shop and the permission used.

The engine's own routes are attributed in the action's transaction (tests/test_memberships.py,
tests/test_permission_engine.py — there also the approver). THIS suite covers the M7 owner-account routes: each of
the routes that declares a SENSITIVE permission bound ``owner-account`` is performed by the business Owner, and the
decision log must then hold one row for it — actor, role ``owner``, the business, the shop the action was about, the
permission the route declares, outcome ``allowed``, effect ``performed`` (services/attribution.py). The set of
routes exercised must equal the set in the route inventory: a new sensitive route is added here or the suite fails.

A customer on a shared route (the buyer of an order) and a refused attempt leave no row in the log.
Runs on SQLite and on PostgreSQL as the restricted runtime role (the row is written under the Owner's own policies).
"""
import pytest

from PE.commerce.core import permissions as perms
from PE.commerce.main import app
from PE.commerce.models.governance import PermissionDecision

from .governance_support import API, auth, build_business, idem, make_client

BOB, OTHER = "attr-bob", "attr-other-owner"


@pytest.fixture
def client(db_session):
    yield make_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def b(client, db_session):
    return build_business(client, db_session, "B", BOB, "attr-mgr", "attr-staff", "attr-inv", "attr-buyer")


def _latest(db_session, n=1):
    db_session.rollback()
    rows = db_session.query(PermissionDecision).order_by(PermissionDecision.created_at.desc(),
                                                         PermissionDecision.id).limit(n).all()
    out = [(r.permission, r.actor_user_uuid, r.actor_role, r.outcome, r.effect, r.business_id, r.shop_id) for r in rows]
    db_session.rollback()
    return out


def _count(db_session):
    db_session.rollback()
    n = db_session.query(PermissionDecision).count()
    db_session.rollback()
    return n


def test_every_sensitive_owner_account_route_leaves_its_attribution(client, b, db_session):
    h = auth(BOB)
    biz, shop, fixed, bargain = b["business_id"], b["shop_id"], b["listing_id"], b["bargain_listing_id"]
    exercised = set()

    def act(method, template, expect_shop, *, json=None, params=None, permission, business=biz, ok=(200, 201, 204),
            **path):
        url = template
        for k, v in path.items():
            url = url.replace("{" + k + "}", v)
        before = _count(db_session)
        r = client.request(method, url, headers={**h, **idem(f"attr-{len(exercised)}-{method}")}, json=json,
                           params=params)
        assert r.status_code in ok, f"{method} {template}: {r.status_code} {r.text[:300]}"
        assert _count(db_session) == before + 1, f"{method} {template}: no attribution row"
        (row,) = _latest(db_session)
        resolved_business = business(r) if callable(business) else business
        resolved_shop = expect_shop(r) if callable(expect_shop) else expect_shop
        assert row == (permission, BOB, "owner", "allowed", "performed", resolved_business, resolved_shop), \
            f"{method} {template}: {row}"
        exercised.add((method, template))
        return r

    # --- profile ---
    act("POST", f"{API}/businesses", None, json={"trading_name": "Bob's second business"},
        permission="shop_profile.business.register", business=lambda r: r.json()["business_id"])
    new_shop = act("POST", f"{API}/shops", lambda r: r.json()["id"],
                   json={"name": "Second", "display_name": "S", "lat": -1.3, "lng": 36.8, "business_id": biz},
                   permission="shop_profile.shop.create").json()["id"]
    act("PATCH", f"{API}/shops/{{shop_id}}/location", shop, json={"floor": "2", "unit": "B7"},
        permission="shop_profile.location.update", shop_id=shop)
    act("PATCH", f"{API}/shops/{{shop_id}}/handle", new_shop, json={"handle": "attr-second-shop"},
        permission="shop_profile.handle.claim", shop_id=new_shop)
    act("POST", f"{API}/weesstock/me/listing", None, json={"listed": True},
        permission="shop_profile.weesstock_consent.manage")       # the seller account as a whole: the business only
    # --- catalogue ---
    spare = act("POST", f"{API}/shops/{{shop_id}}/listings", shop,
                json={"title": "Spare", "price_cents": 500, "stock_qty": 2},
                permission="catalogue.listing.create", shop_id=shop).json()["id"]
    act("POST", f"{API}/posts", lambda r: r.json()["shop_id"], json={"body": "hello", "lat": -1.29, "lng": 36.82},
        permission="catalogue.listing.create")
    act("PATCH", f"{API}/listings/{{listing_id}}", shop, json={"title": "Item B renamed"},
        permission="catalogue.listing.update", listing_id=fixed)
    act("POST", f"{API}/listings/{{listing_id}}/flash-sale", shop,
        json={"flash_price_cents": 5000, "duration_seconds": 600}, permission="catalogue.promotion.manage",
        listing_id=fixed)
    act("DELETE", f"{API}/listings/{{listing_id}}/flash-sale", shop, permission="catalogue.promotion.manage",
        listing_id=fixed)
    act("POST", f"{API}/listings/{{listing_id}}/promote", shop, json={"mode": "story", "duration_seconds": 600},
        permission="catalogue.promotion.manage", listing_id=fixed)
    act("DELETE", f"{API}/listings/{{listing_id}}/promotion", shop, permission="catalogue.promotion.manage",
        listing_id=fixed)
    act("POST", f"{API}/shops/{{shop_id}}/promote-all", shop, params={"duration_seconds": 600},
        permission="catalogue.promotion.manage", shop_id=shop)
    grant = act("POST", f"{API}/boosts", shop, json={"target_type": "listing", "target_id": bargain, "tier": "mtaa"},
                permission="catalogue.boost.manage").json()["id"]
    act("DELETE", f"{API}/boosts/{{grant_id}}", shop, permission="catalogue.boost.manage", grant_id=grant)
    act("POST", f"{API}/shops/{{shop_id}}/sponsored-cap", shop, json={"requested_cap": 5},
        permission="catalogue.sponsored_cap.manage", shop_id=shop)
    act("DELETE", f"{API}/listings/{{listing_id}}", shop, permission="catalogue.listing.delete", listing_id=spare)
    # --- inventory ---
    act("PATCH", f"{API}/listings/{{listing_id}}/stock", shop, json={"stock_qty": 9},
        permission="inventory.stock.adjust", listing_id=fixed)
    act("POST", f"{API}/sellers/me/stock/bulk-csv", None, json={"csv": f"{fixed},7\n"},
        permission="inventory.stock.adjust")                      # a file over the whole account: no shop named
    # --- customers, reputation ---
    act("PATCH", f"{API}/inquiries/{{inquiry_id}}/read", shop, permission="customers.inquiry.mark_read",
        inquiry_id=b["inquiry_id"])
    act("PATCH", f"{API}/comments/{{comment_id}}/hidden", shop, json={"hidden": True},
        permission="reputation.comment.moderate", comment_id=b["comment_id"])
    # --- orders, as the seller ---
    orders = {}
    for buyer in ("attr-buyer-2", "attr-buyer-3"):
        r = client.post(f"{API}/orders", json={"listing_id": bargain, "offer_cents": 9000},
                        headers={**auth(buyer), **idem(f"open-{buyer}")})
        assert r.status_code == 201, r.text
        orders[buyer] = r.json()["id"]
    act("POST", f"{API}/orders/{{order_id}}/counter", shop, json={"amount_cents": 9500},
        permission="sales.order.negotiate", order_id=b["open_order_id"])
    act("POST", f"{API}/orders/{{order_id}}/accept", shop, permission="sales.order.negotiate",
        order_id=orders["attr-buyer-2"])
    act("POST", f"{API}/orders/{{order_id}}/cancel", shop, permission="sales.order.cancel",
        order_id=orders["attr-buyer-3"])

    inventory = {(m, t) for m, t, d in perms.route_declarations(app)
                 if d.binding == perms.OWNER_ACCOUNT and perms.PERMISSIONS[d.permission].sensitive}
    assert all(m != "GET" for m, _t in inventory)                     # reading is never written to the log
    assert exercised == inventory, sorted(inventory ^ exercised)
    assert len(inventory) == 24


def test_the_seller_account_scope_names_the_accounts_own_business(client, db_session):
    """An action on the seller account as a whole (the WeesStock consent) names the account's own business — the one
    the seller's shops joined by default — and no shop."""
    owner = "attr-solo"
    r = client.post(f"{API}/shops", json={"name": "Solo", "display_name": "Solo", "lat": -1.29, "lng": 36.82},
                    headers=auth(owner))
    assert r.status_code == 201, r.text
    business_id = r.json()["business_id"]
    assert _latest(db_session) == [("shop_profile.shop.create", owner, "owner", "allowed", "performed", business_id,
                                    r.json()["id"])]
    r = client.post(f"{API}/weesstock/me/listing", json={"listed": True}, headers=auth(owner))
    assert r.status_code == 200
    assert _latest(db_session) == [("shop_profile.weesstock_consent.manage", owner, "owner", "allowed", "performed",
                                    business_id, None)]


def test_a_customer_a_refused_attempt_and_a_read_leave_no_row(client, b, db_session):
    before = _count(db_session)
    # the BUYER cancels their own open order on the shared route: attributed by the order event log, as before
    r = client.post(f"{API}/orders/{b['open_order_id']}/cancel", headers=auth("attr-buyer"))
    assert r.status_code == 200, r.text
    # another business's owner is refused (the uniform 404)
    for response in (
        client.patch(f"{API}/listings/{b['listing_id']}", json={"price_cents": 1}, headers=auth(OTHER)),
        client.patch(f"{API}/listings/{b['listing_id']}/stock", json={"stock_qty": 0}, headers=auth(OTHER)),
        client.post(f"{API}/shops/{b['shop_id']}/listings", json={"title": "x", "price_cents": 1},
                    headers=auth(OTHER)),
    ):
        assert response.status_code == 404
    # the Owner reads
    for path in ("/shops/mine", "/me/orders?role=seller", "/sellers/me/low-stock", "/boosts/allowances",
                 f"/shops/{b['shop_id']}/sponsored-cap", "/weesstock/me/listing", "/me/inquiries"):
        assert client.get(f"{API}{path}", headers=auth(BOB)).status_code == 200, path
    # an Owner's action that fails validation performs nothing
    assert client.patch(f"{API}/listings/{b['listing_id']}/stock", json={}, headers=auth(BOB)).status_code == 422
    assert _count(db_session) == before
