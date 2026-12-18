"""Public discovery of PE's OWN Commerce shops and products — contract ``pe-commerce-discovery/1`` (M11 / WP-C11).

What this module serves (plan 15 §9; docs/commerce/public-discovery-contract.md — the authoritative contract text):

  * SHOP CARDS — one card per shop location (``shop_id``), each with its own ``business_id``; shops sharing a
    building are never collapsed, sharing a building says nothing about sharing a business, and one business may have
    branches in many buildings. Only the published fields of plan 15 §14.2 plus the pre-existing public location
    point (``BEYOND_14_2`` of tests/test_public_discovery_fields.py) — never a stock quantity, a supplier, a sales or
    finance figure, a WeeStock credit profile / limit / status / balance / exposure (OD-25), a staff or membership
    record, a customer record, a conversation, a presence entry, a registration reference, a legal name or an owner.
  * PRODUCT CARDS — published, active, in-stock catalogue items (the buyer-visibility rule of the catalogue,
    services/catalogue_items.public_items) with availability as a boolean, never the quantity, and their shop.
  * BUILDINGS — the shops of up to ``BUILDINGS_BATCH_MAX`` canonical building identities. A shop is under a building
    ONLY when the twin LINKED it (services/building_identity.shops_by_building: ``building_identity_status`` =
    ``linked``, a point, exact ``wsp_id`` equality). Never by proximity, never by a candidate footprint, never by a
    ``wsp_id`` this service derives. Whether that identity is still an ACTIVE, ADMITTED, non-simulated building is
    the twin's to say: the web client checks it against the twin API (``GET /v1/assets/{wsp_id}``) before it draws a
    marker — Commerce is given no twin data beyond ``wsp_id`` (plan 15 §9 item 7).
  * An UNLINKED shop (no building, a building under review / in conflict / unresolved, or never checked) is still
    discoverable — in the shop and product lists, the street exploration, the comparison and its own card — with its
    own published point only (``location``) and ``building: null``. It is in no building answer.
  * NEIGHBOURHOOD filter — the existing Commerce ``neighbourhoods`` rectangles (development / reverse-geocode areas,
    approximate, services/reverse_geocode.py). They are NOT official wards and are never presented as such. A shop's
    neighbourhood is the highest-priority rectangle containing its own point (the reverse-geocode rule); the filter
    returns exactly the shops whose resolved neighbourhood is the one asked. OFFICIAL WARD filtering is UNAVAILABLE:
    Commerce holds no ward boundaries, and wards come only from genuine admitted boundaries (M11 Core) — none is
    admitted; asking for a ward is answered 409 ``ward-boundaries-unavailable`` (unavailable is not zero shops).
  * STREET exploration — the shops whose OWN published point lies within ``width_m`` of a street centreline the client
    supplies (from its map), ordered along the line. This is a spatial search of shop points along a line; it never
    places a shop in a building.
  * COMPARISON — up to ``COMPARE_MAX`` shop cards side by side with their published opening status, fulfilment options
    and a summary of their PUBLIC catalogue (count of published in-stock items, product categories, public price
    range). Nothing private.
  * RATINGS — the EXISTING verified-purchase mechanism only (services/reviews: one review per SETTLED order, by its
    buyer), summarised per seller as everywhere else in Commerce. A review is counted only when NOTHING it rests on is
    recorded as development-generated in the durable provenance table ``synthetic_provenance`` (the seeder's
    contract): not the review, not its order, not the reviewer's account, not the listing, not the listing's shop
    (OD-38). The historical seeder prefix ``demo-…`` stays excluded as a second, older guard — it is no longer the
    source of truth. When the provenance cannot be read (the table is absent or unreadable) ratings are reported
    UNAVAILABLE (``available: false``, no average, no count): an unknown-provenance review is never counted, and
    "no rating" is never claimed either. No review is deleted; no new review, moderation or ranking.

  * SYNTHETIC PROVENANCE (2026-12-17, THE TWO-TAP RULE). Every shop card and product card carries
    ``provenance: {"development_data": true | false | null, "basis": "synthetic_provenance"}`` — whether the shop (or
    its business), or the product (its listing, or its shop) is recorded as development-generated in the durable
    ``synthetic_provenance`` table. ``null`` = the provenance could not be read: UNKNOWN, never "genuine" (the clients
    label it). The tap is this service's EXISTING environment setting (``COMMERCE_ENV``):
      DEVELOPMENT  development-generated shops and products are served, each flagged ``development_data: true``;
      PRODUCTION   they are EXCLUDED from every discovery answer in the database query itself (lists, one shop, the
                   catalogue, buildings, street, comparison), whatever any flag says; and when the provenance cannot
                   be read every discovery route answers 503 ``provenance-unavailable`` — fail closed, never a card
                   of unknown provenance presented as genuine.

Reads only. Every query here runs as the restricted runtime role with NO shop context: the public-read policies of
shops, listings, reviews, neighbourhoods, shop settings / hours, and the owner-owned, non-updatable view
``public_business_names`` (core/rls.py VIEWS: the trading name of an ACTIVE business, nothing else). A shop of a
business that is not active is not discoverable.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence

from sqlalchemy import and_, column, exists, func, or_, select, table
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from PE.commerce.core import categories
from PE.commerce.core.config import settings
from PE.commerce.core.database import utcnow
from PE.commerce.models.listing import POST_KIND_PRODUCT, Listing
from PE.commerce.models.neighbourhood import Neighbourhood
from PE.commerce.models.review import Review
from PE.commerce.models.seller import LOCATION_MAPPED, Shop
from PE.commerce.services import branches, building_identity, catalogue_items, operations, pricing
from PE.commerce.services.operations import OperationError

FORMAT = "pe-commerce-discovery/1"
CONTRACT_DOC = "docs/commerce/public-discovery-contract.md"

BUILDINGS_BATCH_MAX = 50              # = the existing by-building cap (schemas.SHOPS_BY_BUILDING_BATCH_MAX)
BUILDINGS_RESULT_MAX = 500            # shops in one building answer; ``truncated`` says when cut
PAGE_DEFAULT, PAGE_MAX = 20, 50
COMPARE_MIN, COMPARE_MAX = 1, 4           # one shop alone is its comparison row; a comparison is 2 … 4
STREET_POINTS_MAX = 20                # vertices of a supplied street centreline
STREET_LENGTH_MAX_M = 5_000.0         # a street segment, not a city
STREET_WIDTH_DEFAULT_M, STREET_WIDTH_MAX_M = 40.0, 200.0
STREET_RESULT_MAX = 200
Q_MAX = 80
PRODUCT_IDS_MAX = 50                  # ``id`` filter of the products route (a product comparison asks 2 … 4)
BBOX_MAX_DEG = 0.5                    # a bounding box larger than ~55 km on a side is refused

# The older guard: reviews written by the documented synthetic demo seeders (reviewer id prefix). The source of truth
# is the durable provenance below; this prefix is kept so historical seeder rows stay excluded even if never recorded.
SYNTHETIC_REVIEWER_PREFIX = "demo-"
# The seeder's durable provenance of development-generated records (BRIEF shared contract; owned by the seeder: the
# model, DDL, policies and privileges are theirs). Read here through a lightweight table construct with the contract's
# exact columns — this module defines no table and never writes to it.
synthetic_provenance = table("synthetic_provenance", column("entity_kind"), column("entity_id"))
# What a review rests on, by provenance kind: a review is synthetic when ANY of these is recorded.
SYNTHETIC_REVIEW_KINDS = ("review", "order", "account", "listing", "shop")
RATINGS_UNAVAILABLE = "provenance-unreadable"
PROVENANCE_BASIS = "synthetic_provenance"
PROVENANCE_UNAVAILABLE = "provenance-unavailable"
RATING_BASIS = "verified_purchase"    # services/reviews.py: the buyer of a SETTLED order, once per order
RATING_SCOPE = "seller"               # the existing mechanism summarises per seller (reviews.seller_id)
NEIGHBOURHOOD_BASIS = ("commerce neighbourhood rectangle (development / reverse-geocode area, approximate) — "
                       "not an official ward or administrative boundary")
WARD_UNAVAILABLE = ("official ward boundaries are not available to Commerce discovery: wards come only from genuine "
                    "admitted boundaries (M11 Core) and none is admitted; unavailable is not zero")

# The owner-owned view of the published trading names (core/rls.py VIEWS) — not part of Base.metadata.
public_business_names = table("public_business_names", column("business_id"), column("trading_name"))

_EARTH_M = 6_371_008.8
logger = logging.getLogger(__name__)


# ----------------------------- validation -----------------------------

def _check_shop_category(value: Optional[str]) -> None:
    if value is not None and not categories.is_valid_category(value):
        raise OperationError(422, "shop-category-unknown")


def _check_product_category(value: Optional[str]) -> None:
    if value is not None and not categories.is_valid_product_category(value):
        raise OperationError(422, "product-category-unknown")


def _check_q(q: Optional[str]) -> Optional[str]:
    if q is None:
        return None
    q = q.strip()
    if not q:
        return None
    if len(q) > Q_MAX:
        raise OperationError(422, "q-too-long")
    return q


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def parse_bbox(raw: Optional[str]) -> Optional[tuple[float, float, float, float]]:
    """``west,south,east,north`` (EPSG:4326 degrees) or None."""
    if raw is None or raw == "":
        return None
    try:
        w, s, e, n = (float(v) for v in raw.split(","))
    except ValueError:
        raise OperationError(422, "bbox-invalid") from None
    if not all(math.isfinite(v) for v in (w, s, e, n)) or not (-180 <= w < e <= 180 and -90 <= s < n <= 90):
        raise OperationError(422, "bbox-invalid")
    if e - w > BBOX_MAX_DEG or n - s > BBOX_MAX_DEG:
        raise OperationError(422, "bbox-too-large")
    return w, s, e, n


def parse_line(raw: Optional[str]) -> list[tuple[float, float]]:
    """``lng,lat;lng,lat[;…]`` — 2 … STREET_POINTS_MAX vertices, at most STREET_LENGTH_MAX_M long."""
    if not raw:
        raise OperationError(422, "line-required")
    pts: list[tuple[float, float]] = []
    for part in raw.split(";"):
        try:
            lng, lat = (float(v) for v in part.split(","))
        except ValueError:
            raise OperationError(422, "line-invalid") from None
        if not (math.isfinite(lng) and math.isfinite(lat) and -180 <= lng <= 180 and -90 <= lat <= 90):
            raise OperationError(422, "line-invalid")
        pts.append((lng, lat))
    if not 2 <= len(pts) <= STREET_POINTS_MAX:
        raise OperationError(422, "line-invalid")
    length = sum(_metres(a, b) for a, b in zip(pts, pts[1:]))
    if length <= 0:
        raise OperationError(422, "line-invalid")
    if length > STREET_LENGTH_MAX_M:
        raise OperationError(422, "line-too-long")
    return pts


def check_ward(ward: Optional[str]) -> None:
    if ward is not None:
        raise OperationError(409, "ward-boundaries-unavailable")


# ----------------------------- geometry (local metres; a street is short) -----------------------------

def _metres(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat0 = math.radians((a[1] + b[1]) / 2)
    dx = math.radians(b[0] - a[0]) * math.cos(lat0) * _EARTH_M
    dy = math.radians(b[1] - a[1]) * _EARTH_M
    return math.hypot(dx, dy)


def _along(line: Sequence[tuple[float, float]], p: tuple[float, float]) -> tuple[float, float]:
    """(distance along the line to the nearest point, distance off the line) in metres — an equirectangular projection
    around the line's first vertex (exact enough for ≤ 5 km)."""
    lat0 = math.radians(line[0][1])
    kx, ky = math.cos(lat0) * _EARTH_M * math.pi / 180, _EARTH_M * math.pi / 180

    def xy(q):
        return ((q[0] - line[0][0]) * kx, (q[1] - line[0][1]) * ky)

    px, py = xy(p)
    best = (math.inf, 0.0)
    walked = 0.0
    for a, b in zip(line, line[1:]):
        ax, ay = xy(a)
        bx, by = xy(b)
        dx, dy = bx - ax, by - ay
        seg = math.hypot(dx, dy)
        t = 0.0 if seg == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (seg * seg)))
        off = math.hypot(px - (ax + t * dx), py - (ay + t * dy))
        if off < best[0]:
            best = (off, walked + t * seg)
        walked += seg
    return best[1], best[0]


