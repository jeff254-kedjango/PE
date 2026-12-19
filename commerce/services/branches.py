"""Branch profile, settings and opening hours (M9 / WP-C9, F-18 / F-24).

Every record here is keyed by ONE ``shop_id`` — a branch's profile, settings, weekly hours, exceptions and
fulfilment configuration are its own rows, so a change to one branch cannot alter another (and no function takes a
second shop). ``business_id`` rides along for the row policies; ``wsp_id`` (the building), the point and the handle
are never written here — a profile edit does not touch the building association (the Owner's
``PATCH /shops/{id}/location`` and the twin own that).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from PE.commerce.core import opening_hours as oh
from PE.commerce.core.config import settings
from PE.commerce.core.database import utcnow
from PE.commerce.models.operations import ShopHoursException, ShopOpeningHours, ShopSettings
from PE.commerce.models.seller import Shop
from PE.commerce.schemas.catalog import decode_hero_media, encode_hero_media
from PE.commerce.services import businesses, operations
from PE.commerce.services.building_identity import LINKED
from PE.commerce.services.operations import OperationError

PROFILE_FIELDS = ("name", "description", "contact", "avatar_url", "banner_url", "category", "hero_media")
EXCEPTIONS_PUBLIC_MAX = 60


def default_timezone() -> str:
    name = (settings.shop_default_timezone or "").strip()
    return name if oh.valid_timezone(name) else "Africa/Nairobi"


def settings_of(db: Session, shop_id: str) -> dict:
    """The branch's settings — the defaults when it never set them (no row is written by a read)."""
    row = db.query(ShopSettings).filter(ShopSettings.shop_id == shop_id).one_or_none()
    if row is None:
        return {"timezone": default_timezone(), "collection_offered": True, "delivery_offered": False,
                "preparation_minutes": None, "updated_at": None}
    return {"timezone": row.timezone, "collection_offered": bool(row.collection_offered),
            "delivery_offered": bool(row.delivery_offered), "preparation_minutes": row.preparation_minutes,
            "updated_at": row.updated_at}


def fulfilment_of(db: Session, shop_id: str) -> dict:
    s = settings_of(db, shop_id)
    return {k: s[k] for k in ("collection_offered", "delivery_offered", "preparation_minutes")}


def _weekly(db: Session, shop_id: str) -> list[ShopOpeningHours]:
    return db.query(ShopOpeningHours).filter(ShopOpeningHours.shop_id == shop_id).order_by(
        ShopOpeningHours.weekday, ShopOpeningHours.opens_minute).all()


def _exceptions(db: Session, shop_id: str, since: Optional[date] = None, limit: Optional[int] = None):
    q = db.query(ShopHoursException).filter(ShopHoursException.shop_id == shop_id)
    if since is not None:
        q = q.filter(ShopHoursException.on_date >= since)
    q = q.order_by(ShopHoursException.on_date)
    return (q.limit(limit) if limit else q).all()


def _weekly_out(rows) -> list[dict]:
    return [{"weekday": r.weekday, "opens": oh.format_hhmm(r.opens_minute), "closes": oh.format_hhmm(r.closes_minute),
             "overnight": oh.is_overnight(r.opens_minute, r.closes_minute)} for r in rows]


def _exceptions_out(rows) -> list[dict]:
    return [{"date": r.on_date, "closed": bool(r.is_closed),
             "opens": oh.format_hhmm(r.opens_minute) if r.opens_minute is not None else None,
             "closes": oh.format_hhmm(r.closes_minute) if r.closes_minute is not None else None,
             "note": r.note} for r in rows]


