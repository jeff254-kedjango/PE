"""Row-level security and guards of the core shop operations (M9 / WP-C9) — part of core/rls.py's policy set.

Plain literal SQL (a policy is a literal predicate, or ``"<column> IN "`` followed by one of the two literal
sub-selects below; no statement is built from input). The same boundary as the API (core/shop_context.py and the
services), enforced by PostgreSQL for whoever holds the runtime credential:

  * the principal is the DATABASE-VERIFIED assertion's (``commerce_principal()``) — never a setting;
  * the OPERATORS of a shop are the Owner of its business (``businesses.owner_user_uuid``) and every person with a
    membership IN FORCE that covers the shop — business-wide, or that shop — judged at ``statement_timestamp()``,
    exactly as core/rls_governance.py judges a membership: a revoked or ended membership opens nothing on the next
    statement. A business-level record (suppliers) is reached by the Owner and by BUSINESS-WIDE members only;
  * a CUSTOMER reaches its own basket and its own shop orders, and may move stock only for the lines of its own
    order that is being placed or cancelled (the guards bound it);
  * the ledger, the transfers, the publication history, the order lines and the fulfilment history are APPEND-ONLY
    for every role (ops/db/privileges.py COMMERCE.append_only revokes UPDATE / DELETE from the runtime roles; the
    statement triggers below refuse the owner as well).

What the database does NOT decide: which ROLE or duty profile may run an operation. That is the permission engine's
(core/permissions.py — an Owner-approved grid is not something a policy can read); the database keeps the TENANT
boundary — which shop, which business, which person.

Who reaches what (policies for commerce_app; PUBLIC where rows are published; no purpose role is named):

  shop_settings, shop_opening_hours, shop_hours_exceptions   read: everybody (published). write: operators.
  listing_variants      read: when its listing is visible. write: operators; a customer — stock only (guard).
  listings (+)          a DRAFT is read by operators only (core/rls.py pe_public_read: every other status, as
                        before). + operators insert / update; + the customer's stock movement of its own shop order.
  shops (+)             + operators update the profile and location-detail columns only (guard).
  offers                read: operators; everybody while the offer is live. write: operators.
  catalogue_events      read / append: operators, as themselves.
  inventory_ledger      read: operators. append: an operator as itself; a customer for the sale / cancellation rows of
                        its own order. Guard: the item is of the shop, the shop of the business, and ``balance_after``
                        IS the balance of the item at that moment.
  suppliers, supplier_prices   the Owner and business-wide members.
  stock_transfers       read: operators of the source or the destination. append: an operator of BOTH, as itself.
                        Guard: both shops belong to the transfer's business.
  baskets, basket_lines the customer; operators of the shop.
  shop_orders           read: the buyer; operators. insert: the buyer, ``placed``. update: through the transition
                        guard only (legal fulfilment moves; the buyer only cancels a placed order; never deleted).
  shop_order_lines      read: when the order is visible. append: the buyer, while the order is being placed.
  shop_order_events     read: when the order is visible. append: a party, as itself.
"""
from __future__ import annotations

# The shops the verified principal OPERATES: every shop of a business it owns, and every shop a membership in force
# covers. Index-driven from the principal (businesses by owner, memberships by person) — never a scan of all shops.
OPERATED_SHOPS = (
    "(SELECT s.id FROM shops s WHERE s.business_id IN (SELECT b.id FROM businesses b "
    "WHERE b.owner_user_uuid = (SELECT commerce_principal())) "
    "UNION ALL SELECT s2.id FROM memberships m JOIN shops s2 ON s2.business_id = m.business_id "
    "AND (m.shop_id IS NULL OR m.shop_id = s2.id) WHERE m.user_uuid = (SELECT commerce_principal()) "
    "AND m.revoked_at IS NULL AND (m.ends_at IS NULL OR m.ends_at > statement_timestamp()))")
# The businesses whose BUSINESS-LEVEL records the principal reaches: the Owner, or a business-wide membership.
BUSINESS_WIDE = (
    "(SELECT b.id FROM businesses b WHERE b.owner_user_uuid = (SELECT commerce_principal()) "
    "UNION ALL SELECT m.business_id FROM memberships m WHERE m.user_uuid = (SELECT commerce_principal()) "
    "AND m.shop_id IS NULL AND m.revoked_at IS NULL AND (m.ends_at IS NULL OR m.ends_at > statement_timestamp()))")

