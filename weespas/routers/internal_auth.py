"""The session authority for commerce, InSAR and the twin API: POST /internal/auth/introspect.

Commerce and InSAR verify their tokens' signature, expiry and audience offline (RS256 public
key) and then, on EVERY protected request, ask here whether the token's session may act. The
answer is the session authority's single read of the Weespas primary
(services/session_authority.py) — the same decision Weespas' own routes take — so a revocation
is refused by all three services from the instant it commits (SECURITY.md §11.12). Nothing is
cached on either side.

Trust boundary.
  * Callers authenticate with their OWN secret (X-Service-Secret): COMMERCE_INTROSPECTION_SECRET
    or INSAR_INTROSPECTION_SECRET, compared in constant time. The secret identifies the caller,
    and a caller may only introspect tokens of its own audience — commerce a commerce_trade
    token, InSAR an insar_telemetry token. A compromised InSAR therefore cannot use this to
    validate (or probe) commerce tokens, and neither can mint anything: the endpoint only
    answers about tokens Weespas itself signed. The twin API (TWIN_INTROSPECTION_SECRET, M5.2)
    is a third caller with a credential of its own: the twin web client is the InSAR client
    (ADR-0007) and holds an insar_telemetry token, so that is the one audience the twin API may
    introspect — it learns nothing about a commerce or a Weespas access token.
  * The caller sends the token, not claims: Weespas re-verifies the signature, so the answer is
    always about a genuine Weespas-minted token.
  * Not under /api/v1: the gateway (deploy/*.conf) does not route /internal/ from the internet.
    The secret is the control; network isolation is defence in depth.

Answers (RFC 7662 style):
  200 {"active": true, "sub", "sid", "ae", "role"[, "db_assertion"]}   session may act, as of this read
  200 {"active": false}                               invalid, wrong audience, revoked, unknown
  401                                                 caller not authenticated
  503                                                 caller not configured, or the decision
                                                      could not be taken — callers fail closed

Database assertion (M7 security hardening, 2026-12-06; ops/db/assertions.py). With a positive answer to Commerce
or the twin API the authority also returns `db_assertion`: an RS256 assertion signed with the AUTHORITY's key
(AUTHORITY_DB_ASSERTION_KEY_PATH) that the CALLER'S database verifies before it opens the account's private rows —
Commerce (aud pe-db:commerce, pur tenant) and the twin (aud pe-db:twin, pur session, with the account's current
role). The audience is the authenticated caller's, never a request parameter: the Commerce credential obtains no
twin assertion and the reverse. It lives for AUTHORITY_DB_ASSERTION_TTL_S (default 120 s) — so a revocation
reaches the caller's database within that bound, and the caller's API at once. InSAR receives none (its data is not
tenant-scoped). Not configured → no assertion (the callers' databases then open no private row: fail closed).
"""
from __future__ import annotations

import asyncio
import dataclasses
import hmac
import json
import logging
import weakref
from typing import Optional

