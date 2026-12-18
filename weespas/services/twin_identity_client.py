"""Server-side verification of a building identity at the AUTHORITATIVE Twin registry, before Weespas passes on any shop
as belonging to that building (M11 / WP-C11, strengthened 2026-12-17 — THE TWO-TAP RULE).

Commerce says which shops the twin LINKED to a ``wsp_id``; it knows nothing else about the identity. Whether that
identity may carry shops NOW is the twin's to say, and it is asked HERE, server to server, for every building of a
``/insar/discovery/buildings`` answer (and for the trade app's ``/trade/discovery/identities``):

    GET {TWIN_API_URL}/v1/assets/{wsp_id}        with a SHORT-LIVED telemetry-scoped token minted here for the caller
                                                 (sub + device session sid + account epoch; role ``user`` — never a
                                                 reviewer; ``twin_identity_token_ttl_s`` seconds, clamped 10 … 300).
                                                 The twin introspects it at the Weespas session authority like any
                                                 other. It never reaches a browser, a response, a URL or a log.

A building is ELIGIBLE only when the twin's answer proves, positively, every one of (``verify_asset``):

  1. the canonical ``wsp:building:<ULID>`` that was asked (a candidate id never is one);
  2. kind ``building``, status ``active`` AND permanent (``identity.permanent``, ledger-issued);
  3. a validity period that is current (``identity.valid_from`` — null is an open start — ≤ now < ``identity.valid_to``
     when set; a set but unreadable bound fails);
  4. EXACTLY ONE current identity, itself (``identity.current == [wsp_id]``; zero or several → withheld);
  5. the admission record present (``admission_record.present``);
  6. the origin on the EXPLICIT allowlist of the twin's own environment, and the twin's server-side verdict
     ``discovery_eligibility`` (contract ``pe-twin-discovery-eligibility/1``) says ``eligible: true``;
  7. THE TAP of THIS service (``APP_ENV``): in production only genuine real-data identities answered by a PRODUCTION
     twin pass — a development identity (``development_data``), a simulated origin or a development twin is refused
     whatever any flag says. In development / test a development identity passes, flagged ``development_data: true``
     so every marker / popup / card is labelled "Development data".

Anything missing, malformed or of another shape is INELIGIBLE; a timeout, an outage, a refused credential, a non-JSON
body, an unconfigured twin (``TWIN_API_URL`` empty) is UNVERIFIED. Neither ever yields a shop under a building: FAIL
CLOSED. Bounded: connect / read timeouts, at most ``MAX_PARALLEL`` requests at once, one overall deadline, NO retry,
no redirect followed. A verdict's ``reason`` is a fixed code (never a token, never a person).
"""
from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional
from urllib.parse import quote

import jwt
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from PE.weespas.core.config import settings
from PE.weespas.services import auth_service

FORMAT = "pe-twin-identity-verdicts/1"
ELIGIBILITY_CONTRACT = "pe-twin-discovery-eligibility/1"
ELIGIBLE, INELIGIBLE, UNVERIFIED = "eligible", "ineligible", "unverified"
REAL_ORIGINS = frozenset({"satellite_derived", "field_observation", "external_reference"})
DEVELOPMENT_ORIGINS = frozenset({"simulated"})
MAX_IDENTITIES = 50
MAX_PARALLEL = 8
# of one batch: what is not answered by then is unverified. Kept under the clients' own 8 s bound together with the one
# Commerce read (≤ 3 s) that precedes it, so the door always answers before its caller gives up.
DEADLINE_S = 4.0
# … and of the identities named by the cards of a LIST answer (shops, products, street, one shop, a comparison): a
# list never waits long for the registry — what is not confirmed in time is withheld as unverified and asked again by
# the next request (an unverified verdict is never cached)
LIST_DEADLINE_S = 2.0
CACHE_TTL_S = 30.0                       # of a DECIDED verdict, per session (list routes only; never an unverified one)
CACHE_MAX = 5_000
TOKEN_TTL_MIN_S, TOKEN_TTL_MAX_S = 10, 300
_CANONICAL_BUILDING = re.compile(r"^wsp:building:[0-7][0-9A-HJKMNP-TV-Z]{25}\Z")


