"""Orders to money (M10 / WP-C10): the financial meaning of a shop order.

An M9 shop order (models/operations.py) is a FULFILMENT aggregate: it is not money. This module adds what makes a
sale a financial fact — beside the order, never inside it: ``shop_orders`` gains no column, and its fulfilment machine
knows nothing of payment. The two machines stay distinct: an order can be collected and unpaid, or paid and not yet
prepared.

  financial_records        every financial fact of a shop order, ONE ROW EACH, APPEND-ONLY and HASH-CHAINED per order
                           (``seq``, ``prev_hash``, ``row_hash`` — the discipline of ``order_events``):
                             payment      the customer's payment as the shop received it (``method``: cash | rail)
                             settlement   the settled split of that payment (gross, commission, net to the shop)
                             refund | reversal | correction | chargeback | adjustment
                                          a CORRECTION: a NEW row that references the record it corrects
                                          (``original_record_id``) and the payment it belongs to
                                          (``payment_record_id``). The original is never updated or deleted.
                           Every row carries the actor (person and role), the business and shop, the time, the amount
                           and currency, the reason, the order, the payment and a correlation id. ``effect_cents`` is
                           the signed effect on what the shop holds for the order, so that
                           net = SUM(effect_cents) = original − refunds … at any moment. ``state_before`` /
                           ``state_after`` are the financial-state transition the row made (the durable record of
                           the PAYMENT state machine — see FINANCIAL_STATES).
  financial_delegations    a Manager lends a bounded part of its own financial authority to ONE Staff member: business
                           and shop, the exact actions, start and expiry, the reason. APPEND-ONLY: a grant is never
                           edited; it ends by its expiry or by …
  financial_delegation_revocations   … ONE revocation row (who, when, why). APPEND-ONLY.
                           Every use of a grant is the financial record it produced (``financial_records.
                           delegation_id``).
  shop_receipts            the receipt of a completed shop-order sale: one per order, a frozen snapshot (parties,
                           lines, money split), bound to the order's financial chain (``chain_tip_hash``) and hashed.
                           APPEND-ONLY. NOT A TAX INVOICE (services/shop_receipts.py; OD-34).
  receipt_outbox           the TRANSACTIONAL OUTBOX: one ``commerce.receipt.issued`` event per receipt, written in the
                           transaction that wrote the receipt (and, for a shop order, its financial records).
                           APPEND-ONLY: the delivery state is not a column, it is …
  receipt_delivery_attempts   … one row per delivery attempt and channel: status, failure code, when. APPEND-ONLY.
  receipt_statutory_references   the link from a receipt to a statutory (tax) invoice reference, should one ever
                           exist (OD-34). APPEND-ONLY. Nothing writes it while eTIMS is disabled — the only
                           configuration there is.

Classification (plan 15 §8 item 7; privacy policy "confidential financial information"): financial records and
delegation grants are CONFIDENTIAL. The class is recorded on the row (``classification``, fixed by a CHECK) and in
core/rls_financial.py CLASSIFICATION; who reaches them is core/rls_financial.py.

Identity, as everywhere in Commerce: ``business_id`` is the business, ``shop_id`` one shop location of it; every
``*_user_uuid`` / ``*_by`` is a Weespas subject (the verified token ``sub``) — never a foreign key, never a credential.
Money is integer cents. The legacy single-listing ``orders`` / ``receipts`` (models/order.py, models/receipt.py) are
unchanged.
"""
from __future__ import annotations

import uuid

from sqlalchemy import (
    CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint,
)
from sqlalchemy.sql import func

from PE.commerce.core.database import Base, utcnow


def _id() -> str:
    return str(uuid.uuid4())


CLASS_CONFIDENTIAL = "confidential"
REASON_MAX = 300

# ----------------------------- record types -----------------------------
RECORD_PAYMENT, RECORD_SETTLEMENT = "payment", "settlement"
RECORD_REFUND, RECORD_REVERSAL, RECORD_CORRECTION, RECORD_CHARGEBACK, RECORD_ADJUSTMENT = (
    "refund", "reversal", "correction", "chargeback", "adjustment")
