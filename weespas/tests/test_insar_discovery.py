"""GET /insar/discovery/* — the Twin client's door to Commerce's public discovery contract (M11 / WP-C11).

The Commerce S2S read is monkeypatched (as in test_shops_by_buildings.py); the contract itself is tested in
commerce/tests/test_discovery_*.py. SYNTHETIC answers only.

  1. the buildings answer is Commerce's, minus anything not asked or listed under another building (nothing is
     placed by proximity here either); the read is bound to the caller's session;
  2. no identity, more than the cap, or a non-canonical identity → 422 and no Commerce call;
  3. a Commerce failure degrades to ``partial: true`` with no cards (incomplete — not "no shops");
  4. Commerce's refusals (404 / 409 ward unavailable / 422) are relayed with their code;
  5. telemetry-gated (no token → refused) and rate-limited.
"""
import pytest
from fastapi.testclient import TestClient

from PE.weespas.main import app
from PE.weespas.services import commerce_discovery_client as cdc
from PE.weespas.services import entitlement_service
from PE.weespas.services.auth_service import TelemetryPrincipal, require_insar_telemetry_principal

from tests.building_identity_helpers import wsp

B1, B2 = wsp(1), wsp(2)
FORMAT = "pe-commerce-discovery/1"


def _card(shop_id, building):
    return {"shop_id": shop_id, "business_id": "biz-" + shop_id, "name": shop_id, "trading_name": "T",
            "building": {"wsp_id": building} if building else None}


@pytest.fixture
def env(monkeypatch):
    calls, state = [], {"fail": None, "allow": True}

    def discovery_get(kind, user_id, role, *, params=None, shop_id=None, sid=None, epoch=0):
        calls.append((kind, user_id, role, params, shop_id, sid, epoch))
        if state["fail"] is not None:
            raise state["fail"]
        if kind == "buildings":
            return {"format": FORMAT, "truncated": False, "building_rule": "linked_by_twin_reference_only",
                    "buildings": [{"wsp_id": B1, "shops": [_card("s1", B1), _card("s2", B1)]},
                                  {"wsp_id": wsp(40), "shops": [_card("x", wsp(40))]},          # not asked
                                  {"wsp_id": B2, "shops": [_card("y", B1)]}]}                  # listed elsewhere
        return {"format": FORMAT, "shops": [_card("s3", None)], "truncated": False}

    monkeypatch.setattr(cdc, "discovery_get", discovery_get)
    monkeypatch.setattr(entitlement_service, "check_rate_limit", lambda *a, **k: state["allow"])
    app.dependency_overrides[require_insar_telemetry_principal] = \
        lambda: TelemetryPrincipal(sub="user-1", sid="sid-1", epoch=3)
    yield {"client": TestClient(app), "calls": calls, "state": state}
    app.dependency_overrides.pop(require_insar_telemetry_principal, None)


def test_buildings_pass_commerce_cards_for_asked_buildings_only(env):
    r = env["client"].get("/api/v1/insar/discovery/buildings", params=[("wsp_id", B1), ("wsp_id", B2), ("wsp_id", B1)])
    assert r.status_code == 200
    body = r.json()
    assert body["format"] == FORMAT and body["partial"] is False
    assert [b["wsp_id"] for b in body["buildings"]] == [B1]
    assert [c["shop_id"] for c in body["buildings"][0]["shops"]] == ["s1", "s2"]
    assert env["calls"] == [("buildings", "user-1", "user", [("wsp_id", B1), ("wsp_id", B2)], None, "sid-1", 3)]


@pytest.mark.parametrize("ids", [[], ["building-1"], [B1, "wsp:building:short"], [wsp(i) for i in range(51)]])
def test_bad_identities_are_422_and_ask_commerce_nothing(env, ids):
    r = env["client"].get("/api/v1/insar/discovery/buildings", params=[("wsp_id", w) for w in ids])
    assert r.status_code == 422 and env["calls"] == []


def test_a_commerce_failure_is_partial_never_no_shops(env):
    env["state"]["fail"] = cdc.CommerceDiscoveryError("discovery buildings request failed: Timeout")
    body = env["client"].get("/api/v1/insar/discovery/buildings", params={"wsp_id": B1}).json()
    assert body == {"format": FORMAT, "buildings": [], "truncated": False,
                    "building_rule": "linked_by_twin_reference_only", "partial": True}
    body = env["client"].get("/api/v1/insar/discovery/street", params={"line": "36.8,-1.29;36.81,-1.29"}).json()
    assert body["partial"] is True and body["shops"] == []
    assert env["client"].get("/api/v1/insar/discovery/shops/s1").status_code == 503


def test_commerce_refusals_are_relayed(env):
    env["state"]["fail"] = cdc.CommerceDiscoveryError("refused", status=404, detail={"code": "not-found"})
    r = env["client"].get("/api/v1/insar/discovery/compare/s1", params=[("with", "s2")])
    assert r.status_code == 404 and r.json()["detail"] == {"code": "not-found"}
    env["state"]["fail"] = cdc.CommerceDiscoveryError("refused", status=422, detail={"code": "line-too-long"})
    r = env["client"].get("/api/v1/insar/discovery/street", params={"line": "1,2;3,4"})
    assert r.status_code == 422 and r.json()["detail"] == {"code": "line-too-long"}


def test_street_and_compare_forward_only_the_contract_parameters(env):
    env["client"].get("/api/v1/insar/discovery/street",
                      params={"line": "36.8,-1.29;36.81,-1.29", "width_m": 30, "shop_category": "butchery"})
    env["client"].get("/api/v1/insar/discovery/compare/s1", params=[("with", "s2"), ("with", "s3")])
    assert env["calls"][0][0] == "street" and env["calls"][0][3] == [
        ("line", "36.8,-1.29;36.81,-1.29"), ("width_m", "30.0"), ("shop_category", "butchery")]
    assert env["calls"][1][0] == "compare" and env["calls"][1][4] == "s1"
    assert env["calls"][1][3] == [("with", "s2"), ("with", "s3")]
    r = env["client"].get("/api/v1/insar/discovery/compare/s1", params=[("with", f"s{i}") for i in range(4)])
    assert r.status_code == 422


def test_rate_limited(env):
    env["state"]["allow"] = False
    assert env["client"].get("/api/v1/insar/discovery/buildings", params={"wsp_id": B1}).status_code == 429


def test_telemetry_token_required():
    app.dependency_overrides.pop(require_insar_telemetry_principal, None)
    r = TestClient(app).get("/api/v1/insar/discovery/buildings", params={"wsp_id": B1})
    assert r.status_code in (401, 403)


def test_client_refuses_a_document_of_another_contract(monkeypatch):
    class Resp:
        status_code, ok = 200, True

        @staticmethod
        def json():
            return {"format": "something-else/1", "shops": []}

    monkeypatch.setattr(cdc.requests, "get", lambda *a, **k: Resp())
    monkeypatch.setattr(cdc, "create_commerce_token", lambda *a, **k: "t")
    with pytest.raises(cdc.CommerceDiscoveryError):
        cdc.discovery_get("street", "u", "user", params=[("line", "1,2;3,4")])