import anyio

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
import jwt
from jwt import PyJWTError as JWTError
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from PE.ops.db import assertions
from PE.weespas.core import db_assertions
from PE.weespas.core.config import settings
from PE.weespas.core.database import get_authority_db
from PE.weespas.models.user import UserRole
from PE.weespas.services import session_authority as authority
from PE.weespas.services.auth_service import (
    COMMERCE_TRADE_SCOPE, INSAR_TELEMETRY_SCOPE, _decode_token,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/internal/auth", tags=["internal-auth"])

COMMERCE = "commerce"
INSAR = "insar"
TWIN = "twin"


class IntrospectRequest(BaseModel):
    token: str = Field(min_length=1, max_length=4096)
    # M7: the CALLER's presenter key (an RSA public JWK). The database assertion is bound to it (cnf): only the
    # process holding its private half can present the assertion to its database. Absent → no assertion.
    cnf: Optional[dict] = None
    # The purpose of the database assertion the caller needs for THIS token. Default: the caller's ordinary one
    # (Commerce: tenant; twin: session). Commerce may ask for `building_review` (OD-30: the references operator tool,
    # for the reviewer's own token). Anything else, or from another caller: no assertion.
    purpose: Optional[str] = Field(default=None, max_length=32)


def _configured_callers() -> dict[str, str]:
    return {name: secret for name, secret in (
        (COMMERCE, settings.commerce_introspection_secret),
        (INSAR, settings.insar_introspection_secret),
        (TWIN, settings.twin_introspection_secret)) if secret}


def _authenticate(secret: Optional[str]) -> str:
    """Which service is calling. 503 when no caller is configured (fail closed: a deployment
    that forgot the secrets refuses, it does not answer anonymously); 401 on a bad secret."""
    callers = _configured_callers()
    if not callers:
        raise HTTPException(status_code=503, detail="Session authority not configured")
    if not secret:
        raise HTTPException(status_code=401, detail="Invalid service credentials")
    found = None
    for name, expected in callers.items():   # compare against every one: no early exit
        if hmac.compare_digest(expected.encode(), secret.encode()):
            found = name
    if found is None:
        raise HTTPException(status_code=401, detail="Invalid service credentials")
    return found


def _audience_ok(caller: str, payload: dict, token: str) -> bool:
    if caller == COMMERCE:
        scopes = payload.get("scopes")
        scopes = list(scopes) if isinstance(scopes, (list, tuple)) else []
        return COMMERCE_TRADE_SCOPE in scopes or payload.get("scope") == COMMERCE_TRADE_SCOPE
    # InSAR and the twin API (whose web client is the InSAR client): the telemetry audience only.
    if payload.get("scope") != INSAR_TELEMETRY_SCOPE:
        return False
    if settings.insar_telemetry_require_rs256:   # same pin as require_insar_telemetry_principal
        return jwt.get_unverified_header(token).get("alg") == "RS256"
    return True


_INACTIVE = {"active": False}

# Load management. A decision needs a pooled connection; running more decisions at once than the
# pool has connections only makes threads queue for one (and fight over the GIL) — under a burst,
# throughput then COLLAPSES instead of levelling off. So at most pool-size decisions run at a
# time, per process; the rest wait cheaply on the event loop. Waiting is still bounded by the
# caller's own read timeout (commerce / InSAR then answer 503). One limiter per event loop.
_limiters: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, anyio.CapacityLimiter]" = \
    weakref.WeakKeyDictionary()


def _limiter() -> anyio.CapacityLimiter:
    loop = asyncio.get_running_loop()
    lim = _limiters.get(loop)
    if lim is None:
        lim = _limiters[loop] = anyio.CapacityLimiter(
            max(1, int(settings.authority_db_pool_size) + int(settings.authority_db_max_overflow)))
    return lim


@router.post("/introspect", openapi_extra={"requestBody": {"required": True, "content": {"application/json": {
    "schema": IntrospectRequest.model_json_schema(ref_template="#/components/schemas/{model}")}}}})
async def introspect(request: Request,
                     x_service_secret: Optional[str] = Header(default=None),
                     db: Session = Depends(get_authority_db)):
    # The caller is authenticated BEFORE the body is read: an unauthenticated request learns 401/503, never the
    # request schema or which of its fields failed validation (a declared body parameter is validated first).
    caller = _authenticate(x_service_secret)
    try:
        body = IntrospectRequest.model_validate(await request.json())
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=json.loads(exc.json(include_url=False, include_input=False)))
    except ValueError:
        raise HTTPException(status_code=422, detail="Request body must be JSON")
    return await anyio.to_thread.run_sync(_introspect, caller, body.token, db, body.cnf, body.purpose,
                                          limiter=_limiter())


