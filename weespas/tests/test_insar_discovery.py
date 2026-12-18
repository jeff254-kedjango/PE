"""GET /insar/discovery/* — the Twin client's door to Commerce's public discovery contract (M11 / WP-C11).

Two layers, SYNTHETIC answers only (the contract itself is tested in commerce/tests/test_discovery_*.py):

  A. the route, with the Commerce read monkeypatched: asked buildings only, 422 before any Commerce call, explicit
     partial / unavailable answers (the list is null — never an empty list), Commerce refusals relayed, a session
     (sid) required, telemetry-gated, rate-limited;
  B. the REAL client against a throwaway local HTTP server standing in for Commerce, through the REAL Weespas
     session authority (a real device session, a real telemetry token): the minted Commerce token's exact claims
     (sub, role user, scope commerce_trade, scopes [read:feed] only, sid, ae, iat / exp lifetime 60 s, clamped);
     its sid + epoch binding (the authority Commerce asks — POST /internal/auth/introspect — answers it inactive
     once the session is revoked or the epoch rotated, and the door itself then refuses the caller); a per-user rate
     limit in Redis; a bounded timeout and NO retry (the stand-in counts requests: exactly one); no redirect
     followed; the defensive allow-list (unknown / private keys dropped, a card without identifiers dropped); and no
     credential in any response or log line.
"""
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import jwt as pyjwt
import pytest
from fastapi.testclient import TestClient

from PE.weespas.core.config import settings
from PE.weespas.main import app
from PE.weespas.models.user import User, UserRole
from PE.weespas.services import auth_service, commerce_discovery_client as cdc
from PE.weespas.services import entitlement_service, session_service
from PE.weespas.services import twin_identity_client as tic
from PE.weespas.services.auth_service import TelemetryPrincipal, require_insar_telemetry_principal

from tests.auth_helpers import device_token, make_user
from tests.building_identity_helpers import wsp
from tests.test_auth_flows import ctx  # noqa: F401  (fixture)

B1, B2 = wsp(1), wsp(2)
FORMAT = "pe-commerce-discovery/1"
C_SECRET = "commerce-introspection-secret-for-tests-0123456789"


def _card(shop_id, building, **extra):
    # a GENUINE card as Commerce publishes it (provenance: not development data) — this module's fixtures run under
    # whichever tap the auth fixtures set, and the production tap passes on nothing that is not positively genuine
    return {"shop_id": shop_id, "business_id": "biz-" + shop_id, "name": shop_id, "trading_name": "T",
            "building": {"wsp_id": building} if building else None,
            "provenance": {"development_data": False, "basis": "synthetic_provenance"}, **extra}


def _twin_confirms_everything(monkeypatch):
    """This module is about the COMMERCE side of the door. The server-side identity verification at the Twin registry
    (2026-12-17; tests/test_discovery_identity_verification.py) is stood in here by a registry that confirms every
    asked identity as a genuine eligible building — SYNTHETIC."""
    monkeypatch.setattr(tic, "verify_identities", lambda ids, sub, *, sid, epoch, cached=False, deadline_s=None: {
        w: tic.verdict(w, tic.ELIGIBLE, "confirmed", development_data=False, origin_class="external_reference")
        for w in ids})


# =============================== A. the route (Commerce read monkeypatched) ===============================

