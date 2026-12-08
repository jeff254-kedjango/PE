"""Branch profile, settings and opening hours (M9 / WP-C9, F-18 / F-24).

    GET    /shops/{shop_id}/branch                         members: the branch (profile, location, settings, hours)
    PATCH  /shops/{shop_id}/branch/profile                 shop_profile.profile.update
    PATCH  /shops/{shop_id}/branch/location                shop_profile.location.update (details only — never the point)
    PATCH  /shops/{shop_id}/settings                       shop_profile.settings.manage
    PUT    /shops/{shop_id}/hours                          shop_profile.hours.manage (the weekly schedule, replaced)
    PUT    /shops/{shop_id}/hours/exceptions/{on_date}     shop_profile.hours.manage
    DELETE /shops/{shop_id}/hours/exceptions/{on_date}     shop_profile.hours.manage
    GET    /shops/{shop_id}/hours                          discovery: published hours, "open now", next change

The shop in the path is resolved against the caller's authority on the server (core/shop_context.py): not the Owner
and no membership in force → the uniform 404. One branch's records are keyed by its own ``shop_id``. The contract:
docs/commerce/shop-operations.md §4.
"""
from datetime import date, datetime
from typing import Optional

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from PE.commerce.core.auth import CommercePrincipal, get_current_principal, require_scope
from PE.commerce.core.permissions import DISCOVERY, MEMBERSHIP, SCOPE_SHOP, declare
from PE.commerce.core.shop_context import Authorised, authorised
from PE.commerce.core.tenancy import scoped_db
from PE.commerce.schemas import operations as schemas
from PE.commerce.services import branches
from PE.commerce.services.operations import OperationError, http_error

router = APIRouter(tags=["branches"])

_require_write = require_scope("create:trades")      # the scope of every seller / member write (as in M7 / M8)


def _run(db: Session, fn):
    """Run a service call; a refusal ends the request's transaction (nothing the request left pending — the
    attribution row of an action that was NOT performed included — is kept) and becomes the error envelope."""
    try:
        return fn()
    except OperationError as exc:
        db.rollback()
        raise http_error(exc)


@router.get("/shops/{shop_id}/branch", response_model=schemas.BranchOut)
@declare("shop_profile.storefront.read", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def get_branch(shop_id: str, db: Session = Depends(scoped_db), ctx: Authorised = Depends(authorised)):
    return _run(db, lambda: branches.branch(db, ctx.authority))


@router.patch("/shops/{shop_id}/branch/profile", response_model=schemas.BranchOut)
@declare("shop_profile.profile.update", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def update_branch_profile(shop_id: str, body: schemas.BranchProfileUpdate, db: Session = Depends(scoped_db),
                          ctx: Authorised = Depends(authorised),
                          _principal: CommercePrincipal = Depends(_require_write)):
    """The published profile of THIS branch. Never the handle, the point or the building association."""
    values = body.provided()
    ctx.attribute(shop_id=shop_id, fields=sorted(values))
    return _run(db, lambda: branches.update_profile(db, ctx.authority, values))


@router.patch("/shops/{shop_id}/branch/location", response_model=schemas.BranchOut)
@declare("shop_profile.location.update", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def update_branch_location(shop_id: str, body: schemas.BranchLocationUpdate, db: Session = Depends(scoped_db),
                           ctx: Authorised = Depends(authorised),
                           _principal: CommercePrincipal = Depends(_require_write)):
    """Floor, unit, shop number, entrance, wayfinding. The point and the building are not accepted here."""
    values = body.provided()
    ctx.attribute(shop_id=shop_id, fields=sorted(values))
    return _run(db, lambda: branches.update_location_details(db, ctx.authority, values))


@router.patch("/shops/{shop_id}/settings", response_model=schemas.BranchOut)
@declare("shop_profile.settings.manage", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def update_settings(shop_id: str, body: schemas.SettingsUpdate, db: Session = Depends(scoped_db),
                    ctx: Authorised = Depends(authorised),
                    _principal: CommercePrincipal = Depends(_require_write)):
    values = body.provided()
    ctx.attribute(shop_id=shop_id, fields=sorted(values))
    return _run(db, lambda: branches.update_settings(db, ctx.authority, values))


@router.put("/shops/{shop_id}/hours", response_model=schemas.BranchOut)
@declare("shop_profile.hours.manage", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def put_hours(shop_id: str, body: schemas.WeeklyHoursPut, db: Session = Depends(scoped_db),
              ctx: Authorised = Depends(authorised), _principal: CommercePrincipal = Depends(_require_write)):
    ctx.attribute(shop_id=shop_id, intervals=len(body.weekly))
    return _run(db, lambda: branches.replace_weekly(db, ctx.authority,
                                                [(i.weekday, i.opens, i.closes) for i in body.weekly]))


@router.put("/shops/{shop_id}/hours/exceptions/{on_date}", response_model=schemas.BranchOut)
@declare("shop_profile.hours.manage", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def put_hours_exception(shop_id: str, on_date: date, body: schemas.HoursExceptionPut,
                        db: Session = Depends(scoped_db), ctx: Authorised = Depends(authorised),
                        _principal: CommercePrincipal = Depends(_require_write)):
    ctx.attribute(shop_id=shop_id, on_date=on_date.isoformat(), closed=body.closed)
    return _run(db, lambda: branches.put_exception(db, ctx.authority, on_date, closed=body.closed, opens=body.opens,
                                               closes=body.closes, note=body.note))


@router.delete("/shops/{shop_id}/hours/exceptions/{on_date}", status_code=204)
@declare("shop_profile.hours.manage", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def delete_hours_exception(shop_id: str, on_date: date, db: Session = Depends(scoped_db),
                           ctx: Authorised = Depends(authorised),
                           _principal: CommercePrincipal = Depends(_require_write)):
    ctx.attribute(shop_id=shop_id, on_date=on_date.isoformat(), removed=True)
    _run(db, lambda: branches.delete_exception(db, ctx.authority, on_date))
    return Response(status_code=204)


@router.get("/shops/{shop_id}/hours", response_model=schemas.PublicHoursOut)
@declare(DISCOVERY)
def public_hours(shop_id: str, at: Optional[datetime] = Query(default=None), db: Session = Depends(scoped_db),
                 _principal: CommercePrincipal = Depends(get_current_principal)):
    """Published opening hours of a shop, whether it is open now, and when that next changes — evaluated in the
    shop's timezone (core/opening_hours.py). 404 for an unknown shop."""
    return _run(db, lambda: branches.public_hours(db, shop_id, at))
