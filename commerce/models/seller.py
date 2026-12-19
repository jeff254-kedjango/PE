"""Seller (profile = storefront) and Shop models.

The social-commerce moat: a Seller's profile IS their storefront, and a Shop is a
physical point on the map. Shops carry BOTH a PostGIS geography point (the prod source of
truth, GiST-indexed for ST_DWithin radius search) AND plain lat/lng floats. The floats are
not test-only scaffolding — they back the SQLite Haversine test path, ride along in the
client-stitch payload, and aid debugging. A single setter keeps the two representations
from drifting (see services.proximity.set_location).

No cross-DB foreign keys: ``user_uuid`` and ``property_uuid`` are synchronized UUIDs into
the weespas/InSAR databases (architecture doc §3) — indexed string columns, stitched
client-side, never SQL-joined.

M7 (WP-C7): a Shop row is a SHOP LOCATION (``shop_id`` = ``shops.id``) of exactly one BUSINESS
(``shops.business_id``, models/business.py), optionally associated with a BUILDING (``wsp_id``).
The Seller stays the account's storefront profile; the business is the commercial entity.
"""
from PE.commerce.models.geo import Geography
from sqlalchemy import (
    DDL, Boolean, CheckConstraint, Column, DateTime, Float, ForeignKey, Index, Integer, String, Text,
    UniqueConstraint, event, literal_column, text,
)
from sqlalchemy.orm import Session, relationship
from sqlalchemy.sql import func
import json
import uuid

from PE.commerce.core.database import SQLITE_LOCATION_REVISION_DDL, Base, utcnow
from PE.commerce.models.business import Business, BusinessIdentityEvent

# Shop.location_status: 'mapped' — the shop has a point (lat / lng / geog); 'unmapped' — it has none
# yet (a shop location may exist before it is placed). An unmapped shop is in no building, is never
# exported to the twin as a link and never appears in building discovery.
LOCATION_MAPPED, LOCATION_UNMAPPED = "mapped", "unmapped"
# Engineering bounds of the shop-location detail text (not product rules).
FLOOR_MAX = UNIT_MAX = SHOP_NUMBER_MAX = 40
ENTRANCE_MAX = 120
WAYFINDING_MAX = 500


