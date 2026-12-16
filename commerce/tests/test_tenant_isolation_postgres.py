"""OD-27 / OD-28 — tenant isolation enforced by PostgreSQL itself, proven with the REAL roles and direct SQL.

A database provisioned exactly as production (ops/db/privileges.py COMMERCE: owner, migrator, commerce_app, the five
purpose roles, backup) and installed by the migration path (core/database.create_tables as the owner, with the
model) holds two businesses (alice's A, bob's B), two buyers (carol, dave) and a row in EVERY commerce table. Then,
connected as each role, with raw SQL that sets — or forgets — the transaction-local context:

  * every commerce table is classified, has row security ENABLED and FORCED, and its policies;
  * no / empty / malformed / unknown principal → no private row, and no private write;
  * a principal sees and writes its own rows only — per table; cross-tenant UPDATE / DELETE touch 0 rows; a
    cross-tenant INSERT is refused (42501);
  * a buyer reads its own orders and receipts (and their events), never another buyer's;
  * public discovery (anonymous) reads the published tables and nothing financial;
  * each purpose role reaches exactly its purpose's rows; commerce_app cannot become one;
  * the backup role reads everything and writes nothing;
  * 2 000+ interleaved pooled transactions of two tenants, with rollbacks and exceptions, inherit no context;
  * a request that commits and continues keeps its principal in the next transaction (the after_begin listener);
  * production start-up refuses a database whose row security is missing, disabled or not forced;
  * the cost of the join-based policies is measured (bounded; numbers in the JSON evidence).
"""
from __future__ import annotations

import json
import os
import random
import statistics
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from PE.commerce.core import rls, tenancy
from PE.commerce.core.database import Base, create_tables
from PE.ops.db import assertions as A
from PE.ops.db import privileges as P

from .test_schema_postgis import _PG_URL, _admin

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

ALICE, BOB, CAROL, DAVE = "alice-od27", "bob-od27", "carol-od27", "dave-od27"


class Iso:
    def __init__(self, name: str, model: P.RoleModel):
        self.name, self.model = name, model
        self.prefix = model.owner[: -len(P.COMMERCE.owner)]
        self._engines: dict[str, object] = {}

    def url(self, role: str | None = None):
        u = make_url(_PG_URL).set(database=self.name)
        return u.set(username=role, password=None) if role else u

    def role(self, base: str) -> str:
        return self.prefix + base

    def engine(self, base: str | None, **kw):
        key = (base, tuple(sorted(kw.items())))
        if key not in self._engines:
            if base == "owner":
                eng = create_engine(self.url(self.model.migrator), **kw)

                @event.listens_for(eng, "connect")
                def _own(dbapi_conn, _rec):
                    cur = dbapi_conn.cursor()
                    cur.execute(f"SET ROLE {self.model.owner}")
                    cur.close()
                    dbapi_conn.commit()
            else:
                eng = create_engine(self.url(self.role(base) if base else None), **kw)
            self._engines[key] = eng
        return self._engines[key]

    def dispose(self):
        for e in self._engines.values():
            e.dispose()


# M7 security hardening: the tenant principal is a DATABASE-VERIFIED assertion of the session authority. The suite's
# authority key is generated per database and registered there (iso fixture) exactly as an operator registers the
# real one; _set binds a principal the way the application does — by presenting an assertion it signed.
def _assertion(iso_or_signer, principal: str, **kw) -> str:
    signer = getattr(iso_or_signer, "signer", iso_or_signer)
    kw.setdefault("cnf", A.process_presenter().jwk())
    return signer.mint(audience=A.AUD_COMMERCE, purpose="tenant", subject=principal, **kw)


def _set(conn, principal: str | None = None, *, view_session: str | None = None, local: bool = True):
    if principal:
        A.establish(conn, _assertion(_SIGNER[0], principal), A.AUD_COMMERCE)
    conn.execute(text("SELECT set_config('pe.view_session', :v, :l)"), {"v": view_session or "", "l": local})


_SIGNER: list = []


def _count(conn, table: str) -> int:
    return conn.execute(text(f"SELECT count(*) FROM {table}")).scalar()


