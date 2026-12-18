"""The InSAR / Twin client's door to Commerce's PUBLIC discovery contract ``pe-commerce-discovery/1`` (M11 / WP-C11).

The Twin workspace holds a Weespas telemetry token, never a Commerce token. Each route here: the session authority
decides the caller's session NOW (require_insar_telemetry_principal — current, not revoked, current epoch; a token
without a device session is refused), a per-user rate limit, then ONE server-to-server request to Commerce with a
short-lived, ``read:feed``-only Commerce token bound to the caller's sub + sid + epoch, minted and spent inside
services/commerce_discovery_client.py (it never reaches the browser, a response, a URL or a log), and Commerce's
answer filtered through the contract's allow-list:

    GET /insar/discovery/neighbourhoods            neighbourhood filter values (NOT wards; ward filter unavailable)
    GET /insar/discovery/shops?…                   shop cards: shop_category, product_category, neighbourhood, q, bbox
    GET /insar/discovery/products?…                product cards: the same filters, one shop's catalogue (shop_id), or
                                                   exactly some products (id=…&id=…: a product comparison)
    GET /insar/discovery/buildings?wsp_id=…        the shop cards of up to 50 buildings (markers + multi-shop popup) —
                                                   only shops the twin LINKED to that identity
    GET /insar/discovery/street?line=…&width_m=…    shops along a street centreline traced on the map
    GET /insar/discovery/shops/{shop_id}           one shop card (opening status, fulfilment)
    GET /insar/discovery/compare/{shop_id}?with=…  the shop and up to 3 more, side by side
    GET /insar/discovery/dev/placements?bbox=…     DEVELOPMENT ONLY (404 unless APP_ENV is development / test AND
                                                   INSAR_DISCOVERY_DEV_PLACEMENTS is set): simulated development
                                                   placements, labelled — never building markers

IDENTITY VERIFICATION (2026-12-17, server-enforced). ``/buildings`` passes a building's shops on ONLY when the
authoritative Twin registry confirms the identity for THIS request (services/twin_identity_client.py: canonical,
active and permanent, validity current, exactly one current identity, admission record present, origin on the
environment's explicit allowlist, the twin's own ``discovery_eligibility`` verdict). Each passed building carries
``identity: {"state": "eligible", "development_data": bool, "origin_class": str}``; every other building with shops is
listed in ``withheld: [{"wsp_id", "state": "ineligible" | "unverified", "reason", "shops": n}]`` WITHOUT its cards. A
twin timeout / outage / malformed answer / unconfigured twin is ``unverified`` — fail closed, never an association.
The SAME rule holds for every card of every other route (shops, products' shops, street, one shop, comparison): a
card keeps its ``building`` only when the registry confirmed that identity (``building_identity: {"state":
"eligible", "development_data": bool}``); otherwise ``building`` is null and ``building_identity`` is ``{"state":
"ineligible" | "unverified", "reason"}`` — the shop stays discoverable, the association is withheld. Verdicts for
these list routes are cached per SESSION (sub + sid + epoch) for 30 s; the marker route always asks afresh.

THE TWO TAPS (APP_ENV — Weespas' existing setting). Development / test: development identities pass, flagged
``development_data: true``, and development-generated shops and products pass with their ``provenance`` intact (the
allow-list keeps it). Production: a development identity is refused, and any card or product whose
``provenance.development_data`` is not exactly ``false`` (true, unknown or absent) is dropped here as well — whatever
Commerce or a flag says (``withheld_development`` counts them).

    GET /trade/discovery/identities?wsp_id=…       (the Weespas trade app, ordinary Weespas session) the same verdicts
                                                   for up to 50 identities: ``pe-twin-identity-verdicts/1``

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
from PE.weespas.models.user import User
from PE.weespas.services import building_reference_service, commerce_discovery_client as cdc, entitlement_service
from PE.weespas.services import twin_identity_client as tic
from PE.weespas.services.auth_service import (
    TelemetryPrincipal, current_sid, get_current_user, require_insar_telemetry_principal,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/insar/discovery", tags=["insar"])
# the Weespas trade app's identity question (ordinary Weespas session; wired next to the door in main.py)
trade_router = APIRouter(prefix="/trade/discovery", tags=["commerce"])
RATE_ACTION = "insar_discovery"
PRODUCT_IDS_MAX = 50
PROVENANCE_BASIS = "synthetic_provenance"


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


# ----------------------------- synthetic provenance: pass it on (development) / exclude (production) -----------------

def _development_flag(record) -> object:
    """``True`` / ``False`` as Commerce said it; ``None`` when unknown or absent (never read as genuine)."""
    prov = record.get("provenance") if isinstance(record, dict) else None
    flag = prov.get("development_data") if isinstance(prov, dict) else None
    return flag if isinstance(flag, bool) else None


def _genuine(record, *, product: bool = False) -> bool:
    if _development_flag(record) is not False:
        return False
    return _development_flag(record.get("shop")) is False if product else True


def _label(record, *, product: bool = False) -> None:
    """Every card leaves with an explicit provenance object (unknown stays unknown)."""
    if isinstance(record, dict):
        record["provenance"] = {"development_data": _development_flag(record), "basis": PROVENANCE_BASIS}
        if product:
            _label(record.get("shop"))


def apply_tap(records, *, product: bool = False) -> tuple[list, int]:
    """(records to pass on, how many were withheld). PRODUCTION: only records positively marked not development data
    (for a product: it AND its shop). DEVELOPMENT / TEST: every record, each with its provenance."""
    records = [r for r in (records or []) if isinstance(r, dict)]
    kept = [r for r in records if _genuine(r, product=product)] if tic.production() else records
    for r in kept:
        _label(r, product=product)
    return kept, len(records) - len(kept)


def _stamp(card: dict, v: dict) -> None:
    """A card keeps ``building`` ONLY for an identity the registry confirmed; otherwise the association is removed and
    ``building_identity`` says why (withheld / unverified) — the shop itself stays discoverable."""
    if v.get("state") == tic.ELIGIBLE and isinstance(v.get("development_data"), bool):
        card["building_identity"] = {"state": tic.ELIGIBLE, "development_data": v["development_data"]}
    else:
        card["building"] = None
        card["building_identity"] = {
            "state": tic.UNVERIFIED if v.get("state") == tic.UNVERIFIED else tic.INELIGIBLE,
            "reason": str(v.get("reason") or "error")[:60]}


def verify_card_buildings(cards: list, principal) -> None:
    """Every card of a list / profile / comparison answer that names a building: the identity is confirmed at the
    Twin registry (session-cached verdicts, at most MAX_IDENTITIES distinct identities per answer — any beyond that
    are withheld as not checked) before the card may say so. In place. Fail closed."""
    named = [c for c in cards if isinstance(c, dict) and isinstance(c.get("building"), dict)]
    for c in cards:
        if isinstance(c, dict) and c not in named:
            c.pop("building_identity", None)                 # never taken from upstream
    if not named:
        return
    ids = list(dict.fromkeys(str(c["building"].get("wsp_id")) for c in named))
    canonical = [w for w in ids if tic.is_canonical_building(w)][:tic.MAX_IDENTITIES]
    verdicts = tic.verify_identities(canonical, principal.sub, sid=principal.sid, epoch=principal.epoch, cached=True,
                                     deadline_s=tic.LIST_DEADLINE_S) if canonical else {}
    for c in named:
        w = str(c["building"].get("wsp_id"))
        v = verdicts.get(w) or tic.verdict(w, tic.INELIGIBLE if not tic.is_canonical_building(w) else tic.UNVERIFIED,
                                           "not-canonical" if not tic.is_canonical_building(w) else "not-checked")
        _stamp(c, v)


def _tap_list(body: dict, key: str, principal, *, product: bool = False) -> dict:
    if not body.get("partial"):
        body[key], body["withheld_development"] = apply_tap(body.get(key), product=product)
        verify_card_buildings([r.get("shop") for r in body[key]] if product else body[key], principal)
        body["environment"] = tic.environment()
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
    return _tap_list(_ask("shops", principal, list_key="shops", degraded={"next_cursor": None},
                          params=_filters(shop_category=shop_category, product_category=product_category,
                                          neighbourhood=neighbourhood, ward=ward, q=q, bbox=bbox, limit=limit,
                                          cursor=cursor)), "shops", principal)


@router.get("/products")
def discovery_products(product_category: Optional[str] = Query(default=None, max_length=40),
                       shop_category: Optional[str] = Query(default=None, max_length=40),
                       neighbourhood: Optional[str] = Query(default=None, max_length=40),
                       ward: Optional[str] = Query(default=None, max_length=80),
                       q: Optional[str] = Query(default=None, max_length=200),
                       bbox: Optional[str] = Query(default=None, max_length=120),
                       shop_id: Optional[str] = Query(default=None, max_length=64),
                       product_ids: Optional[list[str]] = Query(default=None, alias="id"),
                       limit: Optional[int] = Query(default=None, ge=1, le=50),
                       cursor: Optional[str] = Query(default=None, max_length=400),
                       principal: TelemetryPrincipal = Depends(_principal)) -> dict:
    """``id`` (repeatable, 1 … 50, each ≤ 64 characters): exactly those products — a product comparison."""
    ids = list(dict.fromkeys(product_ids or []))
    if len(ids) > PRODUCT_IDS_MAX or any(not i or len(i) > 64 for i in ids):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"give at most {PRODUCT_IDS_MAX} product ids")
    _limit(principal)
    return _tap_list(_ask("products", principal, list_key="products", degraded={"next_cursor": None},
                          params=_filters(product_category=product_category, shop_category=shop_category,
                                          neighbourhood=neighbourhood, ward=ward, q=q, bbox=bbox, shop_id=shop_id,
                                          limit=limit, cursor=cursor) + [("id", i) for i in ids]),
                     "products", principal, product=True)


@router.get("/buildings")
def discovery_buildings(wsp_id: list[str] = Query(...), principal: TelemetryPrincipal = Depends(_principal)) -> dict:
    """The shop cards of 1 … 50 canonical building identities, grouped by building, as Commerce publishes them — for
    the buildings whose identity the Twin registry confirms NOW (``identity``); the others are ``withheld`` without
    their cards. A Commerce failure → ``{"buildings": null, "partial": true, "status": "unavailable"}`` (not "no
    shops")."""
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
        listed = [
            b for b in body.get("buildings", []) if b.get("wsp_id") in wanted
            and all((c.get("building") or {}).get("wsp_id") == b["wsp_id"] for c in b.get("shops", []))]
        # the tap first (production: development-generated shops are gone before any identity is asked) …
        dropped = 0
        for b in listed:
            b["shops"], n = apply_tap(b.get("shops"))
            dropped += n
        listed = [b for b in listed if b["shops"]]
        # … then the identity of every building that still has shops, at the authoritative registry (fail closed)
        verdicts = tic.verify_identities([b["wsp_id"] for b in listed], principal.sub, sid=principal.sid,
                                         epoch=principal.epoch) if listed else {}
        passed, withheld = [], []
        for b in listed:
            v = verdicts.get(b["wsp_id"]) or tic.verdict(b["wsp_id"], tic.UNVERIFIED, "error")
            if v.get("state") == tic.ELIGIBLE and isinstance(v.get("development_data"), bool):
                b["identity"] = {"state": tic.ELIGIBLE, "development_data": v["development_data"],
                                 "origin_class": v.get("origin_class")}
                for c in b["shops"]:
                    _stamp(c, v)
                passed.append(b)
            else:
                state = tic.UNVERIFIED if v.get("state") == tic.UNVERIFIED else tic.INELIGIBLE
                withheld.append({"wsp_id": b["wsp_id"], "state": state, "reason": str(v.get("reason") or "error")[:60],
                                 "shops": len(b["shops"])})
        body["buildings"], body["withheld"] = passed, withheld
        body["withheld_development"] = dropped
        body["environment"] = tic.environment()
        body["identity_check"] = tic.ELIGIBILITY_CONTRACT
    return body


@router.get("/street")
def discovery_street(line: str = Query(..., max_length=1200), width_m: Optional[float] = None,
                     shop_category: Optional[str] = Query(default=None, max_length=40),
                     product_category: Optional[str] = Query(default=None, max_length=40),
                     principal: TelemetryPrincipal = Depends(_principal)) -> dict:
    _limit(principal)
    return _tap_list(_ask("street", principal, list_key="shops", degraded={"truncated": False},
                          params=[("line", line)] + _filters(width_m=width_m, shop_category=shop_category,
                                                              product_category=product_category)), "shops", principal)


@router.get("/shops/{shop_id}")
def discovery_shop(shop_id: str, principal: TelemetryPrincipal = Depends(_principal)) -> dict:
    _limit(principal)
    body = _ask("shop", principal, shop_id=shop_id)
    kept, dropped = apply_tap([body.get("shop")])
    if dropped or not kept:                    # production: a development-generated shop is not discoverable
        raise HTTPException(status.HTTP_404_NOT_FOUND, {"code": "not-found"})
    verify_card_buildings(kept, principal)
    body["environment"] = tic.environment()
    return body


@router.get("/compare/{shop_id}")
def discovery_compare(shop_id: str, with_shops: list[str] = Query(default=[], alias="with"),
                      principal: TelemetryPrincipal = Depends(_principal)) -> dict:
    if len(with_shops) > 3:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "compare at most 4 shops")
    _limit(principal)
    body = _ask("compare", principal, shop_id=shop_id, params=[("with", s) for s in with_shops])
    body["shops"], dropped = apply_tap(body.get("shops"))
    if dropped:                                # no partial comparison (as Commerce: any undiscoverable shop → 404)
        raise HTTPException(status.HTTP_404_NOT_FOUND, {"code": "not-found"})
    verify_card_buildings(body["shops"], principal)
    body["environment"] = tic.environment()
    return body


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


