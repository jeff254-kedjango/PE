"""Orders to money (M10 / WP-C10) — the financial routes of a shop order. The contract and the design:
docs/commerce/financial-records.md.

  the shop — FINANCIAL WRITES (binding FINANCIAL: core/financial_context.py; an ``Idempotency-Key`` is mandatory;
  ``X-Correlation-Id`` is optional — the server makes one):
    POST /shops/{shop_id}/shop-orders/{shop_order_id}/payments/cash     payments.cash.record
    POST /shops/{shop_id}/shop-orders/{shop_order_id}/payments/rail     payments.payment.take   (the inert stub rail)
    POST /shops/{shop_id}/shop-orders/{shop_order_id}/refunds           payments.refund.issue
    POST /shops/{shop_id}/shop-orders/{shop_order_id}/reversals         payments.reversal.issue
    POST /shops/{shop_id}/shop-orders/{shop_order_id}/corrections       payments.correction.record
    POST /shops/{shop_id}/shop-orders/{shop_order_id}/adjustments       payments.adjustment.record
    POST /shops/{shop_id}/shop-orders/{shop_order_id}/chargebacks       payments.chargeback.record
  There is NO route that updates or deletes a financial record, a receipt or a delegation.

  the shop — FINANCIAL READS (the general engine; financial_read: the Owner, read-only):
    GET  /shops/{shop_id}/shop-orders/{shop_order_id}/financial         records.statement.read
    GET  /shops/{shop_id}/financial-records                             records.statement.read
    GET  /shops/{shop_id}/shop-receipts, /shop-receipts/{receipt_id}    records.receipt.read

  delegation (binding FINANCIAL):
    POST /shops/{shop_id}/financial-delegations                         staff.delegation.grant   (a Manager)
    POST /shops/{shop_id}/financial-delegations/{delegation_id}/revoke  staff.delegation.revoke  (Owner / Manager)
    GET  /shops/{shop_id}/financial-delegations[/{delegation_id}]       staff.delegation.read
    GET  /shops/{shop_id}/financial-authority                           staff.membership.read_own (any member)

  the signed-in person, on its own records (self):
    GET  /me/financial-delegations                                      the delegations it received, and its uses
    GET  /me/shop-receipts, /me/shop-receipts/{receipt_id}[/text]       its receipts (NOT A TAX INVOICE)
    GET  /me/shop-orders/{shop_order_id}/receipt, /financial            the receipt and the money state of its order

Nothing here is public: every route needs a signed-in person, and no discovery response carries a financial field.
"""
from typing import Optional

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from PE.commerce.core import financial_authority as fa
from PE.commerce.core import permissions as perms
from PE.commerce.core.auth import CommercePrincipal, get_current_principal, require_scope
from PE.commerce.core.config import settings
from PE.commerce.core.financial_context import FinancialContext, decide, financially_authorised
from PE.commerce.core.permissions import FINANCIAL, MEMBERSHIP, SCOPE_SHOP, SELF, declare
from PE.commerce.core.shop_context import Authorised, authorised
from PE.commerce.core.tenancy import scoped_db
from PE.commerce.models.finance import (
    METHOD_CASH, METHOD_RAIL, RECEIPT_KIND_SHOP_ORDER, RECORD_ADJUSTMENT, RECORD_CHARGEBACK, RECORD_CORRECTION,
    RECORD_REFUND, RECORD_REVERSAL,
)
from PE.commerce.schemas import finance as schemas
from PE.commerce.services import etims, financial_delegation, financial_records, operations, shop_receipts
from PE.commerce.services.operations import OperationError, http_error

router = APIRouter(tags=["finance"])

_require_write = require_scope("create:trades")
ORDER = "/shops/{shop_id}/shop-orders/{shop_order_id}"
DELEGATIONS = "/shops/{shop_id}/financial-delegations"


def _run(db: Session, fn):
    """A refusal ends the request's transaction (the attribution row of an action that was NOT performed included)
    and becomes the error envelope ``{"detail": {"code": …}}``."""
    try:
        return fn()
    except OperationError as exc:
        db.rollback()
        raise http_error(exc)


# ----------------------------- payments -----------------------------

