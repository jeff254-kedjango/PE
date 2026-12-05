"""Every InSAR data route reaches the Weespas session authority — checked on the REAL route
table: each route's dependency tree must contain require_telemetry_token (which calls
app/session_authority.py), unless it is on the explicit public list (SECURITY.md §11.12)."""
from fastapi.routing import APIRoute

PUBLIC = {("GET", "/health"), ("GET", "/health/authority"),
          ("GET", "/health/dataset")}   # dataset readiness: generation ids + statuses, no data


def _calls(dependant):
    for d in dependant.dependencies:
        yield d.call
        yield from _calls(d)


def test_every_data_route_is_authorized_or_explicitly_public(auth_app):
    import app.auth as auth
    import app.main as main
    unprotected, protected = [], []
    for r in main.app.routes:
        if not isinstance(r, APIRoute):
            continue
        for m in r.methods:
            if auth.require_telemetry_token in set(_calls(r.dependant)):
                protected.append((m, r.path))
            elif (m, r.path) not in PUBLIC:
                unprotected.append(f"{m} {r.path}")
    assert unprotected == []
    assert len(protected) == 7, protected      # 6 → 7: GET /buildings/summaries (M7)
