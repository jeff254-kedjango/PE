"""M3 integration into the twin database (twin/ingest_m3.py, migrations 0003 + 0004), on throwaway clusters with
SYNTHETIC validator bundles (dev/m3qa/tests/make_bundle.py) — after the M3 remediation path, with SYNTHETIC owner
approvals where a test needs them. Synthetic results are not real-data evidence; the real bundle is ingested
separately (docs/insar-city-digital-twin/09-m3-environmental-acceptance.md)."""
from __future__ import annotations

import copy
import hashlib
import json

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import privileges as P
from PE.twin import ingest_m3 as I
from PE.twin import schema_check

ZERO = {k: 0 for k in I.VERIFY}


def _q(db, sql, **kw):
    with db.superuser().connect() as c:
        return c.execute(text(sql), kw).all()


def _ingest(db, doc, **kw):
    eng = db.worker()
    try:
        return I.ingest(eng, doc, **kw)
    finally:
        eng.dispose()


def _verify(db):
    eng = db.api()
    try:
        return I.verify(eng)
    finally:
        eng.dispose()


def _resign(doc):
    body = {k: v for k, v in doc.items() if k not in ("bundle_sha256", "acceptance")}
    doc["bundle_sha256"] = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return doc


def _counts(db):
    return dict(zip(("admin_units", "boundary_versions", "source_codes", "catchments", "extents", "coverage", "provenance", "inputs"),
                    _q(db, """SELECT (SELECT count(*) FROM admin_unit), (SELECT count(*) FROM admin_boundary_version),
                                     (SELECT count(*) FROM admin_unit_source_code), (SELECT count(*) FROM hydro_catchment),
                                     (SELECT count(*) FROM processing_extent), (SELECT count(*) FROM coverage_record),
                                     (SELECT count(*) FROM provenance), (SELECT count(*) FROM processing_input)""")[0]))


def _expected_coverage(doc):
    acc_units = {c["county"] for c in doc["coverage"]}
    return sum(1 + (c.get("nodata_pct") is not None) for c in doc["coverage"]
               if c["layer"] in I.COVERAGE_LAYERS and c["county"] in acc_units)


# ---- schema ----------------------------------------------------------------------------------------------

def test_migrations_0003_0004_are_ready_audited_and_register_the_m3_sources(twin):
    with twin.superuser().connect() as c:
        assert schema_check.findings(c, twin.model) == []
        assert P.audit(c, twin.model) == []
        rows = dict(c.execute(text("SELECT source_id, licence_verified FROM data_source WHERE source_id LIKE 'm3.%'")).all())
    assert len(rows) == 11 and {"m3.soilgrids_2_native", "m3.slope_dsm_glo30"} <= set(rows)
    assert not any(rows.values())                     # ADR-0008 legal review pending: nothing is marked verified


# ---- acceptance gates ------------------------------------------------------------------------------------

def test_accepted_bundle_ingests_the_records_its_gates_allow(twin, m3_bundle):
    doc = m3_bundle
    assert doc["acceptance"]["decision"] == "ACCEPTED"                 # synthetic approvals only
    acc = {k for k in doc["layers"] if I.accepted(doc["layers"], k)}
    assert acc == set(doc["layers"])
    out = _ingest(twin, doc)
    assert out["registered"] and set(out["accepted_layers"]) == acc
    n = _counts(twin)
    gb = sum(1 for b in doc["boundaries"] if b["source"] == "geoboundaries")
    oc = sum(1 for b in doc["boundaries"] if b["source"] == "ocha" and any(c["ocha_pcode"] == b["code"] for c in doc["crosswalk"]))
    assert n["admin_units"] == gb + 1
    assert n["boundary_versions"] == gb + oc and n["source_codes"] == gb + oc
    assert n["catchments"] == len(doc["catchments"]) and n["extents"] == len(doc["extents"]) == 3
    assert n["coverage"] == _expected_coverage(doc)
    assert n["provenance"] == len(doc["layers"]) and n["inputs"] == sum(len(v["inputs"]) for v in doc["layers"].values())
    states = dict(_q(twin, "SELECT layer, review_state FROM provenance"))
    for k, lay in doc["layers"].items():
        assert states[k] == ("auto_checked" if lay["gate"] == "PASS" else "reviewed"), k
    # approved limitations are recorded with their approval reference
    q = dict(_q(twin, "SELECT layer, quality -> 'approvals' FROM provenance WHERE review_state = 'reviewed'"))
    assert q and all(len(v) >= 1 for v in q.values())
    lims = _q(twin, "SELECT limitations FROM provenance WHERE layer = 'processing_extents'")[0][0]
    assert any(x.startswith("approved limitation:") for x in lims)
    e = _q(twin, "SELECT buffer_method, buffer_ground_min_m, buffer_ground_max_m, qa_gate FROM processing_extent")
    assert all(r[0].startswith("geodesic") and 1999 < r[1] <= r[2] < 2001 and r[3] == "PASS_WITH_LIMITATIONS" for r in e)
    assert _verify(twin) == ZERO
    assert set(dict(_q(twin, "SELECT DISTINCT state::text, 1 FROM coverage_record"))) <= {"validated", "validated_with_limitations"}


