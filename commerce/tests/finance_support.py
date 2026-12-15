"""Shared helpers of the M10 / WP-C10 suites.

Everything here is SYNTHETIC and for software tests only: the businesses, shops, people, orders and amounts are
fixtures in a disposable database; no real account, membership, money or message exists or is touched, no payment
rail and no notification provider is contacted (fakes below).

``TEST_AUTHORITY`` is a TEST-ONLY financial authority — NOT policy. Since 2026-12-15 a financial authority is an Owner
decision recorded in the DATABASE (models/owner_decisions.py) and, on PostgreSQL, verified there under the Project
Owner's signature: ``authority()`` records it as a decision of the SYNTHETIC Project Owner of the test database
(tests/owner_decision_support.py — a key registered in that disposable database only) and, on leaving the block,
records a withdrawal (an empty authority: default deny again). In production no Owner key is registered: nothing can
be recorded and nobody holds a financial write.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from PE.commerce.core import financial_authority as fa
from PE.commerce.core.database import utcnow
from PE.commerce.models.finance import (
    ATTEMPT_DELIVERED, ATTEMPT_DISABLED, ATTEMPT_DUPLICATE, CHANNEL_IN_APP, CHANNEL_PUSH, CHANNEL_SMS,
    CHANNEL_WHATSAPP,
)
from PE.commerce.services import receipt_outbox

from .governance_support import API, auth, member
from .operations_support import basket_put, build_world, checkout, create_item, key, ok

TEST_AUTHORITY = {
    "note": "TEST-ONLY synthetic financial authority (tests/finance_support.py) — not policy",
    "manager": {k: "allowed" for k in sorted(fa.MANAGER_KEYS)},
    "delegable": sorted(fa.PAYMENT_ACTIONS),
}
CASH, RAIL = "payments.cash.record", "payments.payment.take"
REFUND, REVERSAL = "payments.refund.issue", "payments.reversal.issue"


WITHDRAWN = {"note": "TEST-ONLY withdrawal — default deny", "manager": {}, "delegable": []}


def decide(document: dict) -> int:
    """Record ``document`` as a decision of the SYNTHETIC Project Owner of the active test database."""
    from . import owner_decision_support as ODS
    assert ODS.RECORDER is not None, "no test database is active (db_session / serving) to record the decision in"
    return ODS.RECORDER("financial_authority", ODS.text_of(document))


@contextmanager
def authority(*args):
    """Put a TEST-ONLY financial authority in force for the block (``authority()`` | ``authority(document)``; a
    leading db session argument is accepted and ignored); default deny is recorded again afterwards."""
    args = [a for a in args if isinstance(a, dict) or a is None]
    document = args[0] if args and args[0] is not None else TEST_AUTHORITY
    fa.validate(document)
    decide(document)
    try:
        yield
    finally:
        decide(WITHDRAWN)


class Clock:
    """A controllable clock for the financial engine (core/financial_authority.py CLOCK). FROZEN at its creation and
    moved only by ``advance`` — so "one second after the expiry" is exactly that, however long a request takes."""

    def __init__(self):
        self.base, self.offset = utcnow(), timedelta(0)

    def __call__(self) -> datetime:
        return self.base + self.offset

    def advance(self, **kw) -> None:
        self.offset += timedelta(**kw)


@contextmanager
def clock():
    c, previous = Clock(), fa.CLOCK
    fa.CLOCK = c
    try:
        yield c
    finally:
        fa.CLOCK = previous


def build(client, tag: str = "c10") -> dict:
    """operations_support.build_world (one business, branches a and b, Owner, Managers, a Staff member) plus a
    cashier of branch A, a published item with stock in each branch."""
    w = build_world(client, tag)
    w["cashier"] = f"{tag}-cashier"
    member(client, w["owner"], w["business_id"], w["cashier"], "staff", duty_profile="cashier", shop_id=w["a"])
    w["item"] = create_item(client, w["owner"], w["a"], f"Synthetic item {tag}", price_cents=2500, stock_qty=500)["id"]
    w["item_b"] = create_item(client, w["owner"], w["b"], f"Synthetic item B {tag}", price_cents=1000,
                              stock_qty=500)["id"]
    return w


def place(client, w: dict, *, customer: str | None = None, shop: str = "a", quantity: int = 2) -> dict:
    """A customer's shop order (M9): returns its ShopOrderOut."""
    who = customer or w["customer"]
    basket_put(client, who, w[shop], w["item" if shop == "a" else "item_b"], quantity)
    return checkout(client, who, w[shop]).json()


