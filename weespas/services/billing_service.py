"""Billing state machine: checkout → STK → settle → grant window.

PE/billing_architecture.md §4. Owns the DB (payment_intent/payment_ledger) and calls
entitlement_service.grant_window on settlement. The M-Pesa HTTP lives in mpesa_client;
this module is the idempotent coordinator.

Trust (billing_architecture.md §4.2 / §10): Daraja callbacks are NOT signed, and the
callback URL is public. Anyone who learns or guesses a CheckoutRequestID can post a
body saying "ResultCode 0". So the callback body is only a TRIGGER — the outcome is
always taken from Daraja's authenticated STK Query (OAuth-bearer, server-to-server),
the same source the reconciliation sweep uses. The callback and the sweep therefore
share one confirm-and-settle path.

Idempotency (the one thing that must never break): an intent settles AT MOST ONCE,
whatever arrives — a redelivered callback, a callback racing the sweep, or a callback
carrying a different receipt than the sweep's synthetic one. The guard is on the
INTENT, not on the receipt string (which differs between the two paths):
  1. A compare-and-set `UPDATE payment_intent SET status='paid' WHERE status='pending'`.
     Exactly one settler sees rowcount 1; on Postgres the row lock serialises racers.
  2. payment_ledger.mpesa_receipt UNIQUE (durable backstop for the receipt itself).
The window is granted INSIDE that transaction, before commit: the DB never records
'paid' for a window that was not granted. If Redis fails the transaction rolls back,
the intent stays 'pending', and the next callback / sweep retries the whole settle.
"""
from __future__ import annotations

import hashlib
import logging
import re

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from PE.weespas.core.config import settings
from PE.weespas.services.billing_tiers import get_tier
from PE.weespas.services import entitlement_service as ent
from PE.weespas.services import mpesa_client
from PE.weespas.services.celery_helpers import safe_delay
from PE.weespas.services.metering_service import record_metering_event_async
from PE.weespas.models.billing import (
    PaymentIntent, PaymentLedger,
    INTENT_PENDING, INTENT_PAID, INTENT_FAILED,
)
from PE.weespas.models.metering import EVENT_CHECKOUT_PAID

logger = logging.getLogger(__name__)


class BillingError(RuntimeError):
    pass


class BillingDisabled(BillingError):
    """M-Pesa isn't configured — checkout is refused (→ 503 at the router)."""


# payment_intent.mpesa_receipt / payment_ledger.mpesa_receipt are String(32). Real
# M-Pesa receipts are short upper-case alphanumerics (e.g. "QGH7XYZ123").
_RECEIPT_MAX = 32
_RECEIPT_RE = re.compile(r"^[A-Z0-9]{1,32}$")


def _synthetic_receipt(checkout_request_id: str) -> str:
    """Deterministic receipt for a settle whose real receipt we don't have (STK Query
    does not return one). Keeps the historical `RC-<checkout id>` form when it fits the
    column; a longer checkout id is hashed so the insert can never overflow String(32)
    (which on Postgres would abort the settle on every retry)."""
    receipt = f"RC-{checkout_request_id}"
    if len(receipt) <= _RECEIPT_MAX:
        return receipt
    digest = hashlib.sha256(checkout_request_id.encode()).hexdigest()
    return "RC-" + digest[: _RECEIPT_MAX - 3]


def _receipt_from_callback(parsed: dict, intent: PaymentIntent) -> str:
    """The receipt to ledger for a CONFIRMED callback: the callback's own receipt if it
    is well-formed, else the synthetic one. The callback body is unauthenticated, so a
    malformed value is never written as-is."""
    raw = parsed.get("mpesa_receipt")
    receipt = str(raw).strip() if raw is not None else ""
    if _RECEIPT_RE.match(receipt):
        return receipt
    return _synthetic_receipt(intent.checkout_request_id)


