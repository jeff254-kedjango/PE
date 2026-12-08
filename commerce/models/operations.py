"""Core shop operations (M9 / WP-C9): what a business runs each BRANCH with, day to day.

Identity (binding, as in WP-C7 / WP-C8): ``business_id`` is the business, ``shop_id`` one shop location / branch of
it, ``wsp_id`` the building — three different things. A branch-level record carries ``shop_id`` (and, denormalised,
the ``business_id`` of that shop: the row policies of core/rls_operations.py read both); a business-level record
carries ``business_id`` only. Nothing here stores a building, and every ``*_user_uuid`` / ``*_by`` is a Weespas
subject (the verified token ``sub``) — never a foreign key, never a credential.

  shop_settings            a branch's settings: timezone and what it offers (collection / delivery, preparation time).
                           No row = the defaults. No delivery charge exists (M10 owns money).
  shop_opening_hours       the weekly schedule: intervals per weekday, minutes of the shop's local day. An interval
                           whose close is not after its open runs overnight into the next day.
  shop_hours_exceptions    one date-specific exception per shop and date: closed, or one interval; it REPLACES the
                           weekly schedule of that date (core/opening_hours.py).
  listing_variants         the variants (size / colour / pack …) of a catalogue item — the item IS the listing
                           (models/listing.py). Each has its own price and stock.
  catalogue_events         the publication history of an item (created, published, withdrawn, …). Append-only.
  offers                   a general discount rule of ONE shop: percent or amount off, for the shop, an item or a
                           variant, in a validity window. At most one reduction applies to a line (services/pricing.py).
  inventory_ledger         every stock change: signed delta, resulting balance, reason, the acting person, time, and
                           an optional reference (order / shop_order / transfer / supplier). APPEND-ONLY for every
                           role: a mistake is corrected by a compensating row.
  suppliers, supplier_prices   a business's suppliers and what they charge — private to the business.
  stock_transfers          a movement between two branches of the SAME business; its two ledger rows reference it.
                           Append-only.
  baskets, basket_lines    one active basket per customer per shop; lines are (item, variant, quantity). A basket
                           holds no stock and no price: prices are computed by the server on every read.
  shop_orders              the order a basket became: many lines, a FULFILMENT state machine, the cancellation's
                           reason and responsible person. NOT money: no payment, no receipt, no financial record
                           (WP-C10). Beside — not instead of — the legacy single-listing ``orders`` (models/order.py).
  shop_order_lines         the price snapshot of each line (list price, unit price, the reduction applied, line
                           total). Append-only: a later price or offer change never alters an order.
  shop_order_events        the fulfilment history (each state, notes; who, role, when). Append-only.
"""
from __future__ import annotations

import uuid

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, Date, DateTime, ForeignKey, Index, Integer, String, Text,
    UniqueConstraint, text,
)
from sqlalchemy.sql import func

from PE.commerce.core.database import Base, utcnow


def _id() -> str:
    return str(uuid.uuid4())


def _bigint():
    # BIGINT on PostgreSQL; plain INTEGER on SQLite (only a rowid-aliased INTEGER PRIMARY KEY auto-increments there).
    return BigInteger().with_variant(Integer, "sqlite")


NOTE_MAX = 300
DEFAULT_TIMEZONE = "Africa/Nairobi"

# ----------------------------- branch settings and hours (F-18, F-24) -----------------------------
FULFILMENT_COLLECTION, FULFILMENT_DELIVERY = "collection", "delivery"
FULFILMENT_METHODS = (FULFILMENT_COLLECTION, FULFILMENT_DELIVERY)


