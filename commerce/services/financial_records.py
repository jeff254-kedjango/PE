"""Financial records of a shop order (M10 / WP-C10, F-26 … F-29): where an M9 order acquires financial meaning.

TWO STATE MACHINES, KEPT APART. ``shop_orders.fulfilment_status`` (services/shop_orders.py) says where the goods
are. The FINANCIAL state says where the money is, and it is not a column of the order: it is the ``state_after`` of
the last row of the order's financial chain (no row: ``none``). Nothing here reads or moves a fulfilment state, and
no fulfilment move writes a financial record. An order may be collected and unpaid, or paid and not yet prepared.

    none ──payment──▶ paid ──settlement──▶ settled ──refund / chargeback / adjustment──▶ partially_refunded
                                              │                                              │
                                              │ reversal                                     ▼
                                              ▼                                           refunded
                                           reversed

  * PAYMENT — one per order, for exactly the order's total, in its currency: ``cash`` (cash received at the shop) or
    ``rail`` (captured through the payment rail — services/payment_rail.py, which stays the inert stub: no money
    moves; tests use a fake rail). Recording the payment COMPLETES THE SALE: in the SAME transaction the settlement
    record, the receipt (services/shop_receipts.py) and its outbox event (services/receipt_outbox.py) are written.
    All of it commits, or none of it.
  * SETTLEMENT — the split of the payment under the locked trade model (party-direct, no wallet, zero float: the
    customer paid the shop; nothing is held or moved by the platform). COMMISSION (2026-12-15 correction): the
    legacy single-listing 3 % (settings.commission_bps) is NOT inherited by shop-order sales — the Owner has not
    approved a commission for them. Every settlement is therefore ``commission_status = 'not_assessed'``:
    commission 0, the shop's net the gross, no deduction, and the receipt claims no commission policy
    (``COMMISSION_STATUS``). The legacy single-listing order and settlement are unchanged.
  * CORRECTIONS — refund, reversal, correction, chargeback, adjustment: each a NEW row that references the record it
    corrects and the payment it belongs to, with actor, shop, time, amount, currency, reason, order and correlation
    id. THE ORIGINAL IS NEVER UPDATED OR DELETED — there is no code path that does, the runtime role holds no such
    privilege, and a trigger refuses it for every role. Totals reconcile at every row:
    ``net = paid − refunded − reversed − charged back ± adjustments = SUM(effect_cents)``, and 0 ≤ net ≤ paid.
    A correction records the financial fact; it moves no money (the rail has no refund call, and none is invented).

The chain: ``seq`` is the per-order index, ``prev_hash`` the previous row's ``row_hash``, ``row_hash`` the SHA-256 of
the row's canonical content and ``prev_hash`` — the discipline of ``order_events``. The database verifies each of
them when the row is inserted (core/rls_financial.py), so a forged link is refused, not merely detectable.

Writes are IDEMPOTENT (the existing ``idempotency_keys`` store): a retry with the same ``Idempotency-Key`` returns
the first record and writes nothing. Two concurrent writes on one order: the order row is locked, and the unique
(order, seq) is the backstop — one wins, the other is told to re-read (409 ``order-changed``).

Who may write is NOT decided here: the route's financial engine did (core/financial_context.py) and hands over the
``FinancialContext`` — the authority, the permission used and, for a Staff member, the delegation, which every
record of that use names. The attribution row of the action (``permission_decisions``) is filled by the route BEFORE
this service runs — with the order and the correlation id every record of the action carries — and commits with it.
"""
from __future__ import annotations

import hashlib
import uuid
from typing import Optional

from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from PE.commerce.core import financial_authority as fa
from PE.commerce.core import permissions as perms
from PE.commerce.models.finance import (
    CORRECTION_TYPES, METHOD_CASH, METHOD_RAIL, METHODS, RECORD_ADJUSTMENT, RECORD_CHARGEBACK, RECORD_CORRECTION,
    RECORD_PAYMENT, RECORD_REFUND, RECORD_REVERSAL, RECORD_SETTLEMENT, REASON_MAX, STATE_NONE, STATE_PAID,
    STATE_PARTIALLY_REFUNDED, STATE_REFUNDED, STATE_REVERSED, STATE_SETTLED, FinancialRecord,
)
from PE.commerce.models.operations import ORDER_CANCELLED, ShopOrder
from PE.commerce.services import authorisation, operations, payment_rail
from PE.commerce.services.operations import OperationError

