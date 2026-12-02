"""Every commerce route reaches the weespas session authority — checked on the REAL route table.

Walks app.routes and each route's dependency tree: a route is protected iff the tree contains
get_current_principal (required identity) or the heartbeat's _optional_principal (optional
identity, same verifier + authority). Anything else must be on the explicit public list below —
so a new route added without authorization fails this test instead of shipping (SECURITY.md
§11.12 coverage matrix)."""
from PE.commerce.core.auth import get_current_principal
from PE.commerce.main import app
from PE.commerce.routers.shop_views import _optional_principal
from tests.route_inventory import api_routes

PUBLIC = {("GET", "/health"), ("GET", "/health/authority"),
          ("GET", "/health/ready")}   # readiness probe: dependency status words only (main.py)


def _calls(dependant):
    for d in dependant.dependencies:
        yield d.call
        yield from _calls(d)


def _routes():
    for methods, path, dependant in api_routes(app):     # not app.routes: included routers are lazy entries there
        for m in methods:
            yield m, path, set(_calls(dependant))


def test_every_route_is_authorized_by_the_session_authority_or_explicitly_public():
    unprotected, required, optional = [], 0, 0
    for method, path, calls in _routes():
        if get_current_principal in calls:
            required += 1
        elif _optional_principal in calls:
            optional += 1
        elif (method, path) not in PUBLIC:
            unprotected.append(f"{method} {path}")
    assert unprotected == []
    assert optional == 1
    print(f"\n[commerce coverage] {required} routes require the authority, {optional} optional, "
          f"{len(PUBLIC)} public")
    assert required >= 60
