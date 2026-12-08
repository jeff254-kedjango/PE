"""The catalogue of a branch (M9 / WP-C9, F-19 / F-21): items, variants, draft → published → withdrawn.

A CATALOGUE ITEM IS THE EXISTING LISTING (models/listing.py) — nothing is duplicated: an item created here is a
``listings`` row like every other, and a listing created by the legacy route is an item here. What M9 adds to it:

  * ``catalogue_status``: draft → published ⇄ withdrawn (``removed`` = the legacy soft delete). ``is_active`` is kept
    equal to "published", so every public query of the service — all of which already test ``is_active`` — hides a
    draft or withdrawn item; the public queries also test the status itself (``Listing.is_public_clause``), and
    PostgreSQL hides a DRAFT row from everybody but the shop's operators (core/rls.py, core/rls_operations.py);
  * ``product_category`` (the catalogue taxonomy, core/categories.py) and ``item_kind`` (product | service);
  * VARIANTS (``listing_variants``): child rows with their own price and stock. A listing without variants behaves
    exactly as before. With variants, the listing's ``stock_qty`` is the sum of its active variants
    (services/inventory.py) and its price is the list price shown before a variant is chosen;
  * the publication HISTORY (``catalogue_events``, append-only): who created, published, withdrew, and when.
"""
from __future__ import annotations

import json
from typing import Optional

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from PE.commerce.core import categories
from PE.commerce.core.database import utcnow
from PE.commerce.models.listing import (
    CATALOGUE_DRAFT, CATALOGUE_PUBLISHED, CATALOGUE_REMOVED, CATALOGUE_STATUSES, CATALOGUE_WITHDRAWN, ITEM_KINDS,
    POST_KIND_PRODUCT, Listing,
)
from PE.commerce.models.operations import (
    CatalogueEvent, EVENT_CREATED, EVENT_PUBLISHED, EVENT_REMOVED, EVENT_UPDATED, EVENT_VARIANT_ADDED,
    EVENT_VARIANT_ARCHIVED, EVENT_VARIANT_UPDATED, EVENT_WITHDRAWN, ListingVariant, REASON_VARIANT_CONVERSION,
    VARIANT_LIMIT,
)
from PE.commerce.models.seller import LOCATION_MAPPED, Shop
from PE.commerce.services import inventory, operations, pricing, proximity
from PE.commerce.services.operations import OperationError

ATTRIBUTE_LIMIT = 6


# ----------------------------- shapes -----------------------------

def _media(raw: Optional[str]) -> list[str]:
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _attributes(raw: Optional[str]) -> dict:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return {str(k): str(v) for k, v in value.items()} if isinstance(value, dict) else {}


def variants_of(db: Session, listing_ids: list[str], *, active_only: bool = False) -> dict[str, list[ListingVariant]]:
    out: dict[str, list[ListingVariant]] = {}
    if not listing_ids:
        return out
    q = db.query(ListingVariant).filter(ListingVariant.listing_id.in_(listing_ids))
    if active_only:
        q = q.filter(ListingVariant.is_active.is_(True))
    for v in q.order_by(ListingVariant.position, ListingVariant.created_at, ListingVariant.id).all():
        out.setdefault(str(v.listing_id), []).append(v)
    return out


def history_of(db: Session, listing_id: str) -> list[dict]:
    rows = db.query(CatalogueEvent).filter(CatalogueEvent.listing_id == listing_id).order_by(CatalogueEvent.id).all()
    return [{"event": r.event, "from_status": r.from_status, "to_status": r.to_status,
             "actor_user_uuid": r.actor_user_uuid, "actor_role": r.actor_role, "note": r.note, "at": r.created_at}
            for r in rows]


def item_out(listing: Listing, business_id: str, variants: list[ListingVariant],
             history: Optional[list[dict]] = None) -> dict:
    """The PRIVATE (seller-console) shape of an item: every status, with stock."""
    qty, threshold = int(listing.stock_qty), int(listing.low_stock_threshold or 0)
    return {
        "id": str(listing.id), "shop_id": str(listing.shop_id), "business_id": str(business_id),
        "title": listing.title, "description": listing.description, "media_urls": _media(listing.media_urls),
        "item_kind": listing.item_kind, "product_category": listing.product_category,
        "price_cents": int(listing.price_cents), "currency": listing.currency, "pricing_mode": listing.pricing_mode,
        "status": listing.catalogue_status, "is_public": listing.is_public,
        "has_variants": bool(listing.has_variants), "stock_qty": qty, "low_stock_threshold": threshold,
        "is_out_of_stock": qty <= 0, "is_low_stock": 0 < qty <= threshold if threshold > 0 else False,
        "variants": [{"id": str(v.id), "name": v.name, "attributes": _attributes(v.attributes), "sku": v.sku,
                      "price_cents": int(v.price_cents), "stock_qty": int(v.stock_qty),
                      "is_active": bool(v.is_active), "position": int(v.position)} for v in variants],
        "created_at": listing.created_at, "history": history,
    }