@pytest.fixture
def env(monkeypatch):
    calls, state = [], {"fail": None, "allow": True}

    def discovery_get(kind, sub, *, sid, epoch, params=None, shop_id=None):
        calls.append((kind, sub, params, shop_id, sid, epoch))
        if state["fail"] is not None:
            raise state["fail"]
        if kind == "buildings":
            return {"format": FORMAT, "truncated": False, "building_rule": "linked_by_twin_reference_only",
                    "buildings": [{"wsp_id": B1, "shops": [_card("s1", B1), _card("s2", B1)]},
                                  {"wsp_id": wsp(40), "shops": [_card("x", wsp(40))]},          # not asked
                                  {"wsp_id": B2, "shops": [_card("y", B1)]}]}                  # listed elsewhere
        if kind == "dev_placements":
            return {"format": FORMAT, "simulated": True, "label": "simulated_development_placement",
                    "statement": "simulated development placement", "truncated": False,
                    "placements": [{"shop_id": "d1", "name": "Dev", "lat": -1.29, "lng": 36.78, "county_code": "KE-30",
                                    "label": "simulated_development_placement"},
                                   {"shop_id": "d2", "name": "Bad", "lat": -1.29, "lng": 36.78, "label": "other"}]}
        return {"format": FORMAT, "shops": [_card("s3", None)], "truncated": False}

    monkeypatch.setattr(cdc, "discovery_get", discovery_get)
    _twin_confirms_everything(monkeypatch)
    monkeypatch.setattr(entitlement_service, "check_rate_limit", lambda *a, **k: state["allow"])
    app.dependency_overrides[require_insar_telemetry_principal] = \
        lambda: TelemetryPrincipal(sub="user-1", sid="sid-1", epoch=3)
    yield {"client": TestClient(app), "calls": calls, "state": state}
    app.dependency_overrides.pop(require_insar_telemetry_principal, None)


def test_buildings_pass_commerce_cards_for_asked_buildings_only(env):
    r = env["client"].get("/api/v1/insar/discovery/buildings", params=[("wsp_id", B1), ("wsp_id", B2), ("wsp_id", B1)])
    assert r.status_code == 200
    body = r.json()
    assert body["format"] == FORMAT and body["partial"] is False and body["status"] == "ok"
    assert [b["wsp_id"] for b in body["buildings"]] == [B1]
    assert [c["shop_id"] for c in body["buildings"][0]["shops"]] == ["s1", "s2"]
    assert env["calls"] == [("buildings", "user-1", [("wsp_id", B1), ("wsp_id", B2)], None, "sid-1", 3)]


@pytest.mark.parametrize("ids", [[], ["building-1"], [B1, "wsp:building:short"], [wsp(i) for i in range(51)]])
def test_bad_identities_are_422_and_ask_commerce_nothing(env, ids):
    r = env["client"].get("/api/v1/insar/discovery/buildings", params=[("wsp_id", w) for w in ids])
    assert r.status_code == 422 and env["calls"] == []


@pytest.mark.parametrize("reason", [cdc.TIMEOUT, cdc.UNREACHABLE, cdc.AUTH_REFUSED, cdc.UPSTREAM_ERROR, cdc.MALFORMED])
def test_a_commerce_failure_is_explicitly_unavailable_never_an_empty_list(env, reason):
    env["state"]["fail"] = cdc.CommerceDiscoveryError(reason)
    c = env["client"]
    body = c.get("/api/v1/insar/discovery/buildings", params={"wsp_id": B1}).json()
    assert body == {"format": FORMAT, "buildings": None, "truncated": False,
                    "building_rule": "linked_by_twin_reference_only", "partial": True, "status": "unavailable",
                    "reason": reason}
    for path, params, key in (("/street", {"line": "36.8,-1.29;36.81,-1.29"}, "shops"), ("/shops", {}, "shops"),
                              ("/products", {}, "products"), ("/neighbourhoods", {}, "neighbourhoods")):
        body = c.get(f"/api/v1/insar/discovery{path}", params=params).json()
        assert body["partial"] is True and body["status"] == "unavailable" and body[key] is None, path
    for path in ("/shops/s1", "/compare/s1"):
        r = c.get(f"/api/v1/insar/discovery{path}")
        assert r.status_code == 503 and r.json()["detail"] == {"code": "discovery-unavailable", "reason": reason}


