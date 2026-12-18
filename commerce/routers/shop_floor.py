"""The shop-floor AUTHORITY door (M12 / WP-C12): how the Weespas realtime service learns — from Commerce, for every
action — whether the signed-in person may act for a shop on its digital shop floor.

WHY IT EXISTS. Presence, quick prompts, conversations, attachments and call signalling live in Weespas
(weespas/shopfloor/**), in a store separate from Commerce's financial persistence (plan §10 item 7). Who is an
authorised member of a shop, and with which permission, is Commerce's (WP-C8): the ``businesses`` Owner, the
memberships in force, the duty profiles and the permission engine. There is NO second permission system: Weespas
holds no copy of a membership and decides nothing about one. It asks here.

THE TRUST PATH (the existing Weespas → Commerce mechanism of WP-C11's discovery door; no new trust root):

  1. the browser presents its Weespas access token to Weespas only; the session authority decides it;
  2. Weespas mints a SHORT-LIVED Commerce token for THAT person (``sub``, device session ``sid``, account epoch
     ``ae``; role ``user``) carrying ONE granular scope, ``shop-floor:authority`` — a scope no browser session token
     holds and that opens nothing else in Commerce (not the feed, not discovery, no write) — and calls ONE route
     below with it, server to server; the token never leaves Weespas;
  3. Commerce verifies the token, asks the session authority about the session, and the permission engine
     (core/shop_context.py ``authorised``) resolves the caller's authority in the PATH's shop from the Owner record
     and the memberships in force, evaluates the route's DECLARED permission and — for a sensitive action — leaves
     the attribution row (``permission_decisions``: who, which shop, which permission, when; never any content).

One route per permission, because a route declares exactly one (core/permissions.py):

    GET  /shops/{shop_id}/shop-floor/authority/presence      customers.presence.read
    GET  /shops/{shop_id}/shop-floor/authority/profile       customers.profile.read
    GET  /shops/{shop_id}/shop-floor/authority/conversations customers.conversation.read
    POST /shops/{shop_id}/shop-floor/authority/reply         customers.conversation.reply   (attributed)
    POST /shops/{shop_id}/shop-floor/authority/prompt        customers.prompt.send          (attributed)
    POST /shops/{shop_id}/shop-floor/authority/call          customers.call.answer          (attributed)

Every route is MEMBERSHIP-bound: none is a discovery route, and none answers a person who is not a member. (What a
CUSTOMER's chat window shows as the shop — its published name and picture — Weespas reads from the existing public
discovery contract, ``GET /discovery/shops/{shop_id}``; this door publishes nothing.)

Answers: 200 with the closed document below when ALLOWED; the engine's uniform refusals otherwise — 404 ``not-found``
(not the Owner and no membership in force: an unknown shop and another business's shop are indistinguishable), 403
``permission-denied`` / ``approval-required``. Weespas treats every non-200 — and every failure to reach Commerce —
as "not authorised" (fail closed).

Nothing here stores, receives or returns a customer identity, a presence entry, a message, an attachment or call
metadata: no conversation content enters Commerce's database through this door.
"""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from PE.commerce.core import permissions as perms
from PE.commerce.core.auth import CommercePrincipal, require_scope
from PE.commerce.core.permissions import MEMBERSHIP, SCOPE_SHOP, declare
from PE.commerce.core.shop_context import Authorised, authorised
from PE.commerce.core.tenancy import scoped_db
from PE.commerce.models.seller import Shop
from PE.commerce.services import discovery

logger = logging.getLogger(__name__)
router = APIRouter(tags=["shop-floor"])

FORMAT = "pe-commerce-shop-floor-authority/1"
# The door's own scope: minted by Weespas for these calls only (weespas/shopfloor/authority.py). A browser's Commerce
# session token (read:feed, create:trades) is refused here, and this token carries no other granular scope.
AUTHORITY_SCOPE = "shop-floor:authority"
_door = require_scope(AUTHORITY_SCOPE)

ROLE_TITLES = {perms.OWNER: "Owner", perms.MANAGER: "Manager", perms.STAFF: "Staff"}


class ShopFloorShop(BaseModel):
    shop_id: str
    name: str
    avatar_url: Optional[str] = None
    # True: the shop is recorded as development-generated (``synthetic_provenance``); None: the provenance could not
    # be read (the consumer then labels the shop "provenance unknown" — never genuine).
    development_data: Optional[bool] = None


class ShopFloorAuthorityOut(BaseModel):
    format: str = FORMAT
    shop: ShopFloorShop
    permission: str
    outcome: str                                  # always "allowed": every other outcome is a refusal (403 / 404)
    role: str                                     # owner | manager | staff
    role_title: str                               # what a customer is shown: "Owner", "Manager" or the duty profile
    duty_profile: Optional[str] = None
    membership_id: Optional[str] = None