_SHOP = "shop_id IN " + OPERATED_SHOPS
_BUSINESS = "business_id IN " + BUSINESS_WIDE
_OWN_LISTING_SELLER = " AND seller_id = (SELECT sh.seller_id FROM shops sh WHERE sh.id = listings.shop_id)"
_AS_SELF = "actor_user_uuid = (SELECT commerce_principal()) AND "
_BASKET_VISIBLE = "EXISTS (SELECT 1 FROM baskets b WHERE b.id = basket_lines.basket_id)"
_BASKET_PARTY = "customer_uuid = (SELECT commerce_principal()) OR "
_ORDER_PARTY = "buyer_uuid = (SELECT commerce_principal()) OR "
# A customer appends the ledger rows of ITS OWN order only: the unit a legacy order's settlement takes (or returns),
# and the lines of its shop order when it is placed or cancelled.
_LEDGER_CUSTOMER = (
    "(reason IN ('sale', 'sale_reversal') AND reference_type = 'order' AND EXISTS ("
    "SELECT 1 FROM orders o WHERE o.id = inventory_ledger.reference_id "
    "AND o.listing_id = inventory_ledger.listing_id)) "
    "OR (reason IN ('sale', 'order_cancelled') AND reference_type = 'shop_order' AND EXISTS ("
    "SELECT 1 FROM shop_orders o WHERE o.id = inventory_ledger.reference_id "
    "AND o.buyer_uuid = (SELECT commerce_principal()) AND o.shop_id = inventory_ledger.shop_id))")
_ORDER_EVENT_PARTY = (
    "actor_user_uuid = (SELECT commerce_principal()) AND EXISTS (SELECT 1 FROM shop_orders o "
    "WHERE o.id = shop_order_events.order_id AND o.shop_id = shop_order_events.shop_id)")

