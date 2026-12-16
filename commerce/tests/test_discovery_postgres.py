"""M11 / WP-C11 — the public discovery contract on PostgreSQL, under the PRODUCTION role model and policies.

A disposable database provisioned exactly as production and installed by the migration path — NO test-harness policy
(tests/operations_pg_support.py). SYNTHETIC TEST FIXTURE: made-up businesses / shops / canonical-form building
identities, seeded THROUGH THE API by the persons themselves; the twin's link result is applied with the migration
credential of this disposable database (the production apply path, its purpose credential and its records are proven
by tests/test_building_identity.py and the OD-30 suites — what this suite proves is the READ side). Then:

  * every discovery route answers through the real application on ``commerce_app`` (a pool; each request binds a
    database-verified principal of a person with NO shop context);
  * DIRECTLY as ``commerce_app`` with NO principal at all, the discovery service reads every card: only the public-read
    policies (shops, listings, reviews, neighbourhoods, shop settings / hours) and the view of published trading
    names are needed — and the businesses rows themselves (legal name, registration reference, owner) stay unreadable;
  * the view ``public_business_names`` exposes two columns of ACTIVE businesses only and cannot be written through
    (it is not auto-updatable: the runtime role's INSERT / UPDATE / DELETE grant on owner relations gains nothing);
  * the row-security self-check of start-up finds nothing missing (the view is part of core/rls.py VIEWS).
"""
from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from PE.commerce.core import rls
from PE.commerce.services import building_identity as bi
from PE.commerce.services import discovery, reverse_geocode

from .discovery_support import CBD, KILIMANI, LEGAL, REGISTRATION, WSP_EIGHT, WSP_ONE, twin_result
from .governance_support import API, auth, business, idem
from .operations_pg_support import build_database, drop_database, establish, rows, serving
from .operations_support import create_item, ok
from .test_schema_postgis import _PG_URL

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

OWN1, OWN2, BUYER, VISITOR = "c11pg-own-1", "c11pg-own-2", "c11pg-buyer", "c11pg-visitor"


def _shop(c, owner, name, biz, at, category, **extra):
    body = {"name": name, "display_name": f"storefront of {name}", "business_id": biz, "category": category, **extra}
    if at is not None:
        body.update(lat=at[0], lng=at[1])
    return ok(c.post(f"{API}/shops", json=body, headers=auth(owner)), 201)["id"]


def _seed(it) -> None:
    with Session(bind=it.engine("owner")) as db:
        reverse_geocode.ensure_seeded(db)
    with serving(it) as clients:
        c = clients()
        it.meats = business(c, OWN1, "PG Meats", legal_name=LEGAL, registration_reference=REGISTRATION)["business_id"]
        it.bakes = business(c, OWN1, "PG Bakes")["business_id"]
        it.pharma = business(c, OWN2, "PG Pharma")["business_id"]
        it.s = {
            "m1": _shop(c, OWN1, "PG Meats One", it.meats, KILIMANI, "butchery"),
            "e1": _shop(c, OWN1, "PG Meats Eight", it.meats, CBD, "butchery", floor="1", unit="A"),
            "e2": _shop(c, OWN1, "PG Bakes Eight", it.bakes, CBD, "bakery"),
            "e3": _shop(c, OWN2, "PG Pharma Eight", it.pharma, CBD, "pharmacy"),
            "un": _shop(c, OWN2, "PG Unlinked", it.pharma, CBD, "butchery"),
            "np": _shop(c, OWN1, "PG No Point", it.meats, None, "butchery"),
        }
        it.steak = create_item(c, OWN1, it.s["m1"], "PG steak", price_cents=12345, stock_qty=8811,
                               product_category="meat-fish")["id"]
        it.draft = create_item(c, OWN1, it.s["m1"], "PG secret draft", price_cents=1, stock_qty=1, publish=False)["id"]
        r = c.post(f"{API}/orders", json={"listing_id": it.steak}, headers={**auth(BUYER), **idem("c11pg-o")})
        oid = ok(r, 201)["id"]
        ok(c.post(f"{API}/orders/{oid}/settle", headers={**auth(BUYER), **idem("c11pg-s")}))
        ok(c.post(f"{API}/orders/{oid}/review", json={"rating": 4}, headers=auth(BUYER)), 201)
    with Session(bind=it.engine("owner")) as db:
        summary = bi.apply_result(db, twin_result(
            [{"external_id": it.s["m1"], "status": "linked", "wsp_id": WSP_ONE}]
            + [{"external_id": it.s[k], "status": "linked", "wsp_id": WSP_EIGHT} for k in ("e1", "e2", "e3")]))
        db.commit()
        assert summary["counts"] == {"linked": 4}, summary


@pytest.fixture(scope="module")
def pg():
    it = build_database("cdisc")
    try:
        _seed(it)
        yield it
    finally:
        drop_database(it)