def _query_result_code(intent: PaymentIntent) -> int | None:
    """Daraja's authoritative ResultCode for this intent, or None if it can't be
    obtained right now (network error, request still processing, unparseable)."""
    try:
        res = mpesa_client.stk_query(checkout_request_id=intent.checkout_request_id)
    except mpesa_client.MpesaError as e:
        logger.info("stk query failed intent=%s: %s", intent.id, e)
        return None
    code = res.get("ResultCode")
    try:
        return None if code is None else int(code)
    except (TypeError, ValueError):
        return None


def create_checkout(db: Session, *, user_id: str, phone: str, tier_code: str) -> PaymentIntent:
    """Create a pending intent and fire the STK Push. Returns the intent (FE polls it).

    Raises BillingDisabled if M-Pesa isn't configured, ValueError for a bad tier.
    On STK failure the intent is marked failed and BillingError is raised.
    """
    if not settings.is_billing_enabled:
        raise BillingDisabled("M-Pesa not configured")
    tier = get_tier(tier_code)
    if tier is None or tier.price_kes <= 0:
        raise ValueError(f"not a purchasable tier: {tier_code!r}")

    intent = PaymentIntent(
        user_id=user_id, phone=phone, tier=tier.code,
        amount_kes=tier.price_kes, status=INTENT_PENDING,
    )
    db.add(intent)
    db.commit()
    db.refresh(intent)

    try:
        resp = mpesa_client.stk_push(
            phone=phone, amount=tier.price_kes,
            account_ref=f"WSP{intent.id[:8]}", description=f"Weespas {tier.code}",
        )
    except mpesa_client.MpesaError as e:
        intent.status = INTENT_FAILED
        db.commit()
        raise BillingError(f"STK initiate failed: {e}") from e

    intent.merchant_request_id = resp.get("MerchantRequestID")
    intent.checkout_request_id = resp.get("CheckoutRequestID")
    db.commit()
    db.refresh(intent)
    return intent


def settle_from_callback(db: Session, parsed: dict) -> str:
    """Process a parsed STK callback (mpesa_client.parse_callback). Idempotent.

    The body is untrusted: it selects the intent (by CheckoutRequestID) and nothing
    more. The outcome comes from Daraja's STK Query. Returns a short status string:
      'granted'          confirmed paid, window granted (exactly once)
      'duplicate'        the intent was already settled / failed — nothing to do
      'failed'           callback AND Daraja agree the payment did not happen
      'unconfirmed'      callback and Daraja disagree — left pending for the sweep
      'query_error'      Daraja unreachable — left pending for the sweep
      'grant_failed'     confirmed, but the window could not be granted — left pending
      'amount_mismatch'  the body names a different amount than we pushed
      'unknown'          no / unknown CheckoutRequestID
    Never raises on a normal duplicate — that's the happy path for an at-least-once
    callback.
    """
    crid = parsed.get("checkout_request_id")
    if not crid:
        return "unknown"

    intent = (
        db.query(PaymentIntent)
        .filter(PaymentIntent.checkout_request_id == crid)
        .first()
    )
    if intent is None:
        logger.info("callback for unknown checkout_request_id=%s — ignoring", crid)
        return "unknown"
    if intent.status != INTENT_PENDING:
        # Already settled (callback redelivery, or the sweep got there first) or already
        # failed. Answer without a Daraja round-trip.
        return "duplicate"

    try:
        claimed_code = None if parsed.get("result_code") is None else int(parsed["result_code"])
    except (TypeError, ValueError):
        claimed_code = None

    if claimed_code == 0:
        # A body naming a different amount than we pushed is anomalous; refuse it and
        # let the sweep settle from Daraja's own answer if the payment was real.
        amt = parsed.get("amount")
        try:
            amount_ok = amt is None or int(amt) == int(intent.amount_kes)
        except (TypeError, ValueError):
            amount_ok = False
        if not amount_ok:
            logger.warning("amount mismatch intent=%s asked=%s got=%r",
                           intent.id, intent.amount_kes, amt)
            return "amount_mismatch"

    confirmed_code = _query_result_code(intent)
    if confirmed_code is None:
        return "query_error"

    if confirmed_code == 0:
        intent.result_code = 0
        return _settle(db, intent, _receipt_from_callback(parsed, intent))

    if claimed_code is not None and claimed_code != 0:
        # Both the callback and Daraja say it did not go through (cancelled / timeout /
        # insufficient funds). Compare-and-set so a concurrent settle is never undone.
        updated = (
            db.query(PaymentIntent)
            .filter(PaymentIntent.id == intent.id, PaymentIntent.status == INTENT_PENDING)
            .update({PaymentIntent.status: INTENT_FAILED,
                     PaymentIntent.result_code: confirmed_code},
                    synchronize_session=False)
        )
        db.commit()
        return "failed" if updated else "duplicate"

    # The callback claims success but Daraja does not confirm it. Never settle on the
    # body's word; never mark failed on a disagreement either — leave it pending.
    logger.warning("unconfirmed success callback intent=%s daraja_result=%s",
                   intent.id, confirmed_code)
    return "unconfirmed"


