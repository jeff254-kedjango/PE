"""M9 / WP-C9 — the core shop operations enforced by PostgreSQL itself, with the REAL restricted roles and direct SQL.

A database provisioned exactly as production and installed by the migration path — NO test-harness policy
(tests/operations_pg_support.py). It holds two businesses seeded THROUGH THE API by their own people: alice's A with
two branches (A1, A2) and bob's B with one (B1) — catalogue items (a draft among them), variants, offers, suppliers
with prices, a transfer A1 → A2, baskets and shop orders of two customers. Then, connected as each role with the
principal a database-verified assertion:

  * every NEW table has row-level security ENABLED and FORCED, its policies, its guards (registered in
    ops/db/privileges.py — production start-up refuses a database without one) and no SECURITY DEFINER function;
  * each principal reaches exactly its tenant's private rows in EVERY new table: nothing with no context, nothing
    cross-business, a branch Manager nothing of the other branch, a customer its own basket and order only, a purpose
    role nothing at all; a DRAFT listing (and its variants) is no row for anybody but the shop's operators;
  * cross-tenant writes touch 0 rows or are refused; nobody forges a ledger row, a transfer across businesses, an
    order transition or a price snapshot;
  * the ledger, the transfers, the publication history, the order lines and the fulfilment history are APPEND-ONLY
    for the runtime role (no grant) AND for the owner (trigger);
  * a transfer is ATOMIC: a failure in its second half leaves nothing of its first;
  * a membership revoked mid-transaction opens nothing on the NEXT statement;
  * the data migration: a database built by the M8 release upgrades with every listing still published, every
    quantity kept and one opening-balance ledger row per product listing.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from PE.commerce.core import rls, rls_operations
from PE.commerce.core.database import Base
from PE.ops.db import privileges as P

from .governance_support import API, auth, business, idem, member, shop
from .operations_pg_support import build_database, drop_database, establish, rows, scalar, serving
from .operations_support import add_variant, adjust, basket_put, checkout, create_item, move, ok
from .test_schema_postgis import _BOOT, _PG_URL, _current_root, _extract, _run

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

ALICE, BOB = "alice-c9", "bob-c9"                          # the Owners of business A and business B
AMGR, A1MGR, A2MGR, ASTF, TEMP = "amgr-c9", "a1mgr-c9", "a2mgr-c9", "astf-c9", "temp-c9"
BMGR = "bmgr-c9"
CAROL, DAVE, ERIN = "carol-c9", "dave-c9", "erin-c9"       # customers (erin: of nothing)
OPERATIONS = ("shop_settings", "shop_opening_hours", "shop_hours_exceptions", "listing_variants", "catalogue_events",
              "offers", "inventory_ledger", "suppliers", "supplier_prices", "stock_transfers", "baskets",
              "basket_lines", "shop_orders", "shop_order_lines", "shop_order_events")
PUBLISHED = ("shop_settings", "shop_opening_hours", "shop_hours_exceptions")
APPEND_ONLY = ("inventory_ledger", "stock_transfers", "catalogue_events", "shop_order_lines", "shop_order_events")
PURPOSE_ROLES = ("commerce_sweeper", "commerce_references", "commerce_staff", "commerce_ranking",
                 "commerce_weesstock")

def _seed(it) -> None:
    soon = (datetime.now(timezone.utc) + timedelta(days=20)).isoformat()
    with serving(it) as clients:
        c = clients()
        it.biz_a = business(c, ALICE, "Business A")["business_id"]
        it.biz_b = business(c, BOB, "Business B")["business_id"]
        it.a1 = shop(c, ALICE, "Branch A1", it.biz_a, lat=-1.292, lng=36.8219)["id"]
        it.a2 = shop(c, ALICE, "Branch A2", it.biz_a, lat=-1.302, lng=36.8219)["id"]
        it.b1 = shop(c, BOB, "Branch B1", it.biz_b, lat=-1.312, lng=36.8219)["id"]
        member(c, ALICE, it.biz_a, AMGR, "manager")
        member(c, ALICE, it.biz_a, A1MGR, "manager", shop_id=it.a1)
        member(c, ALICE, it.biz_a, A2MGR, "manager", shop_id=it.a2)
        member(c, ALICE, it.biz_a, ASTF, "staff", duty_profile="stock_assistant", shop_id=it.a1)
        it.temp_membership = member(c, ALICE, it.biz_a, TEMP, "staff", duty_profile="cashier",
                                    shop_id=it.a1)["membership_id"]
        member(c, BOB, it.biz_b, BMGR, "manager")
        for sid, who in ((it.a1, A1MGR), (it.a2, A2MGR), (it.b1, BMGR)):
            ok(c.put(f"{API}/shops/{sid}/hours", headers=auth(who),
                     json={"weekly": [{"weekday": 0, "opens": "08:00", "closes": "18:00"}]}))
            ok(c.put(f"{API}/shops/{sid}/hours/exceptions/2026-12-25", json={"closed": True}, headers=auth(who)))
            ok(c.patch(f"{API}/shops/{sid}/settings", json={"preparation_minutes": 10}, headers=auth(who)))
        it.items = {}
        for key, sid, who in (("a1", it.a1, A1MGR), ("a2", it.a2, A2MGR), ("b1", it.b1, BMGR)):
            it.items[key] = create_item(c, who, sid, f"Unga {key}", price_cents=20000, stock_qty=50)["id"]
            shirt = create_item(c, who, sid, f"Shirt {key}", price_cents=90000, publish=False)
            for name in ("S", "M", "L"):
                shirt = add_variant(c, who, sid, shirt["id"], name, price_cents=90000, stock_qty=10)
            ok(c.post(f"{API}/shops/{sid}/catalogue/items/{shirt['id']}/publish", headers=auth(who)))
            it.items[f"shirt_{key}"] = shirt["id"]
            it.items[f"variant_{key}"] = shirt["variants"][1]["id"]
            draft = create_item(c, who, sid, f"Draft {key}", price_cents=5000, stock_qty=3, publish=False)
            draft = add_variant(c, who, sid, draft["id"], "Only", price_cents=5000, stock_qty=3)
            it.items[f"draft_{key}"] = draft["id"]
            ok(c.post(f"{API}/shops/{sid}/offers", headers=auth(who), json={
                "name": f"Live {key}", "kind": "percent", "percent_off": 10, "ends_at": soon}), 201)
            ended = ok(c.post(f"{API}/shops/{sid}/offers", headers=auth(who), json={
                "name": f"Ended {key}", "kind": "amount", "amount_off_cents": 100, "ends_at": soon}), 201)
            ok(c.post(f"{API}/shops/{sid}/offers/{ended['id']}/end", headers=auth(who)))
        for biz, who, key in ((it.biz_a, ALICE, "a1"), (it.biz_b, BOB, "b1")):
            supplier = ok(c.post(f"{API}/businesses/{biz}/suppliers", headers=auth(who),
                                 json={"name": f"Supplier of {key}", "phone": "0700 111 222"}), 201)
            ok(c.put(f"{API}/businesses/{biz}/suppliers/{supplier['id']}/prices", headers=auth(who),
                     json={"listing_id": it.items[key], "cost_cents": 12345}))
        r = c.post(f"{API}/shops/{it.a1}/inventory/transfers", headers={**auth(AMGR), **idem("seed-transfer")},
                   json={"from": {"listing_id": it.items["a1"]},
                         "to": {"shop_id": it.a2, "listing_id": it.items["a2"]}, "quantity": 5})
        it.transfer = ok(r, 201)["id"]
        # customers: carol buys in A1 (accepted) and holds a basket there; dave buys in B1 and in A2
        basket_put(c, CAROL, it.a1, it.items["a1"], 2)
        basket_put(c, CAROL, it.a1, it.items["shirt_a1"], 1, it.items["variant_a1"])
        it.order_a1 = checkout(c, CAROL, it.a1).json()["id"]
        move(c, A1MGR, it.a1, it.order_a1, "accepted")
        basket_put(c, CAROL, it.a1, it.items["a1"], 1)
        basket_put(c, DAVE, it.b1, it.items["b1"], 3)
        it.order_b1 = checkout(c, DAVE, it.b1).json()["id"]
        basket_put(c, DAVE, it.a2, it.items["a2"], 1)
        it.order_a2 = checkout(c, DAVE, it.a2).json()["id"]          # placed
        basket_put(c, DAVE, it.b1, it.items["b1"], 1)


@pytest.fixture(scope="module")
def ops():
    it = build_database("cops")
    try:
        _seed(it)
        yield it
    finally:
        drop_database(it)


def _as(it, role: str = "commerce_app"):
    return it.engine(role).connect()


def _ids(conn, table: str, column: str = "id") -> set:
    return {str(r[0]) for r in conn.execute(text(f"SELECT {column} FROM {table}"))}


def _truth(it, table: str, where: str = "true", **params) -> set:
    return {str(r[0]) for r in rows(it, f"SELECT {_pk(table)} FROM {table} WHERE {where}", **params)}


def _pk(table: str) -> str:
    return "shop_id" if table == "shop_settings" else "id"


# ----------------------------- the model -----------------------------

def test_the_operations_tables_are_classified_guarded_and_the_role_model_is_clean(ops):
    assert set(OPERATIONS) <= set(rls.TABLES) and set(OPERATIONS) <= set(P.COMMERCE_ROW_SECURITY)
    assert set(rls.TABLES) == set(Base.metadata.tables) == set(P.COMMERCE_ROW_SECURITY)
    registered = {(g.table, g.trigger, g.function, g.tgtype) for g in P.COMMERCE.guards}
    assert set(rls_operations.OPERATIONS_GUARDS) <= registered, "an operations guard start-up would not check"
    assert set(APPEND_ONLY) <= set(P.COMMERCE.append_only)
    # WP-C9 adds no role and no grant to a purpose role
    assert set(P.COMMERCE.runtime) == {"commerce_app", *PURPOSE_ROLES}
    assert {t for t, *_ in rls_operations.OPERATIONS_POLICIES} == set(OPERATIONS) | {"listings", "shops"}
    assert {to for *_x, to in rls_operations.OPERATIONS_POLICIES} == {"app", "public"}
    with ops.engine(None).connect() as c:
        flags = {r[0]: (r[1], r[2]) for r in c.execute(text(
            "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class c JOIN pg_namespace n "
            "ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND relkind = 'r' AND relname = ANY(:t)"),
            {"t": list(OPERATIONS)})}
        assert flags == {t: (True, True) for t in OPERATIONS}
        assert rls.findings(c) == []
        assert P.audit(c, ops.model) == []
        installed = {(r[0], r[1]) for r in c.execute(text(
            "SELECT c.relname, t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
            "WHERE NOT t.tgisinternal AND t.tgenabled = 'O'"))}
        assert {(g[0], g[1]) for g in rls_operations.OPERATIONS_GUARDS} <= installed
        # the guards and the helper run with the CALLER's rights: no SECURITY DEFINER function was added
        functions = [g[2] for g in rls_operations.OPERATIONS_GUARDS] + ["commerce_operates_shop",
                                                                         "listings_party_write_guard"]
        definer = [r[0] for r in c.execute(text(
            "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE n.nspname = 'public' AND p.prosecdef AND p.proname = ANY(:f)"), {"f": functions})]
        assert definer == []
        # no BYPASSRLS but the backup role; the runtime role owns nothing
        attrs = dict(c.execute(text("SELECT rolname, rolbypassrls FROM pg_roles WHERE rolname = ANY(:r)"),
                               {"r": list(ops.model.all_roles)}).all())
        assert {r for r, bypass in attrs.items() if bypass} == {ops.model.backup}
    for base in ("commerce_app", *PURPOSE_ROLES):
        with ops.engine(base).connect() as c:
            assert P.runtime_self_check(c, append_only=ops.model.append_only, guards=ops.model.guards,
                                        migration_only=ops.model.migration_only) == [], base


# ----------------------------- what each verified principal reaches -----------------------------

def test_with_no_context_no_private_row_is_reachable_and_a_draft_is_no_row(ops):
    with _as(ops) as c, c.begin():
        establish(ops, c, None)
        for table in OPERATIONS:
            if table in PUBLISHED:
                assert _ids(c, table, _pk(table)) == _truth(ops, table), table
            elif table == "offers":
                assert _ids(c, table) == _truth(ops, table, "ended_at IS NULL AND starts_at <= now() AND ends_at > now()")
            elif table == "listing_variants":
                assert _ids(c, table) == _truth(
                    ops, table, "listing_id IN (SELECT id FROM listings WHERE catalogue_status <> 'draft')")
            else:
                assert _ids(c, table) == set(), f"{table}: readable with no principal"
        listings = _ids(c, "listings")
        assert listings == _truth(ops, "listings", "catalogue_status <> 'draft'")
        assert not listings & {ops.items["draft_a1"], ops.items["draft_a2"], ops.items["draft_b1"]}


@pytest.mark.parametrize("role", PURPOSE_ROLES)
def test_a_purpose_role_reaches_no_private_operations_row(ops, role):
    """WP-C9 names no purpose role in any policy: a cross-shop service credential reads the published rows a table
    has for everybody and NOTHING private — and holds no draft."""
    with _as(ops, role) as c, c.begin():
        for table in OPERATIONS:
            if table in PUBLISHED or table in ("offers", "listing_variants"):
                continue
            readable = c.execute(text("SELECT has_table_privilege(:t, 'SELECT')"), {"t": table}).scalar()
            assert not readable or _ids(c, table) == set(), f"{role} reads {table}"
        if c.execute(text("SELECT has_table_privilege('listings', 'SELECT')")).scalar():
            assert not _ids(c, "listings") & {ops.items["draft_a1"], ops.items["draft_b1"]}


def _expected(it, who: str) -> dict:
    """The ids each principal must see in the private tables — computed from the truth with the tenant rule."""
    a_shops, b_shops = f"('{it.a1}', '{it.a2}')", f"('{it.b1}')"
    shops = {ALICE: a_shops, AMGR: a_shops, A1MGR: f"('{it.a1}')", A2MGR: f"('{it.a2}')", ASTF: f"('{it.a1}')",
             BOB: b_shops, BMGR: b_shops}.get(who)
    wide = {ALICE: it.biz_a, AMGR: it.biz_a, BOB: it.biz_b, BMGR: it.biz_b}.get(who)
    out = {}
    for table in ("catalogue_events", "inventory_ledger"):
        out[table] = _truth(it, table, f"shop_id IN {shops}") if shops else set()
    for table in ("suppliers", "supplier_prices"):
        out[table] = _truth(it, table, "business_id = :b", b=wide) if wide else set()
    out["stock_transfers"] = _truth(it, "stock_transfers", f"from_shop_id IN {shops} OR to_shop_id IN {shops}") \
        if shops else set()
    mine = f"shop_id IN {shops}" if shops else "false"
    out["baskets"] = _truth(it, "baskets", f"customer_uuid = :u OR {mine}", u=who)
    out["basket_lines"] = _truth(it, "basket_lines", f"basket_id IN (SELECT id FROM baskets WHERE customer_uuid = :u "
                                                     f"OR {mine})", u=who)
    out["shop_orders"] = _truth(it, "shop_orders", f"buyer_uuid = :u OR {mine}", u=who)
    for table in ("shop_order_lines", "shop_order_events"):
        out[table] = _truth(it, table, f"order_id IN (SELECT id FROM shop_orders WHERE buyer_uuid = :u OR {mine})",
                            u=who)
    live = "(ended_at IS NULL AND starts_at <= now() AND ends_at > now())"
    out["offers"] = _truth(it, "offers", f"{live} OR {mine}")
    out["listings"] = _truth(it, "listings", f"catalogue_status <> 'draft' OR {mine}")
    out["listing_variants"] = _truth(it, "listing_variants", f"listing_id IN (SELECT id FROM listings WHERE "
                                                             f"catalogue_status <> 'draft' OR {mine})")
    return out


@pytest.mark.parametrize("who", [ALICE, AMGR, A1MGR, A2MGR, ASTF, BOB, BMGR, CAROL, DAVE, ERIN])
def test_each_principal_reaches_exactly_its_tenants_rows_in_every_new_table(ops, who):
    expected = _expected(ops, who)
    with _as(ops) as c, c.begin():
        establish(ops, c, who)
        for table, ids in expected.items():
            assert _ids(c, table) == ids, f"{who}: {table}"
    # the seed is not trivial: the tenants really hold rows the others must not see
    everything = {t: _truth(ops, t) for t in expected}
    if who in (A1MGR, ASTF):
        assert expected["inventory_ledger"] and expected["inventory_ledger"] < everything["inventory_ledger"]
        assert expected["shop_orders"] == {ops.order_a1}                    # not A2's, not B's
        assert expected["suppliers"] == set()                               # business-level: not a branch member's
        assert expected["stock_transfers"] == {ops.transfer}
    if who == BOB:
        assert expected["shop_orders"] == {ops.order_b1} and len(expected["suppliers"]) == 1
        assert expected["stock_transfers"] == set()
        assert ops.items["draft_b1"] in expected["listings"] and ops.items["draft_a1"] not in expected["listings"]
    if who == CAROL:
        assert expected["shop_orders"] == {ops.order_a1} and len(expected["baskets"]) == 2
        assert expected["inventory_ledger"] == set() and expected["catalogue_events"] == set()
        assert ops.items["draft_a1"] not in expected["listings"]
    if who == DAVE:
        assert expected["shop_orders"] == {ops.order_b1, ops.order_a2}
    if who == ERIN:
        assert all(expected[t] == set() for t in ("baskets", "shop_orders", "inventory_ledger", "suppliers"))
    if who == ALICE:
        assert expected["shop_orders"] == {ops.order_a1, ops.order_a2} and len(expected["suppliers"]) == 1
        assert {ops.items["draft_a1"], ops.items["draft_a2"]} <= expected["listings"]
        assert ops.items["draft_b1"] not in expected["listings"]


# ----------------------------- cross-tenant writes -----------------------------

def _refused(conn, sql: str, match: str, **params) -> None:
    with pytest.raises(DBAPIError, match=match):
        with conn.begin_nested():
            conn.execute(text(sql), params)


def _touches(conn, sql: str, **params) -> int:
    return conn.execute(text(sql), params).rowcount


def test_cross_tenant_writes_touch_nothing_or_are_refused(ops):
    it = ops
    with _as(ops) as c, c.begin():
        establish(ops, c, BOB)                                   # the Owner of business B, aimed at business A
        for sql in ("UPDATE offers SET name = 'x' WHERE shop_id = :s",
                    "UPDATE shop_settings SET preparation_minutes = 1 WHERE shop_id = :s",
                    "DELETE FROM shop_opening_hours WHERE shop_id = :s",
                    "DELETE FROM shop_hours_exceptions WHERE shop_id = :s",
                    "UPDATE listing_variants SET price_cents = 1 WHERE shop_id = :s",
                    "UPDATE listings SET catalogue_status = 'published', is_active = true WHERE shop_id = :s",
                    "UPDATE listings SET stock_qty = 0 WHERE shop_id = :s",
                    "UPDATE shops SET name = 'taken over' WHERE id = :s",
                    "UPDATE shop_orders SET fulfilment_status = 'accepted' WHERE shop_id = :s",
                    "UPDATE baskets SET status = 'abandoned' WHERE shop_id = :s",
                    "DELETE FROM basket_lines WHERE basket_id IN (SELECT id FROM baskets WHERE shop_id = :s)",
                    "UPDATE suppliers SET name = 'x' WHERE business_id = :b",
                    "DELETE FROM supplier_prices WHERE business_id = :b"):
            assert _touches(c, sql, s=it.a1, b=it.biz_a) == 0, sql
        rls_error = "row-level security"
        _refused(c, "INSERT INTO offers (id, business_id, shop_id, name, kind, percent_off, starts_at, ends_at, "
                    "created_by) VALUES ('o-x', :b, :s, 'planted', 'percent', 90, now(), now() + interval '1 day', "
                    ":u)", rls_error, b=it.biz_a, s=it.a1, u=BOB)
        _refused(c, "INSERT INTO suppliers (id, business_id, name, name_key, created_by) VALUES ('s-x', :b, 'p', 'p', "
                    ":u)", rls_error, b=it.biz_a, u=BOB)
        _refused(c, "INSERT INTO shop_settings (shop_id, business_id, updated_by) VALUES (:s, :b, :u)",
                 rls_error, s=it.a2, b=it.biz_a, u=BOB)
        _refused(c, "INSERT INTO listing_variants (id, listing_id, shop_id, business_id, name, price_cents) VALUES "
                    "('v-x', :l, :s, :b, 'planted', 1)", rls_error, l=it.items["a1"], s=it.a1, b=it.biz_a)
        _refused(c, "INSERT INTO inventory_ledger (id, business_id, shop_id, listing_id, delta, balance_after, "
                    "reason, actor_user_uuid, actor_kind) VALUES (990001, :b, :s, :l, 5, 50, 'found', :u, 'owner')",
                 "row-level security|balance", b=it.biz_a, s=it.a1, l=it.items["a1"], u=BOB)
        # a transfer INTO or OUT OF another business — even one bob operates one side of
        _refused(c, "INSERT INTO stock_transfers (id, business_id, from_shop_id, to_shop_id, from_listing_id, "
                    "to_listing_id, quantity, actor_user_uuid, actor_kind) VALUES ('t-x', :b, :f, :t, :fl, :tl, 1, "
                    ":u, 'owner')", "row-level security|same business", b=it.biz_b, f=it.b1, t=it.a1,
                 fl=it.items["b1"], tl=it.items["a1"], u=BOB)
        _refused(c, "INSERT INTO shop_orders (id, shop_id, business_id, buyer_uuid, basket_id, fulfilment_method, "
                    "currency, subtotal_cents, discount_cents, total_cents, line_count) SELECT 'so-x', shop_id, "
                    "business_id, :u, id, 'collection', 'KES', 1, 0, 1, 1 FROM baskets LIMIT 1",
                 "row-level security|violates", u=CAROL)                              # an order in carol's name
        c.rollback()
    with _as(ops) as c, c.begin():
        establish(ops, c, A1MGR)                                 # a Manager of branch A1, aimed at branch A2
        assert _touches(c, "UPDATE shop_orders SET fulfilment_status = 'accepted' WHERE id = :o", o=it.order_a2) == 0
        assert _touches(c, "UPDATE listings SET stock_qty = 0 WHERE shop_id = :s", s=it.a2) == 0
        assert _touches(c, "UPDATE offers SET name = 'x' WHERE shop_id = :s", s=it.a2) == 0
        assert _touches(c, "UPDATE suppliers SET name = 'x'") == 0               # business-level: not a branch's
        _refused(c, "INSERT INTO inventory_ledger (id, business_id, shop_id, listing_id, delta, balance_after, "
                    "reason, actor_user_uuid, actor_kind) VALUES (990002, :b, :s, :l, 1, 56, 'found', :u, 'manager')",
                 "row-level security|balance_after", b=it.biz_a, s=it.a2, l=it.items["a2"], u=A1MGR)
        # … in its OWN branch it writes — as itself only
        _refused(c, "INSERT INTO catalogue_events (listing_id, shop_id, business_id, event, actor_user_uuid, "
                    "actor_role) VALUES (:l, :s, :b, 'published', :u, 'owner')", "row-level security",
                 l=it.items["a1"], s=it.a1, b=it.biz_a, u=ALICE)
        # … and it edits the shop's profile, never its point, its building or its business (the member guard)
        assert _touches(c, "UPDATE shops SET description = 'by the manager' WHERE id = :s", s=it.a1) == 1
        # (2026-12-19) the storefront hero slides are part of the published profile
        assert _touches(c, "UPDATE shops SET hero_media = '[{\"kind\":\"image\",\"url\":\"/uploads/h.png\"}]' "
                           "WHERE id = :s", s=it.a1) == 1
        for sql in ("UPDATE shops SET wsp_id = 'wsp:building:X' WHERE id = :s",
                    "UPDATE shops SET lat = 0, lng = 0 WHERE id = :s",
                    "UPDATE shops SET handle = 'taken' WHERE id = :s",
                    "UPDATE shops SET hero_media = '[]', wsp_id = 'wsp:building:X' WHERE id = :s"):
            _refused(c, sql, "a member edits the profile", s=it.a1)
        _refused(c, "UPDATE listings SET shop_id = :other WHERE id = :l", "never changes its shop|row-level security",
                 other=it.a2, l=it.items["a1"])
        c.rollback()


def test_a_customer_moves_stock_and_its_order_only_as_the_guards_allow(ops):
    it = ops
    with _as(ops) as c, c.begin():
        establish(ops, c, DAVE)                                  # dave: a PLACED order in A2 for 1 unit of unga
        # stock of an item he ordered: by the quantity he ordered, nothing else of the row, nothing more
        _refused(c, "UPDATE listings SET stock_qty = stock_qty - 5 WHERE id = :l", "by one unit", l=it.items["a2"])
        _refused(c, "UPDATE listings SET price_cents = 1 WHERE id = :l", "only the seller changes",
                 l=it.items["a2"])
        assert _touches(c, "UPDATE listings SET stock_qty = stock_qty + 1 WHERE id = :l", l=it.items["a2"]) == 1
        # an item he did NOT order, a variant, another shop's item: no row
        assert _touches(c, "UPDATE listings SET stock_qty = 0 WHERE id = :l", l=it.items["a1"]) == 0
        assert _touches(c, "UPDATE listing_variants SET stock_qty = 0") == 0
        # the ledger: he cannot read it; he appends only the rows of HIS order, as himself
        assert _ids(c, "inventory_ledger") == set()
        _refused(c, "INSERT INTO inventory_ledger (id, business_id, shop_id, listing_id, delta, balance_after, "
                    "reason, actor_user_uuid, actor_kind, reference_type, reference_id) VALUES (990003, :b, :s, :l, "
                    "40, 90, 'received', :u, 'customer', 'shop_order', :o)", "row-level security|balance_after",
                 b=it.biz_a,
                 s=it.a2, l=it.items["a2"], u=DAVE, o=it.order_a2)
        _refused(c, "INSERT INTO inventory_ledger (id, business_id, shop_id, listing_id, delta, balance_after, "
                    "reason, actor_user_uuid, actor_kind, reference_type, reference_id) VALUES (990004, :b, :s, :l, "
                    "1, 46, 'order_cancelled', :u, 'customer', 'shop_order', :o)", "row-level security|balance_after",
                 b=it.biz_a, s=it.a1, l=it.items["a1"], u=DAVE, o=it.order_a1)       # carol's order
        # his order: he cancels it while placed — he does not accept it, re-price it, or delete it
        _refused(c, "UPDATE shop_orders SET fulfilment_status = 'accepted' WHERE id = :o",
                 "the customer only cancels", o=it.order_a2)
        _refused(c, "UPDATE shop_orders SET total_cents = 1, subtotal_cents = 1, discount_cents = 0 WHERE id = :o",
                 "is not changed", o=it.order_a2)
        _refused(c, "UPDATE shop_orders SET fulfilment_status = 'cancelled', cancel_reason = 'x', cancelled_by = "
                    ":other, cancelled_role = 'customer', cancelled_at = now() WHERE id = :o",
                 "names the verified person", o=it.order_a2, other=CAROL)
        assert _touches(c, "DELETE FROM shop_orders WHERE id = :o", o=it.order_a2) == 0     # no policy lets it
        _refused(c, "UPDATE shop_order_lines SET unit_price_cents = 1 WHERE order_id = :o",
                 "permission denied", o=it.order_a2)
        assert _touches(c, "UPDATE shop_orders SET fulfilment_status = 'cancelled', cancel_reason = 'changed my "
                           "mind', cancelled_by = :u, cancelled_role = 'customer', cancelled_at = now() "
                           "WHERE id = :o", o=it.order_a2, u=DAVE) == 1
        c.rollback()                                             # (the seed stays as it was)
    with _as(ops) as c, c.begin():
        establish(ops, c, CAROL)                                 # carol: her order in A1 is ACCEPTED
        _refused(c, "UPDATE shop_orders SET fulfilment_status = 'cancelled', cancel_reason = 'late', cancelled_by = "
                    ":u, cancelled_role = 'customer', cancelled_at = now() WHERE id = :o",
                 "the customer only cancels", o=it.order_a1, u=CAROL)
        assert _touches(c, "UPDATE listings SET stock_qty = stock_qty + 1 WHERE id = :l", l=it.items["a1"]) == 0
        assert _touches(c, "UPDATE shop_orders SET fulfilment_status = 'cancelled' WHERE id = :o", o=it.order_b1) == 0
        c.rollback()


def test_the_fulfilment_machine_is_the_databases_too(ops):
    """As the shop's Manager directly in SQL: only a legal move; a cancellation needs its reason and names the
    verified person; the price snapshot does not change."""
    it = ops
    with _as(ops) as c, c.begin():
        establish(ops, c, A1MGR)
        for state in ("placed", "ready", "collected", "delivered", "dispatched"):
            _refused(c, "UPDATE shop_orders SET fulfilment_status = :t WHERE id = :o", "fulfilment machine",
                     t=state, o=it.order_a1)                     # accepted → only prepared | cancelled
        _refused(c, "UPDATE shop_orders SET fulfilment_status = 'cancelled' WHERE id = :o",
                 "ck_shop_orders_cancellation|names the verified person", o=it.order_a1)
        _refused(c, "UPDATE shop_orders SET buyer_uuid = :u WHERE id = :o", "is not changed", u=A1MGR, o=it.order_a1)
        _refused(c, "UPDATE shop_orders SET version = version - 1 WHERE id = :o", "never goes back", o=it.order_a1)
        assert _touches(c, "UPDATE shop_orders SET fulfilment_status = 'prepared', version = version + 1 "
                           "WHERE id = :o", o=it.order_a1) == 1
        _refused(c, "UPDATE shop_orders SET fulfilment_status = 'collected' WHERE id = :o", "fulfilment machine",
                 o=it.order_a1)                                  # prepared → ready first
        c.rollback()


# ----------------------------- append-only -----------------------------

@pytest.mark.parametrize("table", APPEND_ONLY)
def test_append_only_tables_refuse_update_delete_and_truncate_for_every_role(ops, table):
    assert scalar(ops, f"SELECT count(*) FROM {table}") > 0
    column = {"inventory_ledger": "note", "stock_transfers": "note", "catalogue_events": "note",
              "shop_order_lines": "title", "shop_order_events": "note"}[table]
    for who in (ALICE, A1MGR, CAROL):
        with _as(ops) as c, c.begin():
            establish(ops, c, who)
            for sql in (f"UPDATE {table} SET {column} = 'rewritten'", f"DELETE FROM {table}",
                        f"TRUNCATE {table}"):
                _refused(c, sql, "permission denied")
            c.rollback()
    # the OWNER of the table (the migration credential) is refused by the trigger — nobody rewrites history
    with ops.engine("owner").connect() as c, c.begin():
        for sql in (f"UPDATE {table} SET {column} = 'rewritten'", f"DELETE FROM {table}",
                    f"TRUNCATE {table}"):
            _refused(c, sql, "append-only")
        c.rollback()


def test_a_ledger_row_must_carry_the_balance_of_the_item_it_names(ops):
    it = ops
    with _as(ops) as c, c.begin():
        establish(ops, c, A1MGR)
        balance = c.execute(text("SELECT stock_qty FROM listings WHERE id = :l"), {"l": it.items["a1"]}).scalar()
        insert = ("INSERT INTO inventory_ledger (id, business_id, shop_id, listing_id, variant_id, delta, "
                  "balance_after, reason, actor_user_uuid, actor_kind) VALUES (:i, :b, :s, :l, :v, 1, :bal, 'found', "
                  ":u, 'manager')")
        base = dict(b=it.biz_a, s=it.a1, l=it.items["a1"], v=None, u=A1MGR)
        _refused(c, insert, "balance_after is not the balance", i=990010, bal=balance + 7, **base)
        _refused(c, insert, "attributed to the verified person|row-level security", i=990011, bal=balance,
                 **{**base, "u": ALICE})
        _refused(c, insert, "not a variant of the item", i=990012, bal=balance,
                 **{**base, "v": it.items["variant_a2"]})
        _refused(c, insert, "not a shop location of the business|row-level security", i=990013, bal=balance,
                 **{**base, "b": it.biz_b})
        # the true one: the balance moved and its row written together
        c.execute(text("UPDATE listings SET stock_qty = stock_qty + 1 WHERE id = :l"), {"l": it.items["a1"]})
        c.execute(text(insert), dict(i=990014, bal=balance + 1, **base))
        c.rollback()


# ----------------------------- transfer atomicity -----------------------------

def test_a_transfer_is_atomic_a_failure_in_its_second_half_leaves_nothing(ops, monkeypatch):
    """The destination side of a transfer fails AFTER the source was decreased and its row written: the whole
    transaction is gone — no transfer row, no ledger row, the source balance as it was."""
    from PE.commerce.services import inventory
    it = ops
    before = (scalar(ops, "SELECT stock_qty FROM listings WHERE id = :l", l=it.items["a1"]),
              scalar(ops, "SELECT stock_qty FROM listings WHERE id = :l", l=it.items["a2"]),
              scalar(ops, "SELECT count(*) FROM stock_transfers"), scalar(ops, "SELECT count(*) FROM inventory_ledger"))
    real, calls = inventory._append, []

    def failing(db, movement, balance_after):
        calls.append(movement.reason)
        if len(calls) == 2:
            raise RuntimeError("the destination side failed")
        return real(db, movement, balance_after)

    monkeypatch.setattr(inventory, "_append", failing)
    with serving(ops) as clients:
        r = clients().post(f"{API}/shops/{it.a1}/inventory/transfers", headers={**auth(AMGR), **idem("atomic-1")},
                           json={"from": {"listing_id": it.items["a1"]},
                                 "to": {"shop_id": it.a2, "listing_id": it.items["a2"]}, "quantity": 4})
        assert r.status_code == 500 and len(calls) == 2
        monkeypatch.setattr(inventory, "_append", real)
        after = (scalar(ops, "SELECT stock_qty FROM listings WHERE id = :l", l=it.items["a1"]),
                 scalar(ops, "SELECT stock_qty FROM listings WHERE id = :l", l=it.items["a2"]),
                 scalar(ops, "SELECT count(*) FROM stock_transfers"),
                 scalar(ops, "SELECT count(*) FROM inventory_ledger"))
        assert after == before
        assert scalar(ops, "SELECT count(*) FROM idempotency_keys WHERE idem_key = 'atomic-1'") == 0
        # the same request, retried with the same key once the fault is gone: it happens, once
        r = clients().post(f"{API}/shops/{it.a1}/inventory/transfers", headers={**auth(AMGR), **idem("atomic-1")},
                           json={"from": {"listing_id": it.items["a1"]},
                                 "to": {"shop_id": it.a2, "listing_id": it.items["a2"]}, "quantity": 4})
        t = ok(r, 201)
        assert [e["reason"] for e in t["entries"]] == ["transfer_out", "transfer_in"]
        # and back, so that the seed's balances are what the other tests expect
        ok(clients().post(f"{API}/shops/{it.a2}/inventory/transfers", headers={**auth(AMGR), **idem("atomic-back")},
                          json={"from": {"listing_id": it.items["a2"]},
                                "to": {"shop_id": it.a1, "listing_id": it.items["a1"]}, "quantity": 4}), 201)
    assert scalar(ops, "SELECT stock_qty FROM listings WHERE id = :l", l=it.items["a1"]) == before[0]
    assert scalar(ops, "SELECT stock_qty FROM listings WHERE id = :l", l=it.items["a2"]) == before[1]


def test_the_api_serves_each_tenant_its_own_operations_under_the_real_policies(ops):
    """Through the real application on the runtime role: the reads the seed's people may do answer with THEIR rows,
    and the cross-tenant ones with the uniform 404 — the policies and the engine agree."""
    it = ops
    with serving(ops) as clients:
        c = clients()
        assert {e["shop_id"] for e in ok(c.get(f"{API}/shops/{it.a1}/inventory/ledger", headers=auth(A1MGR)))[
            "entries"]} == {it.a1}
        assert [o["id"] for o in ok(c.get(f"{API}/shops/{it.a1}/shop-orders", headers=auth(A1MGR)))["items"]] == [
            it.order_a1]
        assert len(ok(c.get(f"{API}/businesses/{it.biz_a}/suppliers", headers=auth(AMGR)))["suppliers"]) == 1
        drafts = ok(c.get(f"{API}/shops/{it.a1}/catalogue", params={"status": "draft"}, headers=auth(A1MGR)))["items"]
        assert [d["id"] for d in drafts] == [it.items["draft_a1"]]
        for who, path in ((BMGR, f"/shops/{it.a1}/inventory/ledger"), (A1MGR, f"/shops/{it.a2}/shop-orders"),
                          (BOB, f"/businesses/{it.biz_a}/suppliers"), (CAROL, f"/shops/{it.a1}/baskets"),
                          (A2MGR, f"/shops/{it.a1}/catalogue")):
            r = c.get(f"{API}{path}", headers=auth(who))
            assert r.status_code == 404 and r.json()["detail"] == {"code": "not-found"}, (who, path)
        assert c.get(f"{API}/catalogue/items/{it.items['draft_a1']}", headers=auth(CAROL)).status_code == 404
        assert it.items["draft_a1"] not in c.get(f"{API}/shops/{it.a1}/items", headers=auth(CAROL)).text
        mine = ok(c.get(f"{API}/me/shop-orders", headers=auth(DAVE)))["items"]
        assert {o["id"] for o in mine} == {it.order_b1, it.order_a2}
        # a Staff member of the branch: the tenant boundary admits it, the PERMISSION does not (safe minimum)
        r = c.get(f"{API}/shops/{it.a1}/inventory/ledger", headers=auth(ASTF))
        assert r.status_code == 403 and r.json()["detail"]["code"] == "permission-denied"
        r = adjust(c, ASTF, it.a1, it.items["a1"], delta=1, reason="found", expect=403)
        assert r.json()["detail"]["code"] == "permission-denied"


# ----------------------------- revocation -----------------------------

def test_a_revoked_membership_opens_nothing_on_the_next_statement(ops):
    """Inside ONE open transaction of the member, while its assertion (the Weespas session) stays valid."""
    it = ops
    with _as(ops) as c, c.begin():
        establish(ops, c, TEMP)
        assert len(_ids(c, "inventory_ledger")) > 0 and it.order_a1 in _ids(c, "shop_orders")
        assert it.items["draft_a1"] in _ids(c, "listings")
        with ops.engine("owner").begin() as owner:               # the Owner removes the member — meanwhile
            owner.execute(text("UPDATE memberships SET revoked_by = :a, revoked_at = now(), revocation_reason = "
                               "'left' WHERE id = :m"), {"a": ALICE, "m": it.temp_membership})
        assert _ids(c, "inventory_ledger") == set() and _ids(c, "shop_orders") == set()
        assert _ids(c, "catalogue_events") == set() and it.items["draft_a1"] not in _ids(c, "listings")
        assert _touches(c, "UPDATE offers SET name = 'x' WHERE shop_id = :s", s=it.a1) == 0
        c.rollback()
    with serving(ops) as clients:
        r = clients().get(f"{API}/shops/{it.a1}/branch", headers=auth(TEMP))
        assert r.status_code == 404 and r.json()["detail"] == {"code": "not-found"}


# ----------------------------- readiness -----------------------------

def test_production_startup_refuses_a_database_that_misses_an_operations_protection(ops):
    def guard_findings():
        with _as(ops) as c:
            return P.runtime_self_check(c, append_only=ops.model.append_only, guards=ops.model.guards,
                                        migration_only=ops.model.migration_only)

    def rls_findings():
        with ops.engine(None).connect() as c:
            return rls.findings(c)

    assert guard_findings() == [] and rls_findings() == []
    owner = ops.engine("owner")
    for table, trigger in (("inventory_ledger", "trg_inventory_ledger_append_only"),
                           ("shop_orders", "trg_shop_orders_guard"), ("shops", "trg_shops_member_write_guard")):
        with owner.begin() as c:
            c.execute(text(f"ALTER TABLE {table} DISABLE TRIGGER {trigger}"))
        try:
            assert any(trigger in f for f in guard_findings()), trigger
        finally:
            with owner.begin() as c:
                c.execute(text(f"ALTER TABLE {table} ENABLE TRIGGER {trigger}"))
    with owner.begin() as c:
        c.execute(text("ALTER TABLE inventory_ledger NO FORCE ROW LEVEL SECURITY"))
    try:
        assert any("inventory_ledger" in f for f in rls_findings())
    finally:
        with owner.begin() as c:
            c.execute(text("ALTER TABLE inventory_ledger FORCE ROW LEVEL SECURITY"))
    with owner.begin() as c:
        c.execute(text("DROP POLICY pe_party_select ON shop_orders"))
    try:
        assert any("pe_party_select" in f and "shop_orders" in f for f in rls_findings())
    finally:
        from PE.commerce.core.database import apply_row_security
        apply_row_security(owner, ops.model)
    with owner.begin() as c:                                    # the runtime role may not rewrite the ledger
        c.execute(text(f"GRANT UPDATE ON inventory_ledger TO {ops.role('commerce_app')}"))
    try:
        assert any("inventory_ledger" in f for f in guard_findings())
    finally:
        with owner.begin() as c:
            c.execute(text(f"REVOKE UPDATE ON inventory_ledger FROM {ops.role('commerce_app')}"))
    assert guard_findings() == [] and rls_findings() == []


# ----------------------------- the data migration -----------------------------

_SEED_M8 = """
    from datetime import datetime, timedelta, timezone
    from PE.commerce.core.database import SessionLocal
    from PE.commerce.models.business import Business
    from PE.commerce.models.listing import Listing
    from PE.commerce.models.seller import Seller, Shop
    from PE.commerce.services import proximity

    db = SessionLocal()
    seller = Seller(user_uuid="seller-m8", display_name="Mama Mboga")
    business = Business(owner_user_uuid="seller-m8", trading_name="Mama Mboga")
    db.add_all([seller, business]); db.flush()
    shop = Shop(seller_id=seller.id, business_id=business.id, name="Kibanda")
    proximity.set_location(shop, -1.2921, 36.8219)
    db.add(shop); db.flush()
    rows = [("sukuma", 7, True, "product"), ("kale", 0, True, "product"), ("deleted beans", 4, False, "product"),
            ("a post", 0, True, "post")]
    for title, stock, active, kind in rows:
        li = Listing(shop_id=shop.id, seller_id=seller.id, title=title, price_cents=5000, currency="KES",
                     stock_qty=stock, is_active=active, post_kind=kind)
        proximity.set_location(li, -1.2921, 36.8219)
        db.add(li)
    db.commit()
    db.close()