class ShopSettings(Base):
    __tablename__ = "shop_settings"

    shop_id = Column(String, ForeignKey("shops.id"), primary_key=True)
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False, index=True)
    timezone = Column(String(64), nullable=False, default=DEFAULT_TIMEZONE, server_default=DEFAULT_TIMEZONE)
    collection_offered = Column(Boolean, nullable=False, default=True, server_default="true")
    delivery_offered = Column(Boolean, nullable=False, default=False, server_default="false")
    preparation_minutes = Column(Integer, nullable=True)
    updated_by = Column(String, nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())

    __table_args__ = (
        CheckConstraint("collection_offered OR delivery_offered", name="ck_shop_settings_a_method"),
        CheckConstraint("preparation_minutes IS NULL OR (preparation_minutes >= 0 AND preparation_minutes <= 10080)",
                        name="ck_shop_settings_preparation"),
    )


class ShopOpeningHours(Base):
    __tablename__ = "shop_opening_hours"

    id = Column(String, primary_key=True, default=_id)
    shop_id = Column(String, ForeignKey("shops.id"), nullable=False, index=True)
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False)
    weekday = Column(Integer, nullable=False)                    # 0 = Monday … 6 = Sunday
    opens_minute = Column(Integer, nullable=False)               # minutes after local midnight, 0 … 1439
    closes_minute = Column(Integer, nullable=False)              # <= opens_minute: overnight, ends the NEXT day

    __table_args__ = (
        UniqueConstraint("shop_id", "weekday", "opens_minute", name="uq_shop_opening_hours_start"),
        CheckConstraint("weekday >= 0 AND weekday <= 6", name="ck_shop_opening_hours_weekday"),
        CheckConstraint("opens_minute >= 0 AND opens_minute <= 1439 AND closes_minute >= 0 AND closes_minute <= 1439",
                        name="ck_shop_opening_hours_minutes"),
    )


class ShopHoursException(Base):
    __tablename__ = "shop_hours_exceptions"

    id = Column(String, primary_key=True, default=_id)
    shop_id = Column(String, ForeignKey("shops.id"), nullable=False, index=True)
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False)
    on_date = Column(Date, nullable=False)                       # a LOCAL date of the shop
    is_closed = Column(Boolean, nullable=False, default=True, server_default="true")
    opens_minute = Column(Integer, nullable=True)
    closes_minute = Column(Integer, nullable=True)
    note = Column(String(200), nullable=True)
    updated_by = Column(String, nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("shop_id", "on_date", name="uq_shop_hours_exceptions_date"),
        CheckConstraint("(is_closed AND opens_minute IS NULL AND closes_minute IS NULL) OR (NOT is_closed AND "
                        "opens_minute IS NOT NULL AND closes_minute IS NOT NULL AND opens_minute >= 0 AND "
                        "opens_minute <= 1439 AND closes_minute >= 0 AND closes_minute <= 1439)",
                        name="ck_shop_hours_exceptions_shape"),
    )


# ----------------------------- catalogue: variants, history, offers (F-19 … F-21) -----------------------------
VARIANT_NAME_MAX = 80
VARIANT_SKU_MAX = 64
VARIANT_LIMIT = 50


class ListingVariant(Base):
    __tablename__ = "listing_variants"

    id = Column(String, primary_key=True, default=_id)
    listing_id = Column(String, ForeignKey("listings.id"), nullable=False, index=True)
    shop_id = Column(String, ForeignKey("shops.id"), nullable=False, index=True)
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False)
    name = Column(String(VARIANT_NAME_MAX), nullable=False)
    attributes = Column(Text, nullable=True)                     # JSON object: {"size": "M", "colour": "Blue"}
    sku = Column(String(VARIANT_SKU_MAX), nullable=True)
    price_cents = Column(Integer, nullable=False)
    stock_qty = Column(Integer, nullable=False, default=0, server_default="0")
    position = Column(Integer, nullable=False, default=0, server_default="0")
    is_active = Column(Boolean, nullable=False, default=True, server_default="true")
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("listing_id", "name", name="uq_listing_variants_name"),
        CheckConstraint("stock_qty >= 0", name="ck_listing_variants_stock_nonnegative"),
        CheckConstraint("price_cents >= 1", name="ck_listing_variants_price"),
    )