def production() -> bool:
    """The tap: Weespas' existing environment setting. Anything but development / test is production."""
    return (settings.app_env or "").strip().lower() not in ("development", "test")


def environment() -> str:
    return "production" if production() else "development"


def is_canonical_building(value) -> bool:
    return isinstance(value, str) and bool(_CANONICAL_BUILDING.match(value))


def verdict(wsp_id: str, state: str, reason: str, *, development_data: Optional[bool] = None,
            origin_class: Optional[str] = None) -> dict:
    return {"wsp_id": wsp_id, "state": state, "reason": reason, "development_data": development_data,
            "origin_class": origin_class}


def _instant(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def verify_asset(body: Any, wsp_id: str, *, production_tap: Optional[bool] = None,
                 now: Optional[datetime] = None) -> dict:
    """The verdict of ONE twin answer for ``wsp_id``. Every check must pass positively."""
    prod = production() if production_tap is None else production_tap
    now = now or datetime.now(timezone.utc)

    def no(reason: str, **kw) -> dict:
        return verdict(wsp_id, INELIGIBLE, reason, **kw)

    if not is_canonical_building(wsp_id):
        return no("not-canonical")
    if not isinstance(body, dict):
        return no("malformed")
    if body.get("wsp_id") != wsp_id:
        return no("other-identity")
    if body.get("kind") != "building":
        return no("not-building")
    if body.get("status") != "active":
        return no("inactive")
    origin = body.get("origin_class")
    if not isinstance(origin, str) or not origin:
        return no("origin-missing")
    adm = body.get("admission_record")
    if not isinstance(adm, dict) or not isinstance(adm.get("present"), bool):
        return no("admission-unknown")
    if adm["present"] is not True:
        return no("not-admitted")
    ident = body.get("identity")
    if not isinstance(ident, dict):
        return no("identity-missing")
    if ident.get("wsp_id") != wsp_id:
        return no("identity-other")
    if ident.get("status") != "active":
        return no("identity-inactive")
    if ident.get("permanent") is not True:
        return no("not-permanent")
    if ident.get("valid_from") is not None:               # the registry's validity dates: a null start is an open start
        valid_from = _instant(ident.get("valid_from"))
        if valid_from is None:
            return no("validity-unknown")
        if valid_from > now:
            return no("not-yet-valid")
    if ident.get("valid_to") is not None:
        valid_to = _instant(ident.get("valid_to"))
        if valid_to is None:
            return no("validity-unknown")
        if valid_to <= now:
            return no("expired")
    current = ident.get("current")
    if not isinstance(current, list) or not all(isinstance(c, str) for c in current):
        return no("identity-current-malformed")
    if len(current) == 0:
        return no("no-current-identity")
    if len(set(current)) != 1 or len(current) != 1:
        return no("ambiguous-current-identity")
    if current[0] != wsp_id:
        return no("not-own-current")
    elig = body.get("discovery_eligibility")
    if not isinstance(elig, dict) or elig.get("contract") != ELIGIBILITY_CONTRACT:
        return no("eligibility-missing")
    twin_env = elig.get("environment")
    dev = elig.get("development_data")
    allow = elig.get("origin_allowlist")
    if twin_env not in ("production", "development") or not isinstance(dev, bool) or not isinstance(allow, list) \
            or not isinstance(elig.get("eligible"), bool):
        return no("eligibility-malformed")
    if elig.get("origin_class") != origin:
        return no("eligibility-malformed")
    development = dev or origin in DEVELOPMENT_ORIGINS
    kw = {"development_data": development, "origin_class": origin}
    if elig["eligible"] is not True:
        return no("twin-refused", **kw)
    if elig.get("current_identities") != 1 or elig.get("permanent") is not True or elig.get("valid_now") is not True:
        return no("eligibility-inconsistent", **kw)
    if origin not in allow:
        return no("origin-not-allowlisted", **kw)
    if origin not in REAL_ORIGINS and origin not in DEVELOPMENT_ORIGINS:
        return no("origin-unknown", **kw)
    if twin_env == "production" and development:
        return no("eligibility-inconsistent", **kw)          # a production twin never admits development data
    if prod:
        if development:
            return no("development-identity-refused", **kw)
        if twin_env != "production":
            return no("twin-environment-mismatch", **kw)     # production talks to a production twin only
    return verdict(wsp_id, ELIGIBLE, "confirmed", **kw)


# ----------------------------- the one request -----------------------------

def token_ttl_s() -> int:
    return max(TOKEN_TTL_MIN_S, min(TOKEN_TTL_MAX_S, int(settings.twin_identity_token_ttl_s)))


def mint_identity_token(sub: str, sid: Optional[str], epoch: int) -> str:
    """A short-lived telemetry-scoped token of the caller (role ``user`` — never a reviewer at the twin), bound to the
    caller's device session and account epoch: the claims of auth_service.create_insar_telemetry_token, a lifetime of
    seconds. Used for the server-side identity questions of ONE discovery request only."""
    now = datetime.now(timezone.utc)
    payload = {"sub": sub, "role": "user", "scope": auth_service.INSAR_TELEMETRY_SCOPE, "ae": int(epoch),
               "iat": now, "exp": now + timedelta(seconds=token_ttl_s())}
    if sid:
        payload["sid"] = sid
    if settings.insar_jwt_rs256_enabled:
        return auth_service._sign_rs256(payload)
    return jwt.encode(payload, settings.secret_key, algorithm=settings.algorithm)


def _session() -> requests.Session:
    s = requests.Session()
    adapter = HTTPAdapter(pool_maxsize=MAX_PARALLEL,
                          max_retries=Retry(total=0, connect=0, read=False, redirect=0, status=0, other=0,
                                            raise_on_redirect=False, raise_on_status=False))
    s.mount("http://", adapter)
    s.mount("https://", adapter)
    s.trust_env = False
    return s


_http = _session()


def base_url() -> str:
    return (settings.twin_api_url or "").strip().rstrip("/")


def check_identity(wsp_id: str, token: str, *, deadline: Optional[float] = None) -> dict:
    """Ask the twin about one identity. Never raises."""
    if not is_canonical_building(wsp_id):
        return verdict(wsp_id, INELIGIBLE, "not-canonical")
    base = base_url()
    if not base:
        return verdict(wsp_id, UNVERIFIED, "twin-not-configured")
    timeout = float(settings.twin_read_timeout_s)
    if deadline is not None:
        left = deadline - time.monotonic()
        if left <= 0.05:
            return verdict(wsp_id, UNVERIFIED, "twin-timeout")
        timeout = min(timeout, left)
    try:
        resp = _http.get(f"{base}/v1/assets/{quote(wsp_id, safe='')}",
                         headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                         timeout=(min(timeout, 2.0), timeout), allow_redirects=False)
    except requests.Timeout:
        return verdict(wsp_id, UNVERIFIED, "twin-timeout")
    except requests.RequestException:
        return verdict(wsp_id, UNVERIFIED, "twin-unreachable")
    if resp.status_code == 404:
        return verdict(wsp_id, INELIGIBLE, "unresolved")
    if resp.status_code == 422:
        return verdict(wsp_id, INELIGIBLE, "not-canonical")
    if resp.status_code in (401, 403):
        return verdict(wsp_id, UNVERIFIED, "twin-auth-refused")
    if resp.status_code != 200:
        return verdict(wsp_id, UNVERIFIED, "twin-error")
    try:
        body = resp.json()
    except ValueError:
        return verdict(wsp_id, UNVERIFIED, "twin-malformed")
    return verify_asset(body, wsp_id)


# ----------------------------- the session-aware cache of decided verdicts -----------------------------
# Keyed by the caller's SESSION (sub + sid + account epoch) and the tap: another session, a rotated epoch or another
# environment never reads it. Only DECIDED verdicts (eligible / ineligible) are kept, for CACHE_TTL_S; an unverified one
# is always asked again. The marker route (/insar/discovery/buildings) never reads it — it asks the registry afresh
# and refreshes the entries — so a withdrawn identity leaves the map within the client's revalidation period and the
# lists within CACHE_TTL_S.
_cache: dict[tuple, tuple[float, dict]] = {}
_cache_lock = threading.Lock()


def _key(sub: str, sid: Optional[str], epoch: int, wsp_id: str) -> tuple:
    return (environment(), base_url(), str(sub), str(sid), int(epoch), wsp_id)


def _cached(sub: str, sid: Optional[str], epoch: int, wsp_id: str) -> Optional[dict]:
    with _cache_lock:
        hit = _cache.get(_key(sub, sid, epoch, wsp_id))
    if hit is None or time.monotonic() - hit[0] >= CACHE_TTL_S:
        return None
    return dict(hit[1])


def _remember(sub: str, sid: Optional[str], epoch: int, v: dict) -> None:
    key = _key(sub, sid, epoch, v["wsp_id"])
    with _cache_lock:
        if v.get("state") == UNVERIFIED:
            _cache.pop(key, None)
            return
        if len(_cache) >= CACHE_MAX:
            now = time.monotonic()
            for k in [k for k, (at, _v) in _cache.items() if now - at >= CACHE_TTL_S]:
                _cache.pop(k, None)
            if len(_cache) >= CACHE_MAX:
                _cache.clear()
        _cache[key] = (time.monotonic(), dict(v))


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def verify_identities(wsp_ids: Iterable[str], sub: str, *, sid: Optional[str], epoch: int,
                      cached: bool = False, deadline_s: Optional[float] = None) -> dict[str, dict]:
    """wsp_id → verdict for up to MAX_IDENTITIES identities, asked in parallel under one deadline. Never raises; an
    identity not answered in time is ``unverified``. ``cached``: a decided verdict of THIS session younger than
    CACHE_TTL_S is reused (list routes); the fresh answers always refresh the cache."""
    ids = list(dict.fromkeys(wsp_ids))[:MAX_IDENTITIES]
    out: dict[str, dict] = {}
    if not ids:
        return out
    if not base_url():
        return {w: verdict(w, UNVERIFIED, "twin-not-configured") for w in ids}
    if not sid:
        return {w: verdict(w, UNVERIFIED, "session-not-bound") for w in ids}
    if cached:
        for w in ids:
            hit = _cached(sub, sid, epoch, w)
            if hit is not None:
                out[w] = hit
        ids = [w for w in ids if w not in out]
        if not ids:
            return out
    token = mint_identity_token(sub, sid, epoch)
    budget = DEADLINE_S if deadline_s is None else max(0.1, min(float(deadline_s), DEADLINE_S))
    deadline = time.monotonic() + budget
    pool = ThreadPoolExecutor(max_workers=min(MAX_PARALLEL, len(ids)), thread_name_prefix="twin-identity")
    try:
        futures = {pool.submit(check_identity, w, token, deadline=deadline): w for w in ids}
        done, _pending = wait(futures, timeout=budget + 0.5)
        for f, w in futures.items():
            if f in done:
                try:
                    out[w] = f.result()
                except Exception:  # noqa: BLE001 — never a yes; the code only
                    out[w] = verdict(w, UNVERIFIED, "error")
            else:
                out[w] = verdict(w, UNVERIFIED, "twin-timeout")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
        del token
    for w in ids:
        _remember(sub, sid, epoch, out[w])
    return out
