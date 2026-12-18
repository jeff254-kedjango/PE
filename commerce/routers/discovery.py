"""Public discovery contract ``pe-commerce-discovery/1`` (M11 / WP-C11) — PE's own shops and products only (OD-39 A).

    GET /discovery/contract                     the machine-readable summary of the contract
    GET /discovery/neighbourhoods               the neighbourhood filter values (NOT official wards; wards: unavailable)
    GET /discovery/shops                        shop cards: shop_category, product_category, neighbourhood, q, bbox
    GET /discovery/shops/{shop_id}              one shop card + published opening status and fulfilment options
    GET /discovery/products                     product cards (published, in stock): the same filters; ``shop_id`` (one
                                                shop's catalogue); ``id=…&id=…`` (those products: a product comparison)
    GET /discovery/buildings?wsp_id=…           shop cards of up to 50 buildings — only shops the twin LINKED
    GET /discovery/street?line=lng,lat;…        shops along a client-supplied street centreline
    GET /discovery/compare/{shop_id}?with=…     the shop and up to 3 more, side by side
    GET /discovery/dev/placements?bbox=…        DEVELOPMENT ONLY (404 in production and unless
                                                COMMERCE_DISCOVERY_DEV_PLACEMENTS=1): simulated development placements,
                                                each labelled — never a building link or marker

Every shop card and product card carries ``provenance.development_data`` (synthetic provenance). The tap is
COMMERCE_ENV: production excludes development-generated shops and products from every answer and answers 503
``provenance-unavailable`` when the provenance cannot be read (services/discovery.py).

Every route declares ``discovery`` and requires the least-privilege ``read:feed`` scope (the Weespas session token of the
trade app and the short-lived token Weespas mints server-side for the Twin's discovery door both carry it): any
signed-in person, NO shop context, published fields only (plan 15 §14.2;
OD-25: never a WeeStock credit figure). Reads only — nothing here creates a basket, an order, a payment, a settlement
or a receipt; a card leads to the existing shop profile / catalogue / basket routes, which keep their own permissions.
The contract text: docs/commerce/public-discovery-contract.md.
"""
import logging
import os
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from PE.commerce.core.auth import CommercePrincipal, require_scope
from PE.commerce.core.config import settings
from PE.commerce.core.permissions import DISCOVERY, declare
from PE.commerce.core.tenancy import scoped_db
from PE.commerce.schemas import discovery as schemas
from PE.commerce.services import discovery
from PE.commerce.services.operations import OperationError, http_error

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/discovery", tags=["discovery"])
# least privilege: discovery reads need exactly the read scope, nothing that writes
DISCOVERY_SCOPE = "read:feed"
_reader = require_scope(DISCOVERY_SCOPE)
DEV_PLACEMENTS_FLAG = "COMMERCE_DISCOVERY_DEV_PLACEMENTS"


def dev_placements_enabled() -> bool:
    """The development-only placements route: never in production (whatever the flag says), and only when enabled."""
    flag = os.environ.get(DEV_PLACEMENTS_FLAG, "").strip().lower() in ("1", "true", "yes")
    if settings.is_production():
        if flag:
            logger.warning("%s is set in production: refused (the route answers 404)", DEV_PLACEMENTS_FLAG)
        return False
    return flag


def _run(db: Session, fn):
    try:
        return fn()
    except OperationError as exc:
        db.rollback()
        raise http_error(exc)


@router.get("/contract", response_model=schemas.ContractOut)
@declare(DISCOVERY)
def discovery_contract(_principal: CommercePrincipal = Depends(_reader)):
    """What the contract publishes, its identity and building rules, its limits — for the web clients and for M14."""
    return discovery.contract()


@router.get("/neighbourhoods", response_model=schemas.NeighbourhoodsOut)
@declare(DISCOVERY)
def discovery_neighbourhoods(db: Session = Depends(scoped_db),
                             _principal: CommercePrincipal = Depends(_reader)):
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
                    _principal: CommercePrincipal = Depends(_reader)):
    """Shop cards of discoverable shops (shops of active businesses) — linked to a building or not."""
    return _run(db, lambda: discovery.search_shops(
        db, shop_category=shop_category, product_category=product_category, neighbourhood=neighbourhood, ward=ward,
        q=q, bbox=bbox, limit=limit, cursor=cursor))


@router.get("/shops/{shop_id}", response_model=schemas.ShopOut)
@declare(DISCOVERY)
def discovery_shop(shop_id: str, db: Session = Depends(scoped_db),
                   _principal: CommercePrincipal = Depends(_reader)):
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
                       shop_id: Optional[str] = Query(default=None, max_length=64),
                       product_ids: Optional[list[str]] = Query(default=None, alias="id", max_length=50),
                       db: Session = Depends(scoped_db),
                       _principal: CommercePrincipal = Depends(_reader)):
    """Published, active, in-stock catalogue items of discoverable shops — availability as a boolean only.
    ``shop_id``: one shop's public catalogue. ``id`` (repeatable, 1 … 50): exactly those products, when discoverable —
    a side-by-side product comparison."""
    return _run(db, lambda: discovery.search_products(
        db, product_category=product_category, shop_category=shop_category, neighbourhood=neighbourhood, ward=ward,
        q=q, bbox=bbox, limit=limit, cursor=cursor, shop_id=shop_id, ids=product_ids))


@router.get("/buildings", response_model=schemas.BuildingsOut)
@declare(DISCOVERY)
def discovery_buildings(wsp_id: list[str] = Query(...),
                        db: Session = Depends(scoped_db),
                        _principal: CommercePrincipal = Depends(_reader)):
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
                     _principal: CommercePrincipal = Depends(_reader)):
    """Discoverable shops whose own published point lies within ``width_m`` of the street centreline ``line``
    (``lng,lat;lng,lat…``, 2 … 20 vertices, ≤ 5 km), ordered along it."""
    return _run(db, lambda: discovery.street(db, line, width_m=width_m, shop_category=shop_category,
                                             product_category=product_category))


@router.get("/compare/{shop_id}", response_model=schemas.CompareOut)
@declare(DISCOVERY)
def discovery_compare(shop_id: str, with_shops: list[str] = Query(default=[], alias="with"),
                      db: Session = Depends(scoped_db),
                      _principal: CommercePrincipal = Depends(_reader)):
    """``shop_id`` and up to 3 more (``?with=…&with=…``) side by side: cards, opening status, fulfilment, a summary of
    the PUBLIC catalogue. 404 when any of them is not discoverable (no partial comparison)."""
    return _run(db, lambda: discovery.compare(db, [shop_id, *with_shops]))


@router.get("/dev/placements", response_model=schemas.DevPlacementsOut)
@declare(DISCOVERY)
def discovery_dev_placements(bbox: Optional[str] = Query(default=None, max_length=120),
                             db: Session = Depends(scoped_db),
                             _principal: CommercePrincipal = Depends(_reader)):
    """DEVELOPMENT ONLY. Simulated development placements of seeded shops inside ``bbox`` — labelled
    ``simulated_development_placement``; never a building link, never a building marker. 404 in production and unless
    explicitly enabled; 409 when the development table is absent."""
    if not dev_placements_enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    return _run(db, lambda: discovery.dev_placements(db, bbox))
