"""Baskets and shop orders (M9 / WP-C9, F-23 / F-25).

  the customer (self — the signed-in person on its own records):
    GET    /shops/{shop_id}/basket                         my active basket in this shop
    PUT    /shops/{shop_id}/basket/items                   set the quantity of one item (0 removes)
    DELETE /shops/{shop_id}/basket                         abandon it
    POST   /shops/{shop_id}/basket/checkout                basket → ONE shop order (Idempotency-Key)
    GET    /me/baskets                                     my active baskets
    GET    /me/shop-orders, /me/shop-orders/{shop_order_id}
    POST   /me/shop-orders/{shop_order_id}/cancel          only while placed; a reason is mandatory
    POST   /me/shop-orders/{shop_order_id}/notes

  the shop (members, through the permission engine):
    GET    /shops/{shop_id}/baskets, /shops/{shop_id}/baskets/{basket_id}      sales.basket.manage
    PUT    /shops/{shop_id}/baskets/{basket_id}/items                          sales.basket.manage (assist)
    GET    /shops/{shop_id}/shop-orders, /shops/{shop_id}/shop-orders/{shop_order_id}   sales.order.read
    POST   /shops/{shop_id}/shop-orders/{shop_order_id}/fulfilment             sales.fulfilment.update
    POST   /shops/{shop_id}/shop-orders/{shop_order_id}/cancel                 sales.order.cancel
    POST   /shops/{shop_id}/shop-orders/{shop_order_id}/notes                  sales.fulfilment.update

A shop order is NOT money: nothing here captures a payment, issues a receipt or writes a financial record (WP-C10),
and fulfilment states are separate from any settlement state. The legacy single-listing orders (routers/orders.py)
are unchanged. The contract: docs/commerce/shop-operations.md §8, §9.
"""
from typing import Optional

from fastapi import APIRouter, Depends, Header, Query, Response
from sqlalchemy.orm import Session

from PE.commerce.core.auth import (
    CommercePrincipal, get_current_principal, require_scope, require_settlement_principal,
)
from PE.commerce.core.permissions import MEMBERSHIP, SCOPE_SHOP, SELF, declare
from PE.commerce.core.shop_context import Authorised, authorised
from PE.commerce.core.tenancy import scoped_db
from PE.commerce.schemas import operations as schemas
from PE.commerce.services import baskets, operations, shop_orders
from PE.commerce.services.operations import OperationError, http_error

router = APIRouter(tags=["baskets", "shop-orders"])

_require_write = require_scope("create:trades")


def _run(db: Session, fn):
    """Run a service call; a refusal ends the request's transaction (nothing the request left pending — the
    attribution row of an action that was NOT performed included — is kept) and becomes the error envelope."""
    try:
        return fn()
    except OperationError as exc:
        db.rollback()
        raise http_error(exc)


# ----------------------------- the customer's basket -----------------------------

@router.get("/shops/{shop_id}/basket", response_model=schemas.BasketOut)
@declare(SELF)
def my_basket(shop_id: str, db: Session = Depends(scoped_db),
              principal: CommercePrincipal = Depends(get_current_principal)):
    """The caller's active basket in this shop, priced by the server now (an empty shell when there is none)."""
    return _run(db, lambda: baskets.mine(db, principal.sub, shop_id))


@router.put("/shops/{shop_id}/basket/items", response_model=schemas.BasketOut)
@declare(SELF)
def set_basket_item(shop_id: str, body: schemas.BasketItemPut, db: Session = Depends(scoped_db),
                    principal: CommercePrincipal = Depends(get_current_principal)):
    """Set the quantity of one item / variant in the caller's basket (0 removes the line). The first line creates
    the basket — one active basket per customer per shop."""
    return _run(db, lambda: baskets.set_item(db, principal.sub, principal.name, shop_id, listing_id=body.listing_id,
                                         variant_id=body.variant_id, quantity=body.quantity))


@router.delete("/shops/{shop_id}/basket", status_code=204)
@declare(SELF)
def abandon_basket(shop_id: str, db: Session = Depends(scoped_db),
                   principal: CommercePrincipal = Depends(get_current_principal)):
    _run(db, lambda: baskets.abandon(db, principal.sub, shop_id))
    return Response(status_code=204)


