"""M10 / WP-C10 — permission coverage and tenant isolation of every financial route; nothing financial is public.

  1. every route of the finance router declares a permission; a financial write (and the two delegation keys) is
     FINANCIAL-bound, enforced by the FINANCIAL engine, and names its shop; the GENERAL engine is never the gate of
     one; every financial permission in use is declared by a route;
  2. no cross-business access: people of business A — Owner, Manager, a Staff member holding a delegation in A —
     aim every financial route at business B's shop, order, receipt and delegation: the uniform 404, nothing of B in
     any response, nothing of B changed; a record of B named under A's own shop is "not found";
  3. no public or discovery response carries a financial field (schema level and on the wire), and no customer
     response model carries the shop's confidential side.

Under the TEST-ONLY financial authority (not policy). Synthetic fixtures. SQLite and PostgreSQL.
"""
import re

import pytest
from fastapi import APIRouter, Depends, FastAPI
from sqlalchemy import text

from PE.commerce.core import financial_authority as fa
from PE.commerce.core import permissions as perms
from PE.commerce.core.financial_context import financially_authorised
from PE.commerce.core.rls_financial import CLASSIFICATION, FINANCIAL_TABLES
from PE.commerce.core.shop_context import authorised
from PE.commerce.main import app
from PE.commerce.models import finance

from .finance_support import CASH, REFUND, authority, build, correct, delegate, pay, place
from .governance_support import API, auth
from .operations_support import json_keys, key, ok, ops_client, sweep_discovery, sweep_queries
from .route_inventory import api_routes

FINANCE_ROUTER = "PE.commerce.routers.finance"
# names that belong to the shop's confidential side: in NO customer, discovery or public response model
SHOP_SIDE = {"commission_cents", "net_to_shop_cents", "actor_user_uuid", "actor_role", "delegation_id",
             "correlation_id", "row_hash", "prev_hash", "issued_by", "rail_ref", "payment_record_id",
             "settlement_record_id", "effect_cents", "state_before", "state_after", "delivery", "permission",
             "granted_by", "staff_user_uuid", "revocation"}
# names of ANY financial fact: in no discovery or public response model
FINANCIAL = SHOP_SIDE | {"paid_cents", "returned_cents", "net_cents", "total_paid_cents", "receipt_hash",
                         "chain_tip_hash", "refunded_cents", "reversed_cents", "charged_back_cents",
                         "adjustments_cents", "tax_notice", "statutory_invoice", "amount_cents", "record_type"}


def _calls(dependant):
    for d in dependant.dependencies:
        yield d.call
        yield from _calls(d)


def _finance_routes():
    out = []
    for methods, path, dependant in api_routes(app):
        if dependant.call.__module__ == FINANCE_ROUTER:
            out += [(m, path, perms.declared_of(dependant.call), set(_calls(dependant))) for m in sorted(methods)]
    return out


# ----------------------------- 1. coverage -----------------------------

def test_every_financial_route_declares_its_permission_and_is_enforced_by_the_financial_engine():
    routes = _finance_routes()
    assert len(routes) == 22
    assert all(d is not None for _m, _p, d, _c in routes)
    bound = [(m, p, d, c) for m, p, d, c in routes if d.binding == perms.FINANCIAL]
    assert len(bound) == 11
    for method, path, declared, calls in bound:
        where = f"{method} {path}"
        assert financially_authorised in calls and authorised not in calls, where
        assert declared.permission in perms.FINANCIAL_BOUND and declared.scope == perms.SCOPE_SHOP, where
        assert "{shop_id}" in path, where
    # over the WHOLE application: a financial write is declared FINANCIAL-bound and by nothing else, and the
    # financial engine gates nothing else
    for methods, path, dependant in api_routes(app):
        declared, calls = perms.declared_of(dependant.call), set(_calls(dependant))
        entry = perms.PERMISSIONS.get(declared.permission)
        if entry is not None and entry.kind == perms.FINANCIAL_WRITE:
            assert declared.binding == perms.FINANCIAL and financially_authorised in calls, path
        assert (financially_authorised in calls) == (declared.binding == perms.FINANCIAL), path
    # every financial permission in use is declared by a route; the planned ones by none
    declared_keys = {d.permission for _m, _p, d, _c in routes}
    assert perms.FINANCIAL_BOUND <= declared_keys
    assert {"records.statement.read", "records.receipt.read"} <= declared_keys
    planned = {p.key for p in perms.CATALOGUE if p.planned == "WP-C10"}
    assert planned == {"payments.settlement.manage", "records.invoice.issue", "records.report.read"}
    # every write needs the write scope; every route a signed-in person
    from PE.commerce.core.auth import get_current_principal
    for method, path, declared, calls in routes:
        assert get_current_principal in calls, path
    # the classification of every M10 table is recorded
    assert set(CLASSIFICATION) == set(FINANCIAL_TABLES) and set(CLASSIFICATION.values()) == {"confidential"}
    for model in (finance.FinancialRecord, finance.FinancialDelegation):
        assert model.__table__.c.classification.default.arg == "confidential"


