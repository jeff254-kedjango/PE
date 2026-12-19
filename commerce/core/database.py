"""Engine / session / Base for the commerce service.

Copied from weespas core.database (sync SQLAlchemy 2.0 + psycopg2 — commerce is
request/response). One addition: under PostgreSQL, ``create_tables`` self-provisions the
PostGIS extension before create_all so a fresh commerce DB stands up the GiST-indexable
geography columns on first boot (mirrors the InSAR read app loading its DuckDB spatial
extension at startup). Under SQLite (tests) the extension step is skipped.
"""
import logging
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from PE.commerce.core.config import settings

logger = logging.getLogger(__name__)


def utcnow() -> datetime:
    """Timezone-aware UTC now, used as the Python-side ``default`` for timestamp columns that
    back a keyset cursor (created_at / issued_at).

    WHY a Python default and not just ``server_default=func.now()``: SQLite stores
    ``CURRENT_TIMESTAMP`` at SECOND precision, while a cursor anchor is a Python datetime bound
    as MICROSECOND text — so a row-value comparison ``(ts, id) < (anchor_ts, anchor_id)`` over a
    same-second batch short-circuits on the (string-unequal) timestamp and never reaches the id
    tiebreak, leaking already-seen rows back into the next page. Supplying a microsecond,
    tz-aware value here makes the stored timestamp round-trip the cursor exactly on SQLite, and
    is identical to ``now()`` semantics on Postgres. The ``server_default`` is retained as the
    DB-side fallback for any non-ORM insert path."""
    return datetime.now(timezone.utc)

def connect_args(url: str) -> dict:
    """Bounded connections to PostgreSQL (config.py db_connect_timeout_s / db_tcp_user_timeout_ms):
    a connect timeout, and TCP keepalives + tcp_user_timeout so an ESTABLISHED connection to a
    database that vanished without a reset errors in seconds instead of ~15 minutes."""
    if not url.startswith("postgresql"):
        return {}
    from PE.ops.db.connection_security import connect_args_for
    # DATABASE_SSLMODE / DATABASE_SSLROOTCERT (config.py): explicit TLS for every pooled connection;
    # empty = the URL's own parameters. Production refuses a remote link without verify-full at
    # settings load, so no connection is ever opened under a weaker policy.
    args = {"connect_timeout": max(1, int(round(settings.db_connect_timeout_s))),
            "keepalives": 1, "keepalives_idle": 2, "keepalives_interval": 1, "keepalives_count": 3,
            "tcp_user_timeout": int(settings.db_tcp_user_timeout_ms),
            **connect_args_for(settings.database_sslmode, settings.database_sslrootcert)}
    # settings.db_jit (config.py): JIT off per connection — RLS-inflated cost estimates otherwise trigger seconds of
    # JIT compilation on millisecond queries. A session-level setting any role may set; it changes no result.
    if not settings.db_jit:
        args["options"] = (args.get("options", "") + " -c jit=off").strip()
    return args


# pool_pre_ping guards against stale connections; pool sizing mirrors weespas.
# SQLite (tests) doesn't accept pool_size/max_overflow on its default pool, so only
# pass them for real server DBs.
_is_sqlite = settings.database_url.startswith("sqlite")
if _is_sqlite:
    engine = create_engine(settings.database_url)
else:
    engine = create_engine(
        settings.database_url,
        pool_size=10,
        max_overflow=20,
        pool_pre_ping=True,
        connect_args=connect_args(settings.database_url),
    )

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


def get_db():
    """A REQUEST session. It refuses every ORM statement until a route's principal is bound to it
    (core/tenancy.py ``scoped_db``): a route that forgot to scope its session fails closed."""
    from PE.commerce.core import tenancy
    db = tenancy.mark_request_session(SessionLocal())
    try:
        yield db
    finally:
        db.close()


# Startup schema work runs in EVERY worker of EVERY instance at once (uvicorn --workers N, a rolling
# deploy). Concurrently, create_all races on PostgreSQL's catalog (UniqueViolation on pg_type) and
# the losing worker exits at startup — nothing restarts it, so commerce silently runs on fewer
# workers (measured: dev/bench/RESULTS.md). One process at a time does it; the rest then find
# everything in place (every step below is idempotent). Session-level advisory lock, bounded wait.
_SCHEMA_LOCK_KEY = 0x436F6D6D65726301      # "Commerc\x01": any constant unique to this database
_SCHEMA_LOCK_TIMEOUT = "120s"


@contextmanager
def schema_lock(bind):
    if bind.dialect.name != "postgresql":
        yield
        return
    with bind.connect() as conn:
        conn.exec_driver_sql(f"SET lock_timeout = '{_SCHEMA_LOCK_TIMEOUT}'")
        conn.exec_driver_sql(f"SELECT pg_advisory_lock({_SCHEMA_LOCK_KEY})")
        try:
            yield
        finally:
            conn.exec_driver_sql(f"SELECT pg_advisory_unlock({_SCHEMA_LOCK_KEY})")


def create_tables(bind=None, model=None) -> None:
    """Install / upgrade the schema on `bind` (default: the application engine — development and
    tests only; production runs it through scripts/db_migrate.py with the migration credential).
    ``model``: the (prefixed) commerce role model whose purpose roles the row-security policies name
    (core/rls.py); None = the unprefixed names, where those roles exist (development)."""
    bind = bind if bind is not None else engine
    with schema_lock(bind):
        _create_tables(bind, model)


def _create_tables(bind, model=None) -> None:
    # Importing the models package registers every table on Base.metadata.
    import PE.commerce.models  # noqa: F401

    if bind.dialect.name == "postgresql":
        _ensure_postgis(bind)

    Base.metadata.create_all(bind=bind)

    if bind.dialect.name == "postgresql":
        _apply_additive_columns(bind)
        _apply_search_indexes(bind)
        apply_row_security(bind, model)
    elif bind.dialect.name == "sqlite":
        _upgrade_sqlite_business_identity(bind)
        _upgrade_sqlite_location_revision(bind)
        _upgrade_sqlite_operations(bind)
        _upgrade_sqlite_shop_view_key(bind)
        _upgrade_sqlite_staff_management(bind)
        _upgrade_sqlite_finance(bind)
        _upgrade_sqlite_shop_hero_media(bind)

    # Seed the Nairobi-metro neighbourhood rectangles (§8 Chunk C+). Idempotent: INSERT OR
    # IGNORE / ON CONFLICT DO NOTHING per slug — a restart on an already-seeded DB is a
    # bounded no-op. Runs for BOTH dialects (SQLite tests + PostgreSQL prod). Deliberately
    # imported inside the function so an app that only wants `create_tables` without the
    # seed doesn't pay the import cost.
    from PE.commerce.services.reverse_geocode import ensure_seeded as _seed_neighbourhoods
    with sessionmaker(autocommit=False, autoflush=False, bind=bind)() as _db:
        _seed_neighbourhoods(_db)


