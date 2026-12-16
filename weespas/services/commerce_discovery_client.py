"""Server-to-server reads of Commerce's PUBLIC discovery contract ``pe-commerce-discovery/1`` (M11 / WP-C11), for the
InSAR / Twin client, which holds a Weespas telemetry token and no Commerce token.

Same posture as services/commerce_read_client.py: a short-lived Commerce token minted HERE for the calling user
(least-privilege ``read:feed``, bound to the caller's ``sid`` / ``epoch``), a bounded timeout, NO retry, and every
failure raised as ``CommerceDiscoveryError`` (its text never carries a building identity, a shop id or a query) so
the route degrades to an explicit ``partial`` answer — never to a made-up one.

What is passed back is Commerce's answer as Commerce published it, after two checks: the document names the contract
(``format``) and it is a JSON object. Commerce's response models are the allow-list of public fields
(commerce/schemas/discovery.py); Weespas adds nothing to the cards and joins nothing to them.
"""
from __future__ import annotations

from urllib.parse import quote

import requests

from PE.weespas.core.config import settings
from PE.weespas.services.auth_service import create_commerce_token

FORMAT = "pe-commerce-discovery/1"
BUILDINGS_BATCH_MAX = 50
_PATHS = {
    "buildings": "/api/v1/discovery/buildings",
    "street": "/api/v1/discovery/street",
    "shop": "/api/v1/discovery/shops/{shop_id}",
    "compare": "/api/v1/discovery/compare/{shop_id}",
}


class CommerceDiscoveryError(RuntimeError):
    """Commerce could not answer (network, timeout, non-OK, malformed). ``status`` is Commerce's HTTP status when it
    answered with one (e.g. 404 / 422 are the caller's to relay), else None."""

    def __init__(self, message: str, status: int | None = None, detail=None):
        super().__init__(message)
        self.status = status
        self.detail = detail


def discovery_get(kind: str, user_id: str, role: str, *, params: list[tuple[str, str]] | None = None,
                  shop_id: str | None = None, sid: str | None = None, epoch: int = 0) -> dict:
    """GET one discovery route of Commerce; the parsed document. ``kind`` is one of ``_PATHS``."""
    path = _PATHS[kind]
    if "{shop_id}" in path:
        if not shop_id:
            raise ValueError("shop_id is required")
        # quote: the id is ONE path segment — it must not be able to address another Commerce route
        path = path.format(shop_id=quote(shop_id, safe=""))
    token = create_commerce_token(user_id, role, scopes=["read:feed"], epoch=epoch, sid=sid)
    try:
        resp = requests.get(f"{settings.commerce_public_url}{path}", params=params or None,
                            headers={"Authorization": f"Bearer {token}"}, timeout=settings.commerce_read_timeout_s)
    except requests.RequestException as e:
        raise CommerceDiscoveryError(f"discovery {kind} request failed: {type(e).__name__}") from None
    if resp.status_code in (404, 409, 422):
        try:
            detail = resp.json().get("detail")
        except ValueError:
            detail = None
        raise CommerceDiscoveryError(f"discovery {kind} refused: {resp.status_code}", status=resp.status_code,
                                     detail=detail if isinstance(detail, (dict, str)) else None)
    if not resp.ok:
        raise CommerceDiscoveryError(f"discovery {kind} answered {resp.status_code}")
    try:
        body = resp.json()
    except ValueError:
        raise CommerceDiscoveryError(f"discovery {kind} returned non-JSON") from None
    if not isinstance(body, dict) or body.get("format") != FORMAT:
        raise CommerceDiscoveryError(f"discovery {kind} returned another document than {FORMAT}")
    return body
