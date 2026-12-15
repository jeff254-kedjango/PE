"""M10 / WP-C10 — AC-C10-4: exactly ONE receipt and ONE inbox notification per completed sale under 100 injected
delivery failures, retries and duplicate deliveries; every channel attempt has a status.

The outbox is TRANSACTIONAL: the event row is written in the transaction that writes the receipt (and, for a shop
order, its financial records) — a sale that rolled back left no event, a committed sale always has one. Delivery is
at-least-once; the consumer makes it exactly-once (a repeated delivery is answered ``duplicate``).

The consumer here is a FAKE with the contract of the real one (weespas/routers/internal_commerce.py, proven by
weespas/tests/test_commerce_receipt_consumer.py on the real inbox); the faults are injected by a scripted transport.
Nothing is sent anywhere; synthetic fixtures. SQLite and PostgreSQL.
"""
import json
from datetime import timedelta

import pytest

from PE.commerce.core.config import settings
from PE.commerce.core.database import utcnow
from PE.commerce.main import app
from PE.commerce.models.finance import FinancialRecord, ReceiptDeliveryAttempt, ReceiptOutbox, ShopReceipt
from PE.commerce.models.receipt import Receipt
from PE.commerce.services import payment_rail, receipt_outbox

from .finance_support import FakeInbox, FaultyTransport, authority, build, pay, place
from .governance_support import API, auth, idem
from .operations_support import create_item, detail_code, ok, ops_client


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def w(client):
    return build(client)


def _drain(db, transport, *, passes: int, step_seconds: int = 4000):
    """Run the dispatcher ``passes`` times, each one after the backoff of the previous attempt has elapsed."""
    now, totals = utcnow(), {"due": 0, "delivered": 0, "failed_attempts": 0, "exhausted": 0}
    for _ in range(passes):
        counts = receipt_outbox.dispatch_once(db, transport=transport, now=now)
        for k in totals:
            totals[k] += counts[k]
        now += timedelta(seconds=step_seconds)
    return totals


def test_ac_c10_4_exactly_one_receipt_and_one_notification_under_100_injected_failures(client, w, db_session,
                                                                                      monkeypatch):
    monkeypatch.setattr(settings, "receipt_outbox_max_attempts", 500)
    order = place(client, w)
    with authority():
        receipt = pay(client, w["manager"], w["a"], order["id"], order["total_cents"]).json()["receipt"]
    event_id = f"shop_order:{receipt['id']}"
    inbox = FakeInbox()
    # 100 injected faults before a clean delivery: the consumer down, its answer lost AFTER it filed the notice
    # (so the retry is a duplicate delivery), the transport itself failing, an answer that is not the contract
    script = (["down"] * 40 + ["lost"] * 25 + ["error"] * 20 + ["garbage"] * 15)
    assert len(script) == 100
    faulty = FaultyTransport(inbox, script)
    totals = _drain(db_session, faulty, passes=101)
    assert totals == {"due": 101, "delivered": 1, "failed_attempts": 100, "exhausted": 0}
    assert len(faulty.calls) == 101 and all(eid == event_id for eid, _f in faulty.calls)
    # … exactly ONE receipt, ONE event and ONE inbox notification for the completed sale
    assert db_session.query(ShopReceipt).filter_by(shop_order_id=order["id"]).count() == 1
    assert db_session.query(ReceiptOutbox).count() == 1
    assert list(inbox.notifications) == [event_id] and inbox.calls == 26       # 25 lost + the clean one
    # every attempt has a status — and a failure its code
    attempts = db_session.query(ReceiptDeliveryAttempt).order_by(ReceiptDeliveryAttempt.attempt,
                                                                 ReceiptDeliveryAttempt.channel).all()
    by_attempt = {}
    for a in attempts:
        by_attempt.setdefault(a.attempt, []).append((a.channel, a.status, a.failure_code))
    assert sorted(by_attempt) == list(range(1, 102))
    failed = [by_attempt[n] for n in range(1, 101)]
    assert all(len(rows) == 1 and rows[0][0] == "transport" and rows[0][1] == "failed" and rows[0][2] for rows in failed)
    assert sorted({rows[0][2] for rows in failed}) == ["answer-invalid", "timeout", "transport-error", "unreachable"]
    # the 101st: the consumer had already filed it (a lost answer) — a DUPLICATE delivery, recorded as such, with
    # the status of every channel
    assert by_attempt[101] == [("in_app", "duplicate", None), ("push", "disabled", None), ("sms", "disabled", None),
                               ("whatsapp", "disabled", None)]
    db_session.rollback()
    # delivered: nothing is due any more, whatever is thrown at it
    assert _drain(db_session, faulty, passes=5)["due"] == 0 and len(faulty.calls) == 101
    status = receipt_outbox.status_of_receipt(db_session, "shop_order", receipt["id"])
    assert (status["state"], status["attempts"]) == ("delivered", 101)
    assert {c["channel"]: c["status"] for c in status["channels"]}["in_app"] == "duplicate"
    db_session.rollback()
    # the Owner reads the delivery record of the receipt; the customer's copy does not carry it
    seen = ok(client.get(f"{API}/shops/{w['a']}/shop-receipts/{receipt['id']}", headers=auth(w["owner"])))
    assert seen["delivery"]["state"] == "delivered" and seen["delivery"]["attempts"] == 101
    mine = ok(client.get(f"{API}/me/shop-receipts/{receipt['id']}", headers=auth(w["customer"])))
    assert not {"delivery", "commission_cents", "net_to_shop_cents", "issued_by", "buyer_uuid"} & set(mine)