@router.post("/shops/{shop_id}/basket/checkout", response_model=schemas.ShopOrderOut, status_code=201)
@declare(SELF)
def checkout(shop_id: str, body: schemas.CheckoutBody, response: Response,
             idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
             db: Session = Depends(scoped_db),
             principal: CommercePrincipal = Depends(require_settlement_principal)):
    """The caller's basket becomes ONE shop order, atomically: server prices, the stock of every line decremented,
    the price snapshot stored. 409 ``insufficient-stock`` / ``basket-unavailable`` / ``basket-empty`` /
    ``fulfilment-method-not-offered``. A repeated Idempotency-Key returns the same order (200) and creates nothing.
    The order is not money (``financial_state: "none"``)."""
    def run():
        key = operations.idempotency_key(idempotency_key)
        out, replayed = shop_orders.checkout(db, principal.sub, principal.name, shop_id,
                                             fulfilment_method=body.fulfilment_method,
                                             customer_note=body.customer_note, idem_key=key)
        if replayed:
            response.status_code = 200
        return out
    return _run(db, run)


@router.get("/me/baskets", response_model=schemas.BasketsOut)
@declare(SELF)
def my_baskets(db: Session = Depends(scoped_db), principal: CommercePrincipal = Depends(get_current_principal)):
    return _run(db, lambda: {"baskets": baskets.my_baskets(db, principal.sub)})


# ----------------------------- assistance in the shop (F-25) -----------------------------

