"""WP-C11 (2026-12-17) — SERVER-SIDE identity verification at the Twin registry, THE TWO-TAP RULE, and synthetic
provenance through the Weespas door.

Layers (SYNTHETIC answers only — no real building, shop or person; component / integration-with-stand-ins evidence, not
browser evidence and never genuine linked-shop evidence):

  A. ``verify_asset`` (pure): active / permanent / validity (not yet valid, expired, unreadable), zero / one / several
     current identities, missing / invalid admission, origin classes per tap, a candidate id presented as a permanent
     identity, malformed and inconsistent twin answers.
  B. the REAL identity client against a throwaway local HTTP server standing in for the TWIN API: the minted token's
     claims (telemetry scope, role user, sid + epoch, short lifetime), outage, timeout (bounded, one attempt), 404,
     401, 500, non-JSON, wrong contract, an unconfigured twin — every one fails closed.
  C. ``/insar/discovery/buildings`` with the Commerce read monkeypatched: only verified buildings carry cards; the
     others are ``withheld`` without them; several independent shops of one building stay separate; the taps.
  D. synthetic provenance Commerce → Weespas: the REAL allow-list keeps ``provenance`` (never strips it); development
     passes it on; production excludes every record not positively genuine.
  E. ``/trade/discovery/identities`` (the trade app): the same verdicts for an ordinary Weespas session.
"""
import copy
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

import jwt as pyjwt
import pytest
from fastapi.testclient import TestClient

from PE.weespas.core.config import settings
from PE.weespas.main import app
from PE.weespas.models.user import UserRole
from PE.weespas.services import commerce_discovery_client as cdc
from PE.weespas.services import entitlement_service
from PE.weespas.services import twin_identity_client as tic
from PE.weespas.services.auth_service import TelemetryPrincipal, require_insar_telemetry_principal

from tests.auth_helpers import device_token, make_user
from tests.building_identity_helpers import wsp
from tests.test_auth_flows import ctx  # noqa: F401  (fixture)

B1, B2, B3, B4 = wsp(1), wsp(2), wsp(3), wsp(4)
FORMAT = "pe-commerce-discovery/1"
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
REAL_ALLOW = ["satellite_derived", "field_observation", "external_reference"]


def asset(wsp_id=B1, *, origin="external_reference", twin_env="production", development=False, **over) -> dict:
    """A twin answer for a GENUINE-shaped eligible building (synthetic — it names no real building)."""
    body = {
        "wsp_id": wsp_id, "kind": "building", "status": "active", "origin_class": origin,
        "identity": {"wsp_id": wsp_id, "status": "active", "permanent": True, "valid_from": None, "valid_to": None,
                     "issued_at": "2026-11-01T00:00:00+00:00", "successors": [], "current": [wsp_id]},
        "admission_record": {"present": True, "admitted_at": "2026-11-01T00:00:00+00:00"},
        "discovery_eligibility": {
            "contract": "pe-twin-discovery-eligibility/1", "environment": twin_env, "eligible": True,
            "development_data": development, "origin_class": origin,
            "origin_allowlist": REAL_ALLOW + (["simulated"] if twin_env == "development" else []),
            "evidence_class": "artificial_test_fixture" if development else "real_data", "permanent": True,
            "valid_now": True, "current_identities": 1, "admission_present": True, "reasons": []},
    }
    for path, value in over.items():
        node = body
        *parents, leaf = path.split("__")
        for p in parents:
            node = node[p]
        if value is ...:
            node.pop(leaf, None)
        else:
            node[leaf] = value
    return body


def dev_asset(wsp_id=B1, **over) -> dict:
    """A DEVELOPMENT identity as a development twin answers it: origin simulated, flagged development data."""
    return asset(wsp_id, origin="simulated", twin_env="development", development=True, **over)


def check(body, *, production, wsp_id=B1):
    return tic.verify_asset(body, wsp_id, production_tap=production, now=NOW)


# =============================== A. verify_asset ===============================

@pytest.mark.parametrize("production", [True, False])
def test_a_genuine_admitted_active_permanent_building_is_eligible(production):
    v = check(asset(twin_env="production" if production else "development"), production=production)
    assert v == {"wsp_id": B1, "state": "eligible", "reason": "confirmed", "development_data": False,
                 "origin_class": "external_reference"}