CORRECTION_TYPES = (RECORD_REFUND, RECORD_REVERSAL, RECORD_CORRECTION, RECORD_CHARGEBACK, RECORD_ADJUSTMENT)
RECORD_TYPES = (RECORD_PAYMENT, RECORD_SETTLEMENT) + CORRECTION_TYPES

METHOD_CASH, METHOD_RAIL = "cash", "rail"
METHODS = (METHOD_CASH, METHOD_RAIL)

# ----------------------------- the PAYMENT state machine of a shop order -----------------------------
# Derived from the chain (the ``state_after`` of its last row; no row = ``none``) — never stored on the order, and
# never a fulfilment state. services/financial_records.py owns the transitions.
STATE_NONE, STATE_PAID, STATE_SETTLED = "none", "paid", "settled"
STATE_PARTIALLY_REFUNDED, STATE_REFUNDED, STATE_REVERSED = "partially_refunded", "refunded", "reversed"
FINANCIAL_STATES = (STATE_NONE, STATE_PAID, STATE_SETTLED, STATE_PARTIALLY_REFUNDED, STATE_REFUNDED, STATE_REVERSED)

ACTOR_ROLES = ("manager", "staff")          # the Owner reads and writes none (plan 15 §14.3)


class FinancialRecord(Base):
    __tablename__ = "financial_records"

    id = Column(String, primary_key=True, default=_id)
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False, index=True)
    shop_id = Column(String, ForeignKey("shops.id"), nullable=False, index=True)
    shop_order_id = Column(String, ForeignKey("shop_orders.id"), nullable=False, index=True)
    seq = Column(Integer, nullable=False)                        # per-order: 0, 1, 2, …

    record_type = Column(String(16), nullable=False)
    method = Column(String(8), nullable=True)                    # a payment: cash | rail
    # a correction: the record it corrects, and the payment the correction belongs to (both of this order)
    original_record_id = Column(String, ForeignKey("financial_records.id"), nullable=True, index=True)
    payment_record_id = Column(String, ForeignKey("financial_records.id"), nullable=True, index=True)

    amount_cents = Column(Integer, nullable=False)               # the magnitude, never negative
    effect_cents = Column(Integer, nullable=False)               # signed: what the row adds to the order's net
    currency = Column(String(3), nullable=False)
    commission_cents = Column(Integer, nullable=True)            # a settlement: the split of the gross
    net_to_shop_cents = Column(Integer, nullable=True)
    # a settlement: whether a commission was ASSESSED. The Owner has not approved a commission for shop-order sales
    # (the legacy single-listing 3 % is not inherited): every settlement is 'not_assessed' — commission 0, the shop's
    # net the gross — until an Owner decision says otherwise (services/financial_records.py COMMISSION_STATUS).
    commission_status = Column(String(16), nullable=True)
    rail_ref = Column(String(64), nullable=True)

    reason = Column(String(REASON_MAX), nullable=True)           # mandatory for every correction
    actor_user_uuid = Column(String, nullable=False, index=True)
    actor_role = Column(String(12), nullable=False)              # manager | staff
    permission = Column(String(80), nullable=False)              # the permission the action used
    # a Staff member acts under a delegation, and only under one: the use → its record
    delegation_id = Column(String, ForeignKey("financial_delegations.id"), nullable=True, index=True)
    correlation_id = Column(String(64), nullable=False, index=True)

    state_before = Column(String(20), nullable=False)
    state_after = Column(String(20), nullable=False)
    classification = Column(String(16), nullable=False, default=CLASS_CONFIDENTIAL,
                            server_default=CLASS_CONFIDENTIAL)

    prev_hash = Column(String(64), nullable=True)                # the previous row of this order's chain
    row_hash = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("shop_order_id", "seq", name="uq_financial_records_order_seq"),
        UniqueConstraint("row_hash", name="uq_financial_records_row_hash"),
        CheckConstraint("record_type IN ('payment', 'settlement', 'refund', 'reversal', 'correction', 'chargeback', "
                        "'adjustment')", name="ck_financial_records_type"),
        CheckConstraint("amount_cents >= 0 AND abs(effect_cents) <= amount_cents AND seq >= 0",
                        name="ck_financial_records_amount"),
        CheckConstraint("(record_type = 'payment' AND method IN ('cash', 'rail') AND original_record_id IS NULL "
                        "AND payment_record_id IS NULL AND amount_cents > 0 AND effect_cents = amount_cents) "
                        "OR (record_type <> 'payment' AND method IS NULL AND original_record_id IS NOT NULL "
                        "AND payment_record_id IS NOT NULL)", name="ck_financial_records_links"),
        CheckConstraint("(record_type = 'settlement' AND effect_cents = 0 AND commission_cents IS NOT NULL "
                        "AND net_to_shop_cents IS NOT NULL AND commission_cents >= 0 "
                        "AND net_to_shop_cents = amount_cents - commission_cents) "
                        "OR (record_type <> 'settlement' AND commission_cents IS NULL AND net_to_shop_cents IS NULL)",
                        name="ck_financial_records_settlement"),
        # no commission is deducted unless one was assessed — and none is, while the Owner has approved none
        CheckConstraint("(record_type = 'settlement' AND commission_status IS NOT NULL "
                        "AND commission_status IN ('not_assessed', 'assessed') "
                        "AND (commission_status = 'assessed' OR commission_cents = 0)) "
                        "OR (record_type <> 'settlement' AND commission_status IS NULL)",
                        name="ck_financial_records_commission_status"),
        # a correction says why; a refund, a reversal and a chargeback take money back
        CheckConstraint("record_type IN ('payment', 'settlement') OR (reason IS NOT NULL AND length(reason) >= 3)",
                        name="ck_financial_records_reason"),
        CheckConstraint("record_type NOT IN ('refund', 'reversal', 'chargeback') "
                        "OR (amount_cents > 0 AND effect_cents = -amount_cents)",
                        name="ck_financial_records_take_back"),
        CheckConstraint("actor_role IN ('manager', 'staff') AND ((actor_role = 'staff' AND delegation_id IS NOT NULL) "
                        "OR (actor_role = 'manager' AND delegation_id IS NULL))", name="ck_financial_records_actor"),
        CheckConstraint("classification = 'confidential'", name="ck_financial_records_class"),
        CheckConstraint("(seq = 0 AND prev_hash IS NULL) OR (seq > 0 AND prev_hash IS NOT NULL)",
                        name="ck_financial_records_chain"),
        Index("ix_financial_records_shop_created", "shop_id", "created_at"),
    )


