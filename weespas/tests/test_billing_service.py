"""Billing state machine: settle idempotency + window grant + reconciliation.

The one invariant that must never break (PE/billing_architecture.md §4): a settled
payment grants EXACTLY one window and writes EXACTLY one ledger row, no matter how
many times the callback is delivered or whether the reconciliation sweep races it.

These use a throwaway SQLite session (only the billing + users tables created) plus
the in-memory FakeRedis from test_entitlement_service, so no Postgres / no Redis /
no Daraja HTTP. mpesa_client's network calls are monkeypatched.

The callback body is untrusted (Daraja callbacks are unsigned): its outcome is always
confirmed with Daraja's STK Query. The `daraja` fixture is that answer — by default
"paid" (ResultCode 0); a test sets `daraja["code"]` (or `daraja["error"]`) to model
another answer.
"""
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from PE.weespas.core.database import Base
from PE.weespas.models.user import User, UserRole
from PE.weespas.models.billing import (
    PaymentIntent, PaymentLedger,
    INTENT_PENDING, INTENT_PAID, INTENT_FAILED,
)
from PE.weespas.services import billing_service as bs
from PE.weespas.services import entitlement_service as ent
from PE.weespas.services import mpesa_client
from PE.weespas.services.billing_tiers import get_tier

from tests.test_entitlement_service import FakeRedis


# --------------------------------------------------------------------------- #
#  fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:")
    # User lazy-loads its user_roles rows on refresh, so build the full schema
    # (create_all is create-only + dialect-correct on SQLite, same as the rest of
    # the suite). The billing tables ride along.
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    s = Session()
    try:
        yield s
    finally:
        s.close()


@pytest.fixture()
def user(db):
    u = User(name="t", email=f"{uuid.uuid4()}@e.com", phone="0712345678",
             hashed_password="x", role=UserRole.USER)
    db.add(u)
    db.commit()
    db.refresh(u)
    return u


@pytest.fixture()
def fake(monkeypatch):
    """The FakeRedis behind entitlement_service (the window the settle grants), so a
    settle is observable end-to-end."""
    fr = FakeRedis()
    monkeypatch.setattr(ent, "redis_client", fr)
    monkeypatch.setattr(ent, "_redis", lambda: fr)
    return fr


@pytest.fixture(autouse=True)
def daraja(monkeypatch):
    """Daraja's STK Query — the authoritative payment outcome. Records every query."""
    state = {"code": 0, "error": False, "queries": []}

    def stk_query(*, checkout_request_id):
        state["queries"].append(checkout_request_id)
        if state["error"]:
            raise mpesa_client.MpesaError("network")
        return {"ResultCode": state["code"]}

    monkeypatch.setattr(mpesa_client, "stk_query", stk_query)
    return state


def _intent(db, user, *, tier="T1", crid="CR-1", status=INTENT_PENDING):
    t = get_tier(tier)
    intent = PaymentIntent(
        user_id=user.id, phone=user.phone, tier=tier,
        amount_kes=t.price_kes, status=status, checkout_request_id=crid,
    )
    db.add(intent)
    db.commit()
    db.refresh(intent)
    return intent


def _callback(crid, *, result_code=0, receipt="QGH7XYZ123", amount=20):
    """A parsed-callback dict in the shape mpesa_client.parse_callback returns."""
    return {
        "checkout_request_id": crid,
        "merchant_request_id": "MR-1",
        "result_code": result_code,
        "mpesa_receipt": receipt if result_code == 0 else None,
        "amount": amount if result_code == 0 else None,
        "phone": 254712345678,
    }


# --------------------------------------------------------------------------- #
#  settle: the happy path + the window it grants
# --------------------------------------------------------------------------- #
def test_settle_grants_window_and_writes_ledger(db, user, fake):
    intent = _intent(db, user, tier="T1", crid="CR-1")
    out = bs.settle_from_callback(db, _callback("CR-1", receipt="R1", amount=20))
    assert out == "granted"

    db.refresh(intent)
    assert intent.status == INTENT_PAID
    assert intent.mpesa_receipt == "R1"

    rows = db.query(PaymentLedger).filter_by(intent_id=intent.id).all()
    assert len(rows) == 1
    assert rows[0].mpesa_receipt == "R1"
    assert rows[0].quota == get_tier("T1").quota

    # the window is live: the user can now reveal up to the tier quota
    st = ent.entitlement_status(user.id)
    assert st["active"] is True
    assert st["remaining"] == get_tier("T1").quota