# Additive, idempotent column/index migrations for tables that already exist.
#
# ``create_all`` creates missing TABLES but never alters an existing table to add new COLUMNS
# (a live DB that predates a model change keeps its old shape). Rather than pull in Alembic for
# the greenfield commerce DB, we apply purely-additive DDL idempotently at boot — every
# statement is ``IF NOT EXISTS`` so it is a no-op once applied and safe on every restart. This
# is the same discipline the weespas service uses for its live-schema column adds.
#
# RULES for anything added here (keep it safe):
#   * additive only — ADD COLUMN / CREATE INDEX, never DROP or type-narrow;
#   * every statement guarded with IF NOT EXISTS;
#   * new non-null columns MUST carry a server_default so existing rows backfill.
_ADDITIVE_DDL: tuple[str, ...] = (
    "ALTER TABLE listings ADD COLUMN IF NOT EXISTS stock_qty INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE listings ADD COLUMN IF NOT EXISTS low_stock_threshold INTEGER NOT NULL DEFAULT 0",
    "CREATE INDEX IF NOT EXISTS ix_listings_feed ON listings (is_active, stock_qty, created_at)",
    # Settlement (increment 4):
    "ALTER TABLE listings ADD COLUMN IF NOT EXISTS pricing_mode VARCHAR(16) NOT NULL DEFAULT 'fixed'",
    # One OPEN negotiation per (buyer, listing): a PARTIAL unique index over open statuses only.
    # The service also guards this (the SQLite test path can't express a partial unique), but in
    # prod this index is the hard backstop against a buyer spamming duplicate open orders.
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_orders_open_per_buyer_listing "
    "ON orders (buyer_uuid, listing_id) "
    "WHERE status IN ('REQUESTED', 'OFFERED', 'COUNTERED')",
    # Widen idempotency_keys.scope 64→255 on a DB provisioned before this fix. The settle/accept/
    # counter scope is "action:{user_uuid}:{order_id}" — ~80 chars with real UUIDs, so 64 truncated
    # and every bargain settle 500'd on Postgres. ALTER ... TYPE is a safe no-op widening when the
    # column is already 255 (idempotent across restarts). SQLite ignores VARCHAR length, so this
    # is Postgres-only (the additive DDL runs only on postgresql anyway).
    # 2026-12-05: guarded — a column a row-security policy reads (core/rls.py idempotency_keys) cannot have its type
    # altered, so the widening now runs only when it is still needed (a no-op ALTER would fail on every later boot).
    "DO $$ BEGIN IF (SELECT character_maximum_length FROM information_schema.columns WHERE table_schema = "
    "current_schema() AND table_name = 'idempotency_keys' AND column_name = 'scope') < 255 THEN "
    "ALTER TABLE idempotency_keys ALTER COLUMN scope TYPE VARCHAR(255); END IF; END $$",
    # Ephemeral "selling now" promotion (§8) — nullable, so existing rows are simply un-promoted.
    "ALTER TABLE listings ADD COLUMN IF NOT EXISTS promo_mode VARCHAR(16)",
    "ALTER TABLE listings ADD COLUMN IF NOT EXISTS promo_started_at TIMESTAMPTZ",
    "ALTER TABLE listings ADD COLUMN IF NOT EXISTS promo_expires_at TIMESTAMPTZ",
    # Index the expiry so the feed's story-exclusion predicate is index-friendly.
    "CREATE INDEX IF NOT EXISTS ix_listings_promo_expires ON listings (promo_expires_at)",
    # Flash Sale (§8) — the nationwide 1-hour "crazy offer" window. All nullable ⇒ existing rows are
    # simply not on flash. flash_price_cents is a temporary override (price_cents is never touched);
    # flash_score is the precomputed margin the read sorts on.
    "ALTER TABLE listings ADD COLUMN IF NOT EXISTS flash_price_cents INTEGER",
    "ALTER TABLE listings ADD COLUMN IF NOT EXISTS flash_started_at TIMESTAMPTZ",
    "ALTER TABLE listings ADD COLUMN IF NOT EXISTS flash_expires_at TIMESTAMPTZ",
    "ALTER TABLE listings ADD COLUMN IF NOT EXISTS flash_score DOUBLE PRECISION",
    "ALTER TABLE listings ADD COLUMN IF NOT EXISTS flash_reference_cents INTEGER",
    # Index the expiry so the active-window predicate is index-friendly, and a PARTIAL index on
    # flash_score (descending, only over rows that ever had a flash sale) so the nationwide
    # "ORDER BY flash_score DESC" read range-scans a tiny pre-sorted set — never the whole table.
    "CREATE INDEX IF NOT EXISTS ix_listings_flash_expires ON listings (flash_expires_at)",
    "CREATE INDEX IF NOT EXISTS ix_listings_flash_active ON listings (flash_score DESC) "
    "WHERE flash_expires_at IS NOT NULL",
    # Social feed post type (§8) — the seller's declared "short video" post kind, powering the
    # feed's Listings|Videos toggle. server_default false ⇒ existing rows are ordinary listings.
    "ALTER TABLE listings ADD COLUMN IF NOT EXISTS is_short_video BOOLEAN NOT NULL DEFAULT false",
    "CREATE INDEX IF NOT EXISTS ix_listings_is_short_video ON listings (is_short_video)",
    # Display-name snapshots (commerce owns no identity — these are captured from the token's name
    # claim at write time so the comment thread + seller inbox show a name, not a raw user id).
    # Nullable: pre-existing rows have none and the UI falls back to a neutral label.
    "ALTER TABLE listing_comments ADD COLUMN IF NOT EXISTS author_name VARCHAR(255)",
    "ALTER TABLE listing_inquiries ADD COLUMN IF NOT EXISTS from_user_name VARCHAR(255)",
    # Free-text product description for the §8 social feed card (paragraphs preserved). Nullable —
    # pre-existing listings have none and the card omits it.
    "ALTER TABLE listings ADD COLUMN IF NOT EXISTS description TEXT",
    # Social timeline post kind (§8): 'product' (sellable, hidden when out of stock) vs 'post'
    # (plain social content, no inventory, never stock-hidden). server_default 'product' backfills
    # every existing row as a product; indexed so the feed's (post OR in-stock) gate stays
    # index-backed.
    "ALTER TABLE listings ADD COLUMN IF NOT EXISTS post_kind VARCHAR(16) NOT NULL DEFAULT 'product'",
    "CREATE INDEX IF NOT EXISTS ix_listings_post_kind ON listings (post_kind)",
    # Comment likes (§8) — a like is a (user, comment) row, mirroring saved_listings: idempotent
    # via the unique constraint, counted by a batch GROUP BY. Created as a whole table here for a
    # DB provisioned before this feature (SQLite tests get it via Base.metadata.create_all).
    "CREATE TABLE IF NOT EXISTS comment_likes ("
    "id VARCHAR PRIMARY KEY, "
    "comment_id VARCHAR NOT NULL REFERENCES listing_comments(id), "
    "user_uuid VARCHAR NOT NULL, "
    "created_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_comment_like_user ON comment_likes (user_uuid, comment_id)",
    "CREATE INDEX IF NOT EXISTS ix_comment_like_comment ON comment_likes (comment_id)",
    "CREATE INDEX IF NOT EXISTS ix_comment_like_user_created ON comment_likes (user_uuid, created_at)",
    # Seller-published shop business card (§8 profile hovercard) — both nullable, so existing shops
    # (incl. auto-provisioned personal timelines) simply have none and the card omits them.
    "ALTER TABLE shops ADD COLUMN IF NOT EXISTS description TEXT",
    "ALTER TABLE shops ADD COLUMN IF NOT EXISTS contact VARCHAR(255)",
    # Shop profile picture / logo (§8) — a media URL (absolute or /uploads/... relative), same shape
    # as a listing's media_urls. Nullable: a shop without one falls back to the initials avatar.
    "ALTER TABLE shops ADD COLUMN IF NOT EXISTS avatar_url VARCHAR(512)",
    # Shop banner / cover image (§8 shop profile) — wide hero backdrop, same media-URL shape as
    # avatar_url. Nullable: a shop without one shows a plain profile header.
    "ALTER TABLE shops ADD COLUMN IF NOT EXISTS banner_url VARCHAR(512)",
    # Shop storefront hero slides (models/seller.py Shop.hero_media) — a JSON array as text, like a listing's
    # media_urls. Nullable: an existing shop has none (NULL ⇒ []), its banner_url is untouched.
    "ALTER TABLE shops ADD COLUMN IF NOT EXISTS hero_media TEXT",
    # Shop trade category (§8 trending rail color + feed signal) — a slug from
    # core.categories.SHOP_CATEGORIES, validated at the API edge. Nullable: existing shops are
    # un-categorised until the seller picks one. Indexed for the trending slate / category filters.
    "ALTER TABLE shops ADD COLUMN IF NOT EXISTS category VARCHAR(40)",
    "CREATE INDEX IF NOT EXISTS ix_shops_category ON shops (category)",
    # WeesStock market consent (models/seller.py Seller.weesstock_listed, §WeesStock F4). The model
    # gained this NOT NULL column without a statement here, so a database provisioned before it never
    # got the column and every query loading a Seller failed (UndefinedColumn) — caught by
    # tests/test_schema_postgis.py upgrading a database built by the initial import. Existing sellers
    # backfill to false: NOT listed, the consent-off default the model declares.
    "ALTER TABLE sellers ADD COLUMN IF NOT EXISTS weesstock_listed BOOLEAN NOT NULL DEFAULT false",
    # Shop handle (§8 shareable storefront URL: /shop/<handle>). Nullable — a shop without a claimed
    # handle simply keeps NULL and its storefront URL degrades to the seller_id form, so shareable
    # links exist from day one. Case-insensitive uniqueness is enforced by a FUNCTIONAL UNIQUE index
    # on lower(handle) with a partial WHERE that lets multiple NULLs coexist (see model:seller.py).
    # Both statements are idempotent (IF NOT EXISTS) so this is safe on every boot.
    "ALTER TABLE shops ADD COLUMN IF NOT EXISTS handle VARCHAR(40)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_shops_handle_lower ON shops (lower(handle)) "
    "WHERE handle IS NOT NULL",
    # Shop "follow"/Notify subscriptions (§8) — a (user, shop) row mirroring saved_listings:
    # idempotent via the unique constraint, counted by a batch GROUP BY. Whole-table create for a
    # DB provisioned before this feature (SQLite tests get it via Base.metadata.create_all).
    "CREATE TABLE IF NOT EXISTS shop_subscriptions ("
    "id VARCHAR PRIMARY KEY, "
    "user_uuid VARCHAR NOT NULL, "
    "shop_id VARCHAR NOT NULL REFERENCES shops(id), "
    "created_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_shop_sub_user_shop ON shop_subscriptions (user_uuid, shop_id)",
    "CREATE INDEX IF NOT EXISTS ix_shop_sub_shop ON shop_subscriptions (shop_id)",
    "CREATE INDEX IF NOT EXISTS ix_shop_sub_user_created ON shop_subscriptions (user_uuid, created_at)",
    # Per-shop sponsored-cap override (§8.3, item 1) — a shop APPLIES for an absolute cap that staff
    # APPROVE, overriding the global feed_sponsored_max_per_shop for that shop only. One row per shop
    # (UNIQUE ⇒ apply is an idempotent UPSERT). Only status='approved' with a positive approved_cap
    # affects the feed; pending/rejected are inert. Whole-table create for a DB provisioned before
    # this feature (SQLite tests get it via Base.metadata.create_all). decided_by is a token-sub
    # snapshot, NOT a FK — weespas owns identity (doc §3).
    "CREATE TABLE IF NOT EXISTS shop_sponsored_cap_overrides ("
    "id VARCHAR PRIMARY KEY, "
    "shop_id VARCHAR NOT NULL REFERENCES shops(id), "
    "requested_cap INTEGER NOT NULL, "
    "status VARCHAR(16) NOT NULL DEFAULT 'pending', "
    "approved_cap INTEGER, "
    "decided_by VARCHAR, "
    "decided_at TIMESTAMPTZ, "
    "created_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
    "updated_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_shop_cap_override_shop ON shop_sponsored_cap_overrides (shop_id)",
    "CREATE INDEX IF NOT EXISTS ix_shop_cap_override_status ON shop_sponsored_cap_overrides (status)",
    # ---------------------------------------------------------------------------------------------
    # Deterministic newest-first ordering for the three social-engagement threads (saves, seller
    # inquiries, comments). Each formerly sorted by (created_at DESC, id DESC), but ``id`` is a
    # random uuid4 — so two rows sharing a created_at MICROSECOND (rapid programmatic writes)
    # ordered non-deterministically (this flaked the comment newest-first test under load). The
    # fix is a per-scope monotonic ``seq`` (assigned in the service, mirroring OrderEvent.seq); the
    # read + cursor now order by seq, a total order with no tie.
    #
    # This runs only on Postgres DBs provisioned BEFORE the change (fresh + SQLite DBs get the
    # column and UNIQUE constraint straight from the model via create_all). For each table:
    #   1) ADD COLUMN nullable — a monotonic per-scope value has no valid constant server_default,
    #      so existing rows land NULL and are backfilled next.
    #   2) BACKFILL — assign 0-based row numbers per scope in the OLD (created_at, id) order, so
    #      existing threads keep exactly the order they display today. Guarded by ``seq IS NULL``:
    #      a no-op on every boot after the first (idempotent), and it runs in the same transaction
    #      as the ADD so no NULL is ever observable to the running app.
    #   3) UNIQUE INDEX (scope, seq) — guarantees the total order and backs the keyset range-scan
    #      (the service catches a concurrent-seq IntegrityError and retries with the next seq).
    #   4) SET NOT NULL — now that every existing row is backfilled (step 2 precedes this in the
    #      SAME transaction) and every writer assigns seq, promote the soft index-enforced invariant
    #      into a hard boot-time guarantee. SET NOT NULL is idempotent on Postgres (a no-op if the
    #      constraint already holds, never an error), so this is safe on every boot; it validates the
    #      whole table once, which is cheap here (0 NULLs live) and turns any future NULL-writing
    #      regression into an immediate, loud failure instead of a silent ordering flake.
    # Superseded (created_at) indexes are left in place — this list is additive-only by policy; their
    # removal is a follow-up.
    "ALTER TABLE saved_listings ADD COLUMN IF NOT EXISTS seq INTEGER",
    "UPDATE saved_listings s SET seq = sub.rn - 1 FROM ("
    "SELECT id, row_number() OVER (PARTITION BY user_uuid ORDER BY created_at, id) AS rn "
    "FROM saved_listings) sub WHERE s.id = sub.id AND s.seq IS NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_saved_user_seq ON saved_listings (user_uuid, seq)",
    "ALTER TABLE listing_inquiries ADD COLUMN IF NOT EXISTS seq INTEGER",
    "UPDATE listing_inquiries i SET seq = sub.rn - 1 FROM ("
    "SELECT id, row_number() OVER (PARTITION BY seller_id ORDER BY created_at, id) AS rn "
    "FROM listing_inquiries) sub WHERE i.id = sub.id AND i.seq IS NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_inquiry_seller_seq ON listing_inquiries (seller_id, seq)",
    "ALTER TABLE listing_comments ADD COLUMN IF NOT EXISTS seq INTEGER",
    "UPDATE listing_comments c SET seq = sub.rn - 1 FROM ("
    "SELECT id, row_number() OVER (PARTITION BY listing_id ORDER BY created_at, id) AS rn "
    "FROM listing_comments) sub WHERE c.id = sub.id AND c.seq IS NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_comment_listing_seq ON listing_comments (listing_id, seq)",
    # (4) Tighten to NOT NULL — runs AFTER the backfills above in the same transaction; idempotent.
    "ALTER TABLE saved_listings ALTER COLUMN seq SET NOT NULL",
    "ALTER TABLE listing_inquiries ALTER COLUMN seq SET NOT NULL",
    "ALTER TABLE listing_comments ALTER COLUMN seq SET NOT NULL",
    # Chunk B (§8 seller-console ranking card): paywall entitlement for >200 km ranking radius.
    # A row grants the caller access until `expires_at`. Payment integration is deferred; this is
    # the stub table the endpoint checks so the frontend can be built + tested end-to-end.
    # ``kind`` is 'one_time_2h' or 'annual' (both purchasable later; today only granted by admin
    # scripts / tests). Idempotent CREATE — pre-existing schemas are untouched.
    "CREATE TABLE IF NOT EXISTS ranking_entitlements ("
    "  id VARCHAR NOT NULL PRIMARY KEY,"
    "  user_uuid VARCHAR NOT NULL,"
    "  kind VARCHAR(16) NOT NULL,"
    "  expires_at TIMESTAMPTZ NOT NULL,"
    "  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()"
    ")",
    # Two-column index (user, expires) → the "does the caller have an ACTIVE entitlement" probe
    # is a range scan tight to the user's rows only. Not unique — a user may re-purchase after
    # expiry, so multiple rows per user are legal; only the newest matters.
    "CREATE INDEX IF NOT EXISTS ix_ranking_entitlements_user_expires "
    "ON ranking_entitlements (user_uuid, expires_at DESC)",
    # Chunk C (§8 seller-console Viewing Card): one row per (shop_id, session_id) visit; a
    # heartbeat UPDATE-in-places instead of inserting a new row. UNIQUE (shop_id, session_id)
    # is the upsert key; the two secondary indexes serve the live-count and history probes.
    "CREATE TABLE IF NOT EXISTS shop_view_events ("
    "  id VARCHAR NOT NULL PRIMARY KEY,"
    "  shop_id VARCHAR NOT NULL REFERENCES shops(id) ON DELETE CASCADE,"
    "  viewer_uuid VARCHAR NULL,"
    "  session_id VARCHAR(64) NOT NULL,"
    "  viewed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),"
    "  last_heartbeat_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),"
    "  source VARCHAR(24) NOT NULL DEFAULT 'storefront_page'"
    ")",
    # 2026-12-07 (engineering correction, docs/commerce/wp-c8-acceptance-record.md §4 no. 2): the upsert key is
    # (shop_id, session_id, VIEWER) — it was (shop_id, session_id), ux_shop_view_events_shop_session. A session id is
    # the browser's and outlives a logout, so two people legitimately send the same one; under row security the
    # second could not see the first's row, hit the old index and got 500. Forward-only, on an existing database:
    # the new index is built first (it cannot fail — every existing row is already unique on the NARROWER old key,
    # and no row is changed), THEN the superseded index is dropped, in the one transaction of this DDL. The drop is
    # the second statement here that is not an ADD: it removes a constraint, never data, and is a no-op afterwards.
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_shop_view_events_shop_session_viewer "
    "ON shop_view_events (shop_id, session_id, COALESCE(viewer_uuid, ''))",
    "DROP INDEX IF EXISTS ux_shop_view_events_shop_session",
    "CREATE INDEX IF NOT EXISTS ix_shop_view_events_shop_hb "
    "ON shop_view_events (shop_id, last_heartbeat_at DESC)",
    "CREATE INDEX IF NOT EXISTS ix_shop_view_events_shop_viewed "
    "ON shop_view_events (shop_id, viewed_at DESC)",
    # Chunk C+ (§8 humanized viewers): the listing the visitor is looking at right now. Nullable;
    # every heartbeat overwrites (latest wins). Not a FK — a viewer looking at a since-deleted
    # listing keeps a valid heartbeat row; the FE drops the "viewing X" fragment when the
    # listing lookup returns null.
    "ALTER TABLE shop_view_events ADD COLUMN IF NOT EXISTS viewing_listing_id VARCHAR",
    # Chunk C+ (§8 humanized viewers): the visitor's coarse coord at heartbeat time, for the
    # seller's reverse-geocode label. Nullable — a visitor without Geolocation permission
    # sends null. Latest wins: overwritten every ping.
    "ALTER TABLE shop_view_events ADD COLUMN IF NOT EXISTS last_lat DOUBLE PRECISION",
    "ALTER TABLE shop_view_events ADD COLUMN IF NOT EXISTS last_lng DOUBLE PRECISION",
    # Chunk C+ (§8 humanized viewers): coarse Nairobi-metro neighbourhood table. Rectangle-
    # per-row (min/max lat + min/max lng) so the reverse-geocode probe is a two-BETWEEN
    # filter, dialect-agnostic. Rows are seeded on boot from a static tuple; adding a new
    # area is a data-only change.
    "CREATE TABLE IF NOT EXISTS neighbourhoods ("
    "  slug VARCHAR(40) NOT NULL PRIMARY KEY,"
    "  name VARCHAR(80) NOT NULL,"
    "  min_lat DOUBLE PRECISION NOT NULL,"
    "  max_lat DOUBLE PRECISION NOT NULL,"
    "  min_lng DOUBLE PRECISION NOT NULL,"
    "  max_lng DOUBLE PRECISION NOT NULL,"
    "  priority INTEGER NOT NULL DEFAULT 100"
    ")",
    "CREATE INDEX IF NOT EXISTS ix_neighbourhoods_bbox "
    "ON neighbourhoods (min_lat, max_lat)",
    # M5.2 Workstream 2 (models/seller.py Shop.wsp_id): the permanent building identity the twin
    # resolved for a shop, the outcome of the last applied reference result, and when it was stored.
    # All nullable — an existing shop is simply "never checked" (no backfill, nothing is guessed).
    # wsp_id is NOT unique (several shops in one building); indexed for POST /shops/by-building.
    "ALTER TABLE shops ADD COLUMN IF NOT EXISTS wsp_id VARCHAR(64)",
    "ALTER TABLE shops ADD COLUMN IF NOT EXISTS building_identity_status VARCHAR(16)",
    "ALTER TABLE shops ADD COLUMN IF NOT EXISTS building_identity_checked_at TIMESTAMPTZ",
    "CREATE INDEX IF NOT EXISTS ix_shops_wsp_id ON shops (wsp_id)",
    # ---------------------------------------------------------------------------------------------
    # M7 / WP-C7 — business identity (models/business.py, models/seller.py). ``businesses``,
    # ``business_identity_events`` and ``shop_building_reviews`` are NEW tables: create_all (which
    # always runs before this list) made them. What follows upgrades a ``shops`` table that predates
    # M7, additively — nothing is renamed or dropped, no shop row is created, deleted or re-keyed:
    #   1) ADD shops.business_id, nullable (there is no constant default for "this shop's business");
    #   2) ONE initial business per existing seller that has none (``origin_seller_id`` UNIQUE + ON
    #      CONFLICT DO NOTHING ⇒ idempotent, and safe against a worker creating the same business at
    #      the same moment). Its trading name is the seller's storefront name; a legal name and a
    #      registration reference are unknown and stay NULL — nothing is invented. gen_random_uuid()
    #      is core PostgreSQL (13+). It runs ONLY while shops.business_id is still nullable — i.e. in
    #      the one transaction that migrates a pre-M7 database: afterwards a business is created by its
    #      owner (POST /businesses) or as a seller's initial business on its first shop, never by a boot;
    #   3) its audit event (business_identity_events), once per migrated business;
    #   4) every shop without a business joins its seller's initial business;
    #   5) SET NOT NULL (idempotent; validates that step 4 left no shop behind) + the index.
    # Steps 2 – 4 are no-ops on every later boot (guarded as described / NOT EXISTS / IS NULL) and on
    # a fresh database. The whole list runs in one transaction under the schema advisory lock.
    "ALTER TABLE shops ADD COLUMN IF NOT EXISTS business_id VARCHAR REFERENCES businesses(id)",
    "INSERT INTO businesses (id, owner_user_uuid, trading_name, status, origin_seller_id, created_at, updated_at) "
    "SELECT gen_random_uuid()::text, s.user_uuid, s.display_name, 'active', s.id, COALESCE(s.created_at, now()), now() "
    "FROM sellers s WHERE NOT EXISTS (SELECT 1 FROM businesses b WHERE b.origin_seller_id = s.id) "
    "AND EXISTS (SELECT 1 FROM information_schema.columns c WHERE c.table_schema = current_schema() "
    "AND c.table_name = 'shops' AND c.column_name = 'business_id' AND c.is_nullable = 'YES') "
    "ON CONFLICT DO NOTHING",
    "INSERT INTO business_identity_events (id, business_id, shop_id, actor, actor_kind, event, detail, created_at) "
    "SELECT gen_random_uuid()::text, b.id, NULL, 'commerce schema upgrade (M7)', 'migration', 'business_created', "
    "'{\"origin\": \"seller_initial_business\"}', now() "
    "FROM businesses b WHERE b.origin_seller_id IS NOT NULL AND NOT EXISTS ("
    "SELECT 1 FROM business_identity_events e WHERE e.business_id = b.id AND e.event = 'business_created')",
    "UPDATE shops sh SET business_id = b.id FROM businesses b "
    "WHERE sh.business_id IS NULL AND b.origin_seller_id = sh.seller_id",
    "ALTER TABLE shops ALTER COLUMN business_id SET NOT NULL",
    "CREATE INDEX IF NOT EXISTS ix_shops_business_id ON shops (business_id)",
    # Shop-location detail (F-05) — all nullable: an existing shop simply has none.
    "ALTER TABLE shops ADD COLUMN IF NOT EXISTS floor VARCHAR(40)",
    "ALTER TABLE shops ADD COLUMN IF NOT EXISTS unit VARCHAR(40)",
    "ALTER TABLE shops ADD COLUMN IF NOT EXISTS shop_number VARCHAR(40)",
    "ALTER TABLE shops ADD COLUMN IF NOT EXISTS entrance VARCHAR(120)",
    "ALTER TABLE shops ADD COLUMN IF NOT EXISTS wayfinding VARCHAR(500)",
    # A shop location may exist before it has a point (F-04): location_status 'mapped' | 'unmapped',
    # every existing row backfilled 'mapped' (it has a point). lat / lng lose NOT NULL — a RELAXATION,
    # the one statement here that is not an ADD (no value changes; DROP NOT NULL is idempotent) — and
    # the CHECK ties the two together so a mapped shop can never lose its point silently. The CHECK
    # has no IF NOT EXISTS form, hence the catalogue guard.
    "ALTER TABLE shops ADD COLUMN IF NOT EXISTS location_status VARCHAR(16) NOT NULL DEFAULT 'mapped'",
    "ALTER TABLE shops ALTER COLUMN lat DROP NOT NULL",
    "ALTER TABLE shops ALTER COLUMN lng DROP NOT NULL",
    "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_shops_location_status' "
    "AND conrelid = 'shops'::regclass) THEN "
    "ALTER TABLE shops ADD CONSTRAINT ck_shops_location_status CHECK ("
    "(location_status = 'mapped' AND lat IS NOT NULL AND lng IS NOT NULL) "
    "OR (location_status = 'unmapped' AND lat IS NULL AND lng IS NULL)); END IF; END $$",
    # Shop-location identity (F-07; models/seller.py): per business, one LINKED shop per (building,
    # floor, unit) where a floor or a unit is stated. Never ``wsp_id`` alone. No existing row can
    # violate it: floor and unit did not exist before this list.
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_shops_business_location ON shops "
    "(business_id, wsp_id, coalesce(lower(floor), ''), coalesce(lower(unit), '')) "
    "WHERE wsp_id IS NOT NULL AND building_identity_status = 'linked' AND (floor IS NOT NULL OR unit IS NOT NULL)",
    # ---------------------------------------------------------------------------------------------
    # WP-C7 hardening — the version of a shop's location state (models/seller.py location_revision).
    # Additive: every existing shop starts at revision 0 (its point as it is now is its first known
    # state; nothing is inferred about earlier moves). The trigger that counts every later change of
    # the point, and refuses a lower value, follows (POSTGRES_LOCATION_REVISION_DDL below — appended to this
    # list so it runs in the same transaction, after the column exists).
    "ALTER TABLE shops ADD COLUMN IF NOT EXISTS location_revision INTEGER NOT NULL DEFAULT 0",
    # The location state a building review was filed for (models/business.py). Nullable: a review that
    # predates the column has none, and accept_review then checks the shop's own state.
    "ALTER TABLE shop_building_reviews ADD COLUMN IF NOT EXISTS shop_source_state VARCHAR(32)",
)


