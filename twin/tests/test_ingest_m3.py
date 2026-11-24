"""M3 integration into the twin database (twin/ingest_m3.py, migration 0003), on throwaway clusters with
a SYNTHETIC validator bundle (dev/m3qa/tests/fixtures.py). Synthetic results are not real-data evidence;
the real bundle is ingested separately (docs/insar-city-digital-twin/09-m3-environmental-acceptance.md)."""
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


def _q(db, sql, **kw):
    with db.superuser().connect() as c:
        return c.execute(text(sql), kw).all()


def _ingest(db, doc, **kw):
    eng = db.worker()
    try:
        return I.ingest(eng, doc, **kw)
    finally:
        eng.dispose()


def _resign(doc):
    body = {k: v for k, v in doc.items() if k not in ("bundle_sha256", "acceptance")}
    doc["bundle_sha256"] = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return doc


def test_migration_0003_is_ready_and_audited(twin):
    with twin.superuser().connect() as c:
        assert schema_check.findings(c, twin.model) == []
        assert P.audit(c, twin.model) == []
        n = c.execute(text("SELECT count(*) FROM data_source WHERE source_id LIKE 'm3.%'")).scalar()
    assert n == 9


def test_ingest_records_boundaries_catchments_extents_coverage_and_lineage(twin, m3_bundle):
    out = _ingest(twin, m3_bundle)
    assert out["registered"]
    assert _q(twin, "SELECT count(*) FROM admin_unit WHERE level = 'county'")[0][0] == 47
    assert _q(twin, "SELECT count(*) FROM admin_unit WHERE level = 'country'")[0][0] == 1
    by_src = dict(_q(twin, "SELECT source_id, count(*) FROM v_admin_boundary_by_source GROUP BY 1"))
    # as in the real inventory, the OCHA archive has no manifest record: its gate FAILS, so its geometries are
    # withheld — but its codes are kept in the crosswalk (both sources' identifiers preserved)
    assert m3_bundle["layers"]["boundaries_ocha"]["gate"] == "FAIL"
    assert by_src == {"m3.geoboundaries_ken_adm1": 47}
    codes = dict(_q(twin, """SELECT s.source_code, u.code FROM admin_unit_source_code s JOIN admin_unit u USING (admin_unit_uid)
                              WHERE s.source_id = 'm3.ocha_codab_ken'"""))
    assert codes["KE047"] == "KE-30" and codes["KE001"] == "KE-28" and codes["KE032"] == "KE-31"   # crosswalk, not code equality
    assert out["catchments"] == len(m3_bundle["catchments"]) > 0
    assert out["extents"] == 3
    assert _q(twin, "SELECT count(*) FROM processing_extent WHERE qa_gate IN ('PASS','PASS_WITH_LIMITATIONS')")[0][0] == 3
    assert out["input_files"] == sum(len(v["inputs"]) for v in m3_bundle["layers"].values())
    assert I.verify(twin.api()) == {k: 0 for k in I.VERIFY}                    # 05 §6.4 traceability 100 %, lineage whole
    states = dict(_q(twin, "SELECT split_part(layer, ':', 1), min(state::text) FROM coverage_record GROUP BY 1"))
    assert set(states) == {"dem_glo30", "worldcover_2021", "soilgrids_2", "chirps_v3_monthly"}


def test_both_boundary_sources_are_versioned_side_by_side_when_accepted(twin, m3_bundle):
    doc = copy.deepcopy(m3_bundle)
    doc["layers"]["boundaries_ocha"]["gate"] = "PASS_WITH_LIMITATIONS"      # the outcome once OCHA is registered
    _ingest(twin, _resign(doc))
    by_src = dict(_q(twin, "SELECT source_id, count(*) FROM v_admin_boundary_by_source GROUP BY 1"))
    assert by_src == {"m3.geoboundaries_ken_adm1": 47, "m3.ocha_codab_ken": 47}
    v = _q(twin, """SELECT source_id, version FROM v_admin_boundary_by_source WHERE code = 'KE-30' ORDER BY version""")
    assert v == [("m3.geoboundaries_ken_adm1", 1), ("m3.ocha_codab_ken", 2)]
    assert I.verify(twin.api()) == {k: 0 for k in I.VERIFY}