def _seed(iso: Iso) -> dict:
    from PE.commerce.models import (
        BoostAllowance, BoostGrant, Business, BusinessIdentityEvent, CommentLike, IdempotencyKey, Listing,
        ListingComment, ListingInquiry, Order, OrderEvent, RankingEntitlement, Receipt, Review, SavedListing, Seller,
        Shop, ShopBuildingReview, ShopSponsoredCapOverride, ShopSubscription, ShopViewEvent,
    )
    from PE.commerce.services import proximity

    now = datetime.now(timezone.utc)
    ids = {}
    with Session(bind=iso.engine("owner")) as db:
        for key, user, listed in (("A", ALICE, False), ("B", BOB, True)):
            seller = Seller(id=f"seller-{key}", user_uuid=user, display_name=f"Seller {key}", weesstock_listed=listed)
            business = Business(id=f"biz-{key}", owner_user_uuid=user, trading_name=f"Biz {key}",
                                legal_name=f"Legal {key} Ltd", registration_reference=f"REG-{key}",
                                registration_reference_key=f"REG{key}")
            db.add_all([seller, business])
            db.flush()
            shop = Shop(id=f"shop-{key}", seller_id=seller.id, business_id=business.id, name=f"Shop {key}")
            proximity.set_location(shop, -1.29, 36.82)
            db.add(shop)
            db.flush()
            listing = Listing(id=f"listing-{key}", shop_id=shop.id, seller_id=seller.id, title=f"Item {key}",
                              price_cents=1000, currency="KES", stock_qty=5)
            proximity.set_location(listing, -1.29, 36.82)
            db.add(listing)
            db.flush()
        orders = (("order-A1", "A", CAROL, "SETTLED"), ("order-B1", "B", CAROL, "SETTLED"),
                  ("order-A2", "A", DAVE, "OFFERED"), ("order-B2", "B", DAVE, "PRICE_LOCKED"))
        for oid, key, buyer, status in orders:
            db.add(Order(id=oid, listing_id=f"listing-{key}", seller_id=f"seller-{key}", buyer_uuid=buyer,
                         pricing_mode="fixed", status=status, reference_price_cents=1000, locked_price_cents=1000,
                         created_at=now - timedelta(days=2)))
            db.flush()
            db.add(OrderEvent(order_id=oid, seq=0, event_type="open", actor="buyer", actor_uuid=buyer,
                              amount_cents=1000, prev_hash=None, row_hash=f"hash-{oid}"))
        db.flush()
        for rid, oid, key in (("receipt-A1", "order-A1", "A"), ("receipt-B1", "order-B1", "B")):
            db.add(Receipt(id=rid, order_id=oid, buyer_uuid=CAROL, seller_id=f"seller-{key}",
                           listing_id=f"listing-{key}", listing_title="x", currency="KES", gross_cents=1000,
                           commission_cents=30, net_to_seller_cents=970, chain_tip_hash=f"hash-{oid}",
                           receipt_hash=f"receipt-{rid}"))
        db.add_all([
            IdempotencyKey(id="idem-carol", scope=f"open:{CAROL}", idem_key="k1", order_id="order-A1",
                           status_code=201),
            IdempotencyKey(id="idem-dave", scope=f"settle:{DAVE}:order-B2", idem_key="k2", order_id="order-B2",
                           status_code=200),
            Review(id="review-A1", order_id="order-A1", seller_id="seller-A", listing_id="listing-A",
                   reviewer_uuid=CAROL, rating=5),
            SavedListing(id="save-carol-A", user_uuid=CAROL, listing_id="listing-A", seq=0),
            SavedListing(id="save-dave-A", user_uuid=DAVE, listing_id="listing-A", seq=0),
            SavedListing(id="save-dave-B", user_uuid=DAVE, listing_id="listing-B", seq=1),
            ListingInquiry(id="inq-carol", listing_id="listing-A", seller_id="seller-A", from_user_uuid=CAROL,
                           message="hello", seq=0),
            ListingInquiry(id="inq-dave", listing_id="listing-B", seller_id="seller-B", from_user_uuid=DAVE,
                           message="hello", seq=0),
            ListingComment(id="comment-carol", listing_id="listing-A", author_uuid=CAROL, body="nice", seq=0),
            ListingComment(id="comment-dave", listing_id="listing-B", author_uuid=DAVE, body="nice", seq=0),
        ])
        db.flush()
        db.add_all([
            CommentLike(id="like-carol", comment_id="comment-dave", user_uuid=CAROL),
            CommentLike(id="like-dave", comment_id="comment-carol", user_uuid=DAVE),
            ShopSubscription(id="sub-carol-A", user_uuid=CAROL, shop_id="shop-A"),
            ShopSubscription(id="sub-dave-A", user_uuid=DAVE, shop_id="shop-A"),
            ShopSubscription(id="sub-dave-B", user_uuid=DAVE, shop_id="shop-B"),
            ShopViewEvent(id="view-carol", shop_id="shop-A", viewer_uuid=CAROL, session_id="sess-carol",
                          last_lat=-1.29, last_lng=36.82),
            ShopViewEvent(id="view-anon", shop_id="shop-B", viewer_uuid=None, session_id="sess-anon",
                          last_lat=-1.30, last_lng=36.83),
            BoostGrant(id="grant-A", seller_id="seller-A", target_type="listing", target_id="listing-A", tier="mtaa",
                       scope_kind="nation", started_at=now - timedelta(hours=1), expires_at=now + timedelta(hours=5),
                       business_date=date.today()),
            BoostGrant(id="grant-B", seller_id="seller-B", target_type="listing", target_id="listing-B", tier="mtaa",
                       scope_kind="nation", started_at=now - timedelta(days=3), expires_at=now - timedelta(days=2),
                       business_date=date.today() - timedelta(days=3)),
            BoostAllowance(id="allow-A", seller_id="seller-A", tier="mtaa", usage_date=date.today(), used=1),
            BoostAllowance(id="allow-B", seller_id="seller-B", tier="mtaa", usage_date=date.today(), used=1),
            ShopSponsoredCapOverride(id="cap-A", shop_id="shop-A", requested_cap=3, status="approved", approved_cap=3,
                                     decided_by="staff-x"),
            ShopSponsoredCapOverride(id="cap-B", shop_id="shop-B", requested_cap=4, status="pending"),
            RankingEntitlement(id="ent-alice", user_uuid=ALICE, kind="annual", expires_at=now + timedelta(days=30)),
            ShopBuildingReview(id="bldg-review-A", shop_id="shop-A", business_id="biz-A", kind="building_ended",
                               previous_wsp_id=None, proposed_wsp_id=None, twin_outcome="unresolved",
                               result_sha256="2" * 64),
            BusinessIdentityEvent(id="ident-A", business_id="biz-A", actor=ALICE, actor_kind="owner",
                                  event="business_created"),
            BusinessIdentityEvent(id="ident-B", business_id="biz-B", actor=BOB, actor_kind="owner",
                                  event="business_created"),
        ])
        db.commit()
        ids["neighbourhoods"] = db.execute(text("SELECT count(*) FROM neighbourhoods")).scalar()
    return ids


@pytest.fixture(scope="module")
def iso():
    tag = uuid.uuid4().hex[:8]
    it = Iso(f"ciso_{tag}", P.COMMERCE.with_prefix(f"i{tag}_"))
    _admin(f"CREATE DATABASE {it.name}")
    try:
        eng = create_engine(it.url())
        it.signer, public_pem = A.generate_signer(f"authority-{tag}", A.ISSUER_AUTHORITY)
        with eng.begin() as c:
            P.provision(c, it.model, log=lambda *_: None)
            A.register_key(c, kid=it.signer.kid, issuer=A.ISSUER_AUTHORITY, audience=A.AUD_COMMERCE,
                           public_pem=public_pem, purposes=["tenant"], presenters=[it.role("commerce_app")],
                           max_lifetime_s=300)
        eng.dispose()
        _SIGNER[:] = [it.signer]
        owner = it.engine("owner")
        create_tables(bind=owner, model=it.model)              # the migration path, as db_migrate runs it
        with owner.begin() as c:
            P.apply_grants(c, it.model)
        it.seeded = _seed(it)
        yield it
    finally:
        it.dispose()
        _admin(f"DROP DATABASE IF EXISTS {it.name} WITH (FORCE)")
        for role in reversed(it.model.all_roles):
            _admin(f"DROP ROLE IF EXISTS {role}")