# ----------------------------- the location revision is the database's (WP-C7 hardening) -----------------------------
# shops.location_revision (models/seller.py) is the version of a shop's location state.
# One rule, two spellings. PostgreSQL: a BEFORE UPDATE row trigger (part of _ADDITIVE_DDL below:
# installed on a fresh install and on every upgrade; registered as a guard in ops/db/privileges.py,
# so a production start-up refuses a database without it). SQLite (development / tests): a trigger
# created with the table (models/seller.py) and — for a database that predates it — by create_tables().
#   * the point changed (lat, lng or location_status)      → location_revision = old + 1, at least;
#   * anything else, including an attempt to lower it       → location_revision is never below the old value.
SHOPS_LOCATION_REVISION_TRIGGER = "trg_shops_location_revision"
SHOPS_LOCATION_REVISION_FUNCTION = "shops_location_revision_guard"

POSTGRES_LOCATION_REVISION_DDL: tuple[str, ...] = (
    f"CREATE OR REPLACE FUNCTION {SHOPS_LOCATION_REVISION_FUNCTION}() RETURNS trigger LANGUAGE plpgsql AS $fn$ "
    "BEGIN "
    "IF NEW.lat IS DISTINCT FROM OLD.lat OR NEW.lng IS DISTINCT FROM OLD.lng "
    "OR NEW.location_status IS DISTINCT FROM OLD.location_status THEN "
    "NEW.location_revision := GREATEST(COALESCE(NEW.location_revision, 0), OLD.location_revision + 1); "
    "ELSE "
    "NEW.location_revision := GREATEST(COALESCE(NEW.location_revision, 0), OLD.location_revision); "
    "END IF; "
    "RETURN NEW; END $fn$",
    # CREATE TRIGGER has no IF NOT EXISTS: the catalogue guard keeps every later boot from taking the
    # table lock again (the function above is replaced in place, so the trigger always runs this body).
    "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = "  # nosec B608  # DDL text; the only interpolated fragments are the two module constants above (trigger and function name), no input
    f"'{SHOPS_LOCATION_REVISION_TRIGGER}' AND tgrelid = 'shops'::regclass AND NOT tgisinternal) THEN "
    f"CREATE TRIGGER {SHOPS_LOCATION_REVISION_TRIGGER} BEFORE UPDATE ON shops "
    f"FOR EACH ROW EXECUTE FUNCTION {SHOPS_LOCATION_REVISION_FUNCTION}(); END IF; END $$",
)