class Seller(Base):
    __tablename__ = "sellers"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()), index=True)
    # == the weespas user id (the token `sub`). NOT a FK — separate database (doc §3).
    user_uuid = Column(String, nullable=False, index=True)
    display_name = Column(String(120), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    # WeesStock market consent (§WeesStock F4 — the investor-facing discovery surface). The
    # seller's credit profile is exposed to investors ONLY after this explicit opt-in; the market
    # endpoints enforce it (an unlisted seller's id is a uniform 404 — no existence leak).
    # Reversible, default-off, and the sole gate between a private score and a public listing.
    weesstock_listed = Column(Boolean, nullable=False, default=False, server_default="false")

    shops = relationship("Shop", back_populates="seller", cascade="all, delete-orphan")


_LOCATION_KEY_WHERE = ("wsp_id IS NOT NULL AND building_identity_status = 'linked' "
                       "AND (floor IS NOT NULL OR unit IS NOT NULL)")


class Shop(Base):
    __tablename__ = "shops"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()), index=True)
    seller_id = Column(String, ForeignKey("sellers.id"), nullable=False, index=True)
    # The business this shop location belongs to — exactly one, always (M7). A Shop created without
    # one joins its seller's INITIAL business (the before_flush hook at the end of this module — the
    # same rule the M7 migration applied to every existing shop). Never changed by a building event.
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False, index=True)
    name = Column(String(160), nullable=False)
    # Seller-PUBLISHED business card (§8 shop profile hovercard). These are OPT-IN business
    # details the seller chooses to show buyers — NOT account PII (commerce owns no identity,
    # S6). Both nullable: an auto-provisioned personal-timeline shop, or a seller who hasn't
    # filled them in, simply has none and the profile card omits the row.
    #   * description — a short "about this shop" blurb, bounded to ~200 words at the API edge.
    #   * contact     — a single public contact line the seller elects to publish (e.g. a
    #                   WhatsApp/phone the seller is happy to show). The buyer still reaches the
    #                   seller via the existing per-listing Ask inquiry regardless.
    description = Column(Text, nullable=True)
    contact = Column(String(255), nullable=True)
    #   * avatar_url — the shop's profile picture / logo. A media URL in the SAME shape as a
    #                  listing's media_urls (an absolute http(s) URL or a relative /uploads/...
    #                  path served by the weespas media pipeline); the frontend resolves it via
    #                  resolveMediaUrl. NULL ⇒ the client falls back to the initials avatar. Not
    #                  PII (S6): a seller-published storefront image, same trust class as the blurb.
    avatar_url = Column(String(512), nullable=True)
    #   * banner_url — the shop's wide cover/hero image (§8 shop profile). Same media-URL shape as
    #                  avatar_url (absolute or /uploads/... relative, resolved via resolveMediaUrl).
    #                  NULL ⇒ the profile shows a plain header (no banner). Distinct from avatar_url:
    #                  the avatar is the square logo used on cards + promotions, the banner is the
    #                  wide backdrop shown only on the shop's own profile. Not PII (S6).
    banner_url = Column(String(512), nullable=True)
    #   * hero_media — the storefront hero slides, in order: a JSON array (Text, like a listing's media_urls) of
    #                  {"kind": "image"|"video", "url": <media URL>, "alt": <≤140 chars or null>}, at most 6.
    #                  Every url under the same media-URL rule as banner_url (schemas/catalog.py HeroMediaItem).
    #                  NULL ⇒ no slides ([]). Independent of banner_url, which stays as it is. Not PII (S6).
    hero_media = Column(Text, nullable=True)
    #   * category   — the shop's trade category (§8 trending rail color + feed signal). A slug from
    #                  core.categories.SHOP_CATEGORIES (validated at the API edge); NULL ⇒ an
    #                  un-categorised / personal-timeline shop (the rail uses a neutral treatment).
    #                  The slug→color map is a frontend presentation concern, never stored here.
    category = Column(String(40), nullable=True, index=True)
    #   * handle     — the shop's shareable URL slug (§8 storefront: /shop/<handle>). One-shot claim
    #                  at shop creation (or later, until first set); case-insensitive-unique via the
    #                  functional index below (Postgres) with API-edge normalization to lowercase
    #                  (both paths). Bounded 3–30 chars, alphanumeric + hyphens, no leading/trailing
    #                  hyphen, no double-hyphen; a small reserved-word deny-list (mine, admin, api,
    #                  new, shop, sellers, ...) is enforced at the API edge, not in the DB. NULL ⇒
    #                  the shop has no handle yet and its storefront URL falls back to the seller_id
    #                  form (/shop/<sellerId>), so shareable links exist for every shop from day one.
    handle = Column(String(40), nullable=True)
    # Stitch key to an InSAR/weespas building footprint (Confirmed safety badge). Optional:
    # a shop may not sit on a monitored footprint.
    property_uuid = Column(String, nullable=True, index=True)
    # Permanent building identity (M5.2 Workstream 2). ``wsp_id`` is ISSUED BY THE TWIN and only ever
    # written here by applying a twin reference result (services/building_identity.py) — commerce never
    # derives, guesses or mints one. The shop's identifier stays ``id``: a shop id is a REFERENCE to a
    # building, never an identity, and several shops may sit in one building (not unique).
    #   * building_identity_status — the outcome of the last applied result for this shop:
    #     linked | unlinked | conflict | unresolved | ambiguous | invalid; NULL ⇒ never checked.
    #     Only ``linked`` means ``wsp_id`` is the shop's building; under ``conflict`` it is the reference
    #     the twin still holds open (in dispute), and it is NULL for every other status.
    #   * building_identity_checked_at — when that outcome was last stored (changed), UTC.
    wsp_id = Column(String(64), nullable=True, index=True)
    building_identity_status = Column(String(16), nullable=True)
    building_identity_checked_at = Column(DateTime(timezone=True), nullable=True)
    # Where in the building the shop is (M7, F-05) — all optional, owner-supplied, bounded text.
    # Shown to the owner, and publicly only for a shop that building discovery lists (a LINKED shop).
    # floor + unit are also part of the shop-location key (uq_shops_business_location below).
    floor = Column(String(FLOOR_MAX), nullable=True)
    unit = Column(String(UNIT_MAX), nullable=True)
    shop_number = Column(String(SHOP_NUMBER_MAX), nullable=True)
    entrance = Column(String(ENTRANCE_MAX), nullable=True)
    wayfinding = Column(String(WAYFINDING_MAX), nullable=True)
    # Dual-path location: floats (fallback + stitch payload) + PostGIS geography (prod). NULL together
    # exactly when location_status = 'unmapped' (ck_shops_location_status; M7 — before it they were
    # NOT NULL, and every existing row is 'mapped').
    location_status = Column(String(16), nullable=False, default=LOCATION_MAPPED, server_default=LOCATION_MAPPED)
    # How many times the shop's POINT has changed (placed, moved, removed) — the version of its location
    # state. Counted BY THE DATABASE (the trigger below / core/database.py), for every writer: an UPDATE
    # that changes lat, lng or location_status adds one, and no UPDATE can lower it. Nothing in the
    # application writes it. It is what a twin reference result is bound to
    # (services/building_identity.py ``source_state``): an answer exported for revision n is applied
    # only while the shop is still at revision n — a result for where the shop used to be is refused.
    location_revision = Column(Integer, nullable=False, server_default="0")
    lat = Column(Float, nullable=True)
    lng = Column(Float, nullable=True)
    # spatial_index=False: GeoAlchemy2's auto spatial-index DDL assumes SpatiaLite on
    # SQLite (CreateSpatialIndex) and would break the test path. The GiST index is declared
    # explicitly below instead — one source of truth, skipped cleanly on SQLite.
    geog = Column(Geography(geometry_type="POINT", srid=4326, spatial_index=False), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    seller = relationship("Seller", back_populates="shops")
    business = relationship("Business", back_populates="shops")
    listings = relationship("Listing", back_populates="shop", cascade="all, delete-orphan")

    __table_args__ = (
        # GiST in prod (PostGIS only — skipped on SQLite); btree (lat,lng) backs the
        # SQLite bbox prefilter and is harmless in prod.
        Index("ix_shops_geog_gist", "geog", postgresql_using="gist"),
        Index("ix_shops_latlng", "lat", "lng"),
        # Handle uniqueness is case-insensitive: a functional UNIQUE index on lower(handle) enforces
        # that "MamaMboga" and "mamamboga" can't both exist. Postgres-only expression — SQLite tests
        # rely on API-edge lowercase normalization + a plain unique guard (the service catches the
        # IntegrityError on collision and 409s). NULL handles are allowed to coexist (a partial
        # WHERE clause skips them explicitly so the index doesn't reject multiple un-claimed shops).
        Index(
            "uq_shops_handle_lower",
            func.lower(handle),
            unique=True,
            postgresql_where=(handle.isnot(None)),
        ),
        CheckConstraint(
            "(location_status = 'mapped' AND lat IS NOT NULL AND lng IS NOT NULL) "
            "OR (location_status = 'unmapped' AND lat IS NULL AND lng IS NULL)",
            name="ck_shops_location_status",
        ),
        # Shop-location identity (F-07): within ONE business, one shop per (building, floor, unit) —
        # compared case-insensitively, a missing floor / unit as ''. It applies only where the key
        # exists: the shop is LINKED to a building and states a floor or a unit. It is scoped by
        # business_id, so two shops of different businesses in one building — even in one unit — are
        # never duplicates, and ``wsp_id`` alone is never unique. services/businesses.py and
        # services/building_identity.py check it first (409 / reported for review); this is the backstop.
        Index(
            "uq_shops_business_location",
            business_id, wsp_id,
            func.coalesce(func.lower(floor), literal_column("''")),
            func.coalesce(func.lower(unit), literal_column("''")),
            unique=True,
            postgresql_where=text(_LOCATION_KEY_WHERE),
            sqlite_where=text(_LOCATION_KEY_WHERE),
        ),
    )


# The location revision is the DATABASE's (core/database.py: one rule, a PostgreSQL trigger installed by
# the additive DDL and a SQLite trigger). On SQLite it is created with the table:
for _stmt in SQLITE_LOCATION_REVISION_DDL:
    event.listen(Shop.__table__, "after_create", DDL(_stmt).execute_if(dialect="sqlite"))


class ShopSponsoredCapOverride(Base):
    """A shop's request for — and staff decision on — a per-shop override of the sponsored-lane cap
    (§8.3 fairness cap, ``settings.feed_sponsored_max_per_shop``). One row per shop (UNIQUE), so a
    re-application UPSERTS the same row rather than piling duplicates.

    Semantics (deliberately narrow to avoid foot-guns): the override affects the feed ONLY when
    ``status == 'approved'`` AND ``approved_cap`` is a positive int — then that shop is allowed
    ``approved_cap`` sponsored slots instead of the global default. ``pending``/``rejected`` (or a
    non-positive approved_cap) fall back to the default, so a not-yet-decided or rejected request is
    simply inert. ``requested_cap`` is what the seller asked for (audit); ``approved_cap`` is what
    staff granted (may differ). ``decided_by`` snapshots the deciding staffer's token ``sub`` (NOT a
    FK — weespas owns identity, doc §3). Bounded by ``settings.boost_cap_override_max`` at the edge.
    """
    __tablename__ = "shop_sponsored_cap_overrides"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()), index=True)
    shop_id = Column(String, ForeignKey("shops.id"), nullable=False, index=True)
    requested_cap = Column(Integer, nullable=False)
    # pending | approved | rejected. Python + server default so a fresh row is inert until decided.
    status = Column(String(16), nullable=False, default="pending", server_default="pending")
    # The staff-granted absolute cap. NULL until approved; cleared on reject. Only a positive value
    # (with status='approved') ever reaches the feed hot path.
    approved_cap = Column(Integer, nullable=True)
    # Deciding staffer's token sub (audit). NOT a FK — separate identity DB (doc §3).
    decided_by = Column(String, nullable=True)
    decided_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow,
    )

    __table_args__ = (
        # One override record per shop → makes apply_for_override an idempotent UPSERT.
        UniqueConstraint("shop_id", name="uq_shop_cap_override_shop"),
        # The admin pending-queue read filters on status.
        Index("ix_shop_cap_override_status", "status"),
    )