CORRELATION_MAX = 64
# The commission of a shop-order sale: NOT ASSESSED until the Project Owner approves its applicability (owner-decision
# register, "new shop-order commission"). The database refuses a deduction without an assessment (CHECK
# ck_financial_records_commission_status); nothing in the service assesses one.
COMMISSION_NOT_ASSESSED = "not_assessed"
COMMISSION_STATUS = COMMISSION_NOT_ASSESSED
INCREASE, DECREASE = "increase", "decrease"
# ----------------------------- the request an idempotency key stands for (C10 defect 1A) -----------------------------
# A financial Idempotency-Key replays ONLY the identical request. The request is reduced to a canonical form and
# hashed; the hash is stored with the key (idempotency_keys.request_fingerprint, mandatory for every "fin-*" scope by
# CHECK) and compared on every replay — including the replay of a concurrent request that lost the unique (scope, key).
# The scope already binds the key to the actor and the shop (``operations.scope``): a key never replays across
# actors, shops or tenants. Equivalent spellings produce the same fingerprint (amounts as exact integers, currency
# upper-case and defaulted to the order's, an omitted original resolved to the payment, a reversal's omitted amount
# resolved to the payment's, a take-back's direction fixed, a reason whitespace-normalised). The correlation id is
# tracing metadata and is deliberately NOT part of the request.
FINGERPRINT_VERSION = "pe-fin-idem/1"


def _exact_cents(value) -> Optional[str]:
    """An amount in integer cents as its exact canonical string — never through floating point."""
    from decimal import Decimal, InvalidOperation
    if value is None:
        return None
    if isinstance(value, bool) or isinstance(value, float):
        raise OperationError(422, "amount-invalid")          # a float is never a canonical money value
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        raise OperationError(422, "amount-invalid")
    if d != d.to_integral_value():
        raise OperationError(422, "amount-invalid")
    return str(int(d))


def request_fingerprint(operation: str, **fields) -> str:
    """SHA-256 of the canonical JSON of a financial request (sorted keys, no whitespace, every value a string or
    null)."""
    import json
    body = {"v": FINGERPRINT_VERSION, "operation": operation,
            **{k: (None if v is None else str(v)) for k, v in fields.items()}}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _currency(requested: Optional[str], order: ShopOrder) -> str:
    """The currency of the request: the one named (upper-case), else the order's. A request naming another currency
    than its order's is refused — after the replay check, so a REUSED key with another currency is a conflict."""
    return (requested or order.currency or "").strip().upper()


# the permission each kind of record is written under (core/permissions.py)
PERMISSION_OF = {
    (RECORD_PAYMENT, METHOD_CASH): "payments.cash.record", (RECORD_PAYMENT, METHOD_RAIL): "payments.payment.take",
    RECORD_REFUND: "payments.refund.issue", RECORD_REVERSAL: "payments.reversal.issue",
    RECORD_CORRECTION: "payments.correction.record", RECORD_ADJUSTMENT: "payments.adjustment.record",
    RECORD_CHARGEBACK: "payments.chargeback.record",
}


# ----------------------------- the chain -----------------------------

def canonical(r: FinancialRecord) -> str:
    """What ``row_hash`` covers. The database computes the same string (core/rls_financial.py financial_records_guard)."""
    def s(v):
        return "" if v is None else str(v)
    return "|".join([
        str(r.id), str(r.shop_order_id), str(r.seq), r.record_type, s(r.method), s(r.original_record_id),
        s(r.payment_record_id), str(r.amount_cents), str(r.effect_cents), r.currency, s(r.commission_cents),
        s(r.net_to_shop_cents) + ("" if r.commission_status is None else f"|commission_status={r.commission_status}"),
        s(r.rail_ref), s(r.reason), r.actor_user_uuid, r.actor_role, r.permission,
        s(r.delegation_id), r.correlation_id, r.state_before, r.state_after, s(r.prev_hash)])