def test_commerce_refusals_are_relayed(env):
    env["state"]["fail"] = cdc.CommerceDiscoveryError(cdc.REFUSED, status=404, detail={"code": "not-found"})
    r = env["client"].get("/api/v1/insar/discovery/compare/s1", params=[("with", "s2")])
    assert r.status_code == 404 and r.json()["detail"] == {"code": "not-found"}
    env["state"]["fail"] = cdc.CommerceDiscoveryError(cdc.REFUSED, status=409,
                                                      detail={"code": "ward-boundaries-unavailable"})
    r = env["client"].get("/api/v1/insar/discovery/shops", params={"ward": "kilimani"})
    assert r.status_code == 409 and r.json()["detail"] == {"code": "ward-boundaries-unavailable"}
    env["state"]["fail"] = cdc.CommerceDiscoveryError(cdc.REFUSED, status=422, detail={"code": "line-too-long"})
    r = env["client"].get("/api/v1/insar/discovery/street", params={"line": "1,2;3,4"})
    assert r.status_code == 422 and r.json()["detail"] == {"code": "line-too-long"}


def test_every_route_forwards_only_the_contract_parameters(env):
    c = env["client"]
    c.get("/api/v1/insar/discovery/street", params={"line": "36.8,-1.29;36.81,-1.29", "width_m": 30,
                                                    "shop_category": "butchery", "evil": "x"})
    c.get("/api/v1/insar/discovery/compare/s1", params=[("with", "s2"), ("with", "s3")])
    c.get("/api/v1/insar/discovery/shops", params={"shop_category": "butchery", "neighbourhood": "kilimani",
                                                   "q": "meat", "evil": "x"})
    c.get("/api/v1/insar/discovery/products", params={"shop_id": "s1", "product_category": "meat-fish"})
    calls = env["calls"]
    assert calls[0][0] == "street" and calls[0][2] == [
        ("line", "36.8,-1.29;36.81,-1.29"), ("width_m", "30.0"), ("shop_category", "butchery")]
    assert calls[1][0] == "compare" and calls[1][3] == "s1" and calls[1][2] == [("with", "s2"), ("with", "s3")]
    assert calls[2][0] == "shops" and calls[2][2] == [("shop_category", "butchery"), ("neighbourhood", "kilimani"),
                                                      ("q", "meat")]
    assert calls[3][0] == "products" and calls[3][2] == [("product_category", "meat-fish"), ("shop_id", "s1")]
    assert c.get("/api/v1/insar/discovery/compare/s1", params=[("with", f"s{i}") for i in range(4)]).status_code == 422


def test_a_session_bound_token_is_required(env):
    app.dependency_overrides[require_insar_telemetry_principal] = \
        lambda: TelemetryPrincipal(sub="user-1", sid=None, epoch=0)
    r = env["client"].get("/api/v1/insar/discovery/buildings", params={"wsp_id": B1})
    assert r.status_code == 401 and env["calls"] == []


def test_rate_limited(env):
    env["state"]["allow"] = False
    assert env["client"].get("/api/v1/insar/discovery/buildings", params={"wsp_id": B1}).status_code == 429
    assert env["client"].get("/api/v1/insar/discovery/shops").status_code == 429
    assert env["calls"] == []


def test_telemetry_token_required():
    app.dependency_overrides.pop(require_insar_telemetry_principal, None)
    for path in ("/buildings?wsp_id=" + B1, "/shops", "/products", "/neighbourhoods", "/shops/s1", "/compare/s1",
                 "/street?line=1,2;3,4", "/dev/placements?bbox=1,2,3,4"):
        r = TestClient(app).get("/api/v1/insar/discovery" + path)
        assert r.status_code in (401, 403), path


