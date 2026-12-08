"""M9 / WP-C9 — the fulfilment life cycle of a shop order (F-23). AC-C9-4 (second half): the order moves through
each fulfilment state, and a cancellation records its reason and the responsible person.

    placed → accepted → prepared → ready → collected                 (collection)
                                         → dispatched → delivered    (delivery)
    placed | accepted | prepared | ready → cancelled   (reason mandatory; stock returned by compensating ledger rows)

The machine is the server's: a client names a move and the server validates it — an arbitrary state is refused.
Fulfilment is NOT settlement: no state means "paid", and nothing here writes a receipt or a financial record.
Runs on SQLite and on PostgreSQL (restricted runtime role, production policies and the transition guard).
"""
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.commerce.main import app
from PE.commerce.models.order import Order, OrderEvent
from PE.commerce.models.receipt import Receipt
from PE.commerce.services import inventory, shop_orders

from .governance_support import API, auth
from .operations_support import (  # noqa: I001
    ops_client,
    PG_MODE, basket_put, build_world, checkout, create_item, detail_code, ledger, move, ok, stock_of,
)


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def world(client):
    w = build_world(client, "ff")
    ok(client.patch(f"{API}/shops/{w['a']}/settings", json={"delivery_offered": True}, headers=auth(w["owner"])))
    for key, title, price, stock in (("rice", "Rice", 30000, 10), ("oil", "Oil", 45000, 6), ("salt", "Salt", 5000, 9)):
        w[key] = create_item(client, w["manager"], w["a"], title, price_cents=price, stock_qty=stock)["id"]
    return w


def _order(client, w, method="collection", who=None) -> dict:
    who = who or w["customer"]
    for key, qty in (("rice", 2), ("oil", 1), ("salt", 3)):
        basket_put(client, who, w["a"], w[key], qty)
    return checkout(client, who, w["a"], method=method).json()


def test_ac_c9_4_a_three_line_order_moves_through_each_state_to_collected(client, world):
    w = world
    order = _order(client, w)
    assert order["line_count"] == 3 and order["fulfilment_status"] == "placed"
    seen = ["placed"]
    for state in ("accepted", "prepared", "ready", "collected"):
        got = move(client, w["manager_a"], w["a"], order["id"], state)
        assert got["fulfilment_status"] == state
        seen.append(state)
    final = ok(client.get(f"{API}/shops/{w['a']}/shop-orders/{order['id']}", headers=auth(w["manager_a"])))
    assert [h["to_status"] for h in final["history"]] == seen
    assert [h["from_status"] for h in final["history"]] == [None] + seen[:-1]
    assert [h["seq"] for h in final["history"]] == list(range(5))
    assert final["history"][0]["actor_role"] == "customer"
    assert all(h["actor_user_uuid"] == w["manager_a"] and h["actor_role"] == "manager" for h in final["history"][1:])
    assert final["allowed_transitions"] == [] and final["cancellation"] is None
    assert final["buyer_uuid"] == w["customer"]
    # the customer sees the same history with the shop's people shown as "shop"
    mine = ok(client.get(f"{API}/me/shop-orders/{order['id']}", headers=auth(w["customer"])))
    assert [(h["actor_role"], h["actor_user_uuid"]) for h in mine["history"]] == [
        ("customer", w["customer"])] + [("shop", None)] * 4
    assert mine["buyer_uuid"] is None and w["manager_a"] not in str(mine)


def test_a_delivery_order_is_dispatched_then_delivered(client, world):
    w = world
    order = _order(client, w, method="delivery")
    for state in ("accepted", "prepared", "ready"):
        move(client, w["owner"], w["a"], order["id"], state)
    r = client.post(f"{API}/shops/{w['a']}/shop-orders/{order['id']}/fulfilment", json={"to": "collected"},
                    headers=auth(w["owner"]))
    assert r.status_code == 409 and r.json()["detail"] == {"code": "invalid-transition", "from": "ready",
                                                           "to": "collected", "allowed": ["dispatched"]}
    assert move(client, w["owner"], w["a"], order["id"], "dispatched")["allowed_transitions"] == ["delivered"]
    done = move(client, w["owner"], w["a"], order["id"], "delivered")
    assert done["fulfilment_status"] == "delivered" and done["allowed_transitions"] == []


