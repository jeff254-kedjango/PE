"""Inventory: balances, the ledger, adjustments, transfers, suppliers (M9 / WP-C9, F-22).

    GET    /shops/{shop_id}/inventory                          inventory.stock.read
    GET    /shops/{shop_id}/inventory/ledger                   inventory.stock.read
    POST   /shops/{shop_id}/inventory/adjustments              inventory.stock.adjust      (Idempotency-Key)
    GET    /shops/{shop_id}/inventory/transfers                inventory.stock.read
    POST   /shops/{shop_id}/inventory/transfers                inventory.transfer.manage   (Idempotency-Key)
    GET    /businesses/{business_id}/suppliers                 inventory.supplier.manage — business-level, private
    POST   /businesses/{business_id}/suppliers
    GET    /businesses/{business_id}/suppliers/{supplier_id}
    PATCH  /businesses/{business_id}/suppliers/{supplier_id}
    PUT    /businesses/{business_id}/suppliers/{supplier_id}/prices
    DELETE /businesses/{business_id}/suppliers/{supplier_id}/prices/{price_id}

The stock policy (every change a ledger row; append-only; never negative; transfers between branches of ONE
business as one atomic transaction with two linked rows): services/inventory.py and
docs/commerce/shop-operations.md §7. Nothing here is in a public response.
"""
from typing import Optional

from fastapi import APIRouter, Depends, Header, Query, Response
from sqlalchemy.orm import Session

from PE.commerce.core.auth import CommercePrincipal, require_scope
from PE.commerce.core.permissions import MEMBERSHIP, SCOPE_BUSINESS, SCOPE_SHOP, declare
from PE.commerce.core.shop_context import Authorised, authorised
from PE.commerce.core.tenancy import scoped_db
from PE.commerce.schemas import operations as schemas
from PE.commerce.services import inventory, operations
from PE.commerce.services.operations import OperationError, http_error

router = APIRouter(tags=["inventory"])

_require_write = require_scope("create:trades")


def _run(db: Session, fn):
    """Run a service call; a refusal ends the request's transaction (nothing the request left pending — the
    attribution row of an action that was NOT performed included — is kept) and becomes the error envelope."""
    try:
        return fn()
    except OperationError as exc:
        db.rollback()
        raise http_error(exc)