def status_of(db: Session, shop_id: str, at: Optional[datetime] = None, *, timezone_name: Optional[str] = None,
              weekly=None) -> dict:
    """Open now / next change at ``at`` (default: now), in the shop's timezone (core/opening_hours.py)."""
    at = at or utcnow()
    tz = timezone_name or settings_of(db, shop_id)["timezone"]
    if not oh.valid_timezone(tz):
        tz = default_timezone()
    weekly = _weekly(db, shop_id) if weekly is None else weekly
    local_today = at.astimezone(ZoneInfo(tz)).date() if at.tzinfo else at.replace(tzinfo=timezone.utc).astimezone(
        ZoneInfo(tz)).date()
    window = db.query(ShopHoursException).filter(
        ShopHoursException.shop_id == shop_id, ShopHoursException.on_date >= local_today - timedelta(days=1),
        ShopHoursException.on_date <= local_today + timedelta(days=oh.HORIZON_DAYS + 1)).all()
    # "unknown" is for a shop with NO hours at all — an exception outside the window still means it is configured
    configured = bool(weekly) or bool(window) or db.query(ShopHoursException.id).filter(
        ShopHoursException.shop_id == shop_id).first() is not None
    status = oh.evaluate([(r.weekday, r.opens_minute, r.closes_minute) for r in weekly],
                         [oh.DayException(r.on_date, bool(r.is_closed), r.opens_minute, r.closes_minute)
                          for r in window], tz, at)
    if status.state == oh.STATE_UNKNOWN and configured:
        status = oh.Status(oh.STATE_CLOSED, False, None, None, status.evaluated_at, tz)
    return {"state": status.state, "open_now": status.open_now, "next_change_at": status.next_change_at,
            "next_change_local": status.next_change_local, "evaluated_at": status.evaluated_at,
            "timezone": status.timezone}


def public_hours(db: Session, shop_id: str, at: Optional[datetime] = None) -> dict:
    """GET /shops/{shop_id}/hours — published: the schedule, upcoming exceptions, the status, what is offered."""
    operations.shop_or_404(db, shop_id)
    s = settings_of(db, shop_id)
    weekly = _weekly(db, shop_id)
    moment = at or utcnow()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    today = moment.astimezone(ZoneInfo(s["timezone"])).date()
    return {"shop_id": shop_id, "timezone": s["timezone"], "weekly": _weekly_out(weekly),
            "exceptions": _exceptions_out(_exceptions(db, shop_id, since=today, limit=EXCEPTIONS_PUBLIC_MAX)),
            "status": status_of(db, shop_id, moment, timezone_name=s["timezone"], weekly=weekly),
            "fulfilment": {k: s[k] for k in ("collection_offered", "delivery_offered", "preparation_minutes")}}


def branch(db: Session, authority) -> dict:
    """GET /shops/{shop_id}/branch — the branch as its members see it."""
    shop = operations.shop_or_404(db, authority.shop_id)
    s = settings_of(db, shop.id)
    weekly = _weekly(db, shop.id)
    return {
        "shop_id": str(shop.id), "business_id": str(shop.business_id), "role": authority.role,
        "profile": {"name": shop.name, "description": shop.description, "contact": shop.contact,
                    "avatar_url": shop.avatar_url, "banner_url": shop.banner_url,
                    "hero_media": decode_hero_media(shop.hero_media), "category": shop.category,
                    "handle": shop.handle},
        "location": {"floor": shop.floor, "unit": shop.unit, "shop_number": shop.shop_number,
                     "entrance": shop.entrance, "wayfinding": shop.wayfinding,
                     "location_status": shop.location_status, "wsp_id": shop.wsp_id,
                     "building_identity_status": shop.building_identity_status},
        "settings": s,
        "hours": {"weekly": _weekly_out(weekly), "exceptions": _exceptions_out(_exceptions(db, shop.id))},
        "status": status_of(db, shop.id, timezone_name=s["timezone"], weekly=weekly),
    }


# ----------------------------- writes (the engine authorised the permission; the row commits with its attribution) --

def _locked_shop(db: Session, shop_id: str) -> Shop:
    shop = db.query(Shop).filter(Shop.id == shop_id).populate_existing().with_for_update(of=Shop).one_or_none()
    if shop is None:
        raise OperationError(404, "not-found")
    return shop


def update_profile(db: Session, authority, values: dict) -> dict:
    """The published profile of THIS shop: name, description, contact, logo, banner, storefront hero slides, shop
    category. Nothing else — not the handle, not the point, not the building association."""
    shop = _locked_shop(db, authority.shop_id)
    for field in PROFILE_FIELDS:
        if field not in values:
            continue
        value = values[field]
        if field == "name":
            value = " ".join((value or "").split())
            if not value:
                db.rollback()
                raise OperationError(422, "name-required")
        elif field == "hero_media":
            value = encode_hero_media(value)              # the validated, ordered slides (schemas: ≤ 6, media policy)
        elif field != "category":
            value = (value or "").strip() or None
        setattr(shop, field, value)
    db.commit()
    return branch(db, authority)