def test_every_discovery_route_answers_on_the_runtime_role_with_no_shop_context(pg):
    s = pg.s
    with serving(pg) as clients:
        c = clients()
        h = auth(VISITOR)
        shops = ok(c.get(f"{API}/discovery/shops", params={"limit": 50}, headers=h))["shops"]
        assert {x["shop_id"] for x in shops} == set(s.values())
        b = ok(c.get(f"{API}/discovery/buildings", params={"wsp_id": [WSP_ONE, WSP_EIGHT]}, headers=h))
        got = {x["wsp_id"]: {y["shop_id"] for y in x["shops"]} for x in b["buildings"]}
        assert got == {WSP_ONE: {s["m1"]}, WSP_EIGHT: {s["e1"], s["e2"], s["e3"]}}
        names = {y["trading_name"] for x in b["buildings"] for y in x["shops"]}
        assert names == {"PG Meats", "PG Bakes", "PG Pharma"}
        kil = ok(c.get(f"{API}/discovery/shops", params={"shop_category": "butchery", "neighbourhood": "kilimani"},
                       headers=h))["shops"]
        assert [x["shop_id"] for x in kil] == [s["m1"]]
        assert kil[0]["rating"] == {"average": 4.0, "count": 1, "available": True, "basis": "verified_purchase",
                                   "scope": "seller"}
        prods = ok(c.get(f"{API}/discovery/products", params={"product_category": "meat-fish"}, headers=h))["products"]
        assert [p["id"] for p in prods] == [pg.steak]
        ok(c.get(f"{API}/discovery/shops/{s['un']}", headers=h))
        ok(c.get(f"{API}/discovery/compare/{s['m1']}", params={"with": [s["un"]]}, headers=h))
        ok(c.get(f"{API}/discovery/street", params={"line": f"{CBD[1] - 0.001},{CBD[0]};{CBD[1] + 0.001},{CBD[0]}"},
                 headers=h))
        ok(c.get(f"{API}/discovery/neighbourhoods", headers=h))
        ok(c.get(f"{API}/discovery/contract", headers=h))
        everything = " ".join(c.get(f"{API}/discovery/{p}", params=q, headers=h).text for p, q in (
            ("shops", {"limit": 50}), ("products", {"limit": 50}), ("buildings", {"wsp_id": [WSP_ONE, WSP_EIGHT]}),
            (f"compare/{s['m1']}", {"with": [s["e1"], s["e2"], s["e3"]]})))
        for private in (LEGAL, REGISTRATION, "8811", "8810", "PG secret draft", BUYER, OWN1, OWN2):
            assert private not in everything, private


def test_directly_as_the_runtime_role_with_no_principal_only_public_reads_are_needed(pg):
    with pg.engine("commerce_app").connect() as conn, conn.begin():
        establish(pg, conn, None)
        # the private business rows: nothing
        assert conn.execute(text("SELECT count(*) FROM businesses")).scalar() == 0
        # the published trading names of ACTIVE businesses: exactly two columns
        cols = [r[0] for r in conn.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'public_business_names' "
            "ORDER BY ordinal_position"))]
        assert cols == ["business_id", "trading_name"]
        names = dict(conn.execute(text("SELECT business_id, trading_name FROM public_business_names")).all())
        assert names == {pg.meats: "PG Meats", pg.bakes: "PG Bakes", pg.pharma: "PG Pharma"}
        # the discovery SERVICE itself, on this connection, with no principal
        db = Session(bind=conn)
        cards = discovery.search_shops(db, limit=50)["shops"]
        assert {c["shop_id"] for c in cards} == set(pg.s.values())
        b = discovery.buildings(db, [WSP_EIGHT])["buildings"]
        assert len(b) == 1 and len(b[0]["shops"]) == 3
        assert discovery.search_products(db, q="steak")["products"][0]["id"] == pg.steak
        assert all(p["title"] != "PG secret draft" for p in discovery.search_products(db, limit=50)["products"])
        db.close()


def test_the_trading_name_view_follows_the_business_status_and_cannot_be_written_through(pg):
    owner_rows = rows(pg, "SELECT id FROM businesses WHERE id = :b", b=pg.pharma)
    assert owner_rows
    with pg.engine("owner").begin() as c:
        c.execute(text("UPDATE businesses SET status = 'suspended' WHERE id = :b"), {"b": pg.pharma})
    try:
        with pg.engine("commerce_app").connect() as conn, conn.begin():
            establish(pg, conn, None)
            ids = {r[0] for r in conn.execute(text("SELECT business_id FROM public_business_names"))}
            assert pg.pharma not in ids and pg.meats in ids
            for sql in ("UPDATE public_business_names SET trading_name = 'taken over'",
                        "INSERT INTO public_business_names (business_id, trading_name) VALUES ('x', 'y')",
                        "DELETE FROM public_business_names"):
                with pytest.raises(DBAPIError, match="cannot (update|insert into|delete from) view"):
                    with conn.begin_nested():
                        conn.execute(text(sql))
        with serving(pg) as clients:
            c = clients()
            r = c.get(f"{API}/discovery/shops/{pg.s['e3']}", headers=auth(VISITOR))
            assert r.status_code == 404                       # a suspended business's shop is not discoverable
    finally:
        with pg.engine("owner").begin() as c:
            c.execute(text("UPDATE businesses SET status = 'active' WHERE id = :b"), {"b": pg.pharma})
    assert {r[0] for r in rows(pg, "SELECT trading_name FROM businesses")} == {"PG Meats", "PG Bakes", "PG Pharma"}


def test_the_view_is_part_of_the_row_security_self_check(pg):
    assert "public_business_names" in rls.VIEWS
    with pg.engine("owner").connect() as c:
        assert rls.findings(c) == []
        c.execute(text("DROP VIEW public_business_names"))
        assert "aggregate view public_business_names is missing" in rls.findings(c)
        c.rollback()