# ----------------------------- neighbourhoods -----------------------------

@dataclass(frozen=True)
class _Area:
    slug: str
    name: str
    min_lat: float
    max_lat: float
    min_lng: float
    max_lng: float
    priority: int


def _areas(db: Session) -> list[_Area]:
    rows = db.query(Neighbourhood).order_by(Neighbourhood.priority.asc(), Neighbourhood.slug.asc()).all()
    return [_Area(r.slug, r.name, r.min_lat, r.max_lat, r.min_lng, r.max_lng, int(r.priority or 0)) for r in rows]


def _resolve(areas: Iterable[_Area], lat, lng) -> Optional[_Area]:
    """The reverse-geocode rule (services/reverse_geocode.py): the highest-priority rectangle containing the point."""
    if lat is None or lng is None:
        return None
    for a in areas:                                   # ordered by priority, slug
        if a.min_lat <= lat <= a.max_lat and a.min_lng <= lng <= a.max_lng:
            return a
    return None


def neighbourhoods(db: Session) -> dict:
    return {"format": FORMAT,
            "neighbourhoods": [{"slug": a.slug, "name": a.name} for a in _areas(db)],
            "neighbourhood_basis": NEIGHBOURHOOD_BASIS,
            "wards": {"available": False, "reason": WARD_UNAVAILABLE}}