class ShopSubscription(Base):
    """A user "following" a shop to get its updates (§8 "Notify"). Mirrors SavedListing exactly:
    a UNIQUE (user_uuid, shop_id) makes the follow idempotent (a double-follow is a no-op, never a
    duplicate row) and a concurrent follow-race resolves to "already following" (the caught
    IntegrityError, no 500). The follower COUNT for a shop is a single COUNT; the caller's own
    follow-state for a set of shops is one batched membership query (no N+1).

    This persists the subscription only — actual push / in-app delivery of a followed shop's stock
    changes is a deliberate downstream seam (no notification store yet); the row is the durable
    intent a delivery path will later read. ``user_uuid`` is the weespas user id (token sub) — NOT
    a FK (separate database, doc §3)."""
    __tablename__ = "shop_subscriptions"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()), index=True)
    # The follower (weespas user id). NOT a FK — separate database (doc §3).
    user_uuid = Column(String, nullable=False, index=True)
    shop_id = Column(String, ForeignKey("shops.id"), nullable=False, index=True)
    # Python-side default so a future "my follows" keyset cursor round-trips on SQLite (see
    # core.database.utcnow); server_default is the DB-side fallback.
    created_at = Column(DateTime(timezone=True), default=utcnow, server_default=func.now())

    __table_args__ = (
        # One follow per (user, shop): makes toggle_follow idempotent + powers the count/membership.
        UniqueConstraint("user_uuid", "shop_id", name="uq_shop_sub_user_shop"),
        # "my follows" keyset, newest-first, scoped to the caller.
        Index("ix_shop_sub_user_created", "user_uuid", "created_at"),
    )