@pytest.mark.parametrize("to", ["prepared", "ready", "collected", "dispatched", "delivered", "placed"])
def test_invalid_transitions_are_refused(client, world, to):
    """From `placed` only `accepted` (or a cancellation) is a move: skipping, going back and jumping are refused."""
    w = world
    order = _order(client, w)
    r = client.post(f"{API}/shops/{w['a']}/shop-orders/{order['id']}/fulfilment", json={"to": to},
                    headers=auth(w["manager_a"]))
    assert r.status_code == 409 and detail_code(r) == "invalid-transition"
    assert r.json()["detail"]["allowed"] == ["accepted"]
    assert ok(client.get(f"{API}/me/shop-orders/{order['id']}", headers=auth(w["customer"])))[
        "fulfilment_status"] == "placed"


def test_a_client_cannot_set_an_arbitrary_state(client, world, db_session):
    w = world
    order = _order(client, w)
    path = f"{API}/shops/{w['a']}/shop-orders/{order['id']}/fulfilment"
    r = client.post(path, json={"to": "paid"}, headers=auth(w["manager_a"]))
    assert r.status_code == 422 and detail_code(r) == "state-unknown"
    r = client.post(path, json={"to": "cancelled"}, headers=auth(w["manager_a"]))
    assert r.status_code == 409 and detail_code(r) == "use-cancel-route"            # a cancellation needs its reason
    r = client.post(path, json={"to": "accepted", "fulfilment_status": "delivered"}, headers=auth(w["manager_a"]))
    assert r.status_code == 422                                                      # unknown fields are refused
    # the customer has no fulfilment route at all, and a terminal order moves nowhere
    r = client.post(path, json={"to": "accepted"}, headers=auth(w["customer"]))
    assert r.status_code == 404 and detail_code(r) == "not-found"
    for state in ("accepted", "prepared", "ready", "collected"):
        move(client, w["manager_a"], w["a"], order["id"], state)
    for to in ("accepted", "delivered", "ready"):
        r = client.post(path, json={"to": to}, headers=auth(w["manager_a"]))
        assert r.status_code == 409 and detail_code(r) == "invalid-transition" and r.json()["detail"]["allowed"] == []
    # the machine in the service is total: every state has its moves, terminal states none
    for state in ("delivered", "collected", "cancelled"):
        assert shop_orders.transitions_from(state, "collection") == ()
    if PG_MODE:
        # … and the DATABASE refuses an illegal move for whoever writes the row (the transition guard)
        with pytest.raises(DBAPIError, match="fulfilment machine"):
            db_session.execute(text("UPDATE shop_orders SET fulfilment_status = 'placed' WHERE id = :i"),
                               {"i": order["id"]})
        db_session.rollback()
        with pytest.raises(DBAPIError, match="never deleted|permission denied"):
            db_session.execute(text("DELETE FROM shop_orders WHERE id = :i"), {"i": order["id"]})
        db_session.rollback()
        with pytest.raises(DBAPIError, match="is not changed"):
            db_session.execute(text("UPDATE shop_orders SET total_cents = 1, subtotal_cents = 1, discount_cents = 0 "
                                    "WHERE id = :i"), {"i": order["id"]})
        db_session.rollback()


