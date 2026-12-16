"""Row-level security of the Commerce database (OD-27 / OD-28 — Owner-approved direction, 2026-12-05).

Every Commerce table has row-level security ENABLED and FORCED (the table owner is bound too; it has an explicit
all-rows policy, so migrations keep working and say so). Rows are reached only through the policies below — keyed by
the principal of a DATABASE-VERIFIED assertion (M7 security hardening, 2026-12-06: ``commerce_principal()`` reads
``pe_auth.claims('pe-db:commerce')`` — an RS256 assertion the Weespas session authority signed and PostgreSQL itself
verified for this transaction, ops/db/assertions.py; it no longer reads the caller-settable ``pe.principal``) — or,
for a cross-shop purpose, through that purpose's own database role. ``commerce_app`` has no BYPASSRLS, owns nothing and can SET ROLE
nothing (ops/db/privileges.py runtime_self_check); the backup role keeps BYPASSRLS (documented model: a dump is
never silently partial).

Scope classes (the policy of each table: ``POLICIES``)
  public-read          rows anyone may read (published catalogue and discovery); writes by the owner only.
                       sellers, shops, listings, reviews, listing_comments, neighbourhoods. Row-level only: the
                       COLUMNS a response carries are the API schema's (no row policy can hide a column).
  private-business     the business owner (businesses.owner_user_uuid): businesses, business_identity_events.
  private-shop         the owner of the shop (shops.seller_id → sellers.user_uuid, or shops.business_id → owner):
                       shop_building_reviews, shop_sponsored_cap_overrides (+ approved caps public),
                       shop_subscriptions (+ the follower), shop_view_events (+ the viewer's own session row),
                       boost_grants (+ LIVE grants public: the sponsored lane), boost_allowances.
  financial            buyer OR seller party: orders, receipts; order_events through its order (the
                       join policy ``EXISTS (SELECT 1 FROM orders o WHERE o.id = order_id)`` evaluates the orders
                       policy of the same role: an event is visible exactly when its order is).
  buyer / user-scoped  the user's own rows: saved_listings, comment_likes, ranking_entitlements,
                       idempotency_keys (the user is the second segment of ``scope``), listing_inquiries
                       (+ the seller whose inbox it is).
  platform / service   building_reviewer_designations (OD-30; read by the references role only);
                       service_purpose_records (WP-C8: each purpose role appends its own purpose, nobody reads).
  governance (WP-C8)   memberships, membership_invitations, permission_approvals, permission_decisions — the person,
                       the business Owner, and (approvals) a Manager whose ACTIVE membership covers the shop:
                       core/rls_governance.py.
Public AGGREGATES over private rows (save counts, follower counts, like counts, a seller inbox's last sequence) are
served by owner-owned views that expose counts only — never the rows (``VIEWS``).

The principal's policies name commerce_app ONLY (a purpose role setting a principal gains nothing); the public-read
policies name PUBLIC. Purpose roles (OD-28) get exactly their purpose's rows; nothing else names them:
  commerce_sweeper     orders pending (REQUESTED / OFFERED / COUNTERED) → EXPIRED only; their events
  commerce_references  shops (update the building reference), shop_building_reviews, business_identity_events,
                       building_reviewer_designations (read)
  commerce_staff       shop_sponsored_cap_overrides (read / decide), listing_comments (moderate)
  commerce_ranking     SETTLED orders (peer sales of the ranking card; read)
  commerce_weesstock   orders, receipts, listing_inquiries of sellers who CONSENTED (sellers.weesstock_listed; read)

What the database guarantees, and what it cannot: docs/commerce/tenant-isolation.md.
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import text

logger = logging.getLogger(__name__)

# The grammar of a principal the database accepts as a context (Weespas subjects are UUIDs) and of a heartbeat
# session id (schemas/shop_views.py HeartbeatIn: 1 – 64 printable characters). core/tenancy.py validates the same.
PRINCIPAL_PATTERN = r"[A-Za-z0-9][A-Za-z0-9._@+-]{0,254}"
VIEW_SESSION_PATTERN = r"[!-~]{1,64}"

# ----------------------------- the context functions -----------------------------
# Plain SQL functions owned by the owner role — NOT security definer. No verified assertion bound to this transaction
# (none established, another transaction's, expired, revoked key, another audience or purpose, a malformed subject)
# is NULL, and NULL matches no row: every private policy fails closed. A custom setting plays no part: whatever a
# holder of the runtime credential types with set_config, the principal is what PostgreSQL verified.
ASSERTION_AUDIENCE = "pe-db:commerce"
ASSERTION_PURPOSE = "tenant"
PRINCIPAL_BODY = (
    " SELECT CASE WHEN c ->> 'pur' = '" + ASSERTION_PURPOSE + "' AND (c ->> 'sub') ~ '^" + PRINCIPAL_PATTERN + "$' "  # nosec B608  # module constants only
    "THEN c ->> 'sub' END FROM (SELECT pe_auth.claims('" + ASSERTION_AUDIENCE + "') AS c) x ")
FUNCTIONS: tuple[str, ...] = (
    "CREATE OR REPLACE FUNCTION commerce_principal() RETURNS text LANGUAGE sql STABLE PARALLEL RESTRICTED "  # nosec B608  # constant DDL of module constants
    "SET search_path = pg_catalog, public AS $$" + PRINCIPAL_BODY + "$$",
    "CREATE OR REPLACE FUNCTION commerce_view_session() RETURNS text LANGUAGE sql STABLE PARALLEL SAFE AS $$ "  # nosec B608  # constant DDL; the only interpolated value is VIEW_SESSION_PATTERN, a module constant
    "SELECT CASE WHEN s ~ '^" + VIEW_SESSION_PATTERN + "$' THEN s END "
    "FROM (SELECT current_setting('pe.view_session', true) AS s) x $$",
)

P = "(SELECT commerce_principal())"
VS = "(SELECT commerce_view_session())"
MY_SELLERS = f"(SELECT s.id FROM sellers s WHERE s.user_uuid = {P})"  # nosec B608  # policy predicate built from module constants only; the principal comes from commerce_principal(), i.e. the database-verified assertion (pe_auth.claims), never from text built here
MY_BUSINESSES = f"(SELECT b.id FROM businesses b WHERE b.owner_user_uuid = {P})"  # nosec B608  # policy predicate built from module constants only; the principal comes from commerce_principal(), i.e. the database-verified assertion (pe_auth.claims), never from text built here
MY_SHOPS = f"(SELECT sh.id FROM shops sh WHERE sh.seller_id IN {MY_SELLERS} OR sh.business_id IN {MY_BUSINESSES})"  # nosec B608  # policy predicate built from module constants only; the principal comes from commerce_principal(), i.e. the database-verified assertion (pe_auth.claims), never from text built here
MY_LISTINGS = f"(SELECT l.id FROM listings l WHERE l.seller_id IN {MY_SELLERS})"  # nosec B608  # policy predicate built from module constants only; the principal comes from commerce_principal(), i.e. the database-verified assertion (pe_auth.claims), never from text built here
# "the order is visible to this role": a correlated primary-key probe, evaluated under the invoker's own orders
# policies. (The first form, IN (SELECT id FROM orders), computed every visible order first: 22 ms per read of
# one order's events on 20 000 orders, against 0.2 ms — tests/test_tenant_isolation_postgres.py, policy cost.)
def _order_visible(column: str) -> str:
    return f"EXISTS (SELECT 1 FROM orders o WHERE o.id = {column})"  # nosec B608  # called only with literal column names of this module
LISTED_SELLERS = "(SELECT s.id FROM sellers s WHERE s.weesstock_listed)"
OPEN = "('REQUESTED', 'OFFERED', 'COUNTERED')"

# Purpose → the role name of ops/db/privileges.py COMMERCE (unprefixed).
PURPOSE_ROLES = {"app": "commerce_app", "sweeper": "commerce_sweeper", "references": "commerce_references",
                 "staff": "commerce_staff", "ranking": "commerce_ranking", "weesstock": "commerce_weesstock"}


@dataclass(frozen=True)
class Policy:
    table: str
    name: str
    command: str                        # SELECT | INSERT | UPDATE | DELETE | ALL
    using: Optional[str] = None
    check: Optional[str] = None
    to: str = "app"                     # "app" (commerce_app: the principal's rows) | "public" | a PURPOSE_ROLES key

    def sql(self, role: str) -> str:
        out = f"CREATE POLICY {self.name} ON {self.table} AS PERMISSIVE FOR {self.command} TO {role}"
        if self.using is not None:
            out += f" USING ({self.using})"
        if self.check is not None:
            out += f" WITH CHECK ({self.check})"
        return out


def _owner_rw(table: str, using: str, *, insert: bool = True, update: bool = True, delete: bool = False,
              select: bool = True, name: str = "owner") -> list[Policy]:
    out = []
    if select:
        out.append(Policy(table, f"pe_{name}_select", "SELECT", using=using))
    if insert:
        out.append(Policy(table, f"pe_{name}_insert", "INSERT", check=using))
    if update:
        out.append(Policy(table, f"pe_{name}_update", "UPDATE", using=using, check=using))
    if delete:
        out.append(Policy(table, f"pe_{name}_delete", "DELETE", using=using))
    return out


def _public_read(table: str) -> Policy:
    return Policy(table, "pe_public_read", "SELECT", using="true", to="public")


POLICIES: tuple[Policy, ...] = (
    # --- public-read, owner-written ------------------------------------------------------------------------------
    _public_read("sellers"),
    Policy("sellers", "pe_owner_insert", "INSERT", check=f"user_uuid = {P}"),
    Policy("sellers", "pe_owner_update", "UPDATE", using=f"user_uuid = {P}", check=f"user_uuid = {P}"),

    _public_read("shops"),
    Policy("shops", "pe_owner_insert", "INSERT",
           check=f"seller_id IN {MY_SELLERS} AND business_id IN {MY_BUSINESSES}"),
    Policy("shops", "pe_owner_update", "UPDATE", using=f"seller_id IN {MY_SELLERS} OR business_id IN {MY_BUSINESSES}",
           check=f"seller_id IN {MY_SELLERS} AND business_id IN {MY_BUSINESSES}"),
    Policy("shops", "pe_references_update", "UPDATE", using="true", check="true", to="references"),

    # M9 / WP-C9 (F-21): a DRAFT catalogue item is no public row — it is read by the shop's operators only
    # (core/rls_operations.py pe_operator_read). Every other status reads as before.
    Policy("listings", "pe_public_read", "SELECT", using="catalogue_status <> 'draft'", to="public"),
    Policy("listings", "pe_owner_insert", "INSERT", check=f"seller_id IN {MY_SELLERS} AND shop_id IN {MY_SHOPS}"),
    Policy("listings", "pe_owner_update", "UPDATE", using=f"seller_id IN {MY_SELLERS}",
           check=f"seller_id IN {MY_SELLERS} AND shop_id IN {MY_SHOPS}"),
    Policy("listings", "pe_owner_delete", "DELETE", using=f"seller_id IN {MY_SELLERS}"),
    # The buyer settling a locked order takes (or, on a failed rail, returns) ONE unit of that listing's stock —
    # nothing else: trg_listings_party_write_guard refuses any other change by a non-seller.
    Policy("listings", "pe_buyer_stock_update", "UPDATE",
           using=f"id IN (SELECT o.listing_id FROM orders o WHERE o.buyer_uuid = {P} "  # nosec B608  # policy definition built from module constants only
                 "AND o.status IN ('PRICE_LOCKED', 'SETTLING'))",
           check=f"id IN (SELECT o.listing_id FROM orders o WHERE o.buyer_uuid = {P} "  # nosec B608  # policy definition built from module constants only
                 "AND o.status IN ('PRICE_LOCKED', 'SETTLING'))"),

    _public_read("reviews"),
    Policy("reviews", "pe_party_insert", "INSERT",
           check=f"reviewer_uuid = {P} AND {_order_visible('reviews.order_id')}"),

    _public_read("listing_comments"),
    Policy("listing_comments", "pe_author_insert", "INSERT", check=f"author_uuid = {P}"),
    Policy("listing_comments", "pe_listing_owner_update", "UPDATE", using=f"listing_id IN {MY_LISTINGS}",
           check=f"listing_id IN {MY_LISTINGS}"),
    Policy("listing_comments", "pe_staff_update", "UPDATE", using="true", check="true", to="staff"),

    _public_read("neighbourhoods"),

    # --- private business ----------------------------------------------------------------------------------------
    *_owner_rw("businesses", f"owner_user_uuid = {P}"),
    Policy("business_identity_events", "pe_owner_select", "SELECT", using=f"business_id IN {MY_BUSINESSES}"),
    Policy("business_identity_events", "pe_owner_insert", "INSERT", check=f"business_id IN {MY_BUSINESSES}"),
    Policy("business_identity_events", "pe_references_select", "SELECT", using="true", to="references"),
    Policy("business_identity_events", "pe_references_insert", "INSERT", check="true", to="references"),

    # --- private shop --------------------------------------------------------------------------------------------
    Policy("shop_building_reviews", "pe_owner_select", "SELECT", using=f"shop_id IN {MY_SHOPS}"),
    Policy("shop_building_reviews", "pe_owner_update", "UPDATE", using=f"shop_id IN {MY_SHOPS}",
           check=f"shop_id IN {MY_SHOPS}"),
    Policy("shop_building_reviews", "pe_references_all", "ALL", using="true", check="true", to="references"),

    Policy("shop_sponsored_cap_overrides", "pe_read", "SELECT",
           using=f"shop_id IN {MY_SHOPS} OR status = 'approved'"),
    # The owner APPLIES (a pending request with no decision); only staff decide.
    Policy("shop_sponsored_cap_overrides", "pe_owner_insert", "INSERT",
           check=f"shop_id IN {MY_SHOPS} AND status = 'pending' AND approved_cap IS NULL AND decided_by IS NULL"),
    Policy("shop_sponsored_cap_overrides", "pe_owner_update", "UPDATE", using=f"shop_id IN {MY_SHOPS}",
           check=f"shop_id IN {MY_SHOPS} AND status = 'pending' AND approved_cap IS NULL AND decided_by IS NULL"),
    Policy("shop_sponsored_cap_overrides", "pe_staff_select", "SELECT", using="true", to="staff"),
    Policy("shop_sponsored_cap_overrides", "pe_staff_update", "UPDATE", using="true", check="true", to="staff"),

    Policy("shop_subscriptions", "pe_read", "SELECT", using=f"user_uuid = {P} OR shop_id IN {MY_SHOPS}"),
    Policy("shop_subscriptions", "pe_user_insert", "INSERT", check=f"user_uuid = {P}"),
    Policy("shop_subscriptions", "pe_user_delete", "DELETE", using=f"user_uuid = {P}"),

    # Visitor telemetry: the shop's owner reads its shop's rows; a signed-in viewer its own; a visitor (signed in
    # or not) only the row of ITS heartbeat session (pe.view_session, bound by the heartbeat route alone).
    Policy("shop_view_events", "pe_read", "SELECT",
           using=f"shop_id IN {MY_SHOPS} OR viewer_uuid = {P} "
                 f"OR (session_id = {VS} AND (viewer_uuid IS NULL OR viewer_uuid = {P}))"),
    Policy("shop_view_events", "pe_visitor_insert", "INSERT",
           check=f"session_id = {VS} AND (viewer_uuid IS NULL OR viewer_uuid = {P})"),
    Policy("shop_view_events", "pe_visitor_update", "UPDATE",
           using=f"session_id = {VS} AND (viewer_uuid IS NULL OR viewer_uuid = {P})",
           check=f"session_id = {VS} AND (viewer_uuid IS NULL OR viewer_uuid = {P})"),

    Policy("boost_grants", "pe_read", "SELECT",
           using=f"seller_id IN {MY_SELLERS} OR (started_at <= now() AND expires_at > now())"),
    *_owner_rw("boost_grants", f"seller_id IN {MY_SELLERS}", select=False, delete=True),
    *_owner_rw("boost_allowances", f"seller_id IN {MY_SELLERS}", delete=True),

    # --- financial -----------------------------------------------------------------------------------------------
    Policy("orders", "pe_party_select", "SELECT", using=f"buyer_uuid = {P} OR seller_id IN {MY_SELLERS}"),
    Policy("orders", "pe_buyer_insert", "INSERT", check=f"buyer_uuid = {P}"),
    Policy("orders", "pe_party_update", "UPDATE", using=f"buyer_uuid = {P} OR seller_id IN {MY_SELLERS}",
           check=f"buyer_uuid = {P} OR seller_id IN {MY_SELLERS}"),
    Policy("orders", "pe_sweeper_select", "SELECT", using=f"status IN {OPEN[:-1]}, 'EXPIRED')", to="sweeper"),
    Policy("orders", "pe_sweeper_expire", "UPDATE", using=f"status IN {OPEN}", check="status = 'EXPIRED'",
           to="sweeper"),
    Policy("orders", "pe_ranking_select", "SELECT", using="status = 'SETTLED'", to="ranking"),
    Policy("orders", "pe_weesstock_select", "SELECT", using=f"seller_id IN {LISTED_SELLERS}", to="weesstock"),

    Policy("order_events", "pe_order_select", "SELECT", using=_order_visible("order_events.order_id")),
    Policy("order_events", "pe_order_insert", "INSERT", check=_order_visible("order_events.order_id")),
    Policy("order_events", "pe_sweeper_select", "SELECT", using=_order_visible("order_events.order_id"), to="sweeper"),
    Policy("order_events", "pe_sweeper_insert", "INSERT", check=_order_visible("order_events.order_id"), to="sweeper"),

    Policy("receipts", "pe_party_select", "SELECT", using=f"buyer_uuid = {P} OR seller_id IN {MY_SELLERS}"),
    Policy("receipts", "pe_party_insert", "INSERT",
           check=f"order_id IN (SELECT o.id FROM orders o WHERE o.buyer_uuid = {P} OR o.seller_id IN {MY_SELLERS})"),  # nosec B608  # policy definition built from module constants only
    Policy("receipts", "pe_weesstock_select", "SELECT", using=f"seller_id IN {LISTED_SELLERS}", to="weesstock"),

    # --- buyer / user-scoped -------------------------------------------------------------------------------------
    *_owner_rw("saved_listings", f"user_uuid = {P}", delete=True, name="user"),
    Policy("comment_likes", "pe_user_select", "SELECT", using=f"user_uuid = {P}"),
    Policy("comment_likes", "pe_user_insert", "INSERT", check=f"user_uuid = {P}"),
    Policy("comment_likes", "pe_user_delete", "DELETE", using=f"user_uuid = {P}"),
    # Granted by an administrative process (none in the API): the runtime role reads its user's own only.
    Policy("ranking_entitlements", "pe_user_select", "SELECT", using=f"user_uuid = {P}"),
    *_owner_rw("idempotency_keys", f"split_part(scope, ':', 2) = {P}", update=False, name="actor"),
    Policy("listing_inquiries", "pe_party_select", "SELECT",
           using=f"from_user_uuid = {P} OR seller_id IN {MY_SELLERS}"),
    Policy("listing_inquiries", "pe_sender_insert", "INSERT", check=f"from_user_uuid = {P}"),
    Policy("listing_inquiries", "pe_seller_update", "UPDATE", using=f"seller_id IN {MY_SELLERS}",
           check=f"seller_id IN {MY_SELLERS}"),
    Policy("listing_inquiries", "pe_weesstock_select", "SELECT", using=f"seller_id IN {LISTED_SELLERS}",
           to="weesstock"),

    # --- platform / service --------------------------------------------------------------------------------------
    Policy("building_reviewer_designations", "pe_references_select", "SELECT", using="true", to="references"),
)

# --- shop governance (M8 / WP-C8): memberships, invitations, approvals, permission decisions, the purpose log ------
# core/rls_governance.py holds them as literal SQL: the Owner is businesses.owner_user_uuid, a membership counts only
# while it is in force at statement_timestamp(), and nothing is read from a setting.
from PE.commerce.core.rls_governance import (  # noqa: E402
    GOVERNANCE_GUARD_DDL, GOVERNANCE_GUARDS, GOVERNANCE_POLICIES,
)

POLICIES = POLICIES + tuple(Policy(table, name, command, using=using, check=check, to=to)
                            for table, name, command, using, check, to in GOVERNANCE_POLICIES)

# --- core shop operations (M9 / WP-C9): branch settings and hours, variants, offers, the inventory ledger, suppliers,
# transfers, baskets, shop orders — core/rls_operations.py (literal SQL; operators derived from memberships in force).
from PE.commerce.core.rls_operations import (  # noqa: E402
    OPERATIONS_GUARD_DDL, OPERATIONS_GUARDS, OPERATIONS_POLICIES,
)

POLICIES = POLICIES + tuple(Policy(table, name, command, using=using, check=check, to=to)
                            for table, name, command, using, check, to in OPERATIONS_POLICIES)

# --- orders to money (M10 / WP-C10): financial records, delegations, receipts, the receipt outbox —
# core/rls_financial.py (literal SQL; every table append-only; the Owner reads and writes none; Staff write only under
# a delegation in force, judged by the database on every insert).
from PE.commerce.core.rls_financial import (  # noqa: E402
    FINANCIAL_GUARD_DDL, FINANCIAL_GUARDS, FINANCIAL_POLICIES,
)

POLICIES = POLICIES + tuple(Policy(table, name, command, using=using, check=check, to=to)
                            for table, name, command, using, check, to in FINANCIAL_POLICIES)

# --- the development-data contract (2026-12-16; dev/seed/): synthetic provenance, simulated shop placements and
# simulated sales — core/rls_development.py (read by commerce_app; written only by the migration credential in a
# database marked disposable; append-only for every role).
from PE.commerce.core.rls_development import (  # noqa: E402
    DEVELOPMENT_GUARD_DDL, DEVELOPMENT_GUARDS, DEVELOPMENT_POLICIES,
)

POLICIES = POLICIES + tuple(Policy(table, name, command, using=using, check=check, to=to)
                            for table, name, command, using, check, to in DEVELOPMENT_POLICIES)

# Aggregates of private rows that the public surfaces show (counts only). Owned by the owner role: a view reads its
# tables with its OWNER's rights, and the owner's all-rows policy lets it count every row. Nothing but the
# aggregate leaves the view.
VIEWS: dict[str, str] = {
    "listing_save_counts": "SELECT listing_id, count(*) AS saves FROM saved_listings GROUP BY listing_id",
    "shop_follower_counts": "SELECT shop_id, count(*) AS followers FROM shop_subscriptions GROUP BY shop_id",
    "comment_like_counts": "SELECT comment_id, count(*) AS likes FROM comment_likes GROUP BY comment_id",
    "listing_inquiry_inbox_seq": "SELECT seller_id, max(seq) AS max_seq FROM listing_inquiries GROUP BY seller_id",
    # M11 / WP-C11 (public discovery contract pe-commerce-discovery/1): the TRADING NAME of an ACTIVE business is a
    # published field (plan 15 §14.2); the businesses row itself (legal name, registration reference, owner) stays
    # private. Two columns only, active businesses only. DISTINCT makes the view NOT auto-updatable: the runtime role's
    # INSERT / UPDATE / DELETE grant on every owner relation (ops/db/privileges.py apply_grants) can never write
    # businesses through it with the owner's rights (tests/test_discovery_postgres.py proves the refusal).
    "public_business_names": "SELECT DISTINCT id AS business_id, trading_name FROM businesses WHERE status = 'active'",
}

TABLES: tuple[str, ...] = tuple(dict.fromkeys(p.table for p in POLICIES))

# ----------------------------- guards installed with the policies -----------------------------
# A party who is not a listing's seller (the buyer settling its locked order) may change ONLY the stock, by one unit.
LISTINGS_GUARD_TRIGGER, LISTINGS_GUARD_FUNCTION = "trg_listings_party_write_guard", "listings_party_write_guard"
# A shop never changes business (WP-C7: a building event never moves a shop to another business; no route moves one).
SHOPS_BUSINESS_TRIGGER, SHOPS_BUSINESS_FUNCTION = "trg_shops_business_immutable", "shops_business_immutable"
GUARD_DDL: tuple[str, ...] = (
    f"CREATE OR REPLACE FUNCTION {LISTINGS_GUARD_FUNCTION}() RETURNS trigger LANGUAGE plpgsql AS $fn$ "  # nosec B608  # trigger DDL of module constants only
    "DECLARE p text := commerce_principal(); "
    "BEGIN "
    "IF p IS NULL OR EXISTS (SELECT 1 FROM sellers s WHERE s.id = OLD.seller_id AND s.user_uuid = p) THEN "
    "RETURN NEW; END IF; "
    # M9 / WP-C9: an OPERATOR of the shop (the business Owner, a membership in force — commerce_operates_shop,
    # core/rls_operations.py) changes the listing, never its shop or seller.
    "IF commerce_operates_shop(OLD.shop_id) THEN "
    "IF NEW.shop_id IS DISTINCT FROM OLD.shop_id OR NEW.seller_id IS DISTINCT FROM OLD.seller_id THEN "
    "RAISE EXCEPTION 'a listing never changes its shop or its seller' USING ERRCODE = '42501'; END IF; "
    "RETURN NEW; END IF; "
    "IF (to_jsonb(NEW) - 'stock_qty') IS DISTINCT FROM (to_jsonb(OLD) - 'stock_qty') THEN "
    "RAISE EXCEPTION 'only the seller changes a listing; a buyer settling changes its stock by one unit' "
    "USING ERRCODE = '42501'; END IF; "
    # … a buyer: one unit (a legacy order settling), or the quantity of its own shop order being placed / cancelled
    "IF abs(NEW.stock_qty - OLD.stock_qty) > 1 AND abs(NEW.stock_qty - OLD.stock_qty) > COALESCE(("
    "SELECT sum(l.quantity) FROM shop_order_lines l JOIN shop_orders o ON o.id = l.order_id "
    "WHERE l.listing_id = OLD.id AND o.buyer_uuid = p AND o.fulfilment_status = 'placed'), 0) THEN "
    "RAISE EXCEPTION 'only the seller changes a listing; a buyer settling changes its stock by one unit' "
    "USING ERRCODE = '42501'; END IF; "
    "RETURN NEW; END $fn$",
    "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = "  # nosec B608  # DDL of module constants
    f"'{LISTINGS_GUARD_TRIGGER}' AND tgrelid = 'listings'::regclass AND NOT tgisinternal) THEN "
    f"CREATE TRIGGER {LISTINGS_GUARD_TRIGGER} BEFORE UPDATE ON listings "
    f"FOR EACH ROW EXECUTE FUNCTION {LISTINGS_GUARD_FUNCTION}(); END IF; END $$",
    f"CREATE OR REPLACE FUNCTION {SHOPS_BUSINESS_FUNCTION}() RETURNS trigger LANGUAGE plpgsql AS $fn$ "
    "BEGIN IF OLD.business_id IS NOT NULL AND NEW.business_id IS DISTINCT FROM OLD.business_id THEN "
    "RAISE EXCEPTION 'a shop never changes its business' USING ERRCODE = '23514'; END IF; "
    "RETURN NEW; END $fn$",
    "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = "  # nosec B608  # DDL of module constants
    f"'{SHOPS_BUSINESS_TRIGGER}' AND tgrelid = 'shops'::regclass AND NOT tgisinternal) THEN "
    f"CREATE TRIGGER {SHOPS_BUSINESS_TRIGGER} BEFORE UPDATE ON shops "
    f"FOR EACH ROW EXECUTE FUNCTION {SHOPS_BUSINESS_FUNCTION}(); END IF; END $$",
)
# ----------------------------- OD-30 at the database: the acceptance guard -----------------------------
# Post-checkpoint hardening (2026-12-06) of the residual recorded in docs/production-readiness/
# DATABASE_IDENTITY_ASSERTIONS.md §3: accepting a building review was verified by the APPLICATION only — a holder of
# the commerce_references operator credential could write an acceptance itself. Now PostgreSQL refuses a review that
# BECOMES `accepted` (UPDATE or INSERT), and an acceptance event in the business log, unless THIS transaction carries a
# database-verified `building_review` assertion of the Weespas session authority (pe_auth: signature, issuer,
# audience, the references credential as presenter, proof of possession, expiry) AND the asserted subject's latest
# designation row is a `designate` whose effective_from has come — the Owner's existing rule, read from the existing
# append-only, migration-only table. Nobody is designated by default; no role is exempt (the owner role included:
# designating is the migration credential's, deciding is a reviewer's). The functions are plain plpgsql (invoker):
# they read pe_auth.claims and the designations with the caller's own rights.
REVIEW_PURPOSE = "building_review"
REVIEW_GUARD_TRIGGER, REVIEW_GUARD_FUNCTION = "trg_shop_building_reviews_acceptance", "shop_building_review_acceptance_guard"
REVIEW_EVENT_TRIGGER, REVIEW_EVENT_FUNCTION = "trg_business_identity_events_acceptance", "business_identity_event_acceptance_guard"
# Plain literals (no SQL is built by formatting): tests/test_od30_database_enforcement_postgres.py
# ::test_the_guard_sql_spells_the_module_constants keeps them equal to the constants above.
REVIEW_GUARD_DDL: tuple[str, ...] = (
    r"""