LIFECYCLE = [
    ({"status": "retired"}, "inactive"),
    ({"status": "demolished"}, "inactive"),
    ({"identity__status": "merged"}, "identity-inactive"),
    ({"identity__permanent": False}, "not-permanent"),                       # provisional
    ({"identity__permanent": ...}, "not-permanent"),                         # missing is never read as permanent
    ({"identity__valid_to": "2026-12-16"}, "expired"),
    ({"identity__valid_to": "2026-12-17"}, "expired"),
    ({"identity__valid_to": "2026-12-17T11:59:59+00:00"}, "expired"),
    ({"identity__valid_to": "whenever"}, "validity-unknown"),
    ({"identity__valid_from": "2027-01-01"}, "not-yet-valid"),
    ({"identity__valid_from": 20270101}, "validity-unknown"),
    ({"identity__current": []}, "no-current-identity"),                      # zero current identities
    ({"identity__current": [B1, B2]}, "ambiguous-current-identity"),         # several: withheld
    ({"identity__current": [B1, B1]}, "ambiguous-current-identity"),
    ({"identity__current": [B2]}, "not-own-current"),
    ({"identity__current": "wsp"}, "identity-current-malformed"),
    ({"identity__current": ...}, "identity-current-malformed"),
    ({"identity": None}, "identity-missing"),
    ({"identity__wsp_id": B2}, "identity-other"),
    ({"admission_record": None}, "admission-unknown"),                       # missing admission
    ({"admission_record": {"present": "yes"}}, "admission-unknown"),         # invalid admission
    ({"admission_record": {"present": False, "admitted_at": None}}, "not-admitted"),
    ({"kind": "building_part"}, "not-building"),
    ({"wsp_id": B2}, "other-identity"),
    ({"origin_class": None}, "origin-missing"),
    ({"discovery_eligibility": None}, "eligibility-missing"),
    ({"discovery_eligibility__contract": "something-else/1"}, "eligibility-missing"),
    ({"discovery_eligibility__eligible": False}, "twin-refused"),
    ({"discovery_eligibility__eligible": "true"}, "eligibility-malformed"),
    ({"discovery_eligibility__environment": "staging"}, "eligibility-malformed"),
    ({"discovery_eligibility__development_data": None}, "eligibility-malformed"),
    ({"discovery_eligibility__origin_class": "field_observation"}, "eligibility-malformed"),
    ({"discovery_eligibility__origin_allowlist": ["field_observation"]}, "origin-not-allowlisted"),
    ({"discovery_eligibility__current_identities": 2}, "eligibility-inconsistent"),
    ({"discovery_eligibility__valid_now": False}, "eligibility-inconsistent"),
]


@pytest.mark.parametrize("over, reason", LIFECYCLE)
@pytest.mark.parametrize("production", [True, False])
def test_every_missing_failed_or_malformed_condition_is_ineligible_on_both_taps(over, reason, production):
    body = asset(twin_env="production" if production else "development", **over)
    v = check(body, production=production)
    assert (v["state"], v["reason"]) == ("ineligible", reason), v


@pytest.mark.parametrize("body", [None, [], "text", 7, {}])
def test_a_malformed_answer_is_never_a_yes(body):
    assert check(body, production=False)["state"] == "ineligible"


def test_a_candidate_id_presented_as_a_permanent_identity_is_refused():
    cand = "m4cand:9a014dfc261d:c97031fbfb0c2bced71c"
    for bad in (cand, "wsp:building:short", "wsp:dwelling:" + B1.rsplit(":", 1)[1], "building-17", "", None):
        assert tic.is_canonical_building(bad) is False
        v = tic.verify_asset(asset(bad), bad, production_tap=False, now=NOW)
        assert (v["state"], v["reason"]) == ("ineligible", "not-canonical")
        assert tic.check_identity(bad, "token")["reason"] == "not-canonical"          # and the twin is never asked


def test_origin_classes_per_tap():
    # DEVELOPMENT tap: a development identity passes, flagged
    v = check(dev_asset(), production=False)
    assert v == {"wsp_id": B1, "state": "eligible", "reason": "confirmed", "development_data": True,
                 "origin_class": "simulated"}
    # PRODUCTION tap: the same answer is refused — whatever the (development) twin says
    v = check(dev_asset(), production=True)
    assert (v["state"], v["reason"], v["development_data"]) == ("ineligible", "development-identity-refused", True)
    # a production Weespas never accepts a development twin, even for a genuine-looking identity
    v = check(asset(twin_env="development"), production=True)
    assert (v["state"], v["reason"]) == ("ineligible", "twin-environment-mismatch")
    # a development-flagged identity of a non-simulated origin (a non-real admission): flagged / refused the same way
    flagged = asset(twin_env="development", development=True)
    assert check(flagged, production=False)["development_data"] is True
    assert check(flagged, production=True)["reason"] == "development-identity-refused"
    # a production twin claiming a development identity is eligible is inconsistent — refused on both taps
    liar = asset(origin="simulated", twin_env="production", development=True,
                 discovery_eligibility__origin_allowlist=REAL_ALLOW + ["simulated"])
    for production in (True, False):
        assert check(liar, production=production)["reason"] == "eligibility-inconsistent"
    # origins that are on no allowlist
    for origin in ("derived", "unavailable", "something_new"):
        body = asset(origin=origin, twin_env="development",
                     discovery_eligibility__origin_allowlist=REAL_ALLOW + ["simulated", origin])
        assert check(body, production=False)["reason"] == "origin-unknown"