def test_dev_placements_are_development_only_and_labelled(env, monkeypatch):
    c = env["client"]
    monkeypatch.setattr(settings, "insar_discovery_dev_placements", False)
    assert c.get("/api/v1/insar/discovery/dev/placements", params={"bbox": "1,2,3,4"}).status_code == 404
    monkeypatch.setattr(settings, "insar_discovery_dev_placements", True)
    monkeypatch.setattr(settings, "app_env", "production")
    assert c.get("/api/v1/insar/discovery/dev/placements", params={"bbox": "1,2,3,4"}).status_code == 404
    assert env["calls"] == []
    monkeypatch.setattr(settings, "app_env", "development")
    body = c.get("/api/v1/insar/discovery/dev/placements", params={"bbox": "1,2,3,4"}).json()
    assert body["simulated"] is True and body["label"] == "simulated_development_placement"
    assert [p["shop_id"] for p in body["placements"]] == ["d1"]           # an unlabelled row never passes


# =============================== B. the real client, a stand-in Commerce, the real authority ===============================

class _Commerce:
    """A throwaway local HTTP server standing in for Commerce: records each request (path, query, Authorization) and
    answers what the test says (JSON, a status, a delay, a redirect)."""

    def __init__(self):
        self.requests, self.answer, self.delay, self.status, self.redirect = [], None, 0.0, 200, None
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                outer.requests.append({"path": self.path, "auth": self.headers.get("Authorization")})
                if outer.delay:
                    time.sleep(outer.delay)
                if outer.redirect:
                    self.send_response(302)
                    self.send_header("Location", outer.redirect)
                    self.end_headers()
                    return
                body = json.dumps(outer.answer).encode()
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def live(ctx, monkeypatch):
    commerce = _Commerce()
    commerce.answer = {"format": FORMAT, "truncated": False, "building_rule": "linked_by_twin_reference_only",
                       "buildings": [{"wsp_id": B1, "shops": [_card("s1", B1)]}]}
    monkeypatch.setattr(settings, "commerce_public_url", commerce.url)
    monkeypatch.setattr(settings, "commerce_read_timeout_s", 0.6)
    monkeypatch.setattr(settings, "commerce_introspection_secret", C_SECRET)
    monkeypatch.setattr(settings, "commerce_discovery_token_ttl_s", 60)
    _twin_confirms_everything(monkeypatch)
    # the per-user rate limit counts in the test's private Redis
    monkeypatch.setattr(entitlement_service, "redis_client", ctx.redis)
    with ctx.SM() as db:
        user = make_user(db, role=UserRole.ADMIN)
        uid = user.id
        telemetry = device_token(uid, kind="insar", db=db)
    sid = pyjwt.decode(telemetry, options={"verify_signature": False})["sid"]
    yield {"ctx": ctx, "commerce": commerce, "uid": uid, "sid": sid, "telemetry": telemetry,
           "h": {"Authorization": f"Bearer {telemetry}"}}
    commerce.close()


def _buildings(live, who=None):
    return live["ctx"].client.get("/api/v1/insar/discovery/buildings", params={"wsp_id": B1},
                                  headers=who or live["h"])


def test_the_minted_token_carries_exactly_the_least_privilege_claims(live):
    r = _buildings(live)
    assert r.status_code == 200 and r.json()["partial"] is False
    assert len(live["commerce"].requests) == 1
    token = live["commerce"].requests[0]["auth"].removeprefix("Bearer ")
    claims = auth_service._decode_token(token)          # a genuine Weespas signature
    assert set(claims) == {"sub", "role", "scope", "scopes", "ae", "sid", "iat", "exp"}
    assert claims["sub"] == live["uid"] and claims["sid"] == live["sid"] and claims["ae"] == 0
    assert claims["role"] == "user"                      # never the account's staff role
    assert claims["scope"] == "commerce_trade" and claims["scopes"] == ["read:feed"]
    assert claims["exp"] - claims["iat"] == 60           # short-lived
    assert token != live["telemetry"]                    # the browser's credential never goes to Commerce