def public_item_out(listing: Listing, business_id: str, variants: list[ListingVariant], offers, now) -> dict:
    """The PUBLIC shape: published fields only — availability as a boolean, never a quantity; active variants only;
    no SKU, no threshold, no history."""
    price = pricing.price_for(listing, None, offers, now)
    active = [v for v in variants if v.is_active]
    out_variants = []
    for v in active:
        p = pricing.price_for(listing, v, offers, now)
        out_variants.append({"id": str(v.id), "name": v.name, "attributes": _attributes(v.attributes),
                             "price_cents": p.list_price_cents, "effective_price_cents": p.unit_price_cents,
                             "offer": p.public_offer(), "in_stock": int(v.stock_qty) > 0})
    in_stock = any(v["in_stock"] for v in out_variants) if listing.has_variants else int(listing.stock_qty) > 0
    return {
        "id": str(listing.id), "shop_id": str(listing.shop_id), "business_id": str(business_id),
        "title": listing.title, "description": listing.description, "media_urls": _media(listing.media_urls),
        "item_kind": listing.item_kind, "product_category": listing.product_category, "currency": listing.currency,
        "pricing_mode": listing.pricing_mode, "price_cents": price.list_price_cents,
        "effective_price_cents": price.unit_price_cents, "offer": price.public_offer(), "in_stock": in_stock,
        "has_variants": bool(listing.has_variants), "variants": out_variants,
    }


# ----------------------------- reads -----------------------------

def _item(db: Session, shop_id: str, listing_id: str, *, for_update: bool = False) -> Listing:
    return inventory.shop_listing(db, shop_id, listing_id, for_update=for_update)


def detail(db: Session, authority, listing_id: str) -> dict:
    listing = _item(db, authority.shop_id, listing_id)
    return item_out(listing, authority.business_id, variants_of(db, [str(listing.id)]).get(str(listing.id), []),
                    history_of(db, str(listing.id)))


def items(db: Session, authority, *, status: Optional[str] = None, limit: int = 20,
          cursor: Optional[str] = None) -> tuple[list[dict], Optional[str]]:
    if status is not None and status not in CATALOGUE_STATUSES:
        raise OperationError(422, "status-unknown")
    q = db.query(Listing).filter(Listing.shop_id == authority.shop_id, Listing.post_kind == POST_KIND_PRODUCT)
    q = q.filter(Listing.catalogue_status == status) if status else q.filter(
        Listing.catalogue_status != CATALOGUE_REMOVED)
    before = operations.decode_cursor(cursor, 2)
    if before is not None:
        when = inventory._dt(before[0])
        q = q.filter(or_(Listing.created_at < when, (Listing.created_at == when) & (Listing.id < before[1])))
    rows = q.order_by(Listing.created_at.desc(), Listing.id.desc()).limit(limit + 1).all()
    more, rows = len(rows) > limit, rows[:limit]
    by_listing = variants_of(db, [str(r.id) for r in rows if r.has_variants])
    out = [item_out(r, authority.business_id, by_listing.get(str(r.id), [])) for r in rows]
    return out, (operations.encode_cursor(rows[-1].created_at.isoformat(), rows[-1].id) if more and rows else None)


def public_items(db: Session, shop_id: str, *, category: Optional[str] = None, limit: int = 20,
                 cursor: Optional[str] = None) -> tuple[list[dict], Optional[str]]:
    """GET /shops/{shop_id}/items — published, active, in-stock product items of one shop (the buyer-visibility
    rule of the feed and the storefront)."""
    shop = operations.shop_or_404(db, shop_id)
    q = db.query(Listing).filter(Listing.shop_id == shop_id, Listing.is_public_clause(),
                                 Listing.post_kind == POST_KIND_PRODUCT, Listing.stock_qty > 0)
    if category is not None:
        q = q.filter(Listing.product_category == category)
    before = operations.decode_cursor(cursor, 2)
    if before is not None:
        when = inventory._dt(before[0])
        q = q.filter(or_(Listing.created_at < when, (Listing.created_at == when) & (Listing.id < before[1])))
    rows = q.order_by(Listing.created_at.desc(), Listing.id.desc()).limit(limit + 1).all()
    more, rows = len(rows) > limit, rows[:limit]
    now = utcnow()
    offers = pricing.live_offers(db, shop_id, now)
    by_listing = variants_of(db, [str(r.id) for r in rows if r.has_variants], active_only=True)
    out = [public_item_out(r, shop.business_id, by_listing.get(str(r.id), []), offers, now) for r in rows]
    return out, (operations.encode_cursor(rows[-1].created_at.isoformat(), rows[-1].id) if more and rows else None)