def test_the_tap_is_app_env(monkeypatch):
    for env, prod in (("production", True), ("staging", True), ("", True), ("development", False), ("test", False)):
        monkeypatch.setattr(settings, "app_env", env)
        assert tic.production() is prod and tic.environment() == ("production" if prod else "development")


# =============================== B. the real client, a stand-in twin ===============================

class _Twin:
    """A throwaway local HTTP server standing in for the twin API (GET /v1/assets/{wsp_id})."""

    def __init__(self):
        self.requests, self.assets, self.delay, self.status, self.raw = [], {}, 0.0, None, None
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                w = unquote(self.path.rsplit("/", 1)[1])
                outer.requests.append({"path": self.path, "wsp": w, "auth": self.headers.get("Authorization")})
                if outer.delay:
                    time.sleep(outer.delay)
                if outer.raw is not None:
                    status, body = outer.status or 200, outer.raw
                elif outer.status:
                    status, body = outer.status, b'{"error": {"code": "x"}}'
                elif w in outer.assets:
                    status, body = 200, json.dumps(outer.assets[w]).encode()
                else:
                    status, body = 404, b'{"error": {"code": "not_found"}}'
                self.send_response(status)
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
def twin(monkeypatch):
    t = _Twin()
    monkeypatch.setattr(settings, "twin_api_url", t.url + "/")
    monkeypatch.setattr(settings, "twin_read_timeout_s", 0.5)
    monkeypatch.setattr(settings, "twin_identity_token_ttl_s", 60)
    monkeypatch.setattr(settings, "app_env", "test")
    tic.clear_cache()
    yield t
    tic.clear_cache()
    t.close()


def _verify(ids, sid="sid-1"):
    return tic.verify_identities(ids, "user-1", sid=sid, epoch=4)


def test_the_twin_is_asked_once_per_identity_with_a_short_lived_least_privilege_token(twin):
    twin.assets = {B1: dev_asset(B1), B2: dev_asset(B2, status="retired")}
    out = _verify([B1, B2, B3, B1])
    assert {w: (v["state"], v["reason"]) for w, v in out.items()} == {
        B1: ("eligible", "confirmed"), B2: ("ineligible", "inactive"), B3: ("ineligible", "unresolved")}
    assert out[B1]["development_data"] is True
    assert sorted(r["wsp"] for r in twin.requests) == sorted([B1, B2, B3])          # one request each, no retry
    claims = {json.dumps(pyjwt.decode(r["auth"].removeprefix("Bearer "), options={"verify_signature": False}),
                         sort_keys=True) for r in twin.requests}
    assert len(claims) == 1
    c = json.loads(claims.pop())
    assert (c["sub"], c["role"], c["scope"], c["sid"], c["ae"]) == ("user-1", "user", "insar_telemetry", "sid-1", 4)
    assert 0 < c["exp"] - c["iat"] <= 60                                            # seconds, not a map session


@pytest.mark.parametrize("ttl, expected", [(1, 10), (60, 60), (100000, 300)])
def test_the_identity_token_lifetime_is_clamped(twin, monkeypatch, ttl, expected):
    monkeypatch.setattr(settings, "twin_identity_token_ttl_s", ttl)
    c = pyjwt.decode(tic.mint_identity_token("u", "s", 0), options={"verify_signature": False})
    assert c["exp"] - c["iat"] == expected


