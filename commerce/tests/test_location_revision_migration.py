"""WP-C7 hardening — the schema change behind the result ↔ shop-state binding, on EXISTING databases.

``shops.location_revision`` (NOT NULL, 0 for every existing shop), the trigger that counts every change
of a shop's point, and ``shop_building_reviews.shop_source_state`` (nullable). Proven like the M7
migration (tests/test_business_migration.py, whose harness this file reuses): a database built and
filled by an EARLIER release's own code — the M7 release this hardening follows, and the last release
before M7 — is upgraded by the current ``create_tables()`` (what ``db_migrate apply`` runs), on BOTH
engines:

  * additive: every shop keeps its id and every earlier value, every row count is unchanged;
  * every existing shop starts at revision 0 and the trigger is in force afterwards — for any writer;
  * idempotent: a second boot changes nothing (same columns, one trigger, same revisions);
  * parity: the upgraded database has the columns and the trigger a fresh install has.

PostgreSQL additionally: four processes upgrading the same database at once all succeed; and, under
the production privilege model, a start-up refuses a database whose trigger is missing or disabled
until the migration process repairs it.

The PostgreSQL cases need COMMERCE_TEST_PG_URL (CI provides one and forbids the skip).
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import textwrap
import time
import uuid

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

from tests import test_business_migration as M7
from tests import test_privilege_separation_postgres as SEP
from tests.test_business_migration import ENGINES, database, needs_pg  # noqa: F401  (database is a fixture)

M7_RELEASE = "3a43f04"         # WP-C7 as delivered: businesses, shops.business_id — no location_revision
TRIGGER = "trg_shops_location_revision"


@pytest.fixture(params=[M7_RELEASE, M7.PRE_M7])
def earlier(request, database, tmp_path):
    """``database`` as an earlier release built and filled it (three shops, each with a point)."""
    root = M7._extract(request.param, tmp_path / request.param)
    M7._run(root, database, M7._BOOT)
    M7._run(root, database, M7._SEED)
    eng = create_engine(database)
    assert "location_revision" not in {c["name"] for c in inspect(eng).get_columns("shops")}     # really earlier
    eng.dispose()
    return database


# 2026-12-05 (OD-27, core/rls.py): shops carries a second guard, trg_shops_business_immutable (a shop never changes
# business). The triggers of ``shops`` are now both, in name order — on every engine and after every boot.
from PE.commerce.core.rls import SHOPS_BUSINESS_TRIGGER  # noqa: E402

SHOPS_TRIGGERS = sorted([TRIGGER, SHOPS_BUSINESS_TRIGGER])
# M9 / WP-C9 (retained, schema of the current release — core/rls_operations.py OPERATIONS_GUARDS): on PostgreSQL
# `shops` also carries the operations guards installed with row-level security. Derived from the project's own
# definition, not restated here. (SQLite installs no row-security guards.)
from PE.commerce.core.rls_operations import OPERATIONS_GUARDS  # noqa: E402

SHOPS_TRIGGERS_PG = sorted(SHOPS_TRIGGERS + [g[1] for g in OPERATIONS_GUARDS if g[0] == "shops"])


def _expected(url: str) -> list:
    return SHOPS_TRIGGERS_PG if url.startswith("postgresql") else SHOPS_TRIGGERS


def _triggers(url: str) -> list:
    """The triggers on ``shops`` from the engine's own catalogue: name, and (PostgreSQL) whether it is
    enabled, when it fires and the function it calls."""
    eng = create_engine(url)
    with eng.connect() as c:
        if eng.dialect.name == "sqlite":
            rows = c.execute(text("SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'shops' "
                                  "ORDER BY name")).all()
        else:
            rows = c.execute(text(
                "SELECT t.tgname, t.tgenabled, t.tgtype, p.proname, p.prosrc FROM pg_trigger t "
                "JOIN pg_proc p ON p.oid = t.tgfoid WHERE t.tgrelid = 'shops'::regclass AND NOT t.tgisinternal "
                "ORDER BY 1")).all()
    eng.dispose()
    return [tuple(r) for r in rows]


def _columns(url: str) -> dict:
    eng = create_engine(url)
    insp = inspect(eng)
    out = {t: sorted((c["name"], c["nullable"]) for c in insp.get_columns(t))
           for t in ("shops", "shop_building_reviews")}
    eng.dispose()
    return out


def _revisions(url: str) -> dict:
    eng = create_engine(url)
    with eng.connect() as c:
        out = dict(c.execute(text("SELECT id, location_revision FROM shops ORDER BY id")).all())
    eng.dispose()
    return out


def _exec(url: str, sql: str, **params) -> None:
    eng = create_engine(url)
    with eng.begin() as c:
        c.execute(text(sql), params)
    eng.dispose()


@pytest.mark.parametrize("database", ENGINES, indirect=True)
def test_an_existing_database_gains_the_revision_additively_and_idempotently(earlier):
    before = M7._snapshot(earlier)
    M7._run(M7._current_root(), earlier, M7._BOOT)                  # the current release boots on it

    after = M7._snapshot(earlier)
    assert after["shops"] == before["shops"] and after["geog"] == before["geog"]      # every earlier value of every shop
    assert after["sellers"] == before["sellers"] and after["listings"] == before["listings"]
    for table, count in before["counts"].items():
        assert after["counts"][table] == count, table
    assert _revisions(earlier) == {"shop-1": 0, "shop-2": 0, "shop-3": 0}             # the state as found is revision 0
    columns = _columns(earlier)
    assert ("location_revision", False) in columns["shops"]
    assert ("shop_source_state", True) in columns["shop_building_reviews"]
    triggers = _triggers(earlier)
    assert [t[0] for t in triggers] == _expected(earlier)

    # in force for any writer: a move counts, the details do not, the count cannot be wound back
    _exec(earlier, "UPDATE shops SET name = 'renamed' WHERE id = 'shop-1'")
    _exec(earlier, "UPDATE shops SET lat = lat + 0.01 WHERE id = 'shop-2'")
    _exec(earlier, "UPDATE shops SET lat = lat + 0.01 WHERE id = 'shop-3'")
    _exec(earlier, "UPDATE shops SET lng = lng + 0.01, location_revision = 0 WHERE id = 'shop-3'")
    _exec(earlier, "UPDATE shops SET location_revision = -5 WHERE id = 'shop-3'")
    assert _revisions(earlier) == {"shop-1": 0, "shop-2": 1, "shop-3": 2}

    M7._run(M7._current_root(), earlier, M7._BOOT)                  # every later boot
    assert _triggers(earlier) == triggers and _columns(earlier) == columns
    assert _revisions(earlier) == {"shop-1": 0, "shop-2": 1, "shop-3": 2}             # never reset by a boot


@pytest.mark.parametrize("database", ENGINES, indirect=True)
def test_an_upgraded_database_and_a_fresh_one_hold_the_same_columns_and_trigger(earlier, tmp_path):
    M7._run(M7._current_root(), earlier, M7._BOOT)
    if earlier.startswith("sqlite"):
        fresh, drop = f"sqlite:///{tmp_path / 'fresh.db'}", None
    else:
        name = "cmig_" + uuid.uuid4().hex[:10]
        admin = create_engine(M7._PG_URL, isolation_level="AUTOCOMMIT")
        with admin.connect() as c:
            c.execute(text(f"CREATE DATABASE {name}"))
        fresh = make_url(M7._PG_URL).set(database=name).render_as_string(hide_password=False)

        def drop():
            with admin.connect() as c:
                c.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
            admin.dispose()
    try:
        M7._run(M7._current_root(), fresh, M7._BOOT)
        assert _columns(earlier) == _columns(fresh)
        assert _triggers(earlier) == _triggers(fresh) and [t[0] for t in _triggers(fresh)] == _expected(fresh)
        # and a shop written on the fresh database by the current models behaves the same
        M7._run(M7._current_root(), fresh, M7._SEED)
        assert _revisions(fresh) == {"shop-1": 0, "shop-2": 0, "shop-3": 0}
        _exec(fresh, "UPDATE shops SET lat = NULL, lng = NULL, location_status = 'unmapped' WHERE id = 'shop-2'")
        assert _revisions(fresh)["shop-2"] == 1
    finally:
        if drop:
            drop()


@pytest.mark.postgis
@needs_pg
@pytest.mark.parametrize("database", ["postgresql"], indirect=True)
def test_concurrent_upgrades_install_the_revision_and_one_trigger(earlier):
    """Every worker of every instance runs the schema work at start-up: four at the same instant."""
    root = M7._current_root()
    with tempfile.TemporaryDirectory() as cwd:
        env = M7._env(root, earlier, START_AT=str(time.time() + 6))
        procs = [subprocess.Popen([sys.executable, "-c", textwrap.dedent(M7._BOOT)], env=env, cwd=cwd,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for _ in range(4)]
        outs = [p.communicate(timeout=240)[0] for p in procs]
    assert [p.returncode for p in procs] == [0, 0, 0, 0], [o[-600:] for o in outs]
    assert [t[0] for t in _triggers(earlier)] == _expected(earlier)
    assert _revisions(earlier) == {"shop-1": 0, "shop-2": 0, "shop-3": 0}


@pytest.mark.postgis
@needs_pg
def test_production_start_up_refuses_a_database_without_the_revision_trigger():
    """The binding is only as good as the count: under the production privilege model the trigger is a
    registered guard (ops/db/privileges.py COMMERCE.guards). Missing or switched off → the audit names
    it and the service does not start; the runtime role cannot do either; the migration process repairs it."""
    sep = SEP._provisioned()
    try:
        SEP._provision(sep)
        assert SEP._migrate(sep).returncode == 0
        boot = lambda: SEP._py(["-c", textwrap.dedent(SEP._BOOT)], SEP._env(sep))       # noqa: E731
        assert boot().returncode == 0

        def as_owner(sql: str) -> None:
            mig = create_engine(sep.url(sep.model.migrator))
            with mig.begin() as c:
                c.exec_driver_sql(f"SET ROLE {sep.model.owner}")
                c.exec_driver_sql(sql)
            mig.dispose()

        # the runtime credential can neither disable nor drop it, nor replace its function
        app = create_engine(sep.url(sep.app))
        for sql in (f"ALTER TABLE shops DISABLE TRIGGER {TRIGGER}", f"DROP TRIGGER {TRIGGER} ON shops",
                    "CREATE OR REPLACE FUNCTION shops_location_revision_guard() RETURNS trigger LANGUAGE plpgsql "
                    "AS $$ BEGIN RETURN NEW; END $$"):
            with pytest.raises(Exception, match="must be owner|permission denied"):
                with app.begin() as c:
                    c.exec_driver_sql(sql)
        app.dispose()

        as_owner(f"ALTER TABLE shops DISABLE TRIGGER {TRIGGER}")
        r = boot()
        assert r.returncode == 3 and f"guard {TRIGGER} on shops is DISABLED" in r.stdout, r.stdout[-2000:]
        as_owner(f"ALTER TABLE shops ENABLE TRIGGER {TRIGGER}")
        assert boot().returncode == 0

        as_owner(f"DROP TRIGGER {TRIGGER} ON shops")
        r = boot()
        assert r.returncode == 3 and f"guard {TRIGGER} on shops is MISSING" in r.stdout, r.stdout[-2000:]
        r = SEP._migrate(sep)                                       # the migration process repairs it
        assert r.returncode == 0 and "apply: OK" in r.stdout, r.stdout[-2000:] + r.stderr[-2000:]
        assert boot().returncode == 0
    finally:
        SEP._drop(sep)