def public_item(db: Session, listing_id: str) -> dict:
    """GET /catalogue/items/{listing_id} — 404 unless published and active (a draft never answers)."""
    listing = db.query(Listing).filter(Listing.id == listing_id, Listing.is_public_clause(),
                                       Listing.post_kind == POST_KIND_PRODUCT).one_or_none()
    if listing is None:
        raise OperationError(404, "item-not-found")
    business_id = db.query(Shop.business_id).filter(Shop.id == listing.shop_id).scalar()
    now = utcnow()
    return public_item_out(listing, business_id,
                           variants_of(db, [str(listing.id)], active_only=True).get(str(listing.id), []),
                           pricing.live_offers(db, str(listing.shop_id), now), now)


# ----------------------------- writes -----------------------------

def record_event(db: Session, listing: Listing, business_id: str, event: str, *, actor_user_uuid: str,
                 actor_role: str, from_status: Optional[str] = None, to_status: Optional[str] = None,
                 note: Optional[str] = None) -> None:
    db.add(CatalogueEvent(listing_id=str(listing.id), shop_id=str(listing.shop_id), business_id=str(business_id),
                          event=event, from_status=from_status, to_status=to_status,
                          actor_user_uuid=actor_user_uuid, actor_role=actor_role,
                          note=" ".join((note or "").split())[:300] or None, created_at=utcnow()))


def _check_category(values: dict) -> None:
    if values.get("product_category") is not None and not categories.is_valid_product_category(
            values["product_category"]):
        raise OperationError(422, "category-unknown")
    if "item_kind" in values and values["item_kind"] not in ITEM_KINDS:
        raise OperationError(422, "item-kind-unknown")


def create(db: Session, authority, values: dict) -> dict:
    """POST /shops/{shop_id}/catalogue/items — a DRAFT: in no public response until it is published."""
    _check_category(values)
    shop = operations.shop_or_404(db, authority.shop_id)
    if shop.location_status != LOCATION_MAPPED:
        raise OperationError(409, "shop-location-unmapped")
    stock = int(values.get("stock_qty") or 0)
    media = values.get("media_urls") or []
    listing = Listing(
        shop_id=str(shop.id), seller_id=str(shop.seller_id), property_uuid=shop.property_uuid,
        title=values["title"], description=(values.get("description") or "").strip() or None,
        price_cents=int(values["price_cents"]), currency=values.get("currency") or "KES",
        media_urls=json.dumps(media) if media else None, intent_weight=1.0, stock_qty=stock,
        low_stock_threshold=int(values.get("low_stock_threshold") or 0),
        pricing_mode=values.get("pricing_mode") or "fixed", is_short_video=False, post_kind=POST_KIND_PRODUCT,
        is_active=False, catalogue_status=CATALOGUE_DRAFT, product_category=values.get("product_category"),
        item_kind=values.get("item_kind") or "product", has_variants=False)
    proximity.set_location(listing, shop.lat, shop.lng)
    db.add(listing)
    db.flush()
    inventory.record_opening(db, business_id=authority.business_id, shop_id=str(shop.id),
                             listing_id=str(listing.id), variant_id=None, quantity=stock,
                             actor_user_uuid=authority.user_uuid, actor_kind=operations.actor_kind(authority))
    record_event(db, listing, authority.business_id, EVENT_CREATED, actor_user_uuid=authority.user_uuid,
                 actor_role=authority.role, to_status=CATALOGUE_DRAFT)
    listing_id = str(listing.id)
    db.commit()
    return detail(db, authority, listing_id)


UPDATABLE = ("title", "description", "media_urls", "item_kind", "product_category", "price_cents", "pricing_mode",
             "low_stock_threshold")


