"""Catalogue items, variants, publishing and offers (M9 / WP-C9, F-19 … F-21).

    GET    /catalogue/categories                                              discovery: the product / service taxonomy
    GET    /shops/{shop_id}/catalogue                                         members: every item, any status
    POST   /shops/{shop_id}/catalogue/items                                   catalogue.listing.create → a DRAFT
    GET    /shops/{shop_id}/catalogue/items/{listing_id}                      members: one item with its history
    PATCH  /shops/{shop_id}/catalogue/items/{listing_id}                      catalogue.listing.update
    POST   /shops/{shop_id}/catalogue/items/{listing_id}/publish              catalogue.publish
    POST   /shops/{shop_id}/catalogue/items/{listing_id}/withdraw             catalogue.publish
    POST   /shops/{shop_id}/catalogue/items/{listing_id}/variants             catalogue.variant.manage
    PATCH  /shops/{shop_id}/catalogue/items/{listing_id}/variants/{variant_id}
    DELETE /shops/{shop_id}/catalogue/items/{listing_id}/variants/{variant_id}
    GET    /shops/{shop_id}/items                                             discovery: the shop's PUBLISHED items
    GET    /catalogue/items/{listing_id}                                      discovery: one published item
    GET    /shops/{shop_id}/offers                                            members
    POST   /shops/{shop_id}/offers                                            catalogue.discount.manage
    PATCH  /shops/{shop_id}/offers/{offer_id}
    POST   /shops/{shop_id}/offers/{offer_id}/end

A catalogue item is the existing listing (``listing_id``). A draft or withdrawn item is in no public response. The
contract: docs/commerce/shop-operations.md §5, §6.
"""
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from PE.commerce.core import categories
from PE.commerce.core.auth import CommercePrincipal, get_current_principal, require_scope
from PE.commerce.core.permissions import DISCOVERY, MEMBERSHIP, SCOPE_SHOP, declare
from PE.commerce.core.shop_context import Authorised, authorised
from PE.commerce.core.tenancy import scoped_db
from PE.commerce.schemas import operations as schemas
from PE.commerce.services import catalogue_items, offers, operations
from PE.commerce.services.operations import OperationError, http_error

router = APIRouter(tags=["catalogue"])

_require_write = require_scope("create:trades")


def _run(db: Session, fn):
    """Run a service call; a refusal ends the request's transaction (nothing the request left pending — the
    attribution row of an action that was NOT performed included — is kept) and becomes the error envelope."""
    try:
        return fn()
    except OperationError as exc:
        db.rollback()
        raise http_error(exc)


# ----------------------------- taxonomy -----------------------------

@router.get("/catalogue/categories", response_model=schemas.ProductCategoriesOut)
@declare(DISCOVERY)
def product_categories(_principal: CommercePrincipal = Depends(get_current_principal)):
    """The product / service categories an item may carry (reference data; beside the SHOP category)."""
    return {"categories": [{"slug": slug, "name": name, "kind": kind}
                           for slug, name, kind in categories.PRODUCT_CATEGORIES]}


# ----------------------------- the seller console -----------------------------