def test_unapproved_limitations_are_never_accepted(twin, m3_bundle_unapproved):
    doc = m3_bundle_unapproved
    assert doc["acceptance"]["decision"] == "INCOMPLETE"
    assert doc["layers"]["boundaries_geoboundaries"]["gate"] == "NOT_VERIFIED"
    out = _ingest(twin, doc)
    n = _counts(twin)
    # the operational boundary is not accepted → nothing geographic, no coverage, no crosswalk
    assert {k: n[k] for k in ("admin_units", "boundary_versions", "source_codes", "catchments", "extents", "coverage")} == dict.fromkeys(
        ("admin_units", "boundary_versions", "source_codes", "catchments", "extents", "coverage"), 0)
    assert n["provenance"] == len(doc["layers"])                            # failed sources stay traceable
    states = dict(_q(twin, "SELECT layer, review_state FROM provenance"))
    for k, lay in doc["layers"].items():
        assert states[k] == ("auto_checked" if I.accepted(doc["layers"], k) else "unreviewed"), k
        if lay["gate"] != "PASS":
            assert states[k] == "unreviewed"
    assert set(out["accepted_layers"]) == {k for k, v in doc["layers"].items() if v["gate"] == "PASS"}
    assert _verify(twin) == ZERO


def test_failed_gate_blocks_the_layer_and_everything_that_depends_on_it(twin, m3_bundle_failing_extents):
    doc = m3_bundle_failing_extents
    assert doc["layers"]["processing_extents"]["gate"] == "FAIL" and doc["layers"]["slope_dsm_glo30"]["gate"] == "FAIL"
    out = _ingest(twin, doc)
    assert out["extents"] == 0 and _q(twin, "SELECT count(*) FROM processing_extent")[0][0] == 0
    assert out["catchments"] == len(doc["catchments"])                     # hydrobasins itself is accepted
    rs = dict((r[0], r[1:]) for r in _q(twin, "SELECT layer, review_state, source_classification FROM provenance"))
    assert rs["processing_extents"] == ("unreviewed", "m3_gate:FAIL")
    assert rs["slope_dsm_glo30"][0] == "unreviewed"
    lim = _q(twin, "SELECT limitations FROM provenance WHERE layer = 'processing_extents'")[0][0]
    assert any("not accepted for use" in x and "extents.buffer" in x for x in lim)
    st = {r[0] for r in _q(twin, "SELECT DISTINCT state::text FROM coverage_record WHERE layer LIKE 'slope_dsm_glo30:%'")}
    assert st == {"processed_awaiting_qc"}                                  # coverage never 'validated' without its gate
    assert _verify(twin) == ZERO


def test_unregistered_ocha_cannot_enter_as_accepted_boundary_data(twin, m3_bundle):
    doc = copy.deepcopy(m3_bundle)
    doc["layers"]["boundaries_ocha"].update(gate="FAIL", failing_checks=["inventory.ocha_codab_ken.count"])   # as before registration
    _ingest(twin, _resign(doc))
    by_src = dict(_q(twin, "SELECT source_id, count(*) FROM v_admin_boundary_by_source GROUP BY 1"))
    assert by_src == {"m3.geoboundaries_ken_adm1": 47}
    assert _q(twin, "SELECT count(*) FROM admin_unit_source_code WHERE source_id = 'm3.ocha_codab_ken'")[0][0] == 0
    # the extent rests on the union of both boundary sources (ADR-0012): it is withheld too
    assert _q(twin, "SELECT count(*) FROM processing_extent")[0][0] == 0
    assert _q(twin, "SELECT review_state FROM provenance WHERE layer = 'boundaries_ocha'")[0][0] == "unreviewed"
    assert _verify(twin) == ZERO