def row_hash(r: FinancialRecord) -> str:
    return hashlib.sha256(canonical(r).encode("utf-8")).hexdigest()


def chain(db: Session, shop_order_id: str) -> list[FinancialRecord]:
    return db.query(FinancialRecord).filter(FinancialRecord.shop_order_id == shop_order_id).order_by(
        FinancialRecord.seq).all()


def verify_chain(rows: list[FinancialRecord]) -> bool:
    """Every row is what its hash says, and each follows the one before (sequence, hash, state)."""
    previous = None
    for index, r in enumerate(rows):
        if r.seq != index or r.row_hash != row_hash(r):
            return False
        if (previous is None) != (r.prev_hash is None):
            return False
        if previous is not None and (r.prev_hash != previous.row_hash or r.state_before != previous.state_after):
            return False
        if previous is None and r.state_before != STATE_NONE:
            return False
        previous = r
    return True


def state_of(rows: list[FinancialRecord]) -> str:
    return rows[-1].state_after if rows else STATE_NONE


def totals(rows: list[FinancialRecord]) -> dict:
    """The reconciliation of an order: net = paid − refunded − reversed − charged back + adjustments."""
    def amount(*types):
        return sum(int(r.amount_cents) for r in rows if r.record_type in types)
    paid = amount(RECORD_PAYMENT)
    adjustments = sum(int(r.effect_cents) for r in rows if r.record_type in (RECORD_ADJUSTMENT, RECORD_CORRECTION))
    out = {"paid_cents": paid, "refunded_cents": amount(RECORD_REFUND), "reversed_cents": amount(RECORD_REVERSAL),
           "charged_back_cents": amount(RECORD_CHARGEBACK), "adjustments_cents": adjustments,
           "net_cents": sum(int(r.effect_cents) for r in rows)}
    out["reconciles"] = out["net_cents"] == (paid - out["refunded_cents"] - out["reversed_cents"]
                                             - out["charged_back_cents"] + adjustments)
    return out


# ----------------------------- shapes -----------------------------

def record_out(r: FinancialRecord) -> dict:
    return {"id": str(r.id), "shop_order_id": str(r.shop_order_id), "shop_id": str(r.shop_id),
            "business_id": str(r.business_id), "seq": int(r.seq), "record_type": r.record_type, "method": r.method,
            "original_record_id": r.original_record_id, "payment_record_id": r.payment_record_id,
            "amount_cents": int(r.amount_cents), "effect_cents": int(r.effect_cents), "currency": r.currency,
            "commission_cents": r.commission_cents, "net_to_shop_cents": r.net_to_shop_cents,
            "commission_status": r.commission_status,
            "rail_ref": r.rail_ref, "reason": r.reason, "actor_user_uuid": r.actor_user_uuid,
            "actor_role": r.actor_role, "permission": r.permission, "delegation_id": r.delegation_id,
            "correlation_id": r.correlation_id, "state_before": r.state_before, "state_after": r.state_after,
            "classification": r.classification, "prev_hash": r.prev_hash, "row_hash": r.row_hash,
            "created_at": r.created_at}


def financial_out(order: ShopOrder, rows: list[FinancialRecord], *, records: bool = True) -> dict:
    return {"shop_order_id": str(order.id), "shop_id": str(order.shop_id), "currency": order.currency,
            "order_total_cents": int(order.total_cents), "fulfilment_status": order.fulfilment_status,
            "financial_state": state_of(rows), "totals": totals(rows), "chain_verified": verify_chain(rows),
            "records": [record_out(r) for r in rows] if records else None}


def _written(db: Session, order: ShopOrder, record: FinancialRecord, *, replayed: bool) -> dict:
    from PE.commerce.services import shop_receipts
    rows = chain(db, str(order.id))
    settlement = next((r for r in rows if r.record_type == RECORD_SETTLEMENT), None) \
        if record.record_type == RECORD_PAYMENT else None
    receipt = shop_receipts.of_order(db, str(order.id)) if record.record_type == RECORD_PAYMENT else None
    return {"record": record_out(record), "settlement": record_out(settlement) if settlement is not None else None,
            "receipt": shop_receipts.receipt_out(db, receipt, viewer="member") if receipt is not None else None,
            "financial": financial_out(order, rows, records=False), "replayed": replayed}


