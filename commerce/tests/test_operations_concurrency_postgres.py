"""M9 / WP-C9 — real concurrency on PostgreSQL: no overselling, no negative stock, no lost update, no double order.

A production-provisioned database (tests/operations_pg_support.py), the REAL application on the restricted runtime
role through one connection pool, and N threads released at the same instant — each request its own session, its
own transaction and its own database-verified principal. After every race the balances are compared with the
append-only ledger (``inventory.reconcile``): every unit that moved has its row, and nothing moved twice.

    overselling          more customers than units check out at once → exactly "units" orders, the rest refused
    variants             the same, per variant; the other variants untouched
    idempotency          the same checkout (one Idempotency-Key) sent 6 times at once → ONE order
    lost updates         concurrent adjustments (and the legacy stock endpoint) on one unit → every delta counted
    transfers            opposite transfers between two branches at once → no deadlock, balances conserved;
                         competing transfers beyond the source's stock → never negative; one key → one transfer
    fulfilment           concurrent moves of one order → exactly one wins; accept vs cancel → one outcome, stock
                         consistent with it
"""
from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy.orm import Session

from PE.commerce.services import inventory

from .governance_support import API, auth, business, idem, member, shop
from .operations_pg_support import build_database, drop_database, rows, scalar, serving, together
from .operations_support import add_variant, basket_put, create_item, ok
from .test_schema_postgis import _PG_URL

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

OWNER, MANAGER = "cc-owner", "cc-manager"


@pytest.fixture(scope="module")
def ops():
    it = build_database("ccon")
    try:
        with serving(it) as clients:
            client = clients()
            it.business_id = business(client, OWNER, "Concurrency Traders")["business_id"]
            it.a = shop(client, OWNER, "Branch A", it.business_id, lat=-1.292, lng=36.8219)["id"]
            it.b = shop(client, OWNER, "Branch B", it.business_id, lat=-1.302, lng=36.8219)["id"]
            member(client, OWNER, it.business_id, MANAGER, "manager")
        yield it
    finally:
        drop_database(it)


def _item(client, it, shop_id, stock, title=None):
    return create_item(client, MANAGER, shop_id, title or f"Item {uuid.uuid4().hex[:6]}", price_cents=10000,
                       stock_qty=stock)["id"]


def _reconciled(it, *shops):
    with Session(bind=it.engine("owner")) as db:
        for shop_id in shops:
            assert inventory.reconcile(db, shop_id) == [], shop_id


def _checkout(client, who, shop_id, key):
    return client.post(f"{API}/shops/{shop_id}/basket/checkout", json={"fulfilment_method": "collection"},
                       headers={**auth(who), **idem(key)})


def test_overselling_is_impossible_under_concurrency(ops):
    """5 units, 12 customers checking out at the same instant: exactly 5 orders; the stock ends at 0, never below."""
    units, n = 5, 12
    with serving(ops, pool_size=10) as clients:
        setup = clients()
        item = _item(setup, ops, ops.a, units)
        buyers = [f"cc-buyer-{uuid.uuid4().hex[:8]}" for _ in range(n)]
        for who in buyers:
            basket_put(setup, who, ops.a, item, 1)
        thread_clients = [clients() for _ in range(n)]
        results = together(n, lambda i: _checkout(thread_clients[i], buyers[i], ops.a, f"over-{i}"))
    codes = sorted(r.status_code for r in results)
    assert codes == [201] * units + [409] * (n - units), [getattr(r, "text", r) for r in results][:3]
    assert {r.json()["detail"]["code"] for r in results if r.status_code == 409} == {"insufficient-stock"}
    assert scalar(ops, "SELECT stock_qty FROM listings WHERE id = :i", i=item) == 0
    assert scalar(ops, "SELECT count(*) FROM shop_order_lines WHERE listing_id = :i", i=item) == units
    assert rows(ops, "SELECT delta, reason FROM inventory_ledger WHERE listing_id = :i AND reason = 'sale'",
                i=item) == [(-1, "sale")] * units
    # the balances the sales left are 4, 3, 2, 1, 0 — each exactly once: the row lock serialised them
    assert sorted(r[0] for r in rows(ops, "SELECT balance_after FROM inventory_ledger WHERE listing_id = :i "
                                          "AND reason = 'sale'", i=item)) == [0, 1, 2, 3, 4]
    # the refused customers still hold their baskets; nothing of a refused checkout stayed
    assert scalar(ops, "SELECT count(*) FROM baskets b JOIN basket_lines l ON l.basket_id = b.id "
                       "WHERE l.listing_id = :i AND b.status = 'active'", i=item) == n - units
    _reconciled(ops, ops.a)
    _evidence("overselling", {"units": units, "customers": n, "orders": units, "refused": n - units})


