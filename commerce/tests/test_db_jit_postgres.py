"""Commerce's PostgreSQL connections run with JIT off (2026-12-16).

Found during the development-seed volume run: row-level-security subplans inflate the planner's cost estimates past
``jit_above_cost`` (default 100 000), so with the server default ``jit = on`` a listing-variant lookup whose plan is a
constant-false one-time filter paid 5–11 s of JIT compilation (10 481 ms vs 38 ms with JIT off). ``core/database.py
connect_args`` now adds ``-c jit=off`` to every pooled connection (the application engine and every purpose engine)
unless ``settings.db_jit`` is set. DISPOSABLE PostgreSQL only.
"""
import pytest
from sqlalchemy import create_engine, text

from PE.commerce.core import database
from PE.commerce.core.config import settings

from .operations_pg_support import build_database, drop_database
from .test_schema_postgis import _PG_URL

pytestmark = pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set")


@pytest.fixture(scope="module")
def it():
    db = build_database("jitoff")
    try:
        yield db
    finally:
        drop_database(db)


def _engine(it):
    url = it.url(it.role("commerce_app"))
    return create_engine(url, connect_args=database.connect_args(url.render_as_string(hide_password=False)))


def test_every_commerce_connection_runs_with_jit_off(it):
    assert settings.db_jit is False
    eng = _engine(it)
    try:
        with eng.connect() as c:
            assert c.execute(text("SHOW jit")).scalar() == "off"
            assert c.execute(text("SELECT current_user")).scalar() == it.role("commerce_app")
    finally:
        eng.dispose()


def test_the_server_setting_is_kept_when_db_jit_is_true(it, monkeypatch):
    monkeypatch.setattr(settings, "db_jit", True)
    args = database.connect_args("postgresql+psycopg2://x@127.0.0.1:5432/y")
    assert "jit" not in args.get("options", "")


def test_the_rls_guarded_variant_lookup_is_not_jit_compiled(it):
    """The query shape the volume run measured: no JIT section in the plan with the Commerce connection settings."""
    eng = _engine(it)
    try:
        with eng.connect() as c:
            plan = "\n".join(r[0] for r in c.execute(text(
                "EXPLAIN (ANALYZE, COSTS ON) SELECT * FROM listing_variants WHERE id IN (NULL) AND (1 != 1)")))
        assert "JIT:" not in plan, plan
    finally:
        eng.dispose()