class FinancialDelegation(Base):
    __tablename__ = "financial_delegations"

    id = Column(String, primary_key=True, default=_id)
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False, index=True)
    shop_id = Column(String, ForeignKey("shops.id"), nullable=False, index=True)
    granted_by = Column(String, nullable=False, index=True)                  # the granting Manager
    granter_membership_id = Column(String, ForeignKey("memberships.id"), nullable=False, index=True)
    staff_user_uuid = Column(String, nullable=False, index=True)             # the Staff recipient
    staff_membership_id = Column(String, ForeignKey("memberships.id"), nullable=False, index=True)
    # the EXACT actions lent: a JSON array of permission keys, sorted, each one delegable (core/permissions.py)
    actions = Column(Text, nullable=False)
    starts_at = Column(DateTime(timezone=True), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    reason = Column(String(REASON_MAX), nullable=False)
    # OD-31 (open): caps, transaction limits, shifts, extra approvals. NULL unless the mechanism is switched on
    # (core/config.py financial_delegation_limits_enabled — off; no value exists anywhere).
    limits = Column(Text, nullable=True)
    classification = Column(String(16), nullable=False, default=CLASS_CONFIDENTIAL,
                            server_default=CLASS_CONFIDENTIAL)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())

    __table_args__ = (
        CheckConstraint("expires_at > starts_at", name="ck_financial_delegations_window"),
        CheckConstraint("staff_user_uuid <> granted_by", name="ck_financial_delegations_not_self"),
        CheckConstraint("length(reason) >= 3", name="ck_financial_delegations_reason"),
        CheckConstraint("classification = 'confidential'", name="ck_financial_delegations_class"),
        Index("ix_financial_delegations_shop_staff", "shop_id", "staff_user_uuid"),
    )


REVOCATION_BY_PERSON, REVOCATION_MEMBERSHIP_ENDED = "revoked", "membership_ended"


