"""Business and shop-location identity (M7 / WP-C7) — the write path and its owner-scoped reads.

A BUSINESS (``business_id``) is an independent commercial entity owned by one Weespas account; a SHOP
LOCATION (``shop_id``) is one of its outlets; a BUILDING (``wsp_id``) is the twin's. See
models/business.py for what each is and is not.

The invariants this module keeps (the router relies on them):

  * **Identity from the token, never the client.** The owner of a new business is the verified
    ``user_uuid`` (the token ``sub``); there is no owner input anywhere.
  * **Owner-only control (M7).** A business — and a shop's location — is reachable only by the
    business owner. Anybody else gets ``None`` (router → the uniform 404), so the API never confirms
    that another owner's business exists. Manager / Staff roles are M8 (WP-C8), not here.
  * **Duplicates by the entity's own identity.** A business: (owner, normalised registration
    reference) when a reference is given. A shop location: (business, building, floor, unit) once the
    shop is linked to a building and states a floor or a unit. Never ``wsp_id`` alone: any number of
    shops, of any number of businesses, may share a building.
  * **No building ownership.** Nothing here records, infers or implies who owns a building.
  * **The building association is the twin's to establish.** This module never writes ``wsp_id`` from
    client input. When the owner moves or removes the shop's point, the association that was derived
    from the OLD point is no longer established: it is cleared to "unchecked" (visible in the
    response) and the next reference round with the twin re-establishes it (services/building_identity.py).
  * **Attribution.** Every write here appends a ``business_identity_events`` row naming the actor.
"""
from __future__ import annotations

import json
import re

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from PE.commerce.core.database import utcnow
from PE.commerce.models.business import (
    REVIEW_OPEN, REVIEW_SUPERSEDED, Business, BusinessIdentityEvent, ShopBuildingReview,
)
from PE.commerce.models.listing import Listing
from PE.commerce.models.seller import LOCATION_MAPPED, LOCATION_UNMAPPED, Seller, Shop
from PE.commerce.services import proximity

LINKED = "linked"                    # services/building_identity.py LINKED (not imported: it imports this module)
LOCATION_DETAIL_FIELDS = ("floor", "unit", "shop_number", "entrance", "wayfinding")