def test_a_variant_is_never_oversold_and_the_other_variants_are_untouched(ops):
    with serving(ops, pool_size=10) as clients:
        setup = clients()
        shirt = create_item(setup, MANAGER, ops.a, "Race shirt", price_cents=90000, publish=False)
        for name, stock in (("S", 7), ("M", 6), ("L", 9)):
            shirt = add_variant(setup, MANAGER, ops.a, shirt["id"], name, price_cents=90000, stock_qty=stock)
        ok(setup.post(f"{API}/shops/{ops.a}/catalogue/items/{shirt['id']}/publish", headers=auth(MANAGER)))
        medium = next(v["id"] for v in shirt["variants"] if v["name"] == "M")
        n = 8
        buyers = [f"cc-vbuyer-{uuid.uuid4().hex[:8]}" for _ in range(n)]
        for who in buyers:
            basket_put(setup, who, ops.a, shirt["id"], 2, medium)          # 8 × 2 wanted, 6 in stock
        thread_clients = [clients() for _ in range(n)]
        results = together(n, lambda i: _checkout(thread_clients[i], buyers[i], ops.a, f"var-{i}"))
    assert sorted(r.status_code for r in results) == [201] * 3 + [409] * 5
    stock = dict(rows(ops, "SELECT name, stock_qty FROM listing_variants WHERE listing_id = :i", i=shirt["id"]))
    assert stock == {"S": 7, "M": 0, "L": 9}
    assert scalar(ops, "SELECT stock_qty FROM listings WHERE id = :i", i=shirt["id"]) == 16     # the sum
    _reconciled(ops, ops.a)


def test_a_duplicate_idempotent_checkout_creates_one_order(ops):
    """The same request — one Idempotency-Key — six times at the same instant: one order, the stock taken once,
    and every response names that order."""
    with serving(ops, pool_size=8) as clients:
        setup = clients()
        item = _item(setup, ops, ops.a, 10)
        other = _item(setup, ops, ops.a, 10)
        who = f"cc-retry-{uuid.uuid4().hex[:8]}"
        basket_put(setup, who, ops.a, item, 3)
        basket_put(setup, who, ops.a, other, 1)
        n = 6
        thread_clients = [clients() for _ in range(n)]
        key = f"dup-{uuid.uuid4().hex}"
        results = together(n, lambda i: _checkout(thread_clients[i], who, ops.a, key))
        codes = sorted(r.status_code for r in results)
        assert set(codes) <= {200, 201} and codes.count(201) == 1, [(r.status_code, r.text[:120]) for r in results]
        assert len({r.json()["id"] for r in results}) == 1
        order_id = results[0].json()["id"]
        # a later retry with the same key: the same order again
        again = _checkout(setup, who, ops.a, key)
        assert again.status_code == 200 and again.json()["id"] == order_id
    assert scalar(ops, "SELECT count(*) FROM shop_orders WHERE buyer_uuid = :u", u=who) == 1
    assert scalar(ops, "SELECT stock_qty FROM listings WHERE id = :i", i=item) == 7
    assert scalar(ops, "SELECT stock_qty FROM listings WHERE id = :i", i=other) == 9
    assert scalar(ops, "SELECT count(*) FROM inventory_ledger WHERE reference_id = :o", o=order_id) == 2
    assert scalar(ops, "SELECT count(*) FROM idempotency_keys WHERE order_id = :o", o=order_id) == 1
    _reconciled(ops, ops.a)