# ----------------------------- a shop always has a business (M7) -----------------------------

def initial_business(session: Session, seller: Seller) -> Business:
    """The seller's INITIAL business — the one the M7 migration created for every existing seller —
    found or, for a seller that has none yet, created (pending in ``session``, with its audit event).
    Idempotent: ``businesses.origin_seller_id`` is UNIQUE, so a seller has at most one."""
    if seller.id is None:                       # a pending seller: the PK default has not run yet
        seller.id = str(uuid.uuid4())
    for obj in session.new:
        if isinstance(obj, Business) and obj.origin_seller_id == seller.id:
            return obj
    with session.no_autoflush:
        found = session.query(Business).filter(Business.origin_seller_id == seller.id).one_or_none()
    if found is not None:
        return found
    business = Business(id=str(uuid.uuid4()), owner_user_uuid=seller.user_uuid,
                        trading_name=seller.display_name, origin_seller_id=seller.id)
    session.add(business)
    session.add(BusinessIdentityEvent(
        business_id=business.id, actor=seller.user_uuid or "unknown", actor_kind="system",
        event="business_created", detail=json.dumps({"origin": "seller_initial_business"}),
    ))
    return business


@event.listens_for(Session, "before_flush")
def _shop_joins_its_sellers_initial_business(session, _flush_context, _instances):
    """A Shop about to be inserted WITHOUT a business joins its seller's initial business — exactly
    what the migration did for the shops that existed before M7. This keeps every writer that knows
    nothing of businesses (the personal-timeline shop, the demo seeders, a pre-M7 caller of POST
    /shops) correct instead of failing on ``business_id NOT NULL``. A shop given a business is left alone."""
    for obj in list(session.new):
        if not isinstance(obj, Shop) or obj.business_id is not None or obj.business is not None:
            continue
        seller = obj.seller
        if seller is None and obj.seller_id is not None:
            seller = next((o for o in session.new if isinstance(o, Seller) and o.id == obj.seller_id), None)
            if seller is None:
                with session.no_autoflush:
                    seller = session.get(Seller, obj.seller_id)
        if seller is None:
            continue                            # no seller either: the NOT NULL constraints answer
        obj.business = initial_business(session, seller)
