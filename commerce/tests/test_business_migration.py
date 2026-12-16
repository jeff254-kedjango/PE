"""M7 / WP-C7 — the business-identity migration of an EXISTING commerce database (AC-C7-7).

A database built and filled by the last release before M7 — that release's own code, extracted
read-only with ``git archive`` and run in its own interpreter, exactly as tests/test_schema_postgis.py
does — is upgraded by the current release's ``create_tables()`` (what ``db_migrate apply`` runs).
Proven on BOTH engines:

  * every seller gets exactly ONE initial business, owned by the seller's account; its legal name and
    registration reference stay unknown (nothing is invented);
  * every existing shop is attached to its seller's business; ``business_id`` ends NOT NULL;
  * additive: the ``shops`` table keeps its name, every row keeps its id and every pre-M7 value; the
    row counts of every pre-M7 table are unchanged; listings still point at their shops;
  * idempotent: a second boot changes nothing;
  * afterwards the M7 rules hold on the upgraded database (unmapped shops, the location key).

PostgreSQL additionally: N processes upgrading the SAME database at the same instant all succeed and
produce one business per seller (the start-up model of ``dev/e2e/concurrent_startup_check.py``), and
the upgrade through the production path — ``db_migrate apply`` with the migration credential as the
owner role — is covered by tests/test_privilege_separation_postgres.py, which this file's schema
change now runs through.

The PostgreSQL cases need COMMERCE_TEST_PG_URL (a disposable PostGIS server; CI provides one and
forbids the skip, like test_schema_postgis.py). The SQLite cases always run.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

_PG_URL = os.getenv("COMMERCE_TEST_PG_URL")
REPO = Path(__file__).resolve().parents[2]
PRE_M7 = "5310772"            # the last commit before WP-C7: no businesses, shops.lat / lng NOT NULL

needs_pg = pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set")
ENGINES = ["sqlite", pytest.param("postgresql", marks=[pytest.mark.postgis, needs_pg])]

# What a test process needs to run commerce on SQLite outside pytest: tests/conftest.py's shims
# (Geography as TEXT, the functions GeoAlchemy2 wraps a geography value in) — test scaffolding of the
# SQLite path only; the models, the seed and create_tables() are the release's own.
_SQLITE_SHIM = """
    import os
    if os.environ["DATABASE_URL"].startswith("sqlite"):
        from geoalchemy2 import Geography
        from sqlalchemy import event
        from sqlalchemy.ext.compiler import compiles

        @compiles(Geography, "sqlite")
        def _geography_as_text(_element, _compiler, **_kw):
            return "TEXT"

        from PE.commerce.core.database import engine

        @event.listens_for(engine, "connect")
        def _functions(dbapi_conn, _rec):
            dbapi_conn.create_function("ST_GeogFromText", 1, lambda wkt: wkt)
            dbapi_conn.create_function("ST_GeogFromText", 2, lambda wkt, srid: wkt)
            dbapi_conn.create_function("AsBinary", 1, lambda v: v)
            dbapi_conn.create_function("ST_AsBinary", 1, lambda v: v)
"""

_BOOT = _SQLITE_SHIM + """
    import os, time
    from PE.commerce.core.database import create_tables
    start_at = float(os.environ.get("START_AT", "0"))
    if start_at > time.time():
        time.sleep(start_at - time.time())
    create_tables()