def update(db: Session, authority, listing_id: str, values: dict) -> dict:
    _check_category(values)
    listing = _item(db, authority.shop_id, listing_id, for_update=True)
    if listing.catalogue_status == CATALOGUE_REMOVED:
        db.rollback()
        raise OperationError(409, "item-removed")
    if values.get("pricing_mode") == "bargain" and listing.has_variants:
        db.rollback()
        raise OperationError(409, "pricing-mode-with-variants")
    changed = []
    for field in UPDATABLE:
        if field not in values:
            continue
        value = values[field]
        if field == "description":
            value = (value or "").strip() or None
        elif field == "media_urls":
            value = json.dumps(value) if value else None
        if getattr(listing, field) != value:
            setattr(listing, field, value)
            changed.append(field)
    if changed:
        record_event(db, listing, authority.business_id, EVENT_UPDATED, actor_user_uuid=authority.user_uuid,
                     actor_role=authority.role, note=", ".join(changed))
    db.commit()
    return detail(db, authority, listing_id)


def publish(db: Session, authority, listing_id: str, note: Optional[str] = None) -> dict:
    listing = _item(db, authority.shop_id, listing_id, for_update=True)
    status = listing.catalogue_status
    if status == CATALOGUE_REMOVED:
        db.rollback()
        raise OperationError(409, "item-removed")
    if status == CATALOGUE_PUBLISHED and listing.is_active:
        db.rollback()
        raise OperationError(409, "already-published")
    if int(listing.price_cents) < 1:
        db.rollback()
        raise OperationError(409, "not-publishable", reason="price-required")
    if listing.has_variants and db.query(ListingVariant.id).filter(
            ListingVariant.listing_id == listing.id, ListingVariant.is_active.is_(True)).first() is None:
        db.rollback()
        raise OperationError(409, "not-publishable", reason="variant-required")
    listing.catalogue_status, listing.is_active = CATALOGUE_PUBLISHED, True
    record_event(db, listing, authority.business_id, EVENT_PUBLISHED, actor_user_uuid=authority.user_uuid,
                 actor_role=authority.role, from_status=status, to_status=CATALOGUE_PUBLISHED, note=note)
    db.commit()
    return detail(db, authority, listing_id)


def withdraw(db: Session, authority, listing_id: str, reason: Optional[str] = None) -> dict:
    listing = _item(db, authority.shop_id, listing_id, for_update=True)
    if listing.catalogue_status != CATALOGUE_PUBLISHED:
        db.rollback()
        raise OperationError(409, "not-published")
    listing.catalogue_status, listing.is_active = CATALOGUE_WITHDRAWN, False
    record_event(db, listing, authority.business_id, EVENT_WITHDRAWN, actor_user_uuid=authority.user_uuid,
                 actor_role=authority.role, from_status=CATALOGUE_PUBLISHED, to_status=CATALOGUE_WITHDRAWN,
                 note=reason)
    db.commit()
    return detail(db, authority, listing_id)


def record_removed(db: Session, listing: Listing, user_uuid: str) -> None:
    """The legacy soft delete (services/catalog.py): the item is 'removed' and its history says who removed it."""
    previous = listing.catalogue_status
    listing.catalogue_status = CATALOGUE_REMOVED
    business_id = db.query(Shop.business_id).filter(Shop.id == listing.shop_id).scalar()
    record_event(db, listing, business_id, EVENT_REMOVED, actor_user_uuid=user_uuid, actor_role="owner",
                 from_status=previous, to_status=CATALOGUE_REMOVED)


# ----------------------------- variants -----------------------------

def _clean_attributes(value) -> Optional[str]:
    if not value:
        return None
    if not isinstance(value, dict) or len(value) > ATTRIBUTE_LIMIT:
        raise OperationError(422, "attributes-invalid")
    out = {}
    for k, v in value.items():
        k, v = " ".join(str(k).split()), " ".join(str(v).split())
        if not k or not v or len(k) > 40 or len(v) > 80:
            raise OperationError(422, "attributes-invalid")
        out[k] = v
    return json.dumps(out, sort_keys=True)