def _area_by_slug(areas: list[_Area], slug: Optional[str]) -> Optional[_Area]:
    if slug is None:
        return None
    for a in areas:
        if a.slug == slug:
            return a
    raise OperationError(422, "neighbourhood-unknown")


# ----------------------------- synthetic provenance: the two taps -----------------------------

def _synthetic(kind: str, ref):
    return exists(select(synthetic_provenance.c.entity_id).where(
        synthetic_provenance.c.entity_kind == kind, synthetic_provenance.c.entity_id == ref))


def production() -> bool:
    """The tap: this service's existing environment setting (COMMERCE_ENV). No other mode authority."""
    return bool(settings.is_production())


def _guarded(db: Session, run):
    """Run a read of a development table; ``DBAPIError`` when it is absent / unreadable. On PostgreSQL inside a
    savepoint (a failed statement would otherwise abort the request's transaction)."""
    if db.get_bind().dialect.name == "postgresql":
        with db.begin_nested():
            return run()
    return run()


def recorded_synthetic(db: Session, wanted: dict[str, Iterable[str]]) -> Optional[set[tuple[str, str]]]:
    """The (kind, id) pairs of ``wanted`` ({kind: ids}) recorded as development-generated. ``None`` when the provenance
    cannot be read (UNKNOWN — never read as "none recorded")."""
    p = synthetic_provenance.c
    clauses = []
    for kind, ids in wanted.items():
        ids = sorted({str(i) for i in ids if i})
        if ids:
            clauses.append(and_(p.entity_kind == kind, p.entity_id.in_(ids)))
    stmt = (select(p.entity_kind, p.entity_id).where(or_(*clauses)) if clauses
            else select(p.entity_kind, p.entity_id).limit(1))            # nothing asked: still prove it is readable
    try:
        rows = _guarded(db, lambda: db.execute(stmt).all())
    except DBAPIError as exc:
        logger.warning("discovery provenance unreadable (%s: %s)", type(getattr(exc, "orig", exc)).__name__,
                       str(getattr(exc, "orig", exc)).splitlines()[0][:200])
        return None
    return {(str(k), str(i)) for k, i in rows} if clauses else set()


def require_tap(db: Session) -> None:
    """PRODUCTION: discovery answers only when the provenance is readable (503 otherwise — fail closed). The exclusion
    itself is in the queries (``_genuine_shop`` / ``_genuine_listing``). DEVELOPMENT: nothing to require."""
    if production() and recorded_synthetic(db, {}) is None:
        raise OperationError(503, PROVENANCE_UNAVAILABLE)