class FinancialDelegationRevocation(Base):
    __tablename__ = "financial_delegation_revocations"

    id = Column(String, primary_key=True, default=_id)
    delegation_id = Column(String, ForeignKey("financial_delegations.id"), nullable=False)
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False)
    shop_id = Column(String, ForeignKey("shops.id"), nullable=False)
    revoked_by = Column(String, nullable=False)
    revoked_role = Column(String(12), nullable=False)            # owner | manager
    cause = Column(String(20), nullable=False, default=REVOCATION_BY_PERSON, server_default=REVOCATION_BY_PERSON)
    reason = Column(String(REASON_MAX), nullable=False)
    revoked_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("delegation_id", name="uq_financial_delegation_revocations_once"),      # revoked once
        CheckConstraint("revoked_role IN ('owner', 'manager')", name="ck_financial_delegation_revocations_role"),
        CheckConstraint("cause IN ('revoked', 'membership_ended')", name="ck_financial_delegation_revocations_cause"),
        CheckConstraint("length(reason) >= 3", name="ck_financial_delegation_revocations_reason"),
    )


class ShopReceipt(Base):
    """The receipt of a completed shop-order sale. One per order; a snapshot; never updated."""
    __tablename__ = "shop_receipts"

    id = Column(String, primary_key=True, default=_id)
    shop_order_id = Column(String, ForeignKey("shop_orders.id"), nullable=False)
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False)
    shop_id = Column(String, ForeignKey("shops.id"), nullable=False, index=True)
    buyer_uuid = Column(String, nullable=False, index=True)
    payment_record_id = Column(String, ForeignKey("financial_records.id"), nullable=False)
    settlement_record_id = Column(String, ForeignKey("financial_records.id"), nullable=False)
    issued_by = Column(String, nullable=False)                   # the person whose action completed the sale

    shop_name = Column(String(255), nullable=False)              # frozen at issue
    currency = Column(String(3), nullable=False)
    lines = Column(Text, nullable=False)                         # JSON: the order's price snapshot, frozen
    line_count = Column(Integer, nullable=False)
    subtotal_cents = Column(Integer, nullable=False)
    discount_cents = Column(Integer, nullable=False)
    gross_cents = Column(Integer, nullable=False)                # what the customer paid = the order total
    commission_cents = Column(Integer, nullable=False)
    net_to_shop_cents = Column(Integer, nullable=False)
    # whether the settlement's commission was assessed (copied from it; 'not_assessed' for every shop-order sale while
    # the Owner has approved no commission). NULL only on a receipt issued before this column existed (an upgraded
    # database: the receipt is append-only and is not rewritten; the CHECK binds every NEW receipt).
    commission_status = Column(String(16), nullable=True)
    payment_method = Column(String(8), nullable=False)
    rail_ref = Column(String(64), nullable=True)

    chain_tip_hash = Column(String(64), nullable=False)          # row_hash of the settlement record
    receipt_hash = Column(String(64), nullable=False)
    issued_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("shop_order_id", name="uq_shop_receipts_order"),
        UniqueConstraint("receipt_hash", name="uq_shop_receipts_hash"),
        CheckConstraint("gross_cents > 0 AND commission_cents >= 0 AND net_to_shop_cents = gross_cents - "
                        "commission_cents AND line_count >= 1", name="ck_shop_receipts_money"),
        CheckConstraint("commission_status IS NOT NULL AND commission_status IN ('not_assessed', 'assessed') "
                        "AND (commission_status = 'assessed' OR commission_cents = 0)",
                        name="ck_shop_receipts_commission_status"),
        Index("ix_shop_receipts_buyer_issued", "buyer_uuid", "issued_at"),
        Index("ix_shop_receipts_shop_issued", "shop_id", "issued_at"),
    )


# ----------------------------- the transactional outbox (IC-6) -----------------------------
EVENT_RECEIPT_ISSUED = "commerce.receipt.issued"
RECEIPT_KIND_SHOP_ORDER, RECEIPT_KIND_ORDER = "shop_order", "order"        # shop_receipts | the legacy receipts
RECEIPT_KINDS = (RECEIPT_KIND_SHOP_ORDER, RECEIPT_KIND_ORDER)