def test_reingest_is_a_no_op_and_a_new_bundle_keeps_history(twin, m3_bundle):
    _ingest(twin, m3_bundle)
    counts = _q(twin, "SELECT (SELECT count(*) FROM admin_boundary_version), (SELECT count(*) FROM coverage_record), "
                      "(SELECT count(*) FROM provenance)")[0]
    again = _ingest(twin, m3_bundle)
    assert again["registered"] is False
    assert _q(twin, "SELECT (SELECT count(*) FROM admin_boundary_version), (SELECT count(*) FROM coverage_record), "
                    "(SELECT count(*) FROM provenance)")[0] == counts
    nxt = copy.deepcopy(m3_bundle)
    g = nxt["boundaries"][0]["geometry"]
    g["coordinates"][0][0][0] = g["coordinates"][0][0][0] - 0.0001           # one county redrawn
    g["coordinates"][0][-1][0] = g["coordinates"][0][0][0]
    _ingest(twin, _resign(nxt))
    assert _q(twin, "SELECT count(*) FROM dataset_generation WHERE source_system = 'm3_environmental'")[0][0] == 2
    assert _q(twin, "SELECT count(*) FROM admin_boundary_version")[0][0] == counts[0] + 1      # only the changed one
    assert _q(twin, "SELECT max(version) FROM admin_boundary_version")[0][0] == 2            # v1 kept, v2 added


def test_failed_gates_are_registered_but_not_ingested(twin, m3_bundle_failing_extents):
    doc = m3_bundle_failing_extents
    assert doc["layers"]["processing_extents"]["gate"] == "FAIL"
    out = _ingest(twin, doc)
    assert out["extents"] == 0
    assert _q(twin, "SELECT count(*) FROM processing_extent")[0][0] == 0
    rs = _q(twin, "SELECT review_state, source_classification FROM provenance WHERE layer = 'processing_extents'")[0]
    assert rs == ("unreviewed", "m3_gate:FAIL")
    lim = _q(twin, "SELECT limitations FROM provenance WHERE layer = 'processing_extents'")[0][0]
    assert any("not accepted for use" in x for x in lim)


def test_ingestion_is_atomic(twin, m3_bundle):
    bad = copy.deepcopy(m3_bundle)
    bad["catchments"][-1]["geometry"] = {"type": "Polygon", "coordinates": [[[36, -1], [36.1, -0.9], [36.1, -1], [36, -0.9], [36, -1]]]}
    with pytest.raises(DBAPIError, match="check constraint|hydro_catchment"):
        _ingest(twin, _resign(bad))
    for t in ("dataset_generation", "provenance", "admin_unit", "admin_boundary_version", "hydro_catchment", "coverage_record"):
        assert _q(twin, f"SELECT count(*) FROM {t}")[0][0] == 0, t                # rolled back completely


def test_tampered_or_foreign_bundles_are_refused(tmp_path, m3_bundle):
    t = copy.deepcopy(m3_bundle)
    assert t["layers"]["dem_glo30"]["gate"] != "PASS"
    t["layers"]["dem_glo30"]["gate"] = "PASS"                                       # promote a gate after validation
    p = tmp_path / "b.json"
    p.write_text(json.dumps(t))
    with pytest.raises(I.Refused, match="does not match its declared SHA-256"):
        I.load_bundle(p)
    p.write_text(json.dumps({**m3_bundle, "format": "other/1"}))
    with pytest.raises(I.Refused, match="format"):
        I.load_bundle(p)
    p.write_text(json.dumps(m3_bundle))
    assert I.load_bundle(p)["bundle_sha256"] == m3_bundle["bundle_sha256"]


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
    db = new_twin(target=2)                                                        # migration 0003 missing
    with pytest.raises(I.Refused, match="not ready"):
        _ingest(db, m3_bundle)