def _correlated(db, ctx, shop_id, shop_order_id, correlation_id, **identifiers) -> str:
    """The correlation id of this write, put on the action's attribution row BEFORE anything is written (the
    attribution is append-only: it is complete when it is first flushed). Every record of the action carries it."""
    cid = _run(db, lambda: financial_records.correlation(correlation_id))
    ctx.attribute(shop_id=shop_id, shop_order_id=shop_order_id, correlation_id=cid, **identifiers)
    return cid


def _pay(db, ctx, shop_id, shop_order_id, body, method, idempotency_key, correlation_id):
    correlation_id = _correlated(db, ctx, shop_id, shop_order_id, correlation_id, method=method)

    def run():
        out = financial_records.record_payment(db, ctx, shop_order_id, method=method, amount_cents=body.amount_cents,
                                               idempotency_key=idempotency_key, correlation_id=correlation_id,
                                               currency=body.currency)
        if not out["replayed"] and out["receipt"] is not None:
            # after the sale committed: the statutory-invoice path (eTIMS is disabled — nothing is sent: OD-34)
            etims.on_receipt_issued(receipt_kind=RECEIPT_KIND_SHOP_ORDER, receipt_id=out["receipt"]["id"],
                                    receipt=out["receipt"])
        return out
    return _run(db, run)