def test_the_general_engine_can_never_be_the_gate_of_a_financial_write(db_session):
    """The financial engine wired to a route that is not FINANCIAL-bound is a programming error (500), as the
    general engine is on a route that is not membership-bound; and the general engine DENIES a financial write."""
    from fastapi.testclient import TestClient

    from PE.commerce.core.database import get_db
    router = APIRouter()

    @router.get("/shops/{shop_id}/c10-miswired")
    @perms.declare("sales.order.read", binding=perms.MEMBERSHIP, scope=perms.SCOPE_SHOP)
    def _miswired(shop_id: str, ctx=Depends(financially_authorised)):
        return {"reached": True}

    wrong = FastAPI()
    wrong.include_router(router, prefix="/api/v1")

    def _override_db():
        yield db_session
    wrong.dependency_overrides[get_db] = _override_db
    r = TestClient(wrong, raise_server_exceptions=False).get("/api/v1/shops/x/c10-miswired", headers=auth("c10-anyone"))
    assert r.status_code == 500 and r.json()["detail"] == {"code": "permission-undeclared"}
    with authority():                                     # even with a financial authority in force
        for key_ in sorted(perms.FINANCIAL_BOUND - {fa.REVOKE, fa.READ}):
            assert {perms.evaluate(key_, role, "cashier") for role in perms.ROLES} == {"denied"}, key_
            with pytest.raises(perms.GridError, match="fixed"):
                perms.validate_grid({"approval_reference": "x", "grid": {key_: {"manager": "allowed"}}})


# ----------------------------- 2. tenant isolation -----------------------------

@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


def _world(client):
    """Two businesses, each with a settled, partly refunded sale, a receipt and a delegation in force."""
    out = {}
    with authority():
        for tag in ("ca", "cb"):
            w = build(client, tag)
            order = place(client, w)
            w["grant"] = delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH, REFUND]).json()["id"]
            paid = pay(client, w["cashier"], w["a"], order["id"], order["total_cents"],
                       headers={**key(), "X-Correlation-Id": f"c10-private-correlation-{tag}"}).json()
            refund = correct(client, w["manager_a"], w["a"], order["id"], "refunds",
                             {"amount_cents": 300, "reason": f"c10-private-reason-{tag}"}).json()
            w.update(order=order["id"], payment=paid["record"]["id"], receipt=paid["receipt"]["id"],
                     refund=refund["record"]["id"], receipt_hash=paid["receipt"]["receipt_hash"])
            out[tag] = w
    return out["ca"], out["cb"]


BODIES = {"/payments/cash": {"amount_cents": 5000}, "/payments/rail": {"amount_cents": 5000},
          "/refunds": {"amount_cents": 1, "reason": "isolation probe"}, "/reversals": {"reason": "isolation probe"},
          "/chargebacks": {"amount_cents": 1, "reason": "isolation probe"},
          "/adjustments": {"amount_cents": 1, "direction": "decrease", "reason": "isolation probe"},
          "/revoke": {"reason": "isolation probe"}}


def _body(template, b):
    if template.endswith("/corrections"):
        return {"original_record_id": b["payment"], "amount_cents": 0, "reason": "isolation probe"}
    if template.endswith("/financial-delegations"):
        return {"staff_user_uuid": b["cashier"], "actions": [CASH], "reason": "isolation probe",
                "expires_at": "2099-01-01T00:00:00Z"}
    return next((v for k, v in BODIES.items() if template.endswith(k)), {})


