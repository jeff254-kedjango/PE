"""M10 / WP-C10 — AC-C10-2: a refund of a settled sale creates a NEW linked record; the original and its hash chain
are unchanged; totals reconcile (original − refund). And the same for every other correction: reversal, correction,
chargeback (tests/test_financial_records.py), adjustment — each a new row that references the record it corrects and
carries actor, shop, time, amount, currency, reason, order, payment and correlation id.

Under the TEST-ONLY financial authority (not policy). Synthetic fixtures. SQLite and PostgreSQL.
"""
import pytest
from sqlalchemy import text

from PE.commerce.core import permissions as perms
from PE.commerce.main import app
from PE.commerce.models.finance import FinancialRecord, ShopReceipt
from PE.commerce.services import financial_records, shop_receipts

from .finance_support import authority, build, correct, financial, pay, place
from .governance_support import API, auth
from .operations_support import detail_code, key, ok, ops_client


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def w(client):
    return build(client)


def _rows(db, order_id):
    """Every column of every financial record of the order, as stored (the truth to compare before / after)."""
    rows = db.execute(text("SELECT * FROM financial_records WHERE shop_order_id = :o ORDER BY seq"),
                      {"o": order_id}).all()
    db.rollback()
    return [tuple(str(v) for v in r) for r in rows]


def test_ac_c10_2_a_refund_is_a_new_linked_record_the_original_is_unchanged_and_totals_reconcile(client, w,
                                                                                                db_session):
    order = place(client, w, quantity=4)
    total = order["total_cents"]                                  # 10 000
    with authority():
        paid = pay(client, w["manager_a"], w["a"], order["id"], total).json()
        original = _rows(db_session, order["id"])
        receipt_before = tuple(str(v) for v in db_session.execute(text("SELECT * FROM shop_receipts")).one())
        db_session.rollback()
        payment, settlement = paid["record"], paid["settlement"]

        out = correct(client, w["manager_a"], w["a"], order["id"], "refunds",
                      {"amount_cents": 3000, "reason": "synthetic: one item returned"},
                      headers={**key(), "X-Correlation-Id": "c10-refund-correlation"}).json()
        refund = out["record"]
        # a NEW record, linked to the original …
        assert refund["id"] not in (payment["id"], settlement["id"]) and refund["record_type"] == "refund"
        assert refund["original_record_id"] == payment["id"] and refund["payment_record_id"] == payment["id"]
        assert (refund["seq"], refund["prev_hash"]) == (2, settlement["row_hash"])
        # … that carries actor, shop, time, amount, currency, reason, order, payment and correlation id
        assert (refund["actor_user_uuid"], refund["actor_role"]) == (w["manager_a"], "manager")
        assert (refund["shop_id"], refund["business_id"], refund["shop_order_id"]) == (w["a"], w["business_id"],
                                                                                       order["id"])
        assert (refund["amount_cents"], refund["effect_cents"], refund["currency"]) == (3000, -3000, order["currency"])
        assert refund["reason"] == "synthetic: one item returned" and refund["created_at"]
        assert refund["correlation_id"] == "c10-refund-correlation" and refund["permission"] == "payments.refund.issue"
        assert (refund["state_before"], refund["state_after"]) == ("settled", "partially_refunded")
        # the original records are byte-for-byte what they were, and so is the receipt
        after = _rows(db_session, order["id"])
        assert after[:2] == original and len(after) == 3
        assert tuple(str(v) for v in db_session.execute(text("SELECT * FROM shop_receipts")).one()) == receipt_before
        db_session.rollback()
        # the chain is intact and verified; totals reconcile: original − refund
        fin = financial(client, w["owner"], w["a"], order["id"])
        assert fin["chain_verified"] is True and [r["row_hash"] for r in fin["records"]][:2] == [
            payment["row_hash"], settlement["row_hash"]]
        assert fin["totals"] == {"paid_cents": total, "refunded_cents": 3000, "reversed_cents": 0,
                                 "charged_back_cents": 0, "adjustments_cents": 0, "net_cents": total - 3000,
                                 "reconciles": True}
        assert fin["financial_state"] == "partially_refunded"
        # a retry of the same refund writes nothing
        k = key()
        one = correct(client, w["manager_a"], w["a"], order["id"], "refunds", {"amount_cents": 500, "reason": "again"},
                      headers=k).json()
        two = correct(client, w["manager_a"], w["a"], order["id"], "refunds", {"amount_cents": 500, "reason": "again"},
                      headers=k).json()
        assert two["replayed"] is True and two["record"]["id"] == one["record"]["id"]
        # more than what is left is refused; exactly what is left closes the order
        r = correct(client, w["manager_a"], w["a"], order["id"], "refunds", {"amount_cents": 6501, "reason": "too much"},
                    expect=409)
        assert detail_code(r) == "exceeds-net" and r.json()["detail"]["net_cents"] == 6500
        last = correct(client, w["manager_a"], w["a"], order["id"], "refunds",
                       {"amount_cents": 6500, "reason": "the rest returned"}).json()
        assert last["financial"]["financial_state"] == "refunded" and last["financial"]["totals"]["net_cents"] == 0
        assert last["financial"]["totals"]["reconciles"] is True
    rows = financial_records.chain(db_session, order["id"])
    assert financial_records.verify_chain(rows) and len(rows) == 5
    assert sum(r.effect_cents for r in rows) == 0 == total - 3000 - 500 - 6500
    # the receipt is the same receipt; its read model shows what came back since
    receipt = db_session.query(ShopReceipt).one()
    assert shop_receipts.verify(receipt) and receipt.receipt_hash == paid["receipt"]["receipt_hash"]
    db_session.rollback()
    mine = ok(client.get(f"{API}/me/shop-receipts/{receipt.id}", headers=auth(w["customer"])))
    assert (mine["total_paid_cents"], mine["returned_cents"], mine["financial_state"]) == (total, total, "refunded")


