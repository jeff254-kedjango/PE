"""M10 / WP-C10 — financial records of a shop order: who may write one, what a payment does, and that the payment
state machine is not the fulfilment one.

  * PRODUCTION POLICY (in force): no financial authority is approved, so NOBODY holds a financial write — the Owner
    (read-only on finances, always), a Manager (denied until the Owner approves which financial writes a Manager
    holds), Staff (never by role). Every financial write is refused 403, recorded, and writes nothing.
  * THE ENGINE, under a TEST-ONLY financial authority (tests/finance_support.py — not policy): a Manager records a
    payment; the SAME transaction writes the settlement record, the receipt and the outbox event; the write is
    idempotent; the Owner still writes nothing, and reads everything; a Manager reads nothing (financial_read is the
    Owner's).
  * Fulfilment and payment are distinct: paying moves no fulfilment state, and fulfilment moves write no record.

Synthetic fixtures; cash and a FAKE rail only. Runs on SQLite and on PostgreSQL (restricted runtime role, production
row-level security).
"""
import pytest

from PE.commerce.core import financial_authority as fa
from PE.commerce.core import permissions as perms
from PE.commerce.core.config import settings
from PE.commerce.models.finance import FinancialRecord, ReceiptOutbox, ShopReceipt
from PE.commerce.models.governance import PermissionDecision
from PE.commerce.services import financial_records, payment_rail

from .finance_support import authority, build, correct, financial, pay, place
from .governance_support import API, auth
from .operations_support import detail_code, key, move, ok, ops_client


@pytest.fixture
def client(db_session):
    from PE.commerce.main import app
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def w(client):
    return build(client)


def _count(db, model, **by):
    n = db.query(model).filter_by(**by).count()
    db.rollback()
    return n


# ----------------------------- production: default deny -----------------------------

def test_production_policy_nobody_holds_a_financial_write(client, w, db_session):
    in_force = fa.current(db_session)
    assert in_force is None and fa.policy_label(in_force) == fa.POLICY_DEFAULT_DENY
    assert settings.commerce_financial_authority_file == "" and not settings.financial_delegation_limits_enabled
    for key_ in sorted(perms.FINANCIAL_BOUND - {fa.REVOKE, fa.READ}):
        assert {fa.evaluate(key_, role, in_force) for role in perms.ROLES} == {"denied"}, key_
        assert {perms.evaluate(key_, role, "cashier") for role in perms.ROLES} == {"denied"}, key_
    order = place(client, w)
    for who in (w["owner"], w["manager"], w["manager_a"], w["cashier"]):
        r = pay(client, who, w["a"], order["id"], order["total_cents"], expect=403)
        assert r.json()["detail"]["permission"] == "payments.cash.record", r.text
        r = correct(client, who, w["a"], order["id"], "refunds", {"amount_cents": 1, "reason": "synthetic"},
                    expect=403)
    assert detail_code(pay(client, w["cashier"], w["a"], order["id"], order["total_cents"], expect=403)) == \
        "delegation-required"
    assert detail_code(pay(client, w["owner"], w["a"], order["id"], order["total_cents"], expect=403)) == \
        "permission-denied"
    # somebody of another branch, or of no branch: the uniform 404
    for who in (w["manager_b"], w["outsider"], w["customer"]):
        assert detail_code(pay(client, who, w["a"], order["id"], order["total_cents"], expect=404)) == "not-found"
    assert _count(db_session, FinancialRecord) == 0 and _count(db_session, ShopReceipt) == 0
    refused = db_session.query(PermissionDecision).filter_by(permission="payments.cash.record", effect="refused").all()
    assert {r.actor_user_uuid for r in refused} >= {w["owner"], w["manager"], w["cashier"]}
    db_session.rollback()