# (table, policy name, command, USING, WITH CHECK, to)
OPERATIONS_POLICIES: tuple[tuple, ...] = (
    # --- branch settings and hours: published; written by the shop's operators ----------------------------------
    ("shop_settings", "pe_public_read", "SELECT", "true", None, "public"),
    ("shop_settings", "pe_operator_insert", "INSERT", None, _SHOP, "app"),
    ("shop_settings", "pe_operator_update", "UPDATE", _SHOP, _SHOP, "app"),
    ("shop_opening_hours", "pe_public_read", "SELECT", "true", None, "public"),
    ("shop_opening_hours", "pe_operator_insert", "INSERT", None, _SHOP, "app"),
    ("shop_opening_hours", "pe_operator_update", "UPDATE", _SHOP, _SHOP, "app"),
    ("shop_opening_hours", "pe_operator_delete", "DELETE", _SHOP, None, "app"),
    ("shop_hours_exceptions", "pe_public_read", "SELECT", "true", None, "public"),
    ("shop_hours_exceptions", "pe_operator_insert", "INSERT", None, _SHOP, "app"),
    ("shop_hours_exceptions", "pe_operator_update", "UPDATE", _SHOP, _SHOP, "app"),
    ("shop_hours_exceptions", "pe_operator_delete", "DELETE", _SHOP, None, "app"),

    # --- listings / shops: what M9 adds to the M7 policies of core/rls.py ----------------------------------------
    ("listings", "pe_operator_read", "SELECT", _SHOP, None, "app"),                    # drafts, for operators
    ("listings", "pe_operator_insert", "INSERT", None, _SHOP + _OWN_LISTING_SELLER, "app"),
    ("listings", "pe_operator_update", "UPDATE", _SHOP, _SHOP + _OWN_LISTING_SELLER, "app"),
    # The customer placing (or cancelling, while still placed) its own shop order moves the stock of that order's
    # items — nothing else: trg_listings_party_write_guard bounds the change to the ordered quantity.
    ("listings", "pe_shop_order_buyer_stock_update", "UPDATE",
     "id IN (SELECT l.listing_id FROM shop_order_lines l WHERE l.order_id IN (SELECT o.id FROM shop_orders o "
     "WHERE o.buyer_uuid = (SELECT commerce_principal()) AND o.fulfilment_status = 'placed'))",
     "id IN (SELECT l.listing_id FROM shop_order_lines l WHERE l.order_id IN (SELECT o.id FROM shop_orders o "
     "WHERE o.buyer_uuid = (SELECT commerce_principal()) AND o.fulfilment_status = 'placed'))", "app"),
    ("shops", "pe_operator_update", "UPDATE", "id IN " + OPERATED_SHOPS, "id IN " + OPERATED_SHOPS, "app"),

    # --- variants ------------------------------------------------------------------------------------------------
    ("listing_variants", "pe_listing_visible_read", "SELECT",
     "EXISTS (SELECT 1 FROM listings l WHERE l.id = listing_variants.listing_id)", None, "public"),
    ("listing_variants", "pe_operator_insert", "INSERT", None, _SHOP, "app"),
    ("listing_variants", "pe_operator_update", "UPDATE", _SHOP, _SHOP, "app"),
    ("listing_variants", "pe_shop_order_buyer_stock_update", "UPDATE",
     "id IN (SELECT l.variant_id FROM shop_order_lines l WHERE l.order_id IN (SELECT o.id FROM shop_orders o "
     "WHERE o.buyer_uuid = (SELECT commerce_principal()) AND o.fulfilment_status = 'placed'))",
     "id IN (SELECT l.variant_id FROM shop_order_lines l WHERE l.order_id IN (SELECT o.id FROM shop_orders o "
     "WHERE o.buyer_uuid = (SELECT commerce_principal()) AND o.fulfilment_status = 'placed'))", "app"),

    # --- publication history (append-only) -----------------------------------------------------------------------
    ("catalogue_events", "pe_operator_select", "SELECT", _SHOP, None, "app"),
    ("catalogue_events", "pe_operator_insert", "INSERT", None, _AS_SELF + _SHOP, "app"),

    # --- offers: live ones are published -------------------------------------------------------------------------
    ("offers", "pe_live_read", "SELECT", "ended_at IS NULL AND starts_at <= now() AND ends_at > now()", None,
     "public"),
    ("offers", "pe_operator_select", "SELECT", _SHOP, None, "app"),
    ("offers", "pe_operator_insert", "INSERT", None, _SHOP, "app"),
    ("offers", "pe_operator_update", "UPDATE", _SHOP, _SHOP, "app"),

    # --- the inventory ledger (append-only) ----------------------------------------------------------------------
    ("inventory_ledger", "pe_operator_select", "SELECT", _SHOP, None, "app"),
    ("inventory_ledger", "pe_actor_insert", "INSERT", None,
     _AS_SELF + "(" + _SHOP + " OR " + _LEDGER_CUSTOMER + ")", "app"),

    # --- suppliers: business-level, private ----------------------------------------------------------------------
    ("suppliers", "pe_business_select", "SELECT", _BUSINESS, None, "app"),
    ("suppliers", "pe_business_insert", "INSERT", None, _BUSINESS, "app"),
    ("suppliers", "pe_business_update", "UPDATE", _BUSINESS, _BUSINESS, "app"),
    ("supplier_prices", "pe_business_select", "SELECT", _BUSINESS, None, "app"),
    ("supplier_prices", "pe_business_insert", "INSERT", None, _BUSINESS, "app"),
    ("supplier_prices", "pe_business_update", "UPDATE", _BUSINESS, _BUSINESS, "app"),
    ("supplier_prices", "pe_business_delete", "DELETE", _BUSINESS, None, "app"),

    # --- transfers (append-only): an operator of BOTH branches ---------------------------------------------------
    ("stock_transfers", "pe_operator_select", "SELECT",
     "from_shop_id IN " + OPERATED_SHOPS + " OR to_shop_id IN " + OPERATED_SHOPS, None, "app"),
    ("stock_transfers", "pe_operator_insert", "INSERT", None,
     _AS_SELF + "from_shop_id IN " + OPERATED_SHOPS + " AND to_shop_id IN " + OPERATED_SHOPS, "app"),

    # --- baskets: the customer, and the operators of the shop ----------------------------------------------------
    ("baskets", "pe_party_select", "SELECT", _BASKET_PARTY + _SHOP, None, "app"),
    ("baskets", "pe_customer_insert", "INSERT", None, "customer_uuid = (SELECT commerce_principal())", "app"),
    ("baskets", "pe_party_update", "UPDATE", _BASKET_PARTY + _SHOP, _BASKET_PARTY + _SHOP, "app"),
    ("basket_lines", "pe_basket_select", "SELECT", _BASKET_VISIBLE, None, "app"),
    ("basket_lines", "pe_basket_insert", "INSERT", None, _BASKET_VISIBLE, "app"),
    ("basket_lines", "pe_basket_update", "UPDATE", _BASKET_VISIBLE, _BASKET_VISIBLE, "app"),
    ("basket_lines", "pe_basket_delete", "DELETE", _BASKET_VISIBLE, None, "app"),

    # --- shop orders ---------------------------------------------------------------------------------------------
    ("shop_orders", "pe_party_select", "SELECT", _ORDER_PARTY + _SHOP, None, "app"),
    ("shop_orders", "pe_buyer_insert", "INSERT", None,
     "buyer_uuid = (SELECT commerce_principal()) AND fulfilment_status = 'placed'", "app"),
    ("shop_orders", "pe_party_update", "UPDATE", _ORDER_PARTY + _SHOP, _ORDER_PARTY + _SHOP, "app"),
    ("shop_order_lines", "pe_order_select", "SELECT",
     "EXISTS (SELECT 1 FROM shop_orders o WHERE o.id = shop_order_lines.order_id)", None, "app"),
    ("shop_order_lines", "pe_buyer_insert", "INSERT", None,
     "EXISTS (SELECT 1 FROM shop_orders o WHERE o.id = shop_order_lines.order_id "
     "AND o.buyer_uuid = (SELECT commerce_principal()) AND o.fulfilment_status = 'placed' "
     "AND o.shop_id = shop_order_lines.shop_id)", "app"),
    ("shop_order_events", "pe_order_select", "SELECT",
     "EXISTS (SELECT 1 FROM shop_orders o WHERE o.id = shop_order_events.order_id)", None, "app"),
    ("shop_order_events", "pe_party_insert", "INSERT", None, _ORDER_EVENT_PARTY, "app"),
)