def test_ac_c9_4_a_cancellation_records_reason_and_person_and_returns_the_stock(client, world, db_session):
    w = world
    before = stock_of(client, w["manager"], w["a"])
    order = _order(client, w)
    move(client, w["manager_a"], w["a"], order["id"], "accepted")
    path = f"{API}/shops/{w['a']}/shop-orders/{order['id']}/cancel"
    r = client.post(path, json={}, headers=auth(w["manager_a"]))
    assert r.status_code == 422                                                      # the reason is mandatory
    r = client.post(path, json={"reason": "  "}, headers=auth(w["manager_a"]))
    assert r.status_code == 422
    cancelled = ok(client.post(path, json={"reason": "supplier did not deliver"}, headers=auth(w["manager_a"])))
    assert cancelled["fulfilment_status"] == "cancelled" and cancelled["allowed_transitions"] == []
    assert cancelled["cancellation"]["reason"] == "supplier did not deliver"
    assert cancelled["cancellation"]["by_user_uuid"] == w["manager_a"]
    assert cancelled["cancellation"]["by_role"] == "manager" and cancelled["cancellation"]["at"]
    last = cancelled["history"][-1]
    assert (last["event"], last["from_status"], last["to_status"], last["actor_user_uuid"], last["note"]) == (
        "cancelled", "accepted", "cancelled", w["manager_a"], "supplier did not deliver")
    # the stock of every line is back, by COMPENSATING ledger rows — the sale rows are still there
    assert stock_of(client, w["manager"], w["a"]) == before
    rows = [e for e in ledger(client, w["manager"], w["a"]) if e["reference_id"] == order["id"]]
    assert sorted((e["reason"], e["delta"]) for e in rows) == sorted(
        [("sale", -2), ("sale", -1), ("sale", -3), ("order_cancelled", 2), ("order_cancelled", 1),
         ("order_cancelled", 3)])
    assert all(e["actor_user_uuid"] == w["manager_a"] and e["actor_kind"] == "manager"
               for e in rows if e["reason"] == "order_cancelled")
    assert inventory.reconcile(db_session, w["a"]) == []
    db_session.rollback()
    # cancelled is terminal: no second cancellation, no move
    r = client.post(path, json={"reason": "again"}, headers=auth(w["manager_a"]))
    assert r.status_code == 409 and detail_code(r) == "invalid-transition"
    # the customer is told the shop cancelled — not who
    mine = ok(client.get(f"{API}/me/shop-orders/{order['id']}", headers=auth(w["customer"])))
    assert mine["cancellation"] == {"reason": "supplier did not deliver", "by_role": "shop", "by_user_uuid": None,
                                    "at": mine["cancellation"]["at"]}


def test_the_customer_cancels_only_while_the_order_is_placed(client, world):
    w = world
    before = stock_of(client, w["manager"], w["a"])
    order = _order(client, w)
    r = client.post(f"{API}/me/shop-orders/{order['id']}/cancel", json={"reason": "changed my mind"},
                    headers=auth(w["customer2"]))
    assert r.status_code == 404 and detail_code(r) == "order-not-found"              # not its order
    got = ok(client.post(f"{API}/me/shop-orders/{order['id']}/cancel", json={"reason": "changed my mind"},
                         headers=auth(w["customer"])))
    assert got["cancellation"] == {"reason": "changed my mind", "by_role": "customer",
                                   "by_user_uuid": w["customer"], "at": got["cancellation"]["at"]}
    assert stock_of(client, w["manager"], w["a"]) == before
    second = _order(client, w)
    move(client, w["manager_a"], w["a"], second["id"], "accepted")
    r = client.post(f"{API}/me/shop-orders/{second['id']}/cancel", json={"reason": "too late"},
                    headers=auth(w["customer"]))
    assert r.status_code == 409 and detail_code(r) == "invalid-transition"
    # once dispatched, nobody cancels
    third = _order(client, w, method="delivery", who=w["customer2"])
    for state in ("accepted", "prepared", "ready", "dispatched"):
        move(client, w["manager_a"], w["a"], third["id"], state)
    r = client.post(f"{API}/shops/{w['a']}/shop-orders/{third['id']}/cancel", json={"reason": "on its way"},
                    headers=auth(w["owner"]))
    assert r.status_code == 409 and detail_code(r) == "invalid-transition"