def test_a_proposal_or_an_unapproved_or_overreaching_financial_authority_is_refused(client, db_session):
    good = {"approval_reference": "x", "manager": {"payments.cash.record": "allowed"},
            "delegable": ["payments.cash.record"]}
    assert fa.validate(good).delegable == frozenset({"payments.cash.record"})
    for bad, word in (
            ({**good, "status": "PROPOSAL — not policy"}, "PROPOSAL"),
            ({**good, "owner": {"payments.cash.record": "allowed"}}, "unknown entries"),
            ({**good, "staff": {"payments.cash.record": "allowed"}}, "unknown entries"),
            ({**good, "manager": {"records.receipt.read": "allowed"}}, "not a financial write"),
            ({**good, "manager": {"payments.settlement.manage": "allowed"}}, "not a financial write"),
            ({**good, "manager": {"staff.delegation.grant": "approval_required"}}, "unknown outcome"),
            ({**good, "delegable": ["staff.delegation.grant"]}, "cannot be lent"),
            ({**good, "delegable": ["payments.refund.issue"]}, "holds outright"),
            ({**good, "manager": {"payments.cash.record": "approval_required"}}, "holds outright")):
        with pytest.raises(fa.FinancialAuthorityError, match=word):
            fa.validate(bad)
    # a valid SHAPE is not an approval: nothing is in force until a decision is recorded in the database
    assert fa.current(db_session) is None
    # whatever a document says, the Owner and Staff hold no financial write by role
    with authority():
        in_force = fa.current(db_session)
        assert in_force is not None
        for key_ in sorted(fa.MANAGER_KEYS):
            assert fa.evaluate(key_, perms.OWNER, in_force) == "denied"
            assert fa.evaluate(key_, perms.STAFF, in_force) == "denied"
            assert fa.evaluate(key_, perms.MANAGER, in_force) == "allowed"
            assert perms.evaluate(key_, perms.MANAGER) == "denied"          # the general engine never opens one
    assert fa.current(db_session) is None                                # the withdrawal: default deny again


# ----------------------------- the engine: a payment completes the sale -----------------------------

def test_a_cash_payment_completes_the_sale_in_one_transaction(client, w, db_session):
    order = place(client, w, quantity=3)
    total = order["total_cents"]
    assert total == 7500 and order["financial_state"] == "none"
    with authority():
        out = pay(client, w["manager_a"], w["a"], order["id"], total).json()
        rec, settlement, receipt = out["record"], out["settlement"], out["receipt"]
        assert (rec["record_type"], rec["method"], rec["amount_cents"], rec["effect_cents"]) == ("payment", "cash",
                                                                                                 total, total)
        assert (rec["state_before"], rec["state_after"], rec["seq"], rec["prev_hash"]) == ("none", "paid", 0, None)
        assert (rec["actor_user_uuid"], rec["actor_role"], rec["delegation_id"]) == (w["manager_a"], "manager", None)
        assert rec["permission"] == "payments.cash.record" and rec["classification"] == "confidential"
        assert rec["shop_id"] == w["a"] and rec["business_id"] == w["business_id"] and rec["correlation_id"]
        # the settlement: nothing held, nothing moved — and NO commission: the Owner has approved none for a
        # shop-order sale, so it is NOT ASSESSED (the legacy 3 % is not inherited; see the regression test below)
        assert (settlement["record_type"], settlement["seq"], settlement["prev_hash"]) == ("settlement", 1,
                                                                                           rec["row_hash"])
        assert (settlement["commission_cents"], settlement["net_to_shop_cents"]) == (0, total)
        assert settlement["commission_status"] == "not_assessed" and rec["commission_status"] is None
        assert settlement["effect_cents"] == 0 and settlement["original_record_id"] == rec["id"]
        assert settlement["correlation_id"] == rec["correlation_id"] and settlement["state_after"] == "settled"
        # the receipt of that settled sale, bound to the chain
        assert receipt["shop_order_id"] == order["id"] and receipt["total_paid_cents"] == total
        assert receipt["chain_tip_hash"] == settlement["row_hash"] and receipt["tax_notice"] == "NOT A TAX INVOICE"
        assert out["financial"]["financial_state"] == "settled" and out["financial"]["chain_verified"] is True
        assert out["financial"]["totals"]["net_cents"] == total and out["replayed"] is False
    # … all of it in the database, with ONE outbox event for the receipt
    assert _count(db_session, FinancialRecord, shop_order_id=order["id"]) == 2
    assert _count(db_session, ShopReceipt, shop_order_id=order["id"]) == 1
    events = db_session.query(ReceiptOutbox).all()
    assert [(e.id, e.receipt_kind, e.recipient_user_uuid) for e in events] == [
        (f"shop_order:{receipt['id']}", "shop_order", w["customer"])]
    rows = financial_records.chain(db_session, order["id"])
    assert financial_records.verify_chain(rows) and financial_records.totals(rows)["reconciles"]
    # the attribution of the action committed with it
    decision = db_session.query(PermissionDecision).filter_by(permission="payments.cash.record",
                                                              effect="performed").one()
    assert decision.actor_user_uuid == w["manager_a"] and order["id"] in decision.detail
    assert rec["correlation_id"] in decision.detail            # the attribution ↔ every record of the action
    db_session.rollback()