# (table, trigger, function, pg_trigger.tgtype) — registered in ops/db/privileges.py COMMERCE.guards, so a production
# start-up refuses a database without one of them (tests/test_operations_isolation_postgres.py keeps the lists equal).
# tgtype: ROW 1 | BEFORE 2 | INSERT 4 | DELETE 8 | UPDATE 16 | TRUNCATE 32.
OPERATIONS_GUARDS: tuple[tuple[str, str, str, int], ...] = (
    ("inventory_ledger", "trg_inventory_ledger_append_only", "commerce_append_only", 2 | 8 | 16 | 32),
    ("inventory_ledger", "trg_inventory_ledger_guard", "inventory_ledger_guard", 1 | 2 | 4),
    ("stock_transfers", "trg_stock_transfers_append_only", "commerce_append_only", 2 | 8 | 16 | 32),
    ("stock_transfers", "trg_stock_transfers_guard", "stock_transfers_guard", 1 | 2 | 4),
    ("catalogue_events", "trg_catalogue_events_append_only", "commerce_append_only", 2 | 8 | 16 | 32),
    ("shop_order_lines", "trg_shop_order_lines_append_only", "commerce_append_only", 2 | 8 | 16 | 32),
    ("shop_order_events", "trg_shop_order_events_append_only", "commerce_append_only", 2 | 8 | 16 | 32),
    ("shop_orders", "trg_shop_orders_guard", "shop_orders_guard", 1 | 2 | 8 | 16),
    ("listing_variants", "trg_listing_variants_party_write_guard", "listing_variants_party_write_guard", 1 | 2 | 16),
    ("shops", "trg_shops_member_write_guard", "shops_member_write_guard", 1 | 2 | 16),
)

