"""AC-C8-6 — every Commerce route declares a permission; an undeclared route fails (and the application with one
does not start). Checked on the REAL route table, through the framework's own iterator (tests/route_inventory.py).
"""
import pytest
from fastapi import APIRouter, Depends, FastAPI

from PE.commerce.core import permissions as perms
from PE.commerce.core.auth import get_current_principal
from PE.commerce.core.shop_context import authorised
from PE.commerce.main import app
from PE.commerce.routers.shop_views import _optional_principal
from tests.route_inventory import api_routes


def _calls(dependant):
    for d in dependant.dependencies:
        yield d.call
        yield from _calls(d)


def _inventory():
    out = []
    for methods, path, dependant in api_routes(app):
        for method in sorted(methods):
            out.append((method, path, perms.declared_of(dependant.call), set(_calls(dependant))))
    return out


def test_ac_c8_6_every_route_declares_a_permission():
    inventory = _inventory()
    assert len(inventory) >= 90
    undeclared = [f"{m} {p}" for m, p, declared, _ in inventory if declared is None]
    assert undeclared == []
    assert perms.undeclared_routes(app) == []
    # the engine's own enumeration sees the same routes as the suite's
    assert {(m, p) for m, p, _d in perms.route_declarations(app)} == {(m, p) for m, p, _d, _c in inventory}
    by_class = {}
    for _m, _p, declared, _c in inventory:
        key = declared.binding or declared.permission
        by_class[key] = by_class.get(key, 0) + 1
    print(f"\n[commerce permission coverage] {len(inventory)} routes: {by_class}")


def test_ac_c8_6_every_declaration_names_a_catalogue_permission_or_an_access_class():
    for method, path, declared, calls in _inventory():
        where = f"{method} {path}"
        if declared.permission in perms.ACCESS_CLASSES:
            assert declared.binding is None and declared.scope is None, where
        else:
            entry = perms.PERMISSIONS.get(declared.permission)
            assert entry is not None, f"{where} declares an unknown permission {declared.permission}"
            assert not entry.planned, f"{where} declares a permission that is only planned"
            assert declared.binding in perms.BINDINGS, where
        # what a declaration promises about identity is what the route really depends on
        if declared.permission == perms.PUBLIC:
            assert get_current_principal not in calls and path.startswith("/health"), where
        elif _optional_principal in calls:
            assert declared.permission == perms.SELF, where
        else:
            assert get_current_principal in calls, where


def test_ac_c8_6_a_membership_bound_route_is_enforced_by_the_engine_and_names_its_tenant():
    bound = [(m, p, d, c) for m, p, d, c in _inventory() if d.binding == perms.MEMBERSHIP]
    assert len(bound) >= 12
    for method, path, declared, calls in bound:
        where = f"{method} {path}"
        assert authorised in calls, f"{where} declares a membership-bound permission and does not use the engine"
        assert ("{shop_id}" if declared.scope == perms.SCOPE_SHOP else "{business_id}") in path, where
    for method, path, declared, calls in _inventory():
        if declared.binding != perms.MEMBERSHIP:
            assert authorised not in calls, f"{method} {path} uses the engine without a membership-bound declaration"


def test_ac_c8_6_every_permission_in_use_is_declared_by_a_route_and_planned_ones_by_none():
    declared = {d.permission for _m, _p, d, _c in _inventory()}
    # checked inside the service for the role granted / removed, under a route's general permission
    by_service = {"staff.manager.appoint", "staff.manager.remove", "staff.staff.assign", "staff.staff.remove",
                  "staff.approval.read",
                  # OD-30 (2026-12-15): under the route permission staff.member.deactivate (pin extended)
                  "staff.staff.deactivate", "staff.staff.reactivate"}
    for permission in perms.CATALOGUE:
        if permission.planned:
            assert permission.key not in declared, permission.key
        elif permission.key not in by_service:
            assert permission.key in declared, f"{permission.key} is in use by no route (mark it planned or remove it)"