@pytest.mark.parametrize("ttl, expected", [(1, 10), (60, 60), (100000, 300)])
def test_the_token_lifetime_is_bounded(live, monkeypatch, ttl, expected):
    monkeypatch.setattr(settings, "commerce_discovery_token_ttl_s", ttl)
    _buildings(live)
    claims = auth_service._decode_token(live["commerce"].requests[-1]["auth"].removeprefix("Bearer "))
    assert claims["exp"] - claims["iat"] == expected


def test_the_token_is_bound_to_the_session_and_epoch_commerce_refuses_it_once_revoked_or_rotated(live):
    """What Commerce does with the token on every request (commerce/core/auth.py → services/session_authority.py):
    ask the Weespas session authority. Here the authority itself is asked, with Commerce's credential."""
    ctx = live["ctx"]
    _buildings(live)
    token = live["commerce"].requests[-1]["auth"].removeprefix("Bearer ")
    ask = lambda t: ctx.client.post("/internal/auth/introspect", json={"token": t},  # noqa: E731
                                    headers={"X-Service-Secret": C_SECRET}).json()
    assert ask(token) == {"active": True, "sub": live["uid"], "sid": live["sid"], "ae": 0, "role": "admin"}
    # the account epoch rotates (e.g. "sign out everywhere"): the minted token is dead at Commerce
    with ctx.SM() as db:
        db.get(User, live["uid"]).auth_epoch = 1
        db.commit()
    assert ask(token) == {"active": False}
    # … and the door refuses the old telemetry token before any Commerce call
    n = len(live["commerce"].requests)
    assert _buildings(live).status_code == 401 and len(live["commerce"].requests) == n
    # a revoked device session: a token minted for it (epoch now 1) is dead too
    with ctx.SM() as db:
        fresh = device_token(live["uid"], kind="insar", db=db, epoch=1)
    _buildings(live, {"Authorization": f"Bearer {fresh}"})
    minted = live["commerce"].requests[-1]["auth"].removeprefix("Bearer ")
    assert ask(minted)["active"] is True
    sid = pyjwt.decode(fresh, options={"verify_signature": False})["sid"]
    with ctx.SM() as db:
        assert session_service.revoke(db, live["uid"], sid).outcome == session_service.REVOKED
    assert ask(minted) == {"active": False}
    assert _buildings(live, {"Authorization": f"Bearer {fresh}"}).status_code == 401


def test_per_user_rate_limit(live, monkeypatch):
    monkeypatch.setattr(settings, "shops_on_map_rate_max", 2)
    assert [_buildings(live).status_code for _ in range(3)] == [200, 200, 429]
    assert len(live["commerce"].requests) == 2
    with live["ctx"].SM() as db:
        other = device_token(make_user(db).id, kind="insar", db=db)
    assert _buildings(live, {"Authorization": f"Bearer {other}"}).status_code == 200     # another user's budget


def test_a_slow_commerce_is_a_bounded_timeout_one_attempt_no_retry(live):
    live["commerce"].delay = 1.5
    t0 = time.monotonic()
    body = _buildings(live).json()
    took = time.monotonic() - t0
    assert body["partial"] is True and body["status"] == "unavailable" and body["reason"] == cdc.TIMEOUT
    assert body["buildings"] is None
    assert took < 1.4, took                                    # bounded by commerce_read_timeout_s (0.6 s)
    time.sleep(1.2)                                            # any retry would have reached the stand-in by now
    assert len(live["commerce"].requests) == 1


@pytest.mark.parametrize("status, reason", [(500, cdc.UPSTREAM_ERROR), (503, cdc.UPSTREAM_ERROR),
                                            (401, cdc.AUTH_REFUSED), (403, cdc.AUTH_REFUSED)])
def test_an_upstream_error_is_unavailable_after_exactly_one_attempt(live, status, reason):
    live["commerce"].status = status
    live["commerce"].answer = {"detail": "x"}
    body = _buildings(live).json()
    assert body["status"] == "unavailable" and body["reason"] == reason and body["buildings"] is None
    assert len(live["commerce"].requests) == 1


