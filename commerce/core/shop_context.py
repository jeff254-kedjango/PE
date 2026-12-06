"""The shop context of a request (M8 / WP-C8): resolved on the server, enforced by the permission engine.

A membership-bound route (``@declare(<permission>, binding=MEMBERSHIP, scope=shop | business)``) takes
``Depends(authorised)``. For every request it:

  1. reads the route's DECLARED permission — from the route itself, never from the request;
  2. takes the tenant from the PATH (``shop_id`` / ``business_id``: which shop the request is about) and resolves the
     caller's authority there from ``businesses.owner_user_uuid`` and the caller's memberships IN FORCE
     (services/memberships.py) — the caller being the Weespas-verified principal. Nothing in a header, a body field,
     a query parameter or a database setting is trusted for it. Not the Owner and no membership in force — an unknown
     shop, another business's shop, a membership that ended or was revoked a moment ago — is the uniform
     404 ``not-found``: the API never confirms that another tenant's shop or record exists;
  3. evaluates the permission (core/permissions.py): allowed → proceeds; denied → 403 ``permission-denied``;
     approval_required → 403 ``approval-required`` (with the ``approval_id`` to be approved) unless the request
     carries ``X-PE-Approval-Id`` naming a valid approval of exactly this operation (services/authorisation.py);
  4. leaves the attribution row of a sensitive action in the request's transaction: it commits with the action.

The database repeats the tenant boundary for whoever holds the runtime credential (core/rls_governance.py): the
session of the request is bound to the same verified principal (core/tenancy.py), and the policies derive the
membership themselves.

Errors of the governance routes carry ``detail`` as an object: ``{"code": "<word>", ...}``.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Optional

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from PE.commerce.core import permissions as perms
from PE.commerce.core.auth import CommercePrincipal, get_current_principal
from PE.commerce.core.tenancy import scoped_db

APPROVAL_HEADER = "X-PE-Approval-Id"
NOT_FOUND = {"code": "not-found"}


def error(status_code: int, code: str, **extra) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, **{k: v for k, v in extra.items()
                                                                           if v is not None}})


def governance_error(exc) -> HTTPException:
    """services.memberships.GovernanceError / services.authorisation.Refused → the HTTP error."""
    return error(exc.status_code, exc.detail, permission=getattr(exc, "permission", None),
                 approval_id=getattr(exc, "approval_id", None))


@dataclass
class Authorised:
    """The caller's resolved authority for THIS request, after the engine allowed the declared permission."""
    authority: object                       # services.memberships.Authority
    permission: str
    operation_ref: str
    decision: Optional[object] = None       # the pending attribution row (a sensitive action), if any

    def attribute(self, **identifiers) -> None:
        """Add the identifiers of what was acted on to the attribution row (before the action commits)."""
        if self.decision is not None and identifiers:
            self.decision.detail = json.dumps(identifiers, sort_keys=True)


async def _raw_body(request: Request) -> bytes:
    return await request.body()


def authorised(
    request: Request,
    principal: CommercePrincipal = Depends(get_current_principal),
    db: Session = Depends(scoped_db),
    body: bytes = Depends(_raw_body),
    presented_approval: Optional[str] = Header(default=None, alias=APPROVAL_HEADER),
) -> Authorised:
    from PE.commerce.services import authorisation, memberships

    route = request.scope.get("route")
    declared = perms.declared_of(getattr(route, "endpoint", None))
    if declared is None or declared.binding != perms.MEMBERSHIP:
        # a route wired to the engine without a membership-bound declaration: refuse, loudly (a programming error)
        raise HTTPException(status_code=500, detail={"code": "permission-undeclared"})
    if declared.scope == perms.SCOPE_SHOP:
        authority = memberships.shop_authority(db, principal.sub, str(request.path_params.get("shop_id", "")))
    else:
        authority = memberships.business_authority(db, principal.sub,
                                                   str(request.path_params.get("business_id", "")))
    if authority is None:
        raise error(404, "not-found")
    path = request.url.path
    operation_ref = f"{request.method} {path}"
    try:
        decision = authorisation.authorise(
            db, authority, declared.permission, operation_ref=operation_ref,
            digest=authorisation.operation_digest(request.method, path, request.url.query, body),
            operation_detail=body.decode("utf-8", errors="replace") if body else None,
            approval_id=presented_approval or None)
    except authorisation.Refused as exc:
        raise governance_error(exc)
    return Authorised(authority=authority, permission=declared.permission, operation_ref=operation_ref,
                      decision=decision)
