"""Commerce database readiness on real PostgreSQL + PostGIS (work packages C and D of
docs/production-readiness/DATABASE_REMEDIATION_REPORT.md).

  * the required extensions — postgis AND pg_trgm — are installed by provisioning and verified at
    start-up; a database missing pg_trgm (or both) is REFUSED in production verify mode (it used to
    be created best-effort and its absence went unnoticed), and provisioning repairs it;
  * the schema check compares 100 % of the commerce model tables / columns;
  * the transactional records carry the referential-integrity and uniqueness constraints the models
    declare (order_events → orders, one event per (order, seq), unique row hash; receipts → orders /
    sellers / listings, one receipt per order, unique receipt hash) — and the runtime role cannot
    remove them;
  * restricted-role enforcement of the append-only tables is in test_privilege_separation_postgres.py.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import privileges as P

from .test_privilege_separation_postgres import _PG_URL, _drop, _env, _migrate, _provision, _provisioned, _py

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

_VERIFY = """
from PE.commerce.core.database import engine
from PE.commerce.core.schema_check import DatabaseNotReady, verify_database
try:
    verify_database(engine)
    print("VERIFIED")
except DatabaseNotReady as exc:
    print("REFUSED " + "; ".join(exc.findings))
"""


@pytest.fixture(scope="module")
def installed():
    sep = _provisioned()
    _provision(sep)
    r = _migrate(sep)
    assert r.returncode == 0 and "apply: OK" in r.stdout, r.stdout[-2000:] + r.stderr[-3000:]
    yield sep
    _drop(sep)


def test_both_extensions_are_required_and_verified(installed):
    eng = create_engine(installed.url())
    with eng.connect() as c:
        exts = {r[0] for r in c.execute(text("SELECT extname FROM pg_extension"))}
        assert {"postgis", "pg_trgm"} <= exts
        from PE.commerce.core.schema_check import schema_findings
        stats: dict = {}
        assert schema_findings(c, stats=stats) == []
        import PE.commerce.models  # noqa: F401
        from PE.commerce.core.database import Base
        assert stats == {"tables_checked": len(Base.metadata.sorted_tables),
                         "columns_checked": sum(len(t.columns) for t in Base.metadata.sorted_tables)}
        assert P.extension_findings(c, installed.model) == []
    r = _py(["-c", _VERIFY], _env(installed))
    assert "VERIFIED" in r.stdout, r.stdout + r.stderr[-2000:]
    # The failure path: pg_trgm gone (its search indexes with it) → production start-up refuses.
    with eng.begin() as c:
        c.execute(text("DROP EXTENSION pg_trgm CASCADE"))
    r = _py(["-c", _VERIFY], _env(installed))
    assert "REFUSED" in r.stdout and "the pg_trgm extension is not installed" in r.stdout, r.stdout
    with eng.connect() as c:
        assert "required extension pg_trgm is not installed" in P.audit(c, installed.model)
    # Provisioning (superuser) installs it again; the migration re-creates the search indexes.
    _provision(installed)
    r = _migrate(installed)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    r = _py(["-c", _VERIFY], _env(installed))
    assert "VERIFIED" in r.stdout, r.stdout + r.stderr[-2000:]
    eng.dispose()


def test_a_database_without_the_extensions_is_refused():
    from sqlalchemy.engine import make_url
    name = "noext_" + uuid.uuid4().hex[:8]
    admin = create_engine(make_url(_PG_URL).set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f"CREATE DATABASE {name}"))
    try:
        eng = create_engine(make_url(_PG_URL).set(database=name))
        with eng.connect() as c:
            from PE.commerce.core.schema_check import schema_findings
            found = schema_findings(c)
        eng.dispose()
        assert "the PostGIS extension is not installed" in found
        assert any("pg_trgm extension is not installed" in f for f in found)
        assert any(f.startswith("missing table") for f in found)
    finally:
        with admin.connect() as c:
            c.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
        admin.dispose()


_REQUIRED = {
    # (table, kind, columns, referenced table)
    ("order_events", "f", ("order_id",), "orders"),
    ("order_events", "u", ("order_id", "seq"), None),
    ("order_events", "u", ("row_hash",), None),
    ("receipts", "f", ("order_id",), "orders"),
    ("receipts", "f", ("seller_id",), "sellers"),
    ("receipts", "f", ("listing_id",), "listings"),
    ("receipts", "u", ("order_id",), None),
    ("receipts", "u", ("receipt_hash",), None),
}


def test_transactional_records_carry_their_integrity_constraints(installed):
    eng = create_engine(installed.url())
    with eng.connect() as c:
        have = set()
        for table, kind, cols, ref in c.execute(text("""
                SELECT c.conrelid::regclass::text, c.contype,
                       ARRAY(SELECT a.attname FROM unnest(c.conkey) WITH ORDINALITY k(n, o)
                             JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.n ORDER BY k.o),
                       CASE WHEN c.contype = 'f' THEN c.confrelid::regclass::text END
                  FROM pg_constraint c WHERE c.conrelid IN ('order_events'::regclass, 'receipts'::regclass)
                   AND c.contype IN ('f', 'u') AND c.convalidated""")):
            have.add((table, kind, tuple(cols), ref))
    eng.dispose()
    missing = _REQUIRED - have
    assert not missing, missing
    # The runtime role cannot drop or disable them.
    app = create_engine(installed.url(installed.app), isolation_level="AUTOCOMMIT")
    for stmt in ("ALTER TABLE receipts DROP CONSTRAINT uq_receipt_order",
                 "ALTER TABLE order_events DROP CONSTRAINT uq_order_event_seq",
                 "ALTER TABLE order_events DISABLE TRIGGER ALL"):
        with pytest.raises(DBAPIError) as exc:
            with app.connect() as c:
                c.exec_driver_sql(stmt)
        assert exc.value.orig.pgcode == "42501", stmt
    app.dispose()