# ----------------------------- writing -----------------------------

def correlation(value: Optional[str]) -> str:
    """The correlation id of a write: the caller's (``X-Correlation-Id``), or a new one."""
    if value is None or not value.strip():
        return uuid.uuid4().hex
    value = value.strip()
    if len(value) > CORRELATION_MAX or not all(33 <= ord(c) < 127 for c in value):
        raise OperationError(422, "correlation-id-invalid")
    return value


def _order(db: Session, authority, shop_order_id: str, *, lock: bool = False) -> ShopOrder:
    q = db.query(ShopOrder).filter(ShopOrder.id == shop_order_id, ShopOrder.shop_id == authority.shop_id)
    if lock:
        q = q.populate_existing().with_for_update()       # one financial write per order at a time
    order = q.one_or_none()
    if order is None:
        raise OperationError(404, "order-not-found")
    return order


def _append(db: Session, order: ShopOrder, ctx, rows: list[FinancialRecord], *, record_type: str, amount_cents: int,
            effect_cents: int, state_after: str, correlation_id: str, method: Optional[str] = None,
            original: Optional[FinancialRecord] = None, payment: Optional[FinancialRecord] = None,
            commission_cents: Optional[int] = None, net_to_shop_cents: Optional[int] = None,
            commission_status: Optional[str] = None,
            rail_ref: Optional[str] = None, reason: Optional[str] = None) -> FinancialRecord:
    last = rows[-1] if rows else None
    record = FinancialRecord(
        id=str(uuid.uuid4()), business_id=str(order.business_id), shop_id=str(order.shop_id),
        shop_order_id=str(order.id), seq=(last.seq + 1) if last is not None else 0, record_type=record_type,
        method=method, original_record_id=str(original.id) if original is not None else None,
        payment_record_id=str(payment.id) if payment is not None else None, amount_cents=amount_cents,
        effect_cents=effect_cents, currency=order.currency, commission_cents=commission_cents,
        net_to_shop_cents=net_to_shop_cents, commission_status=commission_status, rail_ref=rail_ref, reason=reason,
        actor_user_uuid=ctx.authority.user_uuid, actor_role=ctx.actor_role, permission=ctx.permission,
        delegation_id=ctx.delegation_id, correlation_id=correlation_id,
        state_before=last.state_after if last is not None else STATE_NONE, state_after=state_after,
        prev_hash=last.row_hash if last is not None else None, created_at=fa.now())
    record.row_hash = row_hash(record)
    db.add(record)
    db.flush()                                            # each link is persisted before the next is built
    rows.append(record)
    return record


def _check_writer(ctx, permission: str) -> None:
    """The engine admitted the route's declared permission; a service called for another kind of record refuses."""
    if ctx.permission != permission or ctx.actor_role not in (perms.MANAGER, perms.STAFF) \
            or (ctx.actor_role == perms.STAFF) != (ctx.delegation is not None):
        raise OperationError(403, "permission-denied", permission=permission)


def _commit(db: Session, scope: str, key: str, fingerprint: Optional[str] = None) -> Optional[str]:
    try:
        return operations.commit_or_replay(db, scope, key, fingerprint)
    except IntegrityError:
        db.rollback()
        raise OperationError(409, "order-changed")        # a concurrent financial write on this order won
    except DBAPIError:
        db.rollback()
        raise OperationError(403, "financial-write-refused")      # the database's own judgement


def _replay(db: Session, ctx, record_id: str) -> dict:
    record = db.query(FinancialRecord).filter(FinancialRecord.id == record_id,
                                              FinancialRecord.shop_id == ctx.authority.shop_id).one_or_none()
    if record is None:
        raise OperationError(409, "idempotency-key-reused")
    order = _order(db, ctx.authority, str(record.shop_order_id))
    return _written(db, order, record, replayed=True)


