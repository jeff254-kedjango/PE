"""Server-to-server reads of Commerce's PUBLIC discovery contract ``pe-commerce-discovery/1`` (M11 / WP-C11), for the
InSAR / Twin client, which holds a Weespas telemetry token and NEVER a Commerce token.

THE TRUST PATH (no new trust root — the existing Weespas → Commerce mechanism):

  1. the Twin browser presents its Weespas telemetry token to Weespas only (routers/insar_discovery.py), where the
     session authority decides it NOW (require_insar_telemetry_principal: active account, current epoch, device
     session not revoked). A token without a device session (``sid``) is refused for discovery;
  2. HERE, Weespas mints a SHORT-LIVED Commerce token for that caller with the existing RS256 minter
     (auth_service.create_commerce_token): ``sub`` = the caller, ``role`` = ``user`` (never a staff role),
     ``scope`` = ``commerce_trade`` (Commerce's audience), ``scopes`` = ``["read:feed"]`` ONLY (least privilege — what
     every discovery route requires, nothing that writes), ``sid`` = the caller's device session, ``ae`` = its
     account epoch, ``iat`` / ``exp`` with a lifetime of ``commerce_discovery_token_ttl_s`` (default 60 s, bounded to
     [10, 300]). One token per upstream request; it is held only in this function's local variable;
  3. Commerce verifies it offline (RS256 public key, audience, exp) and then asks the Weespas session authority
     (POST /internal/auth/introspect) whether that ``sid`` / ``ae`` is still in force — a revoked or rotated session's
     token is refused there (commerce/core/auth.py, commerce/services/session_authority.py).

The Commerce token never reaches the browser, a response, a URL, a log line, an exception text or any client state:
it goes only into the Authorization header of the one upstream request.

Bounded: connect / read timeouts (``commerce_read_timeout_s``), NO automatic retry (an adapter with zero retries, no
redirects followed), one attempt per request. Every failure raises ``CommerceDiscoveryError`` with a fixed REASON code
(its text never carries a token, a building identity, a shop id or a query) so the route answers an explicit
``partial`` / ``unavailable`` document — never an empty list standing for "no shops".

SYNTHETIC PROVENANCE. ``provenance.development_data`` of every shop card and product card is a contract field and is
kept by the allow-list below — never stripped.

DEFENSIVE ALLOW-LIST. Commerce's response models are the primary allow-list (commerce/schemas/discovery.py). Weespas
filters again (``filter_document``): only the contract's published keys, with JSON scalar values, survive; a card
without its identifiers is dropped; anything else Commerce might add is not passed on.
"""
from __future__ import annotations

from typing import Any, Optional
from urllib.parse import quote

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from PE.weespas.core.config import settings
from PE.weespas.services.auth_service import create_commerce_token

FORMAT = "pe-commerce-discovery/1"
BUILDINGS_BATCH_MAX = 50
DISCOVERY_SCOPES = ("read:feed",)          # least privilege: the read scope every discovery route requires
DISCOVERY_ROLE = "user"                    # never a staff role, whatever the caller's account holds
TOKEN_TTL_MIN_S, TOKEN_TTL_MAX_S = 10, 300
_PATHS = {
    "neighbourhoods": "/api/v1/discovery/neighbourhoods",
    "shops": "/api/v1/discovery/shops",
    "products": "/api/v1/discovery/products",
    "buildings": "/api/v1/discovery/buildings",
    "street": "/api/v1/discovery/street",
    "shop": "/api/v1/discovery/shops/{shop_id}",
    "compare": "/api/v1/discovery/compare/{shop_id}",
    "dev_placements": "/api/v1/discovery/dev/placements",
}

# reason codes (the only text a failure carries)
TIMEOUT, UNREACHABLE, AUTH_REFUSED, UPSTREAM_ERROR, MALFORMED, REFUSED, NO_SESSION = (
    "commerce-timeout", "commerce-unreachable", "commerce-auth-refused", "commerce-error", "commerce-malformed",
    "commerce-refused", "session-not-bound")


class CommerceDiscoveryError(RuntimeError):
    """Commerce could not answer. ``reason`` is one of the fixed codes above; ``status`` is Commerce's HTTP status
    when it answered with one (404 / 409 / 422 are the caller's to relay), else None. Never carries a credential."""

    def __init__(self, reason: str, status: Optional[int] = None, detail=None):
        super().__init__(f"{reason}" + (f" ({status})" if status else ""))
        self.reason = reason
        self.status = status
        self.detail = detail


