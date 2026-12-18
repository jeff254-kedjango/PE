"""Development-data contract (2026-12-16; owned by the development seeder, dev/seed/ — docs/commerce/development-seed.md).

Three tables that exist in EVERY Commerce database (so every reader can rely on their shape) and hold rows ONLY in a
database positively marked for development data (``COMMENT ON DATABASE … IS 'pe-demo-seed:disposable…'``, or — the
standing development environment — ``'pe-demo-seed:development'``); a production database never carries either:

  synthetic_provenance   one row per development-generated record (account, business, shop, placement, listing,
                         order, simulated sale, review, browsing session, view event, shop building link): WHAT was
                         generated, by which seed namespace and run. UNIQUE (entity_kind, entity_id). Append-only for
                         every role. Readable by commerce_app so rating aggregates and reports can EXCLUDE synthetic
                         data (WP-C11). ``shop_building_link`` (2026-12-17, the two-tap rule): the seeded shop
                         ``entity_id`` was linked to a DEVELOPMENT building identity by the reference workflow
                         (services/building_identity.py apply_result) — a development link, never a genuine one.
  dev_shop_placements    the SIMULATED development placement of a seeded shop at an interior point of a genuine M4
                         candidate footprint (taken from the M6 LoD1 leaf tiles). It is NOT a building link: it never
                         sets shops.wsp_id / building_identity_status, carries no wsp_id, and the reference workflow
                         never reads it (the workflow reads the shop's own point; a shop becomes linked only through
                         export → twin → apply). label = 'simulated_development_placement'.
  dev_simulated_sales    a simulated "paid" outcome of a seeded shop order. NOT money: no financial record, receipt,
                         settlement, commission or WeeStock row is written, and the order itself is never changed
                         (it does not appear paid anywhere). outcome = 'simulated_paid'.

Who writes: only the development seeder, through the MIGRATION credential of a disposable database
(ops/db/privileges.py COMMERCE.migration_only — the runtime and purpose roles may only read). The database itself
refuses an insert into any of the three tables unless the database carries the disposable marker (core/
rls_development.py ``commerce_dev_data_guard``), and the seeder refuses to run under COMMERCE_ENV=production.
"""
from __future__ import annotations

from PE.commerce.core.database import Base, utcnow
from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.sql import func

ENTITY_KINDS = ("account", "business", "shop", "shop_placement", "listing", "order", "simulated_sale", "review",
                "browsing_session", "view_event", "shop_building_link")
PLACEMENT_LABEL = "simulated_development_placement"
SIMULATED_OUTCOME = "simulated_paid"


class SyntheticProvenance(Base):
    __tablename__ = "synthetic_provenance"

    id = Column(String, primary_key=True)
    entity_kind = Column(String(24), nullable=False)
    entity_id = Column(String(255), nullable=False)
    seed_namespace = Column(String(64), nullable=False)
    seed_run_id = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("entity_kind", "entity_id", name="uq_synthetic_provenance_entity"),
        CheckConstraint("entity_kind IN ('account', 'business', 'shop', 'shop_placement', 'listing', 'order', "
                        "'simulated_sale', 'review', 'browsing_session', 'view_event', 'shop_building_link')",
                        name="ck_synthetic_provenance_kind"),
        Index("ix_synthetic_provenance_run", "seed_run_id"),
    )


class DevShopPlacement(Base):
    __tablename__ = "dev_shop_placements"

    shop_id = Column(String, ForeignKey("shops.id"), primary_key=True)
    m4_processing_run_id = Column(String(64), nullable=False)
    candidate_id = Column(String(96), nullable=False)
    county_code = Column(String(16), nullable=False)
    lat = Column(Float, nullable=False)
    lng = Column(Float, nullable=False)
    placement_method = Column(String(120), nullable=False)
    tile_ref = Column(String(160), nullable=False)
    seed_run_id = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())
    label = Column(String(40), nullable=False, default=PLACEMENT_LABEL, server_default=PLACEMENT_LABEL)

    __table_args__ = (
        CheckConstraint("label = 'simulated_development_placement'", name="ck_dev_shop_placements_label"),
        CheckConstraint("lat BETWEEN -90 AND 90 AND lng BETWEEN -180 AND 180", name="ck_dev_shop_placements_point"),
        Index("ix_dev_shop_placements_candidate", "candidate_id"),
        Index("ix_dev_shop_placements_county", "county_code"),
    )


class DevSimulatedSale(Base):
    __tablename__ = "dev_simulated_sales"

    id = Column(String, primary_key=True)
    order_id = Column(String, ForeignKey("shop_orders.id"), nullable=False)
    amount_cents = Column(Integer, nullable=False)
    currency = Column(String(3), nullable=False)
    outcome = Column(String(16), nullable=False, default=SIMULATED_OUTCOME, server_default=SIMULATED_OUTCOME)
    seed_run_id = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("order_id", name="uq_dev_simulated_sales_order"),
        CheckConstraint("outcome = 'simulated_paid'", name="ck_dev_simulated_sales_outcome"),
        CheckConstraint("amount_cents > 0", name="ck_dev_simulated_sales_amount"),
    )


# SQLite (development / tests): the same append-only rule as PostgreSQL's statement triggers (core/rls_development.py).
# (SQLite has no database marker; no runtime path writes these tables at all.)
from sqlalchemy import DDL, event

SQLITE_DEVELOPMENT_DDL: tuple[tuple[str, str], ...] = tuple(
    (table, (f"CREATE TRIGGER IF NOT EXISTS trg_{table}_append_only_{op[0].lower()} BEFORE {op} ON {table} "
             f"BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END"))
    for table in ("synthetic_provenance", "dev_shop_placements", "dev_simulated_sales") for op in ("UPDATE", "DELETE"))
_TABLES = {t.__tablename__: t.__table__ for t in (SyntheticProvenance, DevShopPlacement, DevSimulatedSale)}
for _table, _stmt in SQLITE_DEVELOPMENT_DDL:
    event.listen(_TABLES[_table], "after_create", DDL(_stmt).execute_if(dialect="sqlite"))