EVENT_CREATED, EVENT_UPDATED, EVENT_PUBLISHED, EVENT_WITHDRAWN, EVENT_REMOVED = (
    "created", "updated", "published", "withdrawn", "removed")
EVENT_VARIANT_ADDED, EVENT_VARIANT_UPDATED, EVENT_VARIANT_ARCHIVED = (
    "variant_added", "variant_updated", "variant_archived")
CATALOGUE_EVENTS = (EVENT_CREATED, EVENT_UPDATED, EVENT_PUBLISHED, EVENT_WITHDRAWN, EVENT_REMOVED,
                    EVENT_VARIANT_ADDED, EVENT_VARIANT_UPDATED, EVENT_VARIANT_ARCHIVED)


class CatalogueEvent(Base):
    """Append-only (grants + trigger): who created, changed, published or withdrew an item, and when."""
    __tablename__ = "catalogue_events"

    id = Column(_bigint(), primary_key=True, autoincrement=True)
    listing_id = Column(String, ForeignKey("listings.id"), nullable=False, index=True)
    shop_id = Column(String, ForeignKey("shops.id"), nullable=False, index=True)
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False)
    event = Column(String(24), nullable=False)
    from_status = Column(String(16), nullable=True)
    to_status = Column(String(16), nullable=True)
    actor_user_uuid = Column(String, nullable=False)
    actor_role = Column(String(16), nullable=False)
    note = Column(String(NOTE_MAX), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())


OFFER_PERCENT, OFFER_AMOUNT = "percent", "amount"
OFFER_KINDS = (OFFER_PERCENT, OFFER_AMOUNT)
OFFER_PERCENT_MAX = 95
OFFER_LIMIT = 50


class Offer(Base):
    __tablename__ = "offers"

    id = Column(String, primary_key=True, default=_id)
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False)
    shop_id = Column(String, ForeignKey("shops.id"), nullable=False, index=True)
    listing_id = Column(String, ForeignKey("listings.id"), nullable=True, index=True)   # NULL: the whole shop
    variant_id = Column(String, ForeignKey("listing_variants.id"), nullable=True)
    name = Column(String(80), nullable=False)
    kind = Column(String(8), nullable=False)
    percent_off = Column(Integer, nullable=True)
    amount_off_cents = Column(Integer, nullable=True)
    starts_at = Column(DateTime(timezone=True), nullable=False)
    ends_at = Column(DateTime(timezone=True), nullable=False)
    created_by = Column(String, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())
    ended_by = Column(String, nullable=True)
    ended_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("(kind = 'percent' AND percent_off >= 1 AND percent_off <= 95 AND amount_off_cents IS NULL) "
                        "OR (kind = 'amount' AND amount_off_cents >= 1 AND percent_off IS NULL)",
                        name="ck_offers_value"),
        CheckConstraint("ends_at > starts_at", name="ck_offers_window"),
        CheckConstraint("variant_id IS NULL OR listing_id IS NOT NULL", name="ck_offers_scope"),
        CheckConstraint("(ended_at IS NULL AND ended_by IS NULL) OR (ended_at IS NOT NULL AND ended_by IS NOT NULL)",
                        name="ck_offers_ended"),
        Index("ix_offers_shop_window", "shop_id", "ends_at"),
    )


# ----------------------------- inventory (F-22) -----------------------------
# The fixed vocabulary of a ledger row's reason. Sign rules: services/inventory.py REASON_SIGN.
REASON_OPENING = "opening_balance"
REASON_RECEIVED, REASON_RETURNED, REASON_DAMAGED, REASON_LOST, REASON_FOUND = (
    "received", "returned_to_supplier", "damaged", "lost", "found")