@router.get("/shops/{shop_id}/baskets", response_model=schemas.BasketsOut)
@declare("sales.basket.manage", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def shop_baskets(shop_id: str, db: Session = Depends(scoped_db), ctx: Authorised = Depends(authorised)):
    """The shop's active baskets (the customer's display name; no account id)."""
    return _run(db, lambda: {"baskets": baskets.shop_baskets(db, ctx.authority)})


@router.get("/shops/{shop_id}/baskets/{basket_id}", response_model=schemas.BasketOut)
@declare("sales.basket.manage", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def shop_basket(shop_id: str, basket_id: str, db: Session = Depends(scoped_db),
                ctx: Authorised = Depends(authorised)):
    return _run(db, lambda: baskets.shop_basket(db, ctx.authority, basket_id))


@router.put("/shops/{shop_id}/baskets/{basket_id}/items", response_model=schemas.BasketOut)
@declare("sales.basket.manage", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def assist_basket_item(shop_id: str, basket_id: str, body: schemas.BasketItemPut, db: Session = Depends(scoped_db),
                       ctx: Authorised = Depends(authorised),
                       _principal: CommercePrincipal = Depends(_require_write)):
    """A member sets a line of a customer's basket (the line is marked assisted and records the member). Placing
    the order stays the customer's act."""
    ctx.attribute(shop_id=shop_id, basket_id=basket_id, listing_id=body.listing_id, variant_id=body.variant_id,
                  quantity=body.quantity)
    return _run(db, lambda: baskets.assist_set_item(db, ctx.authority, basket_id, listing_id=body.listing_id,
                                                variant_id=body.variant_id, quantity=body.quantity))


# ----------------------------- the customer's shop orders -----------------------------

@router.get("/me/shop-orders", response_model=schemas.ShopOrderPage)
@declare(SELF)
def my_shop_orders(status: Optional[str] = None, limit: Optional[int] = Query(default=None, ge=1),
                   cursor: Optional[str] = None, db: Session = Depends(scoped_db),
                   principal: CommercePrincipal = Depends(get_current_principal)):
    def run():
        rows, next_cursor = shop_orders.my_orders(db, principal.sub, status=status,
                                                  limit=operations.page_size(limit), cursor=cursor)
        return {"items": rows, "next_cursor": next_cursor}
    return _run(db, run)


@router.get("/me/shop-orders/{shop_order_id}", response_model=schemas.ShopOrderOut)
@declare(SELF)
def my_shop_order(shop_order_id: str, db: Session = Depends(scoped_db),
                  principal: CommercePrincipal = Depends(get_current_principal)):
    return _run(db, lambda: shop_orders.mine(db, principal.sub, shop_order_id))


@router.post("/me/shop-orders/{shop_order_id}/cancel", response_model=schemas.ShopOrderOut)
@declare(SELF)
def cancel_my_shop_order(shop_order_id: str, body: schemas.CancelBody, db: Session = Depends(scoped_db),
                         principal: CommercePrincipal = Depends(get_current_principal)):
    """The customer cancels its own order while it is ``placed`` (afterwards the shop cancels). The reason is
    mandatory; the stock of every line is returned."""
    return _run(db, lambda: shop_orders.cancel_by_customer(db, principal.sub, shop_order_id, body.reason))


@router.post("/me/shop-orders/{shop_order_id}/notes", response_model=schemas.ShopOrderOut)
@declare(SELF)
def note_my_shop_order(shop_order_id: str, body: schemas.NoteBody, db: Session = Depends(scoped_db),
                       principal: CommercePrincipal = Depends(get_current_principal)):
    return _run(db, lambda: shop_orders.note_by_customer(db, principal.sub, shop_order_id, body.note))


# ----------------------------- the shop's orders and their fulfilment -----------------------------

@router.get("/shops/{shop_id}/shop-orders", response_model=schemas.ShopOrderPage)
@declare("sales.order.read", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def list_shop_orders(shop_id: str, status: Optional[str] = None, limit: Optional[int] = Query(default=None, ge=1),
                     cursor: Optional[str] = None, db: Session = Depends(scoped_db),
                     ctx: Authorised = Depends(authorised)):
    def run():
        rows, next_cursor = shop_orders.shop_orders(db, ctx.authority, status=status,
                                                    limit=operations.page_size(limit), cursor=cursor)
        return {"items": rows, "next_cursor": next_cursor}
    return _run(db, run)


@router.get("/shops/{shop_id}/shop-orders/{shop_order_id}", response_model=schemas.ShopOrderOut)
@declare("sales.order.read", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def get_shop_order(shop_id: str, shop_order_id: str, db: Session = Depends(scoped_db),
                   ctx: Authorised = Depends(authorised)):
    return _run(db, lambda: shop_orders.shop_order(db, ctx.authority, shop_order_id))


@router.post("/shops/{shop_id}/shop-orders/{shop_order_id}/fulfilment", response_model=schemas.ShopOrderOut)
@declare("sales.fulfilment.update", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def move_fulfilment(shop_id: str, shop_order_id: str, body: schemas.FulfilmentMove,
                    db: Session = Depends(scoped_db), ctx: Authorised = Depends(authorised),
                    _principal: CommercePrincipal = Depends(_require_write)):
    """Move the order ONE legal step of the fulfilment machine. Anything else is 409 ``invalid-transition``: a
    client cannot set an arbitrary state. A fulfilment state says nothing about payment."""
    ctx.attribute(shop_id=shop_id, shop_order_id=shop_order_id, to=body.to)
    return _run(db, lambda: shop_orders.advance(db, ctx.authority, shop_order_id, body.to, body.note))


@router.post("/shops/{shop_id}/shop-orders/{shop_order_id}/cancel", response_model=schemas.ShopOrderOut)
@declare("sales.order.cancel", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def cancel_shop_order(shop_id: str, shop_order_id: str, body: schemas.CancelBody, db: Session = Depends(scoped_db),
                      ctx: Authorised = Depends(authorised),
                      _principal: CommercePrincipal = Depends(_require_write)):
    """Cancel with a mandatory reason; the responsible person is the verified caller. Every line's stock is
    returned with a compensating ledger row."""
    ctx.attribute(shop_id=shop_id, shop_order_id=shop_order_id, action="cancel")
    return _run(db, lambda: shop_orders.cancel_by_shop(db, ctx.authority, shop_order_id, body.reason))


@router.post("/shops/{shop_id}/shop-orders/{shop_order_id}/notes", response_model=schemas.ShopOrderOut)
@declare("sales.fulfilment.update", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def note_shop_order(shop_id: str, shop_order_id: str, body: schemas.NoteBody, db: Session = Depends(scoped_db),
                    ctx: Authorised = Depends(authorised), _principal: CommercePrincipal = Depends(_require_write)):
    ctx.attribute(shop_id=shop_id, shop_order_id=shop_order_id, action="note")
    return _run(db, lambda: shop_orders.note_by_shop(db, ctx.authority, shop_order_id, body.note))
