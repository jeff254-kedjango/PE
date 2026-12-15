"""The WeeStock contract ``pe-commerce-financial-record/1`` (M10 / WP-C10, F-30; integration contract IC-5).

The document: docs/commerce/weestock-financial-record-contract.md. This module is the contract's machine-readable
form — the lists the tests check (tests/test_weesstock_contract.py):

  * ``CONSUMABLE`` — the source records and fields WeeStock ("WeesStock" in this code base: routers/weesstock.py,
    services/credit_score.py, services/weesstock_market.py — a discovery / analytics surface; "Nothing here
    transacts") MAY read. It is exactly what those readers read TODAY, no more: the contract was written from the
    readers, not the readers from a wish list. A reader that touches another financial field fails the test;
  * ``AGGREGATE_ONLY`` — consumable fields that may enter a count or a sum and are never published as values;
  * ``PROTECTED_PROPOSAL`` — the records and fields the contract treats as immutable / protected. THIS SET IS AN
    ENGINEERING PROPOSAL — option (b) of OD-32 ("receipts, order events and every correction record, all fields"),
    AWAITING THE OWNER. No separate WeeStock schema or document defines WeeStock's protected fields, and none is
    invented here: ``PROTECTED_STATUS`` says so, and the document repeats it;
  * ``NEVER_EXPOSED`` — what no version of this contract may publish.

VERSIONING. ``fingerprint()`` covers the version and every list. The test pins (version → fingerprint): a change of
any field set without a new version fails it; a new version adds a pin and keeps the old ones (the history of the
contract). Access is restricted to the existing purpose role ``commerce_weesstock`` (read-only; consenting sellers'
rows only — core/rls.py); that role reaches NO row of the M10 tables (core/rls_financial.py).
"""
from __future__ import annotations

import hashlib
import json

NAME = "pe-commerce-financial-record"
VERSION = 1
ID = f"{NAME}/{VERSION}"

# source table → the fields a WeeStock reader may read
CONSUMABLE: dict[str, tuple[str, ...]] = {
    "receipts": ("currency", "id", "issued_at", "net_to_seller_cents", "seller_id"),
    "orders": ("buyer_uuid", "created_at", "id", "seller_id", "status"),
}
# read to count distinct / repeat buyers; never returned as a value
AGGREGATE_ONLY: dict[str, tuple[str, ...]] = {"orders": ("buyer_uuid",)}

PROTECTED_STATUS = "engineering proposal — option (b) of OD-32 — awaiting the Owner"
# table → "*" (every field): append-only at the database for every runtime and purpose role
PROTECTED_PROPOSAL: dict[str, str] = {
    "receipts": "*", "order_events": "*", "financial_records": "*", "shop_receipts": "*",
}
# How a refund or correction appears: never as a change of a published record — as a NEW ``financial_records`` row
# of one of these types, linked to the record it corrects.
CORRECTION_RECORD_TYPES: tuple[str, ...] = ("adjustment", "chargeback", "correction", "refund", "reversal")

NEVER_EXPOSED: dict[str, tuple[str, ...]] = {
    "financial_records": ("actor_user_uuid", "correlation_id", "delegation_id", "permission", "reason"),
    "financial_delegations": ("*",),
    "financial_delegation_revocations": ("*",),
    "receipt_outbox": ("*",),
    "receipt_delivery_attempts": ("*",),
    "shop_receipts": ("buyer_uuid", "issued_by", "lines"),
    "receipts": ("buyer_uuid",),
}
ACCESS_ROLE = "commerce_weesstock"
# The modules that ARE WeeStock's readers (the contract's consumers).
READERS: tuple[str, ...] = ("PE.commerce.routers.weesstock", "PE.commerce.services.credit_score",
                            "PE.commerce.services.weesstock_market")
# model class → source table, for the reader check
SOURCE_MODELS: dict[str, str] = {"Receipt": "receipts", "Order": "orders"}
# M10 models no WeeStock reader of this version may import or touch
UNCONSUMED_MODELS: tuple[str, ...] = ("FinancialRecord", "ShopReceipt", "FinancialDelegation",
                                      "FinancialDelegationRevocation", "ReceiptOutbox", "ReceiptDeliveryAttempt",
                                      "ReceiptStatutoryReference", "OrderEvent")


def document() -> dict:
    return {"contract": NAME, "version": VERSION, "consumable": {k: list(v) for k, v in sorted(CONSUMABLE.items())},
            "aggregate_only": {k: list(v) for k, v in sorted(AGGREGATE_ONLY.items())},
            "protected": dict(sorted(PROTECTED_PROPOSAL.items())), "protected_status": PROTECTED_STATUS,
            "correction_record_types": list(CORRECTION_RECORD_TYPES),
            "never_exposed": {k: list(v) for k, v in sorted(NEVER_EXPOSED.items())}, "access_role": ACCESS_ROLE}


def fingerprint() -> str:
    return hashlib.sha256(json.dumps(document(), sort_keys=True, separators=(",", ":")).encode()).hexdigest()