# ----------------------------- the model: every table classified, enabled, forced -----------------------------

def test_every_commerce_table_is_classified_enabled_forced_and_the_model_is_clean(iso):
    tables = set(Base.metadata.tables)
    assert set(rls.TABLES) == tables == set(P.COMMERCE_ROW_SECURITY), "a commerce table without a scope class"
    with iso.engine(None).connect() as c:
        rows = {r[0]: (r[1], r[2]) for r in c.execute(text(
            "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class c JOIN pg_namespace n "
            "ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND relkind = 'r' AND relname = ANY(:t)"),
            {"t": list(tables)})}
        assert rows == {t: (True, True) for t in tables}
        assert rls.findings(c) == []
        assert P.audit(c, iso.model) == []
        attrs = dict(c.execute(text("SELECT rolname, rolbypassrls FROM pg_roles WHERE rolname = ANY(:r)"),
                               {"r": list(iso.model.all_roles)}).all())
        assert {r for r, bypass in attrs.items() if bypass} == {iso.model.backup}
    for base in ("commerce_app", "commerce_sweeper", "commerce_references", "commerce_staff", "commerce_ranking",
                 "commerce_weesstock"):
        with iso.engine(base).connect() as c:
            assert P.runtime_self_check(c, append_only=iso.model.append_only, guards=iso.model.guards,
                                        migration_only=iso.model.migration_only) == [], base


# ----------------------------- commerce_app: context per table -----------------------------

PUBLIC = {"sellers": 2, "shops": 2, "listings": 2, "reviews": 1, "listing_comments": 2}
PRIVATE_ZERO = {t: 0 for t in ("businesses", "business_identity_events", "shop_building_reviews", "shop_subscriptions",
                               "shop_view_events", "boost_allowances", "orders", "order_events", "receipts",
                               "idempotency_keys", "saved_listings", "comment_likes", "ranking_entitlements",
                               "listing_inquiries", "building_reviewer_designations",
                               # M8 / WP-C8: the shop-governance tables hold no row here — and stay unreachable
                               # (their own suite: tests/test_governance_isolation_postgres.py)
                               "memberships", "membership_invitations", "permission_approvals",
                               "permission_decisions", "service_purpose_records",
                               # M9 / WP-C9: the core-shop-operations tables hold no row here either (their own
                               # suite: tests/test_operations_isolation_postgres.py)
                               "shop_settings", "shop_opening_hours", "shop_hours_exceptions", "listing_variants",
                               "catalogue_events", "offers", "inventory_ledger", "suppliers", "supplier_prices",
                               "stock_transfers", "baskets", "basket_lines", "shop_orders", "shop_order_lines",
                               "shop_order_events",
                               # M10 / WP-C10: the financial tables hold no row here either (their own suite:
                               # tests/test_financial_records_append_only_postgres.py)
                               "financial_records", "financial_delegations", "financial_delegation_revocations",
                               "shop_receipts", "receipt_outbox", "receipt_delivery_attempts",
                               "receipt_statutory_references",
                               # 2026-12-15: the Project-Owner decisions — readable by commerce_app, NONE recorded
                               "owner_decisions",
                               # 2026-12-16: the development-data contract — readable by commerce_app, NONE written
                               # outside a disposable seeded database (dev/seed/tests)
                               "synthetic_provenance", "dev_shop_placements", "dev_simulated_sales")}
NO_CONTEXT = {**PUBLIC, **PRIVATE_ZERO, "boost_grants": 1, "shop_sponsored_cap_overrides": 1}
EXPECTED = {
    None: NO_CONTEXT,
    ALICE: {**NO_CONTEXT, "businesses": 1, "business_identity_events": 1, "shop_building_reviews": 1,
            "shop_subscriptions": 2, "shop_view_events": 1, "boost_allowances": 1, "orders": 2, "order_events": 2,
            "receipts": 1, "ranking_entitlements": 1, "listing_inquiries": 1},
    BOB: {**NO_CONTEXT, "businesses": 1, "business_identity_events": 1, "shop_subscriptions": 1,
          "shop_view_events": 1, "boost_grants": 2, "boost_allowances": 1, "orders": 2, "order_events": 2,
          "receipts": 1, "listing_inquiries": 1, "shop_sponsored_cap_overrides": 2},
    CAROL: {**NO_CONTEXT, "shop_subscriptions": 1, "shop_view_events": 1, "orders": 2, "order_events": 2,
            "receipts": 2, "idempotency_keys": 1, "saved_listings": 1, "comment_likes": 1, "listing_inquiries": 1},
    DAVE: {**NO_CONTEXT, "shop_subscriptions": 2, "orders": 2, "order_events": 2, "idempotency_keys": 1,
           "saved_listings": 2, "comment_likes": 1, "listing_inquiries": 1},
}


@pytest.mark.parametrize("who", [None, ALICE, BOB, CAROL, DAVE], ids=["no-context", "alice", "bob", "carol", "dave"])
def test_commerce_app_sees_exactly_its_principals_rows_in_every_table(iso, who):
    with iso.engine("commerce_app").connect() as c:
        with c.begin():
            _set(c, who)
            got = {t: _count(c, t) for t in rls.TABLES if t != "neighbourhoods"}
        assert got == {t: n for t, n in EXPECTED[who].items() if t != "neighbourhoods"}
        assert _count(c, "neighbourhoods") == iso.seeded["neighbourhoods"] > 0


@pytest.mark.parametrize("value", ["", " ", "x" * 300, "a b", "bad'quote", "\x01ctl", ":colon", "unknown-subject"],
                         ids=["empty", "blank", "too-long", "space", "quote", "control", "colon", "unknown"])