def record_payment(db: Session, ctx, shop_order_id: str, *, method: str, amount_cents: int,
                   idempotency_key: Optional[str], correlation_id: Optional[str] = None,
                   currency: Optional[str] = None) -> dict:
    """The customer's payment of a shop order as the shop received it — and, in the same transaction, the settlement,
    the receipt and its outbox event: the sale is complete, or nothing was written."""
    from PE.commerce.services import financial_delegation, receipt_outbox, shop_receipts
    if method not in METHODS:
        raise OperationError(422, "method-unknown")
    _check_writer(ctx, PERMISSION_OF[(RECORD_PAYMENT, method)])
    key = operations.idempotency_key(idempotency_key)
    scope = operations.scope("fin-payment", ctx.authority.user_uuid, ctx.authority.shop_id)
    amount_text = _exact_cents(amount_cents)
    correlation_id = correlation(correlation_id)
    # the order is locked FIRST and the key checked UNDER the lock: a concurrent identical retry waits here and then
    # replays the committed result instead of meeting "already-paid"; a concurrent mismatched reuse is refused
    order = _order(db, ctx.authority, shop_order_id, lock=True)
    requested_currency = _currency(currency, order)
    fingerprint = request_fingerprint("payment", shop_order_id=str(order.id), amount_cents=amount_text,
                                      currency=requested_currency, method=method)
    first = operations.replayed(db, scope, key, fingerprint)
    if first is not None:
        return _replay(db, ctx, first)
    if requested_currency != order.currency:
        db.rollback()
        raise OperationError(422, "currency-mismatch", order_currency=order.currency)
    rows = chain(db, str(order.id))
    if rows:
        db.rollback()
        raise OperationError(409, "already-paid", financial_state=state_of(rows))
    if order.fulfilment_status == ORDER_CANCELLED:
        db.rollback()
        raise OperationError(409, "order-cancelled")
    if amount_cents != int(order.total_cents):
        db.rollback()
        raise OperationError(422, "amount-mismatch", order_total_cents=int(order.total_cents))
    if ctx.delegation is not None:
        financial_delegation.check_limits(db, ctx.delegation, amount_cents)
    commission = 0                                        # not assessed: no unapproved commission is deducted
    rail_ref = None
    if method == METHOD_RAIL:
        # The rail seam of the legacy settlement (services/payment_rail.py): the inert stub, or a test's fake. A
        # failure writes nothing.
        rail = payment_rail.get_rail()
        obligation = rail.record_obligation(order_id=str(order.id), locked_price_cents=amount_cents,
                                            seller_id=str(order.shop_id))
        # no commission is collected: none is assessed for a shop-order sale (COMMISSION_STATUS)
        if not obligation.ok:
            db.rollback()
            raise OperationError(502, "rail-failed")
        rail_ref = (obligation.ref or "")[:64] or None
    authorisation.consume_approvals_now(db)               # 1B: decision, then approval used, THEN the record
    payment = _append(db, order, ctx, rows, record_type=RECORD_PAYMENT, method=method, amount_cents=amount_cents,
                      effect_cents=amount_cents, state_after=STATE_PAID, correlation_id=correlation_id,
                      rail_ref=rail_ref)
    settlement = _append(db, order, ctx, rows, record_type=RECORD_SETTLEMENT, amount_cents=amount_cents,
                         effect_cents=0, state_after=STATE_SETTLED, correlation_id=correlation_id, original=payment,
                         payment=payment, commission_cents=commission, net_to_shop_cents=amount_cents - commission,
                         commission_status=COMMISSION_STATUS, rail_ref=rail_ref)
    receipt = shop_receipts.issue(db, order, payment, settlement, issued_by=ctx.authority.user_uuid)
    receipt_outbox.enqueue_shop_receipt(db, receipt)      # the SAME transaction as the records and the receipt
    operations.remember(db, scope, key, str(payment.id), 201, fingerprint)
    first = _commit(db, scope, key, fingerprint)
    if first is not None:
        return _replay(db, ctx, first)
    return _written(db, _order(db, ctx.authority, shop_order_id), payment, replayed=False)