# --------------------------------------------------------------------------- #
#  idempotency: duplicate callback never double-grants / double-writes
# --------------------------------------------------------------------------- #
def test_duplicate_callback_is_idempotent(db, user, fake):
    intent = _intent(db, user, tier="T1", crid="CR-1")
    cb = _callback("CR-1", receipt="DUP1", amount=20)

    assert bs.settle_from_callback(db, cb) == "granted"
    # exact same callback redelivered (Daraja at-least-once)
    assert bs.settle_from_callback(db, cb) == "duplicate"

    rows = db.query(PaymentLedger).filter_by(mpesa_receipt="DUP1").all()
    assert len(rows) == 1


def test_duplicate_settles_via_db_backstop_when_redis_misses(db, user, fake, daraja):
    """Redis is not the idempotency guard: with Redis completely unavailable on the
    replay, the intent's own settled state still makes the replay a no-op — no second
    ledger row, no Daraja round-trip, no Redis call."""
    intent = _intent(db, user, tier="T1", crid="CR-1")
    cb = _callback("CR-1", receipt="BACKSTOP1", amount=20)
    assert bs.settle_from_callback(db, cb) == "granted"

    fake.fail = True
    queries_before = len(daraja["queries"])
    assert bs.settle_from_callback(db, cb) == "duplicate"
    assert len(daraja["queries"]) == queries_before
    assert db.query(PaymentLedger).filter_by(mpesa_receipt="BACKSTOP1").count() == 1


# --------------------------------------------------------------------------- #
#  failure / mismatch / unknown paths
# --------------------------------------------------------------------------- #
def test_failed_callback_marks_intent_failed_no_window(db, user, fake, daraja):
    intent = _intent(db, user, tier="T1", crid="CR-1")
    # ResultCode 1032 = user cancelled the prompt (Daraja agrees)
    daraja["code"] = 1032
    out = bs.settle_from_callback(db, _callback("CR-1", result_code=1032))
    assert out == "failed"
    db.refresh(intent)
    assert intent.status == INTENT_FAILED
    assert db.query(PaymentLedger).count() == 0
    assert ent.entitlement_status(user.id)["active"] is False


def test_amount_mismatch_is_rejected(db, user, fake):
    # intent is T1 (20 KES) but the callback claims 1 KES paid → reject, no grant
    intent = _intent(db, user, tier="T1", crid="CR-1")
    out = bs.settle_from_callback(db, _callback("CR-1", receipt="X", amount=1))
    assert out == "amount_mismatch"
    assert db.query(PaymentLedger).count() == 0
    assert ent.entitlement_status(user.id)["active"] is False


def test_unknown_checkout_request_id_is_ignored(db, user, fake):
    out = bs.settle_from_callback(db, _callback("CR-DOES-NOT-EXIST", receipt="Z"))
    assert out == "unknown"
    assert db.query(PaymentLedger).count() == 0


# --------------------------------------------------------------------------- #
#  reconciliation sweep (lost callback)
# --------------------------------------------------------------------------- #
def test_reconcile_settles_when_query_confirms_payment(db, user, fake, monkeypatch):
    intent = _intent(db, user, tier="T2", crid="CR-Q")
    monkeypatch.setattr(mpesa_client, "stk_query",
                        lambda *, checkout_request_id: {"ResultCode": 0})
    out = bs.reconcile_intent(db, intent)
    assert out == "granted"
    db.refresh(intent)
    assert intent.status == INTENT_PAID
    # synthetic deterministic receipt keyed on the checkout id
    assert db.query(PaymentLedger).filter_by(mpesa_receipt="RC-CR-Q").count() == 1
    assert ent.entitlement_status(user.id)["remaining"] == get_tier("T2").quota


def test_reconcile_then_callback_does_not_double_grant(db, user, fake, monkeypatch):
    """The race that must not double-charge entitlement: reconciliation settles
    (synthetic receipt), then the real callback finally arrives with the real
    receipt. Different receipts, but the intent is already PAID — the late callback
    is a no-op: one ledger row, and it does NOT re-grant (which would reset the
    reveals already used in the window)."""
    intent = _intent(db, user, tier="T1", crid="CR-RACE")
    monkeypatch.setattr(mpesa_client, "stk_query",
                        lambda *, checkout_request_id: {"ResultCode": 0})
    assert bs.reconcile_intent(db, intent) == "granted"

    # the user spends one reveal from the window
    fake.sadd(ent._unlocked_key(user.id), "listing-1")
    assert ent.entitlement_status(user.id)["remaining"] == get_tier("T1").quota - 1

    # real callback lands afterwards with the genuine receipt
    out = bs.settle_from_callback(db, _callback("CR-RACE", receipt="REALRCPT1", amount=20))
    assert out == "duplicate"

    assert db.query(PaymentLedger).filter_by(intent_id=intent.id).count() == 1
    st = ent.entitlement_status(user.id)
    assert st["remaining"] == get_tier("T1").quota - 1   # quota NOT reset


