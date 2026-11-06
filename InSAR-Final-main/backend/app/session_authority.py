"""Is this telemetry token's Weespas session still in force? Asked of Weespas, on every request.

This app verifies telemetry tokens OFFLINE (RS256 public key, app/auth.py) and so cannot see a
revocation Weespas makes — one device signed out, or an account-wide sign-out (phone / password
change, "sign out other devices"). After the offline checks every data request therefore asks
the Weespas session authority:

    POST {INSAR_WEESPAS_URL}/internal/auth/introspect   X-Service-Secret: INSAR_WEESPAS_INTROSPECTION_SECRET
         {"token": "<the bearer>"}  →  {"active": true, "sub", "sid", ...} | {"active": false}

answered from ONE read of the Weespas database primary — so a revocation is refused here from the
instant it commits there. Nothing is cached, positive or negative.

Fail closed — unlike the rate limiter, because this IS the authorization decision: no answer
(Weespas or its database down, network error, timeout), an error status, a malformed body, or an
answer about another sub / sid than the token's → AuthorityUnavailable → 503. Bounded: connect /
read timeouts, a bounded connection pool, at most one retry for a connection that was dead before
the request reached Weespas.

  INSAR_WEESPAS_URL                    Weespas' (internal) base URL, e.g. http://127.0.0.1:8000
  INSAR_WEESPAS_INTROSPECTION_SECRET   this service's credential (Weespas: INSAR_INTROSPECTION_SECRET)
  INSAR_SESSION_AUTHORITY              "required" (default) | "disabled" — the latter only outside
                                       production (main.py refuses it), for isolated tests / dev
  INSAR_SESSION_AUTHORITY_TIMEOUT_S    read timeout (default 1.5); connect timeout 0.5

There used to be a Redis copy of session state here (app/auth_epoch.py, removed in M3): a stale
or restored copy could ACCEPT a revoked session. Redis plays no part in this decision now.
"""
from __future__ import annotations

import logging
import os
import threading

import httpx

logger = logging.getLogger(__name__)

_local = threading.local()
_lock = threading.Lock()          # the decision counters
_stats = {"decisions": 0, "active": 0, "inactive": 0, "unavailable": 0}


class AuthorityUnavailable(Exception):
    """The decision could not be obtained — callers answer 503, never admit."""


def required() -> bool:
    return os.getenv("INSAR_SESSION_AUTHORITY", "required").strip().lower() != "disabled"


def _secret() -> str:
    return os.getenv("INSAR_WEESPAS_INTROSPECTION_SECRET", "").strip()


def _base() -> str:
    return os.getenv("INSAR_WEESPAS_URL", "").strip().rstrip("/")


def configured() -> bool:
    return bool(_secret() and _base())


def _http() -> httpx.Client:
    """This request thread's client: one per thread, each holding ONE keep-alive connection.

    Not one shared client: its connection pool takes a lock and select()s every pooled connection
    on each request, and with the request threads of a worker calling at once that lock became the
    largest single cost of the authority call (dev/bench/RESULTS.md, InSAR profile). A thread makes
    one call at a time, so one connection per thread is enough, and the total stays bounded by the
    threadpool. Timeouts are unchanged."""
    client = getattr(_local, "client", None)
    if client is None:
        read = float(os.getenv("INSAR_SESSION_AUTHORITY_TIMEOUT_S", "1.5"))
        client = _local.client = httpx.Client(timeout=httpx.Timeout(read, connect=0.5, pool=0.5),
                                              limits=httpx.Limits(max_connections=1, max_keepalive_connections=1))
    return client


def _count(key: str) -> None:
    with _lock:
        _stats["decisions"] += 1
        _stats[key] += 1


def stats() -> dict:
    with _lock:
        return dict(_stats)


def _unavailable(reason: str) -> AuthorityUnavailable:
    _count("unavailable")
    logger.warning("session_authority.unavailable reason=%s", reason)
    return AuthorityUnavailable(reason)


def is_active(token: str, payload: dict) -> bool:
    """True iff the authority says the token's session is in force NOW. Raises
    AuthorityUnavailable when that cannot be established."""
    if not required():
        return True
    if not configured():
        raise _unavailable("not configured (INSAR_WEESPAS_URL / INSAR_WEESPAS_INTROSPECTION_SECRET)")
    resp = None
    for attempt in (1, 2):
        try:
            resp = _http().post(f"{_base()}/internal/auth/introspect", json={"token": token},
                                headers={"X-Service-Secret": _secret()})
            break
        except (httpx.ConnectError, httpx.RemoteProtocolError) as exc:
            if attempt == 2:          # one retry: a dead pooled connection never reached Weespas
                raise _unavailable(type(exc).__name__)
        except httpx.HTTPError as exc:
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
        return False
    if body.get("sub") != payload.get("sub") or body.get("sid") != payload.get("sid"):
        raise _unavailable("answer does not match the token")
    _count("active")
    return True


def health() -> tuple[bool, dict]:
    if not required():
        return True, {"session_authority": "disabled"}
    if not configured():
        return False, {"session_authority": "not configured"}
    try:
        r = _http().get(f"{_base()}/internal/auth/health", headers={"X-Service-Secret": _secret()})
    except httpx.HTTPError as exc:
        return False, {"session_authority": f"unreachable ({type(exc).__name__})"}
    if r.status_code != 200:
        return False, {"session_authority": f"unavailable (status {r.status_code})"}
    return True, {"session_authority": "ok"}
