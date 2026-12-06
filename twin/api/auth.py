"""Who is asking, and what may they do.

    1. the bearer token is an RS256 token of Weespas, verified with the PUBLIC key: signature, expiry, a subject,
       and the scope this API accepts (a correctly signed token of another kind is refused);
    2. the Weespas session authority says the session is in force NOW and names the account's current role;
    3. any signed-in user may look up assets; only an IDENTITY REVIEWER sees candidates and match evidence, opens
       the review queue, reads restricted relations and files a decision. A reviewer role (TWIN_REVIEWER_ROLES —
       Weespas staff / admin, 06 §3) is necessary. Under TWIN_IDENTITY_REVIEW_GRANT=explicit (production) it is not
       sufficient: the account must be named in TWIN_IDENTITY_REVIEWER_SUBJECTS or carry the capability
       `twin:identity_review` in the session authority's answer — deny by default.

`iss` / `aud`: Weespas issues neither today. A token that carries an `aud` this API was not configured for, or an
`iss` / `aud` other than the configured one, is refused; with TWIN_JWT_REQUIRE_ISS_AUD=true a token without them is
refused too (config.py).

A source identifier, a candidate id or a wsp_id is never an identity of the caller, and a role is never taken
from the request. `professional` is not a reviewer role: Weespas grants it without credential evidence today.

    4. (M7) only a DATA CONTRIBUTOR submits a CSV file and reads its results — and only its own. Contribution is an
       explicit grant to an account, in every environment: the account is named in TWIN_CONTRIBUTOR_SUBJECTS or
       carries the capability `twin:data_contribution` in the session authority's answer. No role grants it (not
       user, not staff, not admin), and it grants nothing else: a contributor is not a reviewer.

Every failure of 1 or 2 is 401 with one opaque message; a missing permission is 403; no answer from the
authority is 503; every one of them is an audit event (audit.py) that names the reason and never the token. When no public key is configured outside production the API refuses every data request (503):
there is no anonymous mode.
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from typing import Optional

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from . import config
from .errors import ApiError
from .limits import Reservation, limit_key
from .session_authority import AuthorityUnavailable

_bearer = HTTPBearer(auto_error=False, description="The RS256 token Weespas mints for a signed-in user")
# `iss` / `aud` are compared below (they may be absent during the migration); everything else PyJWT verifies:
# signature, `exp` (required), `nbf` and `iat` when present. No leeway: a token is valid inside its own interval.
_DECODE_OPTIONS = {"require": ["exp", "sub"], "verify_aud": False, "verify_iss": False}


@dataclass(frozen=True)
class Principal:
    subject: str
    role: str                 # the role the Weespas authority reported for the account at this request
    session_id: Optional[str]
    is_reviewer: bool
    token_sha256: str         # identifies the token in audit evidence without storing it
    scope: str
    authority: str
    verified_at: float
    review_grant: str = "none"    # why this session may review: role | subject | capability — or none
    contribution_grant: str = "none"   # why this session may contribute data (M7): subject | capability — or none
    # M7 security hardening: the session authority's database assertion (ops/db/assertions.py). The twin database
    # verifies it and takes the reviewer / contributor from it — never from an argument. Never printed.
    db_assertion: Optional[str] = field(default=None, repr=False, compare=False)

    @property
    def is_contributor(self) -> bool:
        return self.contribution_grant != "none"

    def authorization_evidence(self, request_id: str) -> dict:
        """What a decision records about how its reviewer was authenticated and authorised. No credential."""
        return {"issuer": "weespas", "authority": self.authority, "token_alg": config.JWT_ALGORITHM, "token_scope": self.scope,
                "token_sha256": self.token_sha256, "session_id": self.session_id, "role_at_decision": self.role,
                "role_source": "weespas session authority (introspection)" if self.authority == "weespas" else
                               "token claim (session authority disabled — not a production mode)",
                "review_grant": self.review_grant,
                "verified_at_unix": round(self.verified_at, 3), "request_id": request_id}


def _no_assertion(_answer: dict, _payload: dict) -> Optional[str]:
    return None


# Test harness only: ``callable(answer, payload) -> assertion`` when the authority is DISABLED (isolated tests), signed
# with a key registered in a disposable test database. Production: the authority's answer carries the assertion.
_ASSERTION_SOURCE = _no_assertion


def set_test_assertion_source(fn) -> None:
    global _ASSERTION_SOURCE
    _ASSERTION_SOURCE = fn or _no_assertion


def _denied(reason: str, message: str = "Invalid or expired token", **audit) -> ApiError:
    return ApiError(401, "unauthenticated", message, headers={"WWW-Authenticate": "Bearer"}, audit={"reason": reason, **audit})


def _claims_problem(payload: dict, settings) -> Optional[str]:
    """Why the token's `iss` / `aud` are not acceptable (None: they are)."""
    iss, aud = payload.get("iss"), payload.get("aud")
    if iss is None:
        if settings.jwt_require_iss_aud:
            return "issuer_missing"
    elif not settings.jwt_issuer or iss != settings.jwt_issuer:
        return "wrong_issuer"
    if aud is None:
        if settings.jwt_require_iss_aud:
            return "audience_missing"
    else:
        audiences = [aud] if isinstance(aud, str) else aud if isinstance(aud, list) else []
        # a token addressed to an audience is never accepted by a service that was not told it is that audience
        if not settings.jwt_audience or settings.jwt_audience not in audiences:
            return "wrong_audience"
    return None