# SQLite has no BEFORE-trigger assignment to NEW: the row is corrected right after the UPDATE, in the
# same statement's transaction (recursive triggers are off by default, so the correction does not
# re-fire it). ``IS NOT`` is SQLite's null-safe inequality.
SQLITE_LOCATION_REVISION_DDL: tuple[str, ...] = (
    f"CREATE TRIGGER IF NOT EXISTS {SHOPS_LOCATION_REVISION_TRIGGER} AFTER UPDATE ON shops FOR EACH ROW "  # nosec B608  # DDL text; the only interpolated fragment is the module constant above (trigger name), no input
    "WHEN ((NEW.lat IS NOT OLD.lat OR NEW.lng IS NOT OLD.lng OR NEW.location_status IS NOT OLD.location_status) "
    "AND NEW.location_revision <= OLD.location_revision) "
    "OR NEW.location_revision < OLD.location_revision "
    "BEGIN UPDATE shops SET location_revision = OLD.location_revision + "
    "(NEW.lat IS NOT OLD.lat OR NEW.lng IS NOT OLD.lng OR NEW.location_status IS NOT OLD.location_status) "
    "WHERE rowid = NEW.rowid; END",
)


# ----------------------------- OD-30: the reviewer designations are append-only for every role -----------------------------
# models/business.py BuildingReviewerDesignation. A statement-level BEFORE UPDATE OR DELETE OR TRUNCATE trigger: the
# owner role (the migration credential that writes designations) cannot rewrite or erase one either. Registered as a
# guard in ops/db/privileges.py COMMERCE, so a production start-up refuses a database without it.
DESIGNATION_GUARD_TRIGGER = "trg_building_reviewer_designations_append_only"
DESIGNATION_GUARD_FUNCTION = "building_reviewer_designations_append_only"
POSTGRES_DESIGNATION_GUARD_DDL: tuple[str, ...] = (
    f"CREATE OR REPLACE FUNCTION {DESIGNATION_GUARD_FUNCTION}() RETURNS trigger LANGUAGE plpgsql AS $fn$ "
    "BEGIN RAISE EXCEPTION 'building_reviewer_designations is append-only (a withdrawal is a new row)' "
    "USING ERRCODE = '42501'; END $fn$",
    "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = "  # nosec B608  # DDL text of module constants
    f"'{DESIGNATION_GUARD_TRIGGER}' AND tgrelid = 'building_reviewer_designations'::regclass AND NOT tgisinternal) "
    f"THEN CREATE TRIGGER {DESIGNATION_GUARD_TRIGGER} BEFORE UPDATE OR DELETE OR TRUNCATE "
    f"ON building_reviewer_designations FOR EACH STATEMENT EXECUTE FUNCTION {DESIGNATION_GUARD_FUNCTION}(); "
    "END IF; END $$",
)

