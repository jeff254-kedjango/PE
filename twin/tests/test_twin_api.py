"""M5.2 Workstream 1, deliverable F — the twin API: identity and spatial lookup, input validation, authentication and
role-based authorisation, restricted-data isolation, pagination and bounds, replay protection and audit — and the
mandatory end-to-end identity-resolution workflow through the API (test_end_to_end_identity_resolution_workflow).

A disposable database and a TEST authorization context (tests/api_support.py); SYNTHETIC fixtures."""
from __future__ import annotations

import datetime as dt
import json

import httpx
import pytest

from PE.twin.api import config as api_config
from PE.twin.api.session_authority import AuthorityUnavailable, SessionAuthority
from PE.twin.db import ConfigurationError
from PE.twin.identity import hierarchy as H
from PE.twin.identity import importer as I
from PE.twin.migrate import latest_version as _latest_version
from PE.twin.identity import keys as K
from PE.twin.identity import lifecycle as L
from PE.twin.identity import matching as M
from PE.twin.identity import registration as R

from .api_support import Api, SCOPE, api, keys, mint, wait_for  # noqa: F401
from .operations_support import (MS_SCENARIO, REVIEWER_POLICY, SCENARIO, STRICT_POLICY, SYSTEM_POLICY, ops, point,  # noqa: F401
                                 simulated_provenance, ws1_runs, ws1_template)
from .test_identity_matching import setup_scenarios
from .test_identity_registry_ops import match, register


def bearer(token: str) -> dict:
    return {"Authorization": "Bearer " + token}


def bbox_around(box, pad_m: float = 30.0) -> str:
    lon, lat = point(box)
    d = pad_m / 111_000
    return f"{lon - d:.7f},{lat - d:.7f},{lon + d:.7f},{lat + d:.7f}"


def err(r) -> tuple:
    body = r.json()
    assert set(body) == {"error"} and body["error"]["request_id"] and body["error"]["message"]
    assert r.headers["X-Request-ID"] == body["error"]["request_id"]
    return r.status_code, body["error"]["code"]


# ---- authentication -------------------------------------------------------------------------------------------------
def test_every_data_path_needs_a_weespas_session(api, keys):
    paths = ["/v1/me", "/v1/assets?lon=36.8&lat=-1.29", "/v1/assets/wsp:building:01M8HR6FWM27TH6T93MWHCHKDC",
             "/v1/assets/wsp:building:01M8HR6FWM27TH6T93MWHCHKDC/xrefs", "/v1/assets/wsp:building:01M8HR6FWM27TH6T93MWHCHKDC/lineage",
             "/v1/assets/wsp:building:01M8HR6FWM27TH6T93MWHCHKDC/hierarchy", "/v1/match-proposals", "/v1/review-queue",
             "/v1/xrefs/resolve?source_id=footprints.osm&external_id=way/1", "/v1/adjudications/00000000-0000-0000-0000-000000000000"]
    for path in paths:
        r = api.client.get(path)
        assert err(r) == (401, "unauthenticated") and r.headers["WWW-Authenticate"] == "Bearer", path
    assert err(api.client.post("/v1/assets/search", json={"geometry": {"type": "Point", "coordinates": [36.8, -1.29]}})) == (
        401, "unauthenticated")
    assert err(api.client.post("/v1/match-proposals/00000000-0000-0000-0000-000000000000/adjudications", json={})) == (
        401, "unauthenticated")
    bad = {
        "garbage": "not-a-jwt",
        "expired": mint(keys, ttl_s=-5),
        "another signer": mint(keys, key=keys["foreign_private"]),
        "another scope": mint(keys, scope="commerce_trade"),
        "no scope": mint(keys, scope=None),
        "HS256 signed with the public key (algorithm confusion)": None,
        "no subject": mint(keys, sub=None),
    }
    import jwt as pyjwt
    try:
        bad["HS256 signed with the public key (algorithm confusion)"] = pyjwt.encode(
            {"sub": "weespas-user-0042", "scope": SCOPE, "role": "admin", "exp": dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=5)},
            keys["public"], algorithm="HS256")
    except Exception:                                             # noqa: BLE001 — PyJWT refuses to HMAC with a PEM key: equally fine
        bad.pop("HS256 signed with the public key (algorithm confusion)")
    calls = api.authority.calls
    for name, token in bad.items():
        r = api.client.get("/v1/me", headers=bearer(token))
        assert err(r) == (401, "unauthenticated"), name
        assert r.json()["error"]["message"] == "Invalid or expired token", name      # one opaque message: no oracle
    assert api.authority.calls == calls                           # a token that fails offline never reaches the authority
    assert api.client.get("/v1/me", headers={"Authorization": "Basic dXNlcjpwYXNz"}).status_code == 401
    # liveness and readiness are the only anonymous paths, and they disclose nothing about data
    assert api.client.get("/healthz").json() == {"status": "ok", "version": "1.0.0"}
    ready = api.client.get("/readyz")
    assert ready.status_code == 200 and ready.json()["checks"]["database"]["schema_version"] == _latest_version()
    assert set(ready.json()["checks"]) == {"database", "session_authority", "reviewer_write_path", "token_verification"}


def test_the_session_authority_decides_on_every_request_and_the_api_fails_closed(api, keys):
    token = mint(keys)
    assert api.client.get("/v1/me", headers=bearer(token)).json() == {
        "subject": "weespas-user-0042", "role": "staff", "is_reviewer": True, "reviewer_roles": ["staff", "admin"],
        "review_grant": "role",                 # development: the role alone (residual hardening: explicit in production)
        "permissions": ["assets:read", "candidates:read", "proposals:read", "review-queue:read", "adjudications:write", "restricted:read"]}
    before = api.authority.calls
    for _ in range(3):
        assert api.client.get("/v1/me", headers=bearer(token)).status_code == 200
    assert api.authority.calls == before + 3                      # asked every time: nothing is cached
    # the role is the authority's answer NOW, never the token's claim
    api.authority.account("weespas-user-0042", "user")            # staff role withdrawn after the token was minted
    me = api.client.get("/v1/me", headers=bearer(token)).json()
    assert (me["role"], me["is_reviewer"], me["permissions"]) == ("user", False, ["assets:read"])
    assert err(api.client.get("/v1/review-queue", headers=bearer(token))) == (403, "forbidden")
    forged = mint(keys, "weespas-user-0007", role="admin")         # a user's token CLAIMING admin
    assert api.client.get("/v1/me", headers=bearer(forged)).json()["role"] == "user"
    assert err(api.client.get("/v1/review-queue", headers=bearer(forged))) == (403, "forbidden")
    # a revoked session, a signed-out device, an unknown account: 401
    api.authority.account("weespas-user-0042", "staff", active=False)
    r = api.client.get("/v1/me", headers=bearer(token))
    assert err(r) == (401, "unauthenticated") and r.json()["error"]["message"] == "Session revoked"
    api.authority.account("weespas-user-0042", "staff", sid="another-device")
    assert err(api.client.get("/v1/me", headers=bearer(token))) == (401, "unauthenticated")
    assert err(api.client.get("/v1/me", headers=bearer(mint(keys, "nobody")))) == (401, "unauthenticated")
    # no answer from the authority: 503 — for reads and for writes — never admission
    api.authority.account("weespas-user-0042", "staff")
    api.authority.down = True
    r = api.client.get("/v1/review-queue", headers=bearer(token))
    assert err(r) == (503, "authorization_unavailable") and r.headers["Retry-After"] == "2"
    assert err(api.client.get("/v1/assets?lon=36.8&lat=-1.29", headers=bearer(token))) == (503, "authorization_unavailable")
    assert api.client.get("/readyz").status_code == 503
    api.authority.down = False
    assert api.client.get("/v1/review-queue", headers=bearer(token)).status_code == 200