def _genuine_shop():
    """Not recorded as development-generated: neither the shop nor its business."""
    return and_(~_synthetic("shop", Shop.id), ~_synthetic("business", Shop.business_id))


def _genuine_listing():
    return ~_synthetic("listing", Listing.id)


def _shop_development(shops: Iterable[Shop], recorded: Optional[set]) -> dict[str, Optional[bool]]:
    """shop id → development-generated? (None: unknown)."""
    return {str(s.id): (None if recorded is None else
                        (("shop", str(s.id)) in recorded or ("business", str(s.business_id)) in recorded))
            for s in shops}


def provenance_out(development: Optional[bool]) -> dict:
    return {"development_data": development, "basis": PROVENANCE_BASIS}


# ----------------------------- ratings (the existing verified mechanism) -----------------------------


def verified_ratings(db: Session, seller_ids: Iterable[str]) -> Optional[dict[str, tuple[float, int]]]:
    """(average, count) per seller over GENUINE verified-purchase reviews: services/reviews.seller_ratings minus every
    review whose review / order / reviewer account / listing / shop is recorded in ``synthetic_provenance`` (and the
    older ``demo-`` prefix). Sellers without one are absent (unrated). ``None`` when the provenance cannot be read —
    ratings are then UNAVAILABLE (never computed over reviews of unknown provenance)."""
    ids = sorted({str(s) for s in seller_ids if s})
    if not ids:
        return {}
    # the listing's shop through a join of the outer query (each EXISTS correlates to this review's row only)
    synthetic = or_(_synthetic("review", Review.id), _synthetic("order", Review.order_id),
                    _synthetic("account", Review.reviewer_uuid), _synthetic("listing", Review.listing_id),
                    _synthetic("shop", Listing.shop_id))
    query = (db.query(Review.seller_id, func.avg(Review.rating), func.count(Review.id))
             .outerjoin(Listing, Listing.id == Review.listing_id)
             .filter(Review.seller_id.in_(ids), ~Review.reviewer_uuid.like(SYNTHETIC_REVIEWER_PREFIX + "%"), ~synthetic)
             .group_by(Review.seller_id))
    try:
        if db.get_bind().dialect.name == "postgresql":
            # a savepoint: on PostgreSQL a failed statement (absent relation, no privilege) would otherwise abort the
            # whole request transaction (SQLite's does not, and pysqlite's savepoints are unreliable)
            with db.begin_nested():
                rows = query.all()
        else:
            rows = query.all()
    except DBAPIError as exc:
        # reported (the database's own message, which names no person); the ratings are then unavailable
        logger.warning("discovery ratings unavailable: synthetic_provenance unreadable (%s: %s)",
                       type(getattr(exc, "orig", exc)).__name__, str(getattr(exc, "orig", exc)).splitlines()[0][:200])
        return None
    return {str(sid): (round(float(avg), 2), int(n)) for sid, avg, n in rows}


def _rating_out(ratings: Optional[dict], seller_id) -> dict:
    if ratings is None:
        return {"average": None, "count": None, "available": False, "basis": RATING_BASIS, "scope": RATING_SCOPE}
    avg, n = ratings.get(str(seller_id)) or (None, 0)
    return {"average": avg, "count": n, "available": True, "basis": RATING_BASIS, "scope": RATING_SCOPE}


# ----------------------------- cards -----------------------------

def _eligible(db: Session):
    """Shops of ACTIVE businesses, with their published trading name. PRODUCTION: never a development-generated
    shop or business (excluded here, in the query)."""
    q = (db.query(Shop, public_business_names.c.trading_name)
         .join(public_business_names, public_business_names.c.business_id == Shop.business_id))
    return q.filter(_genuine_shop()) if production() else q


def _building_out(shop: Shop) -> Optional[dict]:
    wsp = building_identity.linked_wsp_id(shop)
    if wsp is None or shop.location_status != LOCATION_MAPPED:
        return None
    return {"wsp_id": wsp, "floor": shop.floor, "unit": shop.unit, "shop_number": shop.shop_number,
            "entrance": shop.entrance, "wayfinding": shop.wayfinding}


def _location_out(shop: Shop) -> dict:
    mapped = shop.location_status == LOCATION_MAPPED and shop.lat is not None and shop.lng is not None
    return {"status": "mapped" if mapped else "unmapped",
            "lat": shop.lat if mapped else None, "lng": shop.lng if mapped else None,
            "basis": "shop_published_point"}


def shop_card(shop: Shop, trading_name: Optional[str], areas: list[_Area], ratings: dict,
              development: Optional[bool] = None) -> dict:
    area = _resolve(areas, shop.lat, shop.lng) if shop.location_status == LOCATION_MAPPED else None
    return {
        "shop_id": str(shop.id),
        "business_id": str(shop.business_id),
        "trading_name": trading_name,
        "name": shop.name,
        "shop_category": shop.category,
        "description": shop.description,
        "media": {"avatar_url": shop.avatar_url, "banner_url": shop.banner_url},
        "location": _location_out(shop),
        "building": _building_out(shop),
        "neighbourhood": {"slug": area.slug, "name": area.name} if area else None,
        "rating": _rating_out(ratings, shop.seller_id),
        "provenance": provenance_out(development),
    }


def _cards(db: Session, rows, areas: Optional[list[_Area]] = None) -> list[dict]:
    areas = _areas(db) if areas is None else areas
    ratings = verified_ratings(db, [s.seller_id for s, _t in rows])
    dev = _shop_development([s for s, _t in rows], recorded_synthetic(
        db, {"shop": [s.id for s, _t in rows], "business": [s.business_id for s, _t in rows]}))
    return [shop_card(s, t, areas, ratings, dev[str(s.id)]) for s, t in rows]