def pay(client, who: str, shop_id: str, order_id: str, amount_cents: int, *, method: str = "cash",
        headers: dict | None = None, expect: int | None = 201):
    r = client.post(f"{API}/shops/{shop_id}/shop-orders/{order_id}/payments/{method}",
                    json={"amount_cents": amount_cents}, headers={**auth(who), **(key() if headers is None else headers)})
    if expect is not None:
        assert r.status_code == expect, f"{r.status_code}: {r.text}"
    return r


def correct(client, who: str, shop_id: str, order_id: str, kind: str, body: dict, *, headers: dict | None = None,
            expect: int | None = 201):
    r = client.post(f"{API}/shops/{shop_id}/shop-orders/{order_id}/{kind}", json=body,
                    headers={**auth(who), **(key() if headers is None else headers)})
    if expect is not None:
        assert r.status_code == expect, f"{r.status_code}: {r.text}"
    return r


def delegate(client, manager: str, shop_id: str, staff: str, actions: list[str], *, seconds: int = 3600,
             expect: int | None = 201, reason: str = "synthetic till duty", **extra):
    body = {"staff_user_uuid": staff, "actions": actions, "reason": reason,
            "expires_at": (fa.now() + timedelta(seconds=seconds)).isoformat(), **extra}
    r = client.post(f"{API}/shops/{shop_id}/financial-delegations", json=body, headers=auth(manager))
    if expect is not None:
        assert r.status_code == expect, f"{r.status_code}: {r.text}"
    return r


def revoke(client, who: str, shop_id: str, delegation_id: str, *, expect: int | None = 200,
           reason: str = "synthetic end of duty"):
    r = client.post(f"{API}/shops/{shop_id}/financial-delegations/{delegation_id}/revoke", json={"reason": reason},
                    headers=auth(who))
    if expect is not None:
        assert r.status_code == expect, f"{r.status_code}: {r.text}"
    return r


def financial(client, who: str, shop_id: str, order_id: str) -> dict:
    return ok(client.get(f"{API}/shops/{shop_id}/shop-orders/{order_id}/financial", headers=auth(who)))


# ----------------------------- a fake consumer and a faulty transport -----------------------------

class FakeInbox:
    """Stands in for the Weespas consumer: files ONE notification per event id (a repeated delivery is a duplicate),
    reports the external channels disabled — the contract of POST /internal/commerce/receipt-issued."""

    def __init__(self):
        self.notifications: dict[str, dict] = {}
        self.calls = 0

    def deliver(self, event: dict) -> receipt_outbox.DeliveryResult:
        self.calls += 1
        duplicate = event["event_id"] in self.notifications
        if not duplicate:
            self.notifications[event["event_id"]] = dict(event)
        return receipt_outbox.DeliveryResult(True, channels=[
            (CHANNEL_IN_APP, ATTEMPT_DUPLICATE if duplicate else ATTEMPT_DELIVERED, None),
            (CHANNEL_PUSH, ATTEMPT_DISABLED, None), (CHANNEL_SMS, ATTEMPT_DISABLED, None),
            (CHANNEL_WHATSAPP, ATTEMPT_DISABLED, None)])


class FaultyTransport:
    """Injects delivery faults in front of a consumer, by a script of fault names consumed one per call:
      'down'      the consumer is never reached (connection refused / timeout before delivery)
      'lost'      the consumer DID file the notification, and its answer was lost (timeout after delivery)
      'error'     the transport itself raises
      'garbage'   the consumer answers something that is not the contract
      'ok'        a clean delivery
    When the script is exhausted every call is 'ok'."""

    def __init__(self, consumer, script: list[str]):
        self.consumer, self.script, self.calls = consumer, list(script), []

    def deliver(self, event: dict) -> receipt_outbox.DeliveryResult:
        fault = self.script.pop(0) if self.script else "ok"
        self.calls.append((event["event_id"], fault))
        if fault == "down":
            return receipt_outbox.DeliveryResult(False, failure_code="unreachable")
        if fault == "error":
            raise RuntimeError("synthetic transport fault")
        if fault == "garbage":
            return receipt_outbox.parse_answer({"channels": [{"channel": "carrier-pigeon", "status": "delivered"}]})
        result = self.consumer.deliver(event)
        if fault == "lost":
            return receipt_outbox.DeliveryResult(False, failure_code="timeout")
        return result


@contextmanager
def transport(t):
    previous = receipt_outbox.set_transport(t)
    try:
        yield t
    finally:
        receipt_outbox.set_transport(previous)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
