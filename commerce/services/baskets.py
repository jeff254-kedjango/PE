"""Baskets (M9 / WP-C9, F-23 / F-25): one active basket per customer per shop, many lines, server-computed prices.

  * The basket belongs to ONE shop (``shop_id``) and ONE customer (the verified token ``sub``); the database holds
    "one active basket per customer per shop" as a partial unique index.
  * A line is (item, optional variant, quantity). It stores NO price: every response is priced by the server at that
    moment (services/pricing.py), and the order is priced again — and frozen — at checkout (services/shop_orders.py).
  * A basket reserves NO stock: ``available`` / ``problem`` say what would stop a checkout, without disclosing a
    quantity.
  * A member with ``sales.basket.manage`` may read the shop's active baskets and set lines in one (assistance in the
    shop, F-25). Placing the order stays the customer's own act.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from PE.commerce.core.database import utcnow
from PE.commerce.models.business import Business
from PE.commerce.models.listing import POST_KIND_PRODUCT, Listing
from PE.commerce.models.operations import (
    BASKET_ABANDONED, BASKET_ACTIVE, BASKET_LINE_LIMIT, Basket, BasketLine, ListingVariant, item_key,
)
from PE.commerce.models.seller import Shop
from PE.commerce.services import branches, catalogue_items, operations, pricing
from PE.commerce.services.operations import OperationError

PROBLEM_UNAVAILABLE, PROBLEM_STOCK = "unavailable", "insufficient-stock"


def basketable(listing: Optional[Listing], variant: Optional[ListingVariant]) -> bool:
    """May this item be in a basket NOW: a published, active, fixed-price product (with a live variant when it has
    variants)."""
    if listing is None or not listing.is_public or listing.post_kind != POST_KIND_PRODUCT:
        return False
    if listing.pricing_mode != "fixed" or int(listing.price_cents) < 1:
        return False
    if listing.has_variants:
        return variant is not None and bool(variant.is_active) and str(variant.listing_id) == str(listing.id)
    return variant is None


def refuse_own_shop(db: Session, user_uuid: str, shop: Shop) -> None:
    """The business Owner does not order from a shop of its own business (as with legacy orders)."""
    if db.query(Business.id).filter(Business.id == shop.business_id,
                                    Business.owner_user_uuid == user_uuid).first() is not None:
        raise OperationError(403, "own-shop")


def priced_lines(db: Session, basket: Basket, now=None) -> list[dict]:
    """Every line of the basket with its item, its price NOW and what would stop a checkout."""
    now = now or utcnow()
    lines = db.query(BasketLine).filter(BasketLine.basket_id == basket.id).order_by(
        BasketLine.created_at, BasketLine.id).all()
    listings = {str(li.id): li for li in db.query(Listing).filter(
        Listing.id.in_([ln.listing_id for ln in lines])).all()} if lines else {}
    variants = {str(v.id): v for v in db.query(ListingVariant).filter(
        ListingVariant.id.in_([ln.variant_id for ln in lines if ln.variant_id])).all()} if lines else {}
    offers = pricing.live_offers(db, str(basket.shop_id), now)
    out = []
    for ln in lines:
        listing = listings.get(str(ln.listing_id))
        variant = variants.get(str(ln.variant_id)) if ln.variant_id else None
        ok = basketable(listing, variant) and (listing is not None and str(listing.shop_id) == str(basket.shop_id))
        problem = None
        if not ok:
            problem = PROBLEM_UNAVAILABLE
        elif int(variant.stock_qty if variant is not None else listing.stock_qty) < int(ln.quantity):
            problem = PROBLEM_STOCK
        price = pricing.price_for(listing, variant, offers, now) if listing is not None and (
            variant is not None or not ln.variant_id) else None
        media = catalogue_items._media(listing.media_urls) if listing is not None else []
        out.append({
            "line": ln, "listing": listing, "variant": variant, "price": price, "problem": problem,
            "view": {
                "line_id": str(ln.id), "listing_id": str(ln.listing_id), "variant_id": ln.variant_id,
                "title": listing.title if listing is not None else "", "variant_name": variant.name if variant else None,
                "media_url": media[0] if media else None, "quantity": int(ln.quantity),
                "list_price_cents": price.list_price_cents if price else 0,
                "unit_price_cents": price.unit_price_cents if price else 0,
                "offer": price.public_offer() if price else None,
                "line_total_cents": price.unit_price_cents * int(ln.quantity) if price else 0,
                "available": problem is None, "problem": problem, "assisted": bool(ln.assisted)},
        })
    return out


def basket_out(db: Session, shop_id: str, basket: Optional[Basket], *, member_view: bool = False) -> dict:
    fulfilment = branches.fulfilment_of(db, shop_id)
    if basket is None:
        return {"basket_id": None, "shop_id": shop_id, "status": "none", "currency": "KES", "lines": [],
                "line_count": 0, "subtotal_cents": 0, "discount_cents": 0, "total_cents": 0,
                "fulfilment": fulfilment, "updated_at": None, "customer_name": None}
    priced = priced_lines(db, basket)
    views = [p["view"] for p in priced]
    subtotal = sum(v["list_price_cents"] * v["quantity"] for v in views)
    total = sum(v["line_total_cents"] for v in views)
    currencies = {p["listing"].currency for p in priced if p["listing"] is not None}
    return {"basket_id": str(basket.id), "shop_id": str(basket.shop_id), "status": basket.status,
            "currency": sorted(currencies)[0] if currencies else "KES", "lines": views, "line_count": len(views),
            "subtotal_cents": subtotal, "discount_cents": subtotal - total, "total_cents": total,
            "fulfilment": fulfilment, "updated_at": basket.updated_at,
            "customer_name": basket.customer_name if member_view else None}


def active_basket(db: Session, user_uuid: str, shop_id: str, *, for_update: bool = False) -> Optional[Basket]:
    q = db.query(Basket).filter(Basket.customer_uuid == user_uuid, Basket.shop_id == shop_id,
                                Basket.status == BASKET_ACTIVE)
    if for_update:
        q = q.populate_existing().with_for_update()
    return q.one_or_none()


def mine(db: Session, user_uuid: str, shop_id: str) -> dict:
    operations.shop_or_404(db, shop_id)
    return basket_out(db, shop_id, active_basket(db, user_uuid, shop_id))


def my_baskets(db: Session, user_uuid: str) -> list[dict]:
    rows = db.query(Basket).filter(Basket.customer_uuid == user_uuid, Basket.status == BASKET_ACTIVE).order_by(
        Basket.updated_at.desc(), Basket.id).limit(100).all()
    return [basket_out(db, str(b.shop_id), b) for b in rows]


def _item_for_basket(db: Session, shop_id: str, listing_id: str, variant_id: Optional[str]):
    listing = db.query(Listing).filter(Listing.id == listing_id, Listing.shop_id == shop_id,
                                       Listing.is_public_clause()).one_or_none()
    if listing is None:
        raise OperationError(404, "item-not-found")
    if listing.post_kind != POST_KIND_PRODUCT or listing.pricing_mode != "fixed" or int(listing.price_cents) < 1:
        raise OperationError(409, "item-not-basketable")
    variant = None
    if listing.has_variants:
        if variant_id is None:
            raise OperationError(409, "variant-required")
        variant = db.query(ListingVariant).filter(ListingVariant.id == variant_id,
                                                  ListingVariant.listing_id == listing.id,
                                                  ListingVariant.is_active.is_(True)).one_or_none()
        if variant is None:
            raise OperationError(404, "variant-not-found")
    elif variant_id is not None:
        raise OperationError(404, "variant-not-found")
    return listing, variant


def _set_line(db: Session, basket: Basket, listing: Listing, variant: Optional[ListingVariant], quantity: int,
              set_by: str, assisted: bool) -> None:
    key = item_key(str(listing.id), str(variant.id) if variant is not None else None)
    line = db.query(BasketLine).filter(BasketLine.basket_id == basket.id, BasketLine.item_key == key).one_or_none()
    now = utcnow()
    if quantity <= 0:
        if line is not None:
            db.delete(line)
    elif line is None:
        if db.query(BasketLine.id).filter(BasketLine.basket_id == basket.id).count() >= BASKET_LINE_LIMIT:
            db.rollback()
            raise OperationError(409, "basket-full")
        db.add(BasketLine(basket_id=str(basket.id), listing_id=str(listing.id),
                          variant_id=str(variant.id) if variant is not None else None, item_key=key,
                          quantity=int(quantity), set_by=set_by, assisted=assisted, created_at=now, updated_at=now))
    else:
        line.quantity, line.set_by, line.assisted, line.updated_at = int(quantity), set_by, assisted, now
    basket.updated_at = now


def set_item(db: Session, user_uuid: str, user_name: str, shop_id: str, *, listing_id: str,
             variant_id: Optional[str], quantity: int) -> dict:
    """PUT /shops/{shop_id}/basket/items — the customer sets the quantity of one item (0 removes the line). The
    basket is created by the first line."""
    shop = operations.shop_or_404(db, shop_id)
    refuse_own_shop(db, user_uuid, shop)
    basket = active_basket(db, user_uuid, shop_id, for_update=True)
    if quantity <= 0:
        if basket is not None:
            key = item_key(listing_id, variant_id)
            line = db.query(BasketLine).filter(BasketLine.basket_id == basket.id,
                                               BasketLine.item_key == key).one_or_none()
            if line is not None:
                db.delete(line)
                basket.updated_at = utcnow()
            db.commit()
        return basket_out(db, shop_id, active_basket(db, user_uuid, shop_id))
    listing, variant = _item_for_basket(db, shop_id, listing_id, variant_id)
    if basket is None:
        basket = Basket(shop_id=str(shop.id), business_id=str(shop.business_id), customer_uuid=user_uuid,
                        customer_name=(user_name or "").strip()[:255] or None, status=BASKET_ACTIVE)
        db.add(basket)
        try:
            db.flush()
        except IntegrityError:                           # a concurrent first line created the basket: use it
            db.rollback()
            basket = active_basket(db, user_uuid, shop_id, for_update=True)
            if basket is None:
                raise
            listing, variant = _item_for_basket(db, shop_id, listing_id, variant_id)
    _set_line(db, basket, listing, variant, quantity, user_uuid, False)
    try:
        db.commit()
    except IntegrityError:                               # the same line added twice at once: the quantity is set
        db.rollback()
        return set_item(db, user_uuid, user_name, shop_id, listing_id=listing_id, variant_id=variant_id,
                        quantity=quantity)
    return basket_out(db, shop_id, active_basket(db, user_uuid, shop_id))


def abandon(db: Session, user_uuid: str, shop_id: str) -> None:
    basket = active_basket(db, user_uuid, shop_id, for_update=True)
    if basket is not None:
        basket.status, basket.updated_at = BASKET_ABANDONED, utcnow()
        db.commit()


# ----------------------------- assistance by a member (sales.basket.manage) -----------------------------

def shop_baskets(db: Session, authority) -> list[dict]:
    rows = db.query(Basket).filter(Basket.shop_id == authority.shop_id, Basket.status == BASKET_ACTIVE).order_by(
        Basket.updated_at.desc(), Basket.id).limit(100).all()
    return [basket_out(db, authority.shop_id, b, member_view=True) for b in rows]


def _shop_basket(db: Session, authority, basket_id: str, *, for_update: bool = False) -> Basket:
    q = db.query(Basket).filter(Basket.id == basket_id, Basket.shop_id == authority.shop_id)
    if for_update:
        q = q.populate_existing().with_for_update()
    basket = q.one_or_none()
    if basket is None:
        raise OperationError(404, "basket-not-found")
    return basket


def shop_basket(db: Session, authority, basket_id: str) -> dict:
    return basket_out(db, authority.shop_id, _shop_basket(db, authority, basket_id), member_view=True)


def assist_set_item(db: Session, authority, basket_id: str, *, listing_id: str, variant_id: Optional[str],
                    quantity: int) -> dict:
    """PUT /shops/{shop_id}/baskets/{basket_id}/items — a member sets a line of a customer's basket; the line
    records the member and is marked assisted."""
    basket = _shop_basket(db, authority, basket_id, for_update=True)
    if basket.status != BASKET_ACTIVE:
        db.rollback()
        raise OperationError(409, "basket-not-active")
    if quantity <= 0:
        key = item_key(listing_id, variant_id)
        line = db.query(BasketLine).filter(BasketLine.basket_id == basket.id, BasketLine.item_key == key).one_or_none()
        if line is not None:
            db.delete(line)
            basket.updated_at = utcnow()
    else:
        try:
            listing, variant = _item_for_basket(db, authority.shop_id, listing_id, variant_id)
        except OperationError:
            db.rollback()
            raise
        _set_line(db, basket, listing, variant, quantity, authority.user_uuid, True)
    db.commit()
    return shop_basket(db, authority, basket_id)