def _has_public_item(product_category: Optional[str] = None):
    """EXISTS a published, active, in-stock product item of the shop (of the category, when given)."""
    q = (Listing.shop_id == Shop.id) & Listing.is_public_clause() & (Listing.post_kind == POST_KIND_PRODUCT) \
        & (Listing.stock_qty > 0)
    if product_category is not None:
        q = q & (Listing.product_category == product_category)
    if production():
        q = q & _genuine_listing()
    return Listing.__table__.select().where(q).exists()


def _in_rect(q, area: _Area):
    return q.filter(Shop.location_status == LOCATION_MAPPED, Shop.lat >= area.min_lat, Shop.lat <= area.max_lat,
                    Shop.lng >= area.min_lng, Shop.lng <= area.max_lng)


def _in_bbox(q, bbox):
    w, s, e, n = bbox
    return q.filter(Shop.location_status == LOCATION_MAPPED, Shop.lat >= s, Shop.lat <= n, Shop.lng >= w,
                    Shop.lng <= e)


def search_shops(db: Session, *, shop_category: Optional[str] = None, product_category: Optional[str] = None,
                 neighbourhood: Optional[str] = None, ward: Optional[str] = None, q: Optional[str] = None,
                 bbox: Optional[str] = None, limit: Optional[int] = None, cursor: Optional[str] = None) -> dict:
    """Shop cards, ordered by shop id (keyset cursor). Filters combine (AND)."""
    require_tap(db)
    check_ward(ward)
    _check_shop_category(shop_category)
    _check_product_category(product_category)
    q = _check_q(q)
    box = parse_bbox(bbox)
    n = min(limit or PAGE_DEFAULT, PAGE_MAX)
    areas = _areas(db)
    area = _area_by_slug(areas, neighbourhood)
    query = _eligible(db)
    if shop_category is not None:
        query = query.filter(Shop.category == shop_category)
    if product_category is not None:
        query = query.filter(_has_public_item(product_category))
    if q is not None:
        query = query.filter(or_(Shop.name.ilike(_like(q), escape="\\"),
                                 public_business_names.c.trading_name.ilike(_like(q), escape="\\")))
    if box is not None:
        query = _in_bbox(query, box)
    if area is not None:
        query = _in_rect(query, area)
    after = operations.decode_cursor(cursor, 1)
    if after is not None:
        query = query.filter(Shop.id > after[0])
    query = query.order_by(Shop.id)
    out: list = []
    last_id = None
    # A neighbourhood filter keeps only the shops whose RESOLVED neighbourhood is the one asked (rectangles overlap):
    # read in chunks until the page is full or the rows end.
    chunk = n + 1 if area is None else max(4 * n, 50)
    offset = 0
    exhausted = False
    while len(out) <= n:
        rows = query.offset(offset).limit(chunk).all()
        offset += len(rows)
        if len(rows) < chunk:
            exhausted = True
        for s, t in rows:
            if area is not None and (_resolve(areas, s.lat, s.lng) or area).slug != area.slug:
                continue
            out.append((s, t))
            if len(out) > n:
                break
        if exhausted or len(out) > n:
            break
    more = len(out) > n
    out = out[:n]
    if out:
        last_id = str(out[-1][0].id)
    return {"format": FORMAT, "shops": _cards(db, out, areas),
            "next_cursor": operations.encode_cursor(last_id) if more and last_id else None,
            "neighbourhood_basis": NEIGHBOURHOOD_BASIS if area is not None else None}


def shop(db: Session, shop_id: str) -> dict:
    """One shop's card with its published opening status and fulfilment options; 404 unless discoverable."""
    require_tap(db)
    row = _eligible(db).filter(Shop.id == shop_id).one_or_none()
    if row is None:
        raise OperationError(404, "not-found")
    card = _cards(db, [row])[0]
    return {"format": FORMAT, "shop": {**card, **_open_and_fulfilment(db, shop_id)}}


def _open_and_fulfilment(db: Session, shop_id: str) -> dict:
    st = branches.status_of(db, shop_id)
    f = branches.fulfilment_of(db, shop_id)
    return {"hours": {"state": st["state"], "open_now": st["open_now"], "next_change_at": st["next_change_at"]},
            "fulfilment": {k: f.get(k) for k in ("collection_offered", "delivery_offered")}}


def buildings(db: Session, wsp_ids: Sequence[str]) -> dict:
    """Shop cards of up to BUILDINGS_BATCH_MAX canonical building identities, grouped by building. Only shops the twin
    LINKED (exact ``wsp_id``) with a point, of active businesses; every shop its own card. A building with none is
    absent — never an error, never a nearest-building guess."""
    require_tap(db)
    asked = list(dict.fromkeys(wsp_ids))
    if not 1 <= len(asked) <= BUILDINGS_BATCH_MAX:
        raise OperationError(422, "wsp-id-count")
    if not all(building_identity.is_canonical_wsp_id(w) for w in asked):
        raise OperationError(422, "wsp-id-not-canonical")
    linked, truncated = building_identity.shops_by_building(db, asked, limit=BUILDINGS_RESULT_MAX)
    ids = [str(s.id) for s in linked]
    rows = _eligible(db).filter(Shop.id.in_(ids)).order_by(Shop.wsp_id, Shop.id).all() if ids else []
    grouped: dict[str, list[dict]] = {}
    for card in _cards(db, rows):
        b = card["building"]
        if b is None or b["wsp_id"] not in asked:          # defensive: only what was asked, only what is linked
            continue
        grouped.setdefault(b["wsp_id"], []).append(card)
    return {"format": FORMAT,
            "buildings": [{"wsp_id": w, "shops": grouped[w]} for w in asked if w in grouped],
            "truncated": truncated, "building_rule": "linked_by_twin_reference_only"}


