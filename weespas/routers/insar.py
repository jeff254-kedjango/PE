"""InSAR deep-link session endpoint (the identity half of the InSAR↔Weespas bridge).

The InSAR risk-map SPA is stateless — no login, no session, no identity (work_flow.md
§9.1). To meter commercial usage of it WITHOUT bolting auth onto InSAR, Weespas mints a
short-lived telemetry-scoped token here and hands it to the InSAR frontend on deep-link.
InSAR replays that token on POST /insar-telemetry/event; the scorer then sees building
views / exports under the right user_id (commercial_model.md §7, work_flow.md §9.4).

This endpoint is the ONE place the token is created, and only ever for the caller
themselves (get_current_user). Anonymous callers never reach here — individuals are free
anyway, so telemetry simply stays off for them (the Weespas frontend opens InSAR plain).
"""
from __future__ import annotations

import logging
import time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from redis.exceptions import RedisError
from sqlalchemy.orm import Session

from PE.weespas.core.config import settings
from PE.weespas.core.database import get_db
from PE.weespas.models.user import User, UserRole
from PE.weespas.models.insar_link import BuildingLink, BuildingLinkCandidate
from PE.weespas.services import commerce_read_client, contact_service, entitlement_service, insar_resolver
from PE.weespas.services import building_reference_service, event_bus, structural_flag_service
from PE.weespas.services.auth_service import (
    TelemetryPrincipal,
    create_insar_telemetry_token,
    current_sid,
    get_current_user,
    get_current_user_optional,
    require_insar_telemetry_principal,
    require_insar_telemetry_token,
    telemetry_token_still_valid,
    verify_property_ownership,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/insar", tags=["insar"])


class InsarSession(BaseModel):
    token: str
    insar_url: str
    aoi_code: Optional[str] = None
    building_id: Optional[int] = None


class InsarAccess(BaseModel):
    ok: bool = True


class ListingRisk(BaseModel):
    """The honest coverage badge for a listing (work_flow.md §9.3 Option B).

    `coverage` is one of monitored / needs_confirmation / monitored_land / not_monitored
    / unavailable — the cardinal rule is that 'unknown' or 'outside coverage' is NEVER
    reported as 'safe'. When monitored, `danger_level` (0=STABLE … 4=CRITICAL) +
    `match_confidence` travel with it. When `provisional` is True (needs_confirmation),
    `danger_level` is the WORST-case tier among the candidate buildings — a conservative
    placeholder shown until the owner taps the right building, never a confirmed reading.
    """
    coverage: str
    danger_level: Optional[int] = None
    aoi_code: Optional[str] = None
    # The resolved InSAR building id (when monitored). Lets a certifier's flag-entry
    # UI target the exact building behind a listing without hand-typing the id. Not
    # sensitive — it's an opaque footprint index, already public on the InSAR map.
    insar_building_id: Optional[int] = None
    match_method: Optional[str] = None
    match_confidence: Optional[float] = None
    # True ⇒ danger_level is a worst-case placeholder for an unconfirmed clustered pin.
    provisional: bool = False
    # How many candidate buildings the pin could be (drives the "confirm" prompt).
    candidate_count: Optional[int] = None


@router.get("/verify", response_model=InsarAccess)
def verify(_sub: str = Depends(require_insar_telemetry_token)) -> InsarAccess:
    """Gatekeeper for the InSAR map UI.

    InSAR is now free-but-login-required (commercial_model.md): no anonymous access.
    The stateless InSAR SPA calls this on load with the telemetry-scoped token it was
    handed on deep-link; a VALID, unexpired, correctly-scoped token returns 200 and the
    map renders. Anything else — no token, a forged/expired token, or a normal access
    token (rejected by the dep because it lacks the telemetry scope) — yields 401, and
    InSAR bounces the visitor to the Weespas login.

    O(1): the dep only verifies the JWT signature + scope, no DB load. This gates the
    map UI, not the public read API (backend/app/main.py is intentionally untouched).
    """
    return InsarAccess(ok=True)


def _resolve_listing(db: Session, listing_id: str) -> tuple[Optional[str], Optional[int]]:
    """Map a listing to its InSAR (aoi, building) for the fly-to deep-link.

    O(1) hot path: read the persisted BuildingLink first (indexed on listing_id —
    most viewed listings were already linked in P4a). Only on a miss do we fall back
    to a live spatial resolve, which also persists the link for next time. A listing
    outside coverage / with no address simply yields (None, None) → nav-level link.
    """
    link = (
        db.query(BuildingLink)
        .filter(BuildingLink.listing_id == listing_id)
        .first()
    )
    if link is not None:
        return link.aoi_code, int(link.insar_building_id)

    # Lazy fallback: resolve from the listing's address coordinates if we have them.
    from PE.weespas.models.property import Property  # local import avoids a cycle

    prop = db.query(Property).filter(Property.id == listing_id).first()
    if prop is None or prop.address is None:
        return None, None
    try:
        category_slug = prop.category.slug if prop.category is not None else None
        result = insar_resolver.resolve_and_link(
            db,
            listing_id=listing_id,
            lat=float(prop.address.latitude),
            lon=float(prop.address.longitude),
            category=category_slug, title=prop.title, description=prop.description,
            size_numeric=prop.size_numeric,
        )
    except Exception as exc:  # resolver is best-effort; never fail the deep-link
        logger.warning("insar resolve failed for listing %s: %s", listing_id, exc)
        return None, None
    if result.coverage == insar_resolver.COVERAGE_MONITORED:
        return result.aoi_code, result.insar_building_id
    return None, None


@router.get("/session-token", response_model=InsarSession)
def session_token(
    listing_id: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> InsarSession:
    """Mint a telemetry-scoped token + the InSAR deep-link for the signed-in user.

    With `listing_id`, resolves the listing→building so InSAR can fly to it
    ("View on risk map"); without it, returns a nav-level link ("Risk Map").
    """
    role_value = user.role.value if isinstance(user.role, UserRole) else (user.role or "user")
    # Bound to the caller's device session and epoch; InSAR (and Weespas' own telemetry routes)
    # ask the session authority about them on every request — see routers/commerce.py.
    token = create_insar_telemetry_token(user.id, role_value, user.auth_epoch or 0, current_sid(user))

    aoi_code: Optional[str] = None
    building_id: Optional[int] = None
    if listing_id:
        aoi_code, building_id = _resolve_listing(db, listing_id)

    return InsarSession(
        token=token,
        insar_url=settings.insar_public_url,
        aoi_code=aoi_code,
        building_id=building_id,
    )


@router.get("/listing/{listing_id}/risk", response_model=ListingRisk)
def listing_risk(
    listing_id: str,
    db: Session = Depends(get_db),
    _user: Optional[User] = Depends(get_current_user_optional),
) -> ListingRisk:
    """The listing's InSAR coverage badge (work_flow.md §9.8 #3a / §9.3 Option B).

    Public-read (the coarse coverage/tier of a public listing is not sensitive — it
    mirrors 'free for individuals'; fine-grained per-building diagnostics stay gated).
    Optional auth only so a signed-in caller is attributable, never required.

    Hot path is O(1): read the persisted BuildingLink (indexed on listing_id), then a
    single indexed tier lookup for the CURRENT danger level (the link is stable but the
    tier is re-scored on every rebuild, so it must be read live — never cached stale).
    On a link miss, fall back ONCE to a spatial resolve that also persists the link for
    next time. Any failure degrades to 'unavailable' — NEVER to 'safe' (the §9.7 rule).
    """
    link = (
        db.query(BuildingLink)
        .filter(BuildingLink.listing_id == listing_id)
        .first()
    )
    try:
        if link is not None:
            result = insar_resolver.tier_for_building(
                link.aoi_code, int(link.insar_building_id)
            )
            # Confidence is a property of how the link was made, not of the tier read;
            # carry the stored link confidence through so a 'nearest' match stays honest.
            return ListingRisk(
                coverage=result.coverage,
                danger_level=result.danger_level,
                aoi_code=result.aoi_code,
                insar_building_id=int(link.insar_building_id),
                match_method=link.match_method,
                match_confidence=link.match_confidence,
            )

        # No authoritative link. A clustered (ambiguous) pin leaves a candidate set but no
        # link — surface its conservative worst-case tier as PROVISIONAL (read live), so the
        # listing is never under-stated while it waits to be confirmed.
        prov = insar_resolver.provisional_tier_for_candidates(db, listing_id)
        if prov.coverage == insar_resolver.COVERAGE_NEEDS_CONFIRMATION:
            return ListingRisk(
                coverage=prov.coverage,
                danger_level=prov.danger_level,
                provisional=True,
                candidate_count=prov.candidate_count,
            )

        # No link and no candidates yet — resolve from the address coordinates (persisting
        # the link/candidate set for next time), passing attributes for disambiguation.
        from PE.weespas.models.property import Property  # local import avoids a cycle

        prop = db.query(Property).filter(Property.id == listing_id).first()
        if prop is None or prop.address is None:
            return ListingRisk(coverage=insar_resolver.COVERAGE_NOT_MONITORED)
        category_slug = prop.category.slug if prop.category is not None else None
        result = insar_resolver.resolve_and_link(
            db,
            listing_id=listing_id,
            lat=float(prop.address.latitude),
            lon=float(prop.address.longitude),
            category=category_slug, title=prop.title, description=prop.description,
            size_numeric=prop.size_numeric,
        )
        return ListingRisk(
            coverage=result.coverage,
            danger_level=result.danger_level,
            aoi_code=result.aoi_code,
            insar_building_id=result.insar_building_id,
            match_method=result.match_method,
            match_confidence=result.match_confidence,
            provisional=result.provisional,
            candidate_count=result.candidate_count,
        )
    except Exception as exc:  # resolver is best-effort; a failure is 'unavailable', not 'safe'
        logger.warning("listing risk resolve failed for %s: %s", listing_id, exc)
        return ListingRisk(coverage=insar_resolver.COVERAGE_UNAVAILABLE)


# Cap the batch so a caller can't ask for an unbounded IN(...) — one screen of
# listings is well under this.
_CONFIRMED_BATCH_MAX = 200


class ConfirmedRequest(BaseModel):
    listing_ids: list[str] = Field(default_factory=list, max_length=_CONFIRMED_BATCH_MAX)


class ConfirmedResponse(BaseModel):
    # listing_id -> True iff its building has a recorded on-the-ground assessment.
    confirmed: dict[str, bool]


@router.post("/listings/confirmed", response_model=ConfirmedResponse)
def listings_confirmed(
    body: ConfirmedRequest,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> ConfirmedResponse:
    """Batch "is this listing's building ground-confirmed?" — one query for a whole page
    of listings (no N+1), for the ✅ shield on the agent's listing cards.

    Auth-gated. Returns ONLY a boolean per listing ("a human has assessed this
    building"), never the flag's content/source/state — so it stays clear of the
    sensitive unsafe-flag↔listing join (work_flow.md §4.2/§9.7). Every requested id is
    present in the response (False when not confirmed), so the caller needs no
    reconciliation.
    """
    ids = body.listing_ids[:_CONFIRMED_BATCH_MAX]
    confirmed = structural_flag_service.confirmed_listing_ids(db, ids)
    return ConfirmedResponse(confirmed={lid: (lid in confirmed) for lid in ids})


# --------------------------------------------------------------- shops on the InSAR map (§8.1a)
# The marquee "the map IS the proof of proximity" feature: which building footprints in an AOI
# are commerce shops, so the stateless InSAR SPA can pin them (and glow a confirmed one). The
# InSAR FE has NO commerce token — it holds only this telemetry-scoped token — so weespas
# AGGREGATES: it owns the BuildingLink spine (property_uuid ↔ insar_building_id) and the
# StructuralFlag "second sensor", and mints a short-lived read:feed commerce token S2S to fetch
# the shop display-meta. A shop's raw coordinates NEVER cross here (S6): the footprint the client
# already renders IS the location, so the response carries only building_id + non-PII shop meta.


class ShopOnMap(BaseModel):
    """One shop pinned to a building the InSAR bundle already contains. ``insar_building_id`` is
    the bundle key the FE looks up (O(1)); no lat/lng — the footprint is the location."""
    property_uuid: str
    insar_building_id: int
    shop_id: str
    name: str
    category: Optional[str] = None
    # PER-BUILDING ground-confirmed provenance (a recorded structural assessment exists). This is
    # provenance, NOT a safety claim — same honest meaning as the listing-card shield.
    confirmed: bool = False
    # No `wsp_id` here, by design (M5.2 Workstream 2): a pin already names the stitched LISTING
    # (property_uuid). A kept pin's shop identity equals the listing's, so returning it would
    # publish which permanent building a listing is in — private to the listing's owner.


class ShopsOnMapResponse(BaseModel):
    aoi_code: str
    shops: list[ShopOnMap] = Field(default_factory=list)
    # True when the commerce read could not be completed (unreachable/slow/inert-bridge) and the
    # shop layer is therefore INCOMPLETE. The map still renders (never goes dark on a commerce
    # hiccup — a subsidence tool must not); the FE can surface a subtle "shops unavailable" hint.
    partial: bool = False
    # Additive (M5.2 Workstream 2): how many shop pins were WITHHELD because the shop's permanent
    # building identity and the stitched listing's are both known and differ — the property stitch
    # would have placed the shop on a building the twin says it is not in. A count only.
    identity_conflicts: int = 0


@router.get("/shops/near", response_model=ShopsOnMapResponse)
def shops_near(
    aoi: str = Query(..., min_length=1, max_length=64),
    db: Session = Depends(get_db),
    principal: TelemetryPrincipal = Depends(require_insar_telemetry_principal),
) -> ShopsOnMapResponse:
    """Which building footprints in ``aoi`` are shops (§8.1a). Telemetry-scoped: the same gate as
    /insar/verify — a normal access token (no telemetry scope) is 401, so this is reachable only
    by the InSAR SPA's own token.

    Pipeline (all bounded/indexed): (1) the AOI's BuildingLinks → (property_uuid, building_id)
    pairs, hard-capped; (2) S2S read:feed call to commerce for which of those property_uuids are
    shops; (3) per-building confirmed set from StructuralFlag. Coordinates never leave commerce.

    Graceful degradation (decided in the plan): if the commerce read fails, return the shops list
    EMPTY with ``partial=true`` and log it — the map renders exactly as today rather than erroring.

    Permanent building identity (M5.2 Workstream 2): when BOTH the SHOP's ``wsp_id`` per commerce
    and the stitched listing's own established
    identity (local status ``linked``, listing active) are known and they DIFFER, the pin is
    withheld and counted in ``identity_conflicts`` — a shop is not placed on a building the twin
    says it is not in. When either is unknown the behaviour is exactly as before. Both identities
    are only compared here: no ``wsp_id`` is returned by this route (a pin names its listing, so
    one would say which building that listing is in) and none is logged."""
    _sub = principal.sub
    # Per-sub throttle: each call fans out one bounded S2S read into commerce, so cap how fast a
    # single signed-in account can drive it (SECURITY.md §3/§9 posture on the weespas plane). O(1),
    # fail-open on a Redis error — auth already gated us; a Redis blip must not blind the risk map.
    if not entitlement_service.check_rate_limit(
        "shops_on_map", _sub,
        max_hits=settings.shops_on_map_rate_max,
        window_seconds=settings.shops_on_map_rate_window_s,
    ):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests. Please slow down.")
    links = structural_flag_service.aoi_building_links(
        db, aoi, cap=settings.commerce_shops_aoi_link_cap
    )
    if not links:
        # No linked buildings in this AOI — nothing to pin, no commerce call.
        return ShopsOnMapResponse(aoi_code=aoi, shops=[], partial=False)

    # property_uuid may map to several buildings and vice-versa; keep the full pairing so a
    # shop on a shared/duplicated footprint is not lost. Batch de-dup for the commerce call.
    property_uuids = list(dict.fromkeys(lid for lid, _bid in links))

    try:
        # Least-privilege S2S: role "user" — a read:feed call needs no elevated role, and the
        # telemetry token intentionally carries no role we should trust for authorization.
        raw_shops = commerce_read_client.shops_by_property(
            _sub, "user", property_uuids, sid=principal.sid, epoch=principal.epoch)
    except commerce_read_client.CommerceReadError as e:
        # Degrade, don't fail: the map is a life-safety surface and must not go dark because
        # commerce is slow/down/inert. Log for the telemetry; return no pins + partial flag.
        logger.warning("shops-on-map commerce read failed for aoi=%s: %s", aoi, e)
        return ShopsOnMapResponse(aoi_code=aoi, shops=[], partial=True)

    # Index the shop meta by property_uuid (one uuid → possibly several shops).
    shops_by_uuid: dict[str, list[dict]] = {}
    for s in raw_shops:
        puid = s.get("property_uuid")
        if isinstance(puid, str):
            shops_by_uuid.setdefault(puid, []).append(s)
    if not shops_by_uuid:
        # Linked buildings exist but none are shops — a complete, empty-of-shops answer.
        return ShopsOnMapResponse(aoi_code=aoi, shops=[], partial=False)

    # Per-building confirmed provenance — only for buildings that actually carry a shop.
    building_ids = [bid for lid, bid in links if lid in shops_by_uuid]
    confirmed = structural_flag_service.confirmed_building_ids(db, aoi, building_ids)

    # The stitched listings' own established identities (linked + active), for the guard below.
    # ONE indexed query, bounded by the link cap; compared server-side only, never serialized.
    listing_wsp = building_reference_service.linked_wsp_ids(db, shops_by_uuid.keys())

    pins: list[ShopOnMap] = []
    identity_conflicts = 0
    for listing_id, building_id in links:
        for s in shops_by_uuid.get(listing_id, ()):  # 0..n shops on this footprint
            shop_id = s.get("shop_id")
            name = s.get("name")
            if not isinstance(shop_id, str) or not isinstance(name, str):
                continue  # skip a malformed row rather than emit a broken pin
            # Absent (a commerce that predates it), null or malformed ⇒ unknown.
            shop_wsp = s.get("wsp_id")
            if not building_reference_service.is_canonical_wsp_id(shop_wsp):
                shop_wsp = None
            known = listing_wsp.get(listing_id)
            if shop_wsp is not None and known is not None and shop_wsp != known:
                # Both identities are established and name DIFFERENT buildings: the stitch is
                # wrong for this shop — withhold the pin rather than place it on that building.
                identity_conflicts += 1
                continue
            pins.append(ShopOnMap(
                property_uuid=listing_id,
                insar_building_id=building_id,
                shop_id=shop_id,
                name=name,
                category=s.get("category"),
                confirmed=building_id in confirmed,
            ))
    return ShopsOnMapResponse(aoi_code=aoi, shops=pins, partial=False,
                              identity_conflicts=identity_conflicts)


# ----------------------------------------------- shops by permanent building identity (M5.2 WS2)
# "Which shops are in THIS building?" keyed by the twin's permanent identity (`wsp_id`) instead of
# the property stitch. A reference is one of: the `wsp_id` itself, a listing (its owner only), or a
# shop. The answer is the same whichever way the building is named — and there is NO fallback: a
# reference that does not resolve to an established building returns no shops. Never by proximity,
# never by AOI, never by the property stitch: services are not shown for a building that was not
# established.


class ShopInBuilding(BaseModel):
    shop_id: str
    name: str
    category: Optional[str] = None
    wsp_id: str
    # M7 (WP-C7): the business the shop belongs to. Shops of one building are separate items; sharing
    # the building says nothing about sharing a business — only this identifier does. Commerce's own
    # identifier, passed through; no private business record (registration reference, owner) exists
    # in commerce's answer or here.
    business_id: Optional[str] = None
    # Where in the building the shop is, as its owner published it (commerce; all optional).
    floor: Optional[str] = None
    unit: Optional[str] = None
    shop_number: Optional[str] = None
    entrance: Optional[str] = None
    wayfinding: Optional[str] = None


class BuildingReference(BaseModel):
    kind: str            # "wsp_id" | "listing" | "shop"
    id: str


class ShopsByBuildingResponse(BaseModel):
    reference: BuildingReference
    # resolved | unresolved | ambiguous | conflict | invalid | unchecked. Only "resolved" (a
    # linked, canonical wsp_id) carries shops.
    resolution: str
    wsp_id: Optional[str] = None
    shops: list[ShopInBuilding] = Field(default_factory=list)
    # True when a commerce read could not be completed and the answer is therefore INCOMPLETE
    # (same degrade convention as ShopsOnMapResponse.partial).
    partial: bool = False


# What commerce's shop status (GET /shops/{id}/building) means in this route's vocabulary.
_SHOP_STATUS_RESOLUTION = {
    "unresolved": "unresolved", "ambiguous": "ambiguous", "conflict": "conflict",
    "invalid": "invalid", "unchecked": "unchecked", "unlinked": "unchecked",
    # M7: commerce holds a reported building change for review — in dispute, like a conflict.
    "review": "conflict",
}


def _owned_active_listing(db: Session, listing_id: str, user_id: str):
    """The listing, iff it exists, is ACTIVE and the caller is its OWNING AGENT — else None.
    One answer for "no such listing", "withdrawn" and "not yours": the caller cannot tell them
    apart (no admin bypass — same owner rule as GET /properties/{id}/building-identity)."""
    from PE.weespas.models.property import Property  # local import avoids a cycle

    prop = db.query(Property).filter(Property.id == listing_id).first()
    user = db.query(User).filter(User.id == user_id).first()
    if prop is None or user is None or prop.is_active is not True:
        return None
    if not user.agent_id or prop.agent_id != user.agent_id:
        return None
    return prop


# response_model_exclude_unset: the M7 fields of a shop (business_id, location details) appear exactly when
# commerce supplied them — the pre-M7 shape of every other answer is unchanged.
@router.get("/shops/by-building", response_model=ShopsByBuildingResponse, response_model_exclude_unset=True)
def shops_by_building(
    wsp_id: Optional[str] = Query(None, min_length=1, max_length=64),
    listing_id: Optional[str] = Query(None, min_length=1, max_length=200),
    shop_id: Optional[str] = Query(None, min_length=1, max_length=200),
    db: Session = Depends(get_db),
    principal: TelemetryPrincipal = Depends(require_insar_telemetry_principal),
) -> ShopsByBuildingResponse:
    """The shops in ONE building, named by exactly one of ``wsp_id`` / ``listing_id`` /
    ``shop_id`` (none, or more than one → 422). Telemetry-scoped and per-sub rate-limited exactly
    like /insar/shops/near.

    Resolution — nothing is guessed:
      * ``wsp_id``     must be canonical (else 422); it is the building.
      * ``shop_id``    commerce's building for the shop (GET /shops/{id}/building); an unknown
                       shop is ``unresolved``.
      * ``listing_id`` the listing's local identity — ONLY for the listing's owning agent. For
                       anyone else, and for an unknown or withdrawn listing, the answer is exactly
                       that of a reference that does not resolve (``unresolved``, no shops): it
                       does not say whether the listing exists or is linked.

    Only ``resolved`` asks commerce for the building's shops. Every other resolution returns
    ``shops: []`` — there is NO fallback by proximity, AOI or property stitch. A commerce failure
    degrades to ``shops: []`` with ``partial=true``. The same building gives the same shops however
    it was named. ``wsp_id`` in the response is the resolved building; for a listing it is returned
    because the caller is its owner. A listing's identity is never logged."""
    given = [(k, v) for k, v in (("wsp_id", wsp_id), ("listing", listing_id), ("shop", shop_id))
             if v is not None]
    if len(given) != 1:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            "give exactly one of wsp_id, listing_id, shop_id")
    kind, ref_id = given[0]
    if kind == "wsp_id" and not building_reference_service.is_canonical_wsp_id(ref_id):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            "wsp_id is not a canonical permanent identifier")
    _sub = principal.sub
    # Same throttle as shops-on-map (same budget, its own counter): each call fans out at most two
    # bounded S2S reads into commerce. O(1), fail-open on a Redis error — auth already gated us.
    if not entitlement_service.check_rate_limit(
        "shops_by_building", _sub,
        max_hits=settings.shops_on_map_rate_max,
        window_seconds=settings.shops_on_map_rate_window_s,
    ):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests. Please slow down.")

    reference = BuildingReference(kind=kind, id=ref_id)

    def answer(resolution: str, building: Optional[str] = None, shops=(), partial: bool = False):
        return ShopsByBuildingResponse(reference=reference, resolution=resolution, wsp_id=building,
                                       shops=list(shops), partial=partial)

    building: Optional[str] = None
    if kind == "wsp_id":
        building = ref_id
    elif kind == "listing":
        if _owned_active_listing(db, ref_id, _sub) is None:
            return answer("unresolved")
        row = building_reference_service.identity_row(db, ref_id)
        resolution = building_reference_service.resolution_of(row)
        if resolution != building_reference_service.RESOLUTION_RESOLVED:
            return answer(resolution)
        building = building_reference_service.established_wsp_id(row)
    else:
        if not building_reference_service.is_native_id(ref_id):
            return answer("unresolved")          # not an identifier commerce could hold: no call
        try:
            found = commerce_read_client.shop_building(
                _sub, "user", ref_id, sid=principal.sid, epoch=principal.epoch)
        except commerce_read_client.CommerceReadError as e:
            logger.warning("shops-by-building commerce shop lookup failed: %s", e)
            return answer("unresolved", partial=True)
        if found is None:
            return answer("unresolved")          # commerce does not know the shop
        if found.get("status") != "linked":
            return answer(_SHOP_STATUS_RESOLUTION.get(found.get("status"), "unresolved"))
        if not building_reference_service.is_canonical_wsp_id(found.get("wsp_id")):
            return answer("invalid")             # "linked" without a canonical identity
        building = found["wsp_id"]

    try:
        raw = commerce_read_client.shops_by_building(
            _sub, "user", [building], sid=principal.sid, epoch=principal.epoch)
    except commerce_read_client.CommerceReadError as e:
        logger.warning("shops-by-building commerce read failed: %s", e)
        return answer("resolved", building, partial=True)

    shops: dict[str, ShopInBuilding] = {}
    for s in raw:
        sid_, name = s.get("shop_id"), s.get("name")
        # Only shops commerce attributes to THIS building; a malformed row is skipped.
        if s.get("wsp_id") != building or not isinstance(sid_, str) or not isinstance(name, str):
            continue
        category = s.get("category")
        # M7: commerce's own identifiers and published location details, passed through as given.
        extra = {k: s[k] for k in ("business_id", "floor", "unit", "shop_number", "entrance", "wayfinding")
                 if isinstance(s.get(k), str)}
        shops.setdefault(sid_, ShopInBuilding(
            shop_id=sid_, name=name, wsp_id=building,
            category=category if isinstance(category, str) else None, **extra))
    # Ordered by shop id: the same building gives the same list however it was named.
    return answer("resolved", building, [shops[k] for k in sorted(shops)])


# ----------------------------------------------- shops of SEVERAL buildings at once (the city map's markers)
# The InSAR client's 3D city marks every building in view that has shops. Asking /shops/by-building
# once per building would be one request per building per view; this is the same question for up to
# SHOPS_BY_BUILDINGS_MAX permanent identities in ONE request and ONE bounded commerce read. Same
# rules as /shops/by-building with a wsp_id: canonical identities only, only shops commerce
# attributes to exactly one of the ASKED buildings, never by proximity, AOI or property stitch.

SHOPS_BY_BUILDINGS_MAX = commerce_read_client.SHOPS_BY_BUILDING_BATCH_MAX


class ShopsByBuildingsResponse(BaseModel):
    # Asked building (wsp_id) -> its shops, ordered by shop id. A building without shops is absent.
    buildings: dict[str, list[ShopInBuilding]] = Field(default_factory=dict)
    # True when the commerce read could not be completed: the answer is then EMPTY and incomplete
    # (same degrade convention as ShopsByBuildingResponse.partial) — not a statement of "no shops".
    partial: bool = False


@router.get("/shops/by-buildings", response_model=ShopsByBuildingsResponse, response_model_exclude_unset=True)
def shops_by_buildings(
    wsp_id: list[str] = Query(...),
    principal: TelemetryPrincipal = Depends(require_insar_telemetry_principal),
) -> ShopsByBuildingsResponse:
    """The shops of up to ``SHOPS_BY_BUILDINGS_MAX`` buildings, each named by its canonical
    permanent identity (``?wsp_id=…&wsp_id=…``; a repeated identity counts once). Zero, more than
    the cap, or any non-canonical identity → 422. Telemetry-scoped and per-sub rate-limited like
    /insar/shops/by-building. A commerce failure degrades to no buildings with ``partial=true``."""
    asked = list(dict.fromkeys(wsp_id))
    if not 1 <= len(asked) <= SHOPS_BY_BUILDINGS_MAX:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            f"give 1 to {SHOPS_BY_BUILDINGS_MAX} wsp_id values")
    if not all(building_reference_service.is_canonical_wsp_id(w) for w in asked):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            "every wsp_id must be a canonical permanent identifier")
    _sub = principal.sub
    if not entitlement_service.check_rate_limit(
        "shops_by_buildings", _sub,
        max_hits=settings.shops_on_map_rate_max,
        window_seconds=settings.shops_on_map_rate_window_s,
    ):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests. Please slow down.")
    try:
        raw = commerce_read_client.shops_by_building(
            _sub, "user", asked, sid=principal.sid, epoch=principal.epoch)
    except commerce_read_client.CommerceReadError as e:
        logger.warning("shops-by-buildings commerce read failed: %s", e)
        return ShopsByBuildingsResponse(buildings={}, partial=True)

    wanted = set(asked)
    found: dict[str, dict[str, ShopInBuilding]] = {}
    for s in raw:
        building, sid_, name = s.get("wsp_id"), s.get("shop_id"), s.get("name")
        # Only shops commerce attributes to one of the ASKED buildings; a malformed row is skipped.
        if building not in wanted or not isinstance(sid_, str) or not isinstance(name, str):
            continue
        category = s.get("category")
        extra = {k: s[k] for k in ("business_id", "floor", "unit", "shop_number", "entrance", "wayfinding")
                 if isinstance(s.get(k), str)}
        found.setdefault(building, {}).setdefault(sid_, ShopInBuilding(
            shop_id=sid_, name=name, wsp_id=building,
            category=category if isinstance(category, str) else None, **extra))
    return ShopsByBuildingsResponse(
        buildings={b: [shops[k] for k in sorted(shops)] for b, shops in found.items()}, partial=False)