def test_concurrent_adjustments_lose_no_update(ops):
    """12 concurrent ±1 adjustments and 8 concurrent +1 changes through the LEGACY stock endpoint, on one unit each:
    every delta is counted and every one has its ledger row; the ledger chain has no gap."""
    with serving(ops, pool_size=10) as clients:
        setup = clients()
        item = _item(setup, ops, ops.a, 10)
        n = 12                                            # (the service admits 12 requests in flight: core/admission.py)
        thread_clients = [clients() for _ in range(n)]

        def adjust(i):
            return thread_clients[i].post(
                f"{API}/shops/{ops.a}/inventory/adjustments", headers={**auth(MANAGER), **idem(f"adj-{item}-{i}")},
                json={"listing_id": item, "delta": 1 if i % 4 else -1, "reason": "correction"})
        results = together(n, adjust)
        assert [r.status_code for r in results] == [201] * n, [(r.status_code, r.text[:120]) for r in results][:3]
        expected = 10 + sum(1 if i % 4 else -1 for i in range(n))
        assert scalar(ops, "SELECT stock_qty FROM listings WHERE id = :i", i=item) == expected
        # the legacy owner endpoint (PATCH /listings/{id}/stock, delta): locked, ledgered
        legacy = ok(setup.post(f"{API}/shops/{ops.a}/listings", headers=auth(OWNER),
                               json={"title": "Legacy race", "price_cents": 1000, "stock_qty": 5}), 201)["id"]
        m = 8
        results = together(m, lambda i: thread_clients[i].patch(
            f"{API}/listings/{legacy}/stock", json={"delta": 1}, headers=auth(OWNER)))
        assert [r.status_code for r in results] == [200] * m
        assert scalar(ops, "SELECT stock_qty FROM listings WHERE id = :i", i=legacy) == 5 + m
        assert scalar(ops, "SELECT count(*) FROM inventory_ledger WHERE listing_id = :i AND reason = "
                           "'manual_adjustment'", i=legacy) == m
    assert scalar(ops, "SELECT count(*) FROM inventory_ledger WHERE listing_id = :i AND reason = 'correction'",
                  i=item) == n
    _reconciled(ops, ops.a)


def _transfer(client, source_shop, source_item, target_shop, target_item, quantity, key):
    return client.post(f"{API}/shops/{source_shop}/inventory/transfers", headers={**auth(MANAGER), **idem(key)},
                       json={"from": {"listing_id": source_item},
                             "to": {"shop_id": target_shop, "listing_id": target_item}, "quantity": quantity})


def test_concurrent_transfers_never_deadlock_never_go_negative_and_conserve_stock(ops):
    with serving(ops, pool_size=12) as clients:
        setup = clients()
        in_a, in_b = _item(setup, ops, ops.a, 10), _item(setup, ops, ops.b, 10)
        n = 12
        thread_clients = [clients() for _ in range(n)]

        # 1. OPPOSITE directions at once (A→B and B→A): a naive lock order would deadlock
        def opposite(i):
            if i % 2:
                return _transfer(thread_clients[i], ops.a, in_a, ops.b, in_b, 1, f"opp-{in_a}-{i}")
            return _transfer(thread_clients[i], ops.b, in_b, ops.a, in_a, 1, f"opp-{in_a}-{i}")
        results = together(n, opposite)
        assert [r.status_code for r in results] == [201] * n, [(r.status_code, r.text[:160]) for r in results][:3]
        assert scalar(ops, "SELECT stock_qty FROM listings WHERE id = :i", i=in_a) == 10
        assert scalar(ops, "SELECT stock_qty FROM listings WHERE id = :i", i=in_b) == 10
        assert scalar(ops, "SELECT count(*) FROM stock_transfers WHERE from_listing_id IN (:a, :b)",
                      a=in_a, b=in_b) == n
        # every transfer has exactly its two linked rows, out and in, the same person
        pairs = rows(ops, "SELECT reference_id, count(*), sum(delta), count(DISTINCT actor_user_uuid), "
                          "count(DISTINCT reason) FROM inventory_ledger WHERE reference_type = 'transfer' "
                          "AND listing_id IN (:a, :b) GROUP BY reference_id", a=in_a, b=in_b)
        assert len(pairs) == n and {p[1:] for p in pairs} == {(2, 0, 1, 2)}

        # 2. COMPETING transfers that together exceed the source: never negative
        source, target = _item(setup, ops, ops.a, 5), _item(setup, ops, ops.b, 0)
        m = 9
        results = together(m, lambda i: _transfer(thread_clients[i], ops.a, source, ops.b, target, 1,
                                                  f"cmp-{source}-{i}"))
        assert sorted(r.status_code for r in results) == [201] * 5 + [409] * 4
        assert {r.json()["detail"]["code"] for r in results if r.status_code == 409} == {"insufficient-stock"}
        assert scalar(ops, "SELECT stock_qty FROM listings WHERE id = :i", i=source) == 0
        assert scalar(ops, "SELECT stock_qty FROM listings WHERE id = :i", i=target) == 5
        assert scalar(ops, "SELECT count(*) FROM stock_transfers WHERE from_listing_id = :i", i=source) == 5

        # 3. ONE key, six times at once: one transfer
        one, two = _item(setup, ops, ops.a, 8), _item(setup, ops, ops.b, 0)
        key = f"dupt-{uuid.uuid4().hex}"
        results = together(6, lambda i: _transfer(thread_clients[i], ops.a, one, ops.b, two, 3, key))
        codes = sorted(r.status_code for r in results)
        assert set(codes) <= {200, 201} and codes.count(201) == 1, [(r.status_code, r.text[:120]) for r in results]
        assert len({r.json()["id"] for r in results}) == 1
        assert scalar(ops, "SELECT stock_qty FROM listings WHERE id = :i", i=one) == 5
        assert scalar(ops, "SELECT stock_qty FROM listings WHERE id = :i", i=two) == 3
    _reconciled(ops, ops.a, ops.b)
    _evidence("transfers", {"opposite": n, "competing": {"source": 5, "attempts": m, "moved": 5}})