def test_fulfilment_is_not_settlement_a_delivered_order_is_not_paid(client, world, db_session):
    """Delivered ≠ paid: no legacy order, no order event, no receipt and no commission exists for a shop order, and
    the order says so (financial_state "none"). The settlement tables are untouched by the whole life cycle."""
    w = world
    order = _order(client, w, method="delivery")
    for state in ("accepted", "prepared", "ready", "dispatched", "delivered"):
        got = move(client, w["manager_a"], w["a"], order["id"], state)
        assert got["financial_state"] == "none"
    assert db_session.query(Order).count() == 0
    assert db_session.query(OrderEvent).count() == 0
    assert db_session.query(Receipt).count() == 0
    db_session.rollback()
    assert not {"commission_cents", "locked_price_cents", "rail_ref", "receipt_id", "paid", "paid_at",
                "payment_status"} & set(got)
    # the legacy routes do not know a shop order
    assert client.get(f"{API}/orders/{order['id']}", headers=auth(w["customer"])).status_code == 404
    assert ok(client.get(f"{API}/me/orders", headers=auth(w["customer"])))["items"] == []
    assert ok(client.get(f"{API}/me/receipts", headers=auth(w["customer"])))["items"] == []


def test_order_notes_are_shared_operational_notes(client, world):
    """F-25: a note on an order by the shop or by the customer — a history row, no state change, not a chat."""
    w = world
    order = _order(client, w)
    ok(client.post(f"{API}/me/shop-orders/{order['id']}/notes", json={"note": "please pack separately"},
                   headers=auth(w["customer"])))
    got = ok(client.post(f"{API}/shops/{w['a']}/shop-orders/{order['id']}/notes", json={"note": "will do"},
                         headers=auth(w["manager_a"])))
    assert got["fulfilment_status"] == "placed"
    notes = [(h["event"], h["actor_role"], h["note"], h["to_status"]) for h in got["history"] if h["event"] == "note"]
    assert notes == [("note", "customer", "please pack separately", None), ("note", "manager", "will do", None)]
    assert client.post(f"{API}/me/shop-orders/{order['id']}/notes", json={"note": ""},
                       headers=auth(w["customer"])).status_code == 422
    r = client.post(f"{API}/me/shop-orders/{order['id']}/notes", json={"note": "hi"}, headers=auth(w["customer2"]))
    assert r.status_code == 404
    ok(client.post(f"{API}/me/shop-orders/{order['id']}/cancel", json={"reason": "not needed"},
                   headers=auth(w["customer"])))
    r = client.post(f"{API}/shops/{w['a']}/shop-orders/{order['id']}/notes", json={"note": "late"},
                    headers=auth(w["manager_a"]))
    assert r.status_code == 409 and detail_code(r) == "order-closed"


def test_the_shop_reads_its_own_orders_only(client, world):
    w = world
    order = _order(client, w)
    listed = ok(client.get(f"{API}/shops/{w['a']}/shop-orders", headers=auth(w["manager_a"])))["items"]
    assert [o["id"] for o in listed] == [order["id"]] and listed[0]["buyer_uuid"] == w["customer"]
    assert ok(client.get(f"{API}/shops/{w['a']}/shop-orders", params={"status": "accepted"},
                         headers=auth(w["manager_a"])))["items"] == []
    # branch B's Manager: nobody in branch A; and the order is not reachable through branch B's path
    r = client.get(f"{API}/shops/{w['a']}/shop-orders/{order['id']}", headers=auth(w["manager_b"]))
    assert r.status_code == 404 and detail_code(r) == "not-found"
    r = client.get(f"{API}/shops/{w['b']}/shop-orders/{order['id']}", headers=auth(w["manager_b"]))
    assert r.status_code == 404 and detail_code(r) == "order-not-found"
    assert ok(client.get(f"{API}/shops/{w['b']}/shop-orders", headers=auth(w["manager_b"])))["items"] == []
    r = client.post(f"{API}/shops/{w['b']}/shop-orders/{order['id']}/fulfilment", json={"to": "accepted"},
                    headers=auth(w["manager_b"]))
    assert r.status_code == 404 and detail_code(r) == "order-not-found"