def test_twin_outage_timeout_errors_and_malformed_answers_fail_closed(twin, monkeypatch):
    twin.assets = {B1: dev_asset(B1)}
    assert _verify([B1])[B1]["state"] == "eligible"
    # a slow twin: a bounded timeout, exactly one attempt
    twin.requests.clear()
    twin.delay = 1.2
    t0 = time.monotonic()
    v = _verify([B1])[B1]
    assert (v["state"], v["reason"]) == ("unverified", "twin-timeout") and time.monotonic() - t0 < 3
    assert len(twin.requests) == 1
    twin.delay = 0.0
    for status, reason in ((500, "twin-error"), (503, "twin-error"), (302, "twin-error"), (401, "twin-auth-refused"),
                           (403, "twin-auth-refused")):
        twin.status = status
        v = _verify([B1])[B1]
        assert (v["state"], v["reason"]) == ("unverified", reason), status
    twin.status = 422
    assert _verify([B1])[B1]["state"] == "ineligible"
    # malformed bodies with a 200
    twin.status = None
    for raw, state, reason in ((b"<html>", "unverified", "twin-malformed"), (b"[]", "ineligible", "malformed"),
                               (b'"eligible"', "ineligible", "malformed"), (b"{}", "ineligible", "other-identity")):
        twin.raw = raw
        v = _verify([B1])[B1]
        assert (v["state"], v["reason"]) == (state, reason), raw
    twin.raw = None
    # unreachable
    monkeypatch.setattr(settings, "twin_api_url", "http://127.0.0.1:9")
    v = _verify([B1])[B1]
    assert v["state"] == "unverified" and v["reason"] in ("twin-unreachable", "twin-timeout")
    # not configured: nothing can be verified
    monkeypatch.setattr(settings, "twin_api_url", "")
    assert _verify([B1])[B1] == tic.verdict(B1, "unverified", "twin-not-configured")
    # no device session: no token is minted
    monkeypatch.setattr(settings, "twin_api_url", twin.url)
    assert _verify([B1], sid=None)[B1]["reason"] == "session-not-bound"


def test_one_deadline_bounds_a_whole_batch(twin, monkeypatch):
    monkeypatch.setattr(tic, "DEADLINE_S", 0.8)
    monkeypatch.setattr(settings, "twin_read_timeout_s", 5.0)
    twin.assets = {wsp(i): dev_asset(wsp(i)) for i in range(1, 21)}
    twin.delay = 0.5                                     # 20 identities, 8 at a time: the third wave is past the deadline
    t0 = time.monotonic()
    out = _verify(list(twin.assets))
    assert time.monotonic() - t0 < 4
    states = [v["state"] for v in out.values()]
    assert len(out) == 20 and "eligible" in states and "unverified" in states
    assert all(v["reason"] == "twin-timeout" for v in out.values() if v["state"] == "unverified")


# =============================== C. the buildings route ===============================

def _card(shop_id, building, dev=None, biz=None):
    card = {"shop_id": shop_id, "business_id": biz or "biz-" + shop_id, "name": shop_id, "trading_name": "T",
            "building": {"wsp_id": building} if building else None}
    if dev is not ...:
        card["provenance"] = {"development_data": dev, "basis": "synthetic_provenance"}
    return card


@pytest.fixture
def door(monkeypatch, twin):
    state = {"answer": None, "calls": []}

    def discovery_get(kind, sub, *, sid, epoch, params=None, shop_id=None):
        state["calls"].append((kind, params, shop_id))
        return cdc.filter_document(kind, copy.deepcopy(state["answer"][kind]))      # the REAL allow-list

    monkeypatch.setattr(cdc, "discovery_get", discovery_get)
    monkeypatch.setattr(entitlement_service, "check_rate_limit", lambda *a, **k: True)
    app.dependency_overrides[require_insar_telemetry_principal] = \
        lambda: TelemetryPrincipal(sub="user-1", sid="sid-1", epoch=3)
    yield {"client": TestClient(app), "state": state, "twin": twin}
    app.dependency_overrides.pop(require_insar_telemetry_principal, None)


def _buildings_answer(*entries):
    return {"buildings": {"format": FORMAT, "truncated": False, "building_rule": "linked_by_twin_reference_only",
                          "buildings": [{"wsp_id": w, "shops": shops} for w, shops in entries]}}


def _get_buildings(door, *ids):
    r = door["client"].get("/api/v1/insar/discovery/buildings", params=[("wsp_id", w) for w in ids])
    assert r.status_code == 200, r.text
    return r.json()


def test_only_buildings_the_registry_confirms_carry_cards_the_rest_are_withheld_without_them(door):
    eight = [_card(f"e{i}", B1, True, biz=f"biz-{i % 3}") for i in range(8)]      # 8 shops of 3 businesses, one building
    door["state"]["answer"] = _buildings_answer((B1, eight), (B2, [_card("held-r1", B2, True)]),
                                                (B3, [_card("held-u1", B3, True), _card("held-u2", B3, True)]),
                                                (B4, [_card("held-x1", B4, True)]))
    door["twin"].assets = {B1: dev_asset(B1), B2: dev_asset(B2, status="retired"),
                           B4: dev_asset(B4, identity__current=[B4, B1])}          # B3: unresolved (404)
    body = _get_buildings(door, B1, B2, B3, B4)
    assert body["environment"] == "development" and body["identity_check"] == "pe-twin-discovery-eligibility/1"
    assert [b["wsp_id"] for b in body["buildings"]] == [B1]
    b1 = body["buildings"][0]
    assert b1["identity"] == {"state": "eligible", "development_data": True, "origin_class": "simulated"}
    # every eligible shop its own card — never merged by building or by business
    assert [c["shop_id"] for c in b1["shops"]] == [f"e{i}" for i in range(8)]
    assert len({c["business_id"] for c in b1["shops"]}) == 3
    assert all(c["provenance"]["development_data"] is True for c in b1["shops"])
    assert body["withheld"] == [
        {"wsp_id": B2, "state": "ineligible", "reason": "inactive", "shops": 1},
        {"wsp_id": B3, "state": "ineligible", "reason": "unresolved", "shops": 2},
        {"wsp_id": B4, "state": "ineligible", "reason": "ambiguous-current-identity", "shops": 1}]
    assert "held-" not in json.dumps(body)                    # no card, no shop id, no plausible association


