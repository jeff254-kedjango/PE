"""Schemas of the financial routes (M10 / WP-C10; the contract: docs/commerce/financial-records.md).

Every response model is closed: a field that is not named here is not returned. The customer's models
(``MyFinancialOut``, ``MyShopReceiptOut``) carry nothing of the shop's confidential side: no actor, no reason, no
delegation, no commission, no delivery record.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ----------------------------- requests -----------------------------

class PaymentIn(_In):
    """The amount the shop received — it must be the order's total (the server refuses anything else). ``currency``
    is optional; when given it must be the order's (it is part of the request an Idempotency-Key stands for)."""
    amount_cents: int = Field(ge=1, le=2_000_000_000)
    currency: Optional[str] = Field(default=None, pattern="^[A-Za-z]{3}$")


class RefundIn(_In):
    amount_cents: int = Field(ge=1, le=2_000_000_000)
    reason: str = Field(min_length=3, max_length=300)


class ReversalIn(_In):
    reason: str = Field(min_length=3, max_length=300)


class CorrectionIn(_In):
    """A correction of ANY record of the order's chain. ``amount_cents`` 0 corrects a recorded fact without moving
    the net; otherwise ``direction`` says whether the net goes up or down."""
    original_record_id: str = Field(min_length=1, max_length=64)
    amount_cents: int = Field(ge=0, le=2_000_000_000)
    direction: str = Field(default="decrease", pattern="^(increase|decrease)$")
    reason: str = Field(min_length=3, max_length=300)


class AdjustmentIn(_In):
    amount_cents: int = Field(ge=1, le=2_000_000_000)
    direction: str = Field(pattern="^(increase|decrease)$")
    reason: str = Field(min_length=3, max_length=300)
    original_record_id: Optional[str] = Field(default=None, min_length=1, max_length=64)


class DelegationIn(_In):
    staff_user_uuid: str = Field(min_length=1, max_length=255)
    actions: list[str] = Field(min_length=1, max_length=16)
    expires_at: datetime
    starts_at: Optional[datetime] = None
    reason: str = Field(min_length=3, max_length=300)
    # OD-31: refused (``limits-not-enabled``) unless the mechanism is switched on — it is off.
    limits: Optional[dict[str, Any]] = None


class RevokeIn(_In):
    reason: str = Field(min_length=3, max_length=300)


# ----------------------------- responses -----------------------------

class RecordOut(BaseModel):
    id: str
    shop_order_id: str
    shop_id: str
    business_id: str
    seq: int
    record_type: str
    method: Optional[str] = None
    original_record_id: Optional[str] = None
    payment_record_id: Optional[str] = None
    amount_cents: int
    effect_cents: int
    currency: str
    commission_cents: Optional[int] = None
    net_to_shop_cents: Optional[int] = None
    commission_status: Optional[str] = None             # a settlement: 'not_assessed' (no Owner-approved commission)
    rail_ref: Optional[str] = None
    reason: Optional[str] = None
    actor_user_uuid: str
    actor_role: str
    permission: str
    delegation_id: Optional[str] = None
    correlation_id: str
    state_before: str
    state_after: str
    classification: str
    prev_hash: Optional[str] = None
    row_hash: str
    created_at: datetime


class TotalsOut(BaseModel):
    paid_cents: int
    refunded_cents: int
    reversed_cents: int
    charged_back_cents: int
    adjustments_cents: int
    net_cents: int
    reconciles: bool


class FinancialOut(BaseModel):
    shop_order_id: str
    shop_id: str
    currency: str
    order_total_cents: int
    fulfilment_status: str
    financial_state: str
    totals: TotalsOut
    chain_verified: bool
    records: Optional[list[RecordOut]] = None


class RecordPage(BaseModel):
    items: list[RecordOut]
    next_cursor: Optional[str] = None


class StatutoryInvoiceOut(BaseModel):
    scheme: str
    reference: str
    recorded_at: datetime


