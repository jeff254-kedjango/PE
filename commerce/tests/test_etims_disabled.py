"""M10 / WP-C10 — AC-C10-7: a receipt states that it is NOT A TAX INVOICE; with eTIMS disabled no eTIMS call is made.

  * every receipt representation carries the label: the shop receipt (the customer's and the shop's payload, the
    list, the rendered text) and the LEGACY receipt payload;
  * eTIMS is disabled — the only configuration that exists. A sale is completed with a statutory TRANSPORT installed
    that fails if it is ever called: it is not called, and no statutory reference is linked;
  * ``ETIMS_ENABLED=true`` is refused: there is nothing to enable (OD-34 is open) and no rule is encoded.

Synthetic fixtures. SQLite and PostgreSQL.
"""
from pathlib import Path

import pytest

from PE.commerce.core.config import settings
from PE.commerce.main import app
from PE.commerce.models.finance import ReceiptStatutoryReference
from PE.commerce.schemas import finance as finance_schemas
from PE.commerce.schemas import receipt as receipt_schemas
from PE.commerce.services import etims, shop_receipts

from .finance_support import authority, build, pay, place
from .governance_support import API, auth, idem
from .operations_support import ok, ops_client

LABEL = "NOT A TAX INVOICE"


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def w(client):
    return build(client)


class _MustNotBeCalled:
    def __init__(self):
        self.calls = []

    def request(self, operation, payload):
        self.calls.append(operation)
        raise AssertionError(f"an eTIMS request was made with eTIMS disabled: {operation}")


def test_ac_c10_7_every_receipt_states_that_it_is_not_a_tax_invoice(client, w):
    order = place(client, w)
    with authority():
        written = pay(client, w["manager"], w["a"], order["id"], order["total_cents"]).json()["receipt"]
    rid = written["id"]
    payloads = [
        written,
        ok(client.get(f"{API}/me/shop-receipts/{rid}", headers=auth(w["customer"]))),
        ok(client.get(f"{API}/me/shop-orders/{order['id']}/receipt", headers=auth(w["customer"]))),
        ok(client.get(f"{API}/me/shop-receipts", headers=auth(w["customer"])))["items"][0],
        ok(client.get(f"{API}/shops/{w['a']}/shop-receipts/{rid}", headers=auth(w["owner"]))),
        ok(client.get(f"{API}/shops/{w['a']}/shop-receipts", headers=auth(w["owner"])))["items"][0],
    ]
    for body in payloads:
        assert body["tax_notice"] == LABEL == shop_receipts.TAX_NOTICE
        assert body["tax_invoice"] is False and body["document_type"] == "customer_receipt"
        assert body["statutory_invoice"] is None
    # the rendered form: the label is its first and its last line
    text = client.get(f"{API}/me/shop-receipts/{rid}/text", headers=auth(w["customer"]))
    assert text.status_code == 200 and text.headers["content-type"].startswith("text/plain")
    lines = text.text.strip().splitlines()
    assert lines[0] == LABEL and lines[-1] == LABEL and "Synthetic item" in text.text
    assert client.get(f"{API}/me/shop-receipts/{rid}/text", headers=auth(w["customer2"])).status_code == 404
    # the LEGACY receipt payload carries it too (additive fields)
    listing = ok(client.post(f"{API}/shops/{w['a']}/listings", headers=auth(w["owner"]),
                             json={"title": "Synthetic legacy item", "price_cents": 5000, "stock_qty": 2,
                                   "pricing_mode": "fixed"}), 201)["id"]
    opened = ok(client.post(f"{API}/orders", json={"listing_id": listing},
                            headers={**auth("c10-legacy"), **idem("c10-e-open")}), 201)
    ok(client.post(f"{API}/orders/{opened['id']}/settle", headers={**auth("c10-legacy"), **idem("c10-e-settle")}))
    legacy = [ok(client.get(f"{API}/orders/{opened['id']}/receipt", headers=auth("c10-legacy"))),
              ok(client.get(f"{API}/me/receipts", headers=auth("c10-legacy")))["items"][0]]
    for body in legacy:
        assert (body["tax_notice"], body["tax_invoice"], body["document_type"], body["statutory_invoice"]) == (
            LABEL, False, "customer_receipt", None)
        assert body["gross_cents"] == 5000 and body["commission_cents"] == 150         # what it carried before
    # the label is part of every receipt SCHEMA (a response cannot omit it)
    for model in (finance_schemas.ShopReceiptOut, receipt_schemas.ReceiptOut):
        assert {"tax_notice", "tax_invoice", "document_type", "statutory_invoice"} <= set(model.model_fields)
    assert receipt_schemas.ReceiptOut.model_fields["tax_notice"].default == LABEL


def test_ac_c10_7_with_etims_disabled_no_etims_request_is_made(client, w, db_session, monkeypatch):
    assert settings.etims_enabled is False and type(settings).model_fields["etims_enabled"].default is False
    assert isinstance(etims.get_adapter(), etims.DisabledAdapter) and etims.TRANSPORT is None
    transport = _MustNotBeCalled()
    monkeypatch.setattr(etims, "TRANSPORT", transport)
    offered = []
    real = etims.on_receipt_issued
    monkeypatch.setattr(etims, "on_receipt_issued", lambda **kw: offered.append(kw["receipt_id"]) or real(**kw))
    with authority():
        for i, method in enumerate(("cash", "rail")):
            order = place(client, w, customer=f"c10-buyer-{i}")
            receipt = pay(client, w["manager"], w["a"], order["id"], order["total_cents"], method=method).json()["receipt"]
            assert receipt["statutory_invoice"] is None and receipt["tax_notice"] == LABEL
    # the sale DID pass through the statutory path — and the path sent nothing and linked nothing
    assert len(offered) == 2 and transport.calls == []
    assert db_session.query(ReceiptStatutoryReference).count() == 0
    db_session.rollback()
    assert etims.DisabledAdapter().submit(receipt_kind="shop_order", receipt_id="x", receipt={}) is None


def test_etims_cannot_be_enabled_because_nothing_exists_to_enable(monkeypatch):
    monkeypatch.setattr(settings, "etims_enabled", True)
    with pytest.raises(RuntimeError, match="OD-34"):
        etims.get_adapter()
    with pytest.raises(RuntimeError, match="no eTIMS adapter exists"):
        etims.on_receipt_issued(receipt_kind="shop_order", receipt_id="x", receipt={})
    # no eTIMS client, URL or credential in the service: only the interface module names it
    root = Path(__file__).resolve().parents[1]
    hits = [p.relative_to(root).as_posix() for p in root.rglob("*.py")
            if "tests" not in p.parts and "etims" in p.read_text(encoding="utf-8").lower()]
    assert set(hits) <= {"services/etims.py", "services/shop_receipts.py", "routers/finance.py", "main.py",
                         "core/config.py", "models/finance.py", "core/rls_financial.py", "schemas/receipt.py"}, hits
    source = (root / "services" / "etims.py").read_text(encoding="utf-8")
    for word in ("http://", "https://", "httpx", "requests", "kra.go.ke", "vat", "tax_rate", "pin_number"):
        assert word not in source.lower(), word