_ADDITIVE_DDL = _ADDITIVE_DDL + POSTGRES_LOCATION_REVISION_DDL + POSTGRES_DESIGNATION_GUARD_DDL

# M9 / WP-C9 (core shop operations): the listings columns of the catalogue workflow, the non-negative stock check and
# the OPENING BALANCE of the inventory ledger — literal statements in core/rls_operations.py (OPERATIONS_ADDITIVE_DDL),
# appended so they run in the same transaction, after every table exists.
from PE.commerce.core.rls_operations import OPERATIONS_ADDITIVE_DDL  # noqa: E402

_ADDITIVE_DDL = _ADDITIVE_DDL + OPERATIONS_ADDITIVE_DDL

# OD-30 (decided 2026-12-08; M9 / WP-C9 completion of 2026-12-15): the deactivation of a Staff membership — three
# NULLable columns on ``memberships`` and their CHECK; literal statements in core/rls_governance.py
# (GOVERNANCE_ADDITIVE_DDL), appended so they run in the same transaction. SQLite: _upgrade_sqlite_staff_management.
from PE.commerce.core.rls_governance import GOVERNANCE_ADDITIVE_DDL  # noqa: E402

_ADDITIVE_DDL = _ADDITIVE_DDL + GOVERNANCE_ADDITIVE_DDL