def test_callback_then_reconcile_does_not_double_grant(db, user, fake):
    intent = _intent(db, user, tier="T1", crid="CR-RACE2")
    assert bs.settle_from_callback(db, _callback("CR-RACE2", receipt="REALRCPT2")) == "granted"
    db.refresh(intent)
    assert bs.reconcile_intent(db, intent) == "duplicate"
    assert db.query(PaymentLedger).filter_by(intent_id=intent.id).count() == 1


def test_reconcile_still_pending_when_query_not_paid(db, user, fake, monkeypatch):
    intent = _intent(db, user, tier="T1", crid="CR-P")
    monkeypatch.setattr(mpesa_client, "stk_query",
                        lambda *, checkout_request_id: {"ResultCode": 1037})
    assert bs.reconcile_intent(db, intent) == "still_pending"
    assert db.query(PaymentLedger).count() == 0


def test_reconcile_query_error_is_swallowed(db, user, fake, monkeypatch):
    intent = _intent(db, user, tier="T1", crid="CR-E")
    def boom(*, checkout_request_id):
        raise mpesa_client.MpesaError("network")
    monkeypatch.setattr(mpesa_client, "stk_query", boom)
    assert bs.reconcile_intent(db, intent) == "query_error"


# --------------------------------------------------------------------------- #
#  callback authenticity: the body is a trigger, Daraja's STK Query decides
# --------------------------------------------------------------------------- #
def test_forged_success_callback_does_not_grant(db, user, fake, daraja):
    """Anyone can POST to the public callback URL. A body claiming ResultCode 0 for
    a checkout the user never paid (Daraja: 1037 = timeout / no PIN entered) must not
    mark the intent paid, write a ledger row or grant a window."""
    intent = _intent(db, user, tier="T3", crid="CR-FORGE")
    daraja["code"] = 1037
    out = bs.settle_from_callback(db, _callback("CR-FORGE", receipt="FORGED1", amount=get_tier("T3").price_kes))
    assert out == "unconfirmed"
    db.refresh(intent)
    assert intent.status == INTENT_PENDING
    assert db.query(PaymentLedger).count() == 0
    assert ent.entitlement_status(user.id)["active"] is False


def test_forged_success_callback_without_amount_does_not_grant(db, user, fake, daraja):
    """Omitting Amount used to skip the amount check entirely."""
    intent = _intent(db, user, tier="T1", crid="CR-NOAMT")
    daraja["code"] = 1032
    cb = _callback("CR-NOAMT", receipt="FORGED2")
    cb["amount"] = None
    assert bs.settle_from_callback(db, cb) == "unconfirmed"
    db.refresh(intent)
    assert intent.status == INTENT_PENDING
    assert db.query(PaymentLedger).count() == 0


def test_forged_callbacks_with_fresh_receipts_cannot_mint_windows(db, user, fake, daraja):
    """A fresh receipt per forged callback used to slip past both receipt-keyed guards."""
    _intent(db, user, tier="T1", crid="CR-SPRAY")
    daraja["code"] = 1037
    for i in range(5):
        assert bs.settle_from_callback(db, _callback("CR-SPRAY", receipt=f"SPRAY{i}")) == "unconfirmed"
    assert db.query(PaymentLedger).count() == 0
    assert ent.entitlement_status(user.id)["active"] is False


def test_success_callback_is_not_settled_when_daraja_unreachable(db, user, fake, daraja):
    intent = _intent(db, user, tier="T1", crid="CR-DOWN")
    daraja["error"] = True
    assert bs.settle_from_callback(db, _callback("CR-DOWN", receipt="R9")) == "query_error"
    db.refresh(intent)
    assert intent.status == INTENT_PENDING          # left for the reconciliation sweep
    assert db.query(PaymentLedger).count() == 0

    # Daraja comes back: the sweep settles it exactly once.
    daraja["error"] = False
    assert bs.reconcile_intent(db, intent) == "granted"
    assert db.query(PaymentLedger).filter_by(intent_id=intent.id).count() == 1


def test_forged_failure_callback_cannot_fail_a_paid_checkout(db, user, fake, daraja):
    """A forged 'cancelled' body for a checkout the user DID pay must not mark it
    failed (the sweep only looks at pending intents, so the user would pay and get
    nothing). Daraja says paid → it settles."""
    intent = _intent(db, user, tier="T1", crid="CR-GRIEF")
    daraja["code"] = 0
    assert bs.settle_from_callback(db, _callback("CR-GRIEF", result_code=1032)) == "granted"
    db.refresh(intent)
    assert intent.status == INTENT_PAID
    assert ent.entitlement_status(user.id)["active"] is True