def update_location_details(db: Session, authority, values: dict) -> dict:
    """Floor, unit, shop number, entrance, wayfinding of THIS shop. The point and the building are not accepted:
    the association with the building is left exactly as it is."""
    shop = _locked_shop(db, authority.shop_id)
    floor = businesses.clean_text(values["floor"]) if "floor" in values else shop.floor
    unit = businesses.clean_text(values["unit"]) if "unit" in values else shop.unit
    if shop.building_identity_status == LINKED and businesses.duplicate_location(
            db, shop, wsp_id=shop.wsp_id, floor=floor, unit=unit):
        db.rollback()
        raise OperationError(409, "shop-location-duplicate")
    businesses.apply_location_details(shop, values)
    try:
        db.commit()
    except IntegrityError:                                # uq_shops_business_location (a concurrent edit)
        db.rollback()
        raise OperationError(409, "shop-location-duplicate")
    return branch(db, authority)


def update_settings(db: Session, authority, values: dict) -> dict:
    shop = _locked_shop(db, authority.shop_id)            # serialises the first write of the settings row
    row = db.query(ShopSettings).filter(ShopSettings.shop_id == shop.id).one_or_none()
    current = settings_of(db, shop.id)
    new = {**current, **{k: v for k, v in values.items() if k in current}}
    if "timezone" in values and not oh.valid_timezone(new["timezone"]):
        db.rollback()
        raise OperationError(422, "timezone-invalid")
    if not (new["collection_offered"] or new["delivery_offered"]):
        db.rollback()
        raise OperationError(409, "fulfilment-method-required")
    if row is None:
        row = ShopSettings(shop_id=str(shop.id), business_id=str(shop.business_id), updated_by=authority.user_uuid)
        db.add(row)
    row.timezone, row.collection_offered = new["timezone"], bool(new["collection_offered"])
    row.delivery_offered, row.preparation_minutes = bool(new["delivery_offered"]), new["preparation_minutes"]
    row.updated_by, row.updated_at = authority.user_uuid, utcnow()
    db.commit()
    return branch(db, authority)


def replace_weekly(db: Session, authority, intervals: list[tuple[int, str, str]]) -> dict:
    """PUT /shops/{shop_id}/hours — the whole weekly schedule of THIS shop, replaced in one transaction."""
    try:
        parsed = oh.validate_weekly([(w, oh.parse_hhmm(o), oh.parse_hhmm(c)) for w, o, c in intervals])
    except oh.HoursError as exc:
        raise OperationError(422, exc.code)
    shop = _locked_shop(db, authority.shop_id)
    db.query(ShopOpeningHours).filter(ShopOpeningHours.shop_id == shop.id).delete(synchronize_session=False)
    db.flush()
    for weekday, opens, closes in parsed:
        db.add(ShopOpeningHours(shop_id=str(shop.id), business_id=str(shop.business_id), weekday=weekday,
                                opens_minute=opens, closes_minute=closes))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise OperationError(422, "hours-overlap")
    return branch(db, authority)


def put_exception(db: Session, authority, on_date: date, *, closed: bool, opens: Optional[str],
                  closes: Optional[str], note: Optional[str]) -> dict:
    if closed:
        opens_minute = closes_minute = None
    else:
        if not opens or not closes:
            raise OperationError(422, "exception-interval-required")
        try:
            opens_minute, closes_minute = oh.parse_hhmm(opens), oh.parse_hhmm(closes)
        except oh.HoursError as exc:
            raise OperationError(422, exc.code)
    shop = _locked_shop(db, authority.shop_id)
    row = db.query(ShopHoursException).filter(ShopHoursException.shop_id == shop.id,
                                              ShopHoursException.on_date == on_date).one_or_none()
    if row is None:
        row = ShopHoursException(shop_id=str(shop.id), business_id=str(shop.business_id), on_date=on_date,
                                 updated_by=authority.user_uuid)
        db.add(row)
    row.is_closed, row.opens_minute, row.closes_minute = bool(closed), opens_minute, closes_minute
    row.note = " ".join((note or "").split()) or None
    row.updated_by, row.updated_at = authority.user_uuid, utcnow()
    db.commit()
    return branch(db, authority)


def delete_exception(db: Session, authority, on_date: date) -> None:
    row = db.query(ShopHoursException).filter(ShopHoursException.shop_id == authority.shop_id,
                                              ShopHoursException.on_date == on_date).one_or_none()
    if row is None:
        db.rollback()
        raise OperationError(404, "exception-not-found")
    db.delete(row)
    db.commit()
