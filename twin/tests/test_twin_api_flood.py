"""M8 flood layers through the twin API (twin/api/flood.py): coverage-state disclosure, scenario metadata, and the
fail-closed rule — a consumer is given a coverage STATE, never a hazard value, and never silence where data is missing.
Throwaway clusters; the flood run and the counties are SYNTHETIC (flood_support, the synthetic M3 bundle)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.twin import flood_contract as C
from PE.twin import ingest_flood as F

from .api_support import Api, keys  # noqa: F401
from .flood_support import (IMERG, TAMSAT, TWI, add_test_only_approvals, changed, flood_run, flood_validation, ingest,  # noqa: F401
                            ingest_m3_units, measured, q, register)


def err(r) -> tuple:
    return r.status_code, r.json()["error"]["code"]


def _api(db, keys):
    return Api(SimpleNamespace(db=db, worker=db.worker), keys, review=False)


@pytest.fixture
def bare(twin, keys):
    """A twin database with NOTHING in it: no county, no coverage record, no flood product."""
    a = _api(twin, keys)
    yield a
    a.close()


@pytest.fixture
def flood_api(twin, keys, m3_bundle, flood_run):
    ingest_m3_units(twin, m3_bundle)
    ingest(twin, flood_run["bundle"])
    a = _api(twin, keys)
    a.db = twin
    yield a
    a.close()


def _by(rows):
    return {(r["layer"], r["county"]): r for r in rows}


def _no_value_anywhere(obj) -> bool:
    """No entry of a response carries a hazard value: every 'value' is None."""
    if isinstance(obj, dict):
        return all((v is None if k == "value" else _no_value_anywhere(v)) for k, v in obj.items())
    if isinstance(obj, list):
        return all(_no_value_anywhere(v) for v in obj)
    return True


def test_every_flood_route_needs_a_session(bare):
    for path in ("/v1/flood/coverage", "/v1/flood/products", "/v1/flood/at?lon=36.8&lat=-1.3"):
        assert err(bare.client.get(path)) == (401, "unauthenticated"), path
        assert bare.client.get(path, headers=bare.user()).status_code == 200, path          # any session; nothing is public


def test_without_any_record_every_layer_still_has_an_explicit_state_and_no_value(bare):
    body = bare.get("/v1/flood/coverage").json()
    assert "Not a validated hydraulic model" in body["statement"] and "is not absence of flood hazard" in body["statement"]
    cov = body["coverage"]
    assert len(cov) == len(C.LAYERS) * 3 and {c["layer"] for c in cov} == set(C.LAYERS)
    assert all(c["state_source"] == "flood_contract_default" and c["products"] == 0 and c["dimensions"] == {} for c in cov)
    assert {c["state"] for c in cov} == {"acquired", "not_acquired", "unavailable"}
    assert all(c["value"] is None and c["value_status"] == "withheld" and c["reason"] for c in cov)
    assert all("NOT a statement of low or no flood hazard" in c["value_reason"] for c in cov)
    by = _by(cov)
    coastal = by[("flood_coastal_inundation", "KE-28")]
    assert coastal["state"] == "not_acquired" and coastal["acquisition_status"] == "NOT ACQUIRED"
    assert "DS-FLD-001" in coastal["catalogue_sources"] and "licence is NOT VERIFIED" in coastal["reason"]
    assert coastal["external_dependency"]
    assert by[("flood_hazard_scenario_depth", "KE-30")]["state"] == "unavailable"
    assert by[("flood_urban_drainage_network", "KE-31")]["state"] == "unavailable"
    assert by[(IMERG, "KE-30")]["state"] == "not_acquired" and "Earthdata" in by[(IMERG, "KE-30")]["external_dependency"]
    assert bare.get("/v1/flood/products").json()["products"] == []
    assert _no_value_anywhere(body)


def test_a_registered_screening_run_is_disclosed_as_unvalidated_with_its_state_not_a_value(flood_api):
    body = flood_api.get("/v1/flood/coverage").json()
    by = _by(body["coverage"])
    assert len(by) == len(C.LAYERS) * 3
    for layer in C.PRODUCED_LAYERS:
        for iso in C.COUNTIES:
            c = by[(layer, iso)]
            if layer == IMERG:
                assert (c["state"], c["products"], c["state_source"]) == ("not_acquired", 0, "coverage_record")
                continue
            assert (c["state"], c["products"], c["state_source"]) == ("processed_awaiting_qc", 1, "coverage_record"), (layer, iso)
            assert set(c["dimensions"]) == set(C.DIMENSIONS)
            assert all(d["state"] == "processed_awaiting_qc" for d in c["dimensions"].values())
            assert any("validation NOT VERIFIED" in x for x in c["dimensions"]["quality"]["limitations"])
            assert (c["value"], c["value_status"]) == (None, "withheld")
            assert "'processed_awaiting_qc'" in c["value_reason"] and "NOT a statement of low or no flood hazard" in c["value_reason"]
    # the layers nobody can produce keep their recorded state, reason and dependency
    c = by[("flood_coastal_inundation", "KE-28")]
    assert (c["state"], c["state_source"], c["acquisition_status"]) == ("not_acquired", "coverage_record", "NOT ACQUIRED")
    assert "DS-FLD-001" in c["reason"] and c["external_dependency"] and c["value"] is None
    assert by[("flood_coastal_inundation", "KE-30")]["state"] == "unavailable"
    assert "not a statement about other flood hazards" in by[("flood_coastal_inundation", "KE-30")]["reason"]
    assert {by[("flood_hazard_scenario_depth", c)]["state"] for c in ("KE-30", "KE-31")} == {"unavailable"}
    assert "validated" not in {c["state"] for c in body["coverage"]} and _no_value_anywhere(body)
    one = flood_api.get("/v1/flood/coverage", county="KE-28", layer="flood_terrain_hand").json()["coverage"]
    assert [(c["layer"], c["county"], c["county_name"]) for c in one] == [("flood_terrain_hand", "KE-28", "Mombasa")]


def test_products_carry_the_complete_scenario_contract(flood_api, flood_run):
    body = flood_api.get("/v1/flood/products").json()
    products = body["products"]
    assert body["count"] == len(products) == 15 and "Regional SCREENING" in body["statement"]
    src = {(p["layer"], p["county_iso"]): p for p in flood_run["bundle"]["products"]}
    complete = 0
    for p in products:
        s = src[(p["layer"], p["county"])]
        complete += bool(p["scenario"]["id"] and p["scenario"]["description"] and p["scenario_date"]["start"] < p["scenario_date"]["end"]
                         and p["return_period"] and p["validation"]["status"] and p["validation"]["method"] and p["run_id"]
                         and p["model"]["id"] and p["model"]["version"] and p["crs"] and p["units"] and p["nodata"] is not None
                         and p["resolution_m"] and p["resolution_label"] and p["limitations"] and p["inputs"] and p["file"]["sha256"])
        assert (p["label"], p["product_class"], p["resolution_label"], p["resolution_m"]) == ("REGIONAL SCREENING", "regional_screening", "regional", 30.0)
        assert (p["return_period"], p["return_period_basis"]) == ("not established", None)
        assert p["validation"] == {"status": "NOT VERIFIED", "result_class": "none", "evidence_class": "none",
                                   "method": s["validation"]["method"], "evidence_ref": None, "csi": None, "evidence": [],
                                   "declared_unverified": None}
        assert (p["crs"], p["nodata"], p["units"], p["run_id"]) == ("EPSG:32737", -9999.0, s["units"], flood_run["bundle"]["run_id"])
        assert p["file"]["sha256"] == s["sha256"] and p["file"]["served"] is False
        assert p["statements"] == {"validated_hydraulic_model": False, "site_level_depth": False, "authoritative_warning": False}
        assert p["extent"]["clipped_at_county_boundary"] is False
        assert (p["coverage_state"], p["value"], p["value_status"]) == ("processed_awaiting_qc", None, "withheld")
        assert p["footprint"]["type"] == "Polygon" and p["scenario"]["id"] == s["scenario"]["id"]
    assert complete == len(products)                                      # 100 % scenario / return-period / date labelling
    tamsat = flood_api.get("/v1/flood/products", layer=TAMSAT, county="KE-30").json()["products"]
    assert len(tamsat) == 1 and tamsat[0]["scenario"]["rainfall_source_id"] == "rain.tamsat_v3_1"
    assert tamsat[0]["scenario_date"] == {"start": "2020-04-01", "end": "2020-05-01"}
    assert any("2020 only" in x for x in tamsat[0]["limitations"]) and any("never blended" in x for x in tamsat[0]["limitations"])
    assert flood_api.get("/v1/flood/products", layer=IMERG).json()["products"] == []    # nothing stands in for the missing provider
    assert flood_api.get("/v1/flood/products", limit=2).json()["count"] == 2
    assert _no_value_anywhere(body)


def test_invalid_filters_are_refused(flood_api):
    assert err(flood_api.get("/v1/flood/coverage", county="KE-01")) == (422, "invalid_input")
    assert err(flood_api.get("/v1/flood/coverage", layer="flood_made_up")) == (422, "invalid_input")
    assert err(flood_api.get("/v1/flood/products", layer="rainfall_tamsat_v3_1_monthly")) == (422, "invalid_input")
    assert flood_api.get("/v1/flood/products", limit=0).status_code == 422
    assert flood_api.get("/v1/flood/at", lon=500, lat=0).status_code == 422
    assert flood_api.get("/v1/flood/at", lon=36.8).status_code == 422
    assert err(flood_api.get("/v1/flood/at", lon=36.8, lat=-1.3, layer="nope")) == (422, "invalid_input")


def test_at_a_point_the_answer_is_the_state_of_each_layer_never_a_depth(flood_api):
    lon, lat = q(flood_api.db, """SELECT ST_X(p), ST_Y(p) FROM (SELECT ST_PointOnSurface(b.geom) AS p FROM admin_boundary_version b
                                    JOIN admin_unit u USING (admin_unit_uid) WHERE u.code = 'KE-28' ORDER BY b.version LIMIT 1) x""")[0]
    body = flood_api.get("/v1/flood/at", lon=lon, lat=lat).json()
    assert body["counties"] == ["KE-28"] and len(body["layers"]) == len(C.LAYERS)
    by = {x["layer"]: x for x in body["layers"]}
    assert (by["flood_terrain_hand"]["state"], by["flood_terrain_hand"]["value"]) == ("processed_awaiting_qc", None)
    assert (by["flood_coastal_inundation"]["state"], by["flood_coastal_inundation"]["value_status"]) == ("not_acquired", "withheld")
    assert by["flood_coastal_inundation"]["external_dependency"]
    assert "no value is given for the point" in body["note"] and _no_value_anywhere(body)
    forbidden = {"depth", "depth_m", "hazard", "risk", "safe", "low_risk"}
    assert not forbidden & set(body) and not any(forbidden & set(x) for x in body["layers"])
    one = flood_api.get("/v1/flood/at", lon=lon, lat=lat, layer="flood_terrain_sink_depth").json()["layers"]
    assert [x["layer"] for x in one] == ["flood_terrain_sink_depth"]
    # outside the counties: nothing is known — said in so many words, never an empty "all clear"
    out = flood_api.get("/v1/flood/at", lon=10.0, lat=50.0).json()
    assert (out["counties"], out["coverage_state"], out["value"], out["value_status"], out["layers"]) == ([], "no_coverage_record", None, "withheld", [])
    assert "not a statement of low or no flood hazard" in out["note"]


def test_a_validated_record_without_a_measured_validation_behind_it_is_not_believed(flood_api):
    by_hand = """INSERT INTO coverage_record (layer, admin_unit_uid, dimension, state, origin_basis, evaluated_at, evidence_ref)
                 SELECT 'flood_terrain_twi', u.admin_unit_uid, d::coverage_dimension, 'validated', '{external_reference}',
                        now(), 'by hand' FROM admin_unit u, unnest(ARRAY['geographic', 'analytical', 'quality']) d
                  WHERE u.code = 'KE-31'"""
    su = flood_api.db.superuser()
    try:
        with pytest.raises(DBAPIError, match="twin flood: coverage"):     # twin 0024: the database refuses the record itself …
            with su.begin() as c:
                c.execute(text(by_hand))
        with su.begin() as c:                                             # … so it is forced in with the triggers switched off,
            c.execute(text("SET LOCAL session_replication_role = replica"))   # by hand, as no ingestion path would write it
            c.execute(text(by_hand))
    finally:
        su.dispose()
    c = _by(flood_api.get("/v1/flood/coverage", layer="flood_terrain_twi").json()["coverage"])
    assert (c[("flood_terrain_twi", "KE-31")]["state"], c[("flood_terrain_twi", "KE-31")]["state_source"]) == \
        ("inconsistent_validation_record", "coverage_record_refused")
    assert (c[("flood_terrain_twi", "KE-31")]["value"], c[("flood_terrain_twi", "KE-31")]["value_status"]) == (None, "withheld")
    assert c[("flood_terrain_twi", "KE-30")]["state"] == "processed_awaiting_qc"
    p = flood_api.get("/v1/flood/products", layer="flood_terrain_twi", county="KE-31").json()["products"][0]
    assert (p["coverage_state"], p["validation"]["status"], p["value"]) == ("inconsistent_validation_record", "NOT VERIFIED", None)


def test_a_declared_measured_validation_changes_nothing_and_a_verified_formal_pass_still_serves_no_value(flood_api, flood_run,
                                                                                                          flood_validation):
    """M8 closure. Before it, a bundle DECLARING a MEASURED CSI of 0.71 was ingested and the layer answered
    'validated_with_limitations'. Now the declaration is refused and nothing changes; the state changes only behind a
    verified FORMAL PASS (here: synthetic records under TEST-ONLY approvals in the disposable database) — and even
    then no value is served."""
    with pytest.raises(F.Refused, match="a bundle cannot declare its own validation"):
        ingest(flood_api.db, changed(flood_run["bundle"], lambda d: measured(d, "flood_terrain_hand", "KE-30", 0.71)))
    by = _by(flood_api.get("/v1/flood/coverage", layer="flood_terrain_hand").json()["coverage"])
    c = by[("flood_terrain_hand", "KE-30")]
    assert (c["state"], c["state_source"], c["products"]) == ("processed_awaiting_qc", "coverage_record", 1)
    assert (c["value"], c["value_status"]) == (None, "withheld")
    only = flood_api.get("/v1/flood/products", layer="flood_terrain_hand", county="KE-30").json()["products"]
    assert len(only) == 1 and (only[0]["validation"]["status"], only[0]["validation"]["csi"]) == ("NOT VERIFIED", None)
    # an EXPLORATORY comparison (no approval in the registry) is reported as one and changes nothing
    register(flood_api.db, flood_validation["records"]["exploratory"])
    by = _by(flood_api.get("/v1/flood/coverage", layer=TWI).json()["coverage"])
    assert (by[(TWI, "KE-30")]["state"], by[(TWI, "KE-30")]["value_status"]) == ("processed_awaiting_qc", "withheld")
    p = flood_api.get("/v1/flood/products", layer=TWI, county="KE-30").json()["products"][0]
    assert (p["validation"]["status"], p["validation"]["result_class"], p["validation"]["csi"], p["coverage_state"]) == \
        ("NOT VERIFIED", "exploratory", None, "processed_awaiting_qc")
    assert "NOT a validation result" in p["validation"]["evidence"][0]["statement"]
    # a verified formal PASS (TEST-ONLY approvals; the owner path): the state changes — and still no value is served
    add_test_only_approvals(flood_api.db, flood_validation)
    register(flood_api.db, flood_validation["records"]["formal_pass"], owner_path=True)
    by = _by(flood_api.get("/v1/flood/coverage", layer=TWI).json()["coverage"])
    c = by[(TWI, "KE-30")]
    assert (c["state"], c["state_source"], c["products"]) == ("validated_with_limitations", "coverage_record", 1)
    assert (c["value"], c["value_status"]) == (None, "not_served_by_this_api")
    assert by[(TWI, "KE-28")]["state"] == "processed_awaiting_qc"
    newest = flood_api.get("/v1/flood/products", layer=TWI, county="KE-30").json()["products"][0]
    assert newest["validation"]["status"] == "FORMAL PASS" and newest["validation"]["csi"] == flood_validation["records"]["formal_pass"]["score"]["csi"]
    assert (newest["label"], newest["return_period"], newest["coverage_state"]) == ("REGIONAL SCREENING", "not established", "validated_with_limitations")
    assert newest["statements"]["validated_hydraulic_model"] is False     # a validated SCREENING layer is still not a hydraulic model
    assert _no_value_anywhere(flood_api.get("/v1/flood/products").json()) and _no_value_anywhere(flood_api.get("/v1/flood/coverage").json())


def test_the_openapi_contract_documents_the_flood_paths(bare):
    paths = bare.client.get("/openapi.json").json()["paths"]
    for path in ("/v1/flood/coverage", "/v1/flood/products", "/v1/flood/at"):
        op = paths[path]["get"]
        assert op["summary"] and op.get("security") and {"401", "403", "404", "422", "503"} <= set(op["responses"]), path
    assert "never a hazard value" in paths["/v1/flood/coverage"]["get"]["summary"]