def test_an_unreachable_commerce_is_unavailable(live, monkeypatch):
    live["commerce"].close()
    body = _buildings(live).json()
    assert body["status"] == "unavailable" and body["reason"] in (cdc.UNREACHABLE, cdc.TIMEOUT)
    live["commerce"].server = type("X", (), {"shutdown": lambda s: None, "server_close": lambda s: None})()


def test_a_redirect_is_not_followed(live):
    other = _Commerce()
    try:
        live["commerce"].redirect = other.url + "/steal"
        body = _buildings(live).json()
        assert body["status"] == "unavailable"
        assert other.requests == []                            # the token went nowhere else
    finally:
        other.close()


def test_the_defensive_allow_list_drops_every_unpublished_key(live):
    card = _card("s1", B1, seller_id="SELLER-PRIVATE", stock_qty=7321, legal_name="PRIVATE LTD",
                 rating={"average": 4.5, "count": 2, "available": True, "basis": "verified_purchase",
                         "scope": "seller", "rating_count": 99},
                 location={"status": "mapped", "lat": -1.29, "lng": 36.78, "basis": "shop_published_point",
                           "owner_phone": "+254199000001"},
                 media={"avatar_url": "https://img/x", "banner_url": None, "internal": {"x": 1}})
    nameless = {"business_id": "b", "name": "no id"}
    live["commerce"].answer = {"format": FORMAT, "truncated": False, "building_rule": "linked_by_twin_reference_only",
                               "credit_limit_cents": 5000,
                               "buildings": [{"wsp_id": B1, "shops": [card, nameless], "exposure": 1}]}
    r = _buildings(live)
    body = r.json()
    assert body["buildings"][0]["shops"] == [{
        "shop_id": "s1", "business_id": "biz-s1", "name": "s1", "trading_name": "T", "building": {"wsp_id": B1},
        "rating": {"average": 4.5, "count": 2, "available": True, "basis": "verified_purchase", "scope": "seller"},
        "location": {"status": "mapped", "lat": -1.29, "lng": 36.78, "basis": "shop_published_point"},
        "media": {"avatar_url": "https://img/x", "banner_url": None},
        # the synthetic-provenance indicator survives the allow-list
        "provenance": {"development_data": False, "basis": "synthetic_provenance"},
        # the registry (stood in above) confirmed the building of this card
        "building_identity": {"state": "eligible", "development_data": False}}]
    for private in ("SELLER-PRIVATE", "7321", "PRIVATE LTD", "rating_count", "+254199000001", "credit_limit",
                    "exposure", "internal"):
        assert private not in r.text


def test_another_contract_or_a_non_object_is_refused(live):
    for answer in ({"format": "something-else/1", "buildings": []}, ["not", "an", "object"], "text"):
        live["commerce"].answer = answer
        body = _buildings(live).json()
        assert body["status"] == "unavailable" and body["reason"] == cdc.MALFORMED


def test_no_credential_in_any_response_or_log_line(live, caplog):
    caplog.set_level(logging.DEBUG)
    ok = _buildings(live)
    live["commerce"].delay = 1.0
    slow = _buildings(live)
    live["commerce"].delay, live["commerce"].status = 0.0, 500
    err = _buildings(live)
    tokens = [r["auth"].removeprefix("Bearer ") for r in live["commerce"].requests]
    assert len(tokens) == 3
    for t in tokens + [live["telemetry"]]:
        for resp in (ok, slow, err):
            assert t not in resp.text and t not in json.dumps(dict(resp.headers))
        assert t not in caplog.text
    # the failure lines carry the reason code only
    assert any(cdc.TIMEOUT in rec.getMessage() for rec in caplog.records)
    assert B1 not in " ".join(rec.getMessage() for rec in caplog.records if rec.name.startswith("PE.weespas.routers"))
