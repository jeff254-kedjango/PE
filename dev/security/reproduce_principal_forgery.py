"""Reproduce (or show closed) the M7 principal-forgery defects against a throwaway PostgreSQL — on ANY tree.

    PYTHONPATH=<dir containing PE> python reproduce_principal_forgery.py --pg-url postgresql://postgres@127.0.0.1:5432/postgres

Run it with PYTHONPATH pointing at the checkpoint tree (git archive 8fe34b3) and at the hardened tree: the SAME direct
SQL, on the SAME production role model, as the real restricted credentials. It prints one JSON document:

  commerce  as commerce_app: set_config('pe.principal', '<bob>') and read bob's businesses / carol's orders
  twin      as twin_reviewer: INSERT an audit row naming another reviewer (the trail of who read a dwelling)

A defect is reproduced when the forged statement OPENS rows / is ACCEPTED. Nothing outside the throwaway databases
it creates (and drops) is touched.
"""
from __future__ import annotations

import argparse
import json
import sys
import uuid

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url


def _owner_engine(url, model):
    eng = create_engine(url.set(username=model.migrator, password=None))

    @event.listens_for(eng, "connect")
    def _own(dbapi_conn, _rec):
        cur = dbapi_conn.cursor()
        cur.execute(f"SET ROLE {model.owner}")
        cur.close()
        dbapi_conn.commit()
    return eng


def commerce(admin_url: str) -> dict:
    from PE.commerce.core.database import create_tables
    from PE.commerce.models import Business, Order, Seller, Shop, Listing
    from PE.ops.db import privileges as P
    from sqlalchemy.orm import Session

    tag = uuid.uuid4().hex[:8]
    name, model = f"repro_c_{tag}", P.COMMERCE.with_prefix(f"r{tag}_")
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f"CREATE DATABASE {name}"))
    url = make_url(admin_url).set(database=name)
    try:
        with create_engine(url).begin() as c:
            P.provision(c, model, log=lambda *_: None)
        owner = _owner_engine(url, model)
        create_tables(bind=owner, model=model)
        with owner.begin() as c:
            P.apply_grants(c, model)
        with Session(bind=owner) as db:
            db.add_all([Seller(id="s-bob", user_uuid="bob", display_name="Bob"),
                        Business(id="b-bob", owner_user_uuid="bob", trading_name="Bob's private business")])
            db.flush()
            from PE.commerce.services import proximity
            shop = Shop(id="sh-bob", seller_id="s-bob", business_id="b-bob", name="Bob's shop")
            proximity.set_location(shop, -1.29, 36.82)
            db.add(shop)
            db.flush()
            listing = Listing(id="l-bob", shop_id="sh-bob", seller_id="s-bob", title="x", price_cents=1, currency="KES",
                              stock_qty=1)
            proximity.set_location(listing, -1.29, 36.82)
            db.add(listing)
            db.flush()
            db.add(Order(id="o-carol", listing_id="l-bob", seller_id="s-bob", buyer_uuid="carol", pricing_mode="fixed",
                         status="SETTLED", reference_price_cents=1))
            db.commit()
        owner.dispose()
        app = create_engine(url.set(username=model.readwrite[0], password=None))
        out = {}
        with app.connect() as c:
            with c.begin():
                c.execute(text("SELECT set_config('pe.principal', 'bob', true)"))
                out["forged_principal_bob_businesses"] = [r[0] for r in c.execute(text("SELECT trading_name FROM businesses"))]
                out["forged_principal_bob_update_rowcount"] = c.execute(
                    text("UPDATE businesses SET trading_name = trading_name")).rowcount
            with c.begin():
                c.execute(text("SELECT set_config('pe.principal', 'carol', true)"))
                out["forged_principal_carol_orders"] = [r[0] for r in c.execute(text("SELECT id FROM orders"))]
        app.dispose()
        out["defect_reproduced"] = bool(out["forged_principal_bob_businesses"] or out["forged_principal_carol_orders"])
        return out
    finally:
        with admin.connect() as c:
            c.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
            for role in reversed(model.all_roles):
                c.execute(text(f"DROP ROLE IF EXISTS {role}"))
        admin.dispose()


def twin(admin_url: str) -> dict:
    from PE.ops.db import privileges as P
    from PE.twin import migrate as M

    tag = uuid.uuid4().hex[:8]
    name, model = f"repro_t_{tag}", P.TWIN.with_prefix(f"r{tag}_")
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f"CREATE DATABASE {name}"))
    url = make_url(admin_url).set(database=name)
    try:
        with create_engine(url).begin() as c:
            P.provision(c, model, log=lambda *_: None)
        eng = M._engine(str(url.set(username=model.migrator, password=None)), model.owner)
        M.apply(eng.begin, model, database=name, log=lambda *_: None)
        with eng.begin() as c:
            P.apply_grants(c, model)
        eng.dispose()
        reviewer = create_engine(url.set(username=model.submitter_roles[0], password=None))
        out = {}
        try:
            with reviewer.begin() as c:
                c.execute(text("INSERT INTO restricted_access_audit (subject, role, action, reason, request_id) VALUES "
                               "('weespas-admin-0001', 'admin', 'asset.read_restricted', 'framing another reviewer', "
                               "'req-forged-0001')"))
            out["forged_audit_row_accepted"] = True
        except Exception as exc:                                  # noqa: BLE001
            out["forged_audit_row_accepted"] = False
            out["refusal"] = str(getattr(exc, "orig", exc)).splitlines()[0]
        with reviewer.connect() as c:
            out["reviewer_function_takes_subject_argument"] = c.execute(text(
                "SELECT to_regprocedure('twin_restricted_read(text,text,text,text,text,text,date,timestamptz)') "
                "IS NOT NULL")).scalar()
        reviewer.dispose()
        out["defect_reproduced"] = out["forged_audit_row_accepted"] or out["reviewer_function_takes_subject_argument"]
        return out
    finally:
        with admin.connect() as c:
            c.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
            for role in reversed(model.all_roles):
                c.execute(text(f"DROP ROLE IF EXISTS {role}"))
        admin.dispose()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pg-url", required=True, help="a SUPERUSER URL of a throwaway PostgreSQL + PostGIS cluster")
    ap.add_argument("--service", choices=("commerce", "twin"), action="append")
    a = ap.parse_args(argv)
    import PE
    doc = {"tree": PE.__path__[0] if hasattr(PE, "__path__") else "?"}
    for svc in a.service or ("commerce", "twin"):
        doc[svc] = {"commerce": commerce, "twin": twin}[svc](a.pg_url)
    print(json.dumps(doc, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