def test_empty_malformed_or_unknown_principal_sees_nothing_private_and_writes_nothing(iso, value):
    with iso.engine("commerce_app").connect() as c:
        with c.begin():
            c.execute(text("SELECT set_config('pe.principal', :p, true)"), {"p": value})
            assert {t: _count(c, t) for t in PRIVATE_ZERO} == PRIVATE_ZERO
        for stmt in ("INSERT INTO businesses (id, owner_user_uuid, trading_name) VALUES ('x', 'alice-od27', 'x')",
                     "INSERT INTO saved_listings (id, user_uuid, listing_id, seq) VALUES ('x', 'alice-od27', 'listing-A', 9)"):
            with pytest.raises(DBAPIError) as exc:
                with c.begin():
                    c.execute(text("SELECT set_config('pe.principal', :p, true)"), {"p": value})
                    c.execute(text(stmt))
            assert exc.value.orig.pgcode == "42501"


def test_raw_sql_without_any_context_reads_and_writes_nothing_private(iso):
    """The application's layer bypassed entirely: plain SQL on the runtime credential, no set_config at all."""
    with iso.engine("commerce_app", isolation_level="AUTOCOMMIT").connect() as c:
        assert {t: _count(c, t) for t in PRIVATE_ZERO} == PRIVATE_ZERO
        for stmt in ("UPDATE orders SET status = 'CANCELLED'", "DELETE FROM saved_listings",
                     "UPDATE businesses SET trading_name = 'pwned'", "UPDATE listings SET price_cents = 1",
                     "UPDATE shops SET name = 'pwned'", "DELETE FROM listings", "UPDATE sellers SET display_name = 'x'"):
            assert c.execute(text(stmt)).rowcount == 0, stmt
    with iso.engine(None).connect() as c:                      # nothing changed (superuser view)
        assert c.execute(text("SELECT count(*) FROM orders WHERE status = 'CANCELLED'")).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM saved_listings")).scalar() == 3


CROSS_WRITES = [
    ("orders", "UPDATE orders SET status = 'CANCELLED' WHERE seller_id = 'seller-B'"),
    ("orders-delete", "DELETE FROM orders WHERE seller_id = 'seller-B'"),
    ("listings", "UPDATE listings SET price_cents = 1 WHERE id = 'listing-B'"),
    ("listings-delete", "DELETE FROM listings WHERE id = 'listing-B'"),
    ("shops", "UPDATE shops SET name = 'pwned' WHERE id = 'shop-B'"),
    ("businesses", "UPDATE businesses SET trading_name = 'pwned' WHERE id = 'biz-B'"),
    ("sellers", "UPDATE sellers SET display_name = 'pwned' WHERE id = 'seller-B'"),
    ("inquiries", "UPDATE listing_inquiries SET is_read = true WHERE seller_id = 'seller-B'"),
    ("caps", "UPDATE shop_sponsored_cap_overrides SET status = 'approved', approved_cap = 99 WHERE id = 'cap-B'"),
    ("grants", "DELETE FROM boost_grants WHERE id = 'grant-B'"),
    ("allowances", "UPDATE boost_allowances SET used = 0 WHERE id = 'allow-B'"),
    ("comments", "UPDATE listing_comments SET hidden = true WHERE id = 'comment-dave'"),
    ("saves", "DELETE FROM saved_listings WHERE user_uuid = 'dave-od27'"),
    ("subscriptions", "DELETE FROM shop_subscriptions WHERE user_uuid = 'dave-od27'"),
    ("building-reviews", "UPDATE shop_building_reviews SET state = 'accepted'"),
]


@pytest.mark.parametrize("case, stmt", CROSS_WRITES, ids=[c[0] for c in CROSS_WRITES])
def test_alice_cannot_update_or_delete_bob_or_a_buyers_rows(iso, case, stmt):
    with iso.engine("commerce_app").connect() as c:
        with c.begin() as tx:
            _set(c, ALICE if case != "building-reviews" else BOB)
            assert c.execute(text(stmt)).rowcount == 0
            tx.rollback()


CROSS_INSERTS = [
    "INSERT INTO businesses (id, owner_user_uuid, trading_name) VALUES ('evil', 'bob-od27', 'x')",
    "INSERT INTO shops (id, seller_id, business_id, name, location_status) VALUES "
    "('evil', 'seller-B', 'biz-B', 'x', 'unmapped')",
    "INSERT INTO shops (id, seller_id, business_id, name, location_status) VALUES "
    "('evil', 'seller-A', 'biz-B', 'x', 'unmapped')",
    "INSERT INTO listings (id, shop_id, seller_id, title, price_cents, currency, lat, lng) VALUES "
    "('evil', 'shop-B', 'seller-B', 'x', 1, 'KES', 0, 0)",
    "INSERT INTO orders (id, listing_id, seller_id, buyer_uuid, pricing_mode, status, reference_price_cents) VALUES "
    "('evil', 'listing-B', 'seller-B', 'carol-od27', 'fixed', 'REQUESTED', 1)",
    "INSERT INTO receipts (id, order_id, buyer_uuid, seller_id, listing_id, listing_title, currency, gross_cents, "
    "commission_cents, net_to_seller_cents, chain_tip_hash, receipt_hash) VALUES ('evil', 'order-B1', 'carol-od27', "
    "'seller-B', 'listing-B', 'x', 'KES', 1, 0, 1, 'x', 'x')",
    "INSERT INTO order_events (order_id, seq, event_type, actor, row_hash) VALUES ('order-B1', 9, 'x', 'x', 'x')",
    "INSERT INTO business_identity_events (id, business_id, actor, actor_kind, event) VALUES "
    "('evil', 'biz-B', 'x', 'owner', 'x')",
    "INSERT INTO saved_listings (id, user_uuid, listing_id, seq) VALUES ('evil', 'dave-od27', 'listing-B', 7)",
    "INSERT INTO shop_sponsored_cap_overrides (id, shop_id, requested_cap, status, approved_cap) VALUES "
    "('evil', 'shop-A', 9, 'approved', 9)",
    "INSERT INTO ranking_entitlements (id, user_uuid, kind, expires_at) VALUES ('evil', 'alice-od27', 'annual', now())",
    "INSERT INTO building_reviewer_designations (subject, action, designated_by, approval_reference) VALUES "
    "('alice-od27', 'designate', 'me', 'me')",
]