class ChannelStatusOut(BaseModel):
    channel: str
    status: str
    failure_code: Optional[str] = None
    attempt: int
    at: datetime


class DeliveryOut(BaseModel):
    event_id: str
    state: str
    attempts: int
    channels: list[ChannelStatusOut]


class ReceiptLineOut(BaseModel):
    title: str
    variant_name: Optional[str] = None
    quantity: int
    list_price_cents: int
    unit_price_cents: int
    line_total_cents: int


class MyShopReceiptOut(BaseModel):
    """The receipt as its CUSTOMER receives it: nothing of the shop's side is in this model."""
    id: str
    shop_order_id: str
    shop_id: str
    shop_name: str
    currency: str
    lines: list[ReceiptLineOut]
    line_count: int
    subtotal_cents: int
    discount_cents: int
    total_paid_cents: int
    payment_method: str
    issued_at: datetime
    chain_tip_hash: str
    receipt_hash: str
    financial_state: str
    returned_cents: int
    # NOT A TAX INVOICE (OD-34): on every receipt
    document_type: str
    tax_invoice: bool
    tax_notice: str
    statutory_invoice: Optional[StatutoryInvoiceOut] = None


class ShopReceiptOut(MyShopReceiptOut):
    """The receipt as the SHOP's side reads it (financial_read: the Owner; and the writer's own response)."""
    buyer_uuid: Optional[str] = None
    commission_cents: Optional[int] = None
    net_to_shop_cents: Optional[int] = None
    commission_status: Optional[str] = None
    rail_ref: Optional[str] = None
    issued_by: Optional[str] = None
    payment_record_id: Optional[str] = None
    settlement_record_id: Optional[str] = None
    delivery: Optional[DeliveryOut] = None


class MyShopReceiptPage(BaseModel):
    items: list[MyShopReceiptOut]
    next_cursor: Optional[str] = None


class ShopReceiptPage(BaseModel):
    items: list[ShopReceiptOut]
    next_cursor: Optional[str] = None


class FinancialWriteOut(BaseModel):
    record: RecordOut
    settlement: Optional[RecordOut] = None
    receipt: Optional[ShopReceiptOut] = None
    financial: FinancialOut
    replayed: bool


class MyRecordOut(BaseModel):
    record_type: str
    amount_cents: int
    currency: str
    at: datetime


class MyFinancialOut(BaseModel):
    shop_order_id: str
    currency: str
    order_total_cents: int
    financial_state: str
    paid_cents: int
    returned_cents: int
    net_cents: int
    records: list[MyRecordOut]


class RevocationOut(BaseModel):
    revoked_by: str
    revoked_role: str
    cause: str
    reason: str
    revoked_at: datetime


class DelegationUseOut(BaseModel):
    record_id: str
    shop_order_id: str
    record_type: str
    permission: str
    amount_cents: int
    currency: str
    correlation_id: str
    at: datetime


class DelegationOut(BaseModel):
    id: str
    business_id: str
    shop_id: str
    granted_by: str
    staff_user_uuid: str
    actions: list[str]
    starts_at: datetime
    expires_at: datetime
    reason: str
    limits: Optional[dict[str, Any]] = None
    state: str
    created_at: datetime
    classification: str
    revocation: Optional[RevocationOut] = None
    uses: Optional[list[DelegationUseOut]] = None


class DelegationList(BaseModel):
    items: list[DelegationOut]


class MyFinancialAuthorityOut(BaseModel):
    """What the caller may do with money in this shop RIGHT NOW (re-evaluated on every request)."""
    shop_id: str
    role: str
    policy: str
    permissions: dict[str, str]
    reasons: dict[str, str]
    delegations: list[DelegationOut]
    limits_enabled: bool
    # the payment actions the caller may LEND right now (a Manager who may grant, under the authority in force);
    # empty for everyone else and under default deny. The delegation form offers exactly these.
    delegable: list[str] = []
