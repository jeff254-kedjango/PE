"""The InSAR / Twin client's door to Commerce's PUBLIC discovery contract ``pe-commerce-discovery/1`` (M11 / WP-C11).

The Twin workspace holds a Weespas telemetry token, never a Commerce token; these routes ask Commerce on the caller's
behalf (services/commerce_discovery_client.py) and pass Commerce's published answer back unchanged:

    GET /insar/discovery/buildings?wsp_id=…        the shop cards of up to 50 buildings (the map's markers and the
                                                   multi-shop popup) — only shops the twin LINKED to that identity
    GET /insar/discovery/street?line=…&width_m=…    shops along a street centreline traced on the map
    GET /insar/discovery/shops/{shop_id}           one shop card (opening status, fulfilment)
    GET /insar/discovery/compare/{shop_id}?with=…  the shop and up to 3 more, side by side

Telemetry-gated and per-sub rate-limited like /insar/shops/by-buildings. Canonical identities only (422 before any
Commerce call). A Commerce failure is an explicit ``partial`` answer with no cards — never "no shops". Commerce's own
refusals (404, 409 ward unavailable, 422) are relayed with their code. Nothing here joins, ranks or invents a shop.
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


def _limit(principal: TelemetryPrincipal) -> None:
    if not entitlement_service.check_rate_limit(
        "insar_discovery", principal.sub,
        max_hits=settings.shops_on_map_rate_max, window_seconds=settings.shops_on_map_rate_window_s,
    ):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests. Please slow down.")


def _ask(kind: str, principal: TelemetryPrincipal, *, params=None, shop_id: Optional[str] = None,
         degraded: Optional[dict] = None) -> dict:
    try:
        return cdc.discovery_get(kind, principal.sub, "user", params=params, shop_id=shop_id, sid=principal.sid,
                                 epoch=principal.epoch)
    except cdc.CommerceDiscoveryError as e:
        if e.status in (404, 409, 422):
            raise HTTPException(e.status, e.detail or "refused by Commerce discovery")
        logger.warning("insar discovery %s: %s", kind, e)
        if degraded is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Commerce discovery is unavailable")
        return {"format": cdc.FORMAT, **degraded, "partial": True}


@router.get("/buildings")
def discovery_buildings(wsp_id: list[str] = Query(...),
                        principal: TelemetryPrincipal = Depends(require_insar_telemetry_principal)) -> dict:
    """The shop cards of 1 … 50 canonical building identities, grouped by building, as Commerce publishes them.
    A Commerce failure → ``{"buildings": [], "partial": true}`` (incomplete, not "no shops")."""
    asked = list(dict.fromkeys(wsp_id))
    if not 1 <= len(asked) <= cdc.BUILDINGS_BATCH_MAX:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"give 1 to {cdc.BUILDINGS_BATCH_MAX} wsp_id values")
    if not all(building_reference_service.is_canonical_wsp_id(w) for w in asked):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "every wsp_id must be a canonical permanent identifier")
    _limit(principal)
    body = _ask("buildings", principal, params=[("wsp_id", w) for w in asked],
                degraded={"buildings": [], "truncated": False, "building_rule": "linked_by_twin_reference_only"})
    if not body.get("partial"):
        # defensive: only buildings that were asked, each card listed under the building it names
        wanted = set(asked)
        body["buildings"] = [b for b in body.get("buildings", []) if isinstance(b, dict) and b.get("wsp_id") in wanted
                             and all(isinstance(c, dict) and (c.get("building") or {}).get("wsp_id") == b["wsp_id"]
                                     for c in b.get("shops", []))]
        body["partial"] = False
    return body


@router.get("/street")
def discovery_street(line: str = Query(..., max_length=1200), width_m: Optional[float] = None,
                     shop_category: Optional[str] = Query(default=None, max_length=40),
                     product_category: Optional[str] = Query(default=None, max_length=40),
                     principal: TelemetryPrincipal = Depends(require_insar_telemetry_principal)) -> dict:
    _limit(principal)
    params = [("line", line)] + [(k, str(v)) for k, v in (("width_m", width_m), ("shop_category", shop_category),
                                                          ("product_category", product_category)) if v is not None]
    return _ask("street", principal, params=params, degraded={"shops": [], "truncated": False})


@router.get("/shops/{shop_id}")
def discovery_shop(shop_id: str, principal: TelemetryPrincipal = Depends(require_insar_telemetry_principal)) -> dict:
    _limit(principal)
    return _ask("shop", principal, shop_id=shop_id)


@router.get("/compare/{shop_id}")
def discovery_compare(shop_id: str, with_shops: list[str] = Query(default=[], alias="with"),
                      principal: TelemetryPrincipal = Depends(require_insar_telemetry_principal)) -> dict:
    if len(with_shops) > 3:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "compare at most 4 shops")
    _limit(principal)
    return _ask("compare", principal, shop_id=shop_id, params=[("with", s) for s in with_shops])