def test_a_payment_is_idempotent_and_an_order_is_paid_once(client, w, db_session):
    order = place(client, w)
    with authority():
        k = key()
        first = pay(client, w["manager"], w["a"], order["id"], order["total_cents"], headers=k).json()
        again = pay(client, w["manager"], w["a"], order["id"], order["total_cents"], headers=k).json()
        assert again["replayed"] is True and again["record"]["id"] == first["record"]["id"]
        assert again["receipt"]["id"] == first["receipt"]["id"]
        r = pay(client, w["manager"], w["a"], order["id"], order["total_cents"], expect=409)       # a new key
        assert detail_code(r) == "already-paid"
        r = pay(client, w["manager"], w["a"], order["id"], order["total_cents"], headers={}, expect=422)
        assert detail_code(r) == "idempotency-key-required"
    assert _count(db_session, FinancialRecord, shop_order_id=order["id"]) == 2
    assert _count(db_session, ShopReceipt) == 1 and _count(db_session, ReceiptOutbox) == 1


def test_a_payment_is_the_order_total_of_this_shop_and_not_of_a_cancelled_order(client, w, db_session):
    order, other = place(client, w), place(client, w, shop="b", customer=w["customer2"])
    with authority():
        r = pay(client, w["manager"], w["a"], order["id"], order["total_cents"] - 1, expect=422)
        assert detail_code(r) == "amount-mismatch" and r.json()["detail"]["order_total_cents"] == order["total_cents"]
        # an order of ANOTHER branch named under this shop: not found (never "forbidden")
        r = pay(client, w["manager"], w["a"], other["id"], other["total_cents"], expect=404)
        assert detail_code(r) == "order-not-found"
        ok(client.post(f"{API}/shops/{w['a']}/shop-orders/{order['id']}/cancel", json={"reason": "synthetic"},
                       headers=auth(w["manager"])))
        assert detail_code(pay(client, w["manager"], w["a"], order["id"], order["total_cents"], expect=409)) == \
            "order-cancelled"
        r = correct(client, w["manager"], w["a"], order["id"], "refunds", {"amount_cents": 1, "reason": "none"},
                    expect=409)
        assert detail_code(r) == "not-paid"
    assert _count(db_session, FinancialRecord) == 0


