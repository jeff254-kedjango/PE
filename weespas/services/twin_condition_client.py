"""Server-side client of the Twin's building-condition and owner-BIM routes (M12; twin/api/condition.py).

Weespas is the OWNERSHIP authority: the twin holds no owner. For a request of the verified owner of a property that is
linked to a building identity, this module

  * mints the same short-lived telemetry-scoped session token the other server-side Twin reads use
    (services/twin_identity_client.mint_identity_token: sub + device session + account epoch, role ``user``), which the
    twin introspects at the Weespas session authority like any other; and
  * signs an OWNERSHIP ATTESTATION with the same RS256 key — ``{"scope": "twin:property_owner", "sub", "wsp", "prop",
    "iat", "exp" (at most 300 s), "jti"}`` — which the twin verifies before it records an ownership link for that
    subject and building (header ``X-Weespas-Ownership-Attestation``).

Neither token ever reaches a browser, a response, a URL or a log. The base URL is the ONE Twin setting of Weespas
(``TWIN_API_URL``, core/config.py ``twin_api_url``); empty ⇒ every call answers ``twin-not-configured`` (fail closed).
Bounded: connect / read timeouts, NO retry, no redirect followed. A refusal of the twin is returned as it was given
(status + the twin's own error code and message — they name no other person's record).
"""
from __future__ import annotations

import base64
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import quote

import requests

from PE.weespas.core.config import settings
from PE.weespas.services import auth_service
from PE.weespas.services import twin_identity_client as tic

ATTESTATION_SCOPE = "twin:property_owner"
ATTESTATION_HEADER = "X-Weespas-Ownership-Attestation"
ATTESTATION_TTL_S = 120
READ_TIMEOUT_S = 8.0
BIM_TIMEOUT_S = 120.0                 # validation + conversion of one file


class TwinConditionError(Exception):
    """The twin did not answer usefully. `code` is a fixed machine code; `status` the HTTP status to answer with."""

    def __init__(self, status: int, code: str, message: str, details: Optional[dict] = None):
        super().__init__(code)
        self.status, self.code, self.message, self.details = status, code, message, details


def configured() -> bool:
    return bool(tic.base_url()) and bool(settings.insar_jwt_rs256_enabled)


def mint_ownership_attestation(sub: str, wsp_id: str, property_id: str) -> str:
    """Signed ONLY by a caller that has just verified ownership (routers/property_condition.py: _owned_building)."""
    now = datetime.now(timezone.utc)
    return auth_service._sign_rs256({"scope": ATTESTATION_SCOPE, "sub": str(sub), "wsp": wsp_id, "prop": str(property_id),
                                     "iat": now, "exp": now + timedelta(seconds=ATTESTATION_TTL_S), "jti": uuid.uuid4().hex})


def _headers(sub: str, sid: Optional[str], epoch: int, wsp_id: str, property_id: str, extra: Optional[dict] = None) -> dict:
    if not configured():                 # before anything is signed: an unconfigured twin or key answers one fixed code
        raise TwinConditionError(503, "twin-not-configured", "Building condition records are not available on this deployment yet")
    return {"Authorization": f"Bearer {tic.mint_identity_token(str(sub), sid, int(epoch))}",
            ATTESTATION_HEADER: mint_ownership_attestation(sub, wsp_id, property_id),
            "Accept": "application/json", **(extra or {})}


def _answer(resp: requests.Response, ok: tuple[int, ...] = (200, 201)) -> Any:
    try:
        body = resp.json()
    except ValueError:
        raise TwinConditionError(502, "twin-malformed", "The building registry returned an unreadable answer") from None
    if resp.status_code in ok:
        return body
    err = body.get("error") if isinstance(body, dict) else None
    code = (err or {}).get("code") or "twin-error"
    message = (err or {}).get("message") or "The building registry refused the request"
    details = (err or {}).get("details")
    if resp.status_code in (401, 503):
        raise TwinConditionError(503, "twin-unavailable", "The building registry is temporarily unavailable; try again shortly")
    if resp.status_code in (403, 404, 409, 413, 422, 429):
        raise TwinConditionError(resp.status_code, code, message, details if isinstance(details, dict) else None)
    raise TwinConditionError(502, "twin-error", "The building registry could not process the request")