# M10 / WP-C10 correction (2026-12-15): the commission status of a settlement and of a shop receipt — literal
# statements in core/rls_financial.py (FINANCIAL_ADDITIVE_DDL). SQLite: _upgrade_sqlite_finance.
from PE.commerce.core.rls_financial import FINANCIAL_ADDITIVE_DDL  # noqa: E402

_ADDITIVE_DDL = _ADDITIVE_DDL + FINANCIAL_ADDITIVE_DDL


# Global trade-search trigram indexes (navbar unified search) — a PERFORMANCE optimisation applied
# SEPARATELY from the hard additive DDL above, and fail-SOFT. services.search matches a
# ``lower(col) LIKE '%term%'`` (substring, case-insensitive) over the listing title, listing
# description and owning shop name; a plain btree can't serve a leading-wildcard LIKE, so a pg_trgm
# GIN index on ``lower(col)`` makes the bounded candidate pull index-ASSISTED instead of a sequential
# scan. All three are gin_trgm_ops on lower(col) to match the EXACT expression the service filters on.
#
# WHY separate + best-effort (not in _ADDITIVE_DDL): ``CREATE EXTENSION pg_trgm`` needs a privilege the
# recommended least-privilege prod role may lack. If it ran inside the single _apply_additive_columns
# transaction, that failure would roll back EVERY additive migration and break boot. Search works
# WITHOUT the index (it degrades to a bounded seq scan — the candidate cap still bounds cost), so a
# missing index must never take the service down. Each statement is attempted in its OWN transaction
# and a failure is logged and swallowed (mirrors the _ensure_postgis fail-soft philosophy, but softer
# since this is pure perf, never correctness). Idempotent (IF NOT EXISTS) ⇒ safe on every boot.
_SEARCH_TRGM_DDL: tuple[str, ...] = (
    "CREATE EXTENSION IF NOT EXISTS pg_trgm",
    "CREATE INDEX IF NOT EXISTS ix_listings_title_trgm "
    "ON listings USING gin (lower(title) gin_trgm_ops)",
    "CREATE INDEX IF NOT EXISTS ix_listings_description_trgm "
    "ON listings USING gin (lower(description) gin_trgm_ops)",
    "CREATE INDEX IF NOT EXISTS ix_shops_name_trgm "
    "ON shops USING gin (lower(name) gin_trgm_ops)",
)


def _apply_additive_columns(bind=None) -> None:
    """Run the additive DDL (PostgreSQL only — SQLite tests build the current schema directly
    via create_all; the one SQLite upgrade is _upgrade_sqlite_business_identity). Each statement is
    idempotent."""
    with (bind if bind is not None else engine).begin() as conn:
        for stmt in _ADDITIVE_DDL:
            conn.execute(text(stmt))