def test_the_real_authority_client_speaks_the_weespas_protocol_and_fails_closed():
    seen = {}

    def weespas(request: httpx.Request) -> httpx.Response:
        seen["path"], seen["secret"] = request.url.path, request.headers.get("x-service-secret")
        seen["body"] = json.loads(request.content) if request.content else None
        return seen["answer"]
    auth = SessionAuthority("http://weespas.internal:8000/", "twin-secret", transport=httpx.MockTransport(weespas))
    payload = {"sub": "u-1", "sid": "s-1"}
    seen["answer"] = httpx.Response(200, json={"active": True, "sub": "u-1", "sid": "s-1", "ae": 0, "role": "staff"})
    # M7 security hardening: the answer may carry the authority's DATABASE assertion (none in this answer), and the
    # request names THIS process's presenter key, which the authority binds into it (ops/db/assertions.py)
    from PE.ops.db import assertions as DBA
    assert auth.introspect("the-token", payload) == {"sub": "u-1", "sid": "s-1", "role": "staff", "authority": "weespas",
                                                     "capabilities": (), "db_assertion": None}   # Weespas sends no capabilities today
    assert (seen["path"], seen["secret"], seen["body"]) == ("/internal/auth/introspect", "twin-secret",
                                                            {"token": "the-token", "cnf": DBA.process_presenter().jwk()})
    seen["answer"] = httpx.Response(200, json={"active": True, "sub": "u-1", "sid": "s-1", "ae": 0, "role": "staff",
                                               "db_assertion": "a" * 40})
    assert auth.introspect("the-token", payload)["db_assertion"] == "a" * 40
    seen["answer"] = httpx.Response(200, json={"active": True, "sub": "u-1", "sid": "s-1", "ae": 0, "role": "staff",
                                               "db_assertion": 7})        # a malformed assertion: no answer (fail closed)
    with pytest.raises(AuthorityUnavailable):
        auth.introspect("the-token", payload)
    seen["answer"] = httpx.Response(200, json={"active": False})
    assert auth.introspect("the-token", payload) is None
    for answer in (httpx.Response(200, json={"active": True, "sub": "someone-else", "sid": "s-1", "role": "admin"}),   # another subject
                   httpx.Response(200, json={"active": True, "sub": "u-1", "sid": "other", "role": "admin"}),           # another session
                   httpx.Response(200, json={"active": True, "sub": "u-1", "sid": "s-1"}),                              # no role
                   httpx.Response(200, json={"active": "yes"}), httpx.Response(200, content=b"not json"),
                   httpx.Response(401, json={"detail": "Invalid service credentials"}), httpx.Response(503), httpx.Response(500)):
        seen["answer"] = answer
        with pytest.raises(AuthorityUnavailable):
            auth.introspect("the-token", payload)

    def unreachable(request):
        raise httpx.ConnectError("refused")
    with pytest.raises(AuthorityUnavailable):
        SessionAuthority("http://weespas.internal", "s", transport=httpx.MockTransport(unreachable)).introspect("t", payload)
    with pytest.raises(AuthorityUnavailable, match="not configured"):
        SessionAuthority("", "", required=True).introspect("t", payload)
    # (+ one active and one unavailable: the two database-assertion answers above)
    assert auth.stats() == {"decisions": 12, "active": 2, "inactive": 1, "unavailable": 9}
    seen["answer"] = httpx.Response(200, json={"status": "ok"})
    assert auth.health() == (True, "ok") and (seen["path"], seen["secret"]) == ("/internal/auth/health", "twin-secret")
    seen["answer"] = httpx.Response(503)
    assert auth.health() == (False, "unavailable (status 503)")


def test_configuration_is_refused_when_it_would_weaken_authentication(keys, tmp_path):
    base = {"TWIN_ENV": "production", "TWIN_JWT_PUBLIC_KEY_PATH": str(keys["public_path"]), "TWIN_JWT_SCOPE": SCOPE,
            "TWIN_WEESPAS_URL": "https://weespas.internal:8010", "TWIN_WEESPAS_INTROSPECTION_SECRET": "x" * 40}
    s = api_config.load(base)
    assert s.production and s.authority_required and s.reviewer_roles == ("staff", "admin") and s.jwt_algorithm == "RS256"
    private = tmp_path / "private.pem"
    private.write_text(keys["private"])
    for change, msg in (({"TWIN_JWT_ALGORITHM": "HS256"}, "must be RS256"),
                        ({"TWIN_SESSION_AUTHORITY": "disabled"}, "not allowed in production"),
                        ({"TWIN_WEESPAS_URL": "http://weespas.internal:8000"}, "must be https in production"),
                        ({"TWIN_JWT_PUBLIC_KEY_PATH": ""}, "TWIN_JWT_PUBLIC_KEY_PATH is not set"),
                        ({"TWIN_JWT_PUBLIC_KEY_PATH": str(private)}, "PUBLIC key"),
                        ({"TWIN_JWT_PUBLIC_KEY_PATH": str(tmp_path / "missing.pem")}, "cannot be read"),
                        ({"TWIN_JWT_SCOPE": ""}, "TWIN_JWT_SCOPE is not set"),
                        ({"TWIN_WEESPAS_INTROSPECTION_SECRET": ""}, "TWIN_WEESPAS_URL / TWIN_WEESPAS_INTROSPECTION_SECRET"),
                        ({"TWIN_REVIEWER_ROLES": "staff,professional"}, "must not include 'professional'"),
                        ({"TWIN_REVIEWER_ROLES": " , "}, "TWIN_REVIEWER_ROLES is empty"),
                        ({"TWIN_API_CORS_ORIGINS": "*"}, "must list origins"),
                        ({"TWIN_API_MAX_BBOX_KM2": "100000"}, "must be between"),
                        ({"TWIN_SESSION_AUTHORITY": "sometimes"}, "must be 'required' or 'disabled'")):
        with pytest.raises(ConfigurationError, match=msg):
            api_config.load({**base, **change})


def test_without_a_verification_key_nothing_is_served(ops, keys):
    a = Api(ops, keys, env={"TWIN_JWT_PUBLIC_KEY_PATH": ""})
    try:
        assert err(a.client.get("/v1/me", headers=a.staff())) == (503, "authentication_not_configured")
        assert err(a.client.get("/v1/assets?lon=36.8&lat=-1.29")) == (503, "authentication_not_configured")
        assert a.client.get("/readyz").status_code == 503
    finally:
        a.close()