def street(db: Session, line: str, *, width_m: Optional[float] = None, shop_category: Optional[str] = None,
           product_category: Optional[str] = None) -> dict:
    """The discoverable shops whose own published point lies within ``width_m`` of the supplied centreline, ordered
    along it (``along_m``), each with its distance off the line (``offset_m``)."""
    require_tap(db)
    pts = parse_line(line)
    width = STREET_WIDTH_DEFAULT_M if width_m is None else float(width_m)
    if not (math.isfinite(width) and 1 <= width <= STREET_WIDTH_MAX_M):
        raise OperationError(422, "width-invalid")
    _check_shop_category(shop_category)
    _check_product_category(product_category)
    lat_pad = width / 111_000.0
    lng_pad = width / max(1.0, 111_000.0 * math.cos(math.radians(pts[0][1])))
    w = min(p[0] for p in pts) - lng_pad
    e = max(p[0] for p in pts) + lng_pad
    s = min(p[1] for p in pts) - lat_pad
    n = max(p[1] for p in pts) + lat_pad
    query = _in_bbox(_eligible(db), (w, s, e, n))
    if shop_category is not None:
        query = query.filter(Shop.category == shop_category)
    if product_category is not None:
        query = query.filter(_has_public_item(product_category))
    hits = []
    for shop_row, t in query.order_by(Shop.id).limit(5_000).all():
        along, off = _along(pts, (shop_row.lng, shop_row.lat))
        if off <= width:
            hits.append((along, off, shop_row, t))
    hits.sort(key=lambda h: (h[0], str(h[2].id)))
    truncated = len(hits) > STREET_RESULT_MAX
    hits = hits[:STREET_RESULT_MAX]
    cards = _cards(db, [(h[2], h[3]) for h in hits])
    for card, h in zip(cards, hits):
        card["street"] = {"along_m": round(h[0], 1), "offset_m": round(h[1], 1)}
    length = sum(_metres(a, b) for a, b in zip(pts, pts[1:]))
    return {"format": FORMAT, "shops": cards, "truncated": truncated,
            "street": {"length_m": round(length, 1), "width_m": width, "points": len(pts),
                       "basis": "client_supplied_centreline"}}


def compare(db: Session, shop_ids: Sequence[str]) -> dict:
    """COMPARE_MIN … COMPARE_MAX discoverable shops side by side (the first is the path's). 404 if any is not
    discoverable (no partial comparison)."""
    require_tap(db)
    ids = list(dict.fromkeys(shop_ids))
    if not COMPARE_MIN <= len(ids) <= COMPARE_MAX:
        raise OperationError(422, "compare-count")
    rows = _eligible(db).filter(Shop.id.in_(ids)).all()
    if len(rows) != len(ids):
        raise OperationError(404, "not-found")
    order = {sid: i for i, sid in enumerate(ids)}
    rows.sort(key=lambda r: order[str(r[0].id)])
    out = []
    for card in _cards(db, rows):
        sid = card["shop_id"]
        out.append({**card, **_open_and_fulfilment(db, sid), "catalogue": _catalogue_summary(db, sid)})
    return {"format": FORMAT, "shops": out}


def _catalogue_summary(db: Session, shop_id: str) -> dict:
    """Of the shop's PUBLIC catalogue only (the items anybody can list at GET /shops/{id}/items). Prices are the
    public item's own (services/catalogue_items.public_item_out: a variant item is priced by its active variants)."""
    query = db.query(Listing).filter(Listing.shop_id == shop_id, Listing.is_public_clause(),
                                     Listing.post_kind == POST_KIND_PRODUCT, Listing.stock_qty > 0)
    if production():
        query = query.filter(_genuine_listing())
    rows = query.order_by(Listing.id).limit(500).all()
    now = utcnow()
    offers = pricing.live_offers(db, shop_id, now) if rows else []
    variants = catalogue_items.variants_of(db, [str(r.id) for r in rows if r.has_variants], active_only=True)
    prices: list[int] = []
    for r in rows:
        item = catalogue_items.public_item_out(r, "", variants.get(str(r.id), []), offers, now)
        if item["has_variants"]:
            prices += [v["effective_price_cents"] for v in item["variants"] if v.get("effective_price_cents") is not None]
        elif item.get("effective_price_cents") is not None:
            prices.append(item["effective_price_cents"])
    currencies = sorted({r.currency for r in rows if r.currency})
    return {"published_items": len(rows),
            "product_categories": sorted({r.product_category for r in rows if r.product_category}),
            "price_range_cents": {"min": min(prices), "max": max(prices)} if prices else None,
            "currency": currencies[0] if len(currencies) == 1 else None}


