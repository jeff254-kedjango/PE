"""OD-27 — the application's side of tenant isolation (core/tenancy.py), on both test passes.

  * every API route takes its database session through ``scoped_db`` (bound to the route's verified principal) —
    a route added with the plain request session fails this test, and at run time its ORM statements are refused;
  * a malformed principal never becomes a context (the request is refused);
  * the scoped repository layer filters the financial and business entities to the principal's own rows — the
    only row filter on SQLite, the first line on PostgreSQL;
  * a cross-shop purpose without its own credential is refused in production (503), never run as the runtime role.
"""
import pytest
from fastapi.testclient import TestClient

from PE.commerce.core import tenancy
from PE.commerce.core.auth import CommercePrincipal, get_current_principal
from PE.commerce.core.database import get_db
from PE.commerce.main import app
from PE.commerce.models.business import Business
from PE.commerce.models.listing import Listing
from PE.commerce.models.order import Order, OrderEvent
from PE.commerce.models.receipt import Receipt
from PE.commerce.models.seller import Seller, Shop
from PE.commerce.services import proximity

from tests.route_inventory import api_routes


def _calls(dependant):
    out = []
    for d in dependant.dependencies:
        out.append(d.call)
        out.extend(_calls(d))
    return out


def test_every_route_with_a_database_session_scopes_it_to_its_principal():
    unscoped, scoped = [], 0
    for methods, path, dependant in api_routes(app):
        direct = [d.call for d in dependant.dependencies]
        if get_db in direct:
            unscoped.append(f"{sorted(methods)} {path}")
        if get_db in _calls(dependant):
            scoped += 1
    assert unscoped == [], "routes that take the request session without binding a principal: " + ", ".join(unscoped)
    assert scoped >= 65                                     # the whole inventory (sanity: the walk found the routes)


def test_an_unbound_request_session_refuses_every_orm_statement(db_session):
    tenancy.mark_request_session(db_session)
    try:
        with pytest.raises(tenancy.ScopeMissing):
            db_session.query(Listing).all()
        tenancy.bind(db_session, tenancy.principal_scope("someone"))
        assert db_session.query(Listing).all() == []
    finally:
        tenancy.bind(db_session, None)
        db_session.info.pop("pe_request", None)


@pytest.mark.parametrize("sub", ["", "a b", ":x", "x" * 256, "quote'", "new\nline"])
def test_a_malformed_principal_never_becomes_a_context(sub, db_session):
    with pytest.raises(tenancy.ScopeError):
        tenancy.principal_scope(sub)
    app.dependency_overrides[get_db] = lambda: (yield db_session)
    app.dependency_overrides[get_current_principal] = lambda: CommercePrincipal(
        sub=sub, role="user", scopes=("commerce_trade", "create:trades"))
    try:
        r = TestClient(app).get("/api/v1/businesses")
        assert r.status_code == 401 and r.json() == {"detail": "Invalid token"}
    finally:
        app.dependency_overrides.clear()


def _seed(db):
    for key, user in (("A", "alice-t"), ("B", "bob-t")):
        db.add(Seller(id=f"s-{key}", user_uuid=user, display_name=key))
        db.add(Business(id=f"b-{key}", owner_user_uuid=user, trading_name=key))
        db.flush()
        shop = Shop(id=f"sh-{key}", seller_id=f"s-{key}", business_id=f"b-{key}", name=key)
        proximity.set_location(shop, -1.29, 36.82)
        db.add(shop)
        db.flush()
        li = Listing(id=f"l-{key}", shop_id=f"sh-{key}", seller_id=f"s-{key}", title=key, price_cents=1, currency="KES")
        proximity.set_location(li, -1.29, 36.82)
        db.add(li)
        db.flush()
    for oid, key, buyer in (("o-A", "A", "carol-t"), ("o-B", "B", "dave-t")):
        db.add(Order(id=oid, listing_id=f"l-{key}", seller_id=f"s-{key}", buyer_uuid=buyer, pricing_mode="fixed",
                     status="SETTLED", reference_price_cents=1))
        db.flush()
        db.add(OrderEvent(order_id=oid, seq=0, event_type="open", actor="buyer", row_hash=f"h-{oid}"))
        db.add(Receipt(id=f"r-{key}", order_id=oid, buyer_uuid=buyer, seller_id=f"s-{key}", listing_id=f"l-{key}",
                       listing_title="x", currency="KES", gross_cents=1, commission_cents=0, net_to_seller_cents=1,
                       chain_tip_hash=f"h-{oid}", receipt_hash=f"r-{oid}"))
    db.commit()


@pytest.mark.parametrize("who, orders, receipts, businesses", [
    ("alice-t", {"o-A"}, {"r-A"}, {"b-A"}),
    ("carol-t", {"o-A"}, {"r-A"}, set()),
    ("dave-t", {"o-B"}, {"r-B"}, set()),
    ("nobody-t", set(), set(), set()),
])
def test_the_scoped_layer_returns_only_the_principals_own_financial_and_business_rows(db_session, who, orders,
                                                                                     receipts, businesses):
    _seed(db_session)
    with tenancy.acting(db_session, tenancy.principal_scope(who)):
        assert {o.id for o in db_session.query(Order).all()} == orders
        assert {r.id for r in db_session.query(Receipt).all()} == receipts
        assert {e.order_id for e in db_session.query(OrderEvent).all()} == orders
        assert {b.id for b in db_session.query(Business).all()} == businesses
        assert db_session.query(Order).filter(Order.id == "o-B").one_or_none() is None or "o-B" in orders
        assert {li.id for li in db_session.query(Listing).all()} == {"l-A", "l-B"}     # public rows stay public
    db_session.rollback()
    assert {o.id for o in db_session.query(Order).all()} == {"o-A", "o-B"}          # unbound (the harness): all


def test_a_cross_shop_purpose_without_its_credential_is_refused_in_production(monkeypatch, db_session):
    from PE.commerce.core.config import settings
    monkeypatch.setattr(settings, "commerce_env", "production")
    tenancy.override_purpose_engines({})
    with tenancy.acting(db_session, tenancy.principal_scope("staff-1")):        # as a request would be
        for purpose in tenancy.PURPOSES:
            with pytest.raises(tenancy.PurposeUnavailable):
                with tenancy.purpose_session(purpose, fallback=db_session):
                    pass
    app.dependency_overrides[get_db] = lambda: (yield db_session)
    app.dependency_overrides[get_current_principal] = lambda: CommercePrincipal(
        sub="staff-1", role="staff", scopes=("commerce_trade",))
    try:
        r = TestClient(app).get("/api/v1/admin/sponsored-caps")
        assert r.status_code == 503 and r.headers.get("Retry-After")
    finally:
        app.dependency_overrides.clear()