def token_ttl_s() -> int:
    return max(TOKEN_TTL_MIN_S, min(TOKEN_TTL_MAX_S, int(settings.commerce_discovery_token_ttl_s)))


def mint_discovery_token(sub: str, sid: Optional[str], epoch: int) -> str:
    """The short-lived, least-privilege Commerce token of ONE upstream discovery request, bound to the caller's
    ``sub`` + device session ``sid`` + account epoch ``ae``."""
    if not sid:
        raise CommerceDiscoveryError(NO_SESSION)
    return create_commerce_token(sub, DISCOVERY_ROLE, scopes=list(DISCOVERY_SCOPES), epoch=int(epoch), sid=sid,
                                 ttl_seconds=token_ttl_s())


def _session() -> requests.Session:
    s = requests.Session()
    # NO automatic retry of an upstream discovery request: zero retries of any kind, redirects not followed
    # (read=False: a read timeout is re-raised as itself — not retried, not wrapped — so it is reported as a timeout)
    adapter = HTTPAdapter(max_retries=Retry(total=0, connect=0, read=False, redirect=0, status=0, other=0,
                                            raise_on_redirect=False, raise_on_status=False))
    s.mount("http://", adapter)
    s.mount("https://", adapter)
    s.trust_env = False
    return s


_http = _session()


def discovery_get(kind: str, sub: str, *, sid: Optional[str], epoch: int,
                  params: Optional[list[tuple[str, str]]] = None, shop_id: Optional[str] = None) -> dict:
    """GET one discovery route of Commerce for this caller; the allow-list-filtered document."""
    path = _PATHS[kind]
    if "{shop_id}" in path:
        if not shop_id:
            raise ValueError("shop_id is required")
        # quote: the id is ONE path segment — it must not be able to address another Commerce route
        path = path.format(shop_id=quote(shop_id, safe=""))
    token = mint_discovery_token(sub, sid, epoch)
    timeout = float(settings.commerce_read_timeout_s)
    try:
        resp = _http.get(f"{settings.commerce_public_url}{path}", params=params or None,
                         headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                         timeout=(min(timeout, 2.0), timeout), allow_redirects=False)
    except requests.Timeout:
        raise CommerceDiscoveryError(TIMEOUT) from None
    except requests.RequestException:
        raise CommerceDiscoveryError(UNREACHABLE) from None
    finally:
        del token
    if resp.status_code in (404, 409, 422):
        try:
            detail = resp.json().get("detail")
        except (ValueError, AttributeError):
            detail = None
        raise CommerceDiscoveryError(REFUSED, status=resp.status_code, detail=_safe_detail(detail))
    if resp.status_code in (401, 403):
        raise CommerceDiscoveryError(AUTH_REFUSED, status=resp.status_code)
    if not resp.ok:
        raise CommerceDiscoveryError(UPSTREAM_ERROR, status=resp.status_code)
    try:
        body = resp.json()
    except ValueError:
        raise CommerceDiscoveryError(MALFORMED) from None
    if not isinstance(body, dict) or body.get("format") != FORMAT:
        raise CommerceDiscoveryError(MALFORMED)
    return filter_document(kind, body)


def _safe_detail(detail):
    """A Commerce refusal's detail, reduced to its machine code (``{"code": …}``) or a short string."""
    if isinstance(detail, dict) and isinstance(detail.get("code"), str):
        return {"code": detail["code"][:80]}
    if isinstance(detail, str):
        return detail[:200]
    return None


# ----------------------------- the defensive allow-list -----------------------------
S = "scalar"                       # a JSON scalar (str / int / float / bool / null)
STRMAP = "strmap"                  # {str: str}, bounded


def _opt(spec):
    return ("opt", spec)


def _list(spec):
    return ("list", spec)


_MEDIA = {"avatar_url": S, "banner_url": S}
_LOCATION = {"status": S, "lat": S, "lng": S, "basis": S}
_BUILDING = {"wsp_id": S, "floor": S, "unit": S, "shop_number": S, "entrance": S, "wayfinding": S}
_AREA = {"slug": S, "name": S}
_RATING = {"average": S, "count": S, "available": S, "basis": S, "scope": S}
# SYNTHETIC PROVENANCE (2026-12-17): the development-origin indicator of a card / product is part of the contract and
# MUST survive this allow-list (it is what lets every surface label "Development data"); the production tap that
# excludes such records is applied by the route (routers/insar_discovery.py apply_tap), never by dropping the flag.
_PROVENANCE = {"development_data": S, "basis": S}
CARD = {"shop_id": S, "business_id": S, "trading_name": S, "name": S, "shop_category": S, "description": S,
        "media": _MEDIA, "location": _LOCATION, "building": _opt(_BUILDING), "neighbourhood": _opt(_AREA),
        "rating": _RATING, "provenance": _PROVENANCE}