def test_a_twin_outage_withholds_every_building_as_unverified(door, monkeypatch):
    door["state"]["answer"] = _buildings_answer((B1, [_card("s1", B1, False)]), (B2, [_card("s2", B2, False)]))
    door["twin"].assets = {B1: asset(B1, twin_env="development"), B2: asset(B2, twin_env="development")}
    assert len(_get_buildings(door, B1, B2)["buildings"]) == 2
    door["twin"].status = 503
    body = _get_buildings(door, B1, B2)
    assert body["buildings"] == [] and body["partial"] is False
    assert [(w["wsp_id"], w["state"], w["shops"]) for w in body["withheld"]] == [(B1, "unverified", 1), (B2, "unverified", 1)]
    monkeypatch.setattr(settings, "twin_api_url", "")
    body = _get_buildings(door, B1)
    assert body["buildings"] == [] and body["withheld"][0]["reason"] == "twin-not-configured"


def test_every_list_card_keeps_its_building_only_when_the_registry_confirms_it(door):
    cards = [_card("ok", B1, True), _card("ret", B2, True), _card("gone", B3, True), _card("free", None, True),
             {**_card("cand", None, True), "building": {"wsp_id": "m4cand:9a014dfc261d:c97031fbfb0c2bced71c"}},
             {**_card("forged", None, True), "building_identity": {"state": "eligible", "development_data": False}}]
    door["state"]["answer"] = {
        "shops": {"format": FORMAT, "shops": cards, "next_cursor": None},
        "street": {"format": FORMAT, "truncated": False, "street": {"length_m": 1, "width_m": 40, "points": 2, "basis": "x"},
                   "shops": [{**c, "street": {"along_m": 1.0, "offset_m": 0.0}} for c in cards[:2]]},
        "products": {"format": FORMAT, "next_cursor": None, "products": [_product("p1", "ok", True, True)]},
        "shop": {"format": FORMAT, "shop": {**cards[1], "hours": {"state": "unknown"}, "fulfilment": {}}},
        "compare": {"format": FORMAT, "shops": [{**c, "hours": {"state": "unknown"}, "fulfilment": {},
                                                 "catalogue": {"published_items": 0, "product_categories": []}} for c in cards[:2]]}}
    door["state"]["answer"]["products"]["products"][0]["shop"] = _card("ok", B1, True)
    door["twin"].assets = {B1: dev_asset(B1), B2: dev_asset(B2, status="retired")}
    c = door["client"]
    got = {s["shop_id"]: s for s in c.get("/api/v1/insar/discovery/shops").json()["shops"]}
    assert got["ok"]["building"] == {"wsp_id": B1}
    assert got["ok"]["building_identity"] == {"state": "eligible", "development_data": True}
    assert got["ret"]["building"] is None and got["ret"]["building_identity"] == {"state": "ineligible", "reason": "inactive"}
    assert got["gone"]["building"] is None and got["gone"]["building_identity"] == {"state": "ineligible", "reason": "unresolved"}
    assert got["free"]["building"] is None and "building_identity" not in got["free"]          # simply not linked
    # a candidate id presented as a building identity: refused without asking the registry
    assert got["cand"]["building"] is None and got["cand"]["building_identity"] == {"state": "ineligible", "reason": "not-canonical"}
    # an upstream card can never bring its own verdict
    assert "building_identity" not in got["forged"]
    assert sorted({r["wsp"] for r in door["twin"].requests}) == sorted([B1, B2, B3])
    # the same rule on the street, a product's shop, one shop, the comparison
    street = c.get("/api/v1/insar/discovery/street", params={"line": "36.8,-1.29;36.81,-1.29"}).json()["shops"]
    assert [(s["shop_id"], s["building"] is not None) for s in street] == [("ok", True), ("ret", False)]
    product = c.get("/api/v1/insar/discovery/products").json()["products"][0]
    assert product["shop"]["building_identity"] == {"state": "eligible", "development_data": True}
    one = c.get("/api/v1/insar/discovery/shops/ret").json()["shop"]
    assert one["building"] is None and one["building_identity"]["state"] == "ineligible"
    compared = c.get("/api/v1/insar/discovery/compare/ok", params=[("with", "ret")]).json()["shops"]
    assert [s["building"] is not None for s in compared] == [True, False]