"""
M8_RELEASE = "fa1fc89"                                           # M8 as delivered: the release before WP-C9


def test_a_database_built_by_the_m8_release_keeps_its_listings_published_and_its_stock(new_db, tmp_path):
    """Existing listings stay PUBLISHED, no quantity is reset, and each product listing gets ONE opening-balance
    ledger row equal to its quantity — on the first boot of this release and on no later one."""
    old_root = _extract(M8_RELEASE, tmp_path / M8_RELEASE)
    url = new_db()
    _run(old_root, url, _BOOT)
    _run(old_root, url, _SEED_M8)
    eng = create_engine(url)
    with eng.connect() as c:
        before = c.execute(text("SELECT title, stock_qty, is_active, price_cents FROM listings ORDER BY title")).all()
        assert "catalogue_status" not in {r[0] for r in c.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'listings'"))}

    _run(_current_root(), url, _BOOT)                            # the upgrade
    _run(_current_root(), url, _BOOT)                            # … and every later boot

    with eng.connect() as c:
        after = c.execute(text("SELECT title, stock_qty, is_active, price_cents FROM listings ORDER BY title")).all()
        assert after == before                                   # nothing reset, nothing re-priced, nothing hidden
        status = dict(c.execute(text("SELECT title, catalogue_status FROM listings")).all())
        assert status == {"sukuma": "published", "kale": "published", "a post": "published",
                          "deleted beans": "removed"}
        assert dict(c.execute(text("SELECT title, has_variants FROM listings")).all()) == dict.fromkeys(status, False)
        ledger = c.execute(text(
            "SELECT l.title, g.delta, g.balance_after, g.reason, g.actor_kind, g.actor_user_uuid, g.variant_id "
            "FROM inventory_ledger g JOIN listings l ON l.id = g.listing_id ORDER BY l.title")).all()
        assert ledger == [(title, stock, stock, "opening_balance", "migration", "commerce schema upgrade (M9)", None)
                          for title, stock in (("deleted beans", 4), ("kale", 0), ("sukuma", 7))]
        # the business and shop identities of the M8 database are what they were
        assert c.execute(text("SELECT count(*) FROM businesses")).scalar() == 1
        assert c.execute(text("SELECT count(*) FROM shops WHERE business_id IS NOT NULL")).scalar() == 1
        # negative stock can no longer be written (the constraint added by the upgrade binds new writes)
        with pytest.raises(DBAPIError, match="ck_listings_stock_nonnegative"):
            c.execute(text("UPDATE listings SET stock_qty = -1 WHERE title = 'sukuma'"))
    eng.dispose()


@pytest.fixture
def new_db():
    """Empty databases on the COMMERCE_TEST_PG_URL server; dropped afterwards (as tests/test_schema_postgis.py)."""
    import uuid

    from sqlalchemy.engine import make_url

    from .test_schema_postgis import _admin
    made: list[str] = []

    def _make() -> str:
        name = "cmig_" + uuid.uuid4().hex[:10]
        _admin(f"CREATE DATABASE {name}")
        made.append(name)
        return make_url(_PG_URL).set(database=name).render_as_string(hide_password=False)

    yield _make
    for name in made:
        _admin(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