"""

# Two accounts that sell (one with two shops, one of them linked to a building), and one seller row
# that has no shop — written through the PRE-M7 release's own models.
_SEED = _SQLITE_SHIM + """
    from datetime import datetime, timezone
    from PE.commerce.core.database import SessionLocal
    from PE.commerce.models.listing import Listing
    from PE.commerce.models.seller import Seller, Shop
    from PE.commerce.services import proximity

    db = SessionLocal()
    mama = Seller(id="seller-mama", user_uuid="user-mama", display_name="Mama Mboga")
    baba = Seller(id="seller-baba", user_uuid="user-baba", display_name="Baba Nyama")
    idle = Seller(id="seller-idle", user_uuid="user-idle", display_name="Not selling yet")
    db.add_all([mama, baba, idle]); db.flush()
    t0 = datetime(2026, 11, 1, tzinfo=timezone.utc)
    shops = [
        Shop(id="shop-1", seller_id=mama.id, name="Kibanda", description="mboga safi", contact="0700 000 001",
             category="grocery", handle="kibanda", property_uuid="bld-1", created_at=t0,
             wsp_id="wsp:building:01HZX3KQ8RM5T7V9W2Y4A6B8CD", building_identity_status="linked",
             building_identity_checked_at=t0),
        Shop(id="shop-2", seller_id=mama.id, name="Kibanda Annex", created_at=t0,
             wsp_id="wsp:building:01HZX3KQ8RM5T7V9W2Y4A6B8CD", building_identity_status="linked",
             building_identity_checked_at=t0),
        Shop(id="shop-3", seller_id=baba.id, name="Butchery", created_at=t0, building_identity_status="unresolved"),
    ]
    for i, shop in enumerate(shops):
        proximity.set_location(shop, -1.29 - i / 100, 36.82 + i / 100)
    db.add_all(shops); db.flush()
    for i, shop in enumerate(shops):
        li = Listing(id=f"listing-{i}", shop_id=shop.id, seller_id=shop.seller_id, title=f"item {i}",
                     price_cents=5000 + i, currency="KES", stock_qty=3 + i)
        proximity.set_location(li, shop.lat, shop.lng)
        db.add(li)
    db.commit(); db.close()