def _introspect(caller: str, token: str, db: Session, cnf: Optional[dict] = None, purpose: Optional[str] = None):
    try:
        payload = _decode_token(token)
    except JWTError:
        return _INACTIVE
    if not _audience_ok(caller, payload, token):
        logger.warning("introspect.wrong_audience caller=%s", caller)
        return _INACTIVE
    try:
        decision = authority.decide(db, payload, load_roles=False)
    except authority.AuthorityUnavailable:
        return JSONResponse(status_code=503, headers={"Retry-After": "2"},
                            content={"detail": "Session authority unavailable"})
    except authority.SessionRejected as exc:
        logger.info("introspect.inactive caller=%s reason=%s", caller, exc.reason)
        return _INACTIVE
    # Read the answer from the objects the decision loaded — no further statement. The session
    # (and its read-only transaction) ends when the dependency closes it.
    user = decision.user
    role = user.role.value if isinstance(user.role, UserRole) else (user.role or "user")
    sid = decision.session.id if decision.session else None
    answer = {"active": True, "sub": user.id, "sid": sid, "ae": int(user.auth_epoch or 0), "role": role}
    assertion = _db_assertion(caller, user.id, sid, role, cnf, purpose)
    if assertion is not None:
        answer["db_assertion"] = assertion
    return answer


_DB_AUDIENCE = {COMMERCE: (assertions.AUD_COMMERCE, "tenant"), TWIN: (assertions.AUD_TWIN, "session")}
# The purposes a caller may ask for besides its default: the audience still follows from the authenticated caller,
# and the subject is always the token's — a caller chooses neither.
BUILDING_REVIEW = "building_review"
_EXTRA_PURPOSES = {COMMERCE: (BUILDING_REVIEW,)}


def _db_assertion(caller: str, sub: str, sid: Optional[str], role: str, cnf: Optional[dict],
                  purpose: Optional[str] = None) -> Optional[str]:
    """The database assertion for the CALLER's database (its audience follows from the authenticated caller), bound
    to the caller's presenter key (cnf)."""
    target = _DB_AUDIENCE.get(caller)
    if target is None or cnf is None:
        return None
    review = False
    if purpose is not None and purpose != target[1]:
        if purpose not in _EXTRA_PURPOSES.get(caller, ()):
            logger.warning("introspect.purpose_not_allowed caller=%s", caller)
            return None
        review = True
    try:
        cnf = assertions.valid_jwk(cnf)
    except ValueError:
        logger.warning("introspect.bad_presenter_key caller=%s", caller)
        return None
    signer = db_assertions.authority_signer()
    if signer is None:
        return None
    extra = {"sid": sid} if sid else {}
    if caller == TWIN:
        extra["rol"] = role
    if review:
        # OD-30: the same key under its review key id — registered for `building_review` presented by the references
        # operator credential only (ops/db/assertions.py PROFILES["commerce-review"]). The authority asserts WHO the
        # reviewer is; whether that account is DESIGNATED is the Commerce database's own check.
        kid = (settings.authority_db_assertion_review_kid or "").strip() or f"{signer.kid}.review"
        return dataclasses.replace(signer, kid=kid).mint(audience=target[0], purpose=BUILDING_REVIEW, subject=sub,
                                                         extra=extra, cnf=cnf)
    return signer.mint(audience=target[0], purpose=target[1], subject=sub, extra=extra, cnf=cnf)


@router.get("/health")
def authority_health(x_service_secret: Optional[str] = Header(default=None),
                     db: Session = Depends(get_authority_db)):
    """For commerce / InSAR readiness probes: authenticated like introspect; 200 when a
    decision can be taken now (primary reachable), 503 otherwise."""
    _authenticate(x_service_secret)
    return health_body(db)


def health_body(db: Session):
    try:
        out = authority.primary_reachable(db)
    except Exception as exc:
        logger.error("authority.health_failed err=%s", type(exc).__name__)
        return JSONResponse(status_code=503, content={
            "status": "unavailable", "database": f"unavailable ({type(exc).__name__})"})
    if out.get("primary") is False:
        return JSONResponse(status_code=503, content={**out, "status": "unavailable"})
    return {**out, "status": "ok"}