@router.get("/shops/{shop_id}/catalogue", response_model=schemas.ItemPage)
@declare("shop_profile.storefront.read", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def list_items(shop_id: str, status: Optional[str] = None, limit: Optional[int] = Query(default=None, ge=1),
               cursor: Optional[str] = None, db: Session = Depends(scoped_db),
               ctx: Authorised = Depends(authorised)):
    def run():
        items, next_cursor = catalogue_items.items(db, ctx.authority, status=status,
                                                   limit=operations.page_size(limit), cursor=cursor)
        return {"items": items, "next_cursor": next_cursor}
    return _run(db, run)


@router.post("/shops/{shop_id}/catalogue/items", response_model=schemas.ItemOut, status_code=201)
@declare("catalogue.listing.create", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def create_item(shop_id: str, body: schemas.ItemCreate, db: Session = Depends(scoped_db),
                ctx: Authorised = Depends(authorised), _principal: CommercePrincipal = Depends(_require_write)):
    """Create an item as a DRAFT — in no public response until it is published."""
    ctx.attribute(shop_id=shop_id, title=body.title)
    return _run(db, lambda: catalogue_items.create(db, ctx.authority, body.model_dump()))


@router.get("/shops/{shop_id}/catalogue/items/{listing_id}", response_model=schemas.ItemOut)
@declare("shop_profile.storefront.read", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def get_item(shop_id: str, listing_id: str, db: Session = Depends(scoped_db),
             ctx: Authorised = Depends(authorised)):
    return _run(db, lambda: catalogue_items.detail(db, ctx.authority, listing_id))


@router.patch("/shops/{shop_id}/catalogue/items/{listing_id}", response_model=schemas.ItemOut)
@declare("catalogue.listing.update", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def update_item(shop_id: str, listing_id: str, body: schemas.ItemUpdate, db: Session = Depends(scoped_db),
                ctx: Authorised = Depends(authorised), _principal: CommercePrincipal = Depends(_require_write)):
    values = body.provided()
    ctx.attribute(shop_id=shop_id, listing_id=listing_id, fields=sorted(values))
    return _run(db, lambda: catalogue_items.update(db, ctx.authority, listing_id, values))


@router.post("/shops/{shop_id}/catalogue/items/{listing_id}/publish", response_model=schemas.ItemOut)
@declare("catalogue.publish", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def publish_item(shop_id: str, listing_id: str, body: Optional[schemas.PublishBody] = None,
                 db: Session = Depends(scoped_db), ctx: Authorised = Depends(authorised),
                 _principal: CommercePrincipal = Depends(_require_write)):
    ctx.attribute(shop_id=shop_id, listing_id=listing_id, action="publish")
    return _run(db, lambda: catalogue_items.publish(db, ctx.authority, listing_id, body.note if body else None))


@router.post("/shops/{shop_id}/catalogue/items/{listing_id}/withdraw", response_model=schemas.ItemOut)
@declare("catalogue.publish", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def withdraw_item(shop_id: str, listing_id: str, body: Optional[schemas.WithdrawBody] = None,
                  db: Session = Depends(scoped_db), ctx: Authorised = Depends(authorised),
                  _principal: CommercePrincipal = Depends(_require_write)):
    ctx.attribute(shop_id=shop_id, listing_id=listing_id, action="withdraw")
    return _run(db, lambda: catalogue_items.withdraw(db, ctx.authority, listing_id, body.reason if body else None))


# ----------------------------- variants -----------------------------

@router.post("/shops/{shop_id}/catalogue/items/{listing_id}/variants", response_model=schemas.ItemOut,
             status_code=201)
@declare("catalogue.variant.manage", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def add_variant(shop_id: str, listing_id: str, body: schemas.VariantCreate, db: Session = Depends(scoped_db),
                ctx: Authorised = Depends(authorised), _principal: CommercePrincipal = Depends(_require_write)):
    ctx.attribute(shop_id=shop_id, listing_id=listing_id, variant=body.name)
    return _run(db, lambda: catalogue_items.add_variant(db, ctx.authority, listing_id, body.model_dump()))


@router.patch("/shops/{shop_id}/catalogue/items/{listing_id}/variants/{variant_id}", response_model=schemas.ItemOut)
@declare("catalogue.variant.manage", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def update_variant(shop_id: str, listing_id: str, variant_id: str, body: schemas.VariantUpdate,
                   db: Session = Depends(scoped_db), ctx: Authorised = Depends(authorised),
                   _principal: CommercePrincipal = Depends(_require_write)):
    values = body.provided()
    ctx.attribute(shop_id=shop_id, listing_id=listing_id, variant_id=variant_id, fields=sorted(values))
    return _run(db, lambda: catalogue_items.update_variant(db, ctx.authority, listing_id, variant_id, values))


@router.delete("/shops/{shop_id}/catalogue/items/{listing_id}/variants/{variant_id}",
               response_model=schemas.ItemOut)
@declare("catalogue.variant.manage", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def archive_variant(shop_id: str, listing_id: str, variant_id: str, db: Session = Depends(scoped_db),
                    ctx: Authorised = Depends(authorised), _principal: CommercePrincipal = Depends(_require_write)):
    """Archive a variant (it keeps its history; it must hold no stock)."""
    ctx.attribute(shop_id=shop_id, listing_id=listing_id, variant_id=variant_id, action="archive")
    return _run(db, lambda: catalogue_items.archive_variant(db, ctx.authority, listing_id, variant_id))


# ----------------------------- the public catalogue -----------------------------

@router.get("/shops/{shop_id}/items", response_model=schemas.PublicItemPage)
@declare(DISCOVERY)
def public_shop_items(shop_id: str, category: Optional[str] = None,
                      limit: Optional[int] = Query(default=None, ge=1), cursor: Optional[str] = None,
                      db: Session = Depends(scoped_db),
                      _principal: CommercePrincipal = Depends(get_current_principal)):
    """The PUBLISHED, in-stock items of one shop, with their variants and the price a customer pays now. No stock
    quantity, no draft, no withdrawn item."""
    def run():
        items, next_cursor = catalogue_items.public_items(db, shop_id, category=category,
                                                          limit=operations.page_size(limit), cursor=cursor)
        return {"shop_id": shop_id, "items": items, "next_cursor": next_cursor}
    return _run(db, run)


@router.get("/catalogue/items/{listing_id}", response_model=schemas.PublicItemOut)
@declare(DISCOVERY)
def public_item(listing_id: str, db: Session = Depends(scoped_db),
                _principal: CommercePrincipal = Depends(get_current_principal)):
    """One PUBLISHED item. A draft, withdrawn or removed item is 404 — exactly as an unknown id."""
    return _run(db, lambda: catalogue_items.public_item(db, listing_id))


# ----------------------------- offers -----------------------------

@router.get("/shops/{shop_id}/offers", response_model=schemas.OffersOut)
@declare("shop_profile.storefront.read", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def list_offers(shop_id: str, state: Optional[str] = None, db: Session = Depends(scoped_db),
                ctx: Authorised = Depends(authorised)):
    return _run(db, lambda: {"offers": offers.offers(db, ctx.authority, state)})


@router.post("/shops/{shop_id}/offers", response_model=schemas.OfferOut, status_code=201)
@declare("catalogue.discount.manage", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def create_offer(shop_id: str, body: schemas.OfferCreate, db: Session = Depends(scoped_db),
                 ctx: Authorised = Depends(authorised), _principal: CommercePrincipal = Depends(_require_write)):
    ctx.attribute(shop_id=shop_id, name=body.name, kind=body.kind, listing_id=body.listing_id,
                  variant_id=body.variant_id)
    return _run(db, lambda: offers.create(db, ctx.authority, body.model_dump()))


@router.patch("/shops/{shop_id}/offers/{offer_id}", response_model=schemas.OfferOut)
@declare("catalogue.discount.manage", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def update_offer(shop_id: str, offer_id: str, body: schemas.OfferUpdate, db: Session = Depends(scoped_db),
                 ctx: Authorised = Depends(authorised), _principal: CommercePrincipal = Depends(_require_write)):
    values = body.provided()
    ctx.attribute(shop_id=shop_id, offer_id=offer_id, fields=sorted(values))
    return _run(db, lambda: offers.update(db, ctx.authority, offer_id, values))


@router.post("/shops/{shop_id}/offers/{offer_id}/end", response_model=schemas.OfferOut)
@declare("catalogue.discount.manage", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def end_offer(shop_id: str, offer_id: str, db: Session = Depends(scoped_db), ctx: Authorised = Depends(authorised),
              _principal: CommercePrincipal = Depends(_require_write)):
    ctx.attribute(shop_id=shop_id, offer_id=offer_id, action="end")
    return _run(db, lambda: offers.end(db, ctx.authority, offer_id))
