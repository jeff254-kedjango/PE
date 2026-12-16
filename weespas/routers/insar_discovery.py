"""The InSAR / Twin client's door to Commerce's PUBLIC discovery contract ``pe-commerce-discovery/1`` (M11 / WP-C11).

The Twin workspace holds a Weespas telemetry token, never a Commerce token. Each route here: the session authority
decides the caller's session NOW (require_insar_telemetry_principal — current, not revoked, current epoch; a token
without a device session is refused), a per-user rate limit, then ONE server-to-server request to Commerce with a
short-lived, ``read:feed``-only Commerce token bound to the caller's sub + sid + epoch, minted and spent inside
services/commerce_discovery_client.py (it never reaches the browser, a response, a URL or a log), and Commerce's
answer filtered through the contract's allow-list:

    GET /insar/discovery/neighbourhoods            neighbourhood filter values (NOT wards; ward filter unavailable)
    GET /insar/discovery/shops?…                   shop cards: shop_category, product_category, neighbourhood, q, bbox
    GET /insar/discovery/products?…                product cards: the same filters, or one shop's catalogue (shop_id)
    GET /insar/discovery/buildings?wsp_id=…        the shop cards of up to 50 buildings (markers + multi-shop popup) —
                                                   only shops the twin LINKED to that identity
    GET /insar/discovery/street?line=…&width_m=…    shops along a street centreline traced on the map
    GET /insar/discovery/shops/{shop_id}           one shop card (opening status, fulfilment)
    GET /insar/discovery/compare/{shop_id}?with=…  the shop and up to 3 more, side by side
    GET /insar/discovery/dev/placements?bbox=…     DEVELOPMENT ONLY (404 unless APP_ENV is development / test AND
                                                   INSAR_DISCOVERY_DEV_PLACEMENTS is set): simulated development
                                                   placements, labelled — never building markers

A Commerce failure (timeout, unreachable, refused credential, error, malformed) is an EXPLICIT answer: list routes
return ``{"partial": true, "status": "unavailable", "reason": "<code>", "<list>": null}`` — the list is null, never an
empty list standing for "no shops"; single-record routes answer 503 with the reason code. Commerce's own refusals
(404, 409 ward unavailable, 422) are relayed with their code. NO automatic retry. Nothing here joins, ranks or invents
a shop.
"""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status

from PE.weespas.core.config import settings
from PE.weespas.services import building_reference_service, commerce_discovery_client as cdc, entitlement_service
from PE.weespas.services.auth_service import TelemetryPrincipal, require_insar_telemetry_principal

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/insar/discovery", tags=["insar"])
RATE_ACTION = "insar_discovery"


def _principal(principal: TelemetryPrincipal = Depends(require_insar_telemetry_principal)) -> TelemetryPrincipal:
    """A decided session, which must be a DEVICE session: the minted Commerce token is bound to its sid + epoch."""
    if not principal.sid:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "A session-bound token is required")
    return principal


def _limit(principal: TelemetryPrincipal) -> None:
    if not entitlement_service.check_rate_limit(
        RATE_ACTION, principal.sub,
        max_hits=settings.shops_on_map_rate_max, window_seconds=settings.shops_on_map_rate_window_s,
    ):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests. Please slow down.")


def _ask(kind: str, principal: TelemetryPrincipal, *, params=None, shop_id: Optional[str] = None,
         list_key: Optional[str] = None, degraded: Optional[dict] = None) -> dict:
    """One upstream request. ``list_key``: a list route — a failure is an explicit partial document with that list
    null; otherwise a failure is 503 with the reason code."""
    try:
        body = cdc.discovery_get(kind, principal.sub, sid=principal.sid, epoch=principal.epoch, params=params,
                                 shop_id=shop_id)
    except cdc.CommerceDiscoveryError as e:
        if e.status in (404, 409, 422):
            raise HTTPException(e.status, e.detail or "refused by Commerce discovery")
        # the reason code only: never a token, an identity, a shop id or a query
        logger.warning("insar discovery %s unavailable: %s", kind, e.reason)
        if list_key is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                                {"code": "discovery-unavailable", "reason": e.reason})
        return {"format": cdc.FORMAT, **(degraded or {}), list_key: None, "partial": True, "status": "unavailable",
                "reason": e.reason}
    body["partial"] = False
    body["status"] = "ok"
    return body


@router.get("/neighbourhoods")
def discovery_neighbourhoods(principal: TelemetryPrincipal = Depends(_principal)) -> dict:
    _limit(principal)
    return _ask("neighbourhoods", principal, list_key="neighbourhoods")


def _filters(**kw) -> list[tuple[str, str]]:
    return [(k, str(v)) for k, v in kw.items() if v is not None and v != ""]


