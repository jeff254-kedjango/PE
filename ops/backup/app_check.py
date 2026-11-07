"""Application-level checks of a RESTORED database (run by pg_restore_drill.py in its own process,
with the restored database as DATABASE_URL and the service's RUNTIME role as the user).

  1. the service starts as it does in production — DATABASE_SCHEMA_STARTUP=verify: schema complete
     and at this release, guards in force, the connection a restricted runtime role — and its
     GET /health/ready answers 200;
  2. data integrity the database's own constraints cannot express:
       weespas   every payment_ledger row belongs to a PAID intent of the same user; every
                 notification_audit prev_hash names an existing row's row_hash (the chain is
                 unbroken); no auth session belongs to a missing user
       commerce  every order's event chain is intact — seq 0..n-1, each prev_hash the previous
                 row_hash, each row_hash recomputed from the event's content — and every receipt
                 binds to its order's settle_ok event (chain_tip_hash)

Prints one JSON object; exit 0 only if every check passed.
"""
from __future__ import annotations

import json
import sys
import textwrap


def weespas_checks(conn) -> dict:
    from sqlalchemy import text
    q = lambda sql: conn.execute(text(textwrap.dedent(sql))).scalar()  # noqa: E731
    return {
        "ledger_rows_without_paid_intent": q("""
            SELECT count(*) FROM payment_ledger l LEFT JOIN payment_intent i ON i.id = l.intent_id
             WHERE i.id IS NULL OR i.status <> 'paid' OR i.user_id <> l.user_id"""),
        "audit_rows_with_dangling_prev_hash": q("""
            SELECT count(*) FROM notification_audit a WHERE a.prev_hash IS NOT NULL
               AND NOT EXISTS (SELECT 1 FROM notification_audit b WHERE b.row_hash = a.prev_hash)"""),
        "sessions_without_user": q("""
            SELECT count(*) FROM auth_sessions s LEFT JOIN users u ON u.id = s.user_id WHERE u.id IS NULL"""),
    }


def commerce_checks(conn) -> dict:
    from sqlalchemy import text

    from PE.commerce.services.settlement import _event_hash
    broken = 0
    last: dict[str, tuple[int, str]] = {}
    for oid, seq, etype, actor, amount, prev, row in conn.execute(text(
            "SELECT order_id, seq, event_type, actor_uuid, amount_cents, prev_hash, row_hash "
            "FROM order_events ORDER BY order_id, seq")):
        exp_seq, exp_prev = last.get(oid, (0, None))
        if seq != exp_seq or prev != exp_prev or row != _event_hash(oid, seq, etype, actor, amount, prev):
            broken += 1
        last[oid] = (seq + 1, row)
    unbound = conn.execute(text("""
        SELECT count(*) FROM receipts r WHERE NOT EXISTS (
            SELECT 1 FROM order_events e WHERE e.order_id = r.order_id AND e.event_type = 'settle_ok'
               AND e.row_hash = r.chain_tip_hash)""")).scalar()
    return {"order_event_chain_breaks": broken, "receipts_not_bound_to_settle_ok": unbound}


def main() -> int:
    service = sys.argv[1]
    from fastapi.testclient import TestClient
    out: dict = {"service": service}
    try:
        if service == "weespas":
            import PE.weespas.main as m
            from PE.weespas.core.database import engine
            checks = weespas_checks
        else:
            import PE.commerce.main as m
            from PE.commerce.core.database import engine
            checks = commerce_checks
        with TestClient(m.app) as c:                       # production start-up (verify)
            r = c.get("/health/ready")
            out["ready_status"] = r.status_code
            out["ready"] = r.json()
        with engine.connect() as conn:
            out["integrity"] = checks(conn)
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {str(exc)[:1500]}"
    out["ok"] = (out.get("ready_status") == 200 and "error" not in out
                 and all(v == 0 for v in out.get("integrity", {"x": 1}).values()))
    print(json.dumps(out, default=str))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