def review_grant(settings, subject: str, role: str, capabilities) -> str:
    """Why an account may decide identity reviews — "none" when it may not. Deny by default."""
    if role not in settings.reviewer_roles:
        return "none"
    if settings.review_grant == "role":
        return "role"
    if subject in settings.reviewer_subjects:
        return "subject"
    if config.IDENTITY_REVIEW_CAPABILITY in (capabilities or ()):
        return "capability"
    return "none"


def contribution_grant(settings, subject: str, capabilities) -> str:
    """Why an account may contribute data — "none" when it may not. Deny by default; no role is consulted."""
    if subject in settings.contributor_subjects:
        return "subject"
    if config.DATA_CONTRIBUTION_CAPABILITY in (capabilities or ()):
        return "capability"
    return "none"


def authenticate(request: Request, credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer)) -> Principal:
    """Who is asking. Failed authentications are limited per client address, atomically (limits.WindowLimit):

        admit     one unit of the client's allowance is RESERVED before any work — or the request is answered 429
                  without a signature being verified or the session authority being asked;
        settle    the attempt failed as an authentication (401: no credentials, a token that is invalid, expired,
                  of another scope / issuer / audience, or a session the authority says is not in force): the
                  reservation becomes one counted failure;
        release   everything else — success, the authority could not be asked (503), a fault: the reservation is
                  given back and nothing is counted.

    Every path out of the function ends the reservation (the `with` block releases what was not settled)."""
    st = request.app.state
    settings = st.settings
    if not settings.auth_configured:
        raise ApiError(503, "authentication_not_configured", "This service has no token verification key configured")
    client, limited = st.client_of(request)
    reservation = st.auth_failures.reserve(limit_key(client)) if limited else Reservation(None, None, 0)
    if reservation is None:
        raise ApiError(429, "rate_limited", "Too many failed authentication attempts; retry later",
                       headers={"Retry-After": "60"}, audit={"reason": "auth_failure_limit"})
    with reservation:
        return _authenticate(request, credentials, reservation)


def _authenticate(request: Request, credentials: Optional[HTTPAuthorizationCredentials], reservation: Reservation) -> Principal:
    st = request.app.state
    settings = st.settings

    def refuse(reason: str, message: str = "Invalid or expired token", **audit) -> ApiError:
        reservation.settle()                    # a counted authentication failure
        return _denied(reason, message, **audit)

    if credentials is None or not credentials.credentials:
        raise refuse("missing_token", "A Weespas session token is required")
    token = credentials.credentials
    try:
        payload = jwt.decode(token, settings.jwt_public_key, algorithms=[settings.jwt_algorithm], options=_DECODE_OPTIONS)
    except jwt.ExpiredSignatureError:
        raise refuse("expired_token") from None
    except jwt.PyJWTError:
        raise refuse("invalid_token") from None
    # from here on the signature is Weespas's: the subject and a fingerprint of the token may be recorded
    known = {"subject": payload.get("sub") if isinstance(payload.get("sub"), str) else None,
             "token_fp": hashlib.sha256(token.encode()).hexdigest()[:16]}
    if not isinstance(payload.get("sub"), str):
        raise refuse("invalid_subject", **known)
    if payload.get("scope") != settings.jwt_scope:
        raise refuse("wrong_scope", **known)
    problem = _claims_problem(payload, settings)
    if problem:
        raise refuse(problem, **known)
    try:
        answer = st.authority.introspect(token, payload)
    except AuthorityUnavailable:
        # not a credential failure: the reservation is released by the caller's `with`, nothing is counted
        raise ApiError(503, "authorization_unavailable", "Authentication is temporarily unavailable",
                       headers={"Retry-After": "2"}, audit={"reason": "authority_unavailable", **known}) from None
    if answer is None:
        raise refuse("session_inactive", "Session revoked", **known)
    role = answer["role"]
    grant = review_grant(settings, answer["sub"], role, answer.get("capabilities"))
    principal = Principal(subject=answer["sub"], role=role, session_id=answer.get("sid"), is_reviewer=grant != "none",
                          token_sha256=hashlib.sha256(token.encode()).hexdigest(), scope=payload["scope"],
                          authority=answer["authority"], verified_at=time.time(), review_grant=grant,
                          contribution_grant=contribution_grant(settings, answer["sub"], answer.get("capabilities")),
                          db_assertion=answer.get("db_assertion") or _ASSERTION_SOURCE(answer, payload))
    request.state.principal = principal
    return principal


def reviewer(principal: Principal = Depends(authenticate)) -> Principal:
    if not principal.is_reviewer:
        raise ApiError(403, "forbidden", "Identity review is limited to Weespas staff",
                       audit={"reason": "not_identity_reviewer"})
    return principal


def contributor(principal: Principal = Depends(authenticate)) -> Principal:
    if not principal.is_contributor:
        raise ApiError(403, "forbidden", "Data contribution is limited to accounts that were granted it",
                       audit={"reason": "not_data_contributor"})
    return principal
