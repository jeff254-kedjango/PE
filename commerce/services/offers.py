"""Offers (M9 / WP-C9, F-20): the general discount rule of a shop — beside promo windows, flash sales and Boosts,
which are unchanged. An offer is percent or amount off, for the whole shop, one item or one variant, in a validity
window. HOW it prices a line — at most one reduction, never stacked — is services/pricing.py; this module is the
shop's management of its offers (``catalogue.discount.manage``). The value and the scope of an offer are immutable:
to change them, end it and create another (an order line keeps the snapshot of what applied to it either way).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy.orm import Session

from PE.commerce.core.database import utcnow
from PE.commerce.models.operations import OFFER_AMOUNT, OFFER_KINDS, OFFER_LIMIT, OFFER_PERCENT, ListingVariant, Offer
from PE.commerce.services import inventory, pricing
from PE.commerce.services.operations import OperationError

WINDOW_MAX = timedelta(days=366)


def _utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def offer_out(offer: Offer, now: Optional[datetime] = None) -> dict:
    now = now or utcnow()
    return {"id": str(offer.id), "shop_id": str(offer.shop_id), "name": offer.name, "kind": offer.kind,
            "percent_off": offer.percent_off, "amount_off_cents": offer.amount_off_cents,
            "scope": "variant" if offer.variant_id else ("listing" if offer.listing_id else "shop"),
            "listing_id": offer.listing_id, "variant_id": offer.variant_id, "starts_at": _utc(offer.starts_at),
            "ends_at": _utc(offer.ends_at), "state": pricing.offer_state(offer, now), "created_by": offer.created_by,
            "created_at": offer.created_at, "ended_by": offer.ended_by, "ended_at": offer.ended_at}


def offers(db: Session, authority, state: Optional[str] = None) -> list[dict]:
    now = utcnow()
    rows = db.query(Offer).filter(Offer.shop_id == authority.shop_id).order_by(
        Offer.created_at.desc(), Offer.id).limit(200).all()
    out = [offer_out(r, now) for r in rows]
    return [o for o in out if state is None or o["state"] == state]


def _window(starts_at: datetime, ends_at: datetime) -> None:
    if ends_at <= starts_at or ends_at - starts_at > WINDOW_MAX:
        raise OperationError(422, "offer-window-invalid")


def create(db: Session, authority, values: dict) -> dict:
    kind = values.get("kind")
    if kind not in OFFER_KINDS:
        raise OperationError(422, "offer-value-invalid")
    percent, amount = values.get("percent_off"), values.get("amount_off_cents")
    if (kind == OFFER_PERCENT and (percent is None or amount is not None)) or (
            kind == OFFER_AMOUNT and (amount is None or percent is not None)):
        raise OperationError(422, "offer-value-invalid")
    now = utcnow()
    starts_at, ends_at = _utc(values.get("starts_at")) or now, _utc(values["ends_at"])
    _window(starts_at, ends_at)
    if ends_at <= now:
        raise OperationError(422, "offer-window-invalid")
    listing_id, variant_id = values.get("listing_id"), values.get("variant_id")
    if variant_id is not None and listing_id is None:
        raise OperationError(422, "offer-scope-invalid")
    if listing_id is not None:
        listing = inventory.shop_listing(db, authority.shop_id, listing_id)
        if variant_id is not None and db.query(ListingVariant.id).filter(
                ListingVariant.id == variant_id, ListingVariant.listing_id == listing.id).first() is None:
            raise OperationError(404, "variant-not-found")
    open_offers = db.query(Offer.id).filter(Offer.shop_id == authority.shop_id, Offer.ended_at.is_(None),
                                            Offer.ends_at > now).count()
    if open_offers >= OFFER_LIMIT:
        raise OperationError(409, "offer-limit")
    offer = Offer(business_id=authority.business_id, shop_id=authority.shop_id, listing_id=listing_id,
                  variant_id=variant_id, name=" ".join(values["name"].split()), kind=kind, percent_off=percent,
                  amount_off_cents=amount, starts_at=starts_at, ends_at=ends_at, created_by=authority.user_uuid,
                  created_at=now)
    db.add(offer)
    db.commit()
    db.refresh(offer)
    return offer_out(offer)


def _offer(db: Session, authority, offer_id: str) -> Offer:
    offer = db.query(Offer).filter(Offer.id == offer_id, Offer.shop_id == authority.shop_id).populate_existing(
    ).with_for_update().one_or_none()
    if offer is None:
        db.rollback()
        raise OperationError(404, "offer-not-found")
    if offer.ended_at is not None:
        db.rollback()
        raise OperationError(409, "offer-ended")
    return offer


def update(db: Session, authority, offer_id: str, values: dict) -> dict:
    offer = _offer(db, authority, offer_id)
    if "name" in values and values["name"]:
        offer.name = " ".join(values["name"].split())
    starts_at = _utc(values.get("starts_at")) or _utc(offer.starts_at)
    ends_at = _utc(values.get("ends_at")) or _utc(offer.ends_at)
    try:
        _window(starts_at, ends_at)
        if values.get("ends_at") is not None and ends_at <= utcnow():
            raise OperationError(422, "offer-window-invalid")      # to stop an offer now: POST …/end (who, when)
    except OperationError:
        db.rollback()
        raise
    offer.starts_at, offer.ends_at = starts_at, ends_at
    db.commit()
    db.refresh(offer)
    return offer_out(offer)


def end(db: Session, authority, offer_id: str) -> dict:
    offer = _offer(db, authority, offer_id)
    offer.ended_by, offer.ended_at = authority.user_uuid, utcnow()
    db.commit()
    db.refresh(offer)
    return offer_out(offer)