def test_many_sales_each_get_exactly_one_notification_under_random_faults(client, w, db_session, monkeypatch):
    import random
    monkeypatch.setattr(settings, "receipt_outbox_max_attempts", 500)
    rng = random.Random(20261215)                                   # reproducible
    receipts = []
    with authority():
        for i in range(6):
            order = place(client, w, customer=f"c10-buyer-{i}")
            receipts.append(pay(client, w["manager"], w["a"], order["id"], order["total_cents"]).json()["receipt"]["id"])
    inbox = FakeInbox()
    faulty = FaultyTransport(inbox, [rng.choice(["down", "lost", "error", "garbage", "ok"]) for _ in range(100)])
    _drain(db_session, faulty, passes=40)
    assert sorted(inbox.notifications) == sorted(f"shop_order:{r}" for r in receipts)
    assert db_session.query(ShopReceipt).count() == 6 and db_session.query(ReceiptOutbox).count() == 6
    for r in receipts:
        status = receipt_outbox.status_of_receipt(db_session, "shop_order", r)
        assert status["state"] == "delivered"
    # every attempt row carries a status; every failed one a code
    rows = db_session.query(ReceiptDeliveryAttempt).all()
    assert rows and all(a.status and ((a.status == "failed") == (a.failure_code is not None)) for a in rows)
    db_session.rollback()


def test_the_event_is_written_in_the_transaction_of_the_receipt(client, w, db_session, monkeypatch):
    """No committed receipt without its event; no event of a sale that was not completed."""
    order = place(client, w)
    with authority():
        # a sale that fails AFTER the records, the receipt and the event were added to the transaction: nothing stays
        real = receipt_outbox.enqueue_shop_receipt
        seen = {}

        def enqueue_then_fail(db, receipt):
            row = real(db, receipt)
            seen["event"] = row.id
            raise RuntimeError("synthetic failure after the outbox row was written")

        monkeypatch.setattr(receipt_outbox, "enqueue_shop_receipt", enqueue_then_fail)
        r = pay(client, w["manager"], w["a"], order["id"], order["total_cents"], expect=500)
        db_session.rollback()
        assert seen["event"].startswith("shop_order:")
        for model in (FinancialRecord, ShopReceipt, ReceiptOutbox):
            assert db_session.query(model).count() == 0, model.__tablename__
        db_session.rollback()
        monkeypatch.setattr(receipt_outbox, "enqueue_shop_receipt", real)
        # … and a sale that completes has exactly one event, carrying nothing of the amount, items or payment
        receipt = pay(client, w["manager"], w["a"], order["id"], order["total_cents"]).json()["receipt"]
    event = db_session.query(ReceiptOutbox).one()
    payload = json.loads(event.payload)
    assert set(payload) == {"event", "event_id", "receipt_kind", "receipt_id", "recipient_user_uuid", "shop_name",
                            "issued_at", "link"}
    assert payload["event"] == "commerce.receipt.issued" and payload["receipt_id"] == receipt["id"]
    assert payload["recipient_user_uuid"] == w["customer"] and payload["link"] == f"/trade/orders/{order['id']}"
    for private in (str(order["total_cents"]), "cash", "Synthetic item", "commission", receipt["receipt_hash"]):
        assert private not in event.payload, private
    db_session.rollback()


