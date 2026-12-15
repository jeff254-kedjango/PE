"""The eTIMS path (M10 / WP-C10, F-39; integration contract IC-10) — an INTERFACE and nothing behind it.

What is agreed (owner-decision register OD-34 item 1): a Weespas customer receipt is not automatically a
KRA-compliant electronic tax invoice; Commerce must distinguish the two and provide an integration path where eTIMS
applies. What is OPEN (OD-34 item 2): which businesses and transactions it applies to, onboarding, the technical
integration, and how a statutory invoice reference links to a receipt — to be confirmed against current KRA
requirements and qualified tax advice. Therefore, here:

  * NO legal or tax rule is encoded: nothing decides whether a sale needs a statutory invoice, computes a tax,
    formats an invoice or names a KRA field;
  * NO connection exists: there is no eTIMS client, URL, credential or request shape in this repository. The only
    configuration is ``ETIMS_ENABLED=false``; ``true`` is refused (``get_adapter`` raises, and the service does not
    start: main.py) because there is nothing to enable;
  * the DISTINCTION is built: every receipt says ``NOT A TAX INVOICE`` (services/shop_receipts.py);
  * the PATH is built: ``StatutoryInvoiceAdapter`` is what a future adapter implements; ``on_receipt_issued`` is
    where the sale hands it a receipt (after the sale committed — a statutory submission can never undo a sale);
    ``receipt_statutory_references`` (models/finance.py) is where a reference would be linked to the receipt, and
    every receipt payload carries it as ``statutory_invoice`` (null today). No runtime role may write that table yet
    (core/rls_financial.py): the write path arrives with the Owner's decision.

``TRANSPORT`` is the seam a future adapter would send through. Nothing reads it today; the eTIMS-disabled test
installs one that fails if it is ever called and completes a sale (tests/test_etims_disabled.py).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol

from PE.commerce.core.config import settings


@dataclass(frozen=True)
class StatutoryReference:
    scheme: str
    reference: str


class StatutoryTransport(Protocol):
    """How an adapter would reach a statutory system. No implementation exists."""

    def request(self, operation: str, payload: dict) -> dict: ...


class StatutoryInvoiceAdapter(Protocol):
    scheme: str

    def submit(self, *, receipt_kind: str, receipt_id: str, receipt: dict) -> Optional[StatutoryReference]:
        """Offer a settled receipt to the statutory system; the reference to link, or None when none applies."""
        ...


class DisabledAdapter:
    """eTIMS disabled — the only configuration that exists. Makes no request, links nothing."""
    scheme = "none"

    def submit(self, *, receipt_kind: str, receipt_id: str, receipt: dict) -> Optional[StatutoryReference]:
        return None


TRANSPORT: Optional[StatutoryTransport] = None
_DISABLED = DisabledAdapter()


def get_adapter() -> StatutoryInvoiceAdapter:
    if settings.etims_enabled:
        raise RuntimeError("ETIMS_ENABLED=true, but no eTIMS adapter exists: whether, when and how eTIMS applies is "
                           "an open Owner decision (OD-34). Set ETIMS_ENABLED=false (or leave it unset).")
    return _DISABLED


def on_receipt_issued(*, receipt_kind: str, receipt_id: str, receipt: dict) -> Optional[StatutoryReference]:
    """Called after a sale and its receipt committed. With eTIMS disabled: nothing is sent, nothing is linked."""
    return get_adapter().submit(receipt_kind=receipt_kind, receipt_id=receipt_id, receipt=receipt)