def test_a_limitation_without_an_approval_reference_is_not_accepted(twin, m3_bundle):
    doc = copy.deepcopy(m3_bundle)
    assert doc["layers"]["dem_glo30"]["gate"] == "PASS_WITH_LIMITATIONS"
    doc["layers"]["dem_glo30"]["approvals"] = []                           # a PWL gate that lost its approval
    assert not I.accepted(doc["layers"], "dem_glo30") and not I.accepted(doc["layers"], "slope_dsm_glo30")
    _ingest(twin, _resign(doc))
    assert dict(_q(twin, "SELECT layer, review_state FROM provenance WHERE layer IN ('dem_glo30', 'slope_dsm_glo30')")) == \
        {"dem_glo30": "unreviewed", "slope_dsm_glo30": "unreviewed"}
    assert {r[0] for r in _q(twin, "SELECT DISTINCT state::text FROM coverage_record WHERE layer LIKE 'dem_glo30:%'")} == {"processed_awaiting_qc"}
    assert _verify(twin) == ZERO


def test_dependencies_are_re_derived_from_the_bundle_not_trusted(twin, m3_bundle):
    doc = copy.deepcopy(m3_bundle)
    doc["layers"]["hydrobasins_l12"]["gate"] = "NOT_VERIFIED"               # the extent's own record still says 'accepted' deps
    assert doc["layers"]["processing_extents"]["dependencies"]["hydrobasins_l12"] != "NOT_VERIFIED"
    out = _ingest(twin, _resign(doc))
    assert out["catchments"] == 0 and out["extents"] == 0
    assert _verify(twin) == ZERO


def test_missing_fields_never_mean_acceptance():
    assert not I.accepted({}, "dem_glo30")
    assert not I.accepted({"x": {}}, "x")
    assert not I.accepted({"x": {"gate": "PASS_WITH_LIMITATIONS"}}, "x")
    assert I.accepted({"x": {"gate": "PASS"}}, "x")
    assert not I.accepted({"x": {"gate": "PASS", "dependencies": {"y": "PASS"}}}, "x")          # unknown dependency
    assert not I.accepted({"x": {"gate": "PASS", "dependencies": {"x": "PASS"}}}, "x")          # cycle


def test_verifier_detects_an_accepted_record_without_an_accepted_gate(twin, m3_bundle_failing_extents):
    _ingest(twin, m3_bundle_failing_extents)
    assert _verify(twin) == ZERO
    g = m3_bundle_failing_extents["extents"][0]
    with twin.superuser().begin() as c:                                    # what a faulty ingester could have written
        c.execute(text("""INSERT INTO processing_extent (generation_uid, admin_unit_uid, geom, boundary_source_id, hydrobasins_level,
                              basin_ids, buffer_m, buffer_method, status, qa_gate, acceptance, provenance_uid)
                          SELECT p.generation_uid, (SELECT admin_unit_uid FROM admin_unit WHERE code = :iso),
                                 ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(:g), 4326)), 'm3.geoboundaries_ken_adm1', 12, '{1}', 2000,
                                 'x', 'PROVISIONAL', 'PASS', CAST(:a AS jsonb), p.provenance_uid
                            FROM provenance p WHERE p.layer = 'processing_extents'"""),
                  {"iso": g["iso"], "g": json.dumps(g["geometry"]), "a": json.dumps({"dependencies": {"hydrobasins_l12": "PASS"}})})
    v = _verify(twin)
    assert v["accepted_records_from_unaccepted_layers"] == 1


# ---- repeatability -------------------------------------------------------------------------------------------