def test_failure_callback_is_not_applied_when_daraja_unreachable(db, user, fake, daraja):
    intent = _intent(db, user, tier="T1", crid="CR-FAILDOWN")
    daraja["error"] = True
    assert bs.settle_from_callback(db, _callback("CR-FAILDOWN", result_code=1032)) == "query_error"
    db.refresh(intent)
    assert intent.status == INTENT_PENDING


def test_callback_for_failed_intent_is_ignored(db, user, fake, daraja):
    intent = _intent(db, user, tier="T1", crid="CR-F", status=INTENT_FAILED)
    assert bs.settle_from_callback(db, _callback("CR-F", receipt="LATE1")) == "duplicate"
    assert daraja["queries"] == []
    db.refresh(intent)
    assert intent.status == INTENT_FAILED
    assert db.query(PaymentLedger).count() == 0


def test_malformed_callback_receipt_is_not_ledgered_verbatim(db, user, fake):
    """The receipt comes from the unauthenticated body; an over-long / odd value is
    replaced by the deterministic synthetic receipt (and can't overflow String(32))."""
    intent = _intent(db, user, tier="T1", crid="CR-ODD")
    assert bs.settle_from_callback(db, _callback("CR-ODD", receipt="x" * 80 + "<script>")) == "granted"
    row = db.query(PaymentLedger).filter_by(intent_id=intent.id).one()
    assert row.mpesa_receipt == "RC-CR-ODD"


def test_synthetic_receipt_always_fits_the_column():
    long_crid = "ws_CO_" + "9" * 40
    r = bs._synthetic_receipt(long_crid)
    assert len(r) <= 32 and r.startswith("RC-")
    assert r == bs._synthetic_receipt(long_crid)            # deterministic
    assert bs._synthetic_receipt("CR-Q") == "RC-CR-Q"       # historical form kept


# --------------------------------------------------------------------------- #
#  'paid' in the DB always means 'window granted'
# --------------------------------------------------------------------------- #
def test_grant_failure_leaves_intent_pending_for_retry(db, user, fake, daraja):
    """Redis down at the moment of settle: previously the intent was committed PAID
    and the grant exception swallowed — the user paid and got nothing, and the sweep
    (pending-only) never revisited it. Now the settle rolls back and is retried."""
    intent = _intent(db, user, tier="T2", crid="CR-REDIS")
    fake.fail = True
    assert bs.settle_from_callback(db, _callback("CR-REDIS", receipt="RG1", amount=get_tier("T2").price_kes)) == "grant_failed"
    db.refresh(intent)
    assert intent.status == INTENT_PENDING
    assert db.query(PaymentLedger).count() == 0

    fake.fail = False
    assert bs.reconcile_intent(db, intent) == "granted"
    db.refresh(intent)
    assert intent.status == INTENT_PAID
    assert db.query(PaymentLedger).filter_by(intent_id=intent.id).count() == 1
    assert ent.entitlement_status(user.id)["remaining"] == get_tier("T2").quota


# --------------------------------------------------------------------------- #
#  concurrency: two settlers holding the same pending row
# --------------------------------------------------------------------------- #
def test_concurrent_settlers_settle_exactly_once(tmp_path, fake):
    """Two workers (a callback and the sweep) each loaded the intent while it was
    still pending. Only one may settle; the other must lose the compare-and-set."""
    engine = create_engine(f"sqlite:///{tmp_path / 'race.db'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    setup = Session()
    u = User(name="t", email=f"{uuid.uuid4()}@e.com", phone="0712345678",
             hashed_password="x", role=UserRole.USER)
    setup.add(u)
    setup.commit()
    intent = _intent(setup, u, tier="T1", crid="CR-CONC")
    intent_id, user_id = intent.id, u.id
    setup.close()

    a, b = Session(), Session()
    ia = a.get(PaymentIntent, intent_id)
    ib = b.get(PaymentIntent, intent_id)
    assert ia.status == ib.status == INTENT_PENDING   # both saw it pending

    out_a = bs._settle(a, ia, "CONCA1")
    out_b = bs._settle(b, ib, "CONCB1")               # different receipt, same intent
    assert sorted([out_a, out_b]) == ["duplicate", "granted"]

    check = Session()
    assert check.query(PaymentLedger).filter_by(intent_id=intent_id).count() == 1
    assert check.get(PaymentIntent, intent_id).status == INTENT_PAID
    assert ent.entitlement_status(user_id)["active"] is True
    for s_ in (a, b, check):
        s_.close()