@router.post(ORDER + "/payments/cash", response_model=schemas.FinancialWriteOut, status_code=201)
@declare("payments.cash.record", binding=FINANCIAL, scope=SCOPE_SHOP)
def record_cash(shop_id: str, shop_order_id: str, body: schemas.PaymentIn, db: Session = Depends(scoped_db),
                ctx: FinancialContext = Depends(financially_authorised),
                _principal: CommercePrincipal = Depends(_require_write),
                idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
                correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-Id")):
    """Record the cash the shop received for the order — its full total. Completes the sale: the settlement record,
    the receipt and its outbox event commit with the payment."""
    return _pay(db, ctx, shop_id, shop_order_id, body, METHOD_CASH, idempotency_key, correlation_id)


@router.post(ORDER + "/payments/rail", response_model=schemas.FinancialWriteOut, status_code=201)
@declare("payments.payment.take", binding=FINANCIAL, scope=SCOPE_SHOP)
def take_payment(shop_id: str, shop_order_id: str, body: schemas.PaymentIn, db: Session = Depends(scoped_db),
                 ctx: FinancialContext = Depends(financially_authorised),
                 _principal: CommercePrincipal = Depends(_require_write),
                 idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
                 correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-Id")):
    """Take the payment through the payment rail (services/payment_rail.py — the inert stub: NO money moves)."""
    return _pay(db, ctx, shop_id, shop_order_id, body, METHOD_RAIL, idempotency_key, correlation_id)


# ----------------------------- corrections: always a NEW linked record -----------------------------

def _correct(db, ctx, shop_id, shop_order_id, record_type, idempotency_key, correlation_id, **fields):
    correlation_id = _correlated(db, ctx, shop_id, shop_order_id, correlation_id, record_type=record_type,
                                 original_record_id=fields.get("original_record_id"))
    return _run(db, lambda: financial_records.record_correction(
        db, ctx, shop_order_id, record_type=record_type, idempotency_key=idempotency_key,
        correlation_id=correlation_id, **fields))


@router.post(ORDER + "/refunds", response_model=schemas.FinancialWriteOut, status_code=201)
@declare("payments.refund.issue", binding=FINANCIAL, scope=SCOPE_SHOP)
def issue_refund(shop_id: str, shop_order_id: str, body: schemas.RefundIn, db: Session = Depends(scoped_db),
                 ctx: FinancialContext = Depends(financially_authorised),
                 _principal: CommercePrincipal = Depends(_require_write),
                 idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
                 correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-Id")):
    """A refund of (part of) the order's payment: a new record linked to it. The payment record is not touched."""
    return _correct(db, ctx, shop_id, shop_order_id, RECORD_REFUND, idempotency_key, correlation_id,
                    amount_cents=body.amount_cents, reason=body.reason)


@router.post(ORDER + "/reversals", response_model=schemas.FinancialWriteOut, status_code=201)
@declare("payments.reversal.issue", binding=FINANCIAL, scope=SCOPE_SHOP)
def issue_reversal(shop_id: str, shop_order_id: str, body: schemas.ReversalIn, db: Session = Depends(scoped_db),
                   ctx: FinancialContext = Depends(financially_authorised),
                   _principal: CommercePrincipal = Depends(_require_write),
                   idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
                   correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-Id")):
    """Reverse the whole payment (recorded in error): a new record linked to it, for its full amount."""
    return _correct(db, ctx, shop_id, shop_order_id, RECORD_REVERSAL, idempotency_key, correlation_id, amount_cents=None,
                    reason=body.reason)


@router.post(ORDER + "/corrections", response_model=schemas.FinancialWriteOut, status_code=201)
@declare("payments.correction.record", binding=FINANCIAL, scope=SCOPE_SHOP)
def record_correction(shop_id: str, shop_order_id: str, body: schemas.CorrectionIn, db: Session = Depends(scoped_db),
                      ctx: FinancialContext = Depends(financially_authorised),
                      _principal: CommercePrincipal = Depends(_require_write),
                      idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
                      correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-Id")):
    """Correct a record of the order's chain — by a new record that references it."""
    return _correct(db, ctx, shop_id, shop_order_id, RECORD_CORRECTION, idempotency_key, correlation_id,
                    amount_cents=body.amount_cents, reason=body.reason, direction=body.direction,
                    original_record_id=body.original_record_id)


@router.post(ORDER + "/adjustments", response_model=schemas.FinancialWriteOut, status_code=201)
@declare("payments.adjustment.record", binding=FINANCIAL, scope=SCOPE_SHOP)
def record_adjustment(shop_id: str, shop_order_id: str, body: schemas.AdjustmentIn, db: Session = Depends(scoped_db),
                      ctx: FinancialContext = Depends(financially_authorised),
                      _principal: CommercePrincipal = Depends(_require_write),
                      idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
                      correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-Id")):
    """Adjust what the shop holds for the order, up or down, within zero and the payment: a new linked record."""
    return _correct(db, ctx, shop_id, shop_order_id, RECORD_ADJUSTMENT, idempotency_key, correlation_id,
                    amount_cents=body.amount_cents, reason=body.reason, direction=body.direction,
                    original_record_id=body.original_record_id)


@router.post(ORDER + "/chargebacks", response_model=schemas.FinancialWriteOut, status_code=201)
@declare("payments.chargeback.record", binding=FINANCIAL, scope=SCOPE_SHOP)
def record_chargeback(shop_id: str, shop_order_id: str, body: schemas.RefundIn, db: Session = Depends(scoped_db),
                      ctx: FinancialContext = Depends(financially_authorised),
                      _principal: CommercePrincipal = Depends(_require_write),
                      idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
                      correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-Id")):
    """Record a chargeback of a RAIL payment (the rail took money back): a new record linked to the payment."""
    return _correct(db, ctx, shop_id, shop_order_id, RECORD_CHARGEBACK, idempotency_key, correlation_id,
                    amount_cents=body.amount_cents, reason=body.reason)


# ----------------------------- financial reads (the Owner: read-only) -----------------------------

@router.get(ORDER + "/financial", response_model=schemas.FinancialOut)
@declare("records.statement.read", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def order_financial(shop_id: str, shop_order_id: str, db: Session = Depends(scoped_db),
                    ctx: Authorised = Depends(authorised)):
    """The financial state of an order, its reconciliation and its chain (verified on read)."""
    return _run(db, lambda: financial_records.order_financial(db, ctx.authority, shop_order_id))


@router.get("/shops/{shop_id}/financial-records", response_model=schemas.RecordPage)
@declare("records.statement.read", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def shop_financial_records(shop_id: str, record_type: Optional[str] = None,
                           limit: Optional[int] = Query(default=None, ge=1), cursor: Optional[str] = None,
                           db: Session = Depends(scoped_db), ctx: Authorised = Depends(authorised)):
    def run():
        rows, next_cursor = financial_records.shop_records(db, ctx.authority, record_type=record_type,
                                                           limit=operations.page_size(limit), cursor=cursor)
        return {"items": rows, "next_cursor": next_cursor}
    return _run(db, run)


@router.get("/shops/{shop_id}/shop-receipts", response_model=schemas.ShopReceiptPage)
@declare("records.receipt.read", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def shop_receipt_list(shop_id: str, limit: Optional[int] = Query(default=None, ge=1), cursor: Optional[str] = None,
                      db: Session = Depends(scoped_db), ctx: Authorised = Depends(authorised)):
    def run():
        rows, next_cursor = shop_receipts.shop_page(db, ctx.authority, limit=operations.page_size(limit),
                                                    cursor=cursor)
        return {"items": rows, "next_cursor": next_cursor}
    return _run(db, run)


@router.get("/shops/{shop_id}/shop-receipts/{receipt_id}", response_model=schemas.ShopReceiptOut)
@declare("records.receipt.read", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def shop_receipt(shop_id: str, receipt_id: str, db: Session = Depends(scoped_db),
                 ctx: Authorised = Depends(authorised)):
    return _run(db, lambda: shop_receipts.shop_receipt(db, ctx.authority, receipt_id))


# ----------------------------- delegation -----------------------------

@router.post(DELEGATIONS, response_model=schemas.DelegationOut, status_code=201)
@declare("staff.delegation.grant", binding=FINANCIAL, scope=SCOPE_SHOP)
def grant_delegation(shop_id: str, body: schemas.DelegationIn, db: Session = Depends(scoped_db),
                     ctx: FinancialContext = Depends(financially_authorised),
                     _principal: CommercePrincipal = Depends(_require_write)):
    """A Manager lends exact payment actions to ONE Staff member of this shop, from a start to an expiry, with a
    reason. Never wider than the Manager's own authority; never onward; never by the Owner or by Staff."""
    def run():
        row = financial_delegation.grant(
            db, ctx.authority, staff_user_uuid=body.staff_user_uuid, actions=body.actions, starts_at=body.starts_at,
            expires_at=body.expires_at, reason=body.reason, limits=body.limits)
        return financial_delegation.out(db, row)
    ctx.attribute(shop_id=shop_id, staff_user_uuid=body.staff_user_uuid, actions=sorted(body.actions))
    return _run(db, run)


@router.post(DELEGATIONS + "/{delegation_id}/revoke", response_model=schemas.DelegationOut)
@declare("staff.delegation.revoke", binding=FINANCIAL, scope=SCOPE_SHOP)
def revoke_delegation(shop_id: str, delegation_id: str, body: schemas.RevokeIn, db: Session = Depends(scoped_db),
                      ctx: FinancialContext = Depends(financially_authorised),
                      _principal: CommercePrincipal = Depends(_require_write)):
    """End a delegation before its expiry: who, when, why. From the next request on it lends nothing."""
    ctx.attribute(shop_id=shop_id, delegation_id=delegation_id, action="revoke")
    return _run(db, lambda: financial_delegation.out(
        db, financial_delegation.revoke(db, ctx.authority, delegation_id, body.reason), with_uses=True))


@router.get(DELEGATIONS, response_model=schemas.DelegationList)
@declare("staff.delegation.read", binding=FINANCIAL, scope=SCOPE_SHOP)
def list_delegations(shop_id: str, state: Optional[str] = Query(default=None,
                                                                pattern="^(scheduled|active|expired|revoked)$"),
                     db: Session = Depends(scoped_db), ctx: FinancialContext = Depends(financially_authorised)):
    return _run(db, lambda: {"items": financial_delegation.shop_delegations(db, ctx.authority, state_filter=state)})


@router.get(DELEGATIONS + "/{delegation_id}", response_model=schemas.DelegationOut)
@declare("staff.delegation.read", binding=FINANCIAL, scope=SCOPE_SHOP)
def get_delegation(shop_id: str, delegation_id: str, db: Session = Depends(scoped_db),
                   ctx: FinancialContext = Depends(financially_authorised)):
    """One delegation with EVERY USE of it — each use is the financial record it produced."""
    return _run(db, lambda: financial_delegation.shop_delegation(db, ctx.authority, delegation_id))


@router.get("/shops/{shop_id}/financial-authority", response_model=schemas.MyFinancialAuthorityOut)
@declare("staff.membership.read_own", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def my_financial_authority(shop_id: str, db: Session = Depends(scoped_db), ctx: Authorised = Depends(authorised)):
    """What the caller may do with money in this shop at this moment: each financial permission's outcome for it
    (a Staff member's: through a delegation in force, or the reason there is none), and the delegations it holds."""
    def run():
        outcomes, reasons = {}, {}
        for key in sorted(perms.FINANCIAL_BOUND):
            outcome, _grant, why = decide(db, ctx.authority, key)
            outcomes[key] = outcome
            if outcome == perms.DENIED:
                reasons[key] = why
        held = [d for d in financial_delegation.mine(db, ctx.authority.user_uuid) if d["shop_id"] == shop_id]
        approved = fa.current(db)
        lendable = sorted(k for k in fa.PAYMENT_ACTIONS if fa.delegable(k, approved)) \
            if ctx.authority.role == perms.MANAGER and outcomes.get(fa.GRANT) == perms.ALLOWED else []
        return {"shop_id": shop_id, "role": ctx.authority.role, "policy": fa.policy_label(approved), "permissions": outcomes,
                "reasons": reasons, "delegations": held, "delegable": lendable,
                "limits_enabled": bool(settings.financial_delegation_limits_enabled)}
    return _run(db, run)


# ----------------------------- the signed-in person's own records -----------------------------

@router.get("/me/financial-delegations", response_model=schemas.DelegationList)
@declare(SELF)
def my_delegations(db: Session = Depends(scoped_db), principal: CommercePrincipal = Depends(get_current_principal)):
    return _run(db, lambda: {"items": financial_delegation.mine(db, principal.sub)})


@router.get("/me/shop-receipts", response_model=schemas.MyShopReceiptPage)
@declare(SELF)
def my_shop_receipts(limit: Optional[int] = Query(default=None, ge=1), cursor: Optional[str] = None,
                     db: Session = Depends(scoped_db),
                     principal: CommercePrincipal = Depends(get_current_principal)):
    """The caller's receipts of shop-order sales, newest first. Each states NOT A TAX INVOICE."""
    def run():
        rows, next_cursor = shop_receipts.mine(db, principal.sub, limit=operations.page_size(limit), cursor=cursor)
        return {"items": rows, "next_cursor": next_cursor}
    return _run(db, run)


@router.get("/me/shop-receipts/{receipt_id}", response_model=schemas.MyShopReceiptOut)
@declare(SELF)
def my_shop_receipt(receipt_id: str, db: Session = Depends(scoped_db),
                    principal: CommercePrincipal = Depends(get_current_principal)):
    return _run(db, lambda: shop_receipts.my_receipt(db, principal.sub, receipt_id))


@router.get("/me/shop-receipts/{receipt_id}/text", response_class=PlainTextResponse)
@declare(SELF)
def my_shop_receipt_text(receipt_id: str, db: Session = Depends(scoped_db),
                         principal: CommercePrincipal = Depends(get_current_principal)):
    """The receipt rendered as plain text. Its first and last lines are NOT A TAX INVOICE."""
    return PlainTextResponse(_run(db, lambda: shop_receipts.render_text(
        shop_receipts.my_receipt(db, principal.sub, receipt_id))))


@router.get("/me/shop-orders/{shop_order_id}/receipt", response_model=schemas.MyShopReceiptOut)
@declare(SELF)
def my_shop_order_receipt(shop_order_id: str, db: Session = Depends(scoped_db),
                          principal: CommercePrincipal = Depends(get_current_principal)):
    return _run(db, lambda: shop_receipts.my_order_receipt(db, principal.sub, shop_order_id))


@router.get("/me/shop-orders/{shop_order_id}/financial", response_model=schemas.MyFinancialOut)
@declare(SELF)
def my_shop_order_financial(shop_order_id: str, db: Session = Depends(scoped_db),
                            principal: CommercePrincipal = Depends(get_current_principal)):
    """The money state of the caller's own order: paid, returned, net — nothing of the shop's side."""
    return _run(db, lambda: financial_records.my_order_financial(db, principal.sub, shop_order_id))