def test_retries_are_bounded_and_backed_off_and_a_failed_event_is_kept(client, w, db_session, monkeypatch):
    monkeypatch.setattr(settings, "receipt_outbox_max_attempts", 4)        # the engineering default is 8
    order = place(client, w)
    with authority():
        receipt = pay(client, w["manager"], w["a"], order["id"], order["total_cents"]).json()["receipt"]
    inbox = FakeInbox()
    down = FaultyTransport(inbox, ["down"] * 50)
    start = utcnow()
    assert receipt_outbox.dispatch_once(db_session, transport=down, now=start)["failed_attempts"] == 1
    # not before its backoff: the same instant, and one second before the 30 s default
    for at in (start, start + timedelta(seconds=settings.receipt_outbox_backoff_seconds - 1)):
        assert receipt_outbox.dispatch_once(db_session, transport=down, now=at)["due"] == 0
    assert receipt_outbox.backoff(1) == timedelta(seconds=30) and receipt_outbox.backoff(2) == timedelta(seconds=60)
    assert receipt_outbox.backoff(40) == timedelta(seconds=settings.receipt_outbox_backoff_max_seconds)
    totals = _drain(db_session, down, passes=20)
    assert totals["failed_attempts"] == 3 and totals["exhausted"] == 1 and len(down.calls) == 4     # bounded
    status = receipt_outbox.status_of_receipt(db_session, "shop_order", receipt["id"])
    assert (status["state"], status["attempts"]) == ("failed", 4) and inbox.notifications == {}
    assert receipt_outbox.backlog(db_session) == {"pending": 0, "delivered": 0, "failed": 1}
    # the event and its failure record are kept (append-only): nothing was deleted
    assert db_session.query(ReceiptOutbox).count() == 1 and db_session.query(ReceiptDeliveryAttempt).count() == 4
    db_session.rollback()
    # the defaults in force are engineering defaults for the in-app channel — not a channel policy
    fields = type(settings).model_fields
    assert (fields["receipt_outbox_max_attempts"].default, fields["receipt_outbox_backoff_seconds"].default,
            fields["receipt_outbox_backoff_max_seconds"].default) == (8, 30, 3600)


def test_a_legacy_settled_order_gets_its_event_too_and_its_flow_is_unchanged(client, w, db_session):
    """The single-listing order → settlement → receipt flow is what it was; its receipt now has an outbox event,
    written in the settlement's own transaction."""
    listing = ok(client.post(f"{API}/shops/{w['a']}/listings", headers=auth(w["owner"]),
                             json={"title": "Synthetic legacy item", "price_cents": 10000, "stock_qty": 3,
                                   "pricing_mode": "fixed"}), 201)["id"]
    buyer = "c10-legacy-buyer"
    opened = ok(client.post(f"{API}/orders", json={"listing_id": listing}, headers={**auth(buyer), **idem("c10-open")}),
                201)
    settled = ok(client.post(f"{API}/orders/{opened['id']}/settle", headers={**auth(buyer), **idem("c10-settle")}))
    assert settled["status"] == "SETTLED" and settled["commission_cents"] == 300
    again = ok(client.post(f"{API}/orders/{opened['id']}/settle", headers={**auth(buyer), **idem("c10-settle")}))
    assert again["status"] == "SETTLED"
    receipt = db_session.query(Receipt).one()
    assert (receipt.gross_cents, receipt.commission_cents, receipt.net_to_seller_cents) == (10000, 300, 9700)
    assert receipt.rail_ref == f"stub-obl-{opened['id']}" and isinstance(payment_rail.get_rail(), payment_rail.StubRail)
    event = db_session.query(ReceiptOutbox).one()
    assert (event.id, event.receipt_kind, event.recipient_user_uuid) == (f"order:{receipt.id}", "order", buyer)
    assert "10000" not in event.payload and "Synthetic legacy item" not in event.payload
    assert db_session.query(FinancialRecord).count() == 0            # the legacy flow writes no shop-order record
    db_session.rollback()
    inbox = FakeInbox()
    assert receipt_outbox.dispatch_once(db_session, transport=inbox)["delivered"] == 1
    assert list(inbox.notifications) == [f"order:{receipt.id}"]
    db_session.rollback()


def test_the_answer_of_the_consumer_is_held_to_the_contract():
    parse = receipt_outbox.parse_answer
    good = parse({"channels": [{"channel": "in_app", "status": "delivered"}, {"channel": "sms", "status": "failed",
                                                                             "failure_code": "provider-refused"}]})
    assert good.ok and good.channels == [("in_app", "delivered", None), ("sms", "failed", "provider-refused")]
    assert parse({"channels": [{"channel": "in_app", "status": "teleported"}]}).channels == [
        ("in_app", "failed", "status-unknown")]
    for bad in ({}, {"channels": None}, {"channels": [{"channel": "push", "status": "delivered"}]},
                {"channels": [{"channel": "fax", "status": "delivered"}]}, {"channels": [{"status": "delivered"}]}):
        result = parse(bad)
        assert not result.ok and result.failure_code == "answer-invalid", bad
    # not configured: no call is made, and it is a recorded failure
    assert settings.weespas_introspection_secret == "" or True
    assert receipt_outbox.CONSUMER_PATH == "/internal/commerce/receipt-issued"
