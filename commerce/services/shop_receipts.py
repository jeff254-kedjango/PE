"""The receipt of a completed shop-order sale (M10 / WP-C10, F-26, F-33, F-39).

Issued by the service that records the payment, in the SAME transaction as the payment and settlement records
(services/financial_records.py) — never by a client call: a receipt exists iff the sale was settled. One per order
(UNIQUE), a frozen snapshot of the parties, the lines and the money split; bound to the order's financial chain
(``chain_tip_hash`` = the settlement record's ``row_hash``) and hashed (``receipt_hash``). Never updated: a refund
does not change a receipt — it is a linked financial record, and the receipt's read model shows the order's current
financial state beside the unchanged receipt.

NOT A TAX INVOICE. Every representation of a receipt — the API payload of a shop receipt and of a legacy receipt
(schemas/receipt.py), and the rendered text — states ``NOT A TAX INVOICE`` (``tax_notice``), ``tax_invoice: false``
and ``document_type: customer_receipt``. A receipt may be LINKED to a statutory invoice reference
(``statutory_invoice``; models/finance.py ReceiptStatutoryReference, services/etims.py); none exists while eTIMS is
disabled. Whether, when and how eTIMS applies is OD-34: no legal or tax rule is encoded here.

What a CUSTOMER sees of its own receipt: the shop, the lines, what it paid and how, the hashes, the label. Not the
shop's commission or net, nor who at the shop took the payment — those are the shop's confidential records.
"""
from __future__ import annotations

import hashlib
import json
from typing import Optional

from sqlalchemy import tuple_
from sqlalchemy.orm import Session

from PE.commerce.models.finance import (
    RECEIPT_KIND_ORDER, RECEIPT_KIND_SHOP_ORDER, FinancialRecord, ReceiptStatutoryReference, ShopReceipt,
)
from PE.commerce.models.operations import ShopOrder, ShopOrderLine
from PE.commerce.models.seller import Shop
from PE.commerce.services import operations
from PE.commerce.services.operations import OperationError

TAX_NOTICE = "NOT A TAX INVOICE"
DOCUMENT_TYPE = "customer_receipt"


def tax_fields(db: Optional[Session], receipt_kind: str, receipt_id: str) -> dict:
    """The fields every receipt payload carries (shop receipts and legacy receipts alike)."""
    return {"document_type": DOCUMENT_TYPE, "tax_invoice": False, "tax_notice": TAX_NOTICE,
            "statutory_invoice": statutory_reference(db, receipt_kind, receipt_id) if db is not None else None}


def statutory_reference(db: Session, receipt_kind: str, receipt_id: str) -> Optional[dict]:
    row = db.query(ReceiptStatutoryReference).filter(
        ReceiptStatutoryReference.receipt_kind == receipt_kind,
        ReceiptStatutoryReference.receipt_id == receipt_id).order_by(ReceiptStatutoryReference.recorded_at).first()
    return None if row is None else {"scheme": row.scheme, "reference": row.reference, "recorded_at": row.recorded_at}


def _hash(r: ShopReceipt) -> str:
    canonical = "|".join([str(r.id), str(r.shop_order_id), str(r.shop_id), r.buyer_uuid, r.lines, r.currency,
                          str(r.gross_cents), str(r.commission_cents), str(r.net_to_shop_cents)
                          + ("" if r.commission_status is None else f"|commission_status={r.commission_status}"),
                          r.payment_method, r.rail_ref or "", r.chain_tip_hash])
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def of_order(db: Session, shop_order_id: str) -> Optional[ShopReceipt]:
    return db.query(ShopReceipt).filter(ShopReceipt.shop_order_id == shop_order_id).one_or_none()