def record_correction(db: Session, ctx, shop_order_id: str, *, record_type: str, amount_cents: Optional[int],
                      reason: Optional[str], idempotency_key: Optional[str],
                      original_record_id: Optional[str] = None, direction: str = DECREASE,
                      correlation_id: Optional[str] = None) -> dict:
    """A refund, reversal, correction, chargeback or adjustment: a NEW record linked to the one it corrects."""
    from PE.commerce.services import financial_delegation
    if record_type not in CORRECTION_TYPES:
        raise OperationError(422, "record-type-unknown")
    _check_writer(ctx, PERMISSION_OF[record_type])
    key = operations.idempotency_key(idempotency_key)
    scope = operations.scope(f"fin-{record_type}", ctx.authority.user_uuid, ctx.authority.shop_id)
    amount_text = _exact_cents(amount_cents)
    reason = " ".join((reason or "").split())[:REASON_MAX]
    if direction not in (INCREASE, DECREASE):
        raise OperationError(422, "direction-unknown")
    correlation_id = correlation(correlation_id)
    order = _order(db, ctx.authority, shop_order_id, lock=True)
    rows = chain(db, str(order.id))
    payment = next((r for r in rows if r.record_type == RECORD_PAYMENT), None)
    # the canonical request, resolved under the order lock (C10 defect 1A): an omitted original is the payment; a
    # reversal's omitted amount is the payment's; a take-back always decreases
    resolved_original = str(original_record_id) if original_record_id is not None else (
        str(payment.id) if payment is not None else None)
    resolved_amount = amount_text
    if record_type == RECORD_REVERSAL and resolved_amount is None and payment is not None:
        resolved_amount = str(int(payment.amount_cents))
    resolved_direction = DECREASE if record_type in (RECORD_REFUND, RECORD_REVERSAL, RECORD_CHARGEBACK) else direction
    fingerprint = request_fingerprint(record_type, shop_order_id=str(order.id), original_record_id=resolved_original,
                                      amount_cents=resolved_amount, direction=resolved_direction, reason=reason,
                                      currency=order.currency)
    first = operations.replayed(db, scope, key, fingerprint)
    if first is not None:
        return _replay(db, ctx, first)
    if len(reason) < 3:
        db.rollback()
        raise OperationError(422, "reason-required")
    if payment is None:
        db.rollback()
        raise OperationError(409, "not-paid")
    original = payment if original_record_id is None else next(
        (r for r in rows if str(r.id) == str(original_record_id)), None)
    if original is None:
        db.rollback()
        raise OperationError(404, "original-not-found")   # not a record of this order
    paid, net, current = int(payment.amount_cents), sum(int(r.effect_cents) for r in rows), state_of(rows)

    def refuse(status: int, code: str, **extra):
        db.rollback()
        raise OperationError(status, code, **extra)

    if record_type == RECORD_REVERSAL:
        if current == STATE_REVERSED:
            refuse(409, "already-reversed")
        if net != paid or str(original.id) != str(payment.id):
            refuse(409, "reversal-needs-untouched-payment", net_cents=net)
        if amount_cents is not None and amount_cents != paid:
            refuse(422, "amount-mismatch", payment_cents=paid)
        amount, effect = paid, -paid
    elif record_type in (RECORD_REFUND, RECORD_CHARGEBACK):
        if record_type == RECORD_CHARGEBACK and payment.method != METHOD_RAIL:
            refuse(409, "chargeback-needs-rail-payment")
        if original.record_type != RECORD_PAYMENT:
            refuse(422, "original-must-be-the-payment")
        if amount_cents is None or amount_cents < 1:
            refuse(422, "amount-invalid")
        if current == STATE_REVERSED or amount_cents > net:
            refuse(409, "exceeds-net", net_cents=net)
        amount, effect = amount_cents, -amount_cents
    else:                                                 # correction, adjustment: signed
        minimum = 0 if record_type == RECORD_CORRECTION else 1
        if amount_cents is None or amount_cents < minimum:
            refuse(422, "amount-invalid")
        amount = amount_cents
        effect = amount_cents if direction == INCREASE else -amount_cents
        if current == STATE_REVERSED and effect != 0:
            refuse(409, "reversed")
        if net + effect < 0 or net + effect > paid:
            refuse(409, "exceeds-net" if effect < 0 else "exceeds-payment", net_cents=net, payment_cents=paid)
    if ctx.delegation is not None:
        financial_delegation.check_limits(db, ctx.delegation, amount)
    new_net = net + effect
    if record_type == RECORD_REVERSAL:
        after = STATE_REVERSED
    elif effect == 0:
        after = current
    else:
        after = STATE_SETTLED if new_net == paid else STATE_REFUNDED if new_net == 0 else STATE_PARTIALLY_REFUNDED
    authorisation.consume_approvals_now(db)               # 1B: decision, then approval used, THEN the record
    record = _append(db, order, ctx, rows, record_type=record_type, amount_cents=amount, effect_cents=effect,
                     state_after=after, correlation_id=correlation_id, original=original, payment=payment,
                     reason=reason)
    operations.remember(db, scope, key, str(record.id), 201, fingerprint)
    first = _commit(db, scope, key, fingerprint)
    if first is not None:
        return _replay(db, ctx, first)
    return _written(db, _order(db, ctx.authority, shop_order_id), record, replayed=False)