def test_reingest_is_a_no_op_and_a_new_bundle_keeps_history(twin, m3_bundle):
    _ingest(twin, m3_bundle)
    counts, v1 = _counts(twin), _verify(twin)
    again = _ingest(twin, m3_bundle)
    assert again["registered"] is False
    assert _counts(twin) == counts and _verify(twin) == v1 == ZERO
    nxt = copy.deepcopy(m3_bundle)
    g = next(b for b in nxt["boundaries"] if b["source"] == "geoboundaries")["geometry"]
    g["coordinates"][0][0][0] = g["coordinates"][0][0][0] - 0.0001           # one county redrawn
    g["coordinates"][0][-1][0] = g["coordinates"][0][0][0]
    _ingest(twin, _resign(nxt))
    assert _q(twin, "SELECT count(*) FROM dataset_generation WHERE source_system = 'm3_environmental'")[0][0] == 2
    assert _q(twin, "SELECT count(*) FROM admin_boundary_version")[0][0] == counts["boundary_versions"] + 1   # only the changed one
    assert _verify(twin) == ZERO


def test_ingestion_is_atomic(twin, m3_bundle):
    bad = copy.deepcopy(m3_bundle)
    bad["catchments"][-1]["geometry"] = {"type": "Polygon", "coordinates": [[[36, -1], [36.1, -0.9], [36.1, -1], [36, -0.9], [36, -1]]]}
    with pytest.raises(DBAPIError, match="check constraint|hydro_catchment"):
        _ingest(twin, _resign(bad))
    for t in ("dataset_generation", "provenance", "admin_unit", "admin_boundary_version", "hydro_catchment", "coverage_record"):
        assert _q(twin, f"SELECT count(*) FROM {t}")[0][0] == 0, t                # rolled back completely


def test_tampered_or_foreign_bundles_are_refused(tmp_path, m3_bundle_unapproved):
    t = copy.deepcopy(m3_bundle_unapproved)
    assert t["layers"]["dem_glo30"]["gate"] != "PASS"
    t["layers"]["dem_glo30"]["gate"] = "PASS"                                       # promote a gate after validation
    p = tmp_path / "b.json"
    p.write_text(json.dumps(t))
    with pytest.raises(I.Refused, match="does not match its declared SHA-256"):
        I.load_bundle(p)
    for fmt in ("other/1", "pe-m3-ingest-bundle/1"):                               # v1 bundles predate the remediation gates
        p.write_text(json.dumps({**m3_bundle_unapproved, "format": fmt}))
        with pytest.raises(I.Refused, match="format"):
            I.load_bundle(p)
    p.write_text(json.dumps(m3_bundle_unapproved))
    assert I.load_bundle(p)["bundle_sha256"] == m3_bundle_unapproved["bundle_sha256"]


def test_records_are_append_only_and_the_api_role_cannot_ingest(twin, m3_bundle):
    _ingest(twin, m3_bundle)
    for sql in ("UPDATE hydro_catchment SET up_area_km2 = 0", "DELETE FROM processing_extent",
                "UPDATE admin_unit_source_code SET source_code = 'x'"):
        with twin.worker().connect() as c, pytest.raises(DBAPIError, match="permission denied"):
            c.execute(text(sql))
    eng = twin.api()
    nxt = _resign({**copy.deepcopy(m3_bundle), "crosswalk": m3_bundle["crosswalk"][:-1]})
    with pytest.raises(DBAPIError, match="permission denied"):
        I.ingest(eng, nxt)
    eng.dispose()


def test_spatial_relationships_use_gist(twin, m3_bundle):
    _ingest(twin, m3_bundle)
    with twin.api().connect() as c:
        rows = c.execute(text("""SELECT u.code, count(h.*) FROM processing_extent e JOIN admin_unit u USING (admin_unit_uid)
                                   JOIN hydro_catchment h ON ST_Intersects(h.geom, e.geom) GROUP BY 1 ORDER BY 1""")).all()
        assert [r[0] for r in rows] == ["KE-28", "KE-30", "KE-31"] and all(r[1] > 0 for r in rows)
        c.execute(text("SET enable_seqscan = off"))
        plan = json.dumps(c.execute(text("""EXPLAIN (FORMAT JSON) SELECT count(*) FROM hydro_catchment h, admin_boundary_version b
                                             WHERE ST_Intersects(h.geom, b.geom) AND b.version = 1""")).scalar())
    assert "ix_hydro_catchment_geom" in plan or "ix_admin_boundary_geom" in plan


def test_unready_database_is_refused(new_twin, m3_bundle):
    db = new_twin(target=3)                                                        # migration 0004 missing
    with pytest.raises(I.Refused, match="not ready"):
        _ingest(db, m3_bundle)