def _development(db: Session, shop_id: str) -> Optional[bool]:
    query = select(discovery._synthetic("shop", shop_id))
    try:
        if db.get_bind().dialect.name == "postgresql":
            with db.begin_nested():                # a failed statement must not abort the request's transaction
                return bool(db.execute(query).scalar())
        return bool(db.execute(query).scalar())
    except DBAPIError:
        return None


def _identity(db: Session, shop: Shop) -> ShopFloorShop:
    return ShopFloorShop(shop_id=str(shop.id), name=shop.name, avatar_url=shop.avatar_url,
                         development_data=_development(db, str(shop.id)))


def _answer(db: Session, ctx: Authorised, shop_id: str) -> ShopFloorAuthorityOut:
    shop = db.query(Shop).filter(Shop.id == shop_id).first()
    if shop is None:                               # the engine resolved it a moment ago; closed since
        raise HTTPException(status_code=404, detail={"code": "not-found"})
    a = ctx.authority
    title = perms.DUTY_PROFILES.get(a.duty_profile or "", "") if a.role == perms.STAFF else ""
    out = ShopFloorAuthorityOut(shop=_identity(db, shop), permission=ctx.permission, outcome=perms.ALLOWED, role=a.role,
                       role_title=title or ROLE_TITLES.get(a.role, "Staff"), duty_profile=a.duty_profile,
                       membership_id=a.membership_id)
    db.commit()                                    # with the attribution row of a sensitive action (the engine's)
    return out


@router.get("/shops/{shop_id}/shop-floor/authority/presence", response_model=ShopFloorAuthorityOut)
@declare("customers.presence.read", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def presence_authority(shop_id: str, db: Session = Depends(scoped_db), ctx: Authorised = Depends(authorised),
                       _principal: CommercePrincipal = Depends(_door)) -> ShopFloorAuthorityOut:
    """May the caller see who is on this shop's floor now?"""
    return _answer(db, ctx, shop_id)


@router.get("/shops/{shop_id}/shop-floor/authority/profile", response_model=ShopFloorAuthorityOut)
@declare("customers.profile.read", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def profile_authority(shop_id: str, db: Session = Depends(scoped_db), ctx: Authorised = Depends(authorised),
                      _principal: CommercePrincipal = Depends(_door)) -> ShopFloorAuthorityOut:
    """May the caller read the profile fields a customer chose to show this shop?"""
    return _answer(db, ctx, shop_id)


@router.get("/shops/{shop_id}/shop-floor/authority/conversations", response_model=ShopFloorAuthorityOut)
@declare("customers.conversation.read", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def conversations_authority(shop_id: str, db: Session = Depends(scoped_db), ctx: Authorised = Depends(authorised),
                            _principal: CommercePrincipal = Depends(_door)) -> ShopFloorAuthorityOut:
    """May the caller read this shop's customer conversations?"""
    return _answer(db, ctx, shop_id)


@router.post("/shops/{shop_id}/shop-floor/authority/reply", response_model=ShopFloorAuthorityOut)
@declare("customers.conversation.reply", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def reply_authority(shop_id: str, db: Session = Depends(scoped_db), ctx: Authorised = Depends(authorised),
                    _principal: CommercePrincipal = Depends(_door)) -> ShopFloorAuthorityOut:
    """May the caller reply in a customer conversation of this shop now? (attributed: one row per reply, no content)"""
    return _answer(db, ctx, shop_id)


@router.post("/shops/{shop_id}/shop-floor/authority/prompt", response_model=ShopFloorAuthorityOut)
@declare("customers.prompt.send", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def prompt_authority(shop_id: str, db: Session = Depends(scoped_db), ctx: Authorised = Depends(authorised),
                     _principal: CommercePrincipal = Depends(_door)) -> ShopFloorAuthorityOut:
    """May the caller send a quick prompt to a customer on this shop's floor now? (attributed, no content)"""
    return _answer(db, ctx, shop_id)


@router.post("/shops/{shop_id}/shop-floor/authority/call", response_model=ShopFloorAuthorityOut)
@declare("customers.call.answer", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def call_authority(shop_id: str, db: Session = Depends(scoped_db), ctx: Authorised = Depends(authorised),
                   _principal: CommercePrincipal = Depends(_door)) -> ShopFloorAuthorityOut:
    """May the caller answer a customer's voice call to this shop now? (attributed, no content)"""
    return _answer(db, ctx, shop_id)