# ----------------------------- reading -----------------------------

def order_financial(db: Session, authority, shop_order_id: str) -> dict:
    """GET /shops/{shop_id}/shop-orders/{id}/financial — the financial state, reconciliation and chain of an order."""
    order = _order(db, authority, shop_order_id)
    return financial_out(order, chain(db, str(order.id)))


def shop_records(db: Session, authority, *, record_type: Optional[str] = None, limit: int = 20,
                 cursor: Optional[str] = None) -> tuple[list[dict], Optional[str]]:
    """The shop's financial records, newest first (keyset: created_at, id)."""
    from sqlalchemy import tuple_
    q = db.query(FinancialRecord).filter(FinancialRecord.shop_id == authority.shop_id)
    if record_type is not None:
        if record_type not in (RECORD_PAYMENT, RECORD_SETTLEMENT) + CORRECTION_TYPES:
            raise OperationError(422, "record-type-unknown")
        q = q.filter(FinancialRecord.record_type == record_type)
    anchor = operations.decode_cursor(cursor, 2)
    if anchor is not None:
        from datetime import datetime
        try:
            at = datetime.fromisoformat(anchor[0])
        except ValueError:
            raise OperationError(422, "cursor-invalid")
        q = q.filter(tuple_(FinancialRecord.created_at, FinancialRecord.id) < (at, anchor[1]))
    rows = q.order_by(FinancialRecord.created_at.desc(), FinancialRecord.id.desc()).limit(limit + 1).all()
    page = rows[:limit]
    next_cursor = operations.encode_cursor(page[-1].created_at.isoformat(), page[-1].id) \
        if len(rows) > limit and page else None
    return [record_out(r) for r in page], next_cursor


def my_order_financial(db: Session, user_uuid: str, shop_order_id: str) -> dict:
    """The CUSTOMER's view of its own order's money: the state, what it paid, what came back — never who at the shop
    acted, why, under which delegation, nor the shop's commission."""
    order = db.query(ShopOrder).filter(ShopOrder.id == shop_order_id, ShopOrder.buyer_uuid == user_uuid).one_or_none()
    if order is None:
        raise OperationError(404, "order-not-found")
    rows = chain(db, str(order.id))
    t = totals(rows)
    return {"shop_order_id": str(order.id), "currency": order.currency, "order_total_cents": int(order.total_cents),
            "financial_state": state_of(rows), "paid_cents": t["paid_cents"],
            "returned_cents": t["paid_cents"] - t["net_cents"], "net_cents": t["net_cents"],
            "records": [{"record_type": r.record_type, "amount_cents": int(r.amount_cents), "currency": r.currency,
                         "at": r.created_at} for r in rows if r.record_type != RECORD_SETTLEMENT]}