# Plain plpgsql running with the CALLER's rights (never SECURITY DEFINER): each reads only rows the acting
# principal's own policies show it. ``commerce_append_only()`` is core/rls_governance.py's (installed before these).
OPERATIONS_GUARD_DDL: tuple[str, ...] = (
    # ---- "the verified principal operates this shop": its business's Owner, or a membership in force ------------
    r"""
CREATE OR REPLACE FUNCTION commerce_operates_shop(target text) RETURNS boolean LANGUAGE sql STABLE
SET search_path = pg_catalog, public AS $fn$
    SELECT EXISTS (SELECT 1 FROM shops s JOIN businesses b ON b.id = s.business_id
                    WHERE s.id = target AND b.owner_user_uuid = commerce_principal())
        OR EXISTS (SELECT 1 FROM shops s JOIN memberships m ON m.business_id = s.business_id
                    WHERE s.id = target AND m.user_uuid = commerce_principal()
                      AND (m.shop_id IS NULL OR m.shop_id = s.id)
                      AND m.revoked_at IS NULL AND (m.ends_at IS NULL OR m.ends_at > now()))
$fn$
""",
    # ---- the ledger: a row describes the item it names, in the shop and business it names, with THE balance ------
    r"""
CREATE OR REPLACE FUNCTION inventory_ledger_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
DECLARE
    p   text := commerce_principal();
    li  record;
    bal integer;
BEGIN
    SELECT l.shop_id, l.stock_qty INTO li FROM listings l WHERE l.id = NEW.listing_id;
    IF NOT FOUND OR li.shop_id IS DISTINCT FROM NEW.shop_id THEN
        RAISE EXCEPTION 'inventory_ledger: the item is not an item of the shop' USING ERRCODE = '23514';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM shops s WHERE s.id = NEW.shop_id AND s.business_id = NEW.business_id) THEN
        RAISE EXCEPTION 'inventory_ledger: the shop is not a shop location of the business' USING ERRCODE = '23514';
    END IF;
    IF NEW.variant_id IS NOT NULL THEN
        SELECT v.stock_qty INTO bal FROM listing_variants v
         WHERE v.id = NEW.variant_id AND v.listing_id = NEW.listing_id;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'inventory_ledger: the variant is not a variant of the item' USING ERRCODE = '23514';
        END IF;
    ELSE
        bal := li.stock_qty;
    END IF;
    IF bal IS DISTINCT FROM NEW.balance_after THEN
        RAISE EXCEPTION 'inventory_ledger: balance_after is not the balance of the item (write the balance and its ledger row together)'
            USING ERRCODE = '23514';
    END IF;
    IF p IS NOT NULL AND NEW.actor_user_uuid IS DISTINCT FROM p THEN
        RAISE EXCEPTION 'inventory_ledger: a stock change is attributed to the verified person' USING ERRCODE = '42501';
    END IF;
    IF NEW.reason IN ('transfer_out', 'transfer_in') THEN
        IF NEW.reference_type IS DISTINCT FROM 'transfer' OR NOT EXISTS (
                SELECT 1 FROM stock_transfers t WHERE t.id = NEW.reference_id
                   AND t.business_id = NEW.business_id AND t.quantity = abs(NEW.delta)
                   AND t.actor_user_uuid = NEW.actor_user_uuid
                   AND ((NEW.reason = 'transfer_out' AND NEW.delta < 0 AND t.from_shop_id = NEW.shop_id
                         AND t.from_listing_id = NEW.listing_id AND t.from_variant_id IS NOT DISTINCT FROM NEW.variant_id)
                     OR (NEW.reason = 'transfer_in' AND NEW.delta > 0 AND t.to_shop_id = NEW.shop_id
                         AND t.to_listing_id = NEW.listing_id AND t.to_variant_id IS NOT DISTINCT FROM NEW.variant_id)))
        THEN
            RAISE EXCEPTION 'inventory_ledger: a transfer row names its transfer, its side, its quantity and its person'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END $fn$
""",
    r"""
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_inventory_ledger_guard'
                      AND tgrelid = 'inventory_ledger'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_inventory_ledger_guard BEFORE INSERT ON inventory_ledger
            FOR EACH ROW EXECUTE FUNCTION inventory_ledger_guard();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_inventory_ledger_append_only'
                      AND tgrelid = 'inventory_ledger'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_inventory_ledger_append_only BEFORE UPDATE OR DELETE OR TRUNCATE
            ON inventory_ledger FOR EACH STATEMENT EXECUTE FUNCTION commerce_append_only();
    END IF;
END $$
""",
    # ---- transfers: between two branches of ONE business, by the verified person --------------------------------
    r"""
CREATE OR REPLACE FUNCTION stock_transfers_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
DECLARE
    p text := commerce_principal();
BEGIN
    IF NOT EXISTS (SELECT 1 FROM shops s WHERE s.id = NEW.from_shop_id AND s.business_id = NEW.business_id)
       OR NOT EXISTS (SELECT 1 FROM shops s WHERE s.id = NEW.to_shop_id AND s.business_id = NEW.business_id) THEN
        RAISE EXCEPTION 'stock_transfers: a transfer is between two shop locations of the same business'
            USING ERRCODE = '23514';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM listings l WHERE l.id = NEW.from_listing_id AND l.shop_id = NEW.from_shop_id)
       OR NOT EXISTS (SELECT 1 FROM listings l WHERE l.id = NEW.to_listing_id AND l.shop_id = NEW.to_shop_id) THEN
        RAISE EXCEPTION 'stock_transfers: each side names an item of its own shop' USING ERRCODE = '23514';
    END IF;
    IF p IS NOT NULL AND NEW.actor_user_uuid IS DISTINCT FROM p THEN
        RAISE EXCEPTION 'stock_transfers: a transfer is attributed to the verified person' USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END $fn$
""",
    r"""
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_stock_transfers_guard'
                      AND tgrelid = 'stock_transfers'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_stock_transfers_guard BEFORE INSERT ON stock_transfers
            FOR EACH ROW EXECUTE FUNCTION stock_transfers_guard();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_stock_transfers_append_only'
                      AND tgrelid = 'stock_transfers'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_stock_transfers_append_only BEFORE UPDATE OR DELETE OR TRUNCATE
            ON stock_transfers FOR EACH STATEMENT EXECUTE FUNCTION commerce_append_only();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_catalogue_events_append_only'
                      AND tgrelid = 'catalogue_events'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_catalogue_events_append_only BEFORE UPDATE OR DELETE OR TRUNCATE
            ON catalogue_events FOR EACH STATEMENT EXECUTE FUNCTION commerce_append_only();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_shop_order_lines_append_only'
                      AND tgrelid = 'shop_order_lines'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_shop_order_lines_append_only BEFORE UPDATE OR DELETE OR TRUNCATE
            ON shop_order_lines FOR EACH STATEMENT EXECUTE FUNCTION commerce_append_only();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_shop_order_events_append_only'
                      AND tgrelid = 'shop_order_events'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_shop_order_events_append_only BEFORE UPDATE OR DELETE OR TRUNCATE
            ON shop_order_events FOR EACH STATEMENT EXECUTE FUNCTION commerce_append_only();
    END IF;
END $$
""",
    # ---- shop orders: the fulfilment machine, for every writer. The price snapshot and the parties never change;
    #      only a legal move is made; the buyer only cancels its own placed order; nothing is deleted --------------
    r"""
CREATE OR REPLACE FUNCTION shop_orders_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
DECLARE
    p     text := commerce_principal();
    legal boolean;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'shop_orders: an order is never deleted (it is cancelled)' USING ERRCODE = '42501';
    END IF;
    IF (to_jsonb(NEW) - 'fulfilment_status' - 'cancel_reason' - 'cancelled_by' - 'cancelled_role' - 'cancelled_at'
            - 'version' - 'updated_at')
       IS DISTINCT FROM (to_jsonb(OLD) - 'fulfilment_status' - 'cancel_reason' - 'cancelled_by' - 'cancelled_role'
            - 'cancelled_at' - 'version' - 'updated_at') THEN
        RAISE EXCEPTION 'shop_orders: what was ordered, by whom, where and at which price is not changed'
            USING ERRCODE = '42501';
    END IF;
    IF NEW.version < OLD.version THEN
        RAISE EXCEPTION 'shop_orders: the version never goes back' USING ERRCODE = '42501';
    END IF;
    IF NEW.fulfilment_status = OLD.fulfilment_status THEN
        IF (NEW.cancel_reason, NEW.cancelled_by, NEW.cancelled_role, NEW.cancelled_at)
           IS DISTINCT FROM (OLD.cancel_reason, OLD.cancelled_by, OLD.cancelled_role, OLD.cancelled_at) THEN
            RAISE EXCEPTION 'shop_orders: a cancellation is recorded with the move to cancelled, once'
                USING ERRCODE = '42501';
        END IF;
        RETURN NEW;
    END IF;
    legal := CASE OLD.fulfilment_status
        WHEN 'placed'     THEN NEW.fulfilment_status IN ('accepted', 'cancelled')
        WHEN 'accepted'   THEN NEW.fulfilment_status IN ('prepared', 'cancelled')
        WHEN 'prepared'   THEN NEW.fulfilment_status IN ('ready', 'cancelled')
        WHEN 'ready'      THEN NEW.fulfilment_status = 'cancelled'
                               OR (NEW.fulfilment_status = 'collected' AND OLD.fulfilment_method = 'collection')
                               OR (NEW.fulfilment_status = 'dispatched' AND OLD.fulfilment_method = 'delivery')
        WHEN 'dispatched' THEN NEW.fulfilment_status = 'delivered'
        ELSE false END;
    IF NOT legal THEN
        RAISE EXCEPTION 'shop_orders: % -> % is not a move of the fulfilment machine', OLD.fulfilment_status,
            NEW.fulfilment_status USING ERRCODE = '42501';
    END IF;
    IF p IS NOT NULL THEN
        IF NOT commerce_operates_shop(OLD.shop_id) AND NOT (OLD.buyer_uuid = p AND OLD.fulfilment_status = 'placed'
                AND NEW.fulfilment_status = 'cancelled') THEN
            RAISE EXCEPTION 'shop_orders: the customer only cancels its own order, and only while it is placed'
                USING ERRCODE = '42501';
        END IF;
        IF NEW.fulfilment_status = 'cancelled' AND NEW.cancelled_by IS DISTINCT FROM p THEN
            RAISE EXCEPTION 'shop_orders: a cancellation names the verified person who cancelled' USING ERRCODE = '42501';
        END IF;
    END IF;
    RETURN NEW;
END $fn$
""",
    r"""
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_shop_orders_guard'
                      AND tgrelid = 'shop_orders'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_shop_orders_guard BEFORE UPDATE OR DELETE ON shop_orders
            FOR EACH ROW EXECUTE FUNCTION shop_orders_guard();
    END IF;
END $$
""",
    # ---- variants: an operator changes a variant (never its item or shop); a customer only moves its stock, by at
    #      most the quantity of its own order that is being placed or cancelled ------------------------------------
    r"""
CREATE OR REPLACE FUNCTION listing_variants_party_write_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
DECLARE
    p text := commerce_principal();
    q integer;
BEGIN
    IF NEW.listing_id IS DISTINCT FROM OLD.listing_id OR NEW.shop_id IS DISTINCT FROM OLD.shop_id
       OR NEW.business_id IS DISTINCT FROM OLD.business_id THEN
        RAISE EXCEPTION 'listing_variants: a variant never changes its item, shop or business' USING ERRCODE = '23514';
    END IF;
    IF p IS NULL OR commerce_operates_shop(OLD.shop_id) THEN
        RETURN NEW;
    END IF;
    IF (to_jsonb(NEW) - 'stock_qty' - 'updated_at') IS DISTINCT FROM (to_jsonb(OLD) - 'stock_qty' - 'updated_at') THEN
        RAISE EXCEPTION 'listing_variants: only the shop changes a variant; a customer ordering moves its stock'
            USING ERRCODE = '42501';
    END IF;
    SELECT COALESCE(sum(l.quantity), 0) INTO q FROM shop_order_lines l JOIN shop_orders o ON o.id = l.order_id
     WHERE l.variant_id = OLD.id AND o.buyer_uuid = p AND o.fulfilment_status = 'placed';
    IF abs(NEW.stock_qty - OLD.stock_qty) > q THEN
        RAISE EXCEPTION 'listing_variants: a customer moves the stock of a variant by the quantity it ordered, no more'
            USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END $fn$
""",
    r"""
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_listing_variants_party_write_guard'
                      AND tgrelid = 'listing_variants'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_listing_variants_party_write_guard BEFORE UPDATE ON listing_variants
            FOR EACH ROW EXECUTE FUNCTION listing_variants_party_write_guard();
    END IF;
END $$
""",
    # ---- shops: a MEMBER (not the Owner) edits the published profile and the location details — never the point,
    #      the building association, the handle, the seller or the business ----------------------------------------
    r"""
CREATE OR REPLACE FUNCTION shops_member_write_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
DECLARE
    p text := commerce_principal();
BEGIN
    IF p IS NULL
       OR EXISTS (SELECT 1 FROM sellers s WHERE s.id = OLD.seller_id AND s.user_uuid = p)
       OR EXISTS (SELECT 1 FROM businesses b WHERE b.id = OLD.business_id AND b.owner_user_uuid = p) THEN
        RETURN NEW;
    END IF;
    IF (to_jsonb(NEW) - 'name' - 'description' - 'contact' - 'avatar_url' - 'banner_url' - 'hero_media' - 'category'
            - 'floor' - 'unit' - 'shop_number' - 'entrance' - 'wayfinding')
       IS DISTINCT FROM (to_jsonb(OLD) - 'name' - 'description' - 'contact' - 'avatar_url' - 'banner_url'
            - 'hero_media' - 'category' - 'floor' - 'unit' - 'shop_number' - 'entrance' - 'wayfinding') THEN
        RAISE EXCEPTION 'shops: a member edits the profile and the location details only (the point, the building association, the handle and the ownership are the Owner''s and the twin''s)'
            USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END $fn$
""",
    r"""
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_shops_member_write_guard'
                      AND tgrelid = 'shops'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_shops_member_write_guard BEFORE UPDATE ON shops
            FOR EACH ROW EXECUTE FUNCTION shops_member_write_guard();
    END IF;
END $$
""",
)