def issue(db: Session, order: ShopOrder, payment: FinancialRecord, settlement: FinancialRecord, *,
          issued_by: str) -> ShopReceipt:
    """Add the receipt of a freshly settled order to the caller's transaction (flushed, not committed). Idempotent:
    an existing receipt is returned unchanged; UNIQUE(shop_order_id) is the backstop."""
    import uuid

    from PE.commerce.core import financial_authority as fa
    existing = of_order(db, str(order.id))
    if existing is not None:
        return existing
    lines = [{"title": l.title, "variant_name": l.variant_name, "quantity": int(l.quantity),
              "list_price_cents": int(l.list_price_cents), "unit_price_cents": int(l.unit_price_cents),
              "line_total_cents": int(l.line_total_cents)}
             for l in db.query(ShopOrderLine).filter(ShopOrderLine.order_id == order.id).order_by(
                 ShopOrderLine.position, ShopOrderLine.id).all()]
    receipt = ShopReceipt(
        id=str(uuid.uuid4()), shop_order_id=str(order.id), business_id=str(order.business_id),
        shop_id=str(order.shop_id), buyer_uuid=order.buyer_uuid, payment_record_id=str(payment.id),
        settlement_record_id=str(settlement.id), issued_by=issued_by,
        shop_name=(db.query(Shop.name).filter(Shop.id == order.shop_id).scalar() or "")[:255],
        currency=order.currency, lines=json.dumps(lines, sort_keys=True), line_count=len(lines),
        subtotal_cents=int(order.subtotal_cents), discount_cents=int(order.discount_cents),
        gross_cents=int(settlement.amount_cents), commission_cents=int(settlement.commission_cents),
        net_to_shop_cents=int(settlement.net_to_shop_cents), commission_status=settlement.commission_status,
        payment_method=payment.method,
        rail_ref=payment.rail_ref, chain_tip_hash=settlement.row_hash, issued_at=fa.now())
    receipt.receipt_hash = _hash(receipt)
    db.add(receipt)
    db.flush()
    return receipt


def verify(receipt: ShopReceipt) -> bool:
    return receipt.receipt_hash == _hash(receipt)


# ----------------------------- shapes -----------------------------

def receipt_out(db: Session, r: ShopReceipt, *, viewer: str) -> dict:
    """``viewer``: 'customer' (the buyer) or 'member' (the shop's side, admitted by the permission engine)."""
    from PE.commerce.services import financial_records, receipt_outbox
    rows = financial_records.chain(db, str(r.shop_order_id))
    t = financial_records.totals(rows)
    body = {"id": str(r.id), "shop_order_id": str(r.shop_order_id), "shop_id": str(r.shop_id),
            "shop_name": r.shop_name, "currency": r.currency, "lines": json.loads(r.lines),
            "line_count": int(r.line_count), "subtotal_cents": int(r.subtotal_cents),
            "discount_cents": int(r.discount_cents), "total_paid_cents": int(r.gross_cents),
            "payment_method": r.payment_method, "issued_at": r.issued_at, "chain_tip_hash": r.chain_tip_hash,
            "receipt_hash": r.receipt_hash, "financial_state": financial_records.state_of(rows),
            "returned_cents": t["paid_cents"] - t["net_cents"],
            **tax_fields(db, RECEIPT_KIND_SHOP_ORDER, str(r.id)),
            "commission_status": None,
            "buyer_uuid": None, "commission_cents": None, "net_to_shop_cents": None, "rail_ref": None,
            "issued_by": None, "payment_record_id": None, "settlement_record_id": None, "delivery": None}
    if viewer == "member":
        # whether a commission was assessed (never a policy claim: 'not_assessed' while the Owner has approved none
        # for shop-order sales — services/financial_records.py COMMISSION_STATUS); the shop's side only
        body.update(buyer_uuid=r.buyer_uuid, commission_cents=int(r.commission_cents),
                    commission_status=r.commission_status,
                    net_to_shop_cents=int(r.net_to_shop_cents), rail_ref=r.rail_ref, issued_by=r.issued_by,
                    payment_record_id=str(r.payment_record_id), settlement_record_id=str(r.settlement_record_id),
                    delivery=receipt_outbox.status_of_receipt(db, RECEIPT_KIND_SHOP_ORDER, str(r.id)))
    return body