def test_ac_c8_6_an_undeclared_route_fails():
    """A route added without a declaration is found — and an application carrying it refuses to start."""
    router = APIRouter()

    @router.get("/shops/{shop_id}/c8-undeclared")
    def _undeclared(shop_id: str, _p=Depends(get_current_principal)):
        return {}

    @router.get("/c8-declared")
    @perms.declare(perms.DISCOVERY)
    def _declared(_p=Depends(get_current_principal)):
        return {}

    bad = FastAPI()
    bad.include_router(router, prefix="/api/v1")
    assert perms.undeclared_routes(bad) == ["GET /api/v1/shops/{shop_id}/c8-undeclared"]
    with pytest.raises(RuntimeError, match="c8-undeclared"):
        perms.check_routes(bad)

    @bad.get("/c8-direct")
    def _direct():
        return {}

    assert perms.undeclared_routes(bad) == ["GET /api/v1/shops/{shop_id}/c8-undeclared", "GET /c8-direct"]
    perms.check_routes(app)                               # the real application: nothing undeclared


def test_ac_c8_6_a_declaration_cannot_name_what_the_catalogue_does_not_hold():
    with pytest.raises(ValueError, match="unknown permission"):
        perms.declare("catalogue.listing.teleport", binding=perms.OWNER_ACCOUNT)
    # (pin moved by M10 / WP-C10: payments.refund.issue is in use since then; this key is still only planned)
    with pytest.raises(ValueError, match="planned"):
        perms.declare("payments.settlement.manage", binding=perms.MEMBERSHIP, scope=perms.SCOPE_SHOP)
    # M10 / WP-C10: a financial write is declared with the FINANCIAL binding and with nothing else — the general
    # engine (MEMBERSHIP) and the owner-account binding can never carry one; nothing else is FINANCIAL-bound
    for binding in (perms.MEMBERSHIP, perms.OWNER_ACCOUNT):
        with pytest.raises(ValueError, match="financial"):
            perms.declare("payments.refund.issue", binding=binding, scope=perms.SCOPE_SHOP)
    with pytest.raises(ValueError, match="financial"):
        perms.declare("catalogue.listing.update", binding=perms.FINANCIAL, scope=perms.SCOPE_SHOP)
    with pytest.raises(ValueError, match="names its shop"):
        perms.declare("payments.refund.issue", binding=perms.FINANCIAL, scope=perms.SCOPE_BUSINESS)
    with pytest.raises(ValueError, match="bound"):
        perms.declare("catalogue.listing.update")
    with pytest.raises(ValueError, match="scope"):
        perms.declare("catalogue.listing.update", binding=perms.MEMBERSHIP)
    with pytest.raises(ValueError, match="access class"):
        perms.declare(perms.DISCOVERY, binding=perms.MEMBERSHIP)


def test_the_engine_refuses_a_route_wired_to_it_without_a_membership_declaration(db_session):
    """Wiring ``authorised`` into a route that declares no membership-bound permission is a programming error: it
    answers 500 ``permission-undeclared`` — never an unchecked success."""
    from fastapi.testclient import TestClient

    from PE.commerce.core.database import get_db

    from .governance_support import auth
    router = APIRouter()

    @router.get("/shops/{shop_id}/c8-miswired")
    @perms.declare(perms.DISCOVERY)
    def _miswired(shop_id: str, ctx=Depends(authorised)):
        return {"reached": True}

    wrong = FastAPI()
    wrong.include_router(router, prefix="/api/v1")

    def _override_db():
        yield db_session
    wrong.dependency_overrides[get_db] = _override_db
    r = TestClient(wrong, raise_server_exceptions=False).get("/api/v1/shops/x/c8-miswired", headers=auth("c8-anyone"))
    assert r.status_code == 500 and r.json()["detail"] == {"code": "permission-undeclared"}
