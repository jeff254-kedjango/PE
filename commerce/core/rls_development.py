"""Row-level security and guards of the development-data contract (models/development.py) — part of core/rls.py's set.

Plain literal SQL (no statement is built from input), in the manner of core/rls_financial.py. What PostgreSQL
enforces, for whoever holds a credential:

  * READ: ``commerce_app`` reads synthetic_provenance and dev_shop_placements (so aggregates and reports can exclude
    synthetic data, and a development-only route may show a simulated placement); a dev_simulated_sales row is visible
    exactly when its shop order is (the shop_orders policies of the same role). No purpose role reaches any row.
  * WRITE: no runtime or purpose role writes any of the three tables (ops/db/privileges.py COMMERCE.migration_only
    revokes INSERT / UPDATE / DELETE / TRUNCATE; no write policy names commerce_app). Only the owner role — the
    migration credential — inserts, and ONLY in a database that carries a development-data marker
    (``COMMENT ON DATABASE <db> IS 'pe-demo-seed:disposable…'`` for a throwaway database, or exactly
    ``'pe-demo-seed:development'`` for the standing development environment its owner marked):
    ``commerce_dev_data_guard`` refuses every other insert, the owner's included. A production database never carries
    either marker, so no development row can be written there by anybody.
  * APPEND-ONLY: UPDATE / DELETE / TRUNCATE are refused for every role (statement trigger ``commerce_append_only``,
    core/rls_governance.py) — a provenance record, a placement or a simulated sale is never rewritten.
"""
from __future__ import annotations

from sqlalchemy import text

DEVELOPMENT_TABLES: tuple[str, ...] = ("synthetic_provenance", "dev_shop_placements", "dev_simulated_sales")
DISPOSABLE_MARKER_PREFIX = "pe-demo-seed:disposable"
DEVELOPMENT_MARKER = "pe-demo-seed:development"          # the standing development environment (set by its owner)
PROVENANCE_KINDS: tuple[str, ...] = ("account", "business", "shop", "shop_placement", "listing", "order",
                                     "simulated_sale", "review", "browsing_session", "view_event",
                                     "shop_building_link")

# (table, policy, command, using, check, to) — the tuple shape of core/rls_financial.py FINANCIAL_POLICIES.
DEVELOPMENT_POLICIES: tuple[tuple, ...] = (
    ("synthetic_provenance", "pe_read", "SELECT", "true", None, "app"),
    ("dev_shop_placements", "pe_read", "SELECT", "true", None, "app"),
    ("dev_simulated_sales", "pe_order_select", "SELECT",
     "EXISTS (SELECT 1 FROM shop_orders o WHERE o.id = dev_simulated_sales.order_id)", None, "app"),
)

# (table, trigger, function, pg_trigger.tgtype) — registered in ops/db/privileges.py COMMERCE.guards.
# tgtype: ROW 1 | BEFORE 2 | INSERT 4 | DELETE 8 | UPDATE 16 | TRUNCATE 32.
DEVELOPMENT_GUARDS: tuple[tuple[str, str, str, int], ...] = (
    ("synthetic_provenance", "trg_synthetic_provenance_append_only", "commerce_append_only", 2 | 8 | 16 | 32),
    ("synthetic_provenance", "trg_synthetic_provenance_dev_guard", "commerce_dev_data_guard", 1 | 2 | 4),
    ("dev_shop_placements", "trg_dev_shop_placements_append_only", "commerce_append_only", 2 | 8 | 16 | 32),
    ("dev_shop_placements", "trg_dev_shop_placements_dev_guard", "commerce_dev_data_guard", 1 | 2 | 4),
    ("dev_simulated_sales", "trg_dev_simulated_sales_append_only", "commerce_append_only", 2 | 8 | 16 | 32),
    ("dev_simulated_sales", "trg_dev_simulated_sales_dev_guard", "commerce_dev_data_guard", 1 | 2 | 4),
)
DEVELOPMENT_FUNCTIONS: tuple[str, ...] = ("commerce_dev_data_guard",)