def test_the_owner_reads_and_never_writes_and_a_manager_writes_and_does_not_read(client, w):
    order = place(client, w)
    with authority():
        assert detail_code(pay(client, w["owner"], w["a"], order["id"], order["total_cents"], expect=403)) == \
            "permission-denied"
        paid = pay(client, w["manager_a"], w["a"], order["id"], order["total_cents"]).json()
        for kind, body in (("refunds", {"amount_cents": 1, "reason": "owner tries"}),
                           ("reversals", {"reason": "owner tries"}),
                           ("adjustments", {"amount_cents": 1, "direction": "decrease", "reason": "owner tries"}),
                           ("corrections", {"original_record_id": paid["record"]["id"], "amount_cents": 0,
                                            "reason": "owner tries"}),
                           ("chargebacks", {"amount_cents": 1, "reason": "owner tries"})):
            assert correct(client, w["owner"], w["a"], order["id"], kind, body, expect=403).status_code == 403
        # the Owner READS: the chain, the shop's records, the receipts
        fin = financial(client, w["owner"], w["a"], order["id"])
        assert [r["record_type"] for r in fin["records"]] == ["payment", "settlement"] and fin["chain_verified"]
        page = ok(client.get(f"{API}/shops/{w['a']}/financial-records", headers=auth(w["owner"])))
        assert {r["id"] for r in page["items"]} == {r["id"] for r in fin["records"]}
        receipts = ok(client.get(f"{API}/shops/{w['a']}/shop-receipts", headers=auth(w["owner"])))
        assert [r["id"] for r in receipts["items"]] == [paid["receipt"]["id"]]
        assert receipts["items"][0]["commission_cents"] is not None and receipts["items"][0]["buyer_uuid"]
        # financial READ is the Owner's (WP-C8, unchanged): a Manager and Staff are refused
        for who in (w["manager_a"], w["cashier"]):
            for path in (f"/shops/{w['a']}/shop-orders/{order['id']}/financial", f"/shops/{w['a']}/financial-records",
                         f"/shops/{w['a']}/shop-receipts", f"/shops/{w['a']}/shop-receipts/{paid['receipt']['id']}"):
                r = client.get(API + path, headers=auth(who))
                assert r.status_code == 403 and detail_code(r) == "permission-denied", (who, path, r.text)


def test_fulfilment_and_payment_are_two_state_machines(client, w, db_session):
    paid_first, served_first = place(client, w), place(client, w, customer=w["customer2"])
    with authority():
        # paid while still 'placed': no fulfilment move
        pay(client, w["manager"], w["a"], paid_first["id"], paid_first["total_cents"])
        shop_view = ok(client.get(f"{API}/shops/{w['a']}/shop-orders/{paid_first['id']}", headers=auth(w["manager"])))
        assert shop_view["fulfilment_status"] == "placed"
        assert financial(client, w["owner"], w["a"], paid_first["id"])["financial_state"] == "settled"
        # collected while unpaid: no financial record
        for to in ("accepted", "prepared", "ready", "collected"):
            move(client, w["manager"], w["a"], served_first["id"], to)
        fin = financial(client, w["owner"], w["a"], served_first["id"])
        assert (fin["fulfilment_status"], fin["financial_state"], fin["records"]) == ("collected", "none", [])
        # … and it can still be paid afterwards; a fulfilment move after payment writes no record
        pay(client, w["manager"], w["a"], served_first["id"], served_first["total_cents"])
        move(client, w["manager"], w["a"], paid_first["id"], "accepted")
    assert _count(db_session, FinancialRecord, shop_order_id=paid_first["id"]) == 2
    assert _count(db_session, FinancialRecord, shop_order_id=served_first["id"]) == 2
    assert "financial_state" not in {c.name for c in __import__(
        "PE.commerce.models.operations", fromlist=["ShopOrder"]).ShopOrder.__table__.columns}


# ----------------------------- the rail stays inert: a FAKE rail in tests -----------------------------

class _FakeRail:
    def __init__(self, ok=True):
        self.ok, self.calls = ok, []

    def record_obligation(self, *, order_id, locked_price_cents, seller_id):
        self.calls.append(("obligation", order_id, locked_price_cents))
        return payment_rail.RailResult(ok=self.ok, ref=f"fake-rail-{order_id[:8]}", detail="synthetic")

    def collect_commission(self, *, order_id, commission_cents):
        self.calls.append(("commission", order_id, commission_cents))
        return payment_rail.RailResult(ok=self.ok, ref="fake-com", detail="synthetic")