@router.get("/shops/{shop_id}/inventory", response_model=schemas.InventoryOut)
@declare("inventory.stock.read", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def get_inventory(shop_id: str, low: bool = False, limit: Optional[int] = Query(default=None, ge=1),
                  cursor: Optional[str] = None, db: Session = Depends(scoped_db),
                  ctx: Authorised = Depends(authorised)):
    """One row per stock-holding unit of the shop: an item without variants, or each active variant."""
    def run():
        rows, next_cursor = inventory.balances(db, shop_id, low=low, limit=operations.page_size(limit, 100, 200),
                                               cursor=cursor)
        return {"shop_id": shop_id, "items": rows, "next_cursor": next_cursor}
    return _run(db, run)


@router.get("/shops/{shop_id}/inventory/ledger", response_model=schemas.LedgerOut)
@declare("inventory.stock.read", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def get_ledger(shop_id: str, listing_id: Optional[str] = None, variant_id: Optional[str] = None,
               reason: Optional[str] = None, limit: Optional[int] = Query(default=None, ge=1),
               cursor: Optional[str] = None, db: Session = Depends(scoped_db),
               ctx: Authorised = Depends(authorised)):
    """The stock changes of the shop, newest first: delta, resulting balance, reason, person, time, reference."""
    def run():
        rows, next_cursor = inventory.ledger(db, shop_id, listing_id=listing_id, variant_id=variant_id,
                                             reason=reason, limit=operations.page_size(limit, 50, 200),
                                             cursor=cursor)
        return {"entries": rows, "next_cursor": next_cursor}
    return _run(db, run)


@router.post("/shops/{shop_id}/inventory/adjustments", response_model=schemas.AdjustmentOut, status_code=201)
@declare("inventory.stock.adjust", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def adjust_stock(shop_id: str, body: schemas.AdjustmentCreate, response: Response,
                 idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
                 db: Session = Depends(scoped_db), ctx: Authorised = Depends(authorised),
                 _principal: CommercePrincipal = Depends(_require_write)):
    """Change the stock of one unit with a reason from the fixed vocabulary; the change and its ledger row are one
    transaction. 409 ``insufficient-stock`` when it would go below zero. A repeated Idempotency-Key replays (200)."""
    def run():
        key = operations.idempotency_key(idempotency_key)
        ctx.attribute(shop_id=shop_id, listing_id=body.listing_id, variant_id=body.variant_id, reason=body.reason,
                      delta=body.delta, set_to=body.set_to)
        out, replayed = inventory.adjust(db, ctx.authority, listing_id=body.listing_id, variant_id=body.variant_id,
                                         delta=body.delta, set_to=body.set_to, reason=body.reason, note=body.note,
                                         supplier_id=body.supplier_id, idem_key=key)
        if replayed:
            response.status_code = 200
        return out
    return _run(db, run)


@router.get("/shops/{shop_id}/inventory/transfers", response_model=schemas.TransfersOut)
@declare("inventory.stock.read", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def list_transfers(shop_id: str, limit: Optional[int] = Query(default=None, ge=1), cursor: Optional[str] = None,
                   db: Session = Depends(scoped_db), ctx: Authorised = Depends(authorised)):
    def run():
        rows, next_cursor = inventory.transfers(db, ctx.authority, limit=operations.page_size(limit), cursor=cursor)
        return {"transfers": rows, "next_cursor": next_cursor}
    return _run(db, run)


@router.post("/shops/{shop_id}/inventory/transfers", response_model=schemas.TransferOut, status_code=201)
@declare("inventory.transfer.manage", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def transfer_stock(shop_id: str, body: schemas.TransferCreate, response: Response,
                   idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
                   db: Session = Depends(scoped_db), ctx: Authorised = Depends(authorised),
                   _principal: CommercePrincipal = Depends(_require_write)):
    """Move stock from THIS shop (the source) to another branch of the SAME business: one atomic transaction, two
    linked ledger rows (out / in) sharing the transfer id and the acting person. Refused across businesses
    (409 ``transfer-cross-business``) and when the source would go negative (409 ``insufficient-stock``). A repeated
    Idempotency-Key returns the same transfer (200)."""
    def run():
        key = operations.idempotency_key(idempotency_key)
        ctx.attribute(shop_id=shop_id, to_shop_id=body.to.shop_id, listing_id=body.source.listing_id,
                      variant_id=body.source.variant_id, quantity=body.quantity)
        out, replayed = inventory.transfer(
            db, ctx.authority, from_listing_id=body.source.listing_id, from_variant_id=body.source.variant_id,
            to_shop_id=body.to.shop_id, to_listing_id=body.to.listing_id, to_variant_id=body.to.variant_id,
            quantity=body.quantity, note=body.note, idem_key=key)
        if replayed:
            response.status_code = 200
        return out
    return _run(db, run)


# ----------------------------- suppliers (business-level, private) -----------------------------

@router.get("/businesses/{business_id}/suppliers", response_model=schemas.SuppliersOut)
@declare("inventory.supplier.manage", binding=MEMBERSHIP, scope=SCOPE_BUSINESS)
def list_suppliers(business_id: str, include_inactive: bool = False, db: Session = Depends(scoped_db),
                   ctx: Authorised = Depends(authorised)):
    return _run(db, lambda: {"suppliers": inventory.suppliers(db, ctx.authority, include_inactive)})


@router.post("/businesses/{business_id}/suppliers", response_model=schemas.SupplierOut, status_code=201)
@declare("inventory.supplier.manage", binding=MEMBERSHIP, scope=SCOPE_BUSINESS)
def create_supplier(business_id: str, body: schemas.SupplierCreate, db: Session = Depends(scoped_db),
                    ctx: Authorised = Depends(authorised), _principal: CommercePrincipal = Depends(_require_write)):
    ctx.attribute(business_id=business_id, action="create-supplier")
    return _run(db, lambda: inventory.create_supplier(db, ctx.authority, body.model_dump()))


@router.get("/businesses/{business_id}/suppliers/{supplier_id}", response_model=schemas.SupplierOut)
@declare("inventory.supplier.manage", binding=MEMBERSHIP, scope=SCOPE_BUSINESS)
def get_supplier(business_id: str, supplier_id: str, db: Session = Depends(scoped_db),
                 ctx: Authorised = Depends(authorised)):
    return _run(db, lambda: inventory.get_supplier(db, ctx.authority, supplier_id))


@router.patch("/businesses/{business_id}/suppliers/{supplier_id}", response_model=schemas.SupplierOut)
@declare("inventory.supplier.manage", binding=MEMBERSHIP, scope=SCOPE_BUSINESS)
def update_supplier(business_id: str, supplier_id: str, body: schemas.SupplierUpdate,
                    db: Session = Depends(scoped_db), ctx: Authorised = Depends(authorised),
                    _principal: CommercePrincipal = Depends(_require_write)):
    values = body.provided()
    ctx.attribute(business_id=business_id, supplier_id=supplier_id, fields=sorted(values))
    return _run(db, lambda: inventory.update_supplier(db, ctx.authority, supplier_id, values))


@router.put("/businesses/{business_id}/suppliers/{supplier_id}/prices", response_model=schemas.SupplierOut)
@declare("inventory.supplier.manage", binding=MEMBERSHIP, scope=SCOPE_BUSINESS)
def put_supplier_price(business_id: str, supplier_id: str, body: schemas.SupplierPricePut,
                       db: Session = Depends(scoped_db), ctx: Authorised = Depends(authorised),
                       _principal: CommercePrincipal = Depends(_require_write)):
    ctx.attribute(business_id=business_id, supplier_id=supplier_id, listing_id=body.listing_id,
                  variant_id=body.variant_id)
    return _run(db, lambda: inventory.put_supplier_price(
        db, ctx.authority, supplier_id, listing_id=body.listing_id, variant_id=body.variant_id,
        cost_cents=body.cost_cents, currency=body.currency, note=body.note))


@router.delete("/businesses/{business_id}/suppliers/{supplier_id}/prices/{price_id}", status_code=204)
@declare("inventory.supplier.manage", binding=MEMBERSHIP, scope=SCOPE_BUSINESS)
def delete_supplier_price(business_id: str, supplier_id: str, price_id: str, db: Session = Depends(scoped_db),
                          ctx: Authorised = Depends(authorised),
                          _principal: CommercePrincipal = Depends(_require_write)):
    ctx.attribute(business_id=business_id, supplier_id=supplier_id, price_id=price_id, removed=True)
    _run(db, lambda: inventory.delete_supplier_price(db, ctx.authority, supplier_id, price_id))
    return Response(status_code=204)
