"""Who is asking, and what may they do.

    1. the bearer token is an RS256 token of Weespas, verified with the PUBLIC key: signature, expiry, a subject,
       and the scope this API accepts (a correctly signed token of another kind is refused);
    2. the Weespas session authority says the session is in force NOW and names the account's current role;
    3. the role decides: any signed-in user may look up assets; only a reviewer role (TWIN_REVIEWER_ROLES — Weespas
       staff / admin, 06 §3) sees candidates and match evidence, opens the review queue, reads restricted
       relations and files a decision.

A source identifier, a candidate id or a wsp_id is never an identity of the caller, and a role is never taken
from the request. `professional` is not a reviewer role: Weespas grants it without credential evidence today.

Every failure of 1 or 2 is 401 with one opaque message; a missing permission is 403; no answer from the
authority is 503. When no public key is configured outside production the API refuses every data request (503):
there is no anonymous mode.
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from typing import Optional

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .errors import ApiError
from .session_authority import AuthorityUnavailable

_bearer = HTTPBearer(auto_error=False, description="The RS256 token Weespas mints for a signed-in user")
_DECODE_OPTIONS = {"require": ["exp", "sub"]}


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

    def authorization_evidence(self, request_id: str) -> dict:
        """What a decision records about how its reviewer was authenticated and authorised. No credential."""
        return {"issuer": "weespas", "authority": self.authority, "token_alg": "RS256", "token_scope": self.scope,   # nosec B105: an algorithm name, not a credential
                "token_sha256": self.token_sha256, "session_id": self.session_id, "role_at_decision": self.role,
                "role_source": "weespas session authority (introspection)" if self.authority == "weespas" else
                               "token claim (session authority disabled — not a production mode)",
                "verified_at_unix": round(self.verified_at, 3), "request_id": request_id}


def authenticate(request: Request, credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer)) -> Principal:
    st = request.app.state
    settings = st.settings
    if not settings.auth_configured:
        raise ApiError(503, "authentication_not_configured", "This service has no token verification key configured")
    if credentials is None or not credentials.credentials:
        raise ApiError(401, "unauthenticated", "A Weespas session token is required", headers={"WWW-Authenticate": "Bearer"})
    token = credentials.credentials
    try:
        payload = jwt.decode(token, settings.jwt_public_key, algorithms=[settings.jwt_algorithm], options=_DECODE_OPTIONS)
    except jwt.PyJWTError:
        raise ApiError(401, "unauthenticated", "Invalid or expired token", headers={"WWW-Authenticate": "Bearer"}) from None
    if payload.get("scope") != settings.jwt_scope or not isinstance(payload.get("sub"), str):
        raise ApiError(401, "unauthenticated", "Invalid or expired token", headers={"WWW-Authenticate": "Bearer"})
    try:
        answer = st.authority.introspect(token, payload)
    except AuthorityUnavailable:
        raise ApiError(503, "authorization_unavailable", "Authentication is temporarily unavailable",
                       headers={"Retry-After": "2"}) from None
    if answer is None:
        raise ApiError(401, "unauthenticated", "Session revoked", headers={"WWW-Authenticate": "Bearer"})
    role = answer["role"]
    return Principal(subject=answer["sub"], role=role, session_id=answer.get("sid"), is_reviewer=role in settings.reviewer_roles,
                     token_sha256=hashlib.sha256(token.encode()).hexdigest(), scope=payload["scope"],
                     authority=answer["authority"], verified_at=time.time())


def reviewer(principal: Principal = Depends(authenticate)) -> Principal:
    if not principal.is_reviewer:
        raise ApiError(403, "forbidden", "Identity review is limited to Weespas staff")
    return principal