# Plain plpgsql with the caller's rights (never SECURITY DEFINER). pg_database / pg_shdescription are readable by
# every role. Installed after core/rls_governance.py (which defines commerce_append_only()).
DEVELOPMENT_GUARD_DDL: tuple[str, ...] = (
    r"""
CREATE OR REPLACE FUNCTION commerce_dev_data_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
BEGIN
    IF COALESCE((SELECT shobj_description(d.oid, 'pg_database') FROM pg_database d
                  WHERE d.datname = current_database()), '') !~ '^pe-demo-seed:(disposable.*|development)$' THEN
        RAISE EXCEPTION '%: development data is written only in a database marked disposable (pe-demo-seed:disposable) or as the standing development environment (pe-demo-seed:development)',
            TG_TABLE_NAME USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END $fn$
""",
    """DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_synthetic_provenance_append_only'
                      AND tgrelid = 'synthetic_provenance'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_synthetic_provenance_append_only BEFORE UPDATE OR DELETE OR TRUNCATE
            ON synthetic_provenance FOR EACH STATEMENT EXECUTE FUNCTION commerce_append_only();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_synthetic_provenance_dev_guard'
                      AND tgrelid = 'synthetic_provenance'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_synthetic_provenance_dev_guard BEFORE INSERT
            ON synthetic_provenance FOR EACH ROW EXECUTE FUNCTION commerce_dev_data_guard();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_dev_shop_placements_append_only'
                      AND tgrelid = 'dev_shop_placements'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_dev_shop_placements_append_only BEFORE UPDATE OR DELETE OR TRUNCATE
            ON dev_shop_placements FOR EACH STATEMENT EXECUTE FUNCTION commerce_append_only();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_dev_shop_placements_dev_guard'
                      AND tgrelid = 'dev_shop_placements'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_dev_shop_placements_dev_guard BEFORE INSERT
            ON dev_shop_placements FOR EACH ROW EXECUTE FUNCTION commerce_dev_data_guard();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_dev_simulated_sales_append_only'
                      AND tgrelid = 'dev_simulated_sales'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_dev_simulated_sales_append_only BEFORE UPDATE OR DELETE OR TRUNCATE
            ON dev_simulated_sales FOR EACH STATEMENT EXECUTE FUNCTION commerce_append_only();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_dev_simulated_sales_dev_guard'
                      AND tgrelid = 'dev_simulated_sales'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_dev_simulated_sales_dev_guard BEFORE INSERT
            ON dev_simulated_sales FOR EACH ROW EXECUTE FUNCTION commerce_dev_data_guard();
    END IF;
END $$""",
    # 2026-12-17 (additive): the provenance kind 'shop_building_link' — a seeded shop linked to a DEVELOPMENT building
    # identity by the reference workflow. A table created before it carries the earlier CHECK: it is replaced by the
    # wider one (every row the old constraint admitted is admitted by the new one). Idempotent.
    """DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_synthetic_provenance_kind'
                  AND conrelid = 'synthetic_provenance'::regclass
                  AND pg_get_constraintdef(oid) NOT LIKE '%shop_building_link%') THEN
        ALTER TABLE synthetic_provenance DROP CONSTRAINT ck_synthetic_provenance_kind;
        ALTER TABLE synthetic_provenance ADD CONSTRAINT ck_synthetic_provenance_kind CHECK (entity_kind IN (
            'account', 'business', 'shop', 'shop_placement', 'listing', 'order', 'simulated_sale', 'review',
            'browsing_session', 'view_event', 'shop_building_link'));
    END IF;
END $$""",
)


def findings(conn) -> list[str]:
    """The guard function missing (the triggers themselves are COMMERCE.guards). Catalog reads only."""
    have = {r[0] for r in conn.execute(text(
        "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
        "WHERE n.nspname = current_schema() AND p.proname = ANY(:f)"), {"f": list(DEVELOPMENT_FUNCTIONS)})}
    return [f"development-data guard function {f}() is missing" for f in DEVELOPMENT_FUNCTIONS if f not in have]