# ----------------------------- additive schema evolution (core/database.py _ADDITIVE_DDL) -----------------------------
# Applied by the migration credential after create_all (which makes the NEW tables), in the one transaction of the
# additive list. Every statement is idempotent; nothing is dropped, renamed or reset.
#   1) the four listings columns (constant defaults: every existing listing stays PUBLISHED, a product, no variants);
#   2) a listing that had been soft-deleted before M9 (is_active = false) is 'removed' — it was never public again;
#   3) stock is never negative for every writer. NOT VALID: existing rows are not rewritten or re-checked;
#   4) the index of the seller console's list by status;
#   5) THE OPENING BALANCE: one ledger row per existing product listing equal to its current quantity — inserted
#      only where the listing has no ledger row yet, so it runs once per listing and never again (every later change
#      writes its own row). No quantity is changed.
OPERATIONS_ADDITIVE_DDL: tuple[str, ...] = (
    "ALTER TABLE listings ADD COLUMN IF NOT EXISTS catalogue_status VARCHAR(16) NOT NULL DEFAULT 'published'",
    "ALTER TABLE listings ADD COLUMN IF NOT EXISTS product_category VARCHAR(40)",
    "ALTER TABLE listings ADD COLUMN IF NOT EXISTS item_kind VARCHAR(16) NOT NULL DEFAULT 'product'",
    "ALTER TABLE listings ADD COLUMN IF NOT EXISTS has_variants BOOLEAN NOT NULL DEFAULT false",
    "UPDATE listings SET catalogue_status = 'removed' WHERE is_active = false AND catalogue_status = 'published'",
    "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_listings_stock_nonnegative' "
    "AND conrelid = 'listings'::regclass) THEN "
    "ALTER TABLE listings ADD CONSTRAINT ck_listings_stock_nonnegative CHECK (stock_qty >= 0) NOT VALID; "
    "END IF; END $$",
    "CREATE INDEX IF NOT EXISTS ix_listings_shop_status ON listings (shop_id, catalogue_status)",
    "INSERT INTO inventory_ledger (business_id, shop_id, listing_id, variant_id, delta, balance_after, reason, "
    "actor_user_uuid, actor_kind, note, created_at) "
    "SELECT s.business_id, l.shop_id, l.id, NULL, l.stock_qty, l.stock_qty, 'opening_balance', "
    "'commerce schema upgrade (M9)', 'migration', 'opening balance: the quantity on hand when the ledger began', now() "
    "FROM listings l JOIN shops s ON s.id = l.shop_id "
    "WHERE l.post_kind = 'product' AND l.has_variants = false AND l.stock_qty >= 0 "
    "AND NOT EXISTS (SELECT 1 FROM inventory_ledger g WHERE g.listing_id = l.id)",
)
