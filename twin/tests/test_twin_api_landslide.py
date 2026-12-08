"""M9 landslide layers through the twin API (twin/api/landslide.py): coverage-state disclosure, product metadata, and
the fail-closed rule — a consumer is given a coverage STATE, never a susceptibility value, never a class, never a file,
and never silence where data is missing. No landslide layer can be validated in this version: a record that says so is
not believed. Throwaway clusters; the run and the counties are SYNTHETIC (landslide_support, the synthetic M3 bundle)."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from PE.twin import landslide_contract as C

from .api_support import Api, keys  # noqa: F401
from .landslide_support import INDEX, RELIEF, ingest, ingest_m3_units, landslide_run, q  # noqa: F401

PATHS = ("/v1/landslide/coverage", "/v1/landslide/products", "/v1/landslide/at")


def err(r) -> tuple:
    return r.status_code, r.json()["error"]["code"]


def _api(db, keys):
    return Api(SimpleNamespace(db=db, worker=db.worker), keys, review=False)


@pytest.fixture
def bare(twin, keys):
    """A twin database with NOTHING in it: no county, no coverage record, no landslide product."""
    a = _api(twin, keys)
    yield a
    a.close()


@pytest.fixture
def landslide_api(twin, keys, m3_bundle, landslide_run):
    ingest_m3_units(twin, m3_bundle)
    ingest(twin, landslide_run["bundle"])
    a = _api(twin, keys)
    a.db = twin
    yield a
    a.close()


def _by(rows):
    return {(r["layer"], r["county"]): r for r in rows}


def _no_value_anywhere(obj) -> bool:
    """No entry of a response carries a value: every 'value' is None."""
    if isinstance(obj, dict):
        return all((v is None if k == "value" else _no_value_anywhere(v)) for k, v in obj.items())
    if isinstance(obj, list):
        return all(_no_value_anywhere(v) for v in obj)
    return True


def _keys(obj, out=None) -> set:
    out = set() if out is None else out
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.add(k)
            _keys(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _keys(v, out)
    return out


# keys that would carry a susceptibility value, a class or a statistic of the values — none may appear in any response
FORBIDDEN_KEYS = {"susceptibility", "index", "index_value", "score", "probability", "class", "classes", "risk", "risk_class",
                  "hazard", "hazard_class", "safe", "stable", "low_risk", "min", "max", "mean", "std", "percentiles", "p95",
                  "stats", "sector_cells", "href", "url", "download"}


def test_every_landslide_route_needs_a_session(bare):
    for path in ("/v1/landslide/coverage", "/v1/landslide/products", "/v1/landslide/at?lon=36.1&lat=-0.3"):
        assert err(bare.client.get(path)) == (401, "unauthenticated"), path
        assert bare.client.get(path, headers=bare.user()).status_code == 200, path          # any session; nothing is public
    for path in PATHS:                                                    # read-only: no route writes
        for method in ("post", "put", "patch", "delete"):
            assert getattr(bare.client, method)(path, headers=bare.user()).status_code == 405, (method, path)


def test_without_any_record_every_layer_still_has_an_explicit_state_and_no_value(bare):
    body = bare.get("/v1/landslide/coverage").json()
    assert "UNVALIDATED" in body["statement"] and "does not mean that a slope is stable" in body["statement"]
    assert body["validation"] == "NOT VERIFIED — DATA-BLOCKED" and body["disclosable_states"] == []
    cov = body["coverage"]
    assert len(cov) == len(C.LAYERS) * 3 and {c["layer"] for c in cov} == set(C.LAYERS)
    assert all(c["state_source"] == "landslide_contract_default" and c["products"] == 0 and c["dimensions"] == {} for c in cov)
    assert {c["state"] for c in cov} == {"acquired", "not_acquired", "unavailable"}
    assert all(c["value"] is None and c["value_status"] == "withheld" and c["reason"] for c in cov)
    assert all("NOT a statement of low or no landslide susceptibility" in c["value_reason"] for c in cov)
    by = _by(cov)
    inv = by[("landslide_inventory_national", "KE-31")]
    assert inv["state"] == "unavailable" and "DS-LS-004" in inv["catalogue_sources"] and inv["external_dependency"]
    assert by[("landslide_inventory_global_coolr", "KE-30")]["state"] == "not_acquired"
    assert by[("landslide_susceptibility_global_lhasa", "KE-28")]["state"] == "not_acquired"
    assert by[(INDEX, "KE-31")]["state"] == "acquired" and "no product exists" in by[(INDEX, "KE-31")]["reason"]
    assert bare.get("/v1/landslide/products").json()["products"] == []
    assert _no_value_anywhere(body) and not FORBIDDEN_KEYS & _keys(body)


def test_a_registered_screening_run_is_disclosed_as_unvalidated_with_its_state_not_a_value(landslide_api):
    body = landslide_api.get("/v1/landslide/coverage").json()
    by = _by(body["coverage"])
    assert len(by) == len(C.LAYERS) * 3
    for layer in C.PRODUCED_LAYERS:
        for iso in C.COUNTIES:
            c = by[(layer, iso)]
            assert (c["state"], c["products"], c["state_source"]) == ("processed_awaiting_qc", 1, "coverage_record"), (layer, iso)
            assert set(c["dimensions"]) == set(C.DIMENSIONS)
            assert all(d["state"] == "processed_awaiting_qc" for d in c["dimensions"].values())
            assert any("validation NOT VERIFIED — DATA-BLOCKED" in x for x in c["dimensions"]["quality"]["limitations"])
            assert (c["value"], c["value_status"], c["validation"]) == (None, "withheld", "NOT VERIFIED — DATA-BLOCKED")
            assert "'processed_awaiting_qc'" in c["value_reason"]
            assert "NOT a statement of low or no landslide susceptibility" in c["value_reason"]
            assert 0 < c["dimensions"]["geographic"]["fraction"] <= 1     # the share of the domain that HAS a value
            if layer in (INDEX, RELIEF):
                assert c["dimensions"]["geographic"]["fraction"] < 1      # incomplete windows are missing, not rounded up
    # the layers nobody can produce keep their recorded state, reason and dependency
    c = by[("landslide_inventory_national", "KE-31")]
    assert (c["state"], c["state_source"], c["acquisition_status"]) == ("unavailable", "coverage_record", "NOT ACQUIRED")
    assert "DS-LS-004" in c["reason"] and c["external_dependency"] and c["value"] is None
    assert by[("landslide_susceptibility_model", "KE-31")]["state"] == "unavailable"
    assert not {c["state"] for c in body["coverage"]} & {"validated", "validated_with_limitations"}
    assert _no_value_anywhere(body) and not FORBIDDEN_KEYS & _keys(body)
    one = landslide_api.get("/v1/landslide/coverage", county="KE-31", layer=INDEX).json()["coverage"]
    assert [(c["layer"], c["county"], c["county_name"]) for c in one] == [(INDEX, "KE-31", "Nakuru")]


def test_products_carry_the_complete_contract_and_no_value_statistic_or_file(landslide_api, landslide_run):
    body = landslide_api.get("/v1/landslide/products").json()
    products = body["products"]
    assert body["count"] == len(products) == 15 and body["validation"] == "NOT VERIFIED — DATA-BLOCKED"
    src = {(p["layer"], p["county_iso"]): p for p in landslide_run["bundle"]["products"]}
    complete = 0
    for p in products:
        s = src[(p["layer"], p["county"])]
        complete += bool(p["scenario"]["id"] and p["scenario"]["description"] and p["scenario_date"]["start"] < p["scenario_date"]["end"]
                         and p["validation"]["status"] and p["validation"]["method"] and p["validation"]["reason"] and p["run_id"]
                         and p["model"]["id"] and p["model"]["version"] and p["crs"] and p["units"] and p["nodata"] is not None
                         and p["resolution_m"] and p["resolution_label"] and p["limitations"] and p["inputs"] and p["file"]["sha256"])
        assert (p["label"], p["labels"]) == ("REGIONAL · PROVISIONAL · UNVALIDATED", ["REGIONAL", "PROVISIONAL", "UNVALIDATED"])
        assert (p["product_class"], p["resolution_label"], p["resolution_m"], p["kind"]) == ("regional_screening", "regional", 30.0, s["kind"])
        assert p["validation"]["status"] == "NOT VERIFIED" and p["validation"]["gate"] == "NOT VERIFIED — DATA-BLOCKED"
        assert p["validation"]["auc"] is None and p["validation"]["evidence_class"] == "none"
        assert p["validation"]["provisional_target_auc"] == 0.75 and "not an Owner-approved" in p["validation"]["target_status"]
        assert (p["crs"], p["nodata"], p["units"], p["run_id"]) == ("EPSG:32737", -9999.0, s["units"], landslide_run["bundle"]["run_id"])
        assert p["file"]["sha256"] == s["sha256"] and p["file"]["served"] is False
        assert p["surface_model"] == "digital_surface_model" and "not bare earth" in p["surface_note"]
        assert p["statements"] and not any(p["statements"].values())
        assert p["extent"]["clipped_at_county_boundary"] is False and p["record_consistent"] is True
        assert (p["coverage_state"], p["value"], p["value_status"]) == ("processed_awaiting_qc", None, "withheld")
        assert p["footprint"]["type"] == "Polygon" and p["scenario"]["id"] == "static-terrain-no-trigger"
        # coverage / NoData counts are disclosed; statistics of the VALUES are not
        assert p["coverage_statistics"]["valid_cells"] == s["stats"]["valid_cells"]
        assert p["coverage_statistics"]["nodata_cells_in_domain"] == s["stats"]["nodata_cells_in_domain"]
        if p["layer"] in (INDEX, RELIEF):
            assert p["coverage_statistics"]["nodata_cells_in_domain"] > 0  # the missing cells are counted and shown
        assert set(p["coverage_statistics"]) == {"valid_cells", "domain_cells", "nodata_cells_in_domain",
                                                 "valid_fraction_of_domain", "nodata_percent_of_domain"}
    assert complete == len(products)
    idx = landslide_api.get("/v1/landslide/products", layer=INDEX, county="KE-31").json()["products"]
    assert len(idx) == 1 and idx[0]["method"]["weights"] == {"slope": 0.6, "relief": 0.25, "convergence": 0.15}
    assert "engineering assumptions" in idx[0]["method"]["weights_status"] and idx[0]["county_name"] == "Nakuru"
    assert landslide_api.get("/v1/landslide/products", layer="landslide_inventory_national").json()["products"] == []
    assert landslide_api.get("/v1/landslide/products", limit=2).json()["count"] == 2
    assert _no_value_anywhere(body) and not FORBIDDEN_KEYS & _keys(body)
    # the numbers of the index are nowhere in the response: not its mean, not a percentile, not its extremes
    text_ = json.dumps(body)
    for p in landslide_run["bundle"]["products"]:
        for k in ("mean", "min", "max"):
            v = p["stats"].get(k)
            if isinstance(v, float) and v not in (0.0, 1.0) and abs(v) > 1e-9:
                assert repr(v) not in text_ and str(round(v, 6)) not in text_, (p["layer"], k)


def test_invalid_filters_are_refused(landslide_api):
    assert err(landslide_api.get("/v1/landslide/coverage", county="KE-01")) == (422, "invalid_input")
    assert err(landslide_api.get("/v1/landslide/coverage", layer="landslide_made_up")) == (422, "invalid_input")
    assert err(landslide_api.get("/v1/landslide/products", layer="flood_terrain_twi")) == (422, "invalid_input")
    assert landslide_api.get("/v1/landslide/products", limit=0).status_code == 422
    assert landslide_api.get("/v1/landslide/products", limit=501).status_code == 422
    assert landslide_api.get("/v1/landslide/at", lon=500, lat=0).status_code == 422
    assert landslide_api.get("/v1/landslide/at", lon=36.1).status_code == 422
    assert err(landslide_api.get("/v1/landslide/at", lon=36.1, lat=-0.3, layer="nope")) == (422, "invalid_input")
    assert err(landslide_api.get("/v1/landslide/coverage", layer="x' OR '1'='1")) == (422, "invalid_input")


def test_at_a_point_the_answer_is_the_state_of_each_layer_never_a_value(landslide_api):
    lon, lat = q(landslide_api.db, """SELECT ST_X(p), ST_Y(p) FROM (SELECT ST_PointOnSurface(b.geom) AS p FROM admin_boundary_version b
                                        JOIN admin_unit u USING (admin_unit_uid) WHERE u.code = 'KE-31' ORDER BY b.version LIMIT 1) x""")[0]
    body = landslide_api.get("/v1/landslide/at", lon=lon, lat=lat).json()
    assert body["counties"] == ["KE-31"] and len(body["layers"]) == len(C.LAYERS)
    by = {x["layer"]: x for x in body["layers"]}
    assert (by[INDEX]["state"], by[INDEX]["value"], by[INDEX]["value_status"]) == ("processed_awaiting_qc", None, "withheld")
    assert (by["landslide_inventory_national"]["state"], by["landslide_inventory_national"]["value_status"]) == ("unavailable", "withheld")
    assert by["landslide_inventory_national"]["external_dependency"]
    assert "no value is given for the point" in body["note"] and _no_value_anywhere(body)
    assert not FORBIDDEN_KEYS & _keys(body)
    one = landslide_api.get("/v1/landslide/at", lon=lon, lat=lat, layer=RELIEF).json()["layers"]
    assert [x["layer"] for x in one] == [RELIEF]
    # outside the counties: nothing is known — said in so many words, never an empty "all clear"
    out = landslide_api.get("/v1/landslide/at", lon=10.0, lat=50.0).json()
    assert (out["counties"], out["coverage_state"], out["value"], out["value_status"], out["layers"]) == \
        ([], "no_coverage_record", None, "withheld", [])
    assert "not a statement of low or no landslide susceptibility" in out["note"]
    assert "not a statement that a slope is stable" in out["value_reason"]


def _plant_validated(db, layer, iso, dimensions, state="validated"):
    """What no ingestion path writes and what the database refuses: with the guard disabled, as on a damaged database."""
    su = db.superuser()
    try:
        with su.begin() as c:
            c.execute(text("ALTER TABLE coverage_record DISABLE TRIGGER trg_coverage_record_landslide_validated"))
            c.execute(text("""INSERT INTO coverage_record (layer, admin_unit_uid, dimension, state, origin_basis, generation_uid,
                                                           evaluated_at, evidence_ref)
                              SELECT :layer, u.admin_unit_uid, d::coverage_dimension, CAST(:state AS coverage_state), '{external_reference}',
                                     (SELECT generation_uid FROM landslide_product LIMIT 1), now() + interval '1 second', 'by hand'
                                FROM admin_unit u, unnest(CAST(:dims AS text[])) d WHERE u.code = :iso"""),
                      {"layer": layer, "state": state, "iso": iso, "dims": "{" + ",".join(dimensions) + "}"})
            c.execute(text("ALTER TABLE coverage_record ENABLE TRIGGER trg_coverage_record_landslide_validated"))
    finally:
        su.dispose()


@pytest.mark.parametrize("state, dims", [("validated", ("geographic", "analytical", "quality")),
                                         ("validated_with_limitations", ("geographic", "analytical", "quality")),
                                         ("validated", ("quality",)), ("validated_with_limitations", ("geographic",))])
def test_a_validated_record_is_never_believed_and_the_value_stays_withheld(landslide_api, state, dims):
    _plant_validated(landslide_api.db, INDEX, "KE-31", dims, state)
    c = _by(landslide_api.get("/v1/landslide/coverage", layer=INDEX).json()["coverage"])
    assert (c[(INDEX, "KE-31")]["state"], c[(INDEX, "KE-31")]["state_source"]) == \
        ("inconsistent_validation_record", "coverage_record_refused")
    assert (c[(INDEX, "KE-31")]["value"], c[(INDEX, "KE-31")]["value_status"]) == (None, "withheld")
    assert c[(INDEX, "KE-30")]["state"] == "processed_awaiting_qc"        # one county's bad record is not another's
    p = landslide_api.get("/v1/landslide/products", layer=INDEX, county="KE-31").json()["products"][0]
    assert (p["coverage_state"], p["validation"]["status"], p["validation"]["auc"], p["value"], p["value_status"]) == \
        ("inconsistent_validation_record", "NOT VERIFIED", None, None, "withheld")
    assert p["label"] == "REGIONAL · PROVISIONAL · UNVALIDATED"
    lon, lat = q(landslide_api.db, """SELECT ST_X(p), ST_Y(p) FROM (SELECT ST_PointOnSurface(b.geom) AS p FROM admin_boundary_version b
                                        JOIN admin_unit u USING (admin_unit_uid) WHERE u.code = 'KE-31' ORDER BY b.version LIMIT 1) x""")[0]
    at = {x["layer"]: x for x in landslide_api.get("/v1/landslide/at", lon=lon, lat=lat).json()["layers"]}
    assert (at[INDEX]["state"], at[INDEX]["value"], at[INDEX]["value_status"]) == ("inconsistent_validation_record", None, "withheld")
    body = landslide_api.get("/v1/landslide/coverage").json()
    assert not {x["state"] for x in body["coverage"]} & {"validated", "validated_with_limitations"}


def test_a_validated_record_for_a_layer_without_any_product_is_not_believed_either(landslide_api):
    _plant_validated(landslide_api.db, "landslide_susceptibility_model", "KE-30", ("geographic", "analytical", "quality"))
    c = _by(landslide_api.get("/v1/landslide/coverage", layer="landslide_susceptibility_model").json()["coverage"])
    x = c[("landslide_susceptibility_model", "KE-30")]
    assert (x["state"], x["state_source"], x["products"], x["value"], x["value_status"]) == \
        ("inconsistent_validation_record", "coverage_record_refused", 0, None, "withheld")
    assert x["reason"] and x["external_dependency"]                       # … and it still says what the layer lacks
    assert c[("landslide_susceptibility_model", "KE-31")]["state"] == "unavailable"


def test_the_openapi_contract_documents_the_landslide_paths(bare):
    paths = bare.client.get("/openapi.json").json()["paths"]
    for path in PATHS:
        assert set(paths[path]) == {"get"}, path
        op = paths[path]["get"]
        assert op["summary"] and op.get("security") and {"401", "403", "404", "422", "503"} <= set(op["responses"]), path
    assert "never a susceptibility value" in paths["/v1/landslide/coverage"]["get"]["summary"]
    assert "UNVALIDATED" in paths["/v1/landslide/products"]["get"]["summary"]
    assert not [p for p in paths if p.startswith("/v1/landslide/") and p not in PATHS]     # no value, tile or file route