CREATE OR REPLACE FUNCTION commerce_verified_building_reviewer() RETURNS text LANGUAGE plpgsql STABLE
SET search_path = pg_catalog, public AS $fn$
DECLARE
    c  jsonb := pe_auth.claims('pe-db:commerce');
    s  text;
    ok boolean;
BEGIN
    IF c IS NULL OR c ->> 'pur' IS DISTINCT FROM 'building_review' THEN
        RAISE EXCEPTION 'building review: no verified reviewer (the transaction carries no valid building_review assertion of the session authority)'
            USING ERRCODE = '42501';
    END IF;
    s := c ->> 'sub';
    IF s IS NULL OR s !~ '^[A-Za-z0-9][A-Za-z0-9._@+-]{0,254}$' THEN
        RAISE EXCEPTION 'building review: the verified reviewer has no valid subject' USING ERRCODE = '42501';
    END IF;
    SELECT d.action = 'designate' AND d.effective_from <= now() INTO ok
      FROM building_reviewer_designations d WHERE d.subject = s ORDER BY d.id DESC LIMIT 1;
    IF ok IS NOT TRUE THEN
        RAISE EXCEPTION 'building review: the verified reviewer holds no designation of the Project Owner in force'
            USING ERRCODE = '42501';
    END IF;
    RETURN s;
