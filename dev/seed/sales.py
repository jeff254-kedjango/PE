"""Phase "sales" (Commerce virtualenv, no application import): SIMULATED paid outcomes — ``dev_simulated_sales`` only.

For the first ``sales`` seeded orders whose TARGET fulfilment state is ``collected`` (plan.py ``sale_orders``) and
that the database holds in state ``collected``, one row (order id, the order's total and currency, outcome
'simulated_paid') is written through the migration credential (devdata.py), with its provenance
('simulated_sale'). Nothing else: no payment, financial record, settlement, receipt, outbox event, commission,
WeeStock row or provider call; no Owner decision and no financial authority is consulted or created; the order row is
never changed, so it never appears paid. Unavailable in production (devdata.py refuses; the database refuses the
insert in a database without the disposable marker). Genuine C10 payments stay in the protected workflow
(financial.py — BLOCKED without an Owner-approved authority) and in the disposable synthetic-authority tests.
"""
from __future__ import annotations

import time

from PE.dev.seed import plan as P
from PE.dev.seed import safety
from PE.dev.seed.commerce import order_id
from PE.dev.seed.config import COUNTIES

FINANCIAL_TABLES = ("financial_records", "shop_receipts", "receipts", "receipt_outbox", "financial_delegations")


def execute(env, layout: P.Layout, m, *, run_id: str, batch: int, log=print) -> dict:
    from PE.dev.seed import devdata
    started = time.monotonic()
    m.start()
    dev = devdata.DevData(env, run_id=run_id, application_name="pe-dev-seed:sales")
    requested = layout.targets.sales
    for county in COUNTIES + ("unassigned",):
        m.set_plan("sales", county, 0, 0)
    sale_list = list(layout.sale_orders(requested)) if layout.orders_planned() else []
    cs = layout.county_shops() if sale_list else {}
    county_of = {o: layout.shop_county(layout.order_lines(o, cs)[1]) for o in sale_list}
    for o in sale_list:
        cell = m._cell("sales", county_of[o])
        cell["requested"] += 1
        cell["planned"] += 1
    m._cell("sales", "unassigned")["requested"] += requested - len(sale_list)
    if requested > len(sale_list):
        m.count("sales", "unassigned", "skipped", requested - len(sale_list),
                reason=P.REASON_NO_ORDERS if not sale_list else
                "simulated sales are bounded by the seeded orders whose target fulfilment state is collected")
    before = {t: dev.scalar(f"SELECT count(*) FROM {t}") for t in FINANCIAL_TABLES  # nosec B608 — literal names
              if dev.scalar("SELECT to_regclass(:t) IS NOT NULL", {"t": "public." + t})}
    for ci, lo in enumerate(range(0, len(sale_list), batch)):
        part = sale_list[lo:lo + batch]
        oids = {order_id(o): o for o in part}
        rows = {r[0]: r for r in dev.read(
            "SELECT o.id, o.fulfilment_status, o.total_cents, o.currency, "
            "EXISTS (SELECT 1 FROM synthetic_provenance p WHERE p.entity_kind = 'order' AND p.entity_id = o.id) "
            "FROM shop_orders o WHERE o.id = ANY(:ids)", {"ids": list(oids)})}
        have = {r[0] for r in dev.read("SELECT order_id FROM dev_simulated_sales WHERE order_id = ANY(:ids)",
                                       {"ids": list(oids)})}
        new, summary = [], {}
        for oid, o in oids.items():
            c, r = county_of[o], rows.get(oid)
            if oid in have:
                outcome, reason = "already_present", None
            elif r is None:
                outcome, reason = "skipped", "order not available"
            elif not r[4]:
                outcome, reason = "blocked", "the order carries no seed provenance (never simulated)"
            elif r[1] != "collected":
                outcome, reason = "skipped", f"order not collected ({r[1]})"
            else:
                new.append({"order_id": oid, "amount_cents": int(r[2]), "currency": r[3], "_c": c})
                continue
            m.count("sales", c, outcome, reason=reason, example=f"order:{o}" if reason else None)
            summary[outcome] = summary.get(outcome, 0) + 1
        n = dev.simulated_sales([{k: v for k, v in x.items() if k != "_c"} for x in new])
        for x in new:
            m.count("sales", x["_c"], "created")
        summary["created"] = summary.get("created", 0) + len(new)
        if n != len(new):
            m.note("sales_insert_mismatch", {"expected": len(new), "inserted": n})
        ids_ = [r[0] for r in dev.read("SELECT id FROM dev_simulated_sales WHERE order_id = ANY(:ids)",
                                       {"ids": list(oids)})]
        dev.provenance("simulated_sale", ids_)
        m.mark_chunk("sales", ci, {"sales": summary})
    after = {t: dev.scalar(f"SELECT count(*) FROM {t}") for t in before}  # nosec B608 — literal names
    m.note("financial_tables_unchanged", {"before": before, "after": after, "unchanged": before == after})
    m.note("simulated_sales", {"table": "dev_simulated_sales", "outcome": "simulated_paid",
                               "money": "none — no payment, financial record, receipt, settlement or provider call",
                               "orders_changed": 0})
    m.note("reviews", {"generated": 0, "reason": P.REASON_NO_REVIEWS})
    m.note("sales_seconds", round(time.monotonic() - started, 1))
    m.note("tripwire", safety.TRIPWIRE.report())
    m.finish()
    dev.dispose()
    return m.data