def search_products(db: Session, *, product_category: Optional[str] = None, shop_category: Optional[str] = None,
                    neighbourhood: Optional[str] = None, ward: Optional[str] = None, q: Optional[str] = None,
                    bbox: Optional[str] = None, limit: Optional[int] = None, cursor: Optional[str] = None,
                    shop_id: Optional[str] = None, ids: Optional[Sequence[str]] = None) -> dict:
    """Product cards (published, active, in stock) of discoverable shops, newest first, each with its shop's card.
    ``shop_id``: one shop's public catalogue (the Twin workbench's catalogue view) — the same published items as
    GET /shops/{shop_id}/items, nothing more. ``ids`` (1 … PRODUCT_IDS_MAX product ids): exactly those products that
    are discoverable — what a side-by-side PRODUCT comparison asks (an undiscoverable id is simply absent)."""
    require_tap(db)
    ids = list(dict.fromkeys(str(i) for i in ids)) if ids else None
    if ids is not None and not 1 <= len(ids) <= PRODUCT_IDS_MAX:
        raise OperationError(422, "product-id-count")
    check_ward(ward)
    _check_shop_category(shop_category)
    _check_product_category(product_category)
    q = _check_q(q)
    box = parse_bbox(bbox)
    n = min(limit or PAGE_DEFAULT, PAGE_MAX)
    areas = _areas(db)
    area = _area_by_slug(areas, neighbourhood)
    query = (db.query(Listing, Shop, public_business_names.c.trading_name)
             .join(Shop, Shop.id == Listing.shop_id)
             .join(public_business_names, public_business_names.c.business_id == Shop.business_id)
             .filter(Listing.is_public_clause(), Listing.post_kind == POST_KIND_PRODUCT, Listing.stock_qty > 0))
    if production():
        query = query.filter(_genuine_shop(), _genuine_listing())
    if ids is not None:
        query = query.filter(Listing.id.in_(ids))
    if product_category is not None:
        query = query.filter(Listing.product_category == product_category)
    if shop_category is not None:
        query = query.filter(Shop.category == shop_category)
    if shop_id is not None:
        query = query.filter(Shop.id == shop_id)
    if q is not None:
        query = query.filter(or_(Listing.title.ilike(_like(q), escape="\\"),
                                 Listing.description.ilike(_like(q), escape="\\")))
    if box is not None:
        query = _in_bbox(query, box)
    if area is not None:
        query = _in_rect(query, area)
    before = operations.decode_cursor(cursor, 2)
    if before is not None:
        from PE.commerce.services import inventory
        when = inventory._dt(before[0])
        query = query.filter(or_(Listing.created_at < when, (Listing.created_at == when) & (Listing.id < before[1])))
    query = query.order_by(Listing.created_at.desc(), Listing.id.desc())
    picked: list = []
    offset, chunk = 0, (n + 1 if area is None else max(4 * n, 50))
    while len(picked) <= n:
        rows = query.offset(offset).limit(chunk).all()
        offset += len(rows)
        for lst, s, t in rows:
            if area is not None and (_resolve(areas, s.lat, s.lng) or area).slug != area.slug:
                continue
            picked.append((lst, s, t))
            if len(picked) > n:
                break
        if len(rows) < chunk or len(picked) > n:
            break
    more = len(picked) > n
    picked = picked[:n]
    now = utcnow()
    shop_ids = sorted({str(s.id) for _l, s, _t in picked})
    offers = {sid: pricing.live_offers(db, sid, now) for sid in shop_ids}
    variants = catalogue_items.variants_of(db, [str(lst.id) for lst, _s, _t in picked if lst.has_variants],
                                           active_only=True)
    ratings = verified_ratings(db, [s.seller_id for _l, s, _t in picked])
    recorded = recorded_synthetic(db, {"shop": [s.id for _l, s, _t in picked],
                                       "business": [s.business_id for _l, s, _t in picked],
                                       "listing": [lst.id for lst, _s, _t in picked]})
    shop_dev = _shop_development([s for _l, s, _t in picked], recorded)
    items = []
    for lst, s, t in picked:
        item = catalogue_items.public_item_out(lst, s.business_id, variants.get(str(lst.id), []),
                                               offers.get(str(s.id), []), now)
        item = {k: item[k] for k in PRODUCT_FIELDS}
        dev = shop_dev[str(s.id)]
        item["shop"] = shop_card(s, t, areas, ratings, dev)
        # a product is development data when its listing is recorded, or its shop is (unknown stays unknown)
        item["provenance"] = provenance_out(None if recorded is None else bool(dev or ("listing", str(lst.id)) in recorded))
        items.append(item)
    nxt = None
    if more and picked:
        last = picked[-1][0]
        nxt = operations.encode_cursor(last.created_at.isoformat(), last.id)
    return {"format": FORMAT, "products": items, "next_cursor": nxt,
            "neighbourhood_basis": NEIGHBOURHOOD_BASIS if area is not None else None}


# ----------------------------- development-only simulated placements -----------------------------
# The seeder's development-only table (BRIEF shared contract): a SIMULATED placement of a seeded shop at an M4
# candidate interior point. It is never a building link (it sets no wsp_id; the reference workflow never accepts it),
# never a building marker, never in a building answer. Served ONLY by the development-only route (routers/discovery.py:
# refused in production and unless explicitly enabled), each row labelled. The M4 candidate id, tile reference, run
# ids and placement method stay internal.
dev_shop_placements = table("dev_shop_placements", column("shop_id"), column("county_code"), column("lat"),
                            column("lng"), column("label"))
DEV_PLACEMENT_LABEL = "simulated_development_placement"
DEV_PLACEMENTS_MAX = 500