def test_the_rail_is_the_inert_stub_and_a_rail_failure_writes_nothing(client, w, db_session, monkeypatch):
    assert settings.payment_rail == "stub" and isinstance(payment_rail.get_rail(), payment_rail.StubRail)
    order = place(client, w)
    with authority():
        failing = _FakeRail(ok=False)
        monkeypatch.setattr(payment_rail, "get_rail", lambda: failing)
        r = pay(client, w["manager"], w["a"], order["id"], order["total_cents"], method="rail", expect=502)
        assert detail_code(r) == "rail-failed" and failing.calls
        assert _count(db_session, FinancialRecord) == 0 and _count(db_session, ShopReceipt) == 0
        assert _count(db_session, ReceiptOutbox) == 0
        working = _FakeRail()
        monkeypatch.setattr(payment_rail, "get_rail", lambda: working)
        out = pay(client, w["manager"], w["a"], order["id"], order["total_cents"], method="rail").json()
        assert out["record"]["method"] == "rail" and out["record"]["rail_ref"].startswith("fake-rail-")
        assert out["record"]["permission"] == "payments.payment.take"
        assert [c[0] for c in working.calls] == ["obligation"]          # no commission is collected (not assessed)
        # a chargeback is a rail matter: refused on a cash payment
        cash = place(client, w, customer=w["customer2"])
        pay(client, w["manager"], w["a"], cash["id"], cash["total_cents"])
        r = correct(client, w["manager"], w["a"], cash["id"], "chargebacks", {"amount_cents": 1, "reason": "synthetic"},
                    expect=409)
        assert detail_code(r) == "chargeback-needs-rail-payment"
        out = correct(client, w["manager"], w["a"], order["id"], "chargebacks",
                      {"amount_cents": 500, "reason": "synthetic chargeback"}).json()
        assert out["record"]["record_type"] == "chargeback" and out["financial"]["totals"]["charged_back_cents"] == 500


def test_the_customer_sees_its_own_money_state_and_nothing_of_the_shops_side(client, w):
    order = place(client, w)
    with authority():
        paid = pay(client, w["manager"], w["a"], order["id"], order["total_cents"]).json()
        correct(client, w["manager"], w["a"], order["id"], "refunds", {"amount_cents": 700, "reason": "c10-private-reason"})
    mine = client.get(f"{API}/me/shop-orders/{order['id']}/financial", headers=auth(w["customer"]))
    body = ok(mine)
    assert (body["financial_state"], body["paid_cents"], body["returned_cents"]) == ("partially_refunded",
                                                                                     order["total_cents"], 700)
    assert [r["record_type"] for r in body["records"]] == ["payment", "refund"]
    for private in ("c10-private-reason", w["manager"], paid["record"]["correlation_id"], "commission", "actor",
                    "delegation", "row_hash"):
        assert private not in mine.text, private
    # another customer: not found
    r = client.get(f"{API}/me/shop-orders/{order['id']}/financial", headers=auth(w["customer2"]))
    assert r.status_code == 404
    r = client.get(f"{API}/me/shop-orders/{order['id']}/receipt", headers=auth(w["customer2"]))
    assert r.status_code == 404


# ----------------------------- commission: not inherited by shop-order sales (2026-12-15) -----------------------------