# ----------------------------- the trade app's identity question -----------------------------

def _user_limit(user_id: str) -> None:
    if not entitlement_service.check_rate_limit(
        RATE_ACTION, user_id, max_hits=settings.shops_on_map_rate_max, window_seconds=settings.shops_on_map_rate_window_s,
    ):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests. Please slow down.")


@trade_router.get("/identities")
def trade_discovery_identities(wsp_id: list[str] = Query(...), user: User = Depends(get_current_user)) -> dict:
    """For /trade/discover: may these building identities carry shops NOW? The same server-side verification as the
    Twin's door (services/twin_identity_client.py), for 1 … 50 canonical identities. A card of the trade app says a
    shop is in a building of the 3D city ONLY for a verdict ``eligible`` — ``ineligible`` and ``unverified`` are
    withheld (fail closed). A device session is required (the minted twin token is bound to it)."""
    asked = list(dict.fromkeys(wsp_id))
    if not 1 <= len(asked) <= tic.MAX_IDENTITIES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"give 1 to {tic.MAX_IDENTITIES} wsp_id values")
    if not all(tic.is_canonical_building(w) for w in asked):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "every wsp_id must be a canonical permanent building identifier")
    sid = current_sid(user)
    if not sid:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "A session-bound token is required")
    _user_limit(str(user.id))
    verdicts = tic.verify_identities(asked, str(user.id), sid=sid, epoch=int(user.auth_epoch or 0))
    out = []
    for w in asked:
        v = verdicts.get(w) or tic.verdict(w, tic.UNVERIFIED, "error")
        ok_ = v.get("state") == tic.ELIGIBLE and isinstance(v.get("development_data"), bool)
        out.append({"wsp_id": w, "state": tic.ELIGIBLE if ok_ else (tic.UNVERIFIED if v.get("state") == tic.UNVERIFIED else tic.INELIGIBLE),
                    "reason": str(v.get("reason") or "error")[:60],
                    "development_data": v.get("development_data") if isinstance(v.get("development_data"), bool) else None})
    return {"format": tic.FORMAT, "environment": tic.environment(), "identity_check": tic.ELIGIBILITY_CONTRACT,
            "identities": out}