def _upgrade_sqlite_business_identity(bind) -> None:
    """The M7 upgrade (business identity) of a SQLite database whose ``shops`` table predates it.

    SQLite is the development / test engine; until M7 it had no upgrade path at all (create_all builds
    the current schema on an empty database and never alters an existing table). M7 changes ``shops``
    in two ways ALTER TABLE cannot express on SQLite — a NOT NULL column without a default
    (``business_id``) and a relaxed NOT NULL (``lat`` / ``lng``) — so this is SQLite's own documented
    procedure for such a change (sqlite.org/lang_altertable.html §7): build the new table beside the
    old one, copy every row, swap. It is the SQLite spelling of the PostgreSQL statements in
    ``_ADDITIVE_DDL`` and has the same outcome: one initial business per existing seller, every shop
    attached to its seller's, every shop row kept with its id and values, the table still named
    ``shops``. One transaction (BEGIN IMMEDIATE: a second process waits, then finds it done); any
    error — a row-count mismatch, a broken foreign key — rolls everything back. A no-op when
    ``shops.business_id`` exists."""
    import uuid

    from sqlalchemy import column, insert, literal_column, select, table
    from sqlalchemy.schema import CreateTable

    from PE.commerce.models.seller import Shop

    with bind.connect() as conn:
        def columns(table: str) -> list[str]:
            return [r[1] for r in conn.exec_driver_sql(f"PRAGMA table_info({table})")]

        if "business_id" in columns("shops"):
            return
        conn.commit()                                   # PRAGMA foreign_keys is a no-op inside a transaction
        enforced = conn.exec_driver_sql("PRAGMA foreign_keys").scalar()
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        try:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            try:
                old = columns("shops")
                if "business_id" in old:                # another process upgraded it while we waited
                    conn.rollback()
                    return
                before = conn.exec_driver_sql("SELECT count(*) FROM shops").scalar()
                now = utcnow().replace(tzinfo=None).isoformat(sep=" ")
                sellers = conn.exec_driver_sql(
                    "SELECT s.id, s.user_uuid, s.display_name, s.created_at FROM sellers s "
                    "WHERE NOT EXISTS (SELECT 1 FROM businesses b WHERE b.origin_seller_id = s.id) ORDER BY s.id").all()
                for seller_id, user_uuid, display_name, created_at in sellers:
                    business_id = str(uuid.uuid4())
                    conn.exec_driver_sql(
                        "INSERT INTO businesses (id, owner_user_uuid, trading_name, status, origin_seller_id, "
                        "created_at, updated_at) VALUES (?, ?, ?, 'active', ?, ?, ?)",
                        (business_id, user_uuid, display_name, seller_id, created_at or now, now))
                    conn.exec_driver_sql(
                        "INSERT INTO business_identity_events (id, business_id, shop_id, actor, actor_kind, event, "
                        "detail, created_at) VALUES (?, ?, NULL, 'commerce schema upgrade (M7)', 'migration', "
                        "'business_created', '{\"origin\": \"seller_initial_business\"}', ?)",
                        (str(uuid.uuid4()), business_id, now))
                ddl = str(CreateTable(Shop.__table__).compile(dialect=conn.dialect))
                if "CREATE TABLE shops (" not in ddl:
                    raise RuntimeError("shops upgrade: unexpected CREATE TABLE statement; nothing was changed")
                conn.exec_driver_sql(ddl.replace("CREATE TABLE shops (", "CREATE TABLE shops__m7 (", 1))
                new = [c.name for c in Shop.__table__.columns]
                kept = [c for c in new if c in old]
                # every column the old table has, as it is; the shop's business from its seller's initial
                # business; 'mapped' (every pre-M7 shop has a point)
                target = kept + ["business_id"] + (["location_status"] if "location_status" not in old else [])
                source = [literal_column(c) for c in kept] + [
                    literal_column("(SELECT b.id FROM businesses b WHERE b.origin_seller_id = shops.seller_id)")] + (
                    [literal_column("'mapped'")] if "location_status" not in old else [])
                conn.execute(insert(table("shops__m7", *[column(c) for c in target]))
                             .from_select(target, select(*source).select_from(table("shops"))))
                after = conn.exec_driver_sql("SELECT count(*) FROM shops__m7").scalar()
                if after != before:
                    raise RuntimeError(f"shops upgrade copied {after} of {before} rows; nothing was changed")
                conn.exec_driver_sql("DROP TABLE shops")
                conn.exec_driver_sql("ALTER TABLE shops__m7 RENAME TO shops")
                for index in Shop.__table__.indexes:
                    index.create(conn)
                broken = conn.exec_driver_sql("PRAGMA foreign_key_check").all()
                if broken:
                    raise RuntimeError(f"shops upgrade left {len(broken)} broken foreign key(s); nothing was changed")
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        finally:
            conn.exec_driver_sql(f"PRAGMA foreign_keys={'ON' if enforced else 'OFF'}")
            conn.commit()


def _upgrade_sqlite_location_revision(bind) -> None:
    """The WP-C7 hardening upgrade of a SQLite (development / test) database: ``shops.location_revision``
    — a constant-default column, which SQLite's ALTER TABLE can add —, ``shop_building_reviews.
    shop_source_state`` (nullable) and the trigger that counts every
    change of a shop's point (SQLITE_LOCATION_REVISION_DDL). create_all makes both on a NEW table; this covers a
    ``shops`` table that already existed, including one just rebuilt by the M7 upgrade above (a rebuilt
    table loses its triggers). Idempotent: the column is added once, the trigger is IF NOT EXISTS."""
    with bind.begin() as conn:
        columns = [r[1] for r in conn.exec_driver_sql("PRAGMA table_info(shops)")]
        if "location_revision" not in columns:
            conn.exec_driver_sql("ALTER TABLE shops ADD COLUMN location_revision INTEGER NOT NULL DEFAULT 0")
        for stmt in SQLITE_LOCATION_REVISION_DDL:
            conn.exec_driver_sql(stmt)
        from PE.commerce.core.rls import SQLITE_GUARD_DDL
        for stmt in SQLITE_GUARD_DDL:                      # a shop never changes business (core/rls.py)
            conn.exec_driver_sql(stmt)
        if "shop_source_state" not in [r[1] for r in conn.exec_driver_sql("PRAGMA table_info(shop_building_reviews)")]:
            conn.exec_driver_sql("ALTER TABLE shop_building_reviews ADD COLUMN shop_source_state VARCHAR(32)")


def _upgrade_sqlite_shop_view_key(bind) -> None:
    """2026-12-07: the heartbeat upsert key of a SQLite (development / test) database that predates it — the same
    two statements, in the same order, as the PostgreSQL path (_ADDITIVE_DDL): the (shop, session, viewer) unique
    index, then the superseded (shop, session) one is dropped. No row changes; idempotent."""
    with bind.begin() as conn:
        conn.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS ux_shop_view_events_shop_session_viewer "
                             "ON shop_view_events (shop_id, session_id, COALESCE(viewer_uuid, ''))")
        conn.exec_driver_sql("DROP INDEX IF EXISTS ux_shop_view_events_shop_session")


def _upgrade_sqlite_operations(bind) -> None:
    """The M9 / WP-C9 upgrade of a SQLite (development / test) database: the four ``listings`` columns of the
    catalogue workflow (constant defaults — SQLite's ALTER TABLE can add them; every existing listing stays
    PUBLISHED), 'removed' for a listing soft-deleted before M9, and the OPENING BALANCE of the inventory ledger — one
    row per existing product listing equal to its current quantity, only where it has no ledger row yet. The SQLite
    spelling of OPERATIONS_ADDITIVE_DDL (core/rls_operations.py); idempotent; no quantity is changed. (The
    non-negative CHECK is part of a table create_all builds; SQLite cannot add one to an existing table.)"""
    with bind.begin() as conn:
        columns = [r[1] for r in conn.exec_driver_sql("PRAGMA table_info(listings)")]
        if "catalogue_status" not in columns:
            conn.exec_driver_sql("ALTER TABLE listings ADD COLUMN catalogue_status VARCHAR(16) NOT NULL DEFAULT 'published'")
        if "product_category" not in columns:
            conn.exec_driver_sql("ALTER TABLE listings ADD COLUMN product_category VARCHAR(40)")
        if "item_kind" not in columns:
            conn.exec_driver_sql("ALTER TABLE listings ADD COLUMN item_kind VARCHAR(16) NOT NULL DEFAULT 'product'")
        if "has_variants" not in columns:
            conn.exec_driver_sql("ALTER TABLE listings ADD COLUMN has_variants BOOLEAN NOT NULL DEFAULT 0")
        conn.exec_driver_sql(
            "UPDATE listings SET catalogue_status = 'removed' WHERE is_active = 0 AND catalogue_status = 'published'")
        conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_listings_shop_status ON listings (shop_id, catalogue_status)")
        conn.exec_driver_sql(
            "INSERT INTO inventory_ledger (business_id, shop_id, listing_id, variant_id, delta, balance_after, reason, "
            "actor_user_uuid, actor_kind, note, created_at) "
            "SELECT s.business_id, l.shop_id, l.id, NULL, l.stock_qty, l.stock_qty, 'opening_balance', "
            "'commerce schema upgrade (M9)', 'migration', "
            "'opening balance: the quantity on hand when the ledger began', CURRENT_TIMESTAMP "
            "FROM listings l JOIN shops s ON s.id = l.shop_id "
            "WHERE l.post_kind = 'product' AND l.has_variants = 0 AND l.stock_qty >= 0 "
            "AND NOT EXISTS (SELECT 1 FROM inventory_ledger g WHERE g.listing_id = l.id)")