def _state(db):
    rows = {t: db.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in FINANCIAL_TABLES}
    db.rollback()
    return rows


def test_no_cross_business_access_over_every_financial_route(client, db_session):
    a, b = _world(client)
    private = [b["order"], b["payment"], b["refund"], b["receipt"], b["grant"], b["receipt_hash"],
               "c10-private-reason-cb", "c10-private-correlation-cb", b["cashier"], b["customer"]]
    before = _state(db_session)
    routes = _finance_routes()
    values = {"shop_id": b["a"], "shop_order_id": b["order"], "receipt_id": b["receipt"], "delegation_id": b["grant"]}
    problems, asked = [], 0
    with authority():
        for who in (a["owner"], a["manager"], a["manager_a"], a["cashier"], a["customer"], a["outsider"]):
            for method, template, declared, _calls_ in routes:
                url = template
                for name in re.findall(r"{(\w+)}", template):
                    url = url.replace("{" + name + "}", values[name])
                kwargs = {"headers": {**auth(who), **key()}}
                if method == "POST":
                    kwargs["json"] = _body(template, b)
                r = client.request(method, url, **kwargs)
                asked += 1
                where = f"{who} {method} {template} -> {r.status_code}"
                if "{shop_id}" in template or re.search(r"{(shop_order_id|receipt_id)}", template):
                    if r.status_code != 404:
                        problems.append(f"{where}: expected the uniform 404 — {r.text[:160]}")
                elif r.status_code != 200:
                    problems.append(f"{where}: its own (empty) records — {r.text[:160]}")
                problems += [f"{where}: carries {v}" for v in private if v in r.text]
        # a record of B named under A's OWN shop: not found — never B's data, never a write
        own = {**values, "shop_id": a["a"]}
        for method, template, declared, _calls_ in routes:
            if "{shop_id}" not in template or not re.search(r"{(shop_order_id|receipt_id|delegation_id)}", template):
                continue
            url = template
            for name in re.findall(r"{(\w+)}", template):
                url = url.replace("{" + name + "}", own[name])
            who = a["owner"] if method == "GET" or template.endswith("/revoke") else a["manager_a"]
            kwargs = {"headers": {**auth(who), **key()}}
            if method == "POST":
                kwargs["json"] = _body(template, b)
            r = client.request(method, url, **kwargs)
            asked += 1
            if r.status_code != 404:
                problems.append(f"{who} {method} {template} (B's record under A's shop) -> {r.status_code}: {r.text[:160]}")
            problems += [f"{method} {template}: carries {v}" for v in private if v in r.text]
    assert problems == [], "\n".join(problems[:12])
    assert asked == 6 * 22 + 11
    assert _state(db_session) == before                    # nothing of anybody's was written by any of it
    # … and B's own people still reach B's records
    assert ok(client.get(f"{API}/shops/{b['a']}/shop-orders/{b['order']}/financial", headers=auth(b["owner"])))[
        "totals"]["net_cents"] == 5000 - 300
    mine = ok(client.get(f"{API}/me/shop-receipts/{b['receipt']}", headers=auth(b["customer"])))
    assert mine["id"] == b["receipt"] and not set(mine) & SHOP_SIDE          # … and a customer nothing of the shop's
    with authority():
        seen = ok(client.get(f"{API}/shops/{b['a']}/financial-delegations/{b['grant']}", headers=auth(b["owner"])))
    assert seen["id"] == b["grant"] and len(seen["uses"]) == 2
    assert ok(client.get(f"{API}/shops/{b['a']}/shop-receipts/{b['receipt']}", headers=auth(b["owner"])))[
        "net_to_shop_cents"] is not None


# ----------------------------- 3. nothing financial is public -----------------------------