REASON_CORRECTION, REASON_STOCK_TAKE = "correction", "stock_take"
REASON_MANUAL, REASON_BULK = "manual_adjustment", "bulk_update"
REASON_VARIANT_CONVERSION = "variant_conversion"
REASON_TRANSFER_OUT, REASON_TRANSFER_IN = "transfer_out", "transfer_in"
REASON_SALE, REASON_SALE_REVERSAL, REASON_ORDER_CANCELLED = "sale", "sale_reversal", "order_cancelled"
LEDGER_REASONS = (
    REASON_OPENING, REASON_RECEIVED, REASON_RETURNED, REASON_DAMAGED, REASON_LOST, REASON_FOUND, REASON_CORRECTION,
    REASON_STOCK_TAKE, REASON_MANUAL, REASON_BULK, REASON_VARIANT_CONVERSION, REASON_TRANSFER_OUT,
    REASON_TRANSFER_IN, REASON_SALE, REASON_SALE_REVERSAL, REASON_ORDER_CANCELLED)

REF_ORDER, REF_SHOP_ORDER, REF_TRANSFER, REF_SUPPLIER = "order", "shop_order", "transfer", "supplier"
LEDGER_REFERENCES = (REF_ORDER, REF_SHOP_ORDER, REF_TRANSFER, REF_SUPPLIER)

ACTOR_OWNER, ACTOR_MANAGER, ACTOR_STAFF, ACTOR_CUSTOMER, ACTOR_SYSTEM, ACTOR_MIGRATION = (
    "owner", "manager", "staff", "customer", "system", "migration")
ACTOR_KINDS = (ACTOR_OWNER, ACTOR_MANAGER, ACTOR_STAFF, ACTOR_CUSTOMER, ACTOR_SYSTEM, ACTOR_MIGRATION)
MIGRATION_ACTOR = "commerce schema upgrade (M9)"


class InventoryLedger(Base):
    """APPEND-ONLY for every role (no UPDATE / DELETE grant for a runtime role; a statement trigger refuses it for
    the owner too). ``balance_after`` is the balance of the stock-holding unit — the variant, or the listing when it
    has none — right after this change; a database guard refuses a row whose balance is not the unit's."""
    __tablename__ = "inventory_ledger"

    id = Column(_bigint(), primary_key=True, autoincrement=True)
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False)
    shop_id = Column(String, ForeignKey("shops.id"), nullable=False)
    listing_id = Column(String, ForeignKey("listings.id"), nullable=False)
    variant_id = Column(String, ForeignKey("listing_variants.id"), nullable=True)
    delta = Column(Integer, nullable=False)
    balance_after = Column(Integer, nullable=False)
    reason = Column(String(24), nullable=False)
    actor_user_uuid = Column(String, nullable=False)
    actor_kind = Column(String(12), nullable=False)
    reference_type = Column(String(12), nullable=True)
    reference_id = Column(String, nullable=True)
    note = Column(String(NOTE_MAX), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())

    __table_args__ = (
        CheckConstraint("balance_after >= 0", name="ck_inventory_ledger_balance"),
        CheckConstraint("reason IN ('opening_balance', 'received', 'returned_to_supplier', 'damaged', 'lost', "
                        "'found', 'correction', 'stock_take', 'manual_adjustment', 'bulk_update', "
                        "'variant_conversion', 'transfer_out', 'transfer_in', 'sale', 'sale_reversal', "
                        "'order_cancelled')", name="ck_inventory_ledger_reason"),
        CheckConstraint("actor_kind IN ('owner', 'manager', 'staff', 'customer', 'system', 'migration')",
                        name="ck_inventory_ledger_actor_kind"),
        CheckConstraint("(reference_type IS NULL AND reference_id IS NULL) OR (reference_type IN ('order', "
                        "'shop_order', 'transfer', 'supplier') AND reference_id IS NOT NULL)",
                        name="ck_inventory_ledger_reference"),
        CheckConstraint("delta <> 0 OR reason = 'opening_balance'", name="ck_inventory_ledger_delta"),
        Index("ix_inventory_ledger_shop", "shop_id", "id"),
        Index("ix_inventory_ledger_item", "listing_id", "variant_id", "id"),
        Index("ix_inventory_ledger_reference", "reference_type", "reference_id"),
        # No INSERT … RETURNING for this table: PostgreSQL applies the SELECT policies to a row an INSERT returns, and
        # a CUSTOMER appends the sale rows of its own order without being allowed to READ the ledger (the balance
        # is the shop's). The id is taken from the sequence first, then the row is inserted.
        {"implicit_returning": False},
    )