def test_concurrent_fulfilment_moves_have_one_winner(ops):
    with serving(ops, pool_size=10) as clients:
        setup = clients()
        item = _item(setup, ops, ops.a, 20)

        def order(tag):
            who = f"cc-ff-{tag}-{uuid.uuid4().hex[:6]}"
            basket_put(setup, who, ops.a, item, 2)
            return who, ok(_checkout(setup, who, ops.a, f"ff-{who}"), 201)["id"]

        n = 6
        thread_clients = [clients() for _ in range(n)]
        # 1. the same move, six times at once: one 200; the others are told the order changed / the move is illegal
        _who, first = order("accept")
        results = together(n, lambda i: thread_clients[i].post(
            f"{API}/shops/{ops.a}/shop-orders/{first}/fulfilment", json={"to": "accepted"}, headers=auth(MANAGER)))
        assert sorted(r.status_code for r in results) == [200] + [409] * (n - 1)
        assert {r.json()["detail"]["code"] for r in results if r.status_code == 409} <= {
            "order-changed", "invalid-transition"}
        assert rows(ops, "SELECT event, seq FROM shop_order_events WHERE order_id = :o ORDER BY seq", o=first) == [
            ("placed", 0), ("accepted", 1)]
        # 2. the shop accepts while the customer cancels: ONE outcome, and the stock agrees with it
        before = scalar(ops, "SELECT stock_qty FROM listings WHERE id = :i", i=item)
        who, second = order("race")
        assert scalar(ops, "SELECT stock_qty FROM listings WHERE id = :i", i=item) == before - 2

        def race(i):
            if i % 2:
                return thread_clients[i].post(f"{API}/shops/{ops.a}/shop-orders/{second}/fulfilment",
                                              json={"to": "accepted"}, headers=auth(MANAGER))
            return thread_clients[i].post(f"{API}/me/shop-orders/{second}/cancel", json={"reason": "changed my mind"},
                                          headers=auth(who))
        results = together(n, race)
        assert [r.status_code for r in results].count(200) == 1, [(r.status_code, r.text[:120]) for r in results]
        status = scalar(ops, "SELECT fulfilment_status FROM shop_orders WHERE id = :o", o=second)
        assert status in ("accepted", "cancelled")
        expected = before if status == "cancelled" else before - 2
        assert scalar(ops, "SELECT stock_qty FROM listings WHERE id = :i", i=item) == expected
        returned = scalar(ops, "SELECT count(*) FROM inventory_ledger WHERE reference_id = :o AND reason = "
                               "'order_cancelled'", o=second)
        assert returned == (1 if status == "cancelled" else 0)
        assert scalar(ops, "SELECT count(*) FROM shop_order_events WHERE order_id = :o", o=second) == 2
    _reconciled(ops, ops.a)


def _evidence(name: str, data: dict) -> None:
    import json
    root = os.environ.get("PE_REPORTS")
    if root:
        with open(os.path.join(root, f"commerce-c9-concurrency-{name}.json"), "w") as f:
            json.dump(data, f, indent=1, sort_keys=True)
