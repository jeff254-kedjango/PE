"""Price computation of a basket / shop-order line (M9 / WP-C9, F-20) — server-side, deterministic, integer cents.

    list price   the variant's price, else the item's
    candidates   every APPLICABLE offer of the shop (percent: list − floor(list × pct / 100); amount: list − amount,
                 not applicable when that would be below 1), and — for an item WITHOUT variants on an open flash sale
                 — its flash price (the existing temporary override, services/flash_sales.py)
    the winner   the LOWEST candidate; ties → the more specific scope (variant, item, shop), then the offer created
                 first, then the smaller id. AT MOST ONE reduction per line: offers never stack, and never stack on a
                 flash price.

No tax, no delivery charge, no coupon, no payment rule. Promo windows and Boosts change reach, not price. A legacy
single-listing order does not come through here (services/settlement.py: list / flash price, or a bargain).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable, Optional

from sqlalchemy.orm import Session

from PE.commerce.models.operations import OFFER_PERCENT, Offer
from PE.commerce.services import flash_sales

KIND_OFFER, KIND_FLASH = "offer", "flash_sale"


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


@dataclass(frozen=True)
class Price:
    list_price_cents: int
    unit_price_cents: int
    kind: Optional[str] = None            # 'offer' | 'flash_sale' | None
    offer_id: Optional[str] = None
    name: Optional[str] = None
    percent_off: Optional[int] = None
    amount_off_cents: Optional[int] = None
    ends_at: Optional[datetime] = None

    @property
    def discount_cents(self) -> int:
        return self.list_price_cents - self.unit_price_cents

    def public_offer(self) -> Optional[dict]:
        """The published terms of the reduction (no authorship, no internal id)."""
        if self.kind is None:
            return None
        return {"kind": self.kind, "name": self.name, "percent_off": self.percent_off,
                "amount_off_cents": self.amount_off_cents, "ends_at": self.ends_at}


def is_live(offer: Offer, now: datetime) -> bool:
    return offer.ended_at is None and _utc(offer.starts_at) <= now < _utc(offer.ends_at)


def offer_state(offer: Offer, now: datetime) -> str:
    if offer.ended_at is not None:
        return "ended"
    if now < _utc(offer.starts_at):
        return "scheduled"
    return "active" if now < _utc(offer.ends_at) else "expired"


def live_offers(db: Session, shop_id: str, now: Optional[datetime] = None) -> list[Offer]:
    """The offers of ONE shop that apply at ``now`` (a bounded set: ≤ 50 not-yet-over offers per shop)."""
    now = _utc(now or datetime.now(timezone.utc))
    rows = db.query(Offer).filter(Offer.shop_id == shop_id, Offer.ended_at.is_(None), Offer.ends_at > now).all()
    return [o for o in rows if is_live(o, now)]


def _specificity(offer: Offer) -> int:
    return 0 if offer.variant_id is not None else (1 if offer.listing_id is not None else 2)


def _applies(offer: Offer, listing_id: str, variant_id: Optional[str]) -> bool:
    if offer.variant_id is not None:
        return offer.variant_id == variant_id and offer.listing_id == listing_id
    if offer.listing_id is not None:
        return offer.listing_id == listing_id
    return True


def discounted(offer: Offer, list_price_cents: int) -> Optional[int]:
    """The price under ``offer``, or None when it is not applicable to this price."""
    if offer.kind == OFFER_PERCENT:
        price = list_price_cents - (list_price_cents * int(offer.percent_off)) // 100
    else:
        price = list_price_cents - int(offer.amount_off_cents)
    return price if 1 <= price < list_price_cents else None


def price_for(listing, variant, offers: Iterable[Offer], now: Optional[datetime] = None) -> Price:
    """The price of one unit of ``variant`` (or of ``listing`` when it has none) at ``now``. ``offers``: the live
    offers of the listing's shop (``live_offers``) — an offer of another shop is ignored."""
    now = _utc(now or datetime.now(timezone.utc))
    list_price = int(variant.price_cents if variant is not None else listing.price_cents)
    variant_id = str(variant.id) if variant is not None else None
    best: Optional[tuple] = None
    for offer in offers:
        if offer.shop_id != listing.shop_id or not is_live(offer, now) or not _applies(offer, str(listing.id),
                                                                                       variant_id):
            continue
        price = discounted(offer, list_price)
        if price is None:
            continue
        key = (price, _specificity(offer), _utc(offer.created_at), str(offer.id))
        if best is None or key < best[0]:
            best = (key, offer)
    chosen = Price(list_price, list_price)
    if best is not None:
        offer = best[1]
        chosen = Price(list_price, best[0][0], KIND_OFFER, str(offer.id), offer.name, offer.percent_off,
                       offer.amount_off_cents, _utc(offer.ends_at))
    if variant is None:
        flash = flash_sales.active_flash_price(listing, now)
        # the flash price competes with the offers; on a tie the flash sale (the older mechanism) is what applies
        if flash is not None and 1 <= flash < list_price and flash <= chosen.unit_price_cents:
            chosen = Price(list_price, int(flash), KIND_FLASH, None, "Flash sale", None, None,
                           _utc(listing.flash_expires_at))
    return chosen