class Supplier(Base):
    __tablename__ = "suppliers"

    id = Column(String, primary_key=True, default=_id)
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False, index=True)
    name = Column(String(160), nullable=False)
    name_key = Column(String(160), nullable=False)               # lower-cased, whitespace-collapsed
    contact_name = Column(String(160), nullable=True)
    phone = Column(String(40), nullable=True)
    email = Column(String(255), nullable=True)
    notes = Column(String(1000), nullable=True)
    is_active = Column(Boolean, nullable=False, default=True, server_default="true")
    created_by = Column(String, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())

    __table_args__ = (UniqueConstraint("business_id", "name_key", name="uq_suppliers_business_name"),)


class SupplierPrice(Base):
    __tablename__ = "supplier_prices"

    id = Column(String, primary_key=True, default=_id)
    supplier_id = Column(String, ForeignKey("suppliers.id"), nullable=False, index=True)
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False, index=True)
    listing_id = Column(String, ForeignKey("listings.id"), nullable=False)
    variant_id = Column(String, ForeignKey("listing_variants.id"), nullable=True)
    item_key = Column(String(80), nullable=False)                # "<listing_id>:<variant_id or ''>"
    cost_cents = Column(Integer, nullable=False)
    currency = Column(String(3), nullable=False, default="KES", server_default="KES")
    note = Column(String(200), nullable=True)
    updated_by = Column(String, nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("supplier_id", "item_key", name="uq_supplier_prices_item"),
        CheckConstraint("cost_cents >= 0", name="ck_supplier_prices_cost"),
    )


class StockTransfer(Base):
    """Append-only. Both shops belong to ``business_id`` (a database guard, whoever writes)."""
    __tablename__ = "stock_transfers"

    id = Column(String, primary_key=True, default=_id)
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False, index=True)
    from_shop_id = Column(String, ForeignKey("shops.id"), nullable=False, index=True)
    to_shop_id = Column(String, ForeignKey("shops.id"), nullable=False, index=True)
    from_listing_id = Column(String, ForeignKey("listings.id"), nullable=False)
    from_variant_id = Column(String, ForeignKey("listing_variants.id"), nullable=True)
    to_listing_id = Column(String, ForeignKey("listings.id"), nullable=False)
    to_variant_id = Column(String, ForeignKey("listing_variants.id"), nullable=True)
    quantity = Column(Integer, nullable=False)
    actor_user_uuid = Column(String, nullable=False)
    actor_kind = Column(String(12), nullable=False)
    note = Column(String(NOTE_MAX), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())

    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_stock_transfers_quantity"),
        CheckConstraint("from_shop_id <> to_shop_id", name="ck_stock_transfers_shops_differ"),
    )


# ----------------------------- baskets and shop orders (F-23) -----------------------------
BASKET_ACTIVE, BASKET_CHECKED_OUT, BASKET_ABANDONED = "active", "checked_out", "abandoned"
BASKET_LINE_LIMIT = 50
QUANTITY_MAX = 999