class ReceiptOutbox(Base):
    """One event per receipt, written with it. ``id`` is the event id AND the idempotency key of its delivery: it is
    derived from the receipt (services/receipt_outbox.py ``event_id``), so a receipt cannot have two events."""
    __tablename__ = "receipt_outbox"

    id = Column(String(64), primary_key=True)
    event_type = Column(String(40), nullable=False, default=EVENT_RECEIPT_ISSUED, server_default=EVENT_RECEIPT_ISSUED)
    receipt_kind = Column(String(12), nullable=False)
    receipt_id = Column(String, nullable=False)
    recipient_user_uuid = Column(String, nullable=False, index=True)
    # what the consumer needs to file the notification — and nothing of the sale's amount, items or payment
    payload = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now(), index=True)

    __table_args__ = (
        UniqueConstraint("receipt_kind", "receipt_id", name="uq_receipt_outbox_receipt"),
        CheckConstraint("event_type = 'commerce.receipt.issued'", name="ck_receipt_outbox_event"),
        CheckConstraint("receipt_kind IN ('shop_order', 'order')", name="ck_receipt_outbox_kind"),
    )


CHANNEL_IN_APP, CHANNEL_PUSH, CHANNEL_SMS, CHANNEL_WHATSAPP = "in_app", "push", "sms", "whatsapp"
CHANNELS = (CHANNEL_IN_APP, CHANNEL_PUSH, CHANNEL_SMS, CHANNEL_WHATSAPP)
# the transport itself (no channel was reached: the consumer did not answer, or refused)
CHANNEL_TRANSPORT = "transport"

ATTEMPT_DELIVERED, ATTEMPT_DUPLICATE, ATTEMPT_FAILED = "delivered", "duplicate", "failed"
ATTEMPT_DISABLED, ATTEMPT_NO_CONSENT, ATTEMPT_NOT_ATTEMPTED = "disabled", "no_consent", "not_attempted"
ATTEMPT_STATUSES = (ATTEMPT_DELIVERED, ATTEMPT_DUPLICATE, ATTEMPT_FAILED, ATTEMPT_DISABLED, ATTEMPT_NO_CONSENT,
                    ATTEMPT_NOT_ATTEMPTED)


class ReceiptDeliveryAttempt(Base):
    """The status of one channel in one delivery attempt of one event — the per-channel status and failure record."""
    __tablename__ = "receipt_delivery_attempts"

    id = Column(String, primary_key=True, default=_id)
    outbox_id = Column(String(64), ForeignKey("receipt_outbox.id"), nullable=False, index=True)
    attempt = Column(Integer, nullable=False)                    # 1, 2, … per event
    channel = Column(String(12), nullable=False)
    status = Column(String(16), nullable=False)
    failure_code = Column(String(60), nullable=True)             # a fixed word; never a message body or a credential
    attempted_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("outbox_id", "attempt", "channel", name="uq_receipt_delivery_attempts_once"),
        CheckConstraint("attempt >= 1", name="ck_receipt_delivery_attempts_attempt"),
        CheckConstraint("channel IN ('in_app', 'push', 'sms', 'whatsapp', 'transport')",
                        name="ck_receipt_delivery_attempts_channel"),
        CheckConstraint("status IN ('delivered', 'duplicate', 'failed', 'disabled', 'no_consent', 'not_attempted')",
                        name="ck_receipt_delivery_attempts_status"),
        CheckConstraint("(status = 'failed') = (failure_code IS NOT NULL)",
                        name="ck_receipt_delivery_attempts_failure"),
    )


class ReceiptStatutoryReference(Base):
    """A statutory invoice reference linked to a receipt (IC-10). A receipt is never edited, so the link is a row.
    No runtime role may write it (core/rls_financial.py): whether, when and how one is recorded is OD-34."""
    __tablename__ = "receipt_statutory_references"

    id = Column(String, primary_key=True, default=_id)
    receipt_kind = Column(String(12), nullable=False)
    receipt_id = Column(String, nullable=False, index=True)
    scheme = Column(String(20), nullable=False)                  # the adapter's name, e.g. "etims"
    reference = Column(String(120), nullable=False)
    recorded_by = Column(String, nullable=False)
    recorded_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("receipt_kind", "receipt_id", "scheme", name="uq_receipt_statutory_references_once"),
        CheckConstraint("receipt_kind IN ('shop_order', 'order')", name="ck_receipt_statutory_references_kind"),
    )