END $fn$
""",
    r"""
CREATE OR REPLACE FUNCTION shop_building_review_acceptance_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
BEGIN
    IF NEW.state = 'accepted' AND (TG_OP = 'INSERT' OR OLD.state IS DISTINCT FROM 'accepted') THEN
        PERFORM commerce_verified_building_reviewer();
    END IF;
    RETURN NEW;
END $fn$
""",
    r"""
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_shop_building_reviews_acceptance'
                      AND tgrelid = 'shop_building_reviews'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_shop_building_reviews_acceptance BEFORE INSERT OR UPDATE ON shop_building_reviews
            FOR EACH ROW EXECUTE FUNCTION shop_building_review_acceptance_guard();
    END IF;
END $$
""",
    # The attribution of an acceptance in the business log is the VERIFIED reviewer's, never a typed value.
    r"""
CREATE OR REPLACE FUNCTION business_identity_event_acceptance_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
DECLARE
    who text;
    d   jsonb;
BEGIN
    IF NEW.event = 'shop_building_review_accepted' THEN
        who := commerce_verified_building_reviewer();
        BEGIN
            d := NEW.detail::jsonb;
        EXCEPTION WHEN OTHERS THEN
            d := NULL;
        END;
        IF d IS NULL OR d ->> 'reviewer_subject' IS DISTINCT FROM who THEN
            RAISE EXCEPTION 'building review: an acceptance is attributed to the verified reviewer' USING ERRCODE = '42501';
        END IF;
    END IF;
    RETURN NEW;