def test_list_verdicts_are_cached_per_session_and_never_when_unverified_and_markers_always_ask_afresh(door):
    door["state"]["answer"] = {"shops": {"format": FORMAT, "shops": [_card("ok", B1, True)], "next_cursor": None},
                               **_buildings_answer((B1, [_card("ok", B1, True)]))}
    twin, c = door["twin"], door["client"]
    twin.assets = {B1: dev_asset(B1)}
    for _ in range(3):
        assert c.get("/api/v1/insar/discovery/shops").json()["shops"][0]["building"] == {"wsp_id": B1}
    assert len(twin.requests) == 1                                   # one registry question for this session
    # another session (sid) or a rotated epoch never reads this session's verdicts
    app.dependency_overrides[require_insar_telemetry_principal] = lambda: TelemetryPrincipal(sub="user-1", sid="sid-2", epoch=3)
    c.get("/api/v1/insar/discovery/shops")
    app.dependency_overrides[require_insar_telemetry_principal] = lambda: TelemetryPrincipal(sub="user-1", sid="sid-1", epoch=4)
    c.get("/api/v1/insar/discovery/shops")
    assert len(twin.requests) == 3
    app.dependency_overrides[require_insar_telemetry_principal] = lambda: TelemetryPrincipal(sub="user-1", sid="sid-1", epoch=3)
    # the marker route asks afresh every time — and what it learns replaces the cached verdict
    twin.assets = {B1: dev_asset(B1, status="demolished")}
    body = _get_buildings(door, B1)
    assert body["buildings"] == [] and body["withheld"][0]["reason"] == "inactive" and len(twin.requests) == 4
    shop = c.get("/api/v1/insar/discovery/shops").json()["shops"][0]
    assert shop["building"] is None and shop["building_identity"]["state"] == "ineligible" and len(twin.requests) == 4
    # expiry: a verdict older than the TTL is asked again
    tic.clear_cache()
    twin.assets = {B1: dev_asset(B1)}
    assert c.get("/api/v1/insar/discovery/shops").json()["shops"][0]["building"] is not None
    with tic._cache_lock:
        for k, (at, v) in list(tic._cache.items()):
            tic._cache[k] = (at - tic.CACHE_TTL_S - 1, v)
    n = len(twin.requests)
    c.get("/api/v1/insar/discovery/shops")
    assert len(twin.requests) == n + 1
    # an unverified answer is never cached: the next request asks again, and recovers
    tic.clear_cache()
    twin.status = 503
    assert c.get("/api/v1/insar/discovery/shops").json()["shops"][0]["building_identity"] == {"state": "unverified", "reason": "twin-error"}
    twin.status = None
    assert c.get("/api/v1/insar/discovery/shops").json()["shops"][0]["building_identity"]["state"] == "eligible"


def test_a_building_without_shops_asks_the_twin_nothing(door):
    door["state"]["answer"] = _buildings_answer()
    body = _get_buildings(door, B1)
    assert body["buildings"] == [] and body["withheld"] == [] and door["twin"].requests == []


def test_production_tap_refuses_development_identities_and_development_shops(door, monkeypatch):
    door["state"]["answer"] = _buildings_answer(
        (B1, [_card("g1", B1, False), _card("d1", B1, True), _card("n1", B1, None), _card("a1", B1, ...)]),
        (B2, [_card("g2", B2, False)]),
        (B3, [_card("d3", B3, True)]))
    door["twin"].assets = {B1: asset(B1), B2: dev_asset(B2), B3: asset(B3)}
    # development tap first: everything the (here: mixed) registry confirms passes, labelled
    dev = _get_buildings(door, B1, B2, B3)
    assert [(b["wsp_id"], b["identity"]["development_data"], [c["shop_id"] for c in b["shops"]]) for b in dev["buildings"]] == [
        (B1, False, ["g1", "d1", "n1", "a1"]), (B2, True, ["g2"]), (B3, False, ["d3"])]
    assert [c["provenance"]["development_data"] for c in dev["buildings"][0]["shops"]] == [False, True, None, None]
    assert dev["withheld_development"] == 0
    # production tap: genuine shops of genuine identities only
    monkeypatch.setattr(settings, "app_env", "production")
    door["twin"].requests.clear()
    body = _get_buildings(door, B1, B2, B3)
    assert body["environment"] == "production"
    assert [(b["wsp_id"], [c["shop_id"] for c in b["shops"]]) for b in body["buildings"]] == [(B1, ["g1"])]
    assert body["buildings"][0]["identity"] == {"state": "eligible", "development_data": False,
                                                "origin_class": "external_reference"}
    assert body["withheld"] == [{"wsp_id": B2, "state": "ineligible", "reason": "development-identity-refused", "shops": 1}]
    assert body["withheld_development"] == 4               # d1, the unknown n1, the unlabelled a1, and d3
    # B3 kept no shop after the tap: the twin was not even asked about it
    assert sorted(r["wsp"] for r in door["twin"].requests) == sorted([B1, B2])
    for gone in ("d1", "n1", "a1", "d3", "g2"):
        assert gone not in json.dumps(body["buildings"])