def _request(method: str, path: str, *, headers: dict, timeout: float = READ_TIMEOUT_S, **kw) -> requests.Response:
    base = tic.base_url()
    if not base or not settings.insar_jwt_rs256_enabled:
        raise TwinConditionError(503, "twin-not-configured", "Building condition records are not available on this deployment yet")
    try:
        return tic._http.request(method, f"{base}{path}", headers=headers, timeout=(min(timeout, 3.0), timeout),
                                 allow_redirects=False, **kw)
    except requests.Timeout:
        raise TwinConditionError(504, "twin-timeout", "The building registry did not answer in time; try again") from None
    except requests.RequestException:
        raise TwinConditionError(503, "twin-unreachable", "The building registry is temporarily unavailable; try again shortly") from None


def _asset(wsp_id: str) -> str:
    return f"/v1/assets/{quote(wsp_id, safe='')}"


def condition(sub: str, sid: Optional[str], epoch: int, wsp_id: str, property_id: str) -> dict:
    return _answer(_request("GET", _asset(wsp_id) + "/condition", params={"scope": "owner"},
                            headers=_headers(sub, sid, epoch, wsp_id, property_id)))


def owner_link(sub: str, sid: Optional[str], epoch: int, wsp_id: str, property_id: str) -> dict:
    return _answer(_request("POST", _asset(wsp_id) + "/condition/owner-link", headers=_headers(sub, sid, epoch, wsp_id, property_id)))


def submit(sub: str, sid: Optional[str], epoch: int, wsp_id: str, property_id: str, document: dict) -> dict:
    return _answer(_request("POST", _asset(wsp_id) + "/condition/submissions", data=json.dumps(document).encode("utf-8"),
                            headers=_headers(sub, sid, epoch, wsp_id, property_id, {"Content-Type": "application/json"})))


def bim(sub: str, sid: Optional[str], epoch: int, wsp_id: str, property_id: str) -> dict:
    return _answer(_request("GET", _asset(wsp_id) + "/bim", headers=_headers(sub, sid, epoch, wsp_id, property_id)))


def bim_profile(sub: str, sid: Optional[str], epoch: int) -> dict:
    return _answer(_request("GET", "/v1/condition/bim/profile",
                            headers={"Authorization": f"Bearer {tic.mint_identity_token(str(sub), sid, int(epoch))}",
                                     "Accept": "application/json"}))


def submit_bim(sub: str, sid: Optional[str], epoch: int, wsp_id: str, property_id: str, *, content: bytes, sha256: str,
               original_ref: str, filename: Optional[str]) -> tuple[int, dict]:
    """(status, body). 200 / 201: accepted (body = the product). 422 with the twin's `bim` details: rejected or
    quarantined (body = those details) — an expected outcome, not an error. Anything else raises."""
    declaration = {"wsp_id": wsp_id, "original_ref": original_ref}
    if filename:
        declaration["filename"] = filename[:120]
    header = base64.urlsafe_b64encode(json.dumps(declaration).encode("utf-8")).decode("ascii").rstrip("=")
    resp = _request("POST", "/v1/condition/bim", data=content, timeout=BIM_TIMEOUT_S,
                    headers=_headers(sub, sid, epoch, wsp_id, property_id,
                                     {"Content-Type": "application/x-step", "BIM-Declaration": header, "Content-SHA256": sha256}))
    if resp.status_code == 422:
        try:
            details = ((resp.json().get("error") or {}).get("details") or {}).get("bim")
        except (ValueError, AttributeError):
            details = None
        if isinstance(details, dict) and details.get("status") in ("rejected", "quarantined"):
            return 422, details
    return resp.status_code, _answer(resp)


def withdraw_bim(sub: str, sid: Optional[str], epoch: int, wsp_id: str, property_id: str, product_uid: str, reason: str) -> dict:
    return _answer(_request("POST", f"{_asset(wsp_id)}/bim/{quote(product_uid, safe='')}/withdrawal",
                            headers=_headers(sub, sid, epoch, wsp_id, property_id, {"X-Access-Reason": reason[:280]})))
