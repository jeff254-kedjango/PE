"""Public discovery contract ``pe-commerce-discovery/1`` (M11 / WP-C11) — PE's own shops and products only (OD-39 A).

    GET /discovery/contract                     the machine-readable summary of the contract
    GET /discovery/neighbourhoods               the neighbourhood filter values (NOT official wards; wards: unavailable)
    GET /discovery/shops                        shop cards: shop_category, product_category, neighbourhood, q, bbox
    GET /discovery/shops/{shop_id}              one shop card + published opening status and fulfilment options
    GET /discovery/products                     product cards (published, in stock): the same filters
    GET /discovery/buildings?wsp_id=…           shop cards of up to 50 buildings — only shops the twin LINKED
    GET /discovery/street?line=lng,lat;…        shops along a client-supplied street centreline
    GET /discovery/compare/{shop_id}?with=…     the shop and up to 3 more, side by side

Every route declares ``discovery``: any signed-in person, NO shop context, published fields only (plan 15 §14.2;
OD-25: never a WeeStock credit figure). Reads only — nothing here creates a basket, an order, a payment, a settlement
or a receipt; a card leads to the existing shop profile / catalogue / basket routes, which keep their own permissions.
The contract text: docs/commerce/public-discovery-contract.md.
"""
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from PE.commerce.core.auth import CommercePrincipal, get_current_principal
from PE.commerce.core.permissions import DISCOVERY, declare
from PE.commerce.core.tenancy import scoped_db
from PE.commerce.schemas import discovery as schemas
from PE.commerce.services import discovery
from PE.commerce.services.operations import OperationError, http_error

router = APIRouter(prefix="/discovery", tags=["discovery"])


def _run(db: Session, fn):
    try:
        return fn()
    except OperationError as exc:
        db.rollback()
        raise http_error(exc)


@router.get("/contract", response_model=schemas.ContractOut)
@declare(DISCOVERY)
def discovery_contract(_principal: CommercePrincipal = Depends(get_current_principal)):
    """What the contract publishes, its identity and building rules, its limits — for the web clients and for M14."""
    return discovery.contract()


@router.get("/neighbourhoods", response_model=schemas.NeighbourhoodsOut)
@declare(DISCOVERY)
def discovery_neighbourhoods(db: Session = Depends(scoped_db),
                             _principal: CommercePrincipal = Depends(get_current_principal)):
    """The Commerce neighbourhood rectangles usable as a filter — development / reverse-geocode areas, approximate,
    never official wards. Official ward filtering is reported unavailable (no admitted ward boundary)."""
    return _run(db, lambda: discovery.neighbourhoods(db))


@router.get("/shops", response_model=schemas.ShopsPageOut)
@declare(DISCOVERY)
def discovery_shops(shop_category: Optional[str] = Query(default=None, max_length=40),
                    product_category: Optional[str] = Query(default=None, max_length=40),
                    neighbourhood: Optional[str] = Query(default=None, max_length=40),
                    ward: Optional[str] = Query(default=None, max_length=80),
                    q: Optional[str] = Query(default=None, max_length=200),
                    bbox: Optional[str] = Query(default=None, max_length=120),
                    limit: Optional[int] = Query(default=None, ge=1),
                    cursor: Optional[str] = Query(default=None, max_length=400),
                    db: Session = Depends(scoped_db),
                    _principal: CommercePrincipal = Depends(get_current_principal)):
    """Shop cards of discoverable shops (shops of active businesses) — linked to a building or not."""
    return _run(db, lambda: discovery.search_shops(
        db, shop_category=shop_category, product_category=product_category, neighbourhood=neighbourhood, ward=ward,
        q=q, bbox=bbox, limit=limit, cursor=cursor))


@router.get("/shops/{shop_id}", response_model=schemas.ShopOut)
@declare(DISCOVERY)
def discovery_shop(shop_id: str, db: Session = Depends(scoped_db),
                   _principal: CommercePrincipal = Depends(get_current_principal)):
    """One discoverable shop's card, its published opening status and fulfilment options. 404 otherwise."""
    return _run(db, lambda: discovery.shop(db, shop_id))


@router.get("/products", response_model=schemas.ProductsPageOut)
@declare(DISCOVERY)
def discovery_products(product_category: Optional[str] = Query(default=None, max_length=40),
                       shop_category: Optional[str] = Query(default=None, max_length=40),
                       neighbourhood: Optional[str] = Query(default=None, max_length=40),
                       ward: Optional[str] = Query(default=None, max_length=80),
                       q: Optional[str] = Query(default=None, max_length=200),
                       bbox: Optional[str] = Query(default=None, max_length=120),
                       limit: Optional[int] = Query(default=None, ge=1),
                       cursor: Optional[str] = Query(default=None, max_length=400),
                       db: Session = Depends(scoped_db),
                       _principal: CommercePrincipal = Depends(get_current_principal)):
    """Published, active, in-stock catalogue items of discoverable shops — availability as a boolean only."""
    return _run(db, lambda: discovery.search_products(
        db, product_category=product_category, shop_category=shop_category, neighbourhood=neighbourhood, ward=ward,
        q=q, bbox=bbox, limit=limit, cursor=cursor))


@router.get("/buildings", response_model=schemas.BuildingsOut)
@declare(DISCOVERY)
def discovery_buildings(wsp_id: list[str] = Query(...),
                        db: Session = Depends(scoped_db),
                        _principal: CommercePrincipal = Depends(get_current_principal)):
    """The shops of 1 … 50 canonical building identities (``?wsp_id=…&wsp_id=…``). Only shops whose reference the twin
    LINKED to exactly that identity — every shop its own card; a building with none is absent."""
    return _run(db, lambda: discovery.buildings(db, wsp_id))


@router.get("/street", response_model=schemas.StreetOut)
@declare(DISCOVERY)
def discovery_street(line: str = Query(..., max_length=1200),
                     width_m: Optional[float] = Query(default=None),
                     shop_category: Optional[str] = Query(default=None, max_length=40),
                     product_category: Optional[str] = Query(default=None, max_length=40),
                     db: Session = Depends(scoped_db),
                     _principal: CommercePrincipal = Depends(get_current_principal)):
    """Discoverable shops whose own published point lies within ``width_m`` of the street centreline ``line``
    (``lng,lat;lng,lat…``, 2 … 20 vertices, ≤ 5 km), ordered along it."""
    return _run(db, lambda: discovery.street(db, line, width_m=width_m, shop_category=shop_category,
                                             product_category=product_category))


@router.get("/compare/{shop_id}", response_model=schemas.CompareOut)
@declare(DISCOVERY)
def discovery_compare(shop_id: str, with_shops: list[str] = Query(default=[], alias="with"),
                      db: Session = Depends(scoped_db),
                      _principal: CommercePrincipal = Depends(get_current_principal)):
    """``shop_id`` and up to 3 more (``?with=…&with=…``) side by side: cards, opening status, fulfilment, a summary of
    the PUBLIC catalogue. 404 when any of them is not discoverable (no partial comparison)."""
    return _run(db, lambda: discovery.compare(db, [shop_id, *with_shops]))