# =============================== D. synthetic provenance Commerce → Weespas ===============================

def _product(pid, shop, dev, shop_dev):
    p = {"id": pid, "shop_id": shop, "business_id": "biz", "title": pid, "media_urls": [], "item_kind": "product",
         "currency": "KES", "pricing_mode": "fixed", "price_cents": 100, "effective_price_cents": 100, "in_stock": True,
         "has_variants": False, "variants": [], "shop": _card(shop, None, shop_dev)}
    if dev is not ...:
        p["provenance"] = {"development_data": dev, "basis": "synthetic_provenance", "seed_run_id": "PRIVATE-RUN"}
    return p


def _lists():
    shops = [_card("g", None, False), _card("d", None, True), _card("n", None, None), _card("a", None, ...)]
    return {
        "shops": {"format": FORMAT, "shops": shops, "next_cursor": "c1"},
        "street": {"format": FORMAT, "truncated": False, "street": {"length_m": 10, "width_m": 40, "points": 2, "basis": "x"},
                   "shops": [{**c, "street": {"along_m": 1.0, "offset_m": 2.0}} for c in shops]},
        "products": {"format": FORMAT, "next_cursor": None,
                     "products": [_product("pg", "g", False, False), _product("pd", "g", True, False),
                                  _product("ps", "d", False, True), _product("pn", "g", None, False),
                                  _product("pa", "g", ..., False)]},
        "shop": {"format": FORMAT, "shop": {**_card("d", None, True), "hours": {"state": "unknown"}, "fulfilment": {}}},
        "compare": {"format": FORMAT, "shops": [{**_card(s, None, d), "hours": {"state": "unknown"}, "fulfilment": {},
                                                 "catalogue": {"published_items": 0, "product_categories": []}}
                                                for s, d in (("g", False), ("d", True))]},
    }


def test_the_allow_list_keeps_the_provenance_indicator_and_nothing_else_of_it():
    doc = cdc.filter_document("products", _lists()["products"])
    assert [p.get("provenance") for p in doc["products"]] == [
        {"development_data": False, "basis": "synthetic_provenance"}, {"development_data": True, "basis": "synthetic_provenance"},
        {"development_data": False, "basis": "synthetic_provenance"}, {"development_data": None, "basis": "synthetic_provenance"},
        None]
    assert doc["products"][2]["shop"]["provenance"]["development_data"] is True
    assert "PRIVATE-RUN" not in json.dumps(doc)
    shops = cdc.filter_document("shops", _lists()["shops"])["shops"]
    assert [c.get("provenance", {}).get("development_data", "absent") for c in shops] == [False, True, None, "absent"]


def test_development_tap_passes_every_record_on_with_its_provenance(door):
    door["state"]["answer"] = _lists()
    c = door["client"]
    body = c.get("/api/v1/insar/discovery/shops").json()
    assert body["environment"] == "development" and body["withheld_development"] == 0 and body["next_cursor"] == "c1"
    assert [(s["shop_id"], s["provenance"]["development_data"]) for s in body["shops"]] == [
        ("g", False), ("d", True), ("n", None), ("a", None)]              # unknown / absent stay UNKNOWN, never genuine
    body = c.get("/api/v1/insar/discovery/products", params=[("id", "pg"), ("id", "pd")]).json()
    assert [(p["id"], p["provenance"]["development_data"], p["shop"]["provenance"]["development_data"]) for p in body["products"]] == [
        ("pg", False, False), ("pd", True, False), ("ps", False, True), ("pn", None, False), ("pa", None, False)]
    assert door["state"]["calls"][-1] == ("products", [("id", "pg"), ("id", "pd")], None)
    street = c.get("/api/v1/insar/discovery/street", params={"line": "36.8,-1.29;36.81,-1.29"}).json()
    assert [s["provenance"]["development_data"] for s in street["shops"]] == [False, True, None, None]
    assert c.get("/api/v1/insar/discovery/shops/d").json()["shop"]["provenance"]["development_data"] is True
    compared = c.get("/api/v1/insar/discovery/compare/g", params=[("with", "d")]).json()
    assert [s["provenance"]["development_data"] for s in compared["shops"]] == [False, True]