@pytest.mark.parametrize("stmt", CROSS_INSERTS, ids=[s.split("(")[0].split()[-1] + f"-{i}"
                                                       for i, s in enumerate(CROSS_INSERTS)])
def test_alice_cannot_insert_rows_for_another_tenant_or_self_approve(iso, stmt):
    with iso.engine("commerce_app").connect() as c:
        with pytest.raises(DBAPIError) as exc:
            with c.begin():
                _set(c, ALICE)
                c.execute(text(stmt))
        assert exc.value.orig.pgcode == "42501", str(exc.value.orig)


def test_a_buyer_reads_its_own_orders_receipts_and_events_only(iso):
    with iso.engine("commerce_app").connect() as c:
        for buyer, orders, receipts in ((CAROL, {"order-A1", "order-B1"}, {"receipt-A1", "receipt-B1"}),
                                        (DAVE, {"order-A2", "order-B2"}, set())):
            with c.begin():
                _set(c, buyer)
                assert {r[0] for r in c.execute(text("SELECT id FROM orders"))} == orders
                assert {r[0] for r in c.execute(text("SELECT id FROM receipts"))} == receipts
                assert {r[0] for r in c.execute(text("SELECT order_id FROM order_events"))} == orders
        with c.begin():                                         # a seller: its shop's orders, both buyers
            _set(c, ALICE)
            assert {r[0] for r in c.execute(text("SELECT id FROM orders"))} == {"order-A1", "order-A2"}
            assert {r[0] for r in c.execute(text("SELECT id FROM receipts"))} == {"receipt-A1"}


def test_a_buyer_settling_changes_only_the_stock_of_its_locked_orders_listing(iso):
    with iso.engine("commerce_app").connect() as c:
        with c.begin() as tx:                                   # dave holds a PRICE_LOCKED order on listing-B
            _set(c, DAVE)
            assert c.execute(text("UPDATE listings SET stock_qty = stock_qty - 1 WHERE id = 'listing-B'")).rowcount == 1
            assert c.execute(text("UPDATE listings SET stock_qty = stock_qty - 1 WHERE id = 'listing-A'")).rowcount == 0
            tx.rollback()
        with pytest.raises(DBAPIError) as exc:                  # … and nothing else of it (the guard)
            with c.begin():
                _set(c, DAVE)
                c.execute(text("UPDATE listings SET price_cents = 1 WHERE id = 'listing-B'"))
        assert exc.value.orig.pgcode == "42501"
        with pytest.raises(DBAPIError):
            with c.begin():
                _set(c, DAVE)
                c.execute(text("UPDATE listings SET stock_qty = 0 WHERE id = 'listing-B'"))


def test_public_discovery_reads_published_tables_and_no_financial_row(iso):
    """Anonymous (no principal): the feed / search / trending / flash-sale tables answer, every private table is
    empty, and the aggregate views give counts without the rows behind them."""
    with iso.engine("commerce_app").connect() as c:
        with c.begin():
            _set(c, None)
            for t, n in PUBLIC.items():
                assert _count(c, t) == n
            for t in ("orders", "receipts", "order_events", "businesses", "saved_listings", "listing_inquiries"):
                assert _count(c, t) == 0
            assert dict(c.execute(text("SELECT listing_id, saves FROM listing_save_counts")).all()) == \
                {"listing-A": 2, "listing-B": 1}
            assert dict(c.execute(text("SELECT shop_id, followers FROM shop_follower_counts")).all()) == \
                {"shop-A": 2, "shop-B": 1}
            assert c.execute(text("SELECT count(*) FROM listings WHERE ST_DWithin(geog, "
                                  "ST_GeogFromText('SRID=4326;POINT(36.82 -1.29)'), 5000)")).scalar() == 2


def test_the_heartbeat_session_reaches_only_its_own_visitor_row(iso):
    with iso.engine("commerce_app").connect() as c:
        with c.begin():
            _set(c, None, view_session="sess-anon")
            assert [r[0] for r in c.execute(text("SELECT id FROM shop_view_events"))] == ["view-anon"]
            assert c.execute(text("UPDATE shop_view_events SET last_lat = 0")).rowcount == 1
        with c.begin():
            _set(c, None, view_session="sess-carol")            # carol's row belongs to a signed-in viewer
            assert _count(c, "shop_view_events") == 0
            assert c.execute(text("UPDATE shop_view_events SET last_lat = 0")).rowcount == 0


# ----------------------------- purpose roles: exactly their purpose -----------------------------

def test_each_purpose_role_reaches_exactly_its_purpose(iso):
    def counts(base, tables):
        with iso.engine(base).connect() as c:
            with c.begin():
                # a purpose role cannot present a tenant assertion (its key names commerce_app only), and whatever
                # custom setting it types is read by nothing: a principal grants a purpose role nothing extra
                with pytest.raises(DBAPIError) as exc:
                    with c.begin_nested():
                        _set(c, ALICE)
                assert "presenter" in str(exc.value.orig)
                c.execute(text("SELECT set_config('pe.principal', :p, true)"), {"p": ALICE})
                return {t: _count(c, t) for t in tables}

    private = ("orders", "order_events", "receipts", "businesses", "shop_building_reviews",
               "business_identity_events", "shop_sponsored_cap_overrides", "listing_inquiries", "saved_listings",
               "building_reviewer_designations")
    assert counts("commerce_sweeper", private) == {**{t: 0 for t in private}, "orders": 1, "order_events": 1}
    assert counts("commerce_references", private) == {**{t: 0 for t in private}, "shop_building_reviews": 1,
                                                       "business_identity_events": 2}
    assert counts("commerce_staff", private) == {**{t: 0 for t in private}, "shop_sponsored_cap_overrides": 2}
    assert counts("commerce_ranking", private) == {**{t: 0 for t in private}, "orders": 2}
    # WeesStock: only bob consented (sellers.weesstock_listed): his orders, receipt and inquiry — never alice's
    assert counts("commerce_weesstock", private) == {**{t: 0 for t in private}, "orders": 2, "receipts": 1,
                                                     "listing_inquiries": 1}
    with iso.engine("commerce_weesstock").connect() as c:
        assert {r[0] for r in c.execute(text("SELECT seller_id FROM receipts"))} == {"seller-B"}