END $fn$
""",
    r"""
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_business_identity_events_acceptance'
                      AND tgrelid = 'business_identity_events'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_business_identity_events_acceptance BEFORE INSERT ON business_identity_events
            FOR EACH ROW EXECUTE FUNCTION business_identity_event_acceptance_guard();
    END IF;
END $$
""",
)
SQLITE_GUARD_DDL: tuple[str, ...] = (
    f"CREATE TRIGGER IF NOT EXISTS {SHOPS_BUSINESS_TRIGGER} BEFORE UPDATE OF business_id ON shops "
    "WHEN OLD.business_id IS NOT NULL AND NEW.business_id IS NOT OLD.business_id "
    "BEGIN SELECT RAISE(ABORT, 'a shop never changes its business'); END",
)
SQLITE_VIEW_DDL: tuple[str, ...] = tuple(f"CREATE VIEW IF NOT EXISTS {n} AS {q}" for n, q in VIEWS.items())


def _fingerprint(sql: str) -> str:
    return "pe-rls:" + hashlib.sha256(sql.encode()).hexdigest()[:32]


def _role_names(conn, model) -> dict[str, Optional[str]]:
    """purpose → the role to name in its policies, or None when it does not exist (development single-role stack)."""
    from PE.ops.db.privileges import COMMERCE
    if model is None:
        model, prefix = COMMERCE, ""
    else:
        prefix = model.owner[: -len(COMMERCE.owner)] if model.owner.endswith(COMMERCE.owner) else ""
    out: dict[str, Optional[str]] = {}
    for purpose, base in PURPOSE_ROLES.items():
        name = prefix + base
        exists = conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": name}).first() is not None
        if not exists and model is not COMMERCE:
            raise RuntimeError(f"role {name} does not exist: provision the commerce role model first "
                               "(python -m PE.ops.db provision --service commerce)")
        out[purpose] = name if exists else None
    return out


def _ensure_verifier(conn, model, roles: dict) -> None:
    """The database assertion verifier (pe_auth) must be installed before a policy can read it. Production (a role
    model): ``provision`` installs it with the superuser credential — its absence is an error here, never a fallback.
    A development single-role stack: installed now, owned by the connecting role."""
    from PE.ops.db import assertions
    if assertions.installed_version(conn) == assertions.VERSION:
        return
    if model is not None:
        raise RuntimeError("the database assertion verifier (schema pe_auth) is not installed or outdated: "
                           "provision the role model first (python -m PE.ops.db provision --service commerce)")
    assertions.install_for_development(conn, presenters=[r for r in roles.values() if r])


def install(conn, model=None) -> dict:
    """Install / upgrade the row security of the schema on ``conn`` — run as the OWNER of the tables (the migration
    process; development: the connecting role). Idempotent and cheap when nothing changed: catalog reads only. A
    changed policy set of a table is replaced in this transaction (callers hold the schema lock). Returns counts."""
    if conn.dialect.name != "postgresql":
        return {}
    q = conn.dialect.identifier_preparer.quote
    roles = _role_names(conn, model)
    _ensure_verifier(conn, model, roles)
    for stmt in FUNCTIONS:
        conn.execute(text(stmt))
    for name, query in VIEWS.items():
        conn.execute(text(f"CREATE OR REPLACE VIEW {name} AS {query}"))  # nosec B608  # constants, quoted names
    for stmt in (*GUARD_DDL, *REVIEW_GUARD_DDL, *GOVERNANCE_GUARD_DDL, *OPERATIONS_GUARD_DDL, *FINANCIAL_GUARD_DDL,
                 *DEVELOPMENT_GUARD_DDL):
        conn.execute(text(stmt))
    changed = 0
    for table in TABLES:
        owner, rls, forced = conn.execute(text(
            "SELECT pg_get_userbyid(relowner), relrowsecurity, relforcerowsecurity FROM pg_class "
            "WHERE oid = to_regclass(:t)"), {"t": table}).one()
        desired: dict[str, str] = {"pe_owner_all": Policy(table, "pe_owner_all", "ALL", "true", "true").sql(q(owner))}
        for pol in (p for p in POLICIES if p.table == table):
            role = "PUBLIC" if pol.to == "public" else roles.get(pol.to)
            if role is None:
                continue                                     # the purpose's role does not exist here
            desired[pol.name] = pol.sql(role if role == "PUBLIC" else q(role))
        have = {r[0]: r[1] for r in conn.execute(text(
            "SELECT polname, obj_description(oid, 'pg_policy') FROM pg_policy "
            "WHERE polrelid = to_regclass(:t) AND polname LIKE 'pe\\_%'"), {"t": table})}
        if have != {n: _fingerprint(s) for n, s in desired.items()}:
            for name in have:
                conn.execute(text(f"DROP POLICY {q(name)} ON {q(table)}"))  # nosec B608  # constants, quoted names
            for name, sql in desired.items():
                conn.execute(text(sql))  # nosec B608  # built from the module's policy constants
                conn.execute(text(f"COMMENT ON POLICY {q(name)} ON {q(table)} IS '{_fingerprint(sql)}'"))  # nosec B608  # constants, quoted names
            changed += 1
        if not rls:
            conn.execute(text(f"ALTER TABLE {q(table)} ENABLE ROW LEVEL SECURITY"))  # nosec B608  # constants, quoted names
        if not forced:
            conn.execute(text(f"ALTER TABLE {q(table)} FORCE ROW LEVEL SECURITY"))  # nosec B608  # constants, quoted names
    return {"tables": len(TABLES), "policy_sets_replaced": changed}


def findings(conn) -> list[str]:
    """What makes this database unfit for the tenant-isolated runtime (start-up refuses it on any finding): a
    commerce table without row-level security ENABLED and FORCED, a missing public / tenant policy, a missing
    context function or aggregate view. Catalog reads only; names only."""
    out: list[str] = []
    rows = {r[0]: (r[1], r[2]) for r in conn.execute(text(
        "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = current_schema() AND c.relkind = 'r'"))}
    pols = {(r[0], r[1]) for r in conn.execute(text(
        "SELECT c.relname, p.polname FROM pg_policy p JOIN pg_class c ON c.oid = p.polrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = current_schema()"))}
    for table in TABLES:
        if table not in rows:
            out.append(f"row security: table {table} is missing")
            continue
        enabled, forced = rows[table]
        if not enabled:
            out.append(f"row security is not ENABLED on {table}")
        if not forced:
            out.append(f"row security is not FORCED on {table}")
        for pol in (p for p in POLICIES if p.table == table and p.to in ("public", "app")):
            if (table, pol.name) not in pols:
                out.append(f"row security policy {pol.name} on {table} is missing")
    for fn in ("commerce_principal", "commerce_view_session"):
        if not conn.execute(text("SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                                 "WHERE n.nspname = current_schema() AND p.proname = :f"), {"f": fn}).first():
            out.append(f"row security context function {fn}() is missing")
    # M7: the principal is the database-verified assertion's — a function that still reads a custom setting (an
    # older release, a hand edit) would let the runtime credential name any tenant.
    body = conn.execute(text("SELECT p.prosrc, p.prosecdef FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                             "WHERE n.nspname = current_schema() AND p.proname = 'commerce_principal'")).first()
    if body is not None and (body[0] != PRINCIPAL_BODY or body[1]):
        out.append("commerce_principal() is not this release's definition (the tenant principal must come from a "
                   "database-verified assertion, not a custom setting)")
    from PE.ops.db import assertions
    version = assertions.installed_version(conn)
    if version == assertions.NO_USAGE:
        out.append("this credential may not use the database assertion verifier (no USAGE on schema pe_auth): it is "
                   "not a runtime credential of this database")
    elif version != assertions.VERSION:
        out.append(f"the database assertion verifier (pe_auth) is {'missing' if version is None else f'version {version}'}"
                   f": provision the role model (python -m PE.ops.db provision --service commerce)")
    for view in VIEWS:
        if not conn.execute(text("SELECT to_regclass(:v)"), {"v": view}).scalar():
            out.append(f"aggregate view {view} is missing")
    from PE.commerce.core import rls_financial            # M10 / WP-C10: the delegation view and the guard functions
    out += rls_financial.findings(conn)
    from PE.commerce.core import rls_development          # the development-data contract: its guard function
    out += rls_development.findings(conn)
    return out