# --------------------------------------------------------------------------- confirm flow
# The "bad pin" disambiguation: when a clustered pin can't be auto-resolved, the listing
# owner taps the right building. These two endpoints power that flow.


class Candidate(BaseModel):
    insar_building_id: int
    aoi_code: str
    distance_m: Optional[float] = None
    height_m: Optional[float] = None
    n_floors: Optional[int] = None
    danger_level: Optional[int] = None   # LIVE tier (re-read), 0..4
    geometry: Optional[dict] = None      # footprint GeoJSON (already public on the InSAR map)


class CandidatesResponse(BaseModel):
    listing_id: str
    coverage: str
    provisional: bool = False
    candidates: list[Candidate] = Field(default_factory=list)


class ConfirmBuildingRequest(BaseModel):
    insar_building_id: int


def _owned_listing_or_403(db: Session, listing_id: str, user: User):
    """Load the listing and enforce owner/agent (admin bypass). 404 if it doesn't exist."""
    from PE.weespas.models.property import Property  # local import avoids a cycle

    prop = db.query(Property).filter(Property.id == listing_id).first()
    if prop is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "listing not found")
    verify_property_ownership(user, prop)  # raises 403 for a non-owner
    return prop


@router.get("/listing/{listing_id}/candidates", response_model=CandidatesResponse)
def listing_candidates(
    listing_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> CandidatesResponse:
    """The plausible footprints a listing's pin could be, for the tap-to-confirm UI.

    Owner/agent only (NOT public, unlike /risk): it exposes several nearby footprint
    geometries + tiers, which only the listing owner needs. Returns each candidate with its
    LIVE tier (re-read) + footprint outline — never structural-flag content, never the
    unsafe↔listing join. One read-only spatial query for the whole set (no N+1).
    """
    _owned_listing_or_403(db, listing_id, user)
    cands = insar_resolver.candidates_with_geometry(db, listing_id)
    provisional = (
        db.query(BuildingLinkCandidate)
        .filter(BuildingLinkCandidate.listing_id == listing_id,
                BuildingLinkCandidate.vetoed.is_(False))
        .first()
    ) is not None and (
        db.query(BuildingLink).filter(BuildingLink.listing_id == listing_id).first() is None
    )
    return CandidatesResponse(
        listing_id=listing_id,
        coverage=(insar_resolver.COVERAGE_NEEDS_CONFIRMATION if provisional
                  else insar_resolver.COVERAGE_MONITORED if cands
                  else insar_resolver.COVERAGE_NOT_MONITORED),
        provisional=provisional,
        candidates=[Candidate(**c) for c in cands],
    )


@router.post("/listing/{listing_id}/confirm", response_model=ListingRisk)
def confirm_listing_building(
    listing_id: str,
    body: ConfirmBuildingRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> ListingRisk:
    """Persist the owner's building choice as an AUTHORITATIVE link, then return its tier.

    Owner/agent only. The chosen building MUST be one of the listing's stored candidates —
    an arbitrary id is rejected (400) so a listing can never be pointed at an unrelated,
    safer-looking building. Idempotent; flips the listing to 'monitored'.
    """
    prop = _owned_listing_or_403(db, listing_id, user)

    candidate = (
        db.query(BuildingLinkCandidate)
        .filter(BuildingLinkCandidate.listing_id == listing_id,
                BuildingLinkCandidate.insar_building_id == body.insar_building_id,
                BuildingLinkCandidate.vetoed.is_(False))
        .first()
    )
    if candidate is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "that building is not one of this listing's candidates",
        )

    result = insar_resolver.confirm_building(
        db, listing_id=listing_id,
        aoi_code=candidate.aoi_code, building_id=body.insar_building_id,
    )
    # Reflect the now-confirmed monitored state on the listing row.
    from PE.weespas.models.property import VERIFICATION_MONITORED
    from datetime import datetime, timezone

    prop.verification_status = VERIFICATION_MONITORED
    prop.verified_at = datetime.now(timezone.utc)
    db.commit()

    return ListingRisk(
        coverage=result.coverage,
        danger_level=result.danger_level,
        aoi_code=result.aoi_code,
        insar_building_id=body.insar_building_id,
        match_method=insar_resolver.METHOD_AGENT_CONFIRMED,
        match_confidence=1.0,
    )


# --------------------------------------------------------------------------- §8.1b pair-radiate
# "POST to act, SSE to hear." The DOWNLINK half: a long-lived Server-Sent-Events stream over which
# a user receives the anonymized "a viewer is looking at your shop" pulses addressed to them. The
# uplink (POST /insar/contact) publishes those pulses. See services/event_bus.py for the rail.


@router.get("/contact/stream")
async def contact_stream(
    request: Request,
    _sub: str = Depends(require_insar_telemetry_token),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """Subscribe to this user's OWN pair-radiate channel as an SSE stream (§8.1b downlink).

    Telemetry-gated exactly like /insar/shops/near — reachable only by the InSAR SPA's own token,
    and the channel is keyed on the verified ``sub`` so a caller can only ever hear their OWN
    events (no channel is caller-supplied — there is no cross-user subscription to attempt).

    The stream emits one ``data:`` frame per event plus a periodic ``:keep-alive`` comment, and is
    torn down cleanly on client disconnect or after ``contact_sse_max_connection_s`` (the client
    transparently reconnects — a closed tab therefore leaks no subscriber slot). No DB work, no
    body: a pure realtime pipe. ``X-Accel-Buffering: no`` disables nginx response buffering so
    frames flush immediately (SECURITY.md/§5 note); ``Cache-Control: no-cache`` keeps proxies from
    caching the stream."""
    # The dependency above authorised the stream BEFORE any header is sent. While it is open,
    # the session is decided again (a) before EVERY frame that carries data — so no event is
    # delivered to a session whose revocation has committed — and (b) at least every heartbeat,
    # so an idle stream of a revoked session is closed too. An undecidable answer ends the
    # stream (fail closed: the client reconnects and is then answered 401 / 503).
    token = request.headers.get("authorization", "")[7:].strip()
    bind = db.get_bind()
    recheck_every = max(1.0, float(settings.contact_sse_heartbeat_s))
    last_check = time.monotonic()

    async def ended() -> bool:
        nonlocal last_check
        if await request.is_disconnected():
            return True
        if time.monotonic() - last_check < recheck_every:
            return False
        last_check = time.monotonic()
        return not await run_in_threadpool(telemetry_token_still_valid, token, bind)

    async def may_deliver() -> bool:
        nonlocal last_check
        last_check = time.monotonic()
        return await run_in_threadpool(telemetry_token_still_valid, token, bind)

    stream = event_bus.sse_subscribe(
        contact_service.channel_for(_sub),
        is_disconnected=ended,
        may_deliver=may_deliver,
        heartbeat_s=settings.contact_sse_heartbeat_s,
        max_connection_s=settings.contact_sse_max_connection_s,
    )
    return StreamingResponse(
        stream,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


class ContactRequest(BaseModel):
    """A buyer opened a shop pin — the pair-radiate trigger. Carries only the shop opened and the
    footprint it sits on; the buyer's OWN footprints are resolved server-side from the token, never
    trusted from the client (a client can't be allowed to nominate which buildings 'it owns')."""
    shop_id: str = Field(..., min_length=1, max_length=64)
    aoi: str = Field(..., min_length=1, max_length=64)
    shop_building_id: int = Field(..., ge=0)


class ContactResponse(BaseModel):
    # The buyer's OWN footprints in this AOI, for the browser to glow locally (the consented half —
    # the buyer tapped). Empty for a plain buyer who owns no listings. NEVER the seller's identity.
    own_building_ids: list[int] = Field(default_factory=list)
    # Glow breath-then-fade window (seconds), so the FE and backend agree on the decay without a
    # "contact ended" message. The FE clamps this defensively.
    glow_ttl_s: int = 0
    # True once the anonymized pulse was accepted for delivery to the seller. False is NON-fatal
    # (seller offline / commerce inert / unknown shop) — the buyer-local glow still works.
    radiated: bool = False


@router.post("/contact", response_model=ContactResponse)
def contact(
    body: ContactRequest,
    db: Session = Depends(get_db),
    principal: TelemetryPrincipal = Depends(require_insar_telemetry_principal),
) -> ContactResponse:
    """Register a pair-radiate contact and fan out its anonymized pulse (§8.1b uplink).

    Two independent halves, by privacy design (decision #2 — anonymized-on-browse):
      * BUYER half (always works): resolve the caller's OWN footprints in ``aoi`` from the verified
        token and return them so the buyer's browser glows the buildings it owns — locally, from
        THIS response, never an SSE self-loop. A buyer who owns nothing gets an empty list.
      * SELLER half (best-effort): publish an ANONYMIZED ``{shop_building_id, aoi}`` pulse to the
        shop owner's per-user channel so their map glows the shop. The buyer's building_ids NEVER
        leave for the seller (no home-location leak); the seller learns only "a viewer is looking".

    Telemetry-gated + per-sub rate-limited (each call does one S2S seller lookup + one publish — a
    bounded amplifier, throttled like shops-on-map; O(1) Redis, fail-open, auth is the real control).
    The ``shop_building_id`` is verified to be a real linked footprint before it is echoed/published,
    so a forged id can't make a seller glow an arbitrary building. The seller lookup / publish are
    best-effort: any failure degrades to ``radiated=false`` and still returns the buyer glow — a
    contact must never error just because the other party is offline or commerce is inert."""
    _sub = principal.sub
    if not entitlement_service.check_rate_limit(
        "insar_contact", _sub,
        max_hits=settings.contact_rate_max,
        window_seconds=settings.contact_rate_window_s,
    ):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests. Please slow down.")

    # Authenticity: the pin must correspond to a real linked footprint in this AOI. A stale/forged
    # id is not an error for the buyer (they still glow their own buildings) but must NOT be
    # published to a seller — so gate only the radiate half on it.
    footprint_ok = contact_service.shop_footprint_exists(db, body.aoi, body.shop_building_id)

    own = contact_service.viewer_building_ids_in_aoi(
        db, _sub, body.aoi, cap=settings.contact_footprint_cap
    )

    radiated = False
    if footprint_ok:
        try:
            # least-privilege S2S: role "user" — a read:feed lookup needs no elevated role.
            seller_uuid = commerce_read_client.seller_uuid_for_shop(
                _sub, "user", body.shop_id, sid=principal.sid, epoch=principal.epoch)
        except commerce_read_client.CommerceReadError as e:
            logger.warning("contact: seller lookup failed for shop=%s: %s", body.shop_id, e)
            seller_uuid = None
        # Don't self-radiate: if the "buyer" IS the seller (owner opening their own pin), skip the
        # pulse — it would just glow their own map for no reason.
        if seller_uuid and seller_uuid != _sub:
            try:
                # Anonymized payload ONLY (decision #2): shop footprint + AOI, never buyer ids.
                delivered = event_bus.publish_sync(
                    contact_service.channel_for(seller_uuid),
                    {"kind": "contact", "shop_building_id": body.shop_building_id, "aoi": body.aoi},
                )
                radiated = delivered > 0
            except RedisError:
                logger.warning("contact: pulse publish failed for shop=%s", body.shop_id, exc_info=True)

    return ContactResponse(
        own_building_ids=own,
        glow_ttl_s=settings.contact_glow_ttl_s,
        radiated=radiated,
    )
