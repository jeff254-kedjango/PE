"""Every Weespas route is either authorized by the session authority or explicitly public —
checked on the REAL route table (SECURITY.md §11.12 coverage matrix).

A route is authorized iff its dependency tree contains one of the authority's dependencies:
get_current_user (and require_role(...) built on it), get_current_user_optional, or
require_insar_telemetry_principal. Service-to-service routes authenticate a SERVICE, not a user
session, and are listed separately. Everything else must be on PUBLIC — a new route added without
authorization fails this test instead of shipping."""
from PE.weespas.main import app
from PE.weespas.routers.commerce import _require_service_secret
from PE.weespas.services.auth_service import (
    get_current_user, get_current_user_optional, require_insar_telemetry_principal,
)
from tests.route_inventory import api_routes

API = "/api/v1"
PUBLIC = {
    ("GET", "/health"), ("GET", "/health/authority"), ("GET", "/health/revocation"), ("GET", "/"),
    ("GET", "/health/ready"),        # readiness probe: dependency status words, no data (core/health.py)
    # sign-up / sign-in / codes: before any session exists
    ("POST", f"{API}/auth/register"), ("POST", f"{API}/auth/register/verify"),
    ("POST", f"{API}/auth/register/resend"), ("POST", f"{API}/auth/login"),
    ("POST", f"{API}/auth/verify-otp"), ("POST", f"{API}/auth/resend-otp"),
    # public catalogue
    ("GET", f"{API}/agents/public"), ("GET", f"{API}/agents/public/{{agent_id}}"),
    ("GET", f"{API}/agents/public/{{agent_id}}/properties"),
    ("GET", f"{API}/properties/search/query"), ("GET", f"{API}/properties/nearby"),
    ("GET", f"{API}/properties/categories"), ("GET", f"{API}/properties/featured"),
    ("POST", f"{API}/properties/related"), ("POST", f"{API}/properties/filter"),
    ("GET", f"{API}/billing/tiers"), ("POST", f"{API}/contact"),
    # analytics cookie only (no identity); M-Pesa callback (body = lookup key, re-queried)
    ("POST", f"{API}/sessions/geo"), ("POST", f"{API}/billing/mpesa/callback"),
}
# Authenticate a calling SERVICE by its own secret (no user session involved).
SERVICE = {("POST", f"{API}/commerce/users/lookup"),
           ("POST", "/internal/auth/introspect"), ("GET", "/internal/auth/health"),
           # Commerce M10 / WP-C10: the receipt-notice consumer, by Commerce's own service secret
           # (routers/internal_commerce.py; tests/test_commerce_receipt_consumer.py proves the dependency)
           ("POST", "/internal/commerce/receipt-issued"),
           ("GET", "/metrics")}       # the metrics scraper, by METRICS_TOKEN (core/metrics.py); off when unset
DOCS = {"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"}


def _calls(dependant):
    for d in dependant.dependencies:
        yield d.call
        yield from _calls(d)


def test_every_route_is_authorized_by_the_session_authority_or_explicitly_public():
    counts = {"required": 0, "optional": 0, "telemetry": 0}
    unprotected = []
    for methods, path, dependant in api_routes(app):     # not app.routes: included routers are lazy entries there
        if path in DOCS:
            continue
        calls = set(_calls(dependant))
        for m in methods:
            if get_current_user in calls:
                counts["required"] += 1
            elif require_insar_telemetry_principal in calls:
                counts["telemetry"] += 1
            elif get_current_user_optional in calls:
                counts["optional"] += 1
            elif (m, path) in SERVICE:
                if path.startswith(API):
                    assert _require_service_secret in calls, path
            elif (m, path) not in PUBLIC:
                unprotected.append(f"{m} {path}")
    assert unprotected == []
    # + GET /insar/shops/by-building (M5.2 Workstream 2), GET /insar/shops/by-buildings; + the eight M11 / WP-C11
    # discovery routes GET /insar/discovery/{neighbourhoods,shops,products,buildings,street,shops/{shop_id},
    # compare/{shop_id},dev/placements} (round 3 added neighbourhoods, shops, products and the development-only
    # dev/placements for the Twin discovery workbench)
    assert counts["telemetry"] == 15
    print(f"\n[weespas coverage] {counts} + {len(SERVICE)} service-to-service + {len(PUBLIC)} public")