class Basket(Base):
    __tablename__ = "baskets"

    id = Column(String, primary_key=True, default=_id)
    shop_id = Column(String, ForeignKey("shops.id"), nullable=False, index=True)
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False)
    customer_uuid = Column(String, nullable=False, index=True)
    customer_name = Column(String(255), nullable=True)           # display-name snapshot of the token's name claim
    status = Column(String(16), nullable=False, default=BASKET_ACTIVE, server_default=BASKET_ACTIVE)
    shop_order_id = Column(String, nullable=True)                # the order it became
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())

    __table_args__ = (
        CheckConstraint("status IN ('active', 'checked_out', 'abandoned')", name="ck_baskets_status"),
        # ONE active basket per customer per shop.
        Index("uq_baskets_active_customer_shop", "customer_uuid", "shop_id", unique=True,
              postgresql_where=text("status = 'active'"), sqlite_where=text("status = 'active'")),
    )


class BasketLine(Base):
    __tablename__ = "basket_lines"

    id = Column(String, primary_key=True, default=_id)
    basket_id = Column(String, ForeignKey("baskets.id"), nullable=False, index=True)
    listing_id = Column(String, ForeignKey("listings.id"), nullable=False)
    variant_id = Column(String, ForeignKey("listing_variants.id"), nullable=True)
    item_key = Column(String(80), nullable=False)                # "<listing_id>:<variant_id or ''>"
    quantity = Column(Integer, nullable=False)
    set_by = Column(String, nullable=False)                      # who last set the line (the customer or a member)
    assisted = Column(Boolean, nullable=False, default=False, server_default="false")
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("basket_id", "item_key", name="uq_basket_lines_item"),
        CheckConstraint("quantity >= 1 AND quantity <= 999", name="ck_basket_lines_quantity"),
    )


# The FULFILMENT machine of a shop order (services/shop_orders.py TRANSITIONS; the database guard of
# core/rls_operations.py repeats it). It is not a settlement machine: no state here means "paid".
ORDER_PLACED, ORDER_ACCEPTED, ORDER_PREPARED, ORDER_READY = "placed", "accepted", "prepared", "ready"
ORDER_DISPATCHED, ORDER_DELIVERED, ORDER_COLLECTED, ORDER_CANCELLED = (
    "dispatched", "delivered", "collected", "cancelled")
ORDER_STATES = (ORDER_PLACED, ORDER_ACCEPTED, ORDER_PREPARED, ORDER_READY, ORDER_DISPATCHED, ORDER_DELIVERED,
                ORDER_COLLECTED, ORDER_CANCELLED)
ORDER_TERMINAL = (ORDER_DELIVERED, ORDER_COLLECTED, ORDER_CANCELLED)
ORDER_CANCELLABLE = (ORDER_PLACED, ORDER_ACCEPTED, ORDER_PREPARED, ORDER_READY)


class ShopOrder(Base):
    __tablename__ = "shop_orders"

    id = Column(String, primary_key=True, default=_id)
    shop_id = Column(String, ForeignKey("shops.id"), nullable=False, index=True)
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False)
    buyer_uuid = Column(String, nullable=False, index=True)
    buyer_name = Column(String(255), nullable=True)
    basket_id = Column(String, ForeignKey("baskets.id"), nullable=False, unique=True)
    fulfilment_method = Column(String(12), nullable=False)
    fulfilment_status = Column(String(12), nullable=False, default=ORDER_PLACED, server_default=ORDER_PLACED)
    currency = Column(String(3), nullable=False)
    subtotal_cents = Column(Integer, nullable=False)             # sum of list price x quantity
    discount_cents = Column(Integer, nullable=False)             # subtotal - total
    total_cents = Column(Integer, nullable=False)                # sum of the line totals
    line_count = Column(Integer, nullable=False)
    customer_note = Column(String(500), nullable=True)
    cancel_reason = Column(String(NOTE_MAX), nullable=True)
    cancelled_by = Column(String, nullable=True)
    cancelled_role = Column(String(12), nullable=True)
    cancelled_at = Column(DateTime(timezone=True), nullable=True)
    version = Column(Integer, nullable=False, default=0, server_default="0")
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())

    __table_args__ = (
        CheckConstraint("fulfilment_method IN ('collection', 'delivery')", name="ck_shop_orders_method"),
        CheckConstraint("fulfilment_status IN ('placed', 'accepted', 'prepared', 'ready', 'dispatched', "
                        "'delivered', 'collected', 'cancelled')", name="ck_shop_orders_status"),
        CheckConstraint("(fulfilment_status = 'cancelled' AND cancel_reason IS NOT NULL AND cancelled_by IS NOT NULL "
                        "AND cancelled_role IS NOT NULL AND cancelled_at IS NOT NULL) OR (fulfilment_status <> "
                        "'cancelled' AND cancel_reason IS NULL AND cancelled_by IS NULL AND cancelled_role IS NULL "
                        "AND cancelled_at IS NULL)", name="ck_shop_orders_cancellation"),
        CheckConstraint("total_cents >= 0 AND subtotal_cents >= total_cents AND discount_cents = subtotal_cents - "
                        "total_cents AND line_count >= 1", name="ck_shop_orders_totals"),
        Index("ix_shop_orders_shop_created", "shop_id", "created_at"),
        Index("ix_shop_orders_buyer_created", "buyer_uuid", "created_at"),
    )