def _settle(db: Session, intent: PaymentIntent, receipt: str) -> str:
    """The idempotent settle core, shared by the callback and the reconciliation sweep.
    Only call it once Daraja has CONFIRMED the payment.

    One transaction: claim the intent (pending → paid, compare-and-set) → ledger row →
    grant the window → commit. Losing the claim means someone else settled it."""
    tier = get_tier(intent.tier)
    claimed = (
        db.query(PaymentIntent)
        .filter(PaymentIntent.id == intent.id, PaymentIntent.status == INTENT_PENDING)
        .update({PaymentIntent.status: INTENT_PAID,
                 PaymentIntent.mpesa_receipt: receipt,
                 PaymentIntent.result_code: 0},
                synchronize_session=False)
    )
    if claimed != 1:
        db.rollback()
        return "duplicate"
    db.add(PaymentLedger(
        intent_id=intent.id, user_id=intent.user_id, mpesa_receipt=receipt,
        amount_kes=intent.amount_kes, tier=intent.tier,
        quota=tier.quota, window_seconds=tier.window_seconds,
    ))
    try:
        db.flush()
    except IntegrityError:
        # UNIQUE(mpesa_receipt): this receipt is already ledgered against another intent.
        # Leave this one pending; the sweep will settle it under its synthetic receipt.
        db.rollback()
        logger.warning("receipt already ledgered intent=%s receipt=%s", intent.id, receipt)
        return "duplicate"

    # Grant BEFORE commit, so 'paid' in the DB always means 'window granted'. A Redis
    # failure rolls the claim back and the intent stays pending for the next attempt.
    # grant_window replaces any existing window (option A).
    try:
        ent.grant_window(intent.user_id, intent.tier, txn_id=receipt)
    except Exception:
        db.rollback()
        logger.exception("grant_window failed intent=%s — left pending for retry", intent.id)
        return "grant_failed"
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return "duplicate"

    # Best-effort metering (§8). Fires here so it covers BOTH the callback and the
    # reconciliation settle paths (both reach _settle). No session in the service
    # layer → user-anchored only. Never let a metering hiccup unsettle a paid window.
    safe_delay(
        record_metering_event_async,
        EVENT_CHECKOUT_PAID,
        user_id=intent.user_id,
        target_ref=intent.id,
        meta=intent.tier,
    )
    return "granted"


def reconcile_intent(db: Session, intent: PaymentIntent) -> str:
    """Reconciliation sweep for a pending intent whose callback may have been lost:
    ask Daraja (STK Query) and settle if it actually succeeded. Idempotent via _settle.
    Returns the settle status, or 'still_pending' / 'query_error'."""
    if not intent.checkout_request_id:
        return "still_pending"
    code = _query_result_code(intent)
    if code is None:
        return "query_error"
    if code != 0:
        return "still_pending"
    # STK Query confirms payment but does NOT return the receipt; use a synthetic,
    # deterministic receipt id keyed on the checkout so it's unique + idempotent.
    return _settle(db, intent, _synthetic_receipt(intent.checkout_request_id))