def test_the_sweeper_expires_pending_orders_and_nothing_else(iso):
    with iso.engine("commerce_sweeper").connect() as c:
        with c.begin() as tx:
            assert c.execute(text("UPDATE orders SET status = 'EXPIRED', version = version + 1 "
                                  "WHERE status IN ('REQUESTED', 'OFFERED', 'COUNTERED')")).rowcount == 1
            c.execute(text("INSERT INTO order_events (order_id, seq, event_type, actor, row_hash) "
                           "VALUES ('order-A2', 1, 'expire', 'system', 'h-expire')"))
            tx.rollback()
        for stmt in ("UPDATE orders SET status = 'CANCELLED' WHERE id = 'order-A2'",          # only → EXPIRED
                     "INSERT INTO order_events (order_id, seq, event_type, actor, row_hash) "
                     "VALUES ('order-A1', 1, 'x', 'system', 'h-x')",                             # a settled order's log
                     "INSERT INTO businesses (id, owner_user_uuid, trading_name) VALUES ('x', 'x', 'x')"):
            with pytest.raises(DBAPIError) as exc:
                with c.begin():
                    c.execute(text(stmt))
            assert exc.value.orig.pgcode == "42501", stmt
        with c.begin() as tx:
            assert c.execute(text("UPDATE orders SET status = 'EXPIRED' WHERE status = 'SETTLED'")).rowcount == 0
            tx.rollback()


def test_the_references_role_moves_building_references_but_never_a_business(iso):
    with iso.engine("commerce_references").connect() as c:
        with c.begin() as tx:
            assert c.execute(text("UPDATE shops SET building_identity_status = 'unresolved'")).rowcount == 2
            tx.rollback()
        with pytest.raises(DBAPIError) as exc:
            with c.begin():
                c.execute(text("UPDATE shops SET business_id = 'biz-A' WHERE id = 'shop-B'"))
        assert exc.value.orig.pgcode == "23514"                 # trg_shops_business_immutable, for every role
        with pytest.raises(DBAPIError) as exc:
            with c.begin():
                c.execute(text("INSERT INTO building_reviewer_designations (subject, action, designated_by, "
                               "approval_reference) VALUES ('me', 'designate', 'me', 'me')"))
        assert exc.value.orig.pgcode == "42501"                 # migration-only: it cannot designate itself
        assert c.execute(text("UPDATE orders SET status = 'x'")).rowcount == 0
        c.rollback()


def test_the_runtime_role_cannot_become_a_purpose_role_or_switch_row_security_off(iso):
    with iso.engine("commerce_app", isolation_level="AUTOCOMMIT").connect() as c:
        for stmt in [f"SET ROLE {iso.role(r)}" for r in ("commerce_sweeper", "commerce_references", "commerce_staff",
                                                          "commerce_ranking", "commerce_weesstock")] + [
                f"SET ROLE {iso.model.owner}", "SET row_security = off; SELECT count(*) FROM orders",
                "ALTER TABLE orders DISABLE ROW LEVEL SECURITY", "ALTER TABLE orders NO FORCE ROW LEVEL SECURITY",
                "DROP POLICY pe_party_select ON orders",
                "CREATE POLICY evil ON orders FOR SELECT USING (true)", "ALTER ROLE CURRENT_USER BYPASSRLS"]:
            with pytest.raises(DBAPIError) as exc:
                c.exec_driver_sql(stmt)
            assert exc.value.orig.pgcode == "42501", (stmt, exc.value.orig.pgcode)


def test_the_backup_role_reads_every_row_and_writes_nothing(iso):
    with iso.engine("commerce_backup").connect() as c:
        assert _count(c, "orders") == 4 and _count(c, "receipts") == 2 and _count(c, "businesses") == 2
        assert P.backup_self_check(c) == []
        with pytest.raises(DBAPIError) as exc:
            c.execute(text("UPDATE orders SET status = 'x'"))
        assert exc.value.orig.pgcode == "42501"
        c.rollback()


# ----------------------------- the application's own path: context at every transaction begin -----------------------------

def test_a_request_that_commits_and_continues_keeps_its_principal_in_every_transaction(iso):
    """core/tenancy.py: the after_begin listener sets the context again for the transaction that follows a commit
    (the spike measured a once-per-request context vanish after the first commit: 500 rows → 0)."""
    db = tenancy.mark_request_session(sessionmaker(bind=iso.engine("commerce_app"))())
    try:
        tenancy.bind(db, tenancy.principal_scope(CAROL, _assertion(iso, CAROL)))
        seen = []
        for _ in range(3):
            seen.append((db.execute(text("SELECT commerce_principal()")).scalar(),
                         db.execute(text("SELECT count(*) FROM orders")).scalar()))
            db.commit()                                           # a new transaction begins on the next statement
        try:
            db.execute(text("SELECT 1/0"))
        except DBAPIError:
            db.rollback()                                         # an error path: rollback, then go on
        seen.append((db.execute(text("SELECT commerce_principal()")).scalar(),
                     db.execute(text("SELECT count(*) FROM orders")).scalar()))
        assert seen == [(CAROL, 2)] * 4
        tenancy.bind(db, None)
        db.rollback()
        with pytest.raises(tenancy.ScopeMissing):                 # an unbound request session refuses the ORM
            from PE.commerce.models import Order
            db.query(Order).all()
    finally:
        db.close()