"""

PRE_M7_SHOP_COLUMNS = ("id", "seller_id", "name", "description", "contact", "avatar_url", "banner_url", "category",
                       "handle", "property_uuid", "wsp_id", "building_identity_status", "building_identity_checked_at",
                       "lat", "lng", "created_at")


def _current_root() -> str:
    for entry in sys.path:
        if entry and (Path(entry) / "PE" / "commerce" / "main.py").exists():
            return entry
    raise RuntimeError("cannot find the import root of PE.commerce")


def _extract(rev: str, dest: Path) -> str:
    if not shutil.which("git") or not (REPO / ".git").exists():
        pytest.fail("git history is required for the upgrade test (CI checks out with fetch-depth: 0)")
    (dest / "PE").mkdir(parents=True)
    tar = subprocess.run(["git", "-C", str(REPO), "archive", "--format=tar", rev, "commerce", "ops"],
                         check=True, capture_output=True).stdout
    (dest / "src.tar").write_bytes(tar)
    with tarfile.open(dest / "src.tar") as tf:
        tf.extractall(dest / "PE")
    (dest / "src.tar").unlink()
    return str(dest)


def _env(root: str, url: str, **extra) -> dict:
    return {**os.environ, "PYTHONPATH": root, "DATABASE_URL": url, "COMMERCE_ENV": "development",
            "SESSION_AUTHORITY_MODE": "disabled", "PYTHONDONTWRITEBYTECODE": "1", **extra}


def _run(root: str, url: str, code: str) -> str:
    with tempfile.TemporaryDirectory() as cwd:
        r = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], env=_env(root, url), cwd=cwd,
                           capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr[-3000:]
    return r.stdout


@pytest.fixture
def database(request, tmp_path):
    """An empty database of the requested engine: a SQLite file, or a database on the test server."""
    if request.param == "sqlite":
        yield f"sqlite:///{tmp_path / 'commerce.db'}"
        return
    name = "cmig_" + uuid.uuid4().hex[:10]
    admin = create_engine(_PG_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f"CREATE DATABASE {name}"))
    try:
        yield make_url(_PG_URL).set(database=name).render_as_string(hide_password=False)
    finally:
        with admin.connect() as c:
            c.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
        admin.dispose()


@pytest.fixture
def pre_m7(database, tmp_path):
    """``database`` as the last pre-M7 release built and filled it."""
    old_root = _extract(PRE_M7, tmp_path / PRE_M7)
    _run(old_root, database, _BOOT)
    _run(old_root, database, _SEED)
    eng = create_engine(database)
    assert "businesses" not in inspect(eng).get_table_names()
    cols = {c["name"]: c for c in inspect(eng).get_columns("shops")}
    assert "business_id" not in cols and cols["lat"]["nullable"] is False       # really pre-M7
    eng.dispose()
    return database


def _snapshot(url: str) -> dict:
    """Row counts of every table that existed before M7, and every pre-M7 value of every shop / seller /
    listing row (timestamps compared as the database prints them)."""
    eng = create_engine(url)
    insp = inspect(eng)
    out: dict = {"counts": {}}
    with eng.connect() as c:
        # tables NEW in or after M7 (2026-12-05: + building_reviewer_designations, OD-30; M8 / WP-C8: + the five
        # shop-governance tables, whose own upgrade test is tests/test_governance_migration.py) — not pre-M7 data
        for table in sorted(set(insp.get_table_names()) - {"spatial_ref_sys", "businesses",
                                                             "business_identity_events", "shop_building_reviews",
                                                             "building_reviewer_designations", "memberships",
                                                             "membership_invitations", "permission_approvals",
                                                             "permission_decisions", "service_purpose_records",
                                                             # M9 / WP-C9: the core-shop-operations tables (their
                                                             # own upgrade tests: tests/test_inventory_ledger.py,
                                                             # tests/test_operations_isolation_postgres.py)
                                                             "shop_settings", "shop_opening_hours",
                                                             "shop_hours_exceptions", "listing_variants",
                                                             "catalogue_events", "offers", "inventory_ledger",
                                                             "suppliers", "supplier_prices", "stock_transfers",
                                                             "baskets", "basket_lines", "shop_orders",
                                                             "shop_order_lines", "shop_order_events",
                                                             # M10 / WP-C10: the financial tables (their own upgrade
                                                             # test: tests/test_financial_records_append_only_
                                                             # postgres.py) — new tables, no pre-M7 data
                                                             "financial_records", "financial_delegations",
                                                             "financial_delegation_revocations", "shop_receipts",
                                                             "receipt_outbox", "receipt_delivery_attempts",
                                                             "receipt_statutory_references",
                                                             # 2026-12-15: the Project-Owner decisions (a new table;
                                                             # its own tests: tests/test_financial_authority_postgres)
                                                             "owner_decisions",
                                                             # 2026-12-16: the development-data contract (dev/seed/;
                                                             # its own tests: dev/seed/tests) — new tables, no data
                                                             "synthetic_provenance", "dev_shop_placements",
                                                             "dev_simulated_sales"}):
            out["counts"][table] = c.execute(text(f"SELECT count(*) FROM {table}")).scalar()   # nosec B608
        cast = "CAST({} AS TEXT)" if eng.dialect.name == "sqlite" else "{}::text"
        shop_cols = ", ".join(cast.format(col) if col in ("created_at", "building_identity_checked_at") else col
                              for col in PRE_M7_SHOP_COLUMNS)
        out["shops"] = [tuple(r) for r in c.execute(text(f"SELECT {shop_cols} FROM shops ORDER BY id"))]   # nosec B608
        out["geog"] = [r[0] is not None for r in c.execute(text("SELECT geog FROM shops ORDER BY id"))]
        out["sellers"] = [tuple(r) for r in c.execute(text(
            "SELECT id, user_uuid, display_name, weesstock_listed FROM sellers ORDER BY id"))]
        out["listings"] = [tuple(r) for r in c.execute(text(
            "SELECT l.id, l.shop_id, l.seller_id, l.title, l.price_cents, l.stock_qty, l.lat, l.lng, s.name "
            "FROM listings l JOIN shops s ON s.id = l.shop_id ORDER BY l.id"))]
    eng.dispose()
    return out


def _index_names(eng, table: str) -> list[str]:
    """Every index of ``table`` from the engine's own catalogue (SQLAlchemy's reflection leaves an
    expression index out on SQLite)."""
    sql = ("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = :t AND name NOT LIKE 'sqlite_%'"
           if eng.dialect.name == "sqlite" else "SELECT indexname FROM pg_indexes WHERE tablename = :t")
    with eng.connect() as c:
        return sorted(c.execute(text(sql), {"t": table}).scalars().all())


def _businesses(url: str):
    eng = create_engine(url)
    with eng.connect() as c:
        rows = [tuple(r) for r in c.execute(text(
            "SELECT id, owner_user_uuid, trading_name, legal_name, registration_reference, "
            "registration_reference_key, status, origin_seller_id FROM businesses ORDER BY origin_seller_id"))]
        links = dict(c.execute(text("SELECT id, business_id FROM shops ORDER BY id")).all())
        events = [tuple(r) for r in c.execute(text(
            "SELECT business_id, actor_kind, event FROM business_identity_events ORDER BY business_id"))]
    eng.dispose()
    return rows, links, events


@pytest.mark.parametrize("database", ENGINES, indirect=True)
def test_ac_c7_7_existing_shops_get_businesses_additively(pre_m7):
    before = _snapshot(pre_m7)
    assert before["counts"]["shops"] == 3 and before["counts"]["sellers"] == 3 and before["counts"]["listings"] == 3

    _run(_current_root(), pre_m7, _BOOT)                               # the M7 release boots on it

    after = _snapshot(pre_m7)
    assert after == before                                             # counts and every pre-M7 value
    businesses, links, events = _businesses(pre_m7)
    # ONE initial business per existing seller — also the seller without a shop — owned by its account
    assert [(b[1], b[2], b[3], b[4], b[5], b[6], b[7]) for b in businesses] == [
        ("user-baba", "Baba Nyama", None, None, None, "active", "seller-baba"),
        ("user-idle", "Not selling yet", None, None, None, "active", "seller-idle"),
        ("user-mama", "Mama Mboga", None, None, None, "active", "seller-mama"),
    ]
    by_seller = {b[7]: b[0] for b in businesses}
    assert len(set(by_seller.values())) == 3 and not set(by_seller.values()) & {"seller-mama", "seller-baba"}
    # every existing shop attached to ITS seller's business: two shops of one seller share one,
    # although both — and nobody else — also share a building
    assert links == {"shop-1": by_seller["seller-mama"], "shop-2": by_seller["seller-mama"],
                     "shop-3": by_seller["seller-baba"]}
    assert sorted(events) == sorted((b, "migration", "business_created") for b in by_seller.values())

    eng = create_engine(pre_m7)
    insp = inspect(eng)
    cols = {c["name"]: c for c in insp.get_columns("shops")}
    assert cols["business_id"]["nullable"] is False
    assert cols["lat"]["nullable"] is True and cols["lng"]["nullable"] is True
    assert {"floor", "unit", "shop_number", "entrance", "wayfinding", "location_status"} <= set(cols)
    assert ("business_id",) in {tuple(f["constrained_columns"]) for f in insp.get_foreign_keys("shops")}
    assert "uq_shops_business_location" in _index_names(eng, "shops")
    assert {tuple(f["constrained_columns"]): f["referred_table"] for f in insp.get_foreign_keys("listings")}[
        ("shop_id",)] == "shops"                                       # still THE shops table
    with eng.connect() as c:
        assert c.execute(text("SELECT count(*) FROM shops WHERE location_status <> 'mapped'")).scalar() == 0
    eng.dispose()

    # idempotent: every later boot changes nothing
    _run(_current_root(), pre_m7, _BOOT)
    assert _snapshot(pre_m7) == before
    assert _businesses(pre_m7) == (businesses, links, events)


@pytest.mark.parametrize("database", ENGINES, indirect=True)
def test_the_upgraded_database_enforces_the_m7_rules(pre_m7):
    _run(_current_root(), pre_m7, _BOOT)
    eng = create_engine(pre_m7)
    with eng.begin() as c:
        business = c.execute(text("SELECT business_id FROM shops WHERE id = 'shop-1'")).scalar()
        # a shop location without a point is now possible …
        c.execute(text("INSERT INTO shops (id, seller_id, business_id, name, location_status) "
                       "VALUES ('shop-new', 'seller-mama', :b, 'Unmapped', 'unmapped')"), {"b": business})
        # … the two migrated shops share business AND building without being duplicates …
        c.execute(text("UPDATE shops SET floor = 'G', unit = '1' WHERE id = 'shop-1'"))
    for stmt in (
        "UPDATE shops SET floor = 'g', unit = '1' WHERE id = 'shop-2'",          # … until they claim one unit
        "INSERT INTO shops (id, seller_id, name, lat, lng) VALUES ('no-business', 'seller-mama', 'x', 0, 0)",
        "UPDATE shops SET lat = NULL WHERE id = 'shop-3'",                       # mapped without its point
        "UPDATE shops SET business_id = 'no-such-business' WHERE id = 'shop-3'",
    ):
        with pytest.raises(IntegrityError):
            with eng.begin() as c:
                if eng.dialect.name == "sqlite":
                    c.execute(text("PRAGMA foreign_keys=ON"))
                c.execute(text(stmt))
    eng.dispose()


@pytest.mark.parametrize("database", ENGINES, indirect=True)
def test_a_fresh_m7_database_and_an_upgraded_one_hold_the_same_shops_table(pre_m7, tmp_path, request):
    """Upgrading reaches the schema a fresh install has (PostgreSQL: also asserted, index by index, by
    test_schema_postgis.py for older releases)."""
    _run(_current_root(), pre_m7, _BOOT)
    if pre_m7.startswith("sqlite"):
        fresh = f"sqlite:///{tmp_path / 'fresh.db'}"
        drop = None
    else:
        name = "cmig_" + uuid.uuid4().hex[:10]
        admin = create_engine(_PG_URL, isolation_level="AUTOCOMMIT")
        with admin.connect() as c:
            c.execute(text(f"CREATE DATABASE {name}"))
        fresh = make_url(_PG_URL).set(database=name).render_as_string(hide_password=False)

        def drop():
            with admin.connect() as c:
                c.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
            admin.dispose()
    try:
        _run(_current_root(), fresh, _BOOT)

        def shape(url):
            eng = create_engine(url)
            insp = inspect(eng)
            out = {t: (sorted((c["name"], c["nullable"]) for c in insp.get_columns(t)),
                       [n for n in _index_names(eng, t) if not n.endswith("_pkey")],
                       sorted((tuple(f["constrained_columns"]), f["referred_table"]) for f in insp.get_foreign_keys(t)),
                       sorted(k["name"] for k in insp.get_check_constraints(t)))
                   for t in ("shops", "businesses", "business_identity_events", "shop_building_reviews")}
            eng.dispose()
            return out

        assert shape(pre_m7) == shape(fresh)
    finally:
        if drop:
            drop()


@pytest.mark.postgis
@needs_pg
@pytest.mark.parametrize("database", ["postgresql"], indirect=True)
def test_concurrent_upgrades_of_one_database_all_succeed_and_create_one_business_per_seller(pre_m7):
    """Every worker of every instance runs the schema work at start-up: four processes released at the
    same instant on the pre-M7 database. None may fail, and the migration must not run twice."""
    before = _snapshot(pre_m7)
    root = _current_root()
    with tempfile.TemporaryDirectory() as cwd:
        env = _env(root, pre_m7, START_AT=str(time.time() + 6))
        procs = [subprocess.Popen([sys.executable, "-c", textwrap.dedent(_BOOT)], env=env, cwd=cwd,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for _ in range(4)]
        outs = [p.communicate(timeout=240)[0] for p in procs]
    assert [p.returncode for p in procs] == [0, 0, 0, 0], [o[-600:] for o in outs]
    assert _snapshot(pre_m7) == before
    businesses, links, events = _businesses(pre_m7)
    assert len(businesses) == 3 and len({b[7] for b in businesses}) == 3
    assert len(events) == 3 and len(set(links.values())) == 2 and None not in links.values()