def add_variant(db: Session, authority, listing_id: str, values: dict) -> dict:
    listing = _item(db, authority.shop_id, listing_id, for_update=True)
    if listing.catalogue_status == CATALOGUE_REMOVED:
        db.rollback()
        raise OperationError(409, "item-removed")
    if listing.pricing_mode != "fixed":
        db.rollback()
        raise OperationError(409, "item-not-variantable")
    name = " ".join((values.get("name") or "").split())
    if not name:
        db.rollback()
        raise OperationError(422, "name-required")
    attributes = _clean_attributes(values.get("attributes"))
    existing = db.query(ListingVariant).filter(ListingVariant.listing_id == listing.id).all()
    if len(existing) >= VARIANT_LIMIT:
        db.rollback()
        raise OperationError(409, "variant-limit")
    if any(v.name.lower() == name.lower() for v in existing):
        db.rollback()
        raise OperationError(409, "variant-name-taken")
    actor = dict(actor_user_uuid=authority.user_uuid, actor_kind=operations.actor_kind(authority))
    if not listing.has_variants:
        # THE CONVERSION: from now on the stock of this item lives on its variants. What the item itself held is
        # written off it with a ledger row — never silently dropped.
        if int(listing.stock_qty) > 0:
            inventory.change_unit(db, inventory.Movement(
                authority.business_id, str(listing.shop_id), str(listing.id), None, -int(listing.stock_qty),
                REASON_VARIANT_CONVERSION, note="stock moves to the variants", **actor))
            listing = _item(db, authority.shop_id, listing_id, for_update=True)
        listing.has_variants = True
    stock = int(values.get("stock_qty") or 0)
    variant = ListingVariant(
        listing_id=str(listing.id), shop_id=str(listing.shop_id), business_id=authority.business_id, name=name,
        attributes=attributes, sku=" ".join((values.get("sku") or "").split()) or None,
        price_cents=int(values["price_cents"]), stock_qty=stock, position=len(existing))
    db.add(variant)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise OperationError(409, "variant-name-taken")
    inventory.record_opening(db, business_id=authority.business_id, shop_id=str(listing.shop_id),
                             listing_id=str(listing.id), variant_id=str(variant.id), quantity=stock, **actor)
    listing.stock_qty = int(listing.stock_qty) + stock               # the aggregate of the active variants
    record_event(db, listing, authority.business_id, EVENT_VARIANT_ADDED, actor_user_uuid=authority.user_uuid,
                 actor_role=authority.role, note=name)
    db.commit()
    return detail(db, authority, listing_id)


def _variant(db: Session, listing: Listing, variant_id: str) -> ListingVariant:
    variant = db.query(ListingVariant).filter(ListingVariant.id == variant_id,
                                              ListingVariant.listing_id == listing.id).populate_existing(
    ).with_for_update().one_or_none()
    if variant is None:
        db.rollback()
        raise OperationError(404, "variant-not-found")
    return variant


def update_variant(db: Session, authority, listing_id: str, variant_id: str, values: dict) -> dict:
    listing = _item(db, authority.shop_id, listing_id)
    variant = _variant(db, listing, variant_id)
    if not variant.is_active:
        db.rollback()
        raise OperationError(409, "variant-archived")
    if "name" in values:
        name = " ".join((values["name"] or "").split())
        if not name:
            db.rollback()
            raise OperationError(422, "name-required")
        if db.query(ListingVariant.id).filter(ListingVariant.listing_id == listing.id, ListingVariant.id != variant.id,
                                              ListingVariant.name.ilike(name)).first() is not None:
            db.rollback()
            raise OperationError(409, "variant-name-taken")
        variant.name = name
    if "attributes" in values:
        variant.attributes = _clean_attributes(values["attributes"])
    if "sku" in values:
        variant.sku = " ".join((values["sku"] or "").split()) or None
    if "price_cents" in values and values["price_cents"] is not None:
        variant.price_cents = int(values["price_cents"])
    if "position" in values and values["position"] is not None:
        variant.position = int(values["position"])
    variant.updated_at = utcnow()
    record_event(db, listing, authority.business_id, EVENT_VARIANT_UPDATED, actor_user_uuid=authority.user_uuid,
                 actor_role=authority.role, note=variant.name)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise OperationError(409, "variant-name-taken")
    return detail(db, authority, listing_id)


def archive_variant(db: Session, authority, listing_id: str, variant_id: str) -> dict:
    """An archived variant keeps its row (history, past order lines) and holds no stock."""
    listing = _item(db, authority.shop_id, listing_id)
    variant = _variant(db, listing, variant_id)
    if not variant.is_active:
        db.rollback()
        raise OperationError(404, "variant-not-found")
    if int(variant.stock_qty) != 0:
        db.rollback()
        raise OperationError(409, "variant-has-stock")
    variant.is_active, variant.updated_at = False, utcnow()
    record_event(db, listing, authority.business_id, EVENT_VARIANT_ARCHIVED, actor_user_uuid=authority.user_uuid,
                 actor_role=authority.role, note=variant.name)
    db.commit()
    return detail(db, authority, listing_id)