def render_text(body: dict) -> str:
    """The plain-text form of a receipt payload (a shop receipt's ``receipt_out`` for the customer). The label is
    its first and its last line."""
    def money(cents) -> str:
        return f"{body['currency']} {int(cents) / 100:,.2f}"
    out = [TAX_NOTICE, "", f"Receipt {body['id']}", body["shop_name"], f"Issued {body['issued_at'].isoformat()}",
           f"Order {body['shop_order_id']}", ""]
    for line in body["lines"]:
        name = line["title"] + (f" ({line['variant_name']})" if line.get("variant_name") else "")
        out.append(f"{line['quantity']} x {name}  {money(line['line_total_cents'])}")
    out += ["", f"Subtotal  {money(body['subtotal_cents'])}", f"Discount  {money(body['discount_cents'])}",
            f"Paid ({body['payment_method']})  {money(body['total_paid_cents'])}"]
    if body.get("returned_cents"):
        out.append(f"Returned since  {money(body['returned_cents'])}")
    if body.get("statutory_invoice"):
        out.append(f"Statutory invoice reference ({body['statutory_invoice']['scheme']}): "
                   f"{body['statutory_invoice']['reference']}")
    out += [f"Receipt hash {body['receipt_hash']}", "",
            "This customer receipt is not a tax invoice.", TAX_NOTICE]
    return "\n".join(out) + "\n"


# ----------------------------- reads -----------------------------

def _page(q, limit: int, cursor: Optional[str]):
    anchor = operations.decode_cursor(cursor, 2)
    if anchor is not None:
        from datetime import datetime
        try:
            at = datetime.fromisoformat(anchor[0])
        except ValueError:
            raise OperationError(422, "cursor-invalid")
        q = q.filter(tuple_(ShopReceipt.issued_at, ShopReceipt.id) < (at, anchor[1]))
    rows = q.order_by(ShopReceipt.issued_at.desc(), ShopReceipt.id.desc()).limit(limit + 1).all()
    page = rows[:limit]
    return page, (operations.encode_cursor(page[-1].issued_at.isoformat(), page[-1].id)
                  if len(rows) > limit and page else None)


def mine(db: Session, user_uuid: str, *, limit: int = 20, cursor: Optional[str] = None):
    rows, next_cursor = _page(db.query(ShopReceipt).filter(ShopReceipt.buyer_uuid == user_uuid), limit, cursor)
    return [receipt_out(db, r, viewer="customer") for r in rows], next_cursor


def my_receipt(db: Session, user_uuid: str, receipt_id: str) -> dict:
    r = db.query(ShopReceipt).filter(ShopReceipt.id == receipt_id, ShopReceipt.buyer_uuid == user_uuid).one_or_none()
    if r is None:
        raise OperationError(404, "receipt-not-found")
    return receipt_out(db, r, viewer="customer")


def my_order_receipt(db: Session, user_uuid: str, shop_order_id: str) -> dict:
    r = db.query(ShopReceipt).filter(ShopReceipt.shop_order_id == shop_order_id,
                                     ShopReceipt.buyer_uuid == user_uuid).one_or_none()
    if r is None:
        raise OperationError(404, "receipt-not-found")
    return receipt_out(db, r, viewer="customer")


def shop_page(db: Session, authority, *, limit: int = 20, cursor: Optional[str] = None):
    rows, next_cursor = _page(db.query(ShopReceipt).filter(ShopReceipt.shop_id == authority.shop_id), limit, cursor)
    return [receipt_out(db, r, viewer="member") for r in rows], next_cursor


def shop_receipt(db: Session, authority, receipt_id: str) -> dict:
    r = db.query(ShopReceipt).filter(ShopReceipt.id == receipt_id,
                                     ShopReceipt.shop_id == authority.shop_id).one_or_none()
    if r is None:
        raise OperationError(404, "receipt-not-found")
    return receipt_out(db, r, viewer="member")


__all__ = ["TAX_NOTICE", "DOCUMENT_TYPE", "RECEIPT_KIND_ORDER", "RECEIPT_KIND_SHOP_ORDER", "tax_fields", "issue",
           "of_order", "verify", "receipt_out", "render_text", "mine", "my_receipt", "my_order_receipt", "shop_page",
           "shop_receipt", "statutory_reference"]