def test_production_tap_excludes_everything_not_positively_genuine(door, monkeypatch):
    door["state"]["answer"] = _lists()
    monkeypatch.setattr(settings, "app_env", "production")
    c = door["client"]
    body = c.get("/api/v1/insar/discovery/shops").json()
    assert body["environment"] == "production" and [s["shop_id"] for s in body["shops"]] == ["g"]
    assert body["withheld_development"] == 3
    body = c.get("/api/v1/insar/discovery/products").json()
    assert [p["id"] for p in body["products"]] == ["pg"] and body["withheld_development"] == 4
    street = c.get("/api/v1/insar/discovery/street", params={"line": "36.8,-1.29;36.81,-1.29"}).json()
    assert [s["shop_id"] for s in street["shops"]] == ["g"]
    assert c.get("/api/v1/insar/discovery/shops/d").status_code == 404
    assert c.get("/api/v1/insar/discovery/compare/g", params=[("with", "d")]).status_code == 404     # no partial comparison
    assert c.get("/api/v1/insar/discovery/products", params=[("id", f"p{i}") for i in range(51)]).status_code == 422


# =============================== E. the trade app's identity question ===============================

@pytest.fixture
def trade(ctx, twin, monkeypatch):  # noqa: F811
    monkeypatch.setattr(entitlement_service, "redis_client", ctx.redis)
    with ctx.SM() as db:
        user = make_user(db, role=UserRole.USER)
        uid = user.id
        token = device_token(uid, kind="access", db=db)
        sessionless = device_token(uid, kind="insar", db=db)
    return {"client": ctx.client, "uid": uid, "h": {"Authorization": f"Bearer {token}"}, "twin": twin,
            "other": {"Authorization": f"Bearer {sessionless}"}}


def test_trade_identities_answers_the_same_verdicts_for_an_ordinary_session(trade, monkeypatch):
    trade["twin"].assets = {B1: dev_asset(B1), B2: dev_asset(B2, admission_record={"present": False, "admitted_at": None})}
    r = trade["client"].get("/api/v1/trade/discovery/identities", params=[("wsp_id", B1), ("wsp_id", B2), ("wsp_id", B3)],
                            headers=trade["h"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["format"] == "pe-twin-identity-verdicts/1" and body["environment"] == "development"
    assert body["identities"] == [
        {"wsp_id": B1, "state": "eligible", "reason": "confirmed", "development_data": True},
        {"wsp_id": B2, "state": "ineligible", "reason": "not-admitted", "development_data": None},
        {"wsp_id": B3, "state": "ineligible", "reason": "unresolved", "development_data": None}]
    # the twin was asked with a token of THIS user (role user), never the caller's own bearer
    sent = {r_["auth"] for r_ in trade["twin"].requests}
    assert trade["h"]["Authorization"] not in sent
    assert {pyjwt.decode(a.removeprefix("Bearer "), options={"verify_signature": False})["sub"] for a in sent} == {str(trade["uid"])}
    # production tap: the development identity is refused
    monkeypatch.setattr(settings, "app_env", "production")
    body = trade["client"].get("/api/v1/trade/discovery/identities", params={"wsp_id": B1}, headers=trade["h"]).json()
    assert body["environment"] == "production"
    assert body["identities"] == [{"wsp_id": B1, "state": "ineligible", "reason": "development-identity-refused",
                                   "development_data": True}]
    monkeypatch.setattr(settings, "app_env", "test")
    # outage: unverified, never eligible
    trade["twin"].status = 503
    body = trade["client"].get("/api/v1/trade/discovery/identities", params={"wsp_id": B1}, headers=trade["h"]).json()
    assert body["identities"][0]["state"] == "unverified"


def test_trade_identities_refuses_bad_input_and_needs_a_weespas_session(trade):
    c = trade["client"]
    assert c.get("/api/v1/trade/discovery/identities", params={"wsp_id": B1}).status_code in (401, 403)
    assert c.get("/api/v1/trade/discovery/identities", params={"wsp_id": B1}, headers=trade["other"]).status_code in (401, 403)
    for ids in ([], ["m4cand:9a014dfc261d:c97031fbfb0c2bced71c"], [wsp(i) for i in range(51)]):
        r = c.get("/api/v1/trade/discovery/identities", params=[("wsp_id", w) for w in ids], headers=trade["h"])
        assert r.status_code == 422, ids
    assert trade["twin"].requests == []