def test_the_api_runs_every_transaction_of_a_request_under_its_principal(iso):
    """A real route through the real dependency chain (scoped_db) on commerce_app: POST /businesses commits, then
    the response reads the row back in a NEW transaction; GET /businesses lists only the caller's own."""
    from fastapi.testclient import TestClient

    from PE.commerce.core.auth import CommercePrincipal, get_current_principal
    from PE.commerce.core.database import get_db
    from PE.commerce.main import app

    factory = sessionmaker(bind=iso.engine("commerce_app"))
    who = {"sub": ALICE}

    def _db():
        db = tenancy.mark_request_session(factory())
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_principal] = lambda: CommercePrincipal(
        sub=who["sub"], role="user", scopes=("commerce_trade", "create:trades"),
        db_assertion=_assertion(iso, who["sub"]))
    try:
        client = TestClient(app)
        r = client.post("/api/v1/businesses", json={"trading_name": "Alice Two"})
        assert r.status_code == 201, r.text
        assert {b["trading_name"] for b in client.get("/api/v1/businesses").json()["businesses"]} == \
            {"Biz A", "Alice Two"}
        assert client.get("/api/v1/businesses/biz-B").status_code == 404           # bob's: uniform 404
        who["sub"] = BOB
        assert {b["trading_name"] for b in client.get("/api/v1/businesses").json()["businesses"]} == {"Biz B"}
    finally:
        app.dependency_overrides.clear()
        with iso.engine(None).begin() as c:
            # M8 / WP-C8: registering the business left its attribution row (services/attribution.py) in the
            # append-only decision log, which no role can delete: the superuser of this DISPOSABLE database lifts
            # the guard for the clean-up of the test's own row, and puts it back.
            assert c.execute(text("SELECT count(*) FROM permission_decisions WHERE actor_user_uuid = :a "
                                  "AND permission = 'shop_profile.business.register'"), {"a": ALICE}).scalar() == 1
            c.execute(text("ALTER TABLE permission_decisions DISABLE TRIGGER trg_permission_decisions_append_only"))
            c.execute(text("DELETE FROM permission_decisions WHERE business_id IN "
                           "(SELECT id FROM businesses WHERE trading_name = 'Alice Two')"))
            c.execute(text("ALTER TABLE permission_decisions ENABLE TRIGGER trg_permission_decisions_append_only"))
            c.execute(text("DELETE FROM business_identity_events WHERE business_id IN "
                           "(SELECT id FROM businesses WHERE trading_name = 'Alice Two')"))
            c.execute(text("DELETE FROM businesses WHERE trading_name = 'Alice Two'"))


# ----------------------------- the pool: no context outlives its transaction -----------------------------