def test_a_shop_order_sale_does_not_inherit_the_unapproved_legacy_commission(client, w, db_session):
    """The Owner has approved no commission for shop-order sales: the settlement and the receipt deduct nothing and
    say 'not_assessed' (no commission policy is claimed) — while the LEGACY single-listing order keeps settling under
    its own commission (settings.commission_bps), unchanged."""
    from PE.commerce.services import financial_records as FR
    assert settings.commission_bps > 0                         # a legacy commission exists to be (not) inherited
    assert FR.COMMISSION_STATUS == "not_assessed"
    order = place(client, w, quantity=4)
    total = order["total_cents"]
    with authority():
        out = pay(client, w["manager_a"], w["a"], order["id"], total).json()
    settlement, receipt = out["settlement"], out["receipt"]
    assert (settlement["commission_cents"], settlement["net_to_shop_cents"], settlement["commission_status"]) == (
        0, total, "not_assessed")
    assert (receipt["commission_cents"], receipt["net_to_shop_cents"], receipt["commission_status"]) == (
        0, total, "not_assessed")
    row = db_session.query(ShopReceipt).filter_by(shop_order_id=order["id"]).one()
    assert (row.commission_cents, row.net_to_shop_cents, row.commission_status) == (0, total, "not_assessed")
    db_session.rollback()
    # the customer's receipt claims no commission policy at all
    mine = ok(client.get(f"{API}/me/shop-receipts/{receipt['id']}", headers=auth(w["customer"])))
    assert not {"commission_cents", "commission_status", "net_to_shop_cents"} & {k for k, v in mine.items()
                                                                                 if v is not None}
    assert "commission" not in FR.canonical(db_session.query(FinancialRecord).filter_by(
        shop_order_id=order["id"], record_type="payment").one()).lower()
    db_session.rollback()
    # the LEGACY single-listing flow, in the same database: unchanged — it settles with its own commission
    from PE.commerce.models.receipt import Receipt
    listing = ok(client.post(f"{API}/shops/{w['a']}/listings", headers=auth(w["owner"]),
                             json={"title": "Synthetic legacy item", "price_cents": 10000, "stock_qty": 3,
                                   "pricing_mode": "fixed"}), 201)["id"]
    buyer = "c10-legacy-commission-buyer"
    opened = ok(client.post(f"{API}/orders", json={"listing_id": listing},
                            headers={**auth(buyer), "Idempotency-Key": "c10-legacy-open"}), 201)
    settled = ok(client.post(f"{API}/orders/{opened['id']}/settle",
                             headers={**auth(buyer), "Idempotency-Key": "c10-legacy-settle"}))
    legacy_commission = 10000 * settings.commission_bps // 10_000
    assert settled["status"] == "SETTLED" and settled["commission_cents"] == legacy_commission > 0
    legacy = db_session.query(Receipt).filter_by(order_id=opened["id"]).one()
    assert (legacy.gross_cents, legacy.commission_cents, legacy.net_to_seller_cents) == (
        10000, legacy_commission, 10000 - legacy_commission)
    db_session.rollback()


# ----------------------------- the order shows its financial state (2026-12-17) -----------------------------

def test_a_paid_order_says_so_to_its_customer_and_to_the_shops_people(client, w, db_session):
    """The order payload used to say financial_state "none" for ever (a constant), so a paid order looked unpaid and
    the customer's receipt was never requested. It is now the state word of the order's WP-C10 chain — the word
    only: no amount, actor or record leaves through the order."""
    order, other = place(client, w), place(client, w, customer=w["customer2"])

    def state(who, route):
        return ok(client.get(route, headers=auth(who)))["financial_state"]

    mine = f"{API}/me/shop-orders/{order['id']}"
    shop = f"{API}/shops/{w['a']}/shop-orders/{order['id']}"
    assert state(w["customer"], mine) == "none" and state(w["manager_a"], shop) == "none"
    with authority():
        pay(client, w["manager_a"], w["a"], order["id"], order["total_cents"])
        assert state(w["customer"], mine) == "settled"
        for member in (w["owner"], w["manager_a"]):
            assert state(member, shop) == "settled", member
        correct(client, w["manager_a"], w["a"], order["id"], "refunds", {"amount_cents": 100, "reason": "synthetic"})
        assert state(w["customer"], mine) == "partially_refunded"
    # another order is untouched, and the word is all the order carries
    assert state(w["customer2"], f"{API}/me/shop-orders/{other['id']}") == "none"
    body = ok(client.get(mine, headers=auth(w["customer"])))
    assert not {"commission_cents", "net_to_shop_cents", "actor_user_uuid", "records", "row_hash"} & set(body)