# ---- identity and spatial lookup -----------------------------------------------------------------------------------
def test_lookup_by_permanent_identity(api):
    s = setup_scenarios(api.ops)
    a = s["assets"]["FAR"]
    r = api.get(f"/v1/assets/{a.wsp_id}")
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store" and "app;dur=" in r.headers["Server-Timing"]
    body = r.json()
    assert (body["wsp_id"], body["kind"], body["status"], body["origin_class"]) == (a.wsp_id, "building", "active", "simulated")
    assert body["identity"] == {"wsp_id": a.wsp_id, "status": "active", "created_at": body["created_at"], "issued_at": body["issued_at"],
                                "valid_from": None, "valid_to": None, "permanent": True, "successors": [], "current": [a.wsp_id]}
    assert body["geometry"]["type"] == "Polygon" and body["geometry_version"] == 1 and "asset_uid" not in body
    assert body["provenance"]["source_id"] == "footprints.google_open_buildings" and body["provenance"]["rests_on_simulation"] is True
    assert body["provenance"]["review_state"] == "unreviewed"
    assert (body["open_source_references"], body["geometry_versions"], body["lineage_events"]) == (1, 1, 0)
    assert body["admission"]["candidate_id"] == api.ops.candidate("FAR")           # reviewers see what the identity rests on
    assert "admission" not in api.get(f"/v1/assets/{a.wsp_id}", headers=api.user()).json()
    # coordinates leave with 7 decimals, lon/lat
    lon, lat = body["geometry"]["coordinates"][0][0]
    assert 36.8 < lon < 36.83 and -1.3 < lat < -1.27 and len(str(lon).split(".")[1]) <= 7
    # unknown and malformed identifiers
    assert err(api.get("/v1/assets/wsp:building:00000000000000000000000000")) == (404, "not_found")
    for bad in ("building-17", "wsp:building:short", "wsp:Building:01M8HR6FWM27TH6T93MWHCHKDC", "17", "m4cand:fda68339fde2:7938b373b6869ffaeb21",
                "wsp:building:01M8HR6FWM27TH6T93MWHCHKDI"):
        assert err(api.get(f"/v1/assets/{bad}")) == (422, "invalid_input"), bad
    # references, versions, lineage, attributes
    x = api.get(f"/v1/assets/{a.wsp_id}/xrefs").json()
    (ref,) = x["items"]
    assert (ref["source_id"], ref["source_version"], ref["open"], ref["match_method"], ref["licence_verified"]) == (
        "footprints.google_open_buildings", "v3", True, "m4_candidate_member", False)
    assert ref["external_id"].startswith("srk1:") and ref["source_native_id"] and x["next_cursor"] is None
    v = api.get(f"/v1/assets/{a.wsp_id}/geometry-versions").json()["versions"]
    assert [(g["version"], g["current"]) for g in v] == [(1, True)] and len(v[0]["geometry_sha256"]) == 64 and 90 < v[0]["area_m2"] < 110
    assert api.get(f"/v1/assets/{a.wsp_id}/lineage").json() == {"wsp_id": a.wsp_id, "status": "active", "events": [], "successors": []}
    assert api.get(f"/v1/assets/{a.wsp_id}/attributes").json()["attributes"] == []
    # an external identifier resolves to the identity it refers to — and is itself never one
    res = api.get("/v1/xrefs/resolve", source_id=ref["source_id"], external_id=ref["external_id"]).json()
    assert [(x["wsp_id"], x["open"]) for x in res["assets"]] == [(a.wsp_id, True)] and "never a permanent identity" in res["note"]
    assert api.get("/v1/xrefs/resolve", source_id="footprints.osm", external_id="way/does-not-exist").json()["assets"] == []
    assert err(api.get("/v1/xrefs/resolve", source_id="x'; DROP TABLE asset; --", external_id="1")) == (422, "invalid_input")


def test_spatial_lookup_returns_stable_identities_for_map_selection(api):
    s = setup_scenarios(api.ops)
    far = s["assets"]["FAR"]
    lon, lat = point(SCENARIO["FAR"])
    hit = api.get("/v1/assets", lon=lon, lat=lat, radius_m=5).json()
    assert [f["wsp_id"] for f in hit["features"]] == [far.wsp_id] and hit["count"] == 1 and hit["next_cursor"] is None
    f = hit["features"][0]
    assert set(f) == {"wsp_id", "kind", "status", "geometry_version", "geometry", "provenance"} and f["kind"] == "building"
    assert hit["bounds"] == {"limit": 500, "max_features": 1000, "max_bbox_km2": 1.0, "max_point_radius_m": 500.0, "crs": "EPSG:4326",
                             "kinds": ["building"]}
    # the same building by bounding box and by geometry: the same identifier every time (stable selection key)
    box = api.get("/v1/assets", bbox=bbox_around(SCENARIO["FAR"], 20)).json()
    assert [x["wsp_id"] for x in box["features"]] == [far.wsp_id]
    d = 8 / 111_000
    poly = {"type": "Polygon", "coordinates": [[[lon - d, lat - d], [lon + d, lat - d], [lon + d, lat + d], [lon - d, lat + d], [lon - d, lat - d]]]}
    assert [x["wsp_id"] for x in api.post("/v1/assets/search", {"geometry": poly}).json()["features"]] == [far.wsp_id]
    assert [x["wsp_id"] for x in api.post("/v1/assets/search", {"geometry": {"type": "Point", "coordinates": [lon, lat]},
                                                                "radius_m": 5}).json()["features"]] == [far.wsp_id]
    assert api.get("/v1/assets", lon=lon + 0.01, lat=lat, radius_m=5).json()["features"] == []          # nothing there: an empty answer
    # a plain signed-in user may look up assets too — the same identifiers
    assert [x["wsp_id"] for x in api.get("/v1/assets", headers=api.user(), lon=lon, lat=lat, radius_m=5).json()["features"]] == [far.wsp_id]
    # an identity that ended is not offered for selection by default, but is found when asked for — and by its id
    w = api.ops.worker()
    L.demolish(w, far.wsp_id, actor="county", reason="demolished (synthetic)", effective_date=dt.date(2026, 10, 1))
    w.dispose()
    assert api.get("/v1/assets", lon=lon, lat=lat, radius_m=5).json()["features"] == []
    for status in ("demolished", "any"):
        got = api.get("/v1/assets", lon=lon, lat=lat, radius_m=5, status=status).json()["features"]
        assert [(x["wsp_id"], x["status"]) for x in got] == [(far.wsp_id, "demolished")]
    gone = api.get(f"/v1/assets/{far.wsp_id}").json()
    assert gone["identity"]["status"] == "demolished" and gone["identity"]["valid_to"] == "2026-10-01" and gone["identity"]["current"] == []