def test_no_context_leaks_across_2000_interleaved_pooled_transactions_with_rollbacks_and_errors(iso):
    """The spike's method on the real policies: a pool of 2 connections, 8 threads, two tenants alternating; about
    1 transaction in 10 sets NO context, 1 in 10 rolls back, 1 in 10 raises inside the transaction. Every
    transaction records the context it found BEFORE setting its own, and the orders it then saw."""
    eng = create_engine(iso.url(iso.role("commerce_app")), pool_size=2, max_overflow=0, pool_pre_ping=True)
    tenants = {ALICE: {"order-A1", "order-A2"}, CAROL: {"order-A1", "order-B1"}}
    total, per_thread = 2400, 300
    stats = {"inherited": 0, "foreign_rows": 0, "unset_saw_rows": 0, "rolled_back": 0, "errors": 0, "done": 0}
    lock = threading.Lock()
    rnd = random.Random(27)
    plan = [(list(tenants)[i % 2], rnd.random()) for i in range(total)]

    def worker(k):
        for who, dice in plan[k * per_thread:(k + 1) * per_thread]:
            local = {"inherited": 0, "foreign_rows": 0, "unset_saw_rows": 0, "rolled_back": 0, "errors": 0}
            try:
                with eng.connect() as c:
                    tx = c.begin()
                    before = c.execute(text("SELECT commerce_principal()")).scalar()
                    if before:
                        local["inherited"] += 1
                    unset = dice < 0.1
                    if not unset:
                        _set(c, who)
                    seen = {r[0] for r in c.execute(text("SELECT id FROM orders"))}
                    if unset and seen:
                        local["unset_saw_rows"] += 1
                    if not unset and seen - tenants[who]:
                        local["foreign_rows"] += 1
                    if 0.1 <= dice < 0.2:
                        tx.rollback()
                        local["rolled_back"] += 1
                    elif 0.2 <= dice < 0.3:
                        try:
                            c.execute(text("SELECT 1/0"))
                        except DBAPIError:
                            local["errors"] += 1
                        tx.rollback()
                    else:
                        tx.commit()
            finally:
                with lock:
                    for key, v in local.items():
                        stats[key] += v
                    stats["done"] += 1

    threads = [threading.Thread(target=worker, args=(k,)) for k in range(total // per_thread)]
    t0 = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    stats["seconds"] = round(time.perf_counter() - t0, 2)
    eng.dispose()
    _evidence("pool-leak", stats)
    print("COMMERCE RLS POOL " + json.dumps(stats))
    assert stats["done"] == total
    assert (stats["inherited"], stats["foreign_rows"], stats["unset_saw_rows"]) == (0, 0, 0)
    assert stats["rolled_back"] > 100 and stats["errors"] > 100


# ----------------------------- start-up refuses a database without row security -----------------------------

@pytest.mark.parametrize("change, expect", [
    ("ALTER TABLE orders DISABLE ROW LEVEL SECURITY", "row security is not ENABLED on orders"),
    ("ALTER TABLE receipts NO FORCE ROW LEVEL SECURITY", "row security is not FORCED on receipts"),
    ("DROP POLICY pe_party_select ON orders", "row security policy pe_party_select on orders is missing"),
    ("DROP VIEW listing_save_counts", "aggregate view listing_save_counts is missing"),
])
def test_production_start_up_refuses_a_database_without_row_security(iso, change, expect):
    from PE.commerce.core.schema_check import DatabaseNotReady, verify_database
    from PE.commerce.core.database import apply_row_security
    with iso.engine("owner").begin() as c:
        c.execute(text(change))
    try:
        with pytest.raises(DatabaseNotReady) as exc:
            verify_database(iso.engine("commerce_app"))
        assert expect in exc.value.findings
    finally:
        apply_row_security(iso.engine("owner"), iso.model)          # the migration repairs it (idempotent)
    verify_database(iso.engine("commerce_app"))
    with iso.engine("owner").connect() as c:
        assert rls.findings(c) == []


def test_the_installation_is_idempotent_and_replaces_a_tampered_policy(iso):
    from PE.commerce.core.database import apply_row_security
    create_tables(bind=iso.engine("owner"), model=iso.model)          # a whole second migration over the policies
    assert apply_row_security(iso.engine("owner"), iso.model)["policy_sets_replaced"] == 0
    with iso.engine("owner").begin() as c:
        c.execute(text("DROP POLICY pe_party_select ON receipts"))
        c.execute(text("CREATE POLICY pe_party_select ON receipts FOR SELECT TO PUBLIC USING (true)"))
    assert apply_row_security(iso.engine("owner"), iso.model)["policy_sets_replaced"] == 1
    with iso.engine("commerce_app").connect() as c:
        with c.begin():
            _set(c, DAVE)
            assert _count(c, "receipts") == 0


# ----------------------------- the cost of the policies (bounded) -----------------------------

def _evidence(name: str, data: dict) -> None:
    root = os.environ.get("PE_REPORTS")
    if root:
        with open(os.path.join(root, f"commerce-rls-{name}.json"), "w") as f:
            json.dump(data, f, indent=1, sort_keys=True)


def test_policy_cost_is_measured_bounded(iso):
    """Database planning + execution (EXPLAIN ANALYZE, interleaved, 60 runs per case) of the reads the policies
    shape most: a seller's latest orders (one-hop seller policy), a buyer's orders, an order's events (the join
    policy through orders) and a receipt page — each with and without the application's own predicate, against
    the same query as the owner (the all-rows policy: the baseline). 20 000 synthetic orders, 100 sellers. The
    numbers are evidence (PE_REPORTS/commerce-rls-policy-cost.json), not a threshold; only sanity is asserted."""
    owner = iso.engine("owner")
    n_sellers, n_orders = 100, 20_000
    with owner.begin() as c:
        c.execute(text("INSERT INTO sellers (id, user_uuid, display_name) SELECT 'bs-' || g, 'bu-' || g, 'b' "
                       "FROM generate_series(1, :n) g"), {"n": n_sellers})
        c.execute(text("INSERT INTO orders (id, listing_id, seller_id, buyer_uuid, pricing_mode, status, "
                       "reference_price_cents, created_at) SELECT 'bo-' || g, 'listing-A', 'bs-' || (g % :s + 1), "
                       "'bb-' || (g % 500), 'fixed', 'SETTLED', 100, now() - (g || ' minutes')::interval "
                       "FROM generate_series(1, :n) g"), {"s": n_sellers, "n": n_orders})
        c.execute(text("INSERT INTO order_events (order_id, seq, event_type, actor, row_hash) "
                       "SELECT id, 0, 'open', 'buyer', md5(id) FROM orders WHERE id LIKE 'bo-%'"))
        c.execute(text("INSERT INTO receipts (id, order_id, buyer_uuid, seller_id, listing_id, listing_title, "
                       "currency, gross_cents, commission_cents, net_to_seller_cents, chain_tip_hash, receipt_hash, "
                       "issued_at) SELECT 'br-' || id, id, buyer_uuid, seller_id, 'listing-A', 'x', 'KES', 100, 3, "
                       "97, md5(id), md5('r' || id), created_at FROM orders WHERE id LIKE 'bo-%'"))
        c.execute(text("ANALYZE"))
    cases = {
        "seller_orders": ("SELECT id FROM orders WHERE seller_id = 'bs-7' ORDER BY created_at DESC LIMIT 20",
                          "SELECT id FROM orders ORDER BY created_at DESC LIMIT 20", "bu-7"),
        "buyer_orders": ("SELECT id FROM orders WHERE buyer_uuid = 'bb-7' ORDER BY created_at DESC LIMIT 20",
                         "SELECT id FROM orders ORDER BY created_at DESC LIMIT 20", "bb-7"),
        "order_events_join_policy": ("SELECT * FROM order_events WHERE order_id = 'bo-707'",
                                     "SELECT * FROM order_events WHERE order_id = 'bo-707'", "bu-8"),
        "seller_receipts": ("SELECT id FROM receipts WHERE seller_id = 'bs-7' ORDER BY issued_at DESC LIMIT 20",
                            "SELECT id FROM receipts ORDER BY issued_at DESC LIMIT 20", "bu-7"),
    }
    runs = 60

    def timed(conn, sql):
        plan = conn.execute(text("EXPLAIN (ANALYZE, FORMAT JSON) " + sql)).scalar()
        top = plan[0] if isinstance(plan, list) else json.loads(plan)[0]
        return top["Planning Time"] + top["Execution Time"]

    results = {}
    with owner.connect() as oc, iso.engine("commerce_app").connect() as ac:
        for name, (with_pred, policy_only, who) in cases.items():
            samples = {"owner_baseline": [], "rls_with_app_predicate": [], "rls_policy_only": []}
            for _ in range(runs):
                with oc.begin():
                    samples["owner_baseline"].append(timed(oc, with_pred))
                with ac.begin():
                    _set(ac, who)
                    samples["rls_with_app_predicate"].append(timed(ac, with_pred))
                    samples["rls_policy_only"].append(timed(ac, policy_only))
            results[name] = {k: {"median_ms": round(statistics.median(v), 3),
                                 "p90_ms": round(sorted(v)[int(len(v) * 0.9)], 3)} for k, v in samples.items()}
    with owner.begin() as c:
        for t, col in (("receipts", "id"), ("order_events", "order_id"), ("orders", "id")):
            c.execute(text(f"DELETE FROM {t} WHERE {col} LIKE :p"), {"p": "br-%" if t == "receipts" else "bo-%"})
        c.execute(text("DELETE FROM sellers WHERE id LIKE 'bs-%'"))
    out = {"orders": n_orders, "sellers": n_sellers, "runs_per_case": runs, "cases": results,
           "server": "PostgreSQL (CI cluster)", "load_note": "shared CI machine: compare within a case only"}
    _evidence("policy-cost", out)
    print("COMMERCE RLS COST " + json.dumps(out))
    for case in results.values():
        assert all(0 < v["median_ms"] < 5_000 for v in case.values())