def test_no_public_or_discovery_response_model_carries_an_m10_field_and_no_customer_model_the_shops_side():
    """Schema level. M10 added no public route and no field to a public or discovery model: none of them can return
    an M10 model, and none carries one of the fields M10 introduced. (The consent-gated WeesStock market and the
    legacy order / receipt models are what they were — WP-C8 / WP-C9 records; not widened here.)"""
    spec = app.openapi()
    m10_models = {"RecordOut", "FinancialOut", "FinancialWriteOut", "RecordPage", "ShopReceiptOut",
                  "MyShopReceiptOut", "ShopReceiptPage", "MyShopReceiptPage", "MyFinancialOut", "DelegationOut",
                  "DelegationList", "DeliveryOut", "MyFinancialAuthorityOut", "TotalsOut"}
    assert m10_models <= set(spec["components"]["schemas"])
    m10_fields = {"net_to_shop_cents", "effect_cents", "state_before", "state_after", "delegation_id",
                  "correlation_id", "row_hash", "prev_hash", "payment_record_id", "settlement_record_id",
                  "paid_cents", "returned_cents", "total_paid_cents", "refunded_cents", "reversed_cents",
                  "charged_back_cents", "adjustments_cents", "tax_notice", "statutory_invoice", "record_type",
                  "staff_user_uuid", "revocation", "delivery", "chain_verified"}
    from .test_api_disclosure import _spec_properties
    problems, checked = [], 0
    finance = {(m, p): d for m, p, d, _c in _finance_routes()}
    for method, template, declared in perms.route_declarations(app):
        operation = spec["paths"][template][method.lower()]
        reachable: set = set()
        names = _spec_properties(spec, operation.get("responses", {}), reachable, set())
        if declared.permission in (perms.DISCOVERY, perms.PUBLIC):
            if reachable & m10_models or names & m10_fields:
                problems.append(f"{method} {template}: {sorted(reachable & m10_models)} {sorted(names & m10_fields)}")
            checked += 1
        elif declared.permission == perms.SELF and (method, template) in finance \
                and "financial-delegations" not in template:
            # a customer route of this package: nothing of the shop's confidential side
            if names & SHOP_SIDE or reachable & {"RecordOut", "ShopReceiptOut", "FinancialOut", "DeliveryOut"}:
                problems.append(f"{method} {template}: {sorted(names & SHOP_SIDE)}")
            checked += 1
    assert problems == [] and checked >= 30
    schemas = spec["components"]["schemas"]
    assert not set(schemas["MyShopReceiptOut"]["properties"]) & SHOP_SIDE
    assert not set(schemas["MyFinancialOut"]["properties"]) & SHOP_SIDE
    assert {"commission_cents", "delivery", "issued_by"} <= set(schemas["ShopReceiptOut"]["properties"])
    # no finance route is public or discovery: each needs a business permission or is the person's own
    for _m, path, declared, _c in _finance_routes():
        assert declared.permission not in (perms.PUBLIC, perms.DISCOVERY), path
    # the legacy receipt model gained exactly the four label fields
    assert {"tax_notice", "tax_invoice", "document_type", "statutory_invoice"} <= set(
        schemas["ReceiptOut"]["properties"])


def test_no_discovery_response_carries_anything_financial_on_the_wire(client, db_session):
    with authority():
        w = build(client, "cd")
        handle = "c10-disclosure-shop"
        ok(client.patch(f"{API}/shops/{w['a']}/handle", json={"handle": handle}, headers=auth(w["owner"])))
        order = place(client, w)
        paid = pay(client, w["manager"], w["a"], order["id"], order["total_cents"],
                   headers={**key(), "X-Correlation-Id": "c10-wire-correlation"}).json()
        correct(client, w["manager"], w["a"], order["id"], "refunds", {"amount_cents": 1234, "reason": "c10-wire-reason"})
    from PE.commerce.models.seller import Shop
    seller_id = db_session.query(Shop.seller_id).filter(Shop.id == w["a"]).scalar()
    db_session.rollback()
    values = {"shop_id": w["a"], "listing_id": w["item"], "seller_id": seller_id, "handle": handle}
    responses = sweep_discovery(client, w["outsider"], values, sweep_queries("synthetic", handle))
    private = [paid["record"]["id"], paid["receipt"]["id"], paid["receipt"]["receipt_hash"], "c10-wire-reason",
               "c10-wire-correlation", order["id"]]
    for template, r in responses.items():
        assert r.status_code < 500, (template, r.text[:200])
        if r.headers.get("content-type", "").startswith("application/json"):
            assert not json_keys(r.json()) & (FINANCIAL - {"amount_cents", "permission"}), template
        assert not [v for v in private if v in r.text], template
