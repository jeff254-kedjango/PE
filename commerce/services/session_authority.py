"""Is this weespas-minted token's session still in force? Asked of weespas, on every request.

Commerce verifies a token's signature, expiry and audience offline (RS256 public key —
core/auth.py), but it cannot see a revocation weespas makes: signing one device out, or an
account-wide sign-out (phone / password change, "sign out other devices"). So after the offline
checks, every protected request asks the session authority —

    POST {weespas}/internal/auth/introspect   X-Service-Secret: <this service's credential>
         {"token": "<the bearer>"}  →  {"active": true, "sub", "sid", "ae", "role"} | {"active": false}

— which answers from ONE read of weespas' database primary (weespas/services/session_authority.py).
A revocation is therefore refused here from the instant it commits there. Nothing is cached:
not a positive answer, not a negative one (a negative cache would be safe but is not needed).

Fail closed. No answer (weespas or its database down, network error, timeout), an error status,
a malformed body, or an answer about a different sub / sid than the token's → AuthorityUnavailable
→ 503. Never "assume still valid". Bounded: connect / read timeouts, a bounded connection pool, at
most one retry and only for a connection that was dead before the request reached weespas.

There used to be a Redis copy of session state here (services/auth_epoch.py, removed in M3): a
stale or restored copy could ACCEPT a revoked session. Redis plays no part in this decision now.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Optional

import httpx

from PE.commerce.core.config import settings

logger = logging.getLogger(__name__)

_local = threading.local()
_stats = {"decisions": 0, "active": 0, "inactive": 0, "unavailable": 0}
_stats_lock = threading.Lock()


class AuthorityUnavailable(Exception):
    """The decision could not be obtained. Callers answer 503 — never admit."""


@dataclass(frozen=True)
class Answer:
    active: bool
    role: Optional[str] = None     # the account's CURRENT role, from weespas (None when disabled)
    # M7: the authority's short-lived DATABASE assertion for this account (ops/db/assertions.py) — presented to
    # PostgreSQL, which verifies it; Commerce cannot mint one. None when disabled or not issued.
    db_assertion: Optional[str] = field(default=None, repr=False, compare=False)


def _http() -> httpx.Client:
    """This request thread's client: one per thread, each holding ONE keep-alive connection.

    Not one shared client: its connection pool takes a lock and select()s every pooled connection
    on each request, and with the 40 request threads of a process calling at once that lock became
    the largest single cost of the authority call (dev/bench/RESULTS.md, commerce and InSAR
    profiles). A thread makes one call at a time, so one connection per thread is enough, and the
    total stays bounded by the threadpool. Timeouts are unchanged."""
    client = getattr(_local, "client", None)
    if client is None:
        client = _local.client = httpx.Client(
            timeout=httpx.Timeout(float(settings.session_authority_timeout_s),
                                  connect=float(settings.session_authority_connect_timeout_s),
                                  pool=float(settings.session_authority_connect_timeout_s)),
            limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
        )
    return client


def _count(key: str) -> None:
    with _stats_lock:
        _stats["decisions"] += 1
        _stats[key] += 1


def stats() -> dict:
    with _stats_lock:
        return dict(_stats)


def _unavailable(reason: str) -> AuthorityUnavailable:
    _count("unavailable")
    logger.warning("session_authority.unavailable reason=%s", reason)
    return AuthorityUnavailable(reason)


def check(token: str, payload: dict, *, purpose: Optional[str] = None) -> Answer:
    """Ask the authority about `token` (already verified offline; `payload` is its claims). ``purpose``: the purpose
    of the database assertion wanted for this token (None: the tenant assertion; "building_review": OD-30)."""
    if not settings.session_authority_required:
        return Answer(active=True)
    secret = settings.weespas_introspection_secret
    if not secret:
        raise _unavailable("not configured (WEESPAS_INTROSPECTION_SECRET)")
    resp = None
    for attempt in (1, 2):
        try:
            # cnf: this process's presenter key — the authority binds it into the database assertion, which then
            # only THIS process can present (ops/db/assertions.py, proof of possession)
            from PE.ops.db import assertions
            resp = _http().post(settings.session_authority_introspect_url,
                                json={"token": token, "cnf": assertions.process_presenter().jwk(),
                                      **({"purpose": purpose} if purpose else {})},
                                headers={"X-Service-Secret": secret})
            break
        except (httpx.ConnectError, httpx.RemoteProtocolError) as exc:
            # A pooled keep-alive connection the server had already closed: the request never
            # reached weespas, so one retry on a fresh connection is safe (it is a read).
            if attempt == 2:
                raise _unavailable(type(exc).__name__)
        except httpx.HTTPError as exc:          # timeouts, pool exhaustion, anything else
            raise _unavailable(type(exc).__name__)
    if resp.status_code != 200:
        raise _unavailable(f"status {resp.status_code}")
    try:
        body = resp.json()
    except ValueError:
        raise _unavailable("malformed body")
    if not isinstance(body, dict) or not isinstance(body.get("active"), bool):
        raise _unavailable("malformed body")
    if not body["active"]:
        _count("inactive")
        return Answer(active=False)
    # Bind the answer to THIS token: an "active" about some other session is not an answer.
    if body.get("sub") != payload.get("sub") or body.get("sid") != payload.get("sid"):
        raise _unavailable("answer does not match the token")
    role = body.get("role")
    assertion = body.get("db_assertion")
    if assertion is not None and (not isinstance(assertion, str) or not 16 <= len(assertion) <= 8192):
        raise _unavailable("malformed database assertion")
    _count("active")
    return Answer(active=True, role=role if isinstance(role, str) else None, db_assertion=assertion)


def health() -> tuple[bool, dict]:
    """Readiness: can a decision be obtained right now? (weespas /internal/auth/health)"""
    if not settings.session_authority_required:
        return True, {"session_authority": "disabled"}
    if not settings.weespas_introspection_secret:
        return False, {"session_authority": "not configured"}
    url = settings.session_authority_introspect_url.rsplit("/", 1)[0] + "/health"
    try:
        r = _http().get(url, headers={"X-Service-Secret": settings.weespas_introspection_secret})
    except httpx.HTTPError as exc:
        return False, {"session_authority": f"unreachable ({type(exc).__name__})"}
    if r.status_code != 200:
        return False, {"session_authority": f"unavailable (status {r.status_code})"}
    return True, {"session_authority": "ok"}