_HOURS = {"state": S, "open_now": S, "next_change_at": S}
_FULFIL = {"collection_offered": S, "delivery_offered": S}
DETAIL = {**CARD, "hours": _HOURS, "fulfilment": _FULFIL}
COMPARED = {**DETAIL, "catalogue": {"published_items": S, "product_categories": _list(S),
                                    "price_range_cents": _opt({"min": S, "max": S}), "currency": S}}
STREET_CARD = {**CARD, "street": {"along_m": S, "offset_m": S}}
_OFFER = {"kind": S, "name": S, "percent_off": S, "amount_off_cents": S, "ends_at": S}
PRODUCT = {"id": S, "shop_id": S, "business_id": S, "title": S, "description": S, "media_urls": _list(S),
           "item_kind": S, "product_category": S, "currency": S, "pricing_mode": S, "price_cents": S,
           "effective_price_cents": S, "offer": _opt(_OFFER), "in_stock": S, "has_variants": S,
           "variants": _list({"id": S, "name": S, "attributes": STRMAP, "price_cents": S, "effective_price_cents": S,
                              "offer": _opt(_OFFER), "in_stock": S}),
           "shop": CARD, "provenance": _PROVENANCE}
DOCUMENTS = {
    "neighbourhoods": {"format": S, "neighbourhoods": _list(_AREA), "neighbourhood_basis": S,
                       "wards": {"available": S, "reason": S}},
    "shops": {"format": S, "shops": _list(CARD), "next_cursor": S, "neighbourhood_basis": S},
    "products": {"format": S, "products": _list(PRODUCT), "next_cursor": S, "neighbourhood_basis": S},
    "buildings": {"format": S, "buildings": _list({"wsp_id": S, "shops": _list(CARD)}), "truncated": S,
                  "building_rule": S},
    "street": {"format": S, "shops": _list(STREET_CARD), "truncated": S,
               "street": {"length_m": S, "width_m": S, "points": S, "basis": S}},
    "shop": {"format": S, "shop": DETAIL},
    "compare": {"format": S, "shops": _list(COMPARED)},
    "dev_placements": {"format": S, "simulated": S, "label": S, "statement": S, "truncated": S,
                       "placements": _list({"shop_id": S, "name": S, "lat": S, "lng": S, "county_code": S,
                                            "label": S})},
}
# a record of these kinds is dropped (not passed on half-empty) when it lacks its identifiers
_REQUIRED = {id(CARD): ("shop_id", "business_id", "name"), id(DETAIL): ("shop_id", "business_id", "name"),
             id(COMPARED): ("shop_id", "business_id", "name"), id(STREET_CARD): ("shop_id", "business_id", "name"),
             id(PRODUCT): ("id", "shop_id", "title")}
_DROP = object()


def _is_scalar(v) -> bool:
    return v is None or isinstance(v, (str, bool, int, float))


def _filter(value: Any, spec):
    if spec == S:
        return value if _is_scalar(value) else _DROP
    if spec == STRMAP:
        if not isinstance(value, dict):
            return _DROP
        return {str(k)[:60]: v[:200] for k, v in list(value.items())[:20] if isinstance(k, str) and isinstance(v, str)}
    if isinstance(spec, tuple) and spec[0] == "opt":
        return None if value is None else _filter(value, spec[1])
    if isinstance(spec, tuple) and spec[0] == "list":
        if not isinstance(value, list):
            return _DROP
        out = [_filter(v, spec[1]) for v in value]
        return [v for v in out if v is not _DROP]
    if isinstance(spec, dict):
        if not isinstance(value, dict):
            return _DROP
        req = _REQUIRED.get(id(spec), ())
        if any(not isinstance(value.get(k), str) or not value.get(k) for k in req):
            return _DROP
        out = {}
        for k, sub in spec.items():
            if k in value:
                v = _filter(value[k], sub)
                if v is not _DROP:
                    out[k] = v
        return out
    return _DROP


def filter_document(kind: str, body: dict) -> dict:
    out = _filter(body, DOCUMENTS[kind])
    if out is _DROP or out.get("format") != FORMAT:
        raise CommerceDiscoveryError(MALFORMED)
    return out