class IdentityError(Exception):
    """A business / shop-location write was refused. ``status_code`` maps to the HTTP response;
    ``detail`` is a fixed word that is safe to return (it never carries another owner's data)."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


# ----------------------------- pure helpers -----------------------------

def clean_text(value: str | None) -> str | None:
    """Trimmed, inner whitespace collapsed to single spaces; None for blank."""
    if value is None:
        return None
    return " ".join(value.split()) or None


def registration_key(reference: str | None) -> str | None:
    """The normalised form the duplicate rule compares: letters and digits only, upper-cased — so
    "PVT-2024/001", "pvt 2024 001" and "Pvt2024001" are one reference. None when there is none."""
    if reference is None:
        return None
    return re.sub(r"[^0-9A-Za-z]", "", reference).upper() or None


def location_key(floor: str | None, unit: str | None) -> tuple[str, str] | None:
    """(floor, unit) as the shop-location key compares them (case-insensitive, missing as '') — or
    None when the shop states neither: then it has no location key and no duplicate rule applies."""
    if floor is None and unit is None:
        return None
    return (floor or "").lower(), (unit or "").lower()


def record_event(db: Session, *, business_id: str, actor: str, actor_kind: str, event: str,
                 shop_id: str | None = None, detail: dict | None = None) -> None:
    """Append one attribution row (flushed and committed with the caller's transaction)."""
    db.add(BusinessIdentityEvent(
        business_id=business_id, shop_id=shop_id, actor=actor, actor_kind=actor_kind, event=event,
        detail=json.dumps(detail, sort_keys=True) if detail else None,
    ))


# ----------------------------- businesses -----------------------------

def create_business(db: Session, user_uuid: str, *, trading_name: str, legal_name: str | None = None,
                    registration_reference: str | None = None) -> Business:
    """Register a business owned by the caller. It needs no shop (a business may exist before any
    shop location). A second business of the SAME owner with the same normalised registration
    reference is refused (409 ``business-duplicate``); without a reference there is no business
    identity to compare and none is invented."""
    trading = clean_text(trading_name)
    if trading is None:
        raise IdentityError(422, "trading-name-required")
    reference = clean_text(registration_reference)
    key = registration_key(reference)
    if reference is not None and key is None:
        raise IdentityError(422, "registration-reference-invalid")     # only punctuation: not a reference
    if key is not None and db.query(Business.id).filter(
            Business.owner_user_uuid == user_uuid, Business.registration_reference_key == key).first() is not None:
        raise IdentityError(409, "business-duplicate")
    business = Business(owner_user_uuid=user_uuid, trading_name=trading, legal_name=clean_text(legal_name),
                        registration_reference=reference, registration_reference_key=key)
    db.add(business)
    try:
        db.flush()
        record_event(db, business_id=business.id, actor=user_uuid, actor_kind="owner", event="business_created",
                     detail={"origin": "registered", "has_registration_reference": key is not None})
        db.commit()
    except IntegrityError:                       # a concurrent registration won: the same 409
        db.rollback()
        raise IdentityError(409, "business-duplicate")
    db.refresh(business)
    return business


def owned_business(db: Session, business_id: str, user_uuid: str) -> Business | None:
    """The business, only if ``user_uuid`` owns it; else None (router → 404, no existence leak)."""
    return (db.query(Business)
            .filter(Business.id == business_id, Business.owner_user_uuid == user_uuid)
            .one_or_none())


def owned_businesses(db: Session, user_uuid: str) -> list[Business]:
    return (db.query(Business).filter(Business.owner_user_uuid == user_uuid)
            .order_by(Business.created_at, Business.id).all())


def shop_counts(db: Session, business_ids: list[str]) -> dict[str, int]:
    if not business_ids:
        return {}
    rows = (db.query(Shop.business_id, func.count(Shop.id)).filter(Shop.business_id.in_(business_ids))
            .group_by(Shop.business_id).all())
    return {b: n for b, n in rows}


def business_shops(db: Session, business: Business) -> list[Shop]:
    """Every shop location of the business — mapped or not, linked or not — in a stable order."""
    return db.query(Shop).filter(Shop.business_id == business.id).order_by(Shop.created_at, Shop.id).all()


def business_for_new_shop(db: Session, seller: Seller, user_uuid: str, business_id: str | None) -> Business | None:
    """The business a new shop of ``seller`` joins: the named one when the caller owns it (None —
    router → 404 — when not), else the seller's initial business (models/seller.py)."""
    if business_id is None:
        from PE.commerce.models.seller import initial_business
        return initial_business(db, seller)
    return owned_business(db, business_id, user_uuid)


# ----------------------------- shop location -----------------------------

def duplicate_location(db: Session, shop: Shop, *, wsp_id: str | None, floor: str | None, unit: str | None) -> bool:
    """Would ``shop``, LINKED to ``wsp_id`` with this floor / unit, repeat the location key of another
    shop of the SAME business? Scoped by business: another business's shop in the same building —
    even the same unit — is never a duplicate."""
    key = location_key(floor, unit)
    if wsp_id is None or key is None:
        return False
    return db.query(Shop.id).filter(
        Shop.business_id == shop.business_id, Shop.id != shop.id,
        Shop.wsp_id == wsp_id, Shop.building_identity_status == LINKED,
        func.coalesce(func.lower(Shop.floor), "") == key[0],
        func.coalesce(func.lower(Shop.unit), "") == key[1],
    ).first() is not None


def supersede_open_reviews(db: Session, shop_id: str, *, by: str) -> int:
    """Close the shop's open building reviews as superseded (the question they asked no longer stands)."""
    rows = db.query(ShopBuildingReview).filter(
        ShopBuildingReview.shop_id == shop_id, ShopBuildingReview.state == REVIEW_OPEN).all()
    for review in rows:
        review.state, review.resolved_at, review.resolved_by = REVIEW_SUPERSEDED, utcnow(), by
    return len(rows)


def apply_location_details(shop: Shop, values: dict) -> list[str]:
    """Set the given location-detail fields (cleaned; blank ⇒ NULL) on ``shop``; the names that changed."""
    changed = []
    for name in LOCATION_DETAIL_FIELDS:
        if name not in values:
            continue
        value = clean_text(values[name])
        if getattr(shop, name) != value:
            setattr(shop, name, value)
            changed.append(name)
    return changed


def owned_shop(db: Session, shop_id: str, user_uuid: str, *, for_update: bool = False) -> Shop | None:
    """The shop, only if the caller owns its BUSINESS (and, as everywhere else, its seller account);
    else None (router → the uniform 404). ``for_update``: the shop's row is locked until the
    transaction ends and read as it is NOW (PostgreSQL ``FOR UPDATE OF shops``; a no-op on SQLite) —
    for a write that decides on the shop's current building association."""
    query = (db.query(Shop)
             .join(Business, Shop.business_id == Business.id)
             .join(Seller, Shop.seller_id == Seller.id)
             .filter(Shop.id == shop_id, Business.owner_user_uuid == user_uuid, Seller.user_uuid == user_uuid))
    if for_update:
        query = query.populate_existing().with_for_update(of=Shop)
    return query.one_or_none()


def update_shop_location(db: Session, user_uuid: str, shop_id: str, values: dict) -> Shop | None:
    """PATCH /shops/{id}/location — the owner's edit of where the shop is. ``values`` holds only the
    fields the request set: any of floor / unit / shop_number / entrance / wayfinding, ``lat`` + ``lng``
    together (place or move the point), or ``unmapped: true`` (remove the point). Returns None when the
    shop is not the caller's (router → 404).

      * a detail edit that would repeat the location key of another shop of the same business in the
        same building → 409 ``shop-location-duplicate`` (nothing written);
      * a NEW point (placed, moved or removed) ends the building association derived from the old one:
        ``wsp_id`` and the status are cleared to "unchecked" and open reviews are superseded; the
        shop's listings follow the new point. The twin decides the new building in the next round;
      * removing the point of a shop that has listings → 409 ``shop-has-listings`` (a listing carries
        the shop's position and the proximity feed needs one).

    A change of the point is a new location STATE: the database adds one to ``shops.location_revision``
    (models/seller.py), and a twin result exported for the old state is refused from then on
    (services/building_identity.py). The shop's row is locked for the whole edit (PostgreSQL): a twin
    result being applied at the same moment has either committed — and the association it stored, which
    was for the old point, is what gets cleared here — or waits and then finds the new state. Without
    the lock this edit could decide "nothing to clear" on a copy read before that commit and leave the
    shop at its new point with the building of the old one.
    """
    shop = owned_shop(db, shop_id, user_uuid, for_update=True)
    if shop is None:
        db.rollback()
        return None
    floor = clean_text(values["floor"]) if "floor" in values else shop.floor
    unit = clean_text(values["unit"]) if "unit" in values else shop.unit

    moves = False
    if values.get("unmapped"):
        moves = shop.location_status != LOCATION_UNMAPPED
    elif "lat" in values:
        moves = (shop.lat, shop.lng) != (values["lat"], values["lng"])

    if not moves and shop.building_identity_status == LINKED and duplicate_location(
            db, shop, wsp_id=shop.wsp_id, floor=floor, unit=unit):
        db.rollback()                            # nothing written; releases the row lock now
        raise IdentityError(409, "shop-location-duplicate")

    changed = apply_location_details(shop, values)
    if moves:
        if values.get("unmapped"):
            if db.query(Listing.id).filter(Listing.shop_id == shop.id).first() is not None:
                db.rollback()
                raise IdentityError(409, "shop-has-listings")
            shop.lat = shop.lng = shop.geog = None
            shop.location_status = LOCATION_UNMAPPED
        else:
            proximity.set_location(shop, values["lat"], values["lng"])
            shop.location_status = LOCATION_MAPPED
            for listing in db.query(Listing).filter(Listing.shop_id == shop.id).all():
                proximity.set_location(listing, values["lat"], values["lng"])
        changed.append("point")
        if shop.wsp_id is not None or shop.building_identity_status is not None:
            shop.wsp_id = None
            shop.building_identity_status = None
            shop.building_identity_checked_at = utcnow()
            changed.append("building_association_cleared")
        supersede_open_reviews(db, shop.id, by=user_uuid)
    if changed:
        record_event(db, business_id=shop.business_id, shop_id=shop.id, actor=user_uuid, actor_kind="owner",
                     event="shop_location_updated", detail={"fields": changed})
    try:
        db.commit()
    except IntegrityError:                       # the unique index (a concurrent edit of the sibling shop)
        db.rollback()
        raise IdentityError(409, "shop-location-duplicate")
    db.refresh(shop)
    return shop