class ShopOrderLine(Base):
    """Append-only: the price snapshot of a line as it was computed at checkout."""
    __tablename__ = "shop_order_lines"

    id = Column(String, primary_key=True, default=_id)
    order_id = Column(String, ForeignKey("shop_orders.id"), nullable=False, index=True)
    shop_id = Column(String, ForeignKey("shops.id"), nullable=False)
    listing_id = Column(String, ForeignKey("listings.id"), nullable=False, index=True)
    variant_id = Column(String, ForeignKey("listing_variants.id"), nullable=True, index=True)
    position = Column(Integer, nullable=False, default=0, server_default="0")
    title = Column(String(200), nullable=False)
    variant_name = Column(String(VARIANT_NAME_MAX), nullable=True)
    quantity = Column(Integer, nullable=False)
    list_price_cents = Column(Integer, nullable=False)
    unit_price_cents = Column(Integer, nullable=False)
    offer_kind = Column(String(12), nullable=True)               # 'offer' | 'flash_sale' | NULL
    offer_id = Column(String, nullable=True)
    offer_name = Column(String(80), nullable=True)
    discount_cents = Column(Integer, nullable=False, default=0, server_default="0")   # per unit
    line_total_cents = Column(Integer, nullable=False)

    __table_args__ = (
        CheckConstraint("quantity >= 1 AND quantity <= 999", name="ck_shop_order_lines_quantity"),
        CheckConstraint("unit_price_cents >= 1 AND list_price_cents >= unit_price_cents AND discount_cents = "
                        "list_price_cents - unit_price_cents AND line_total_cents = unit_price_cents * quantity",
                        name="ck_shop_order_lines_price"),
    )


ORDER_EVENT_NOTE = "note"


class ShopOrderEvent(Base):
    """Append-only: the fulfilment history of a shop order (each state reached, and notes)."""
    __tablename__ = "shop_order_events"

    id = Column(_bigint(), primary_key=True, autoincrement=True)
    order_id = Column(String, ForeignKey("shop_orders.id"), nullable=False, index=True)
    shop_id = Column(String, ForeignKey("shops.id"), nullable=False)
    seq = Column(Integer, nullable=False)
    event = Column(String(12), nullable=False)                   # a state of ORDER_STATES, or 'note'
    from_status = Column(String(12), nullable=True)
    to_status = Column(String(12), nullable=True)
    actor_user_uuid = Column(String, nullable=False)
    actor_role = Column(String(12), nullable=False)              # customer | owner | manager | staff
    note = Column(String(500), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())

    __table_args__ = (UniqueConstraint("order_id", "seq", name="uq_shop_order_events_seq"),)


def item_key(listing_id: str, variant_id: str | None) -> str:
    return f"{listing_id}:{variant_id or ''}"
