"""Phase "financial" (Commerce virtualenv): REAL payments of shop orders — ONLY through the protected financial workflow.

(The development population's paid sales are SIMULATED — sales.py, ``dev_simulated_sales``. This phase is the gate
for genuine C10 payments; in every development run it is BLOCKED, because no Owner-approved financial authority is in
force. Only the automated tests put a SYNTHETIC authority in force inside their disposable database.)


A sale is complete when the shop's Manager records the customer's payment of a shop order through
``POST /shops/{shop}/shop-orders/{order}/payments/rail`` (routers/finance.py → services/financial_records.py
record_payment): the payment, the settlement record, the receipt ("NOT A TAX INVOICE") and its outbox event commit
together. The rail is the inert stub (no money moves), commission stays ``not_assessed``, eTIMS is disabled and
delivery is collection only — the seeder changes none of it.

The gate. Before anything, ``core/financial_authority.current`` is read — the Owner-approved financial authority the
database itself verifies. Nothing in force → the whole step is BLOCKED with that reason and NOTHING financial is
written: the seeder never records, signs or simulates an Owner decision. (The automated tests put a SYNTHETIC
authority in force inside their disposable database with commerce/tests/owner_decision_support.py — never here.)

Each sale's Idempotency-Key is deterministic (uuid5 of the planned sale): a resumed run replays the same request and
the platform answers with the existing record (200) instead of a second payment; a key is never reused for another
order or amount (C10: ``idempotency-key-reused``).
"""
from __future__ import annotations

import time

from PE.dev.seed import ids, safety
from PE.dev.seed import plan as P
from PE.dev.seed.commerce import InProcess as Run
from PE.dev.seed.commerce import detail_code

REASON_NO_AUTHORITY = ("BLOCKED: no Owner-approved financial authority is in force "
                       "(commerce/core/financial_authority.current returned None) — nothing financial was created")


def authority_in_force(run: Run, principal: str) -> tuple[bool, str]:
    """Read ``financial_authority.current`` on a session bound to ``principal`` (the runtime role; rolled back)."""
    from PE.commerce.core import financial_authority as fa
    from PE.commerce.core import tenancy
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import NullPool
    # not READ ONLY: presenting the assertion records it in the verifier's cache (pe_auth.establish). Nothing else
    # is written — the transaction only reads the in-force view, and is rolled back.
    eng = create_engine(run.env.commerce_url, poolclass=NullPool,
                        connect_args={"application_name": "pe-dev-seed:authority"})
    try:
        with sessionmaker(bind=eng)() as db:
            tenancy.bind(db, tenancy.principal_scope(principal, run.app.authority.assertion(principal)))
            current = fa.current(db)
            db.rollback()
    finally:
        eng.dispose()
    if current is None:
        return False, REASON_NO_AUTHORITY
    return True, current.approval_reference


def execute(run: Run) -> dict:
    L, m = run.layout, run.m
    started = time.monotonic()
    m.start()
    planned_orders = L.orders_planned()
    requested = L.targets.sales
    if not planned_orders:
        m.set_plan("sales", "unassigned", requested, 0)
        m.count("sales", "unassigned", "skipped", requested, reason=P.REASON_NO_ORDERS)
        m.note("financial", {"status": "SKIPPED", "reason": P.REASON_NO_ORDERS})
        m.note("tripwire", safety.TRIPWIRE.report())
        m.finish()
        return m.data
    ok, why = authority_in_force(run, run.owner(0))
    if not ok:
        m.set_plan("sales", "unassigned", requested, 0)
        m.count("sales", "unassigned", "blocked", requested, reason=why)
        m.note("financial", {"status": "BLOCKED", "reason": why})
        m.note("tripwire", safety.TRIPWIRE.report())
        m.finish()
        return m.data
    # the orders a sale belongs to: the first `sales` whose target fulfilment state is collected (plan.py)
    sale_list = list(L.sale_orders(requested))
    n = len(sale_list)
    cs = L.county_shops()
    for o in sale_list:
        _c, g, _n, _q = L.order_of(o, cs)
        cell = m._cell("sales", L.shop_county(g))
        cell["requested"] += 1
        cell["planned"] += 1
    m._cell("sales", "unassigned")["requested"] += requested - n
    gov: dict = {}
    receipts = commission_not_assessed = 0
    for ci, lo, hi in run._chunks("sales", n):
        snap = run._snapshot("sales")
        for o in sale_list[lo:hi]:
            _c, g, _n, _q = L.order_of(o, cs)
            b, s = L.shop_of(g)
            county = L.business_county(b)
            actor = run._actor(g, gov)
            key = f"sale:{o}"
            if actor == run.owner(b):
                m.count("sales", county, "blocked", reason="no Manager in force at the shop (the Owner never writes a "
                        "financial record)", example=key)
                continue
            sid, oid = run.shop_id(b, s), run.order_id(o)
            st, order = run.app.call("GET", f"/shops/{sid}/shop-orders/{oid}", actor)
            if st != 200:
                m.count("sales", county, "skipped", reason=f"order not available ({st})", example=key)
                continue
            st, out = run.app.call("POST", f"/shops/{sid}/shop-orders/{oid}/payments/rail", actor, op=key,
                                   headers={"Idempotency-Key": ids.demo_uuid(key)},
                                   json={"amount_cents": order["total_cents"], "currency": order["currency"]})
            if st in (200, 201):
                replayed = bool(out.get("replayed")) or st == 200
                m.count("sales", county, "already_present" if replayed else "created")
                if out.get("receipt"):
                    receipts += 1
                if _not_assessed(out):
                    commission_not_assessed += 1
            elif st == 409 and detail_code(out) in ("order-paid", "already-paid", "order-settled"):
                m.count("sales", county, "already_present")
            else:
                m.count("sales", county, "blocked", reason=f"payment {st} {detail_code(out)}", example=key)
        run._close("sales", ci, snap)
    m.note("financial", {"status": "RAN", "authority": why, "receipts_seen": receipts,
                         "commission_not_assessed": commission_not_assessed, "rail": "stub", "etims": "disabled"})
    m.note("financial_seconds", round(time.monotonic() - started, 1))
    m.note("tripwire", safety.TRIPWIRE.report())
    m.finish()
    return m.data


def _not_assessed(out: dict) -> bool:
    text = repr(out)
    return "not_assessed" in text