def test_every_correction_is_a_new_record_that_references_its_original(client, w, db_session):
    order = place(client, w, quantity=4)
    total = order["total_cents"]
    with authority():
        paid = pay(client, w["manager"], w["a"], order["id"], total).json()
        payment = paid["record"]
        refund = correct(client, w["manager"], w["a"], order["id"], "refunds",
                         {"amount_cents": 2000, "reason": "refund recorded too high"}).json()["record"]
        # a CORRECTION of the refund: +500 back to the net, referencing the refund record itself
        fix = correct(client, w["manager"], w["a"], order["id"], "corrections",
                      {"original_record_id": refund["id"], "amount_cents": 500, "direction": "increase",
                       "reason": "the refund was 1500, not 2000"}).json()
        assert fix["record"]["original_record_id"] == refund["id"] and fix["record"]["payment_record_id"] == payment["id"]
        assert fix["record"]["effect_cents"] == 500 and fix["financial"]["totals"]["net_cents"] == total - 1500
        # a zero correction records a fact and moves nothing
        note = correct(client, w["manager"], w["a"], order["id"], "corrections",
                       {"original_record_id": payment["id"], "amount_cents": 0,
                        "reason": "paid in two notes, recorded as one"}).json()
        assert note["record"]["effect_cents"] == 0 and note["record"]["state_after"] == note["record"]["state_before"]
        # an ADJUSTMENT, down then up — never below zero, never above the payment
        down = correct(client, w["manager"], w["a"], order["id"], "adjustments",
                       {"amount_cents": 1000, "direction": "decrease", "reason": "goodwill discount after sale"}).json()
        assert down["record"]["record_type"] == "adjustment" and down["financial"]["totals"]["net_cents"] == total - 2500
        r = correct(client, w["manager"], w["a"], order["id"], "adjustments",
                    {"amount_cents": 2501, "direction": "increase", "reason": "above the payment"}, expect=409)
        assert detail_code(r) == "exceeds-payment"
        r = correct(client, w["manager"], w["a"], order["id"], "adjustments",
                    {"amount_cents": total, "direction": "decrease", "reason": "below zero"}, expect=409)
        assert detail_code(r) == "exceeds-net"
        # every correction says why, and names a record of THIS order
        r = correct(client, w["manager"], w["a"], order["id"], "refunds", {"amount_cents": 1, "reason": "  "},
                    expect=422)
        other = place(client, w, customer=w["customer2"])
        other_payment = pay(client, w["manager"], w["a"], other["id"], other["total_cents"]).json()["record"]
        r = correct(client, w["manager"], w["a"], order["id"], "corrections",
                    {"original_record_id": other_payment["id"], "amount_cents": 0, "reason": "another order's record"},
                    expect=404)
        assert detail_code(r) == "original-not-found"
        # a REVERSAL reverses an untouched payment, in full — not one that was already partly refunded
        r = correct(client, w["manager"], w["a"], order["id"], "reversals", {"reason": "recorded in error"}, expect=409)
        assert detail_code(r) == "reversal-needs-untouched-payment"
        rev = correct(client, w["manager"], w["a"], other["id"], "reversals", {"reason": "recorded in error"}).json()
        assert (rev["record"]["amount_cents"], rev["record"]["effect_cents"]) == (other["total_cents"],
                                                                                  -other["total_cents"])
        assert rev["record"]["original_record_id"] == other_payment["id"]
        assert rev["financial"]["financial_state"] == "reversed" and rev["financial"]["totals"]["net_cents"] == 0
        for kind, body in (("refunds", {"amount_cents": 1, "reason": "after reversal"}),
                           ("reversals", {"reason": "twice"}),
                           ("adjustments", {"amount_cents": 1, "direction": "increase", "reason": "after reversal"})):
            assert correct(client, w["manager"], w["a"], other["id"], kind, body, expect=409).status_code == 409
        fin = financial(client, w["owner"], w["a"], order["id"])
    assert fin["chain_verified"] and fin["totals"]["reconciles"]
    assert fin["totals"]["net_cents"] == total - 2000 + 500 - 1000
    # every correction row: linked, reasoned, attributed, correlated
    rows = [r for r in financial_records.chain(db_session, order["id"]) if r.record_type not in ("payment",
                                                                                               "settlement")]
    assert len(rows) == 4
    for r in rows:
        assert r.original_record_id and r.payment_record_id == payment["id"] and r.reason and len(r.reason) >= 3
        assert r.actor_user_uuid == w["manager"] and r.shop_id == w["a"] and r.currency == order["currency"]
        assert r.correlation_id and r.created_at is not None and r.classification == "confidential"
    # the payment and settlement rows were never touched
    first = db_session.query(FinancialRecord).filter_by(id=payment["id"]).one()
    assert first.row_hash == payment["row_hash"] == financial_records.row_hash(first)
    db_session.rollback()


def test_no_route_updates_or_deletes_a_financial_record_a_receipt_or_a_delegation():
    """Corrections ONLY as new linked records: the finance router has POST (append) and GET routes, nothing else."""
    finance = [(m, t) for m, t, d in perms.route_declarations(app)
               if any(word in t for word in ("/payments/", "/refunds", "/reversals", "/corrections", "/chargebacks",
                                             "shop-orders/{shop_order_id}/adjustments", "financial", "shop-receipts",
                                             "/receipt"))]
    assert len(finance) >= 22
    assert {m for m, _t in finance} == {"GET", "POST"}, finance
    for method, template in finance:
        if method == "POST":
            assert template.endswith(("/payments/cash", "/payments/rail", "/refunds", "/reversals", "/corrections",
                                      "/adjustments", "/chargebacks", "/financial-delegations", "/revoke")), template