def test_spatial_input_is_validated_and_bounded(api):
    setup_scenarios(api.ops)
    for params, expect in (
            ({}, (400, "invalid_request")),
            ({"bbox": "36.8,-1.3,36.81,-1.29", "lon": 36.8, "lat": -1.29}, (400, "invalid_request")),
            ({"lon": 36.8}, (400, "invalid_request")),
            ({"bbox": "36.8,-1.3,36.81"}, (422, "invalid_input")),
            ({"bbox": "a,b,c,d"}, (422, "invalid_input")),
            ({"bbox": "36.81,-1.3,36.8,-1.29"}, (422, "invalid_input")),                 # east < west
            ({"bbox": "36.8,-1.29,36.81,-1.3"}, (422, "invalid_input")),                 # north < south
            ({"bbox": "-181,-1.3,36.81,-1.29"}, (422, "invalid_input")),
            ({"bbox": "36.8,-1.3,36.81,91"}, (422, "invalid_input")),
            ({"bbox": "nan,-1.3,36.81,-1.29"}, (422, "invalid_input")),
            ({"bbox": "36.8,-1.3,inf,-1.29"}, (422, "invalid_input")),
            ({"bbox": "36.70,-1.40,36.90,-1.20"}, (413, "query_too_large")),             # ≈ 490 km²
            ({"lon": 181, "lat": 0}, (422, "invalid_input")), ({"lon": 36.8, "lat": -91}, (422, "invalid_input")),
            ({"lon": 36.8, "lat": -1.29, "radius_m": 0}, (422, "invalid_input")),
            ({"lon": 36.8, "lat": -1.29, "radius_m": 5000}, (422, "invalid_input")),
            ({"lon": 36.8, "lat": -1.29, "status": "provisional"}, (422, "invalid_input")),
            ({"lon": 36.8, "lat": -1.29, "limit": 0}, (422, "invalid_input")),
            ({"lon": 36.8, "lat": -1.29, "cursor": "not-a-cursor"}, (422, "invalid_input")),
            ({"lon": "36.8; DROP TABLE asset", "lat": -1.29}, (422, "invalid_input"))):
        assert err(api.get("/v1/assets", **params)) == expect, params
    big = api.get("/v1/assets", bbox="36.70,-1.40,36.90,-1.20").json()["error"]["details"]
    assert big["max_km2"] == 1.0 and big["area_km2"] > 400
    ring = [[36.80, -1.29], [36.801, -1.29], [36.801, -1.289], [36.80, -1.289], [36.80, -1.29]]
    for body, expect in (
            ({"geometry": {"type": "LineString", "coordinates": ring}}, (422, "invalid_input")),
            ({"geometry": {"type": "Polygon"}}, (422, "invalid_input")),
            ({"geometry": "POLYGON((0 0,1 0,1 1,0 0))"}, (422, "invalid_input")),
            ({"geometry": {"type": "Polygon", "coordinates": [[[36.8, -1.29], [36.801, -1.289], [36.801, -1.29], [36.8, -1.289], [36.8, -1.29]]]}},
             (422, "invalid_input")),                                                    # self-intersecting
            ({"geometry": {"type": "Polygon", "coordinates": [ring[:3]]}}, (422, "invalid_input")),      # not closed
            ({"geometry": {"type": "Polygon", "coordinates": "x"}}, (422, "invalid_input")),
            ({"geometry": {"type": "Polygon", "coordinates": [[[400, 0], [401, 0], [401, 1], [400, 1], [400, 0]]]}}, (422, "invalid_input")),
            ({"geometry": {"type": "Polygon", "coordinates": [ring], "crs": {"type": "name", "properties": {"name": "EPSG:3857"}}}},
             (422, "invalid_input")),                                                    # a foreign CRS is not silently reinterpreted
            ({"geometry": {"type": "Polygon", "coordinates": [[[36.7, -1.4], [36.9, -1.4], [36.9, -1.2], [36.7, -1.2], [36.7, -1.4]]]}},
             (413, "query_too_large")),
            ({"geometry": {"type": "Polygon", "coordinates": [ring]}, "radius_m": 10}, (422, "invalid_input")),
            ({"geometry": {"type": "Polygon", "coordinates": [ring]}, "unknown": 1}, (422, "invalid_input")),
            ({"geometry": {"type": "Polygon", "coordinates": [ring]}, "limit": -3}, (422, "invalid_input")),
            ({}, (422, "invalid_input"))):
        assert err(api.post("/v1/assets/search", body)) == expect, body
    many = [[36.80 + i * 1e-7, -1.29 + (i % 2) * 1e-7] for i in range(2100)]
    many.append(many[0])
    r = api.post("/v1/assets/search", {"geometry": {"type": "Polygon", "coordinates": [many]}})
    assert r.status_code in (413, 422)                                                   # too many vertices (or invalid): never evaluated
    assert api.post("/v1/assets/search", {"geometry": {"type": "Polygon", "coordinates": [ring]}}).status_code == 200
    assert api.ops.scalar("SELECT count(*) FROM asset") > 30                              # nothing above reached the data


