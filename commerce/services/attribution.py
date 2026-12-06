"""Attribution of the sensitive actions of the M7 owner-account routes (M8 / WP-C8, F-12).

A membership-bound route is attributed by the engine, in the action's own transaction (core/shop_context.py). The
M7 routes — the catalogue, stock, promotions, orders as the seller, the shop location, the WeesStock consent — are
keyed on the caller's own seller account and are reached by the business Owner only; their services commit by
themselves. For those, ``core/permissions.declare`` wraps the route: when the action SUCCEEDED, this module appends
one ``permission_decisions`` row — the acting person (the verified token ``sub``), the business and the shop the
action was about, the permission the route declares, outcome ``allowed``, effect ``performed``.

Which shop: resolved from what the route acted on — its path parameters (shop, listing, order, inquiry, comment,
Boost grant) or its result — never from anything the client states as a scope. An action on the seller account as a
whole (a bulk stock file, the WeesStock consent) names no shop: one row for each business whose shops that account
runs.

Only the OWNER's actions are written here: a customer acting on the same route (the buyer of an order) is attributed
by the order event log, as before. The row is written right after the action, in the same request, in its own
transaction: if the database refuses it the action stands and the failure is logged as an error
(``attribution.failed``) — the transactional form arrives when the operation is re-keyed to a shop (WP-C9 / WP-C10).
"""
from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from PE.commerce.core import permissions as perms
from PE.commerce.core import tenancy
from PE.commerce.models.business import Business
from PE.commerce.models.governance import EFFECT_PERFORMED
from PE.commerce.models.seller import Seller, Shop

logger = logging.getLogger(__name__)


def _shop_business(db: Session, shop_id: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    if not shop_id:
        return None, None
    row = db.query(Shop.id, Shop.business_id).filter(Shop.id == str(shop_id)).first()
    return (str(row.business_id), str(row.id)) if row is not None else (None, None)


def _listing_shop(db: Session, listing_id: Optional[str]) -> Optional[str]:
    from PE.commerce.models.listing import Listing
    if not listing_id:
        return None
    row = db.query(Listing.shop_id).filter(Listing.id == str(listing_id)).first()
    return str(row.shop_id) if row is not None else None


# Routes whose RESULT is the shop the action created (its ``id`` is the shop_id).
RESULT_IS_THE_SHOP = ("shop_profile.shop.create",)


def _tenant(db: Session, user_uuid: str, kwargs: dict, result,
            permission: str = "") -> tuple[Optional[str], Optional[str], dict]:
    """(business_id, shop_id, identifiers) of what an owner-account action was about."""
    from PE.commerce.models.boost import BoostGrant
    from PE.commerce.models.engagement import ListingComment, ListingInquiry
    from PE.commerce.models.order import Order

    ids = {k: str(v) for k, v in kwargs.items() if k.endswith("_id") and isinstance(v, str)}
    shop_id = ids.get("shop_id")
    listing_id = ids.get("listing_id")
    if shop_id is None and listing_id is None:
        for key, model in (("order_id", Order), ("inquiry_id", ListingInquiry), ("comment_id", ListingComment)):
            if key in ids:
                row = db.query(model.listing_id).filter(model.id == ids[key]).first()
                listing_id = str(row.listing_id) if row is not None else None
                break
        if "grant_id" in ids:
            grant = db.query(BoostGrant.target_type, BoostGrant.target_id).filter(
                BoostGrant.id == ids["grant_id"]).first()
            if grant is not None:
                shop_id, listing_id = (grant.target_id, None) if grant.target_type == "shop" else (None, grant.target_id)
    if shop_id is None and listing_id is None and result is not None:
        # what the action created or touched, as the route returned it
        if permission in RESULT_IS_THE_SHOP and isinstance(getattr(result, "id", None), str):
            shop_id = result.id
        for name in ("shop_id",):
            value = getattr(result, name, None)
            if isinstance(value, str):
                shop_id = value
        target = (getattr(result, "target_type", None), getattr(result, "target_id", None))
        if shop_id is None and target[0] == "shop":
            shop_id = target[1]
        elif shop_id is None and target[0] == "listing":
            listing_id = target[1]
    if shop_id is None and listing_id is not None:
        shop_id = _listing_shop(db, listing_id)
    business_id, shop_id = _shop_business(db, shop_id)
    if business_id is None:
        business_id = ids.get("business_id") or getattr(result, "business_id", None)
        shop_id = None
    return (str(business_id) if business_id else None), shop_id, ids


def _account_businesses(db: Session, user_uuid: str) -> list[str]:
    """An action on the seller account as a whole (a bulk stock file, the WeesStock consent) concerns every business
    whose shops that account runs — or, for an account without a shop, its own initial business."""
    rows = (db.query(Shop.business_id).join(Seller, Shop.seller_id == Seller.id)
            .join(Business, Shop.business_id == Business.id)
            .filter(Seller.user_uuid == user_uuid, Business.owner_user_uuid == user_uuid).distinct().all())
    found = sorted({str(r.business_id) for r in rows})
    if not found:
        row = (db.query(Business.id).join(Seller, Business.origin_seller_id == Seller.id)
               .filter(Seller.user_uuid == user_uuid, Business.owner_user_uuid == user_uuid).first())
        found = [str(row.id)] if row is not None else []
    return found


def _session(kwargs: dict) -> tuple[Optional[Session], Optional[str]]:
    db = next((v for v in kwargs.values() if isinstance(v, Session)), None)
    scope = tenancy.scope_of(db) if db is not None else None
    return (db, scope.principal) if scope is not None and scope.principal is not None else (None, None)


def before_owner_action(permission: str, kwargs: dict):
    """What the action is about, resolved from its path BEFORE it runs (an action may remove what it names — a
    Boost that is ended, a listing that is deleted). Reads only; never raises."""
    db, user_uuid = _session(kwargs)
    if db is None:
        return None
    try:
        return _tenant(db, user_uuid, kwargs, None, permission)
    except SQLAlchemyError:
        logger.exception("attribution.failed permission=%s (resolving the tenant)", permission)
        db.rollback()
        return None


def after_owner_action(permission: str, kwargs: dict, result, resolved=None) -> None:
    """Called by the route wrapper after a successful owner-account action. Never raises."""
    db, user_uuid = _session(kwargs)
    if db is None:
        return
    try:
        if db.in_transaction() and (db.new or db.dirty or db.deleted):
            return                                   # the route left work pending: nothing was performed
        if resolved is not None and resolved[0] is not None:
            business_id, shop_id, ids = resolved     # named by the path, as it was before the action
        else:
            business_id, shop_id, ids = _tenant(db, user_uuid, kwargs, result, permission)
        if business_id is not None:
            targets = [business_id] if db.query(Business.id).filter(
                Business.id == business_id, Business.owner_user_uuid == user_uuid).first() is not None else []
        else:
            targets, ids = _account_businesses(db, user_uuid), {**ids, "scope": "seller-account"}
        if not targets:
            db.rollback()                            # not the Owner's action (a customer on a shared route)
            return
        from PE.commerce.services.memberships import Authority, record_decision
        for target in targets:
            record_decision(db, Authority(user_uuid, target, shop_id, perms.OWNER), permission,
                            outcome=perms.ALLOWED, effect=EFFECT_PERFORMED,
                            operation_ref=f"route:{permission}", detail=ids or None)
        db.commit()
    except SQLAlchemyError:
        logger.exception("attribution.failed permission=%s", permission)
        try:
            db.rollback()
        except SQLAlchemyError:                      # pragma: no cover
            pass