def dev_placements(db: Session, bbox: Optional[str]) -> dict:
    """Simulated development placements of discoverable shops inside ``bbox`` (required). 409 when the development
    table is absent or unreadable (e.g. any production-like database) — unavailable, never an empty answer. Refused
    outright in production (the route answers 404 first; this is the service's own guard)."""
    if production():
        raise OperationError(404, "not-found")
    box = parse_bbox(bbox)
    if box is None:
        raise OperationError(422, "bbox-required")
    w, s_, e, n = box
    p = dev_shop_placements.c
    query = (db.query(p.shop_id, p.lat, p.lng, p.county_code, p.label, Shop.name)
             .join(Shop, Shop.id == p.shop_id)
             .join(public_business_names, public_business_names.c.business_id == Shop.business_id)
             .filter(p.lat >= s_, p.lat <= n, p.lng >= w, p.lng <= e)
             # a shop the twin LINKED to a building (a development identity through the reference workflow) is shown
             # under that building — its simulated placement is superseded and no longer served
             .filter(or_(Shop.wsp_id.is_(None), Shop.building_identity_status.is_(None),
                         Shop.building_identity_status != building_identity.LINKED))
             .order_by(p.shop_id).limit(DEV_PLACEMENTS_MAX + 1))
    try:
        rows = _guarded(db, query.all)
    except DBAPIError:
        raise OperationError(409, "dev-placements-unavailable")
    out = [{"shop_id": str(sid), "name": name, "lat": float(lat), "lng": float(lng), "county_code": county,
            "label": DEV_PLACEMENT_LABEL}
           for sid, lat, lng, county, label, name in rows[:DEV_PLACEMENTS_MAX] if label == DEV_PLACEMENT_LABEL]
    return {"format": FORMAT, "simulated": True, "label": DEV_PLACEMENT_LABEL,
            "statement": ("simulated development placement: a seeded development shop placed at a generated point; "
                          "not a building link, not a real location"),
            "placements": out, "truncated": len(rows) > DEV_PLACEMENTS_MAX}


# The product card: the public catalogue item (schemas/operations.py PublicItemOut) as published — §14.2's name,
# description, media, category, variant names, public price, availability as a boolean.
PRODUCT_FIELDS = ("id", "shop_id", "business_id", "title", "description", "media_urls", "item_kind",
                  "product_category", "currency", "pricing_mode", "price_cents", "effective_price_cents", "offer",
                  "in_stock", "has_variants", "variants")


def contract() -> dict:
    """The machine-readable summary of the contract (for the web clients and for M14, which may consume it — OD-39 A).
    The authoritative text: docs/commerce/public-discovery-contract.md."""
    return {
        "format": FORMAT,
        "document": CONTRACT_DOC,
        "scope": "PE's own Commerce businesses, shop locations and products only (OD-39 A); no third-party places",
        "routes": [
            "GET /api/v1/discovery/contract",
            "GET /api/v1/discovery/neighbourhoods",
            "GET /api/v1/discovery/shops",
            "GET /api/v1/discovery/shops/{shop_id}",
            "GET /api/v1/discovery/products",
            "GET /api/v1/discovery/buildings",
            "GET /api/v1/discovery/street",
            "GET /api/v1/discovery/compare/{shop_id}",
        ],
        "identities": {"shop_id": "one shop location", "business_id": "the business the shop belongs to",
                       "wsp_id": "the twin's permanent building identity (present only when the twin linked it)",
                       "rule": "wsp_id, business_id and shop_id are distinct; one building may hold many shops of "
                               "many businesses; one business may have shops in many buildings"},
        "building_rule": ("a shop is under a building only when the twin LINKED its reference to that canonical "
                          "wsp_id; never by proximity or candidate footprint; the identity is confirmed at the twin "
                          "(GET /v1/assets/{wsp_id} discovery_eligibility, pe-twin-discovery-eligibility/1: active, "
                          "permanent, currently valid, exactly one current identity, admitted, origin on the "
                          "environment's allowlist) before any marker is drawn — production: real-data identities "
                          "only; development: also development identities, labelled Development data"),
        "rating": {"basis": RATING_BASIS, "scope": RATING_SCOPE,
                   "excluded": ("every review whose review, order, reviewer account, listing or shop is recorded in "
                                "synthetic_provenance (development-generated); also the historical seeder prefix "
                                "'demo-…'"),
                   "unavailable": "available=false (no average, no count) when the provenance cannot be read"},
        "provenance": {"field": "provenance.development_data (true | false | null) on every shop card and product card",
                       "basis": PROVENANCE_BASIS,
                       "unknown": "null when the provenance cannot be read: unknown, never genuine",
                       "environment": "production" if production() else "development",
                       "production": ("development-generated shops and products are excluded from every answer; "
                                      "503 provenance-unavailable when the provenance cannot be read"),
                       "development": "development-generated shops and products are served, each flagged"},
        "neighbourhood_basis": NEIGHBOURHOOD_BASIS,
        "wards": {"available": False, "reason": WARD_UNAVAILABLE},
        "never_public": ["stock quantities", "supplier data and prices", "sales and finance figures",
                         "WeeStock credit profile, limits, status, balances, exposure (OD-25)",
                         "staff and membership data", "customer records", "conversations", "presence entries",
                         "registration references", "legal name", "owner identity"],
        "limits": {"buildings_batch_max": BUILDINGS_BATCH_MAX, "page_max": PAGE_MAX, "compare_max": COMPARE_MAX,
                   "street_points_max": STREET_POINTS_MAX, "street_length_max_m": STREET_LENGTH_MAX_M,
                   "street_width_max_m": STREET_WIDTH_MAX_M, "bbox_max_deg": BBOX_MAX_DEG,
                   "product_ids_max": PRODUCT_IDS_MAX},
    }