def test_pagination_is_keyset_bounded_and_complete(api):
    setup_scenarios(api.ops)
    # the scenario row: several buildings inside one bounded box
    lon0, lat0 = point(SCENARIO["SPLIT"])
    lon1, lat1 = point(SCENARIO["FAR"])
    bbox = f"{lon0 - 0.0005:.6f},{lat0 - 0.0004:.6f},{lon1 + 0.0005:.6f},{lat1 + 0.0004:.6f}"
    everything = api.get("/v1/assets", bbox=bbox).json()
    ids = [f["wsp_id"] for f in everything["features"]]
    assert len(ids) >= 7 and ids == sorted(ids) and everything["next_cursor"] is None
    seen, cursor, pages = [], None, 0
    while True:
        page = api.get("/v1/assets", bbox=bbox, limit=3, **({"cursor": cursor} if cursor else {})).json()
        assert page["count"] == len(page["features"]) <= 3 and page["bounds"]["limit"] == 3
        seen += [f["wsp_id"] for f in page["features"]]
        pages += 1
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == ids and pages == -(-len(ids) // 3)                # every row exactly once, in order
    # a limit above the cap is clamped, never honoured
    assert api.get("/v1/assets", bbox=bbox, limit=10_000_000).json()["bounds"]["limit"] == 1000
    queue = api.get("/v1/review-queue", limit=10_000).json()
    assert queue["count"] <= 200
    # proposals page the same way
    all_props = api.get("/v1/match-proposals", state="any", limit=200).json()["items"]
    got, cursor = [], None
    while True:
        page = api.get("/v1/match-proposals", state="any", limit=4, **({"cursor": cursor} if cursor else {})).json()
        got += [p["proposal_uid"] for p in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert got == [p["proposal_uid"] for p in all_props] and len(got) > 10
    assert err(api.get("/v1/match-proposals", cursor="AAAA")) == (422, "invalid_input")


# ---- authorisation and restricted data ------------------------------------------------------------------------------
def test_review_data_is_limited_to_reviewers(api, keys):
    s = setup_scenarios(api.ops)
    cand = api.ops.candidate("SAME", "microsoft")
    p = api.ops.proposal(candidate_id=cand, b_wsp=s["assets"]["SAME"].wsp_id)
    reviewer_paths = ["/v1/review-queue", "/v1/match-proposals", f"/v1/match-proposals/{p['proposal_uid']}",
                      f"/v1/candidates/{api.ops.rid}/{cand}", f"/v1/assets/{s['assets']['SAME'].wsp_id}/adjudications",
                      f"/v1/review-queue/rate?processing_run_id={api.ops.rid}", "/v1/adjudications/00000000-0000-0000-0000-000000000000"]
    api.authority.account("weespas-agent-0005", "agent")
    for who in (api.user(), bearer(mint(keys, "weespas-agent-0005", role="agent")),
                bearer(mint(keys, "weespas-pro-0003", role="professional"))):     # 'professional' is not a reviewer role
        for path in reviewer_paths:
            assert err(api.client.get(path, headers=who)) == (403, "forbidden"), path
        r = api.client.post(f"/v1/match-proposals/{p['proposal_uid']}/adjudications", headers={**who, "Idempotency-Key": "forbidden-0001"},
                            json={"outcome": "same", "reason": "let me in", "evidence_fingerprint": p["evidence_fingerprint"], "confirm": True})
        assert err(r) == (403, "forbidden")
    assert api.ops.scalar("SELECT count(*) FROM adjudication_request") == 0
    for who in (api.staff(), api.admin()):
        for path in reviewer_paths[:-1]:
            assert api.client.get(path, headers=who).status_code == 200, path
    # what a plain user gets about an asset carries no reviewer or candidate data
    body = api.get(f"/v1/assets/{s['assets']['SAME'].wsp_id}", headers=api.user()).json()
    assert "admission" not in body and "candidate" not in json.dumps(body)


def test_restricted_dwellings_never_leave_through_lookup_and_reading_them_is_audited(api):
    ops = api.ops
    b = ops.admit(ops.candidate("FAR"))
    prov = simulated_provenance(ops.db)
    w = ops.worker()
    part = H.register_unit(w, kind="building_part", provenance_uid=prov, basis="synthetic", actor_subject="weespas-user-0042",
                           idempotency_key="api-part-000001", parent_wsp_id=b.wsp_id, attributes={"levels": 2})
    dw = H.register_unit(w, kind="dwelling", provenance_uid=prov, basis="synthetic", actor_subject="weespas-user-0042",
                         idempotency_key="api-dwelling-001", parent_wsp_id=b.wsp_id, attributes={"level": 1, "unit_label": "1A"},
                         geometry="SRID=4326;POINT(%s %s)" % point(SCENARIO["FAR"]))
    w.dispose()
    lon, lat = point(SCENARIO["FAR"])
    # spatial lookup and map endpoints: buildings only — the dwelling sits at the same point and is not returned
    for who in (api.user(), api.staff(), api.admin()):
        for status in ("active", "any"):
            got = api.get("/v1/assets", headers=who, lon=lon, lat=lat, radius_m=20, status=status).json()["features"]
            assert [f["wsp_id"] for f in got] == [b.wsp_id] and all(f["kind"] == "building" for f in got)
        got = api.post("/v1/assets/search", {"geometry": {"type": "Point", "coordinates": [lon, lat]}, "radius_m": 20}, headers=who).json()
        assert [f["wsp_id"] for f in got["features"]] == [b.wsp_id]
    # a user is not even told that the identifier exists
    for path in ("", "/xrefs", "/geometry-versions", "/lineage", "/attributes", "/hierarchy"):
        assert err(api.get(f"/v1/assets/{dw['wsp_id']}{path}", headers=api.user())) == (404, "not_found"), path
    assert api.get("/v1/xrefs/resolve", headers=api.user(), source_id="footprints.osm", external_id=dw["wsp_id"]).json()["assets"] == []
    # the hierarchy of the building: the part is public structure; the dwelling is withheld and only its existence class is stated
    h = api.get(f"/v1/assets/{b.wsp_id}/hierarchy", headers=api.user()).json()
    assert [(c["relation"], c["child_wsp_id"]) for c in h["children"]] == [("building_has_part", part["wsp_id"])]
    # (WS1.b: whether dwelling records exist is itself restricted — a user is told nothing; since twin 0018 a reviewer
    # neither, without a reason: the read credential cannot see a restricted relation. Until 2026-12-05: "withheld")
    assert h["restricted_relations"] == "not_disclosed" and dw["wsp_id"] not in json.dumps(h) and "no ownership" in h["note"]
    assert api.get(f"/v1/assets/{b.wsp_id}/hierarchy").json()["restricted_relations"] == "not_disclosed"
    assert err(api.get(f"/v1/assets/{b.wsp_id}/hierarchy", headers=api.user(), include_restricted="true")) == (403, "forbidden")
    # a reviewer needs a stated reason; the read is recorded before the data is returned
    assert err(api.get(f"/v1/assets/{b.wsp_id}/hierarchy", include_restricted="true")) == (400, "invalid_request")
    assert ops.scalar("SELECT count(*) FROM restricted_access_audit") == 0
    r = api.client.get(f"/v1/assets/{b.wsp_id}/hierarchy", params={"include_restricted": "true"},
                       headers={**api.staff(), "X-Access-Reason": "resolving a duplicate unit report (synthetic)", "X-Request-ID": "req-audit-0001"})
    full = r.json()
    assert r.status_code == 200 and full["restricted_relations"] == "included"
    assert sorted(c["child_wsp_id"] for c in full["children"]) == sorted([part["wsp_id"], dw["wsp_id"]])
    # twin 0021: the committed request, then the read — both attributed to the verified reviewer
    recorder = ops.rows("SELECT rolname FROM pg_roles WHERE rolname LIKE '%twin_reviewer'")[0][0]
    assert ops.rows("SELECT subject, role, action, reason, request_id, recorded_by FROM restricted_access_audit ORDER BY at") == [
        ("weespas-user-0042", "staff", action, "resolving a duplicate unit report (synthetic)", "req-audit-0001", recorder)
        for action in ("hierarchy.read_requested", "hierarchy.read_restricted")]
    # with the audit path unavailable the restricted read is refused, not served unrecorded
    no_review = Api(ops, api.keys, review=False)
    try:
        r = no_review.client.get(f"/v1/assets/{b.wsp_id}/hierarchy", params={"include_restricted": "true"},
                                 headers={**no_review.staff(), "X-Access-Reason": "no audit path"})
        assert err(r) == (503, "review_writes_unavailable")
        assert no_review.get(f"/v1/assets/{b.wsp_id}/hierarchy").json()["restricted_relations"] == "not_disclosed"
    finally:
        no_review.close()
    assert ops.scalar("SELECT count(*) FROM restricted_access_audit") == 2          # unchanged: the request and the read above


# ---- proposals and evidence ----------------------------------------------------------------------------------------
def test_proposals_and_the_review_queue_expose_the_persisted_evidence(api):
    s = setup_scenarios(api.ops)
    queue = api.get("/v1/review-queue").json()
    open_review = api.ops.scalar("""SELECT count(*) FROM match_proposal p JOIN v_match_proposal_state v USING (proposal_uid)
                                     WHERE v.state = 'open' AND p.review_required""")
    assert queue["count"] == queue["summary"]["open_items"] == open_review > 5
    assert queue["operating_mode"]["mode"] == "review_every_proposed_match" and "PROVISIONAL" in queue["operating_mode"]["policy_status"]
    assert all(i["state"] == "open" and i["review_required"] and i["authority"] == "non_authoritative_proposal" for i in queue["items"])
    assert [i["proposal_seq"] for i in queue["items"]] == sorted(i["proposal_seq"] for i in queue["items"])
    assert all(i["centroid"]["type"] == "Point" for i in queue["items"])
    # filters
    assert all(i["county_key"] == "nairobi" for i in api.get("/v1/review-queue", county="nairobi").json()["items"])
    assert api.get("/v1/review-queue", county="mombasa").json()["items"] == []
    non = api.get("/v1/match-proposals", band="distinct_band", state="any").json()["items"]
    assert non and all(i["proposed_relation"] == "non_match" and not i["review_required"] for i in non)
    aa = api.get("/v1/match-proposals", kind="asset_asset", review_required="true").json()["items"]
    assert [(i["a_wsp_id"], i["b_wsp_id"]) for i in aa] in ([(s["assets"]["DUP"].wsp_id, s["assets"]["DUP_M"].wsp_id)],
                                                            [(s["assets"]["DUP_M"].wsp_id, s["assets"]["DUP"].wsp_id)])
    mine = api.get("/v1/match-proposals", wsp_id=s["assets"]["SPLIT"].wsp_id).json()["items"]
    assert len(mine) == 2 and {i["relationship"] for i in mine} == {"many_to_one"}
    # one proposal, with everything a reviewer needs
    cand = api.ops.candidate("SAME", "microsoft")
    uid = api.ops.proposal(candidate_id=cand, b_wsp=s["assets"]["SAME"].wsp_id)["proposal_uid"]
    p = api.get(f"/v1/match-proposals/{uid}").json()
    assert p["decision_status"] == "PROPOSAL — not an identity decision" and p["state"] == "open"
    assert p["a"]["kind"] == "candidate" and p["a"]["identity"].startswith("none") and p["a"]["candidate_id"] == cand
    assert p["b"] == {**p["b"], "kind": "asset", "wsp_id": s["assets"]["SAME"].wsp_id, "identity": "permanent identity",
                      "geometry_version": 1, "current_geometry_version": 1}
    assert p["a"]["geometry"]["type"] == p["b"]["geometry"]["type"] == "Polygon"
    (member,) = p["a"]["members"]
    assert member["source_id"] == "footprints.microsoft_global_ml_buildings" and member["source_release"] and member["source_locator"]
    assert member["geometry"]["type"] == "Polygon" and member["referenced_by_wsp_id"] is None and member["source_file"]
    f = p["evidence"]["features"]
    assert {"iou", "overlap_of_smaller", "centroid_distance_m", "hausdorff_m", "area_ratio", "a_source_confidence", "height_agreement"} <= set(f)
    assert p["evidence"]["method"]["method_id"] == M.METHOD_ID and p["evidence"]["method"]["config"]["band_auto"] == 0.85
    assert "UNCALIBRATED" in p["evidence"]["score_meaning"] and p["score_kind"] == "rule_baseline_uncalibrated"
    assert p["evidence"]["m4_pairs"][0]["rule"] == "R2_iou_only"
    assert p["version_binding"]["evidence_fingerprint"] == p["evidence_fingerprint"] and p["version_binding"]["evidence_is_current"] is True
    assert [o["outcome"] for o in p["allowed_outcomes"]] == ["same", "different", "split", "merge", "not_a_building"]
    assert p["decisions"] == [] and p["related_open_assets"][0]["wsp_id"] == s["assets"]["SAME"].wsp_id
    dup = api.get(f"/v1/match-proposals/{aa[0]['proposal_uid']}").json()
    assert dup["a"]["kind"] == "asset" and [(o["outcome"], o.get("merge_kind")) for o in dup["allowed_outcomes"]] == [
        ("merge", "duplicate_correction"), ("merge", "physical_merge"), ("different", None), ("not_a_building", None)]
    # the candidate itself
    c = api.get(f"/v1/candidates/{api.ops.rid}/{cand}").json()
    assert (c["candidate_state"], c["wsp_id"], c["m4_candidate_status"]) == ("candidate", None, "single_source")
    assert c["identity"].startswith("none") and c["members"][0]["source_record_key"] == member["source_record_key"]
    assert err(api.get(f"/v1/candidates/{api.ops.rid}/m4cand:000000000000:00000000000000000000")) == (404, "not_found")
    assert err(api.get(f"/v1/candidates/{api.ops.rid}/17")) == (422, "invalid_input")
    assert err(api.get("/v1/match-proposals/not-a-uuid")) == (422, "invalid_input")
    assert err(api.get("/v1/match-proposals/00000000-0000-0000-0000-000000000000")) == (404, "not_found")
    rate = api.get("/v1/review-queue/rate", processing_run_id=api.ops.rid).json()
    assert rate["total"]["requiring_review"] > 5 and rate["status"].startswith("NOT VERIFIED")
    assert err(api.get("/v1/review-queue/rate", processing_run_id="x")) == (422, "invalid_input")


# ---- decisions ------------------------------------------------------------------------------------------------------
def decision_body(p: dict, outcome: str = "same", **kw) -> dict:
    return {"outcome": outcome, "reason": "synthetic decision through the API", "evidence_fingerprint": p["evidence_fingerprint"],
            "confirm": True, **kw}


def test_a_decision_is_validated_authorised_idempotent_and_audited(api):
    s = setup_scenarios(api.ops)
    api.start_worker()
    asset, cand = s["assets"]["SAME"], api.ops.candidate("SAME", "microsoft")
    p = api.ops.proposal(candidate_id=cand, b_wsp=asset.wsp_id)
    url = f"/v1/match-proposals/{p['proposal_uid']}/adjudications"
    key = {"Idempotency-Key": "decision-key-0001"}
    for body, hdr, expect in (
            (decision_body(p), {}, (400, "invalid_request")),                                 # no Idempotency-Key
            (decision_body(p), {"Idempotency-Key": "short"}, (422, "invalid_input")),
            (decision_body(p), {"Idempotency-Key": "bad key with spaces"}, (400, "invalid_request")),
            ({**decision_body(p), "confirm": False}, key, (422, "invalid_input")),            # not confirmed
            ({k: v for k, v in decision_body(p).items() if k != "confirm"}, key, (422, "invalid_input")),
            ({**decision_body(p), "reason": "  "}, key, (422, "invalid_input")),
            ({**decision_body(p), "reason": "x"}, key, (422, "invalid_input")),
            (decision_body(p, outcome="approve"), key, (422, "invalid_input")),
            (decision_body(p, outcome="merge"), key, (422, "invalid_input")),                 # merge without its kind
            (decision_body(p, merge_kind="duplicate_correction"), key, (422, "invalid_input")),
            (decision_body(p, outcome="split", payload={"children": []}), key, (422, "invalid_input")),
            (decision_body(p, payload={"reviewer_subject": "someone-else"}), key, (422, "invalid_input")),
            ({**decision_body(p), "reviewer_subject": "someone-else"}, key, (422, "invalid_input")),      # the caller cannot name the reviewer
            ({**decision_body(p), "evidence_fingerprint": "0" * 64}, key, (409, "stale_evidence")),
            ({**decision_body(p), "evidence_fingerprint": "xyz"}, key, (422, "invalid_input"))):
        assert err(api.post(url, body, **hdr)) == expect, (body, hdr)
    assert err(api.post("/v1/match-proposals/00000000-0000-0000-0000-000000000000/adjudications", decision_body(p), **key)) == (404, "not_found")
    assert err(api.post("/v1/match-proposals/nope/adjudications", decision_body(p), **key)) == (422, "invalid_input")
    assert api.ops.scalar("SELECT count(*) FROM adjudication_request") == 0                   # none of that was filed
    # the decision
    r = api.post(url, decision_body(p), **key, **{"X-Request-ID": "req-decision-0001"})
    assert r.status_code == 201, r.text
    d = r.json()
    assert (d["status"], d["outcome"], d["replay"], d["refusal"]) == ("applied", "same", False, None)
    assert d["affected_wsp_ids"] == [asset.wsp_id] and r.headers["Location"] == f"/v1/adjudications/{d['request_uid']}"
    # audit evidence: who (the authenticated subject, not anything the caller sent), the role the authority reported,
    # how the session was verified, which request — and no credential
    req = api.ops.rows("SELECT reviewer_subject, reviewer_role, authorization_evidence, recorded_by, idempotency_key FROM adjudication_request")[0]
    assert (req[0], req[1]) == ("weespas-user-0042", "staff") and req[3].endswith("twin_reviewer")
    ev = req[2]
    assert ev["issuer"] == "weespas" and ev["authority"] == "weespas" and ev["role_at_decision"] == "staff"
    assert ev["token_alg"] == "RS256" and ev["token_scope"] == SCOPE and ev["session_id"] == "sess-1" and ev["request_id"] == "req-decision-0001"
    assert len(ev["token_sha256"]) == 64 and "eyJ" not in json.dumps(ev)                       # a hash of the token, never the token
    assert req[4] == "weespas-user-0042:decision-key-0001"                                    # keys are per reviewer
    # replay: the same key and body returns the same decision and files nothing new
    again = api.post(url, decision_body(p), **key)
    assert again.status_code == 200 and again.json()["replay"] is True and again.json()["request_uid"] == d["request_uid"]
    assert api.ops.scalar("SELECT count(*) FROM adjudication_request") == 1 == api.ops.scalar("SELECT count(*) FROM identity_adjudication")
    # the key with another decision is a conflict; a new key on the decided evidence is refused by the registry
    assert err(api.post(url, decision_body(p, outcome="different"), **key)) == (409, "idempotency_conflict")
    late = api.post(url, decision_body(p, outcome="different"), **{"Idempotency-Key": "decision-key-0002"})
    assert err(late) == (409, "decision_refused") and "already adjudicated as 'same'" in late.json()["error"]["message"]
    assert late.json()["error"]["details"]["decision"]["status"] == "refused"
    # another reviewer may use the same key string: keys do not collide across reviewers
    other = api.ops.proposal(a_wsp=s["assets"]["DUP"].wsp_id, b_wsp=s["assets"]["DUP_M"].wsp_id)
    r2 = api.post(f"/v1/match-proposals/{other['proposal_uid']}/adjudications", decision_body(other, outcome="different"),
                  headers=api.admin(), **key)
    assert r2.status_code == 201 and r2.json()["status"] == "applied"
    assert api.ops.rows("SELECT reviewer_subject, reviewer_role FROM adjudication_request ORDER BY submitted_at") == [
        ("weespas-user-0042", "staff"), ("weespas-user-0042", "staff"), ("weespas-admin-0001", "admin")]
    # reading the decision back: the evidence it was bound to and what it changed; the token hash is not echoed
    got = api.get(f"/v1/adjudications/{d['request_uid']}").json()
    assert got["status"] == "applied" and got["reviewer_subject"] == "weespas-user-0042" and got["reason"] == "synthetic decision through the API"
    assert got["evidence"]["bound_to"]["evidence_fingerprint"] == p["evidence_fingerprint"]
    assert got["after_state"]["effects"]["resolved_candidate"] == cand and "token_sha256" not in got["authorization_evidence"]
    assert len(got["before_state"]["assets"][0]["open_source_references"]) == 1 and len(got["after_state"]["assets"][0]["open_source_references"]) == 2
    hist = api.get(f"/v1/assets/{asset.wsp_id}/adjudications").json()["decisions"]
    assert [(h["outcome"], h["status"]) for h in hist] == [("same", "applied"), ("different", "refused")]
    # a role withdrawn between two requests: the next decision is refused although the token is unchanged
    api.authority.account("weespas-user-0042", "user")
    third = api.ops.proposal(candidate_id=api.ops.candidate("SPLIT_1", "microsoft"), b_wsp=s["assets"]["SPLIT"].wsp_id)
    assert err(api.post(f"/v1/match-proposals/{third['proposal_uid']}/adjudications", decision_body(third),
                        **{"Idempotency-Key": "decision-key-0003"})) == (403, "forbidden")
    assert api.ops.scalar("SELECT count(*) FROM adjudication_request") == 3


def test_a_decision_without_a_worker_is_accepted_as_pending_and_changes_nothing(api):
    s = setup_scenarios(api.ops)
    quick = Api(api.ops, api.keys, env={"TWIN_API_DECISION_WAIT_S": "0.3"})
    try:
        p = api.ops.proposal(candidate_id=api.ops.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id)
        r = quick.post(f"/v1/match-proposals/{p['proposal_uid']}/adjudications", decision_body(p), **{"Idempotency-Key": "pending-key-0001"})
        assert r.status_code == 202 and r.json()["status"] == "pending" and r.headers["Location"].startswith("/v1/adjudications/")
        uid = r.json()["request_uid"]
        assert api.ops.scalar("SELECT count(*) FROM identity_adjudication") == 0 and api.ops.scalar("SELECT count(*) FROM identity_resolution") == 0
        assert quick.get(f"/v1/adjudications/{uid}").json()["status"] == "pending"
        assert quick.get(f"/v1/match-proposals/{p['proposal_uid']}").json()["decision_status"] == "PROPOSAL — not an identity decision"
        quick.start_worker()                                            # the worker comes back: the request is decided
        done = wait_for(lambda: (lambda d: d if d["status"] != "pending" else None)(quick.get(f"/v1/adjudications/{uid}").json()))
        assert done["status"] == "applied"
        again = quick.post(f"/v1/match-proposals/{p['proposal_uid']}/adjudications", decision_body(p), **{"Idempotency-Key": "pending-key-0001"})
        assert again.status_code == 200 and again.json()["replay"] is True and again.json()["status"] == "applied"
    finally:
        quick.close()


def test_writes_are_refused_when_the_reviewer_write_path_is_not_configured(api):
    s = setup_scenarios(api.ops)
    ro = Api(api.ops, api.keys, review=False)
    try:
        p = api.ops.proposal(candidate_id=api.ops.candidate("SAME", "microsoft"), b_wsp=s["assets"]["SAME"].wsp_id)
        r = ro.post(f"/v1/match-proposals/{p['proposal_uid']}/adjudications", decision_body(p), **{"Idempotency-Key": "readonly-key-01"})
        assert err(r) == (503, "review_writes_unavailable")
        assert ro.get("/v1/review-queue").status_code == 200                 # reads are unaffected
        assert ro.client.get("/readyz").json()["checks"]["reviewer_write_path"] == {"ok": False, "state": "not configured"}
        # the read credential really is read-only: the API has no other way to write
        with ro.read_engine.connect() as c:
            with pytest.raises(Exception, match="permission denied"):
                c.exec_driver_sql("INSERT INTO restricted_access_audit (subject, role, action, reason, request_id) VALUES ('s','r','a','why','x')")
    finally:
        ro.close()
    assert api.ops.scalar("SELECT count(*) FROM adjudication_request") == 0


def test_the_openapi_contract_documents_every_path_and_its_errors(api):
    doc = api.client.get("/openapi.json").json()
    assert doc["info"]["title"] == "Weespas twin API" and doc["info"]["version"] == "1.0.0"
    paths = doc["paths"]
    for path, method in (("/v1/assets", "get"), ("/v1/assets/search", "post"), ("/v1/assets/{wsp_id}", "get"),
                         ("/v1/assets/{wsp_id}/xrefs", "get"), ("/v1/assets/{wsp_id}/geometry-versions", "get"),
                         ("/v1/assets/{wsp_id}/lineage", "get"), ("/v1/assets/{wsp_id}/hierarchy", "get"),
                         ("/v1/assets/{wsp_id}/attributes", "get"), ("/v1/assets/{wsp_id}/adjudications", "get"),
                         ("/v1/xrefs/resolve", "get"), ("/v1/candidates/{processing_run_id}/{candidate_id}", "get"),
                         ("/v1/match-proposals", "get"), ("/v1/match-proposals/{proposal_uid}", "get"), ("/v1/review-queue", "get"),
                         ("/v1/review-queue/rate", "get"), ("/v1/match-proposals/{proposal_uid}/adjudications", "post"),
                         ("/v1/adjudications/{request_uid}", "get"), ("/v1/me", "get"), ("/healthz", "get"), ("/readyz", "get")):
        op = paths[path][method]
        assert op["summary"], path
        if path.startswith("/v1/"):
            assert {"401", "403", "404", "422", "503"} <= set(op["responses"]), path
            assert op.get("security"), path                                          # every data path declares the bearer scheme
    assert doc["components"]["securitySchemes"]["HTTPBearer"]["scheme"] == "bearer"
    schemas = doc["components"]["schemas"]
    assert set(schemas["Decision"]["required"]) == {"outcome", "reason", "evidence_fingerprint", "confirm"}
    assert schemas["Decision"]["properties"]["outcome"]["enum"] == ["same", "different", "split", "merge", "not_a_building"]
    assert schemas["ErrorBody"]["required"] == ["code", "message", "request_id"]
    assert api.client.get("/docs").status_code == 200
    assert err(api.client.get("/v1/nothing-here", headers=api.staff())) == (404, "not_found")
    assert err(api.client.delete("/v1/assets/wsp:building:01M8HR6FWM27TH6T93MWHCHKDC", headers=api.staff())) == (405, "method_not_allowed")


# ---- the mandatory end-to-end identity-resolution workflow ---------------------------------------------------------
def test_end_to_end_identity_resolution_workflow(cluster, new_twin, ws1_runs, keys):
    """One uninterrupted workflow on a FRESH database, through the same interfaces a deployment uses:

        import an M4 run → register permanent identities → look one up → match → read the proposal through the API →
        file an authorised decision → the worker applies it → the identity state, lineage and history are read back

    (steps 6 and 9's reviewer-interface half — the browser — are covered by the Playwright suite twin/e2e, which
    drives this same API). SYNTHETIC evidence; nothing here is a statement about real matching quality."""
    from .operations_support import Ops, install_policies
    db = new_twin()
    ops = Ops(db, ws1_runs)
    # 1. import an eligible M4 candidate and its source members (the M5.1 importer, as twin_worker)
    w = db.worker()
    rep = I.import_run(w, ws1_runs["a"], evidence_class="artificial_test_fixture", options=I.Options(log=lambda m: None))
    assert rep["status"] == "PASS" and rep["outcome"] == "completed"
    assert ops.scalar("SELECT count(*) FROM asset") == 0                       # importing evidence creates no identity
    install_policies(db)                                                       # TEST policies (scope test_fixture)
    g, m = ops.candidate("SAME"), ops.candidate("SAME", "microsoft")
    members = ops.rows("""SELECT f.source_id, f.source_record_key FROM m4_candidate_member cm JOIN m4_source_footprint f
                            USING (run_no, footprint_id) WHERE cm.candidate_id = ANY (:c) ORDER BY 1""", c=[g, m])
    assert [x[0] for x in members] == ["footprints.google_open_buildings", "footprints.microsoft_global_ml_buildings"]
    # 2. register: the Google candidate becomes a permanent asset; the overlapping Microsoft one is held, not merged
    ops.admit(g)
    reg = R.register_run(w, ops.rid, policy_id=SYSTEM_POLICY[0], policy_version=SYSTEM_POLICY[1], actor="e2e-registrar")
    assert reg["identities_created"] > 30
    held = next(d for d in reg["details"] if d["candidate_id"] == m)
    assert held["outcome"] == "held_for_review"
    api = Api(ops, keys)
    api.start_worker()
    try:
        # 3. the stable wsp_id is assigned and retrieved — by spatial lookup and by identifier
        lon, lat = point(SCENARIO["SAME"])
        (feature,) = api.get("/v1/assets", lon=lon, lat=lat, radius_m=3).json()["features"]
        wsp_id = feature["wsp_id"]
        assert K.is_canonical_wsp_id(wsp_id) and wsp_id == ops.scalar("SELECT wsp_id FROM v_candidate_resolution WHERE candidate_id = :c", c=g)
        asset = api.get(f"/v1/assets/{wsp_id}").json()
        assert asset["identity"]["status"] == "active" and asset["open_source_references"] == 1
        # 4. a cross-source match proposal and its evidence are generated and persisted
        summary = M.run_matching(w, ops.rid)
        assert summary["candidate_asset"]["proposals_stored"] >= 1
        # 5. the proposal is retrieved through the twin API, from the reviewer's queue
        queue = api.get("/v1/review-queue").json()
        item = next(i for i in queue["items"] if i["candidate_id"] == m and i["b_wsp_id"] == wsp_id)
        proposal = api.get(f"/v1/match-proposals/{item['proposal_uid']}").json()
        assert proposal["decision_status"] == "PROPOSAL — not an identity decision"
        assert proposal["evidence"]["features"]["iou"] == pytest.approx(2 / 3, abs=0.01) and proposal["band"] == "review_band"
        assert proposal["a"]["members"][0]["source_record_key"] == members[1][1]
        assert proposal["b"]["source_records"][0]["source_record_key"] == members[0][1]
        # 7. an authorised adjudication is submitted (a staff session; test authorization context)
        r = api.post(f"/v1/match-proposals/{item['proposal_uid']}/adjudications",
                     {"outcome": "same", "reason": "e2e: the two outlines are one house", "confirm": True,
                      "evidence_fingerprint": proposal["version_binding"]["evidence_fingerprint"]},
                     **{"Idempotency-Key": "e2e-decision-0001"})
        assert r.status_code == 201 and r.json()["status"] == "applied", r.text
        request_uid = r.json()["request_uid"]
        # 8. the decision and its audit history are persisted
        row = ops.rows("""SELECT d.status, d.outcome, d.reviewer_subject, d.reviewer_role, q.authorization_evidence ->> 'authority',
                                 d.evidence -> 'bound_to' ->> 'evidence_fingerprint', d.applied_by, q.recorded_by
                            FROM identity_adjudication d JOIN adjudication_request q USING (request_uid)""")[0]
        assert row[:6] == ("applied", "same", "weespas-user-0042", "staff", "weespas", proposal["evidence_fingerprint"])
        assert row[6].endswith("twin_worker") and row[7].endswith("twin_reviewer")          # filed by one credential, applied by another
        # 9. the resulting identity state and lineage are reflected in subsequent API reads
        after = api.get(f"/v1/assets/{wsp_id}").json()
        assert after["wsp_id"] == wsp_id and after["identity"]["status"] == "active" and after["open_source_references"] == 2
        refs = api.get(f"/v1/assets/{wsp_id}/xrefs").json()["items"]
        assert [(x["source_id"], x["open"]) for x in refs] == [("footprints.google_open_buildings", True),
                                                               ("footprints.microsoft_global_ml_buildings", True)]
        assert refs[1]["match_method"] == "adjudicated_same:" + request_uid and refs[1]["review_state"] == "reviewed"
        (event,) = api.get(f"/v1/assets/{wsp_id}/lineage").json()["events"]
        assert (event["event_type"], event["actor_subject"], event["adjudication_request_uid"], event["reason"]) == (
            "source_reference_added", "weespas-user-0042", request_uid, "e2e: the two outlines are one house")
        cand = api.get(f"/v1/candidates/{ops.rid}/{m}").json()
        assert (cand["wsp_id"], cand["resolved_by"]) == (wsp_id, "adjudicated_same")
        settled = api.get(f"/v1/match-proposals/{item['proposal_uid']}").json()
        assert settled["decision_status"] == "DECIDED: same" and settled["allowed_outcomes"] == []
        assert [(d["outcome"], d["status"], d["reviewer_subject"]) for d in settled["decisions"]] == [("same", "applied", "weespas-user-0042")]
        assert not any(i["proposal_uid"] == item["proposal_uid"] for i in api.get("/v1/review-queue").json()["items"])
        # 10. historical source references and evidence are preserved
        assert api.get(f"/v1/adjudications/{request_uid}").json()["evidence"]["proposal"]["features"]["iou"] == proposal["evidence"]["features"]["iou"]
        assert ops.scalar("SELECT count(*) FROM source_record WHERE source_record_key = ANY (:k)", k=[x[1] for x in members]) == 2
        assert ops.scalar("SELECT count(*) FROM match_proposal WHERE proposal_uid = CAST(:p AS uuid)", p=item["proposal_uid"]) == 1
        assert ops.scalar("SELECT count(*) FROM asset_xref WHERE valid_to IS NOT NULL") == 0
        # … and the registry is consistent, with no second identity for the building
        assert R.registry_integrity(w.connect())["status"] == "PASS"
        assert [f["wsp_id"] for f in api.get("/v1/assets", lon=lon, lat=lat, radius_m=3).json()["features"]] == [wsp_id]
    finally:
        api.close()
        w.dispose()