def _upgrade_sqlite_staff_management(bind) -> None:
    """The OD-30 upgrade (2026-12-15) of a SQLite (development / test) database whose ``memberships`` table predates
    the deactivation of a Staff membership: the three NULLable ``suspended_*`` columns (SQLite's ALTER TABLE can add
    them; no row changes), and the two ``memberships`` triggers of models/governance.py SQLITE_GOVERNANCE_DDL in
    their current text — a trigger has no CREATE OR REPLACE on SQLite, so the superseded ones are dropped and
    created again, in this transaction. The SQLite spelling of GOVERNANCE_ADDITIVE_DDL + the guard of
    core/rls_governance.py; idempotent (a no-op when the column exists). (The CHECK is part of a table create_all
    builds; SQLite cannot add one to an existing table — the trigger refuses the same rows.)"""
    from PE.commerce.models.governance import SQLITE_GOVERNANCE_DDL
    with bind.begin() as conn:
        columns = [r[1] for r in conn.exec_driver_sql("PRAGMA table_info(memberships)")]
        if not columns or "suspended_at" in columns:
            return
        conn.exec_driver_sql("ALTER TABLE memberships ADD COLUMN suspended_by VARCHAR")
        conn.exec_driver_sql("ALTER TABLE memberships ADD COLUMN suspended_at DATETIME")
        conn.exec_driver_sql("ALTER TABLE memberships ADD COLUMN suspension_reason VARCHAR(500)")
        for trigger in ("trg_memberships_guard_u", "trg_memberships_guard_i"):
            conn.exec_driver_sql(f"DROP TRIGGER IF EXISTS {trigger}")
        for table, stmt in SQLITE_GOVERNANCE_DDL:
            if table == "memberships":
                conn.exec_driver_sql(stmt)


def _upgrade_sqlite_finance(bind) -> None:
    """The 2026-12-15 WP-C10 correction of a SQLite (development / test) database built by the first M10 release: the
    NULLable ``commission_status`` of financial_records and shop_receipts (SQLite cannot add a CHECK to an existing
    table; the service writes 'not_assessed' on every new settlement and receipt). Idempotent."""
    with bind.begin() as conn:
        for table in ("financial_records", "shop_receipts"):
            columns = [r[1] for r in conn.exec_driver_sql(f"PRAGMA table_info({table})")]
            if columns and "commission_status" not in columns:
                conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN commission_status VARCHAR(16)")
        # 2026-12-16 (C10 defect 1A): the request fingerprint of an idempotency key (NULL on older rows)
        columns = [r[1] for r in conn.exec_driver_sql("PRAGMA table_info(idempotency_keys)")]
        if columns and "request_fingerprint" not in columns:
            conn.exec_driver_sql("ALTER TABLE idempotency_keys ADD COLUMN request_fingerprint VARCHAR(64)")


def _upgrade_sqlite_shop_hero_media(bind) -> None:
    """The storefront hero slides (Shop.hero_media) of a SQLite (development / test) database whose ``shops`` table
    predates them: one NULLable TEXT column (no row changes; NULL ⇒ no slides). The SQLite spelling of the
    ``ADD COLUMN IF NOT EXISTS hero_media`` statement of _ADDITIVE_DDL; idempotent."""
    with bind.begin() as conn:
        columns = [r[1] for r in conn.exec_driver_sql("PRAGMA table_info(shops)")]
        if columns and "hero_media" not in columns:
            conn.exec_driver_sql("ALTER TABLE shops ADD COLUMN hero_media TEXT")


def apply_row_security(bind=None, model=None) -> dict:
    """Row-level security (core/rls.py): the context functions, the aggregate views, the guards and every
    table's policies, ENABLE + FORCE. One transaction; idempotent (a no-op apart from catalog reads when
    nothing changed). PostgreSQL only — SQLite has no row security (the application layer filters there)."""
    from PE.commerce.core import rls
    with (bind if bind is not None else engine).begin() as conn:
        return rls.install(conn, model)


def _apply_search_indexes(bind=None) -> None:
    """Best-effort creation of the pg_trgm search indexes (PostgreSQL only). Each statement runs in
    its OWN transaction so one failure can't roll back the others, and any failure is logged and
    swallowed — search is CORRECT without these indexes (it degrades to a bounded seq scan), so a
    missing extension privilege must never break boot. Idempotent (IF NOT EXISTS)."""
    for stmt in _SEARCH_TRGM_DDL:
        try:
            with (bind if bind is not None else engine).begin() as conn:
                conn.execute(text(stmt))
        except SQLAlchemyError as exc:
            logger.warning(
                "commerce: could not apply search index step (%s): %s — trade search will run "
                "without the trigram index (bounded seq scan; still correct). Have a superuser run "
                "'CREATE EXTENSION IF NOT EXISTS pg_trgm;' once to enable index-assisted search.",
                exc.__class__.__name__, str(stmt).split("\n")[0],
            )


def _ensure_postgis(bind=None) -> None:
    """Guarantee the PostGIS extension exists before ``create_all`` builds the geography
    columns. Three boot scenarios, distinguished so failures are actionable, not opaque:

      1. Already present (dev, and prod after the first provision) → IF NOT EXISTS is a
         clean no-op for any role, even a non-superuser.
      2. Absent + role may CREATE EXTENSION (superuser/dev) → self-provisions.
      3. Absent + role lacks the privilege (the recommended least-privilege prod role) →
         CREATE EXTENSION raises. We must NOT swallow this: without PostGIS the geography
         columns can't be built and ``create_all`` would fail later with a more confusing
         error. Instead we re-check whether the extension is in fact present (it may have
         been pre-provisioned by a superuser, the documented prod path) and only then
         proceed; otherwise we raise a message that names the exact fix.
    """
    bind = bind if bind is not None else engine
    try:
        with bind.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS postgis"))
        return
    except SQLAlchemyError as exc:
        # Could be a privilege error (role can't CREATE EXTENSION) or the extension's
        # binaries not being installed on the server at all. Re-check actual state on a
        # fresh connection — the failed transaction above is already rolled back.
        if _postgis_installed(bind):
            logger.warning(
                "commerce: could not run CREATE EXTENSION postgis (%s), but the extension "
                "is already present — continuing. (Expected for the least-privilege prod "
                "role; a superuser provisioned PostGIS out of band.)",
                exc.__class__.__name__,
            )
            return
        raise RuntimeError(
            "PostGIS is required but not provisioned in the commerce database, and the "
            "configured role could not create it. Have a superuser run once:\n"
            "    psql -d commerce -c 'CREATE EXTENSION IF NOT EXISTS postgis;'\n"
            "(or install the server package, e.g. postgresql-14-postgis-3, if missing)."
        ) from exc


def _postgis_installed(bind=None) -> bool:
    """True iff the PostGIS extension is registered in the current database. Uses a fresh
    connection so it is unaffected by the rolled-back CREATE EXTENSION transaction."""
    with (bind if bind is not None else engine).connect() as conn:
        return bool(
            conn.execute(
                text("SELECT 1 FROM pg_extension WHERE extname = 'postgis'")
            ).scalar()
        )


# The tenant-context listeners (core/tenancy.py: the transaction-local context at every transaction begin, the
# scoped ORM layer) must be registered in every process that opens a session: importing them here guarantees it.
from PE.commerce.core import tenancy as _tenancy  # noqa: E402,F401
from PE.commerce.core import rls as _rls  # noqa: E402

# SQLite (development / tests): the aggregate views and the shop-business guard, with every create_all — PostgreSQL
# gets them from apply_row_security (core/rls.py).
from sqlalchemy import DDL as _DDL, event as _event  # noqa: E402

for _stmt in _rls.SQLITE_VIEW_DDL + _rls.SQLITE_GUARD_DDL:
    _event.listen(Base.metadata, "after_create", _DDL(_stmt).execute_if(dialect="sqlite"))
