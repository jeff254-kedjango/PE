"""M11 Core through the twin API (twin/api/urban.py) on DISPOSABLE PostgreSQL + PostGIS (twin/tests/conftest.py).

Every building, parcel, height and boundary written here is a SYNTHETIC TEST FIXTURE (origin 'simulated', boundary
legal_status 'test_fixture'): it is placed inside the approximate test boxes of tests/helpers.py and represents no real
building or place. The tests show the contract: authenticated, bounded reads; every answer labelled geometric and
"not a statutory/legal determination"; synthetic inputs never better than not_verified; missing inputs answered as
data_blocked / unavailable — never as zero, never with a nominal height. Nothing here is real-data evidence.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from PE.twin.api import urban as U
from PE.twin.urban import contract as C
from PE.twin.urban import geometry as G

from .api_support import Api, keys  # noqa: F401
from .helpers import FIXTURE_LIMITATION, new_ulid, simulated_provenance

ORIGIN = (36.80, -1.30)                 # inside the Nairobi TEST box of tests/helpers.py — not a real building site
FRAME = G.LocalFrame(*ORIGIN)
PATHS = ("/v1/urban/status", "/v1/urban/sun", "/v1/urban/shadow", "/v1/urban/sunlight", "/v1/urban/separation",
         "/v1/urban/setbacks", "/v1/urban/wards", "/v1/urban/privacy")
BBOX = "36.799,-1.301,36.801,-1.299"
AT = "2026-12-16T09:00:00Z"


def err(r) -> tuple:
    return r.status_code, r.json()["error"]["code"]


def _api(db, keys):
    a = Api(SimpleNamespace(db=db, worker=db.worker), keys, review=False)
    a.db = db
    return a


def _ring(x, y, w, h) -> str:
    pts = [FRAME.to_lonlat(x, y), FRAME.to_lonlat(x + w, y), FRAME.to_lonlat(x + w, y + h), FRAME.to_lonlat(x, y + h)]
    pts.append(pts[0])
    return json.dumps({"type": "Polygon", "coordinates": [[list(p) for p in pts]]})


class Scene:
    """Writes TEST-ONLY records with the worker credential."""

    def __init__(self, db, label: str = "m11"):
        self.db, self.eng = db, db.worker()
        self.rng = __import__("random").Random(20261216)
        with self.eng.begin() as c:
            self.prov = simulated_provenance(c, label=label, layer="m11_synthetic_buildings")
            g, r = c.execute(text("SELECT generation_uid::text, run_uid::text FROM provenance WHERE provenance_uid = CAST(:p AS uuid)"),
                             {"p": self.prov}).one()
            # a second synthetic provenance whose quality document states a positional RMSE with a basis
            self.prov_rmse = c.execute(text("""
                INSERT INTO provenance (generation_uid, scope, layer, origin_class, basis_origins, source_id, source_classification,
                    run_uid, run_kind, method, limitations, quality)
                VALUES (CAST(:g AS uuid), 'test:m11', 'm11_synthetic_rmse', 'simulated', '{simulated}', 'insar.simulation.seed_synthetic',
                    'synthetic', CAST(:r AS uuid), 'simulation', 'synthetic test geometry', ARRAY[:lim],
                    CAST(:q AS jsonb)) RETURNING provenance_uid::text"""),
                {"g": g, "r": r, "lim": FIXTURE_LIMITATION,
                 "q": json.dumps({"positional_rmse_m": 0.4, "positional_rmse_basis": "TEST FIXTURE statement"})}).scalar()

    def building(self, x, y, w, h, *, kind="building", rmse=False) -> str:
        wsp = f"wsp:{kind}:{new_ulid(self.rng)}"
        with self.eng.begin() as c:
            uid = c.execute(text("INSERT INTO asset (wsp_id, kind, origin_class) VALUES (:w, :k, 'simulated') RETURNING asset_uid::text"),
                            {"w": wsp, "k": kind}).scalar()
            c.execute(text("""INSERT INTO asset_geometry_version (asset_uid, version, geom, provenance_uid)
                              VALUES (CAST(:u AS uuid), 1, ST_SetSRID(ST_GeomFromGeoJSON(:g), 4326), CAST(:p AS uuid))"""),
                      {"u": uid, "g": _ring(x, y, w, h), "p": self.prov_rmse if rmse else self.prov})
            if kind == "parcel":
                c.execute(text("""INSERT INTO asset_registration (asset_uid, kind, provenance_uid, basis, access_class, idempotency_key,
                                      request_sha256, actor_subject)
                                  VALUES (CAST(:u AS uuid), 'parcel', CAST(:p AS uuid), 'TEST FIXTURE', 'public', :k, repeat('a', 64), 'test')"""),
                          {"u": uid, "p": self.prov, "k": "m11-test-" + wsp[-12:]})
        return wsp

    def assert_(self, wsp: str, attribute: str, value, *, unit="m", state="submitted") -> None:
        with self.eng.begin() as c:
            c.execute(text("""INSERT INTO attribute_assertion (asset_uid, attribute, value, unit, provenance_uid, origin_class, evidence_state)
                              SELECT asset_uid, :a, CAST(:v AS jsonb), :u, CAST(:p AS uuid), 'simulated', :s FROM asset WHERE wsp_id = :w"""),
                      {"a": attribute, "v": json.dumps(value), "u": unit, "p": self.prov, "s": state, "w": wsp})

    def unit(self, code, level, name, parent=None, box=None) -> str:
        w, s, e, n = box
        with self.eng.begin() as c:
            uid = c.execute(text("""INSERT INTO admin_unit (code, level, name, parent_uid)
                                    VALUES (:c, :l, :n, (SELECT admin_unit_uid FROM admin_unit WHERE code = :p)) RETURNING admin_unit_uid::text"""),
                            {"c": code, "l": level, "n": name, "p": parent}).scalar()
            c.execute(text("""INSERT INTO admin_boundary_version (admin_unit_uid, version, geom, provenance_uid, legal_status, valid_from)
                              VALUES (CAST(:u AS uuid), 1, ST_Multi(ST_MakeEnvelope(:w, :s, :e, :n, 4326)), CAST(:p AS uuid),
                                      'test_fixture', '2026-01-01')"""), {"u": uid, "w": w, "s": s, "e": e, "n": n, "p": self.prov})
        return uid

    def close(self):
        self.eng.dispose()


@pytest.fixture
def bare(twin, keys):
    a = _api(twin, keys)
    yield a
    a.close()


@pytest.fixture
def scene(twin, keys):
    s = Scene(twin)
    a = _api(twin, keys)
    yield a, s
    a.close()
    s.close()


def _envelope_ok(body: dict) -> None:
    assert body["measurement_kind"] == "geometric" and body["legal_status"] == "not a statutory/legal determination"
    assert body["quality"] in C.QUALITIES
    if body["quality"] != C.VERIFIED:
        assert body["quality_reasons"], body


# ---- authentication and bounds -------------------------------------------------------------------------------------
def test_every_urban_route_needs_a_session(bare):
    for path in PATHS:
        assert err(bare.client.get(path)) == (401, "unauthenticated"), path


def test_the_openapi_contract_documents_the_urban_paths(bare):
    paths = bare.client.get("/openapi.json").json()["paths"]
    for path in PATHS:
        op = paths[path]["get"]
        assert op["summary"] and op.get("security") and {"401", "413", "422", "503"} <= set(op["responses"]), path


def test_input_validation_and_bounds(bare):
    assert err(bare.get("/v1/urban/shadow", bbox="36.0,-1.5,36.9,-1.0", at=AT)) == (413, "query_too_large")
    assert err(bare.get("/v1/urban/separation", bbox="36.0,-1.5,36.9,-1.0")) == (413, "query_too_large")
    assert err(bare.get("/v1/urban/shadow", bbox="x", at=AT)) == (422, "invalid_input")
    assert err(bare.get("/v1/urban/shadow", bbox=BBOX, at="2026-12-16T09:00:00")) == (422, "invalid_input")   # no offset
    assert err(bare.get("/v1/urban/sun", lon=36.8, lat=-1.3, at="1700-01-01T00:00:00Z")) == (422, "invalid_input")
    assert err(bare.get("/v1/urban/sunlight", lon=36.8, lat=-1.3, date="16/12/2026")) == (422, "invalid_input")
    assert err(bare.get("/v1/urban/sunlight", lon=36.8, lat=-1.3, date="2026-12-16", step_min=1)) == (422, "invalid_input")
    assert err(bare.get("/v1/urban/separation", bbox=BBOX, max_distance_m=500)) == (422, "invalid_input")
    assert err(bare.get("/v1/urban/privacy", wsp_id="building-17")) == (422, "invalid_input")
    assert err(bare.get("/v1/urban/wards", county="KE 30; DROP")) == (422, "invalid_input")


def test_an_analysis_over_too_many_footprints_is_refused_not_truncated(scene, monkeypatch):
    a, s = scene
    for i in range(4):
        s.building(i * 12.0, 0, 8, 8)
    monkeypatch.setattr(U, "M11_MAX_BUILDINGS", 3)
    assert err(a.get("/v1/urban/separation", bbox=BBOX)) == (413, "query_too_large")
    assert err(a.get("/v1/urban/shadow", bbox=BBOX, at=AT)) == (413, "query_too_large")


# ---- an empty twin: honest data_blocked / unavailable ----------------------------------------------------------------
def test_an_empty_twin_answers_data_blocked_and_unavailable_never_zero(bare):
    st = bare.get("/v1/urban/status").json()
    assert st["inputs"]["admitted_real_buildings"] == 0 and st["inputs"]["active_building_assets"] == 0
    assert st["analyses"]["shadow"]["best_possible_quality"] == C.DATA_BLOCKED
    assert st["analyses"]["separation"]["best_possible_quality"] == C.DATA_BLOCKED
    assert st["analyses"]["setbacks"]["best_possible_quality"] == C.DATA_BLOCKED
    assert st["analyses"]["privacy"]["best_possible_quality"] == C.DATA_BLOCKED
    assert st["analyses"]["wards"]["best_possible_quality"] == C.UNAVAILABLE
    assert st["inputs"]["terrain"]["kind"] == C.TERRAIN_DSM_ONLY and "NOT a DTM" in st["inputs"]["terrain"]["note"]
    assert st["legal_status"] == C.LEGAL_STATUS and st["gates"]["height_sigma_max_m"] == 1.5
    for path, params in (("/v1/urban/shadow", {"bbox": BBOX, "at": AT}), ("/v1/urban/separation", {"bbox": BBOX}),
                         ("/v1/urban/setbacks", {"bbox": BBOX}),
                         ("/v1/urban/sunlight", {"lon": 36.8, "lat": -1.3, "date": "2026-12-16"})):
        body = bare.get(path, **params).json()
        _envelope_ok(body)
        assert body["quality"] == C.DATA_BLOCKED and body["value_withheld"], path
    sl = bare.get("/v1/urban/sunlight", lon=36.8, lat=-1.3, date="2026-12-16").json()
    assert sl["direct_sun_hours"] is None and sl["sun_above_horizon_hours"] > 11       # astronomy only; no "full sun" claim
    w = bare.get("/v1/urban/wards").json()
    assert w["quality"] == C.UNAVAILABLE and w["units"] == [] and w["level"] is None
    assert "unavailable is not zero" in w["quality_reasons"][0]


def test_sun_position_needs_no_data_and_is_labelled(bare):
    body = bare.get("/v1/urban/sun", lon=36.8219, lat=-1.2921, at="2026-06-21T09:35:00Z").json()
    _envelope_ok(body)
    assert body["quality"] == C.VERIFIED and body["sun_up"]
    assert body["sun"]["elevation_deg"] == pytest.approx(65.27, abs=0.05) and body["sun"]["declination_deg"] == pytest.approx(23.44, abs=0.01)
    assert "NOAA" in body["method"]["name"]
    polar = bare.get("/v1/urban/sun", lon=0, lat=80, at=AT).json()
    assert polar["quality"] == C.INDICATIVE and "accuracy domain" in polar["quality_reasons"][0]


# ---- synthetic scene: computed, but never better than not_verified -------------------------------------------------
def test_shadow_gates_on_height_and_labels_synthetic_inputs(scene):
    a, s = scene
    tall = s.building(0, 0, 10, 10)
    s.assert_(tall, "height_m", {"value_m": 15.0, "sigma_m": 0.5, "height_kind": "measured", "method": "TEST FIXTURE"})
    loose = s.building(20, 0, 10, 10)
    s.assert_(loose, "height_m", {"value_m": 9.0, "sigma_m": 2.5, "height_kind": "estimated"})
    bare_number = s.building(0, 20, 10, 10)
    s.assert_(bare_number, "height_m", 6.0)
    nominal = s.building(20, 20, 10, 10)
    s.assert_(nominal, "height_m", {"value_m": 3.0, "height_kind": "nominal"})
    unknown = s.building(-20, 0, 8, 8)
    rejected = s.building(-20, 20, 8, 8)
    s.assert_(rejected, "height_m", {"value_m": 30.0, "sigma_m": 0.1}, state="rejected")
    body = a.get("/v1/urban/shadow", bbox=BBOX, at=AT).json()
    _envelope_ok(body)
    by = {f["id"]: f for f in body["features"]}
    assert set(by) == {tall, loose, bare_number, nominal, unknown, rejected}
    for f in by.values():
        _envelope_ok(f)
        assert f["lod"]["lod"].startswith("LoD1") and "no LoD2" in f["lod"]["lod_note"]
    t = by[tall]
    assert t["quality"] == C.NOT_VERIFIED and C.SYNTHETIC_REASON in t["quality_reasons"]
    assert any("NOT a DTM" in r for r in t["quality_reasons"])                      # DSM is not bare earth
    assert t["shadow_length_m"] > 0 and t["shadow_geometry"]["type"] in ("Polygon", "MultiPolygon")
    assert t["inputs"][0]["height_m"] == 15.0 and t["inputs"][0]["height_sigma_m"] == 0.5
    assert t["inputs"][0]["provenance"]["origin_class"] == "simulated"
    assert any("exceeds the σ ≤ 1.5 m" in r for r in by[loose]["quality_reasons"])
    assert any("σ not stated" in r for r in by[bare_number]["quality_reasons"])
    for blocked in (nominal, unknown, rejected):                                     # never a nominal or refused height
        assert by[blocked]["quality"] == C.DATA_BLOCKED and by[blocked]["shadow_geometry"] is None, blocked
    # per building: the three blocked buildings never block the others or the collection (no global data_blocked)
    assert body["quality"] == C.NOT_VERIFIED and body["counts"][C.DATA_BLOCKED] == 3 and not body["value_withheld"]
    assert body["height_quality_counts"][C.DATA_BLOCKED] == 3 and body["input_source"]["source"] == "twin"


def test_sunlight_at_a_point_follows_the_conservative_unknown_height_rule(scene):
    a, s = scene
    b1 = s.building(5, 5, 10, 10)
    s.assert_(b1, "height_m", {"value_m": 12.0, "sigma_m": 0.4})
    lon, lat = FRAME.to_lonlat(0, 0)
    body = a.get("/v1/urban/sunlight", lon=lon, lat=lat, date="2026-12-16").json()
    _envelope_ok(body)
    assert body["quality"] == C.NOT_VERIFIED and body["direct_sun_hours"] is not None
    assert body["direct_sun_hours"] <= body["sun_above_horizon_hours"]
    s.building(-15, 5, 8, 8)               # unknown height, north-west: no December sun ray at 1.3° S crosses it
    nw = a.get("/v1/urban/sunlight", lon=lon, lat=lat, date="2026-12-16").json()
    assert nw["direct_sun_hours"] == body["direct_sun_hours"] and nw["buildings_without_usable_height"] == 1
    assert nw["quality"] == C.NOT_VERIFIED
    s.building(-4, -20, 8, 8)              # unknown height, due south: the noon sun ray crosses it
    sb = a.get("/v1/urban/sunlight", lon=lon, lat=lat, date="2026-12-16").json()
    assert sb["quality"] == C.DATA_BLOCKED and sb["direct_sun_hours"] is None and sb["buildings_without_usable_height"] == 2
    assert sb["direct_sun_hours_bounds"]["max"] == body["direct_sun_hours"] and sb["obstruction_check"]["could_obstruct_count"] == 1


def test_separation_resolution_follows_positional_rmse_and_synthetic_is_not_verified(scene):
    a, s = scene
    p1 = s.building(0, 0, 10, 10, rmse=True)
    p2 = s.building(13.26, 0, 10, 10, rmse=True)
    q1 = s.building(0, 30, 10, 10)
    q2 = s.building(14.4, 30, 10, 10)
    body = a.get("/v1/urban/separation", bbox=BBOX, max_distance_m=10).json()
    _envelope_ok(body)
    pairs = {frozenset((p["a"], p["b"])): p for p in body["pairs"]}
    assert set(pairs) == {frozenset((p1, p2)), frozenset((q1, q2))}
    with_rmse, without = pairs[frozenset((p1, p2))], pairs[frozenset((q1, q2))]
    assert with_rmse["resolution_m"] == 0.1 and with_rmse["distance_m"] == pytest.approx(3.3, abs=0.11)
    assert with_rmse["uncertainty_m"] == pytest.approx(0.57, abs=0.01)
    assert with_rmse["quality"] == C.NOT_VERIFIED and with_rmse["quality_reasons"] == [C.SYNTHETIC_REASON]
    assert without["resolution_m"] == 1.0 and without["distance_m"] == 4.0 and without["uncertainty_m"] is None
    assert any("not assessed" in r for r in without["quality_reasons"])
    assert "complian" not in json.dumps(body, ensure_ascii=False).replace(json.dumps(C.LEGAL_NOTE, ensure_ascii=False)[1:-1], "").lower()


def test_setbacks_are_data_blocked_without_parcels_and_measured_with_a_registered_parcel(scene):
    a, s = scene
    b = s.building(0, 0, 10, 10)
    blocked = a.get("/v1/urban/setbacks", bbox=BBOX).json()
    assert blocked["quality"] == C.DATA_BLOCKED and blocked["parcels"] == 0 and "parcel" in blocked["quality_reasons"][0]
    parcel = s.building(-4, -4, 30, 30, kind="parcel")
    body = a.get("/v1/urban/setbacks", bbox=BBOX).json()
    _envelope_ok(body)
    d = body["distances"][0]
    assert (d["building"], d["parcel"]) == (b, parcel) and d["distance_to_parcel_boundary_m"] == 4.0
    assert d["quality"] == C.NOT_VERIFIED and C.LEGAL_NOTE in d["limitations"]


def test_privacy_is_data_blocked_and_synthetic_evidence_is_never_accepted(scene):
    a, s = scene
    b = s.building(0, 0, 10, 10)
    body = a.get("/v1/urban/privacy", wsp_id=b).json()
    _envelope_ok(body)
    assert body["status"] == "data_blocked" and body["quality"] == C.DATA_BLOCKED and body["overlooking"] is None
    s.assert_(b, "window_openings", {"openings": 4}, unit="1", state="professionally_verified")
    s.assert_(b, "floor_levels", {"levels": 3}, unit="1", state="professionally_verified")
    body = a.get("/v1/urban/privacy", wsp_id=b).json()
    assert body["status"] == "data_blocked" and any("synthetic evidence ignored" in r for r in body["quality_reasons"])
    assert err(a.get("/v1/urban/privacy", wsp_id="wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAV")) == (404, "not_found")


def test_wards_count_level_and_the_difference_between_unknown_and_zero(scene):
    a, s = scene
    s.building(0, 0, 10, 10)
    s.building(20, 0, 10, 10)
    s.unit("KE", "country", "Kenya (TEST unit)", box=(33.9, -4.7, 41.9, 5.0))
    s.unit("KE-30", "county", "Nairobi (TEST unit)", parent="KE", box=(36.66, -1.45, 37.10, -1.16))
    # county only: wards unavailable, county level reported
    body = a.get("/v1/urban/wards").json()
    _envelope_ok(body)
    assert body["level"] == "county" and "wards unavailable" in body["scope_note"]
    county = body["units"][0]
    assert county["code"] == "KE-30" and county["indicators"]["building_assets"] == 2
    assert county["indicators"]["synthetic_buildings"] == 2 and county["indicators"]["admitted_real_buildings"] == 0
    assert county["quality"] == C.NOT_VERIFIED
    # wards exist: one holds the two synthetic buildings, one holds none → UNKNOWN, not zero
    w1 = FRAME.to_lonlat(-50, -50) + FRAME.to_lonlat(100, 100)
    s.unit("KE-30-W1", "ward", "Ward one (TEST unit)", parent="KE-30", box=w1)
    s.unit("KE-30-W2", "ward", "Ward two (TEST unit)", parent="KE-30", box=(36.70, -1.40, 36.72, -1.38))
    body = a.get("/v1/urban/wards", county="KE-30").json()
    assert body["level"] == "ward" and body["scope_note"] is None
    by = {u["code"]: u for u in body["units"]}
    assert by["KE-30-W1"]["indicators"]["building_assets"] == 2 and by["KE-30-W1"]["indicators"]["built_fraction"] > 0
    assert by["KE-30-W2"]["indicators"] is None and by["KE-30-W2"]["zero_status"] == "unknown_not_zero"
    assert by["KE-30-W2"]["quality"] == C.UNAVAILABLE and by["KE-30-W2"]["value_withheld"]
    page = a.get("/v1/urban/wards", county="KE-30", limit=1).json()
    assert [u["code"] for u in page["units"]] == ["KE-30-W1"] and page["next_cursor"] == "KE-30-W1"
    page2 = a.get("/v1/urban/wards", county="KE-30", limit=1, cursor=page["next_cursor"]).json()
    assert [u["code"] for u in page2["units"]] == ["KE-30-W2"] and page2["next_cursor"] is None


def test_the_read_credential_cannot_write_and_nothing_is_written_by_reads(scene):
    a, s = scene
    s.building(0, 0, 10, 10)
    before = s.db.engine().connect()
    try:
        counts = before.execute(text("SELECT (SELECT count(*) FROM asset), (SELECT count(*) FROM attribute_assertion)")).one()
        for path, params in (("/v1/urban/status", {}), ("/v1/urban/shadow", {"bbox": BBOX, "at": AT}),
                             ("/v1/urban/separation", {"bbox": BBOX}), ("/v1/urban/wards", {})):
            assert a.get(path, **params).status_code == 200, path
        assert before.execute(text("SELECT (SELECT count(*) FROM asset), (SELECT count(*) FROM attribute_assertion)")).one() == counts
    finally:
        before.close()
    with a.read_engine.connect() as c:
        with pytest.raises(Exception, match="permission denied"):
            c.exec_driver_sql("INSERT INTO attribute_assertion (asset_uid, attribute, value, unit, provenance_uid, origin_class) "
                              "SELECT asset_uid, 'height_m', '1', 'm', gen_random_uuid(), 'simulated' FROM asset LIMIT 1")


# ---- county boundaries: the ADR-0012 operational baseline, chosen by SOURCE ---------------------------------------
def test_county_indicators_use_the_adr0012_baseline_never_the_ocha_cross_check(twin, keys, m3_bundle):  # noqa: F811
    """The synthetic M3 bundle (conftest m3_bundle) loads, through the real loader ingest_m3, each county with TWO
    boundary versions: the geoBoundaries operational baseline and the OCHA cross-check (the higher version). The county
    answer must name the baseline; a county that holds only the cross-check is unavailable — never measured with it."""
    from .landslide_support import ingest_m3_units
    ingest_m3_units(twin, m3_bundle)
    eng = twin.worker()
    try:
        with eng.begin() as c:
            versions = c.execute(text("""SELECT u.code, v.version, p.source_id FROM admin_boundary_version v
                                           JOIN admin_unit u USING (admin_unit_uid) JOIN provenance p USING (provenance_uid)
                                          WHERE u.level = 'county' ORDER BY 1, 2""")).all()
            by_unit: dict = {}
            for code, ver, src in versions:
                by_unit.setdefault(code, {})[src] = ver
            both = {k: v for k, v in by_unit.items() if set(v) >= {"m3.geoboundaries_ken_adm1", "m3.ocha_codab_ken"}}
            assert both, by_unit                                    # the fixture really holds both sources
            assert all(v["m3.ocha_codab_ken"] > v["m3.geoboundaries_ken_adm1"] for v in both.values())   # OCHA is the highest
            # a county that holds ONLY the cross-check (a TEST-ONLY unit reusing an OCHA boundary of the fixture)
            c.execute(text("""INSERT INTO admin_unit (code, level, name, parent_uid)
                              SELECT 'KE-TEST-OCHA-ONLY', 'county', 'cross-check only (TEST unit)', parent_uid FROM admin_unit
                               WHERE code = :k"""), {"k": next(iter(both))})
            c.execute(text("""INSERT INTO admin_boundary_version (admin_unit_uid, version, geom, provenance_uid, legal_status, valid_from)
                              SELECT (SELECT admin_unit_uid FROM admin_unit WHERE code = 'KE-TEST-OCHA-ONLY'), 1, v.geom, v.provenance_uid,
                                     v.legal_status, v.valid_from
                                FROM admin_boundary_version v JOIN provenance p USING (provenance_uid)
                                JOIN admin_unit u USING (admin_unit_uid)
                               WHERE u.code = :k AND p.source_id = 'm3.ocha_codab_ken'"""), {"k": next(iter(both))})
    finally:
        eng.dispose()
    a = _api(twin, keys)
    try:
        body = a.get("/v1/urban/wards", limit=200).json()
    finally:
        a.close()
    assert body["level"] == "county"
    units = {u["code"]: u for u in body["units"]}
    for code, vers in both.items():
        u = units[code]
        assert u["boundary"]["source_id"] == "m3.geoboundaries_ken_adm1" and u["boundary"]["operational_baseline"] is True
        assert u["boundary"]["version"] == vers["m3.geoboundaries_ken_adm1"] != vers["m3.ocha_codab_ken"]
        assert "m3.ocha_codab_ken" in u["boundary"]["held_sources"]
        assert u["inputs"][0]["role"] == "unit boundary" and u["inputs"][0]["source_id"] == "m3.geoboundaries_ken_adm1"
        assert u["inputs"][0]["provenance_uid"]
    only = units["KE-TEST-OCHA-ONLY"]
    assert only["quality"] == C.UNAVAILABLE and only["indicators"] is None and only["value_withheld"]
    assert only["boundary"]["source_id"] == "m3.ocha_codab_ken" and only["boundary"]["operational_baseline"] is False
    assert "operational baseline" in only["quality_reasons"][0] and "no other source is used" in only["quality_reasons"][0]


# ---- source=m6_candidates: the complete candidate geometry of a configured M6 output ------------------------------
# The M6 output here is built by the REAL builder from the ARTIFICIAL M4 fixture run (test_m11_candidates.py
# build_m6_fixture): every footprint, height, grid and terrain is a TEST-ONLY fixture.
@pytest.fixture(scope="module")
def m6tiles(tmp_path_factory):
    from .test_m11_candidates import build_m6_fixture
    return build_m6_fixture(tmp_path_factory.mktemp("m11-api-m6"))


def _m6_api(db, keys, m6tiles):
    a = Api(SimpleNamespace(db=db, worker=db.worker), keys, review=False,
            env={"TWIN_TILES3D_ROOT": str(m6tiles["tiles"]), "TWIN_TERRAIN_ROOT": str(m6tiles["terrain"])})
    a.db = db
    return a


@pytest.fixture
def m6api(twin, keys, m6tiles):
    a = _m6_api(twin, keys, m6tiles)
    yield a
    a.close()


def _m6_bbox() -> str:
    from . import inventory_fixture as F
    from .test_m11_candidates import Y
    lon0, lat0 = F.ORIGIN["nairobi"]
    return (f"{lon0 - 5 / F.M_PER_DEG_LON},{lat0 + (Y - 5) / F.M_PER_DEG_LAT},"
            f"{lon0 + 45 / F.M_PER_DEG_LON},{lat0 + (Y + 45) / F.M_PER_DEG_LAT}")


def _m6_ids(m6tiles) -> tuple:
    from .test_m11_candidates import _cid
    return _cid(m6tiles["run"], "way/9101"), _cid(m6tiles["run"], "way/9102")


def test_m6_source_shadow_separation_and_sunlight_with_input_provenance(m6api, m6tiles):
    import hashlib
    tall, plain = _m6_ids(m6tiles)
    bbox = _m6_bbox()
    body = m6api.get("/v1/urban/shadow", bbox=bbox, at=AT, source="m6_candidates").json()
    _envelope_ok(body)
    src = body["input_source"]
    manifest = json.loads((m6tiles["tiles"] / "tileset-manifest.json").read_text())
    assert src["source"] == "m6_candidates" and src["evidence_class"] == "artificial_test_fixture"
    assert src["tileset_manifest_sha256"] == hashlib.sha256((m6tiles["tiles"] / "tileset-manifest.json").read_bytes()).hexdigest()
    assert src["build_report"]["matches_manifest"] and src["m4_execution_id"] == manifest["input"]["execution_id"]
    assert "D-4" in src["d4_note"] and src["read"]["leaf_tiles_read"] >= 1 and src["tiles_read"]
    by = {f["id"]: f for f in body["features"]}
    assert not any(i.startswith("wsp:") for i in by) and all(f["id_kind"] == "candidate_id" for f in by.values())
    t = by[tall]
    assert t["quality"] == C.NOT_VERIFIED and t["quality_by_input"]["height"] == C.INDICATIVE
    assert t["shadow_geometry"]["type"] in ("Polygon", "MultiPolygon") and t["inputs"][0]["height_m"] == 20.0
    assert by[plain]["quality"] == C.DATA_BLOCKED and by[plain]["shadow_geometry"] is None
    assert body["quality"] == C.NOT_VERIFIED and not body["value_withheld"]               # never a global block
    sep = m6api.get("/v1/urban/separation", bbox=bbox, max_distance_m=25, source="m6_candidates").json()
    _envelope_ok(sep)
    pair = next(p for p in sep["pairs"] if {p["a"], p["b"]} == {tall, plain})
    assert pair["quality"] == C.NOT_VERIFIED and pair["resolution_m"] == 1.0 and pair["uncertainty_m"] is None
    from . import inventory_fixture as F
    from .test_m11_candidates import Y
    lon, lat = G.LocalFrame(*F.ORIGIN["nairobi"]).to_lonlat(5, Y - 3)                     # 3 m south of `tall`
    sl = m6api.get("/v1/urban/sunlight", lon=lon, lat=lat, date="2026-12-16", source="m6_candidates").json()
    _envelope_ok(sl)
    assert sl["input_source"]["source"] == "m6_candidates" and sl["buildings_considered"] >= 1
    assert sl["surface"]["surface_kind"] == "dsm_not_dtm" and sl["surface"]["quality"] == C.INDICATIVE
    assert sl["surface"]["dsm_elevation_m"] is not None and sl["surface"]["used_as_ground"] is False
    sun = m6api.get("/v1/urban/sun", lon=lon, lat=lat, at=AT, surface="true").json()
    assert sun["quality"] == C.VERIFIED and sun["surface"]["quality"] == C.INDICATIVE         # separate envelopes
    # the default source is unchanged: this (empty) twin database holds no building there
    twin = m6api.get("/v1/urban/shadow", bbox=bbox, at=AT).json()
    assert twin["input_source"]["source"] == "twin" and twin["quality"] == C.DATA_BLOCKED and twin["features"] == []


def test_m6_source_setbacks_privacy_status_bounds_and_validation(m6api, m6tiles, monkeypatch):
    bbox = _m6_bbox()
    sb = m6api.get("/v1/urban/setbacks", bbox=bbox, source="m6_candidates").json()
    assert sb["quality"] == C.DATA_BLOCKED and sb["parcels"] == 0 and sb["input_source"]["source"] == "m6_candidates"
    tall, _plain = _m6_ids(m6tiles)
    pv = m6api.get("/v1/urban/privacy", candidate_id=tall, source="m6_candidates").json()
    _envelope_ok(pv)
    assert pv["status"] == "data_blocked" and pv["candidate_id"] == tall and pv["wsp_id"] is None
    assert err(m6api.get("/v1/urban/privacy", wsp_id="wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAV",
                         source="m6_candidates")) == (422, "invalid_input")
    assert err(m6api.get("/v1/urban/privacy")) == (422, "invalid_input")
    st = m6api.get("/v1/urban/status", source="m6_candidates").json()
    manifest = json.loads((m6tiles["tiles"] / "tileset-manifest.json").read_text())
    assert st["inputs"]["m6_candidates"] == manifest["totals"]["buildings"] and st["inputs"]["admitted_real_buildings"] == 0
    assert st["analyses"]["shadow"]["best_possible_quality"] == C.NOT_VERIFIED
    assert st["analyses"]["separation"]["best_possible_quality"] == C.NOT_VERIFIED
    assert st["analyses"]["privacy"]["best_possible_quality"] == C.DATA_BLOCKED
    assert st["analyses"]["surface"]["best_possible_quality"] == C.INDICATIVE
    assert st["analyses"]["sun"]["best_possible_quality"] == C.VERIFIED
    assert err(m6api.get("/v1/urban/shadow", bbox=bbox, at=AT, source="elsewhere")) == (422, "invalid_input")
    monkeypatch.setattr(U, "M11_MAX_BUILDINGS", 1)
    assert err(m6api.get("/v1/urban/shadow", bbox=bbox, at=AT, source="m6_candidates")) == (413, "query_too_large")
    assert err(m6api.get("/v1/urban/separation", bbox=bbox, source="m6_candidates")) == (413, "query_too_large")


def test_m6_source_without_a_configured_output_is_503(bare):
    r = bare.get("/v1/urban/shadow", bbox=BBOX, at=AT, source="m6_candidates")
    assert err(r) == (503, "content_unavailable")
    s = bare.get("/v1/urban/sunlight", lon=36.8, lat=-1.3, date="2026-12-16").json()
    assert s["surface"]["quality"] == C.UNAVAILABLE and s["surface"]["dsm_elevation_m"] is None   # never 0 m


def test_county_and_ward_boundaries_change_only_the_ward_answer(twin, keys, m3_bundle, m6tiles):  # noqa: F811
    """The county boundary input (ADM1 baseline via ingest_m3 — SYNTHETIC bundle) and a ward boundary (TEST unit)
    change /v1/urban/wards only: the M6 shadow and separation answers are identical before and after."""
    from .landslide_support import ingest_m3_units
    bbox = _m6_bbox()

    def products(a):
        sh = a.get("/v1/urban/shadow", bbox=bbox, at=AT, source="m6_candidates").json()
        sp = a.get("/v1/urban/separation", bbox=bbox, source="m6_candidates").json()
        return ([(f["id"], f["quality"], f["shadow_length_m"]) for f in sh["features"]],
                [(p["a"], p["b"], p["quality"], p["distance_m"]) for p in sp["pairs"]])

    a = _m6_api(twin, keys, m6tiles)
    try:
        before = products(a)
        w0 = a.get("/v1/urban/wards", source="m6_candidates").json()
        assert w0["quality"] == C.UNAVAILABLE and w0["units"] == []                       # no boundary: unavailable
        ingest_m3_units(twin, m3_bundle)
        w1 = a.get("/v1/urban/wards", source="m6_candidates", limit=200).json()
        assert w1["level"] == "county" and "wards unavailable" in w1["scope_note"]
        units = {u["code"]: u for u in w1["units"]}
        manifest = json.loads((m6tiles["tiles"] / "tileset-manifest.json").read_text())
        cov = units["KE-30"]["candidate_inventory_coverage"]
        assert units["KE-30"]["boundary"]["source_id"] == "m3.geoboundaries_ken_adm1"
        assert cov["m4_candidates"] == manifest["counties"]["nairobi"]["buildings"] and cov["quality"] == C.NOT_VERIFIED
        assert "candidate inventory" in json.dumps(cov) and units["KE-30"]["zero_status"] == "unknown_not_zero"
        other = next(u for c, u in units.items() if c not in ("KE-28", "KE-30", "KE-31"))
        assert other["candidate_inventory_coverage"]["m4_candidates"] is None
        assert other["candidate_inventory_coverage"]["quality"] == C.UNAVAILABLE
        assert w1["m6_candidate_inventory"]["by_county"]["nairobi"]["county_code"] == "KE-30"
        assert products(a) == before
        s = Scene(twin, label="m11-ward")
        try:
            s.unit("KE-30-W1", "ward", "Ward one (TEST unit)", parent="KE-30", box=(36.80, -1.30, 36.82, -1.28))
        finally:
            s.close()
        w2 = a.get("/v1/urban/wards", source="m6_candidates", county="KE-30").json()
        assert w2["level"] == "ward" and [u["code"] for u in w2["units"]] == ["KE-30-W1"]
        assert products(a) == before
    finally:
        a.close()
