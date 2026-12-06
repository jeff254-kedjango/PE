"""Business and shop-location identity (M7 / WP-C7) — owner-only routes.

    POST  /businesses                      register a business (the caller becomes its Owner)
    GET   /businesses                      the caller's own businesses
    GET   /businesses/{business_id}        one of them (private record)
    GET   /businesses/{business_id}/shops  its shop locations, each with its own shop_id
    PATCH /shops/{shop_id}/location        where one of the caller's shops is

M7 is OWNER-ONLY control: the authenticated business owner (the token ``sub``), with the same
``create:trades`` scope every seller write needs. Every route goes through the Weespas session
authority like the rest of commerce (tests/test_authority_coverage.py). A business or shop that is not
the caller's is answered exactly as one that does not exist — the uniform 404 — so the API is no
oracle for another owner's business, its registration reference or its shops. Manager / Staff roles
and the permission engine are M8 (WP-C8) and are deliberately absent here.

The Owner is the owner of the business / shop account — never, by this, of a building: no route here
takes, stores or returns a building-ownership claim, and ``wsp_id`` is read-only (the twin's).
"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from PE.commerce.core.auth import CommercePrincipal, require_scope
from PE.commerce.core.tenancy import scoped_db
from PE.commerce.schemas import business as schemas
from PE.commerce.services import businesses
from PE.commerce.core.permissions import OWNER_ACCOUNT, declare

router = APIRouter(tags=["businesses"])

_require_write = require_scope("create:trades")      # the scope of every seller / owner action

_NOT_FOUND = "Business or shop not found"            # uniform — never reveals another owner's rows


@router.post("/businesses", response_model=schemas.BusinessOut, status_code=201)
@declare("shop_profile.business.register", binding=OWNER_ACCOUNT)
def create_business(
    body: schemas.BusinessCreate,
    db: Session = Depends(scoped_db),
    principal: CommercePrincipal = Depends(_require_write),
) -> schemas.BusinessOut:
    """Register a business owned by the caller. No shop is needed (a business may exist before any
    shop location). 409 ``business-duplicate`` when the caller already has a business with the same
    registration reference (compared normalised); two businesses never collide on a building."""
    try:
        business = businesses.create_business(
            db, principal.sub, trading_name=body.trading_name, legal_name=body.legal_name,
            registration_reference=body.registration_reference)
    except businesses.IdentityError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)
    return schemas.to_business_out(business)


@router.get("/businesses", response_model=schemas.BusinessListOut)
@declare("shop_profile.business.read", binding=OWNER_ACCOUNT)
def my_businesses(
    db: Session = Depends(scoped_db),
    principal: CommercePrincipal = Depends(_require_write),
) -> schemas.BusinessListOut:
    """The caller's own businesses (how the owner of a business created by the M7 migration learns
    its ``business_id``). Never another owner's."""
    rows = businesses.owned_businesses(db, principal.sub)
    counts = businesses.shop_counts(db, [b.id for b in rows])
    return schemas.BusinessListOut(
        businesses=[schemas.to_business_out(b, shop_count=counts.get(b.id, 0)) for b in rows])


@router.get("/businesses/{business_id}", response_model=schemas.BusinessOut)
@declare("shop_profile.business.read", binding=OWNER_ACCOUNT)
def get_business(
    business_id: str,
    db: Session = Depends(scoped_db),
    principal: CommercePrincipal = Depends(_require_write),
) -> schemas.BusinessOut:
    business = businesses.owned_business(db, business_id, principal.sub)
    if business is None:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    return schemas.to_business_out(
        business, shop_count=businesses.shop_counts(db, [business.id]).get(business.id, 0))


@router.get("/businesses/{business_id}/shops", response_model=schemas.BusinessShopsOut)
@declare("shop_profile.business.read", binding=OWNER_ACCOUNT)
def business_shops(
    business_id: str,
    db: Session = Depends(scoped_db),
    principal: CommercePrincipal = Depends(_require_write),
) -> schemas.BusinessShopsOut:
    """Every shop location of the caller's business — each a separate item with its own ``shop_id`` —
    including ones without a point or a building (which building discovery leaves out)."""
    business = businesses.owned_business(db, business_id, principal.sub)
    if business is None:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    return schemas.BusinessShopsOut(
        business_id=str(business.id),
        shops=[schemas.to_shop_location_out(s) for s in businesses.business_shops(db, business)])


@router.patch("/shops/{shop_id}/location", response_model=schemas.ShopLocationOut)
@declare("shop_profile.location.update", binding=OWNER_ACCOUNT)
def update_shop_location(
    shop_id: str,
    body: schemas.ShopLocationUpdate,
    db: Session = Depends(scoped_db),
    principal: CommercePrincipal = Depends(_require_write),
) -> schemas.ShopLocationOut:
    """Set where the caller's shop is: floor, unit, shop number, entrance, wayfinding text, and its
    point. The building (``wsp_id``) is never taken from the request: a new point clears the
    association derived from the old one to "unchecked" and the twin decides the building in the next
    reference round. 409 ``shop-location-duplicate`` when another shop of the SAME business already
    has that floor / unit in that building; 409 ``shop-has-listings`` when removing the point of a
    shop that has listings."""
    try:
        shop = businesses.update_shop_location(
            db, principal.sub, shop_id, body.model_dump(include=body.model_fields_set))
    except businesses.IdentityError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)
    if shop is None:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    return schemas.to_shop_location_out(shop)