@router.get("/shops")
def discovery_shops(shop_category: Optional[str] = Query(default=None, max_length=40),
                    product_category: Optional[str] = Query(default=None, max_length=40),
                    neighbourhood: Optional[str] = Query(default=None, max_length=40),
                    ward: Optional[str] = Query(default=None, max_length=80),
                    q: Optional[str] = Query(default=None, max_length=200),
                    bbox: Optional[str] = Query(default=None, max_length=120),
                    limit: Optional[int] = Query(default=None, ge=1, le=50),
                    cursor: Optional[str] = Query(default=None, max_length=400),
                    principal: TelemetryPrincipal = Depends(_principal)) -> dict:
    _limit(principal)
    return _ask("shops", principal, list_key="shops", degraded={"next_cursor": None},
                params=_filters(shop_category=shop_category, product_category=product_category,
                                neighbourhood=neighbourhood, ward=ward, q=q, bbox=bbox, limit=limit, cursor=cursor))


@router.get("/products")
def discovery_products(product_category: Optional[str] = Query(default=None, max_length=40),
                       shop_category: Optional[str] = Query(default=None, max_length=40),
                       neighbourhood: Optional[str] = Query(default=None, max_length=40),
                       ward: Optional[str] = Query(default=None, max_length=80),
                       q: Optional[str] = Query(default=None, max_length=200),
                       bbox: Optional[str] = Query(default=None, max_length=120),
                       shop_id: Optional[str] = Query(default=None, max_length=64),
                       limit: Optional[int] = Query(default=None, ge=1, le=50),
                       cursor: Optional[str] = Query(default=None, max_length=400),
                       principal: TelemetryPrincipal = Depends(_principal)) -> dict:
    _limit(principal)
    return _ask("products", principal, list_key="products", degraded={"next_cursor": None},
                params=_filters(product_category=product_category, shop_category=shop_category,
                                neighbourhood=neighbourhood, ward=ward, q=q, bbox=bbox, shop_id=shop_id, limit=limit,
                                cursor=cursor))


@router.get("/buildings")
def discovery_buildings(wsp_id: list[str] = Query(...), principal: TelemetryPrincipal = Depends(_principal)) -> dict:
    """The shop cards of 1 … 50 canonical building identities, grouped by building, as Commerce publishes them.
    A Commerce failure → ``{"buildings": null, "partial": true, "status": "unavailable"}`` (not "no shops")."""
    asked = list(dict.fromkeys(wsp_id))
    if not 1 <= len(asked) <= cdc.BUILDINGS_BATCH_MAX:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"give 1 to {cdc.BUILDINGS_BATCH_MAX} wsp_id values")
    if not all(building_reference_service.is_canonical_wsp_id(w) for w in asked):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "every wsp_id must be a canonical permanent identifier")
    _limit(principal)
    body = _ask("buildings", principal, params=[("wsp_id", w) for w in asked], list_key="buildings",
                degraded={"truncated": False, "building_rule": "linked_by_twin_reference_only"})
    if not body["partial"]:
        # defensive: only buildings that were asked, each card listed under the building it names
        wanted = set(asked)
        body["buildings"] = [
            b for b in body.get("buildings", []) if b.get("wsp_id") in wanted
            and all((c.get("building") or {}).get("wsp_id") == b["wsp_id"] for c in b.get("shops", []))]
    return body


@router.get("/street")
def discovery_street(line: str = Query(..., max_length=1200), width_m: Optional[float] = None,
                     shop_category: Optional[str] = Query(default=None, max_length=40),
                     product_category: Optional[str] = Query(default=None, max_length=40),
                     principal: TelemetryPrincipal = Depends(_principal)) -> dict:
    _limit(principal)
    return _ask("street", principal, list_key="shops", degraded={"truncated": False},
                params=[("line", line)] + _filters(width_m=width_m, shop_category=shop_category,
                                                    product_category=product_category))


@router.get("/shops/{shop_id}")
def discovery_shop(shop_id: str, principal: TelemetryPrincipal = Depends(_principal)) -> dict:
    _limit(principal)
    return _ask("shop", principal, shop_id=shop_id)


@router.get("/compare/{shop_id}")
def discovery_compare(shop_id: str, with_shops: list[str] = Query(default=[], alias="with"),
                      principal: TelemetryPrincipal = Depends(_principal)) -> dict:
    if len(with_shops) > 3:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "compare at most 4 shops")
    _limit(principal)
    return _ask("compare", principal, shop_id=shop_id, params=[("with", s) for s in with_shops])


def dev_placements_enabled() -> bool:
    env = (settings.app_env or "").strip().lower()
    return env in ("development", "test") and bool(settings.insar_discovery_dev_placements)


@router.get("/dev/placements")
def discovery_dev_placements(bbox: str = Query(..., max_length=120),
                             principal: TelemetryPrincipal = Depends(_principal)) -> dict:
    """DEVELOPMENT ONLY — simulated development placements in ``bbox``. 404 in production / unless enabled."""
    if not dev_placements_enabled():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")
    _limit(principal)
    body = _ask("dev_placements", principal, params=[("bbox", bbox)], list_key="placements",
                degraded={"simulated": True, "label": "simulated_development_placement"})
    if not body["partial"]:
        # defensive: only rows labelled as simulated development placements pass
        body["placements"] = [p for p in body.get("placements", []) if p.get("label") == "simulated_development_placement"]
        if body.get("simulated") is not True or body.get("label") != "simulated_development_placement":
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                                {"code": "discovery-unavailable", "reason": cdc.MALFORMED})
    return body
