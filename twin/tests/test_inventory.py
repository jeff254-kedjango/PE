"""M4 county-wide building inventory (twin/inventory) — pipeline, provenance, matching, quality.

Everything here runs on ARTIFICIAL fixtures (tests/inventory_fixture.py): geometry invented to give
known outcomes. No test result is evidence about a real building.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import random
import shutil
import time
from pathlib import Path

import duckdb
import pytest

from PE.twin.inventory import assignment, ingest, matching, pipeline, quality, raw
from PE.twin.inventory.__main__ import main
from PE.twin.inventory.config import Params, RunConfig
from PE.twin.inventory.engine import InventoryError, connect, sql_str

from . import inventory_fixture as F


def _cfg(raw_root, out_root, info, **kw):
    return RunConfig(raw_root=raw_root, out_root=out_root, crosscheck_boundary=info["crosscheck"],
                     memory_limit="1GB", threads=2, **kw)


@pytest.fixture(scope="module")
def fx(tmp_path_factory):
    base = tmp_path_factory.mktemp("m4")
    info = F.build_raw(base / "raw")
    run_dir = pipeline.Run(_cfg(base / "raw", base / "out", info)).execute()
    return {"base": base, "raw": base / "raw", "info": info, "run": run_dir,
            "manifest": json.loads((run_dir / "run-manifest.json").read_text())}


@pytest.fixture()
def q(fx):
    con = duckdb.connect()
    con.execute("LOAD spatial")
    con.execute("LOAD h3")
    r = fx["run"]
    con.execute(f"CREATE VIEW fp AS SELECT * FROM read_parquet('{r}/inventory/source_footprints/*/*.parquet')")
    con.execute(f"CREATE VIEW cand AS SELECT * FROM read_parquet('{r}/inventory/building_candidates/*.parquet')")
    con.execute(f"CREATE VIEW mem AS SELECT * FROM read_parquet('{r}/inventory/candidate_members/*.parquet')")
    con.execute(f"CREATE VIEW pair AS SELECT * FROM read_parquet('{r}/diagnostics/match_pairs/*.parquet')")
    con.execute(f"CREATE VIEW rej AS SELECT * FROM read_parquet('{r}/diagnostics/rejected_records.parquet')")
    con.execute(f"CREATE VIEW cov AS SELECT * FROM read_parquet('{r}/diagnostics/coverage_flags.parquet')")
    yield con
    con.close()


def _report(fx, name):
    return json.loads((fx["run"] / "reports" / f"{name}.json").read_text())


def _fid(q, source, where):
    return q.execute(f"SELECT footprint_id FROM fp WHERE source_key = '{source}' AND {where}").fetchall()


def _near(source, x_m, county="nairobi"):
    """SQL predicate: the footprint of `source` whose lower-left corner is x_m metres east of the county origin."""
    lon = F.ORIGIN[county][0] + (x_m + 5) / F.M_PER_DEG_LON
    return f"source_key = '{source}' AND county_key = '{county}' AND abs(centroid_lon - {lon}) < 0.00004"


# ---- AC1: accounting, coverage, geometry -------------------------------------------------------
def test_every_input_record_is_accounted_for(fx):
    acc = _report(fx, "source-accounting")
    by = {r["source_key"]: r for r in acc["by_source"]}
    assert {k: (r["rows_read"], r["outside_processing_extent"], r["exact_duplicate_in_source"], r["excluded_with_reason"],
                r["included"], r["unaccounted"]) for k, r in by.items()} == {
        "google": (15, 2, 1, 3, 9, 0), "microsoft": (12, 1, 0, 2, 9, 0), "osm": (10, 1, 0, 3, 6, 0)}
    assert all(r["unaccounted"] == 0 for r in acc["by_file"])
    assert {(r["source_key"], r["reason"]): r["n"] for r in acc["exclusion_reasons"]} == {
        ("google", "below_min_area"): 1, ("google", "geometry_parse_error"): 1, ("google", "unsupported_geometry_type"): 1,
        ("microsoft", "geometry_parse_error"): 1, ("microsoft", "unsupported_geometry_type"): 1,
        ("osm", "osm_missing_nodes"): 1, ("osm", "osm_relation_type_unsupported"): 1, ("osm", "osm_way_not_closed"): 1}
    assert [c["status"] for c in acc["provider_count_check"]] == ["PASS", "PASS"]


def test_rejected_records_are_listed_individually_with_their_text(q):
    got = dict(q.execute("SELECT exclusion_reason, raw_excerpt FROM rej WHERE source_key IN ('google', 'microsoft')").fetchall())
    assert got["geometry_parse_error"] in ("POLYGON((36.805 -1.295, 36.806", "this line is not JSON")
    assert q.execute("SELECT count(*) FROM rej").fetchone()[0] == 7


def test_microsoft_geojson_lines_are_read_as_geojson_not_csv(q):
    # commas inside the GeoJSON never split a record: 9 features in, 9 polygons out, none rejected as malformed
    assert q.execute("SELECT count(*) FROM fp WHERE source_key = 'microsoft'").fetchone()[0] == 9
    assert q.execute("SELECT count(*) FROM rej WHERE source_key = 'microsoft' AND exclusion_reason = 'geometry_parse_error'"
                     ).fetchone()[0] == 1          # only the line that really is not JSON


def test_all_three_counties_are_processed_and_reported_separately(fx):
    for county, n in (("nairobi", 15), ("nakuru", 1), ("mombasa", 1)):
        c = _report(fx, f"county-{county}")
        assert c["candidates"]["total"] == n
        assert c["independently_validated_completeness"] == "NOT_VERIFIED"
    cov = _report(fx, "coverage")
    st = cov["statement"]
    assert st["geographic_processing_coverage"]["status"] == "PASS"
    assert st["source_data_coverage"]["status"] == "INFORMATIONAL"
    assert st["independently_validated_completeness"]["status"] == "NOT_VERIFIED"
    for s in ("google", "microsoft"):
        assert all(abs(c["processing_extent_fraction_in_acquired_tiles"] - 1) < 1e-9 for c in cov["per_source"][s]["counties"])


def test_catalogue_file_that_was_not_acquired_is_reported_as_a_gap(fx):
    cov = _report(fx, "coverage")
    assert cov["statement"]["source_acquisition_completeness"]["status"] == "NOT_VERIFIED"
    gap = [g for g in cov["gaps"] if "RegionName=Africa" in g]
    assert len(gap) == 1 and "300111202" in gap[0] and "https://example.invalid/" in gap[0]


def test_geometry_is_valid_wgs84_and_source_geometry_is_kept(fx, q):
    rep = _report(fx, "geometry-validation")
    assert rep["status"] == "PASS"
    assert q.execute("SELECT count(*) FROM fp WHERE NOT ST_IsValid(geometry) OR ST_IsEmpty(geometry)").fetchone()[0] == 0
    geo = json.loads(q.execute(f"SELECT decode(value) FROM parquet_kv_metadata('{fx['run']}/inventory/building_candidates/"
                               "county=nairobi.parquet') WHERE decode(key) = 'geo'").fetchone()[0])
    assert geo["columns"]["geometry"]["crs"]["id"] == {"authority": "EPSG", "code": 4326}
    # the bow-tie was repaired and flagged; its unmodified source geometry is still there and still invalid
    v, ops, flags = q.execute("SELECT ST_IsValid(ST_GeomFromWKB(geom_source_wkb)), geometry_ops, qa_flags FROM fp "
                              "WHERE NOT geometry_valid_in_source").fetchone()
    assert v is False and "make_valid_polygonal_extract" in ops and "repaired_invalid_source_geometry" in flags
    # an untouched record's source geometry equals what the file said
    ga = F.wkt(fx["info"]["google"]["GA"][2])
    assert q.execute(f"SELECT ST_Equals(ST_GeomFromWKB(geom_source_wkb), ST_GeomFromText('{ga}')) FROM fp "
                     "WHERE source_native_id = '6GCRPR00+A0AA'").fetchone()[0]


def test_areas_are_metric_and_axis_order_is_right(q):
    # 10 m × 10 m squares: geodesic and UTM areas both ≈ 100 m² (a swapped axis order would be far off)
    for a, u in q.execute("SELECT area_m2, area_utm37s_m2 FROM fp WHERE source_native_id IN ('6GCRPR00+A0AA', 'way/11')").fetchall():
        assert 99 < a < 101 and 99 < u < 101


def test_boundary_straddler_is_kept_whole_and_flagged_not_clipped(q):
    rel, frac, area = q.execute("SELECT county_relation, area_fraction_in_county, area_m2 FROM fp "
                                "WHERE county_relation = 'straddles_boundary'").fetchone()
    assert rel == "straddles_boundary" and abs(frac - 0.5) < 0.01 and area > 120      # full footprint, not half
    assert q.execute("SELECT count(*) FROM fp WHERE county_relation = 'crosscheck_extent_only'").fetchone()[0] == 1


def test_below_minimum_area_is_excluded_with_reason_but_retained(q):
    assert q.execute("SELECT status, exclusion_reason FROM fp WHERE area_m2 < 4").fetchall() == [("excluded", "below_min_area")]
    assert q.execute("SELECT count(*) FROM mem m JOIN fp USING (footprint_id) WHERE fp.status = 'excluded'").fetchone()[0] == 0


def test_osm_multipolygon_relation_keeps_its_hole(q):
    area, gtype = q.execute("SELECT area_m2, geometry_type FROM fp WHERE source_native_id = 'relation/31'").fetchone()
    assert 370 < area < 380 and gtype == "POLYGON"        # 20×20 outer minus 5×5 inner


# ---- AC2: provenance, integrity, licensing -----------------------------------------------------
def test_every_footprint_has_complete_lineage(fx, q):
    cols = ("footprint_id", "source_key", "source_id", "catalogue_ref", "source_release", "source_file", "source_file_sha256",
            "geom_source_wkb", "geometry_sha256", "geometry_ops", "licence_id", "processing_run_id", "pipeline_version",
            "county_key", "status")
    nulls = q.execute("SELECT " + ", ".join(f"count(*) FILTER (WHERE {c} IS NULL)" for c in cols) + " FROM fp").fetchone()
    assert nulls == tuple(0 for _ in cols)
    assert q.execute("SELECT count(*), count(DISTINCT footprint_id) FROM fp").fetchone() == (25, 25)
    shas = {i["path"]: i["sha256"] for i in fx["manifest"]["inputs"]}
    for path, sha in q.execute("SELECT DISTINCT source_file, source_file_sha256 FROM fp").fetchall():
        assert shas[path] == sha == raw.sha256_file(fx["raw"] / path)
    assert q.execute("SELECT DISTINCT processing_run_id FROM fp").fetchall() == [(fx["manifest"]["processing_run_id"],)]
    assert dict(q.execute("SELECT source_key, any_value(source_release) FROM fp GROUP BY 1").fetchall()) == {
        "google": "v3", "microsoft": "2026-11-12", "osm": "extract-2026-11-24T00:00:00Z"}


def test_unknown_values_stay_unknown(q):
    assert q.execute("SELECT count(source_height_m), count(source_confidence), count(source_native_id) FROM fp "
                     "WHERE source_key = 'microsoft'").fetchone() == (0, 0, 0)
    assert q.execute("SELECT count(height_m), list(DISTINCT height_status) FROM cand").fetchone() == (0, ["unknown"])
    # Google's plus code is kept but flagged where it is not unique
    assert q.execute("SELECT count(*) FROM fp WHERE source_native_id = '6GCRPR00+SAME' AND NOT source_native_id_unique"
                     ).fetchone()[0] == 2


def test_sources_stay_separate_with_their_licence_records(fx):
    for s in ("google", "microsoft", "osm"):
        d = fx["run"] / f"inventory/source_footprints/source={s}"
        lic = json.loads((d / "LICENCE.json").read_text())
        assert lic["distribution_clearance"] == "pending_legal_review" and lic["legal_review"] == "pending"
        con = duckdb.connect()
        assert con.execute(f"SELECT list(DISTINCT source_key) FROM read_parquet('{d}/*.parquet')").fetchone()[0] in ([s], [])
    rep = _report(fx, "licensing")
    text = json.dumps(rep).lower()
    assert "no redistribution right is claimed" in text and any("odbl" in u.lower() for u in rep["unresolved"])
    assert not any(v.get("distribution_clearance") == "cleared" for v in rep["sources"].values())


def test_raw_directory_is_untouched_and_outputs_cannot_go_inside_it(fx, tmp_path):
    assert fx["manifest"]["raw_directory_unchanged"]["status"] == "PASS"
    integ = _report(fx, "source-integrity")
    assert raw.diff_snapshots(integ["raw_files"], raw.snapshot(fx["raw"])) == []
    with pytest.raises(InventoryError, match="disjoint"):
        pipeline.Run(RunConfig(raw_root=fx["raw"], out_root=fx["raw"] / "derived"))


def test_checksum_mismatch_stops_the_run_before_any_ingestion(fx, tmp_path):
    bad = tmp_path / "raw"
    shutil.copytree(fx["raw"], bad)
    p = bad / "google/buildings/tile=185/185_buildings.csv.gz"
    with gzip.open(p, "at") as fh:
        fh.write("extra\n")
    with pytest.raises(InventoryError, match="SHA-256 / size differs"):
        pipeline.Run(RunConfig(raw_root=bad, out_root=tmp_path / "out", memory_limit="1GB", threads=2)).execute()
    assert not list((tmp_path / "out").glob("m4run-*"))
    assert main(["verify-sources", "--raw-root", str(bad)]) == 1


def test_osm_is_verified_independently_of_the_manifest(fx, tmp_path):
    osm = _report(fx, "source-integrity")["osm"]
    assert osm["in_acquisition_manifest"] is False and osm["md5_check"].startswith("PASS")
    assert osm["header"]["osmosis_replication_timestamp"] == "2026-11-24T00:00:00Z"
    assert any("not recorded at acquisition" in x for x in osm["limitations"])
    bad = tmp_path / "raw"
    shutil.copytree(fx["raw"], bad)
    (bad / raw.OSM_MD5).write_text("00000000000000000000000000000000  kenya-latest.osm.pbf\n")
    with pytest.raises(InventoryError, match="MD5 differs"):
        raw.verify_sources(bad, raw.snapshot(bad), ("osm",))


def test_boundary_is_never_described_as_authoritative(fx):
    b = _report(fx, "source-integrity")["boundary"]
    assert any("NOT a legally authoritative" in x for x in b["limitations"])
    assert fx["manifest"]["boundary"]["baseline"]["legal_status"] == "derived"


# ---- AC3: matching, duplicates, merges, ambiguity ----------------------------------------------
def _pair(q, a_pred, b_pred):
    r = q.execute(f"""SELECT rule, match_band, round(iou, 3), round(centroid_distance_m, 1), round(hausdorff_m, 1),
                             likely_duplicate, geometry_conflict, match_confidence
                      FROM pair WHERE (a_footprint_id IN (SELECT footprint_id FROM fp WHERE {a_pred})
                                       AND b_footprint_id IN (SELECT footprint_id FROM fp WHERE {b_pred}))
                                   OR (a_footprint_id IN (SELECT footprint_id FROM fp WHERE {b_pred})
                                       AND b_footprint_id IN (SELECT footprint_id FROM fp WHERE {a_pred}))""").fetchall()
    assert len(r) <= 1
    return r[0] if r else None


def test_known_matching_cases(q):
    # identical across sources → documented baseline rule, c = 0.9
    assert _pair(q, _near("google", 0), _near("osm", 0)) == ("R1_iou_and_centroid", "likely_same", 1.0, 0.0, 0.0, False, False, 0.9)
    # 20×10 shifted 4 m → IoU 0.667 but centroid > 3 m → review band, flagged as conflicting geometry
    assert _pair(q, _near("google", 105), _near("microsoft", 109)) == ("R2_iou_only", "review", 0.667, 4.0, 4.0, False, True, 0.7)
    # 10 % overlap → distinct
    assert _pair(q, _near("google", 500), _near("osm", 509))[:3] == ("R5_marginal_overlap", "distinct", 0.053)
    # no overlap → no pair at all
    assert _pair(q, _near("microsoft", 400), "source_key <> 'microsoft'") is None
    assert q.execute("SELECT count(*) FROM pair WHERE a_footprint_id >= b_footprint_id OR intersection_m2 <= 0").fetchone()[0] == 0


def test_likely_duplicates_within_a_source_are_reported(fx, q):
    rows = q.execute("SELECT relation, likely_duplicate, match_band FROM pair WHERE a_source_key = 'osm' AND b_source_key = 'osm'").fetchall()
    assert rows == [("within_source", True, "likely_same")]
    d = [r for r in _report(fx, "matching-diagnostics")["within_source_duplicate_diagnostic"]["rows"]
         if r["county_key"] == "nairobi" and r["source_key"] == "osm"][0]
    assert d["likely_duplicate_pairs"] == 1 and d["included_footprints"] == 6
    st, n, reasons = q.execute("SELECT candidate_status, member_count, review_reasons FROM cand WHERE member_sources = ['osm'] "
                               "AND member_count > 1").fetchone()
    assert (st, n, reasons) == ("within_source_duplicate", 2, ["likely_duplicate_in_source"])


def test_possible_merged_footprint_is_flagged_not_resolved(q):
    src, other, n, flag = q.execute("SELECT source_key, other_source_key, n_covered, flag FROM cov").fetchone()
    assert (src, other, n, flag) == ("google", "microsoft", 2, "possible_merged_footprint")
    # the three footprints stay three separate candidates, each needing review
    c = q.execute(f"SELECT count(DISTINCT m.candidate_id), bool_and(c.review_required) FROM mem m JOIN cand c USING (candidate_id) "
                  f"JOIN fp USING (footprint_id) WHERE fp.centroid_lon BETWEEN {F.ORIGIN['nairobi'][0] + 199 / F.M_PER_DEG_LON} "
                  f"AND {F.ORIGIN['nairobi'][0] + 231 / F.M_PER_DEG_LON} AND fp.county_key = 'nairobi'").fetchone()
    assert c == (3, True)
    big = q.execute("SELECT review_reasons FROM cand WHERE list_contains(review_reasons, 'possible_merged_footprint')").fetchall()
    assert len(big) == 1 and "conflicting_source_geometry" in big[0][0]


def test_ambiguous_grouping_is_labelled_and_reversible(q):
    st, n, srcs, conf, req = q.execute("SELECT candidate_status, member_count, member_sources, match_confidence, review_required "
                                       "FROM cand WHERE candidate_status = 'ambiguous'").fetchone()
    assert (st, n, srcs, req) == ("ambiguous", 3, ["google", "microsoft", "osm"], True)
    assert conf == 0.7                                   # the weakest link inside the group is shown, not hidden
    # every member footprint is still present, unmodified, in its own source layer
    assert q.execute("SELECT count(*) FROM mem m JOIN cand c USING (candidate_id) JOIN fp USING (footprint_id) "
                     "WHERE c.candidate_status = 'ambiguous'").fetchone()[0] == 3


def test_review_band_links_never_group_footprints(q):
    assert q.execute("""SELECT count(*) FROM pair p JOIN mem a ON a.footprint_id = p.a_footprint_id
                        JOIN mem b ON b.footprint_id = p.b_footprint_id
                        WHERE p.match_band <> 'likely_same' AND a.candidate_id = b.candidate_id
                          AND NOT EXISTS (SELECT 1 FROM cand c WHERE c.candidate_id = a.candidate_id AND c.candidate_status = 'ambiguous')
                     """).fetchone()[0] == 0
    assert q.execute("SELECT count(*) FROM cand WHERE candidate_status = 'multi_source_consistent' AND review_required").fetchone()[0] == 0


def test_candidates_are_run_scoped_and_not_permanent_identities(fx, q):
    run12 = fx["manifest"]["processing_run_id"][-12:]
    ids = [r[0] for r in q.execute("SELECT candidate_id FROM cand").fetchall()]
    assert len(ids) == len(set(ids)) == 17 and all(i.startswith(f"m4cand:{run12}:") for i in ids)
    assert q.execute("SELECT list(DISTINCT identity_status), list(DISTINCT review_state), list(DISTINCT quality) FROM cand"
                     ).fetchone() == (["provisional_candidate_not_a_permanent_identity"], ["unreviewed"], ["NOT ASSESSED"])
    for f in fx["run"].rglob("*.parquet"):
        for col, typ in duckdb.connect().execute(f"SELECT column_name, column_type FROM (DESCRIBE SELECT * FROM '{f}')").fetchall():
            assert "wsp" not in col
            if typ == "VARCHAR":
                assert duckdb.connect().execute(f"SELECT count(*) FROM '{f}' WHERE \"{col}\" LIKE 'wsp:%'").fetchone()[0] == 0
    # representative geometry is a member's geometry, unmodified; one representative per candidate
    assert q.execute("SELECT count(*) FROM cand c JOIN fp ON fp.footprint_id = c.representative_footprint_id "
                     "WHERE c.geometry_sha256 <> fp.geometry_sha256").fetchone()[0] == 0
    assert q.execute("SELECT count(*) FROM (SELECT candidate_id FROM mem GROUP BY 1 HAVING count(*) FILTER (WHERE is_representative) <> 1)"
                     ).fetchone()[0] == 0


def test_match_confidence_is_explained_by_a_published_rule(fx):
    rs = fx["manifest"]["match_ruleset"]
    assert "PROVISIONAL" in rs["status"] and [r["rule"] for r in rs["rules"]][0] == "R1_iou_and_centroid"
    assert {r["rule"]: r["confidence"] for r in rs["rules"]} == {r: c for r, c, _ in matching.RULES}
    assert "not precision" in _report(fx, "matching-diagnostics")["evidence_class"]


def test_hausdorff_macro_against_hand_computed_values(tmp_path):
    con = connect(":memory:", tmp_path / "t", "512MB", 1)
    a, b = "POLYGON((0 0,10 0,10 10,0 10,0 0))", "POLYGON((1 1,12 1,12 9,1 9,1 1))"
    assert con.execute(f"SELECT m4_hausdorff(ST_GeomFromText('{a}'), ST_GeomFromText('{b}'))").fetchone()[0] == pytest.approx(2.0)
    assert con.execute(f"SELECT m4_hausdorff(ST_GeomFromText('{a}'), ST_GeomFromText('{a}'))").fetchone()[0] == 0
    con.close()


# ---- AC5: reproducibility, resume, no overwrite ------------------------------------------------
def test_second_execution_reproduces_every_dataset(fx):
    second = pipeline.Run(_cfg(fx["raw"], fx["base"] / "out", fx["info"])).execute()
    assert second != fx["run"] and second.parent == fx["run"].parent          # a new directory; nothing overwritten
    rep = pipeline.compare_runs(fx["run"], second)
    assert rep["status"] == "PASS" and rep["same_processing_run_id"]
    assert rep["datasets_compared"] == rep["datasets_content_equal"] == rep["datasets_byte_identical"] > 15
    assert main(["compare", str(fx["run"]), str(second)]) == 0


def test_changed_parameters_give_a_different_run_id_and_compare_fails(fx):
    other = pipeline.Run(_cfg(fx["raw"], fx["base"] / "out-params", fx["info"], params=Params(match_centroid_m=1.0))).execute()
    m = json.loads((other / "run-manifest.json").read_text())
    assert m["processing_run_id"] != fx["manifest"]["processing_run_id"]
    assert pipeline.compare_runs(fx["run"], other)["status"] == "FAIL"


def test_failed_run_is_diagnosable_and_resumes_to_the_same_result(fx, monkeypatch):
    out = fx["base"] / "out-resume"
    real = matching.build_pairs

    def boom(*a, **k):
        raise RuntimeError("simulated failure in matching")
    monkeypatch.setattr(matching, "build_pairs", boom)
    with pytest.raises(RuntimeError):
        pipeline.Run(_cfg(fx["raw"], out, fx["info"])).execute()
    (failed,) = list(out.glob("m4run-*"))
    state = json.loads((failed / "state.json").read_text())
    assert state["status"] == "failed" and state["stages"]["matching"]["status"] == "failed"
    assert "simulated failure" in state["stages"]["matching"]["error"] and "Traceback" in state["stages"]["matching"]["traceback"]
    assert not (failed / "run-manifest.json").exists()
    with pytest.raises(InventoryError, match="only complete runs"):
        pipeline.load_run(failed)
    monkeypatch.setattr(matching, "build_pairs", real)
    done = pipeline.Run(_cfg(fx["raw"], out, fx["info"]), resume_dir=failed).execute()
    assert done == failed
    state = json.loads((failed / "state.json").read_text())
    assert state["status"] == "complete" and state["stages"]["matching"]["attempts"] == 2
    assert state["stages"]["ingest:google"]["attempts"] == 1               # completed stages were not repeated
    assert pipeline.compare_runs(fx["run"], failed)["status"] == "PASS"
    with pytest.raises(InventoryError, match="already complete"):
        pipeline.Run(_cfg(fx["raw"], out, fx["info"]), resume_dir=failed).execute()


def test_source_subset_run_contains_no_record_of_the_excluded_source(fx):
    run = pipeline.Run(_cfg(fx["raw"], fx["base"] / "out-no-osm", fx["info"], sources=("google", "microsoft"))).execute()
    con = duckdb.connect()
    assert con.execute(f"SELECT count(*) FROM read_parquet('{run}/inventory/building_candidates/*.parquet') "
                       "WHERE list_contains(member_sources, 'osm') OR list_contains(member_licence_ids, 'licence:osm_odbl')"
                       ).fetchone()[0] == 0
    assert not (run / "inventory/source_footprints/source=osm").exists()
    assert "osm" not in json.loads((run / "run-manifest.json").read_text())["sources"]


def test_pbf_header_and_quadkey_helpers(fx):
    h = raw.read_pbf_header(fx["raw"] / raw.OSM_PBF)
    assert h["writingprogram"] == "pe-m4-test-fixture" and h["osmosis_replication_base_url"].endswith("fixture-updates")
    assert h["bbox"] == {"left": 33.0, "right": 42.0, "top": 5.0, "bottom": -5.0}
    w, s, e, n = raw.quadkey_bounds("300110102")
    assert w < 36.82 < e and s < -1.29 < n                                  # the tile the manifest lists for Nairobi
    assert "300110102" in raw.quadkeys_for_bbox(36.66, -1.44, 37.10, -1.16, 9)
    assert raw.quadkeys_for_bbox(39.6, -4.1, 39.7, -4.0, 9) == ["300111202"]


# ---- AC4: quality assessment -------------------------------------------------------------------
def _cell(lon, lat):
    con = duckdb.connect()
    con.execute("LOAD h3")
    return con.execute("SELECT h3_h3_to_string(h3_latlng_to_cell(?, ?, 9))", [lat, lon]).fetchone()[0]


def _assess(fx, tmp_path, cells, buildings, **kw):
    ref = F.write_reference(tmp_path / "ref", cells, buildings, **kw)
    out = quality.assess(fx["run"], ref, tmp_path / "qa")
    return json.loads((out / "quality-assessment.json").read_text())


def _row(rep, county, stratum, metric):
    (r,) = [r for r in rep["results"] if (r["county"], r["stratum"], r["metric"]) == (county, stratum, metric)]
    return r


def _frame_stratum(run_dir, cell, county):
    """The stratum the run's sampling frame gives a cell (reference cells must declare exactly this — R1 / D)."""
    return duckdb.connect().execute(f"SELECT stratum_provisional FROM read_parquet('{run_dir}/reference/h3_r9_frame.parquet') "
                                    "WHERE h3_r9 = ? AND county_key = ?", [cell, county]).fetchone()[0]


@pytest.fixture()
def nakuru_cell():
    lon, lat = F.ORIGIN["nakuru"]
    return _cell(lon + 5 / F.M_PER_DEG_LON, lat + 5 / F.M_PER_DEG_LAT)


def test_no_reference_data_is_not_verified(fx, tmp_path, capsys):
    out = quality.assess(fx["run"], None, tmp_path / "qa")
    rep = json.loads((out / "quality-assessment.json").read_text())
    assert rep["decision"]["status"] == "NOT_VERIFIED" and rep["evidence_class"] is None
    assert rep["results"] and {r["status"] for r in rep["results"]} == {"NOT_VERIFIED"}
    assert all(r["value"] is None for r in rep["results"])
    assert rep["coverage"]["total_reference_buildings"] == 0 and len(rep["coverage"]["missing_reference_coverage"]) >= 4
    assert not any(r["metric"] == "recall" and r["stratum"] == "peri_urban" for r in rep["results"])   # no invented target
    assert main(["assess", str(fx["run"]), "--out", str(tmp_path / "qa2")]) == 0
    assert "decision: NOT_VERIFIED" in capsys.readouterr().out


def test_metrics_on_an_artificial_fixture_match_hand_calculation(fx, tmp_path, nakuru_cell):
    # Sampled cell: the Nakuru fixture cell. The inventory holds ONE candidate there (10×10 m at the origin).
    # Reference: R1 = the same square shifted 1 m east (IoU 90/110), R2 = a building the inventory missed.
    # R1: the declared stratum must be the frame's (this cell holds one candidate → 'rural'; it used to be declared
    # 'urban', which the corrected frame validation now BLOCKS).
    stratum = _frame_stratum(fx["run"], nakuru_cell, "nakuru")
    assert stratum == "rural"
    rep = _assess(fx, tmp_path, [{"h3_r9": nakuru_cell, "county": "nakuru", "stratum": stratum}],
                  [{"id": "R1", "h3_r9": nakuru_cell, "ring": F.rect("nakuru", 1, 0, 10, 10)},
                   {"id": "R2", "h3_r9": nakuru_cell, "ring": F.rect("nakuru", 40, 0, 10, 10)}])
    assert rep["evidence_class"] == "artificial_test_fixture" and rep["decision"]["status"] == "NOT_VERIFIED"
    assert "ARTIFICIAL" in rep["decision"]["reason"]
    v = {m: _row(rep, "nakuru", stratum, m) for m in ("precision", "recall", "duplicate_rate", "centroid_offset_median_m",
                                                      "centroid_offset_p90_m", "iou_median", "merge_error_rate")}
    assert v["precision"]["value"] == 1.0 and v["recall"]["value"] == 0.5
    assert v["duplicate_rate"]["value"] == 0 and v["merge_error_rate"]["value"] == 0
    assert v["iou_median"]["value"] == pytest.approx(90 / 110, abs=2e-3)
    assert v["centroid_offset_median_m"]["value"] == pytest.approx(1.0, abs=0.02)
    assert v["centroid_offset_p90_m"]["value"] == pytest.approx(1.0, abs=0.02)
    assert v["recall"]["meets_threshold"] is False and v["precision"]["meets_threshold"] is True
    assert {r["status"] for m, r in v.items() if m != "merge_error_rate"} == {"NOT_VERIFIED"}   # a fixture never yields PASS or FAIL
    assert v["merge_error_rate"]["status"] == "INFORMATIONAL"     # 05 §6.1 sets a merge-error target for 'urban' only
    assert v["precision"]["wilson_95"] == quality.wilson(1, 1)
    assert _row(rep, "nakuru", stratum, "false_positive_rate")["status"] == "INFORMATIONAL"
    md = (tmp_path / "qa").glob("*/quality-assessment.md").__next__().read_text()
    assert "ARTIFICIAL TEST FIXTURE" in md


def test_false_positive_merge_and_duplicate_cases(fx, tmp_path):
    # Nairobi fixture cells holding: the 30×10 Google footprint over two Microsoft ones (x = 200…230), the
    # OSM duplicate pair (x = 300) and everything else nearby. Reference: two separate 10×10 buildings under
    # the 30×10 footprint, and one building at the duplicate.
    lon0, lat0 = F.ORIGIN["nairobi"]
    cells = sorted({_cell(lon0 + x / F.M_PER_DEG_LON, lat0 + 5 / F.M_PER_DEG_LAT) for x in (205, 223, 305)})
    con = duckdb.connect()
    n_cand = con.execute(f"SELECT count(*) FROM read_parquet('{fx['run']}/inventory/building_candidates/county=nairobi.parquet') "
                         f"WHERE h3_r9 IN ({', '.join(repr(c) for c in cells)})").fetchone()[0]
    strata = {c: _frame_stratum(fx["run"], c, "nairobi") for c in cells}       # R1: declared stratum = frame stratum
    assert len(set(strata.values())) == 1
    stratum = strata[cells[0]]
    rep = _assess(fx, tmp_path, [{"h3_r9": c, "county": "nairobi", "stratum": strata[c]} for c in cells],
                  [{"id": 1, "h3_r9": cells[0], "ring": F.rect("nairobi", 200, 0, 10, 10)},
                   {"id": 2, "h3_r9": cells[0], "ring": F.rect("nairobi", 218, 0, 10, 10)},
                   {"id": 3, "h3_r9": cells[0], "ring": F.rect("nairobi", 300, 0, 10, 10)}])
    g = [m for m in rep["measured_groups"] if (m["county"], m["stratum"]) == ("nairobi", stratum)][0]
    assert g["candidates_in_sampled_cells"] == n_cand and g["reference_buildings"] == 3
    assert g["counts"]["merge_error_candidates"] == 1            # only the 30×10 footprint covers two reference buildings
    assert g["counts"]["reference_matched"] == 3 and g["values"]["recall"] == 1.0
    assert g["counts"]["candidates_matched"] == 3                # MC1, MC2 and the OSM duplicate group's representative
    assert g["values"]["precision"] == pytest.approx(3 / n_cand)
    assert g["values"]["merge_error_rate"] == pytest.approx(1 / n_cand)
    assert g["values"]["duplicate_rate"] == 0                    # the OSM duplicates were grouped into ONE candidate


def test_contract_violations_are_blocked(fx, tmp_path, nakuru_cell):
    cells = [{"h3_r9": nakuru_cell, "county": "nakuru", "stratum": "urban"}]
    b = [{"id": "R1", "h3_r9": nakuru_cell, "ring": F.rect("nakuru", 0, 0, 10, 10)}]
    # (1) evidence changed after the manifest was written
    ref = F.write_reference(tmp_path / "r1", cells, b)
    (ref / "cells.csv").write_text((ref / "cells.csv").read_text() + "\n")
    rep = json.loads((quality.assess(fx["run"], ref, tmp_path / "q1") / "quality-assessment.json").read_text())
    assert rep["decision"]["status"] == "BLOCKED" and "SHA-256 differs" in rep["problems"][0]
    assert {r["status"] for r in rep["results"]} == {"BLOCKED"} and all(r["value"] is None for r in rep["results"])
    # (2) claims to be independent evidence without the required declarations
    ref = F.write_reference(tmp_path / "r2", cells, b, evidence_class="independent_reference")
    rep = json.loads((quality.assess(fx["run"], ref, tmp_path / "q2") / "quality-assessment.json").read_text())
    assert rep["decision"]["status"] == "BLOCKED"
    joined = " ".join(rep["problems"])
    for needle in ("independent_of_inventory_sources", "independent_reviewers_per_cell", "approval.approved_by",
                   "newer_than_inventory_sources"):
        assert needle in joined
    # (3) one of the inventory's own sources offered as "reference"
    ref = F.write_reference(tmp_path / "r3", cells, b, evidence_class="independent_reference", manifest_overrides={
        "reference_source": {"kind": "footprints", "description": "OSM", "independent_of_inventory_sources": False,
                             "newer_than_inventory_sources": True, "observed_from": "2026-01-01", "observed_to": "2026-02-01"},
        "review_protocol": {"independent_reviewers_per_cell": 2, "disagreement_resolution": "third reviewer"},
        "approval": {"approved_by": "x", "approved_utc": "2026-01-01T00:00:00Z"}})
    rep = json.loads((quality.assess(fx["run"], ref, tmp_path / "q3") / "quality-assessment.json").read_text())
    assert rep["decision"]["status"] == "BLOCKED" and "cannot measure that inventory" in " ".join(rep["problems"])
    # (4) unknown contract version
    ref = F.write_reference(tmp_path / "r4", cells, b, manifest_overrides={"contract": "pe-m4-reference-sample/9"})
    rep = json.loads((quality.assess(fx["run"], ref, tmp_path / "q4") / "quality-assessment.json").read_text())
    assert rep["decision"]["status"] == "BLOCKED"


def test_incompletely_reviewed_cells_are_not_used(fx, tmp_path, nakuru_cell):
    lon0, lat0 = F.ORIGIN["mombasa"]
    mcell = _cell(lon0 + 5 / F.M_PER_DEG_LON, lat0 + 5 / F.M_PER_DEG_LAT)
    rep = _assess(fx, tmp_path,
                  [{"h3_r9": nakuru_cell, "county": "nakuru", "stratum": "rural"},
                   {"h3_r9": mcell, "county": "mombasa", "stratum": _frame_stratum(fx["run"], mcell, "mombasa"),
                    "reviewer_b": "fixture-reviewer-1"},
                   {"h3_r9": "8928308280fffff", "county": "nairobi", "stratum": "urban"}],          # not in the frame
                  [{"id": "R1", "h3_r9": nakuru_cell, "ring": F.rect("nakuru", 0, 0, 10, 10)},
                   {"id": "R2", "h3_r9": mcell, "ring": F.rect("mombasa", 0, 0, 10, 10)}])
    reasons = {c["county"]: c["reason"] for c in rep["unusable_cells"]}
    assert "two distinct reviewers" in reasons["mombasa"] and "sampling frame" in reasons["nairobi"]
    assert {(m["county"], m["stratum"]) for m in rep["measured_groups"]} == {("nakuru", "rural"), ("nakuru", "all"),
                                                                             ("all", "rural"), ("all", "all")}
    assert rep["reference"]["buildings"]["context_only_centroid_outside_sampled_cells"] == 1
    assert any(m.startswith("mombasa: 0 of 300") for m in rep["coverage"]["missing_reference_coverage"])
    assert _row(rep, "nakuru", "rural", "recall")["threshold"] == ">= 0.75"


def _measured(county, stratum, n_ref, precision=0.95, recall=0.9, dup=0.0, med=1.0, p90=3.0, iou=0.8, merge=0.0):
    return {"county": county, "stratum": stratum, "sampled_cells": 10, "reference_buildings": n_ref,
            "candidates_in_sampled_cells": n_ref, "matched_pairs": n_ref,
            "values": {"precision": precision, "recall": recall, "false_positive_rate": 1 - precision, "duplicate_rate": dup,
                       "centroid_offset_median_m": med, "centroid_offset_p90_m": p90, "iou_median": iou, "merge_error_rate": merge},
            "counts": {}, "wilson_95": {"precision": [0, 1], "recall": [0, 1]}}


def _decision(groups, evidence="independent_reference", strata=None):
    rep = {"evidence_class": evidence, "_measured": groups}
    quality._decide(rep, strata or sorted({(g["county"], g["stratum"]) for g in groups if "all" not in (g["county"], g["stratum"])}))
    return rep


def _full_sample(**override):
    groups = []
    for c in ("mombasa", "nairobi", "nakuru"):
        for s in ("urban", "peri_urban", "rural"):
            groups.append(_measured(c, s, 100, **(override if (c, s) == ("nairobi", "urban") else {})))
        groups.append(_measured(c, "all", 300))
    groups += [_measured("all", s, 300) for s in ("urban", "peri_urban", "rural")] + [_measured("all", "all", 900)]
    return groups


def test_status_logic_pass_fail_and_insufficient_sample():
    # The status rules only (no geometry): measured groups are constructed directly, labelled artificial here.
    ok = _decision(_full_sample())
    assert ok["decision"]["status"] == "PASS" and ok["coverage"]["complete"]
    assert {r["status"] for r in ok["results"]} == {"PASS", "INFORMATIONAL"}
    assert [r["status"] for r in ok["results"] if r["metric"] == "recall" and r["stratum"] == "peri_urban"] == ["INFORMATIONAL"] * 4
    assert [r["status"] for r in ok["results"] if r["metric"] == "merge_error_rate" and r["stratum"] == "rural"][0] == "INFORMATIONAL"
    bad = _decision(_full_sample(precision=0.89, merge=0.04, p90=5.5))
    failed = {(r["metric"]) for r in bad["results"] if r["status"] == "FAIL"}
    assert bad["decision"]["status"] == "FAIL" and failed == {"precision", "merge_error_rate", "centroid_offset_p90_m"}
    # exactly-at-threshold values pass (≥ / ≤ as written in 05 §6.1)
    edge = _decision(_full_sample(precision=0.90, recall=0.85, dup=0.01, med=2.0, p90=5.0, iou=0.60, merge=0.03))
    assert edge["decision"]["status"] == "PASS"
    # a good-looking but undersized sample is NOT_VERIFIED, never PASS
    small = [_measured("nairobi", "urban", 74), _measured("nairobi", "all", 74), _measured("all", "urban", 74), _measured("all", "all", 74)]
    rep = _decision(small, strata=[("nairobi", "urban"), ("nakuru", "rural"), ("mombasa", "urban")])
    assert rep["decision"]["status"] == "NOT_VERIFIED"
    assert {r["status"] for r in rep["results"]} == {"NOT_VERIFIED", "INFORMATIONAL"}
    assert "insufficient reference sample: 74" in [r for r in rep["results"] if r["metric"] == "precision"][0]["reason"]
    assert any(m.startswith("nakuru/rural: 0 of 75") for m in rep["coverage"]["missing_reference_coverage"])
    # the same numbers from a fixture can never pass
    fx_rep = _decision(_full_sample(), evidence="artificial_test_fixture")
    assert fx_rep["decision"]["status"] == "NOT_VERIFIED" and "PASS" not in {r["status"] for r in fx_rep["results"]}


def test_statistics_helpers():
    assert quality.nearest_rank([5, 1, 3, 2, 4], 0.5) == 3 and quality.nearest_rank([5, 1, 3, 2, 4], 0.9) == 5
    assert quality.nearest_rank(list(range(1, 11)), 0.9) == 9 and quality.nearest_rank([], 0.5) is None
    lo, hi = quality.wilson(270, 300)
    assert lo == pytest.approx(0.8607, abs=5e-4) and hi == pytest.approx(0.9293, abs=5e-4)     # ≈ ±3.4 pp at p = 0.90 (05 §6.1)
    assert quality.wilson(0, 0) is None
    assert quality.TARGETS["recall"][1] == {"urban": 0.85, "rural": 0.75}


def test_sample_design_is_seeded_reproducible_and_hides_the_inventory(fx, tmp_path):
    a = quality.design_sample(fx["run"], "seed-1", tmp_path / "a")
    b = quality.design_sample(fx["run"], "seed-1", tmp_path / "b")
    c = quality.design_sample(fx["run"], "seed-2", tmp_path / "c")
    da, db, dc = (json.loads((d / "sample-design.json").read_text()) for d in (a, b, c))
    assert da["design_sha256"] == db["design_sha256"] != dc["design_sha256"]
    assert (a / "cells.csv").read_text() == (b / "cells.csv").read_text()
    head = (a / "cells.csv").read_text().splitlines()[0].split(",")
    assert tuple(head) == quality.CELL_COLUMNS
    gj = json.loads((a / "sample-cells.geojson").read_text())
    assert {f["geometry"]["type"] for f in gj["features"]} == {"Polygon"}
    assert all(set(f["properties"]) == {"h3_r9", "county", "stratum", "draw_order"} for f in gj["features"])   # no footprints
    assert {r["county_key"] for r in da["allocation"]} == {"nairobi", "nakuru", "mombasa"}
    with pytest.raises(InventoryError, match="refusing to overwrite"):
        quality.design_sample(fx["run"], "seed-1", tmp_path / "a")


# =================================================================================================
# M4 remediation R1 — every case below runs on ARTIFICIAL fixtures (inventory_fixture.remediation_extra)
# in disposable temporary directories. Nothing here is evidence about a real building.
# =================================================================================================
def _views(con, r):
    for name, glob in (("fp", "inventory/source_footprints/*/*.parquet"), ("cand", "inventory/building_candidates/*.parquet"),
                       ("mem", "inventory/candidate_members/*.parquet"), ("pair", "diagnostics/match_pairs/*.parquet"),
                       ("rej", "diagnostics/rejected_records.parquet"), ("occ", "inventory/source_occurrences/*/*.parquet"),
                       ("rel", "diagnostics/osm_relations.parquet"), ("relm", "diagnostics/osm_relation_members.parquet"),
                       ("so", "diagnostics/shared_origin_pairs.parquet")):
        con.execute(f"CREATE VIEW {name} AS SELECT * FROM read_parquet('{r}/{glob}')")


@pytest.fixture(scope="module")
def fxr(tmp_path_factory):
    base = tmp_path_factory.mktemp("m4r1")
    info = F.build_raw(base / "raw", F.remediation_extra())
    before = raw.snapshot(base / "raw")
    run_dir = pipeline.Run(_cfg(base / "raw", base / "out", info)).execute()
    return {"base": base, "raw": base / "raw", "info": info, "run": run_dir, "snapshot": before,
            "manifest": json.loads((run_dir / "run-manifest.json").read_text())}


@pytest.fixture()
def qr(fxr):
    con = duckdb.connect()
    con.execute("LOAD spatial")
    _views(con, fxr["run"])
    yield con
    con.close()


def _raw_csv_rows(path):
    """Google rows read independently of the pipeline: (1-based data row, record dict)."""
    import csv
    with gzip.open(path, "rt", newline="") as fh:
        return list(enumerate(csv.DictReader(fh), start=1))


def _raw_lines(path):
    """Microsoft lines read independently of the pipeline: (1-based physical line, text)."""
    with gzip.open(path, "rt") as fh:
        return list(enumerate(fh.read().split("\n"), start=1))


def _sha(text):
    import hashlib
    return hashlib.sha256(text.encode()).hexdigest()


# ---- R1 / Objective A: source occurrences, attribute conflicts, provenance -----------------------
def test_r1_google_plus_code_shared_by_different_geometries_is_never_a_key(qr):
    got = qr.execute("SELECT footprint_id, source_native_id_unique, status, source_attribute_conflicts, source_occurrences "
                     "FROM fp WHERE source_native_id = '6GCRPR00+PCDG' ORDER BY centroid_lon").fetchall()
    assert len(got) == 2 and got[0][0] != got[1][0]                    # two footprints, two identities
    assert all(r[1:] == (False, "included", [], 1) for r in got)       # kept as attribute, flagged non-unique, no conflict
    assert qr.execute("SELECT count(*), count(DISTINCT record_key) FROM occ WHERE source_native_id = '6GCRPR00+PCDG' "
                      "AND occurrence_role = 'primary'").fetchone() == (2, 2)


def test_r1_google_same_geometry_and_plus_code_with_conflicting_attributes_is_explicit(fxr, qr):
    path = fxr["raw"] / fxr["info"]["paths"]["google_183"]
    raw_rows = {n: r for n, r in _raw_csv_rows(path) if r["full_plus_code"] == "6GCRPR00+CONF"}
    assert sorted((n, r["confidence"]) for n, r in raw_rows.items()) == [(17, "0.81"), (18, "0.93"), (19, "0.81")]
    fid, conf, area, conflicts, values, n, ndup, nvar, flags = qr.execute(
        "SELECT footprint_id, source_confidence, source_area_m2, source_attribute_conflicts, source_attribute_values, "
        "source_occurrences, exact_duplicate_occurrences, variant_occurrences, qa_flags FROM fp "
        "WHERE source_native_id = '6GCRPR00+CONF'").fetchone()
    # no value is chosen for the disagreeing attribute; the agreed one is kept; every distinct value is recorded
    assert conf is None and area == 100.0 and conflicts == ["source_confidence"]
    assert json.loads(values) == {"source_confidence": [0.81, 0.93]}
    assert (n, ndup, nvar) == (3, 1, 1) and "source_attribute_conflict" in flags
    occ = qr.execute("SELECT locator_value, occurrence_role, source_confidence, duplicate_of FROM occ "
                     "WHERE record_key = ? ORDER BY locator_value", [fid]).fetchall()
    first = f"{fxr['info']['paths']['google_183']}#csv_data_row:17"
    assert occ == [(17, "primary", 0.81, None), (18, "variant_of_footprint_in_source", 0.93, None),
                   (19, "exact_duplicate_in_source", 0.81, first)]
    # provider area conflict on another key: the confidence there is agreed and kept
    conf, area, conflicts, values = qr.execute("SELECT source_confidence, source_area_m2, source_attribute_conflicts, "
                                               "source_attribute_values FROM fp WHERE source_native_id = '6GCRPR00+AREA'"
                                               ).fetchone()
    assert (conf, area, conflicts) == (0.88, None, ["source_area_m2"]) and json.loads(values) == {"source_area_m2": [100.0, 101.5]}
    # the conflict reaches the candidate as a review reason
    reasons, req = qr.execute("SELECT c.review_reasons, c.review_required FROM cand c JOIN mem m USING (candidate_id) "
                              "WHERE m.footprint_id = ?", [fid]).fetchone()
    assert "source_attribute_conflict" in reasons and req is True


def test_r1_microsoft_identical_geometry_with_conflicting_height_or_confidence(fxr, qr):
    path = fxr["raw"] / fxr["info"]["paths"]["ms_102"]
    lines = dict(_raw_lines(path))

    def props(t):
        try:
            return json.loads(t).get("properties") or {}
        except (ValueError, AttributeError):
            return {}
    for prop, attr, vals in (("height", "source_height_m", [3.0, 6.5]), ("confidence", "source_confidence", [0.7, 0.9])):
        nums = sorted(n for n, t in lines.items() if t and props(t).get(prop) in vals)
        assert len(nums) == 2
        occ = qr.execute(f"SELECT record_key, locator_value, {attr}, record_sha256, occurrence_role FROM occ "
                         f"WHERE source_key = 'microsoft' AND locator_value IN ({nums[0]}, {nums[1]}) "
                         f"AND source_file = ? ORDER BY locator_value", [fxr["info"]["paths"]["ms_102"]]).fetchall()
        assert len({o[0] for o in occ}) == 1                                   # one footprint (identical geometry)
        assert [o[2] for o in occ] == vals                                      # both original values, each on its line
        assert [o[3] for o in occ] == [_sha(lines[n]) for n in nums]           # the line, byte for byte
        assert [o[4] for o in occ] == ["primary", "variant_of_footprint_in_source"]
        value, conflicts, values = qr.execute(f"SELECT {attr}, source_attribute_conflicts, source_attribute_values FROM fp "
                                              "WHERE footprint_id = ?", [occ[0][0]]).fetchone()
        assert value is None and conflicts == [attr, "source_properties"]
        assert json.loads(values)[attr] == vals


def test_r1_exact_duplicates_within_and_across_files_keep_all_provenance(fxr, qr):
    paths = fxr["info"]["paths"]
    sha = {k: raw.sha256_file(fxr["raw"] / p) for k, p in paths.items()}
    # Google: the same row in tile 183 and tile 185 → one footprint, two files, two located occurrences
    fid, src_file, src_sha, files, nfiles, flags = qr.execute(
        "SELECT footprint_id, source_file, source_file_sha256, source_files, source_file_count, qa_flags FROM fp "
        "WHERE source_native_id = '6GCRPR00+XFIL'").fetchone()
    assert (src_file, src_sha, files, nfiles) == (paths["google_183"], sha["google_183"], [paths["google_183"], paths["google_185"]], 2)
    assert "occurs_in_multiple_source_files" in flags and "exact_duplicate_rows_in_source" in flags
    occ = qr.execute("SELECT source_file, source_file_sha256, source_locator, occurrence_role, duplicate_of FROM occ "
                     "WHERE record_key = ? ORDER BY source_file", [fid]).fetchall()
    assert occ == [(paths["google_183"], sha["google_183"], "csv_data_row:22", "primary", None),
                   (paths["google_185"], sha["google_185"], "csv_data_row:2", "exact_duplicate_in_source",
                    f"{paths['google_183']}#csv_data_row:22")]
    # Microsoft: two identical lines in one file, and one line repeated in a second file
    lines = dict(_raw_lines(fxr["raw"] / paths["ms_102"]))
    target = F.ms_feature(F.rect("nairobi", 280, 300, 10, 10))
    within = sorted(n for n, t in lines.items() if t == target)
    assert len(within) == 2
    occ = qr.execute("SELECT locator_value, occurrence_role, duplicate_of FROM occ WHERE source_file = ? AND locator_value IN (?, ?) "
                     "ORDER BY 1", [paths["ms_102"], *within]).fetchall()
    assert occ == [(within[0], "primary", None),
                   (within[1], "exact_duplicate_in_source", f"{paths['ms_102']}#geojsonl_line:{within[0]}")]
    fid = qr.execute("SELECT record_key FROM occ WHERE source_file = ? AND occurrence_role = 'exact_duplicate_in_source'",
                     [paths["ms_202"]]).fetchone()[0]
    assert qr.execute("SELECT source_files FROM fp WHERE footprint_id = ?", [fid]).fetchone()[0] == [paths["ms_102"], paths["ms_202"]]
    # the surplus copy is accounted to ITS OWN file
    by_file = {r["source_file"]: r for r in _report(fxr, "source-accounting")["by_file"]}
    assert by_file[paths["google_185"]]["exact_duplicate_in_source"] == 1
    assert by_file[paths["ms_202"]]["exact_duplicate_in_source"] == 1
    assert by_file[paths["ms_102"]]["exact_duplicate_in_source"] == 1
    assert by_file[paths["ms_102"]]["variant_of_footprint_in_source"] == 2


def test_r1_every_contributing_locator_remains_discoverable(fxr, qr):
    paths = fxr["info"]["paths"]
    # every occurrence points at a real raw row / line whose content is what was recorded
    g = {k: dict(_raw_csv_rows(fxr["raw"] / paths[k])) for k in ("google_183", "google_185")}
    for f, n, h in qr.execute("SELECT source_file, locator_value, record_sha256 FROM occ WHERE source_key = 'google'").fetchall():
        r = g["google_183" if f == paths["google_183"] else "google_185"][n]
        text = json.dumps([r[c] for c in ("latitude", "longitude", "area_in_meters", "confidence", "geometry", "full_plus_code")],
                          separators=(",", ":"))
        assert h == _sha(text)
    m = {paths[k]: dict(_raw_lines(fxr["raw"] / paths[k])) for k in ("ms_102", "ms_202")}
    for f, n, h in qr.execute("SELECT source_file, locator_value, record_sha256 FROM occ WHERE source_key = 'microsoft'").fetchall():
        assert h == _sha(m[f][n])
    # every footprint and rejected record has exactly one primary occurrence, and every occurrence a record
    assert qr.execute("SELECT count(*) FROM (SELECT footprint_id AS k FROM fp UNION ALL SELECT record_key FROM rej) r "
                      "WHERE (SELECT count(*) FROM occ o WHERE o.record_key = r.k AND o.occurrence_role = 'primary') <> 1"
                      ).fetchone()[0] == 0
    assert qr.execute("SELECT count(*) FROM occ WHERE record_disposition <> 'outside_processing_extent' AND record_key NOT IN "
                      "(SELECT footprint_id FROM fp UNION ALL SELECT record_key FROM rej)").fetchone()[0] == 0
    # occurrence keys are unique; their file checksums are the raw files' own
    assert qr.execute("SELECT count(*) - count(DISTINCT occurrence_key) FROM occ").fetchone()[0] == 0
    for f, s in qr.execute("SELECT DISTINCT source_file, source_file_sha256 FROM occ").fetchall():
        assert s == raw.sha256_file(fxr["raw"] / f)
    # every OSM element staged is one occurrence with its element locator
    assert qr.execute("SELECT count(*) FROM occ WHERE source_key = 'osm' AND source_locator <> 'osm_element:' || source_native_id"
                      ).fetchone()[0] == 0


def test_r1_no_attribute_difference_is_lost_silently(qr):
    # For every record and every compared attribute: the occurrences disagree ⇔ the attribute is named as a conflict.
    # Where they agree, the footprint carries exactly that value; where they disagree, it carries NULL.
    from PE.twin.inventory.ingest import OCC_ATTRIBUTES
    carried = ("source_confidence", "source_area_m2", "source_height_m")
    occ = {}
    for row in qr.execute(f"SELECT record_key, {', '.join(OCC_ATTRIBUTES)} FROM occ WHERE source_key <> 'osm' "
                          "AND record_disposition <> 'outside_processing_extent'").fetchall():
        occ.setdefault(row[0], []).append(dict(zip(OCC_ATTRIBUTES, row[1:])))
    fp = {r[0]: (r[1], dict(zip(carried, r[2:]))) for r in qr.execute(
        f"SELECT footprint_id, source_attribute_conflicts, {', '.join(carried)} FROM fp WHERE source_key <> 'osm'").fetchall()}
    rej = dict(qr.execute("SELECT record_key, source_attribute_conflicts FROM rej WHERE source_key <> 'osm'").fetchall())
    assert set(occ) == set(fp) | set(rej)
    checked, losses = 0, []
    for key, vals in occ.items():
        conflicts = fp[key][0] if key in fp else rej[key]
        for attr in OCC_ATTRIBUTES:
            distinct = {v[attr] for v in vals}
            checked += 1
            if (len(distinct) > 1) != (attr in conflicts):
                losses.append((key, attr, distinct, conflicts))
            if key in fp and attr in carried:
                expect = next(iter(distinct)) if len(distinct) == 1 else None
                if fp[key][1][attr] != expect:
                    losses.append((key, attr, distinct, fp[key][1][attr]))
    assert checked > 200 and losses == []
    assert qr.execute("SELECT count(*) FROM fp WHERE len(source_attribute_conflicts) > 0").fetchone()[0] == 4


def test_r1_source_accounting_of_the_remediation_fixture_has_no_discrepancy(fxr):
    acc = _report(fxr, "source-accounting")
    by = {r["source_key"]: r for r in acc["by_source"]}
    keys = ("rows_read", "outside_processing_extent", "exact_duplicate_in_source", "variant_of_footprint_in_source",
            "excluded_with_reason", "included", "unaccounted")
    assert {k: tuple(r[x] for x in keys) for k, r in by.items()} == {
        "google": (32, 2, 3, 2, 3, 22, 0), "microsoft": (22, 1, 2, 2, 2, 15, 0), "osm": (21, 1, 0, 0, 11, 9, 0)}
    assert all(r["unaccounted"] == 0 and r["occurrence_reconciliation"]["status"] == "PASS" for r in acc["by_file"])
    # rows_read per file equals what the fixture wrote (independent of the pipeline)
    info = fxr["info"]
    rr = {r["source_file"]: r["rows_read"] for r in acc["by_file"]}
    assert rr[info["paths"]["google_183"]] == info["google_rows"]["183"] and rr[info["paths"]["google_185"]] == info["google_rows"]["185"]
    assert rr[info["paths"]["ms_102"]] == info["ms_lines"]["300110102"] - 1          # the blank line is not a record
    assert rr[info["paths"]["ms_202"]] == info["ms_lines"]["300111202"]


# ---- R1 / Objective B: role-aware OSM multipolygon assembly ---------------------------------------
def _relation(q, rid):
    return q.execute("SELECT f.geometry_type, ST_NumGeometries(f.geometry), "
                     "list_sum(list_transform(ST_Dump(f.geometry), x -> ST_NumInteriorRings(x.geom))), f.area_m2, f.source_members "
                     "FROM fp f WHERE f.source_native_id = ?", [f"relation/{rid}"]).fetchone()


def test_r1_osm_single_outer_ring_with_one_hole(qr):
    gtype, parts, holes, area, members = _relation(qr, 31)
    assert (gtype, parts, holes) == ("POLYGON", 1, 1) and 370 < area < 380          # 20×20 − 5×5
    assert [(m["type"], m["ref"], m["role"], m["status"]) for m in json.loads(members)] == [
        ("way", 21, "outer", "ok"), ("way", 22, "inner", "ok")]
    assert qr.execute("SELECT assembly_status, n_outer_rings, n_inner_rings, n_holes FROM rel WHERE relation_id = 31").fetchone() == (
        "built", 1, 1, 1)
    tags = json.loads(qr.execute("SELECT source_tags FROM fp WHERE source_native_id = 'relation/31'").fetchone()[0])
    assert tags["type"] == "multipolygon" and tags["building"] == "yes"


def test_r1_osm_multiple_outer_rings_with_a_hole_in_one(qr):
    gtype, parts, holes, area, _ = _relation(qr, 42)
    assert (gtype, parts, holes) == ("MULTIPOLYGON", 2, 1) and 770 < area < 780     # (400 − 25) + 400
    # the hole belongs to the first outer ring (x = 100…120 m), not the second
    lon = F.ORIGIN["nairobi"][0]
    per_part = dict(qr.execute(f"""SELECT ST_XMin(d.geom) < {lon + 125 / F.M_PER_DEG_LON}, ST_NumInteriorRings(d.geom)
                                   FROM (SELECT unnest(ST_Dump(geometry)) AS d FROM fp WHERE source_native_id = 'relation/42')"""
                               ).fetchall())
    assert per_part == {True: 1, False: 0}


def test_r1_osm_multiple_inner_rings_and_an_outer_ring_split_over_two_ways(qr):
    gtype, parts, holes, area, _ = _relation(qr, 43)
    assert (gtype, parts, holes) == ("POLYGON", 1, 2) and 545 < area < 555          # 600 − 2 × 25
    gtype, parts, holes, area, members = _relation(qr, 44)
    assert (gtype, parts, holes) == ("POLYGON", 1, 1) and 370 < area < 380          # two open ways joined into one ring
    assert [m["ref"] for m in json.loads(members)] == [442, 441, 443]
    assert qr.execute("SELECT count(*) FROM fp WHERE source_native_id IN ('relation/42', 'relation/43', 'relation/44') "
                      "AND (NOT ST_IsValid(geometry) OR status <> 'included')").fetchone()[0] == 0


def test_r1_osm_incomplete_relation_members_and_missing_nodes_are_detected(qr):
    got = dict(qr.execute("SELECT source_native_id, exclusion_reason FROM rej WHERE source_native_id IN "
                          "('relation/45', 'relation/46')").fetchall())
    assert got == {"relation/45": "osm_missing_nodes", "relation/46": "osm_relation_member_missing"}
    m = {r[0]: r[1:] for r in qr.execute("SELECT member_element, member_status, way_node_refs, way_nodes_found, way_in_extract "
                                         "FROM relm WHERE relation_id IN (45, 46)").fetchall()}
    assert m["way/451"][0] == "member_way_missing_nodes" and m["way/451"][2] < m["way/451"][1]
    assert m["way/452"][0] == "ok"
    assert m["way/99999"] == ("member_way_missing_from_extract", None, None, False)
    assert qr.execute("SELECT count(*) FROM fp WHERE source_native_id IN ('relation/45', 'relation/46')").fetchone()[0] == 0


def test_r1_osm_unsupported_relation_roles_and_member_types_are_excluded_explicitly(qr):
    got = dict(qr.execute("SELECT source_native_id, exclusion_reason FROM rej WHERE source_native_id IN "
                          "('relation/32', 'relation/47', 'relation/48', 'relation/49')").fetchall())
    assert got == {"relation/32": "osm_relation_type_unsupported", "relation/47": "osm_relation_member_role_unsupported",
                   "relation/48": "osm_relation_member_role_unsupported", "relation/49": "osm_relation_member_type_unsupported"}
    m = {r[0]: r[1:] for r in qr.execute("SELECT relation_id || ':' || member_element, member_role, member_status, member_type "
                                         "FROM relm WHERE relation_id IN (47, 48, 49)").fetchall()}
    assert m["47:way/472"] == ("outline", "member_role_unsupported", "way")       # the role as written is preserved
    assert m["48:way/482"] == (None, "member_role_unsupported", "way")            # an empty role is not guessed to be 'outer'
    assert [v for k, v in m.items() if k.startswith("49:node/")] == [("label", "member_type_unsupported", "node")]
    # the excluded relation keeps its members on the rejected record
    members = json.loads(qr.execute("SELECT source_members FROM rej WHERE source_native_id = 'relation/47'").fetchone()[0])
    assert [(x["ref"], x["role"]) for x in members] == [(471, "outer"), (472, "outline")]


def test_r1_osm_unbuildable_relations_are_reported_never_guessed(fxr, qr):
    got = dict(qr.execute("SELECT source_native_id, exclusion_reason FROM rej WHERE source_native_id IN "
                          "('relation/50', 'relation/51', 'relation/52')").fetchall())
    # R2: relation 51 is still refused, now with the specific reason (R1 reported it as osm_relation_geometry_invalid)
    assert got == {"relation/50": "osm_relation_inner_ring_outside_outer", "relation/51": "osm_relation_outer_rings_overlap",
                   "relation/52": "osm_relation_ring_not_closed"}
    # relation 51 (a small ring tagged 'outer' inside a big one): an assembly that drops roles (even-odd ST_BuildArea)
    # silently makes a hole; the role-aware assembly refuses instead
    a, b = (F.wkt(F.rect("nairobi", x, 600 + d, s, s)).replace("POLYGON((", "LINESTRING(").replace("))", ")")
            for x, d, s in ((1000, 0, 20), (1005, 5, 5)))
    holes = qr.execute(f"SELECT ST_NumInteriorRings(ST_BuildArea(ST_Collect([ST_GeomFromText('{a}'), ST_GeomFromText('{b}')])))"
                       ).fetchone()[0]
    assert holes == 1
    assert qr.execute("SELECT count(*) FROM fp WHERE source_native_id = 'relation/51'").fetchone()[0] == 0
    rep = _report(fxr, "geometry-validation")["osm_relations"]
    unbuildable = {r["relation_id"]: r["assembly_status"] for r in rep["unbuildable"]}
    assert set(unbuildable) == {32, 45, 46, 47, 48, 49, 50, 51, 52}
    assert sum(r["relations"] for r in rep["by_status"] if r["assembly_status"] == "built") == 4
    assert set(rep["exclusion_reasons"]) >= set(unbuildable.values())


def test_r1_osm_element_accounting_reconciles_with_the_written_extract(fxr, qr):
    info = fxr["info"]
    ways = [w for w in info["osm_ways"] if w[1].get("building") not in (None, "no")]
    rels = [r for r in info["osm_relations"] if r[1].get("building") not in (None, "no")]
    state = json.loads((fxr["run"] / "state.json").read_text())
    recon = state["stages"]["ingest:osm"]["result"]["reconciliation"]
    assert recon["status"] == "PASS"
    assert (recon["building_ways_in_pbf"], recon["building_relations_in_pbf"]) == (len(ways), len(rels))
    assert recon["member_rows_classified"] == sum(len(r[2]) for r in rels)          # every relation here is near the extent
    osm = [r for r in _report(fxr, "source-accounting")["by_source"] if r["source_key"] == "osm"][0]
    assert osm["rows_read"] == len(ways) + len(rels)
    assert qr.execute("SELECT count(*) FROM rel").fetchone()[0] == len(rels)
    assert qr.execute("SELECT count(*) FROM relm").fetchone()[0] == sum(len(r[2]) for r in rels)


# ---- R1 / Objective C: reference-aware quality measurement ----------------------------------------
def _cell_xy(x, y, county="nairobi"):
    lon, lat = F.ORIGIN[county]
    return _cell(lon + x / F.M_PER_DEG_LON, lat + y / F.M_PER_DEG_LAT)


def _assess_r(fxr, tmp_path, cells, buildings, name="ref"):
    cl = [{"h3_r9": c, "county": "nairobi", "stratum": _frame_stratum(fxr["run"], c, "nairobi")} for c in cells]
    ref = F.write_reference(tmp_path / name, cl, buildings)
    rep = json.loads((quality.assess(fxr["run"], ref, tmp_path / f"qa-{name}") / "quality-assessment.json").read_text())
    assert rep["decision"]["status"] == "NOT_VERIFIED" and not rep["problems"]          # an artificial fixture, never PASS/FAIL
    st = cl[0]["stratum"]
    return rep, [m for m in rep["measured_groups"] if (m["county"], m["stratum"]) == ("nairobi", st)][0]


def test_r1_overlapping_candidates_of_two_different_reference_buildings_are_not_duplicates(fxr, qr, tmp_path):
    # the two candidates overlap with IoU 0.6 (the pre-R1 definition counted that as one duplicate pair) …
    iou, dup = qr.execute("SELECT iou, likely_duplicate FROM pair p JOIN fp a ON a.footprint_id = p.a_footprint_id "
                          "JOIN fp b ON b.footprint_id = p.b_footprint_id "
                          "WHERE a.source_native_id IN ('6GCRPR00+QOVA', '6GCRPR00+QOVB') "
                          "AND b.source_native_id IN ('6GCRPR00+QOVA', '6GCRPR00+QOVB')").fetchone()
    assert iou == pytest.approx(0.6, abs=1e-3) and dup is True
    # … but each is the match of a DIFFERENT reference building
    cell = _cell_xy(10, 1005)
    rep, g = _assess_r(fxr, tmp_path, [cell], [{"id": "R1", "h3_r9": cell, "ring": F.rect("nairobi", 0, 1000, 10, 10)},
                                               {"id": "R2", "h3_r9": cell, "ring": F.rect("nairobi", 10, 1000, 10, 10)}])
    assert g["counts"]["duplicate_pairs"] == 0 and g["values"]["duplicate_rate"] == 0
    assert g["counts"]["overlapping_pairs_without_shared_reference"] == 1          # reported, not counted
    assert g["counts"]["candidates_matched"] == 2 and g["counts"]["reference_matched"] == 2
    assert {m["reference_building_id"] for m in rep["one_to_one_matches"]} == {"R1", "R2"}
    assert len({m["candidate_id"] for m in rep["one_to_one_matches"]}) == 2


def test_r1_candidates_competing_for_one_reference_are_one_match_and_one_duplicate(fxr, tmp_path):
    cell = _cell_xy(612, 1005)
    rep, g = _assess_r(fxr, tmp_path, [cell], [{"id": "R3", "h3_r9": cell, "ring": F.rect("nairobi", 602, 1000, 20, 10)}])
    assert g["candidates_in_sampled_cells"] == 2 and g["reference_buildings"] == 1
    c = g["counts"]
    # before R1 both candidates counted as matched (precision 2/2); one reference can be matched only once
    assert c["candidates_match_eligible"] == 2 and c["candidates_matched"] == 1 and c["candidates_eligible_but_not_assigned"] == 1
    assert c["references_with_several_eligible_candidates"] == 1
    assert g["values"]["precision"] == 0.5 and g["values"]["recall"] == 1.0
    # both candidates have IoU 0.818 with R3 and IoU 0.667 with each other: a duplicate pair representing one structure
    assert c["duplicate_pairs"] == 1 and g["values"]["duplicate_rate"] == 0.5
    # exactly one of the two is assigned, and the same one every time (the order is fixed: IoU, distance, ids)
    (match,) = rep["one_to_one_matches"]
    again, _ = _assess_r(fxr, tmp_path, [cell], [{"id": "R3", "h3_r9": cell, "ring": F.rect("nairobi", 602, 1000, 20, 10)}],
                         name="ref-again")
    assert again["one_to_one_matches"] == [match] and match["iou"] == pytest.approx(18 / 22, abs=2e-3)


def test_r1_even_sized_offset_sample_uses_the_conventional_median_and_p90_stays_nearest_rank(fxr, tmp_path):
    cells = sorted({_cell_xy(1205, 1005), _cell_xy(1205, 1105)})
    rep, g = _assess_r(fxr, tmp_path, cells, [
        {"id": "R4", "h3_r9": _cell_xy(1206, 1005), "ring": F.rect("nairobi", 1201, 1000, 10, 10)},     # 1 m offset
        {"id": "R5", "h3_r9": _cell_xy(1208, 1105), "ring": F.rect("nairobi", 1203, 1100, 10, 10)}])    # 3 m offset
    assert g["matched_pairs"] == 2
    v = g["values"]
    assert v["centroid_offset_median_m"] == pytest.approx(2.0, abs=0.03)     # (1 + 3) / 2 — nearest rank would give 1
    assert v["centroid_offset_p90_m"] == pytest.approx(3.0, abs=0.03)        # ⌈0.9 × 2⌉ = 2nd smallest
    assert v["iou_median"] == pytest.approx((90 / 110 + 70 / 130) / 2, abs=3e-3)
    assert "two middle values" in rep["statistics"]["median"] and "nearest rank" in rep["statistics"]["p90"]


def test_r1_statistics_and_one_to_one_assignment_units():
    assert quality.median([1.0, 3.0]) == 2.0 and quality.median([5, 1, 3, 2]) == 2.5 and quality.median([3, 1, 2]) == 2
    assert quality.median([]) is None
    assert quality.nearest_rank([1.0, 3.0], 0.5) == 1.0 and quality.nearest_rank([1.0, 3.0], 0.9) == 3.0     # P90 unchanged
    pairs = [("c1", "r1", 0.9, 1.0), ("c2", "r1", 0.8, 0.5), ("c1", "r2", 0.6, 2.0), ("c3", "r3", 0.7, 1.0),
             ("c4", "r3", 0.7, 1.0), ("c5", "r4", 0.7, 2.0), ("c6", "r4", 0.7, 1.0)]
    got = quality.one_to_one(pairs)
    # R2: c1–r2 and c2–r1 (two matches) replace the R1 greedy result c1–r1 (one match, c2 and r2 left over)
    assert {(c, r) for c, r, _, _ in quality.greedy_one_to_one(pairs)} == {("c1", "r1"), ("c3", "r3"), ("c6", "r4")}
    assert {(c, r) for c, r, _, _ in got} == {("c1", "r2"), ("c2", "r1"), ("c3", "r3"), ("c6", "r4")}
    assert len({c for c, *_ in got}) == len(got) == len({r for _, r, *_ in got})      # no end used twice
    import random
    for seed in range(5):                                                               # input order never matters
        shuffled = pairs[:]
        random.Random(seed).shuffle(shuffled)
        assert quality.one_to_one(shuffled) == got
    assert quality.MATCH_IOU == 0.5 and quality.TARGETS["duplicate_rate"] == ("<=", {"*": 0.01})   # thresholds unchanged


# ---- R1 / Objective D: reference cells validated against the frame's county AND stratum ------------
def _cells_csv(tmp_path, rows):
    import csv
    p = tmp_path / "cells.csv"
    with open(p, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=quality.CELL_COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow({"review_status": "complete", "reviewer_a": "a", "reviewer_b": "b", "disagreements": "0",
                        "adjudicator": "", **r})
    return p


def test_r1_reference_cells_are_checked_against_frame_county_stratum_and_eligibility(tmp_path):
    frame = quality.load_frame([
        {"h3_r9": "89aaaaaaaaaffff", "county_key": "nairobi", "stratum_provisional": "rural", "centre_in_baseline": True},
        {"h3_r9": "89bbbbbbbbbffff", "county_key": "nairobi", "stratum_provisional": "rural", "centre_in_baseline": False}])
    cases = {
        "correct": ({"h3_r9": "89aaaaaaaaaffff", "county": "nairobi", "stratum": "rural"}, "usable", None),
        "wrong stratum": ({"h3_r9": "89aaaaaaaaaffff", "county": "nairobi", "stratum": "urban"}, "problem", "stratum mismatch"),
        "wrong county": ({"h3_r9": "89aaaaaaaaaffff", "county": "nakuru", "stratum": "rural"}, "problem", "county mismatch"),
        "unknown cell": ({"h3_r9": "89ccccccccc0fff", "county": "nairobi", "stratum": "rural"}, "unusable", "sampling frame"),
        "ineligible": ({"h3_r9": "89bbbbbbbbbffff", "county": "nairobi", "stratum": "rural"}, "unusable", "not eligible"),
    }
    for name, (row, outcome, needle) in cases.items():
        usable, unusable, problems = quality.read_cells(_cells_csv(tmp_path, [row]), frame)
        got = "usable" if usable else "unusable" if unusable else "problem" if problems else None
        assert got == outcome, name
        if needle:
            assert needle in (" ".join(problems) + " ".join(u["reason"] for u in unusable)), name
        assert not (usable and (unusable or problems)), name        # a mislabelled cell is never silently re-labelled


def test_r1_stratum_mismatch_blocks_the_reference_contract(fx, tmp_path, nakuru_cell):
    assert _frame_stratum(fx["run"], nakuru_cell, "nakuru") == "rural"
    rep = _assess(fx, tmp_path, [{"h3_r9": nakuru_cell, "county": "nakuru", "stratum": "urban"}],
                  [{"id": "R1", "h3_r9": nakuru_cell, "ring": F.rect("nakuru", 0, 0, 10, 10)}])
    assert rep["decision"]["status"] == "BLOCKED" and "stratum mismatch" in " ".join(rep["problems"])
    assert {r["status"] for r in rep["results"]} == {"BLOCKED"} and all(r["value"] is None for r in rep["results"])


def test_r1_county_mismatch_blocks_the_reference_contract(fx, tmp_path, nakuru_cell):
    rep = _assess(fx, tmp_path, [{"h3_r9": nakuru_cell, "county": "nairobi", "stratum": "rural"}],
                  [{"id": "R1", "h3_r9": nakuru_cell, "ring": F.rect("nakuru", 0, 0, 10, 10)}])
    assert rep["decision"]["status"] == "BLOCKED" and "county mismatch" in " ".join(rep["problems"])
    assert "nakuru" in " ".join(rep["problems"])


def test_r1_unknown_and_ineligible_cells_are_reported_and_not_measured(fx, tmp_path, nakuru_cell):
    xonly = _cell(36.82305, -1.28995)                          # the crosscheck-only footprint's cell
    fr = duckdb.connect().execute(f"SELECT county_key, centre_in_baseline FROM read_parquet('{fx['run']}/reference/"
                                  "h3_r9_frame.parquet') WHERE h3_r9 = ?", [xonly]).fetchall()
    assert fr == [("nairobi", False)]                          # in the frame, centre outside the baseline polygon
    rep = _assess(fx, tmp_path, [{"h3_r9": nakuru_cell, "county": "nakuru", "stratum": "rural"},
                                 {"h3_r9": xonly, "county": "nairobi", "stratum": _frame_stratum(fx["run"], xonly, "nairobi")},
                                 {"h3_r9": "8928308280fffff", "county": "mombasa", "stratum": "rural"}],
                  [{"id": "R1", "h3_r9": nakuru_cell, "ring": F.rect("nakuru", 0, 0, 10, 10)}])
    assert rep["decision"]["status"] == "NOT_VERIFIED" and not rep["problems"]
    reasons = {c["h3_r9"]: c["reason"] for c in rep["unusable_cells"]}
    assert "not eligible" in reasons[xonly] and "sampling frame" in reasons["8928308280fffff"]
    assert {m["county"] for m in rep["measured_groups"]} == {"nakuru", "all"}


# ---- R1 / Objective E: shared-origin diagnostic ---------------------------------------------------
def test_r1_near_identical_cross_source_footprints_are_reported_as_suspected_shared_origin(qr):
    rows = qr.execute("SELECT a_source_key, b_source_key, a_source_native_id, iou, hausdorff_m, identical_normalised_geometry, "
                      "relationship, threshold_status, interpretation, a_source_locator, b_source_locator FROM so "
                      "ORDER BY a_source_native_id").fetchall()
    by = {r[2]: r for r in rows}
    near = by["6GCRPR00+SOR1"]                                  # 5 cm apart
    assert near[:2] == ("google", "microsoft") and 0.98 <= near[3] < 1 and near[4] <= 0.5 and near[5] is False
    ident = by["6GCRPR00+A0AA"]                                 # baseline Google GA and OSM way 11: the same polygon
    assert ident[:2] == ("google", "osm") and ident[3] == 1.0 and ident[5] is True and ident[10] == "osm_element:way/11"
    assert all(r[6] == "suspected_shared_origin" and r[7] == "PROPOSED" for r in rows)
    assert all("does not prove copying" in r[8] for r in rows)
    assert all(r[0] != r[1] for r in rows)                      # cross-source only


def test_r1_similar_but_not_near_identical_control_is_not_flagged(qr):
    band, iou = qr.execute("SELECT p.match_band, p.iou FROM pair p JOIN fp a ON a.footprint_id = p.a_footprint_id "
                           "JOIN fp b ON b.footprint_id = p.b_footprint_id WHERE p.relation = 'cross_source' "
                           "AND '6GCRPR00+SOR2' IN (a.source_native_id, b.source_native_id)").fetchone()
    assert band == "likely_same" and 0.8 < iou < 0.98          # a good cross-source match, but not near-identical
    assert qr.execute("SELECT count(*) FROM so WHERE '6GCRPR00+SOR2' IN (a_source_native_id, b_source_native_id)").fetchone()[0] == 0
    corr = qr.execute("SELECT c.source_corroboration FROM cand c JOIN mem m USING (candidate_id) JOIN fp f USING (footprint_id) "
                      "WHERE f.source_native_id = '6GCRPR00+SOR2'").fetchone()[0]
    assert corr == "multi_source_no_shared_origin_signal"


def test_r1_shared_origin_never_merges_deletes_or_regroups_and_cliques_are_unchanged(fx, fxr, qr):
    # the flagged pair stays two footprints in one multi-source candidate, now qualified
    st, n, corr, links, req = qr.execute(
        "SELECT c.candidate_status, c.member_count, c.source_corroboration, c.shared_origin_links, c.review_required "
        "FROM cand c JOIN mem m USING (candidate_id) JOIN fp f USING (footprint_id) WHERE f.source_native_id = '6GCRPR00+SOR1'"
    ).fetchone()
    assert (st, n, corr, links, req) == ("multi_source_consistent", 2, "multi_source_qualified_suspected_shared_origin", 1, False)
    assert qr.execute("SELECT count(*) FROM so s WHERE NOT EXISTS (SELECT 1 FROM fp WHERE footprint_id = s.a_footprint_id "
                      "AND status = 'included') OR NOT EXISTS (SELECT 1 FROM fp WHERE footprint_id = s.b_footprint_id "
                      "AND status = 'included')").fetchone()[0] == 0
    # full-clique regression: the baseline footprints are grouped exactly as in the baseline run
    def groups(run):
        con = duckdb.connect()
        return {frozenset(r[0]) for r in con.execute(
            f"SELECT list(footprint_id) FROM read_parquet('{run}/inventory/candidate_members/*.parquet') GROUP BY candidate_id"
        ).fetchall()}
    base = groups(fx["run"])
    base_ids = set().union(*base)
    assert {g for g in groups(fxr["run"]) if g & base_ids} == base
    statuses = lambda run: sorted(r[0] for r in duckdb.connect().execute(   # noqa: E731
        f"SELECT candidate_status FROM read_parquet('{run}/inventory/building_candidates/*.parquet') "
        f"WHERE candidate_status IN ('ambiguous', 'within_source_duplicate')").fetchall())
    assert statuses(fx["run"]) == ["ambiguous", "within_source_duplicate"]


def test_r1_shared_origin_threshold_is_configurable_and_labelled_proposed(fxr):
    p = fxr["manifest"]["parameters"]
    assert (p["shared_origin_min_iou"], p["shared_origin_max_hausdorff_m"]) == (0.98, 0.5)
    rs = fxr["manifest"]["match_ruleset"]["suspected_shared_origin"]
    assert rs["threshold_status"].startswith("PROPOSED") and "not a matching or quality threshold" in rs["threshold_status"]
    diag = _report(fxr, "matching-diagnostics")["shared_origin_diagnostic"]
    assert "PROPOSED" in diag["status"] and sum(r["pairs"] for r in diag["rows"]) == 4
    # the match thresholds are untouched by the diagnostic
    assert (p["match_iou"], p["match_centroid_m"], p["band_likely_same"]) == (0.5, 3.0, 0.85)
    stricter = pipeline.Run(_cfg(fxr["raw"], fxr["base"] / "out-strict", fxr["info"],
                                 params=Params(shared_origin_min_iou=0.995))).execute()
    m = json.loads((stricter / "run-manifest.json").read_text())
    assert m["processing_run_id"] != fxr["manifest"]["processing_run_id"]
    got = {r[0] for r in duckdb.connect().execute(f"SELECT a_source_native_id FROM read_parquet('{stricter}/diagnostics/"
                                                  "shared_origin_pairs.parquet')").fetchall()}
    assert "6GCRPR00+SOR1" not in got and "6GCRPR00+A0AA" in got          # IoU 0.990 < 0.995; identical still flagged
    # footprints and candidate groupings are the same with either threshold: the diagnostic changes nothing else
    def content(run):
        con = duckdb.connect()
        fps = con.execute(f"SELECT list(footprint_id ORDER BY footprint_id) FROM read_parquet('{run}/inventory/source_footprints/"
                          "*/*.parquet')").fetchone()[0]
        groups = {frozenset(r[0]) for r in con.execute(f"SELECT list(footprint_id) FROM read_parquet('{run}/inventory/"
                                                       "candidate_members/*.parquet') GROUP BY candidate_id").fetchall()}
        status = sorted(con.execute(f"SELECT candidate_status, review_required FROM read_parquet('{run}/inventory/"
                                    "building_candidates/*.parquet')").fetchall())
        return fps, groups, status
    assert content(fxr["run"]) == content(stricter)


def test_r1_raw_inputs_of_the_remediation_runs_are_unchanged(fxr):
    assert raw.diff_snapshots(fxr["snapshot"], raw.snapshot(fxr["raw"])) == []
    assert fxr["manifest"]["raw_directory_unchanged"]["status"] == "PASS"


# =================================================================================================
# M4 remediation R2 — exact maximum-cardinality reference matching; OSM ring topology and area conservation
# =================================================================================================
# ---- R2 / Objective A: matching ---------------------------------------------------------------------
COUNTEREXAMPLE = [("C1", "R1", 0.95, 1.0), ("C1", "R2", 0.90, 2.0), ("C2", "R1", 0.94, 1.5)]


def _ids(pairs):
    return sorted((c, r) for c, r, *_ in pairs)


def _brute_force(pairs):
    """Independent reference: enumerate EVERY one-to-one assignment and keep the best under the documented
    lexicographic objectives (cardinality ↓, Σ IoU quanta ↓, Σ distance quanta ↑, identifier vector ↑)."""
    edge = {(str(c), str(r)): (round(i * 1e9), round(d * 1e6)) for c, r, i, d in pairs}
    cands = sorted({c for c, _ in edge})
    best = [None, None]

    def walk(k, used, cur):
        if k == len(cands):
            sel = [(c, r) for c, r in zip(cands, cur) if r is not None]
            key = (-len(sel), -sum(edge[e][0] for e in sel), sum(edge[e][1] for e in sel),
                   tuple((0, r) if r is not None else (1, "") for r in cur))
            if best[0] is None or key < best[0]:
                best[:] = [key, sel]
            return
        for r in sorted(r for c, r in edge if c == cands[k] and r not in used):
            walk(k + 1, used | {r}, cur + [r])
        walk(k + 1, used, cur + [None])
    walk(0, frozenset(), [])
    return sorted(best[1] or [])


def test_r2_matching_resolves_the_greedy_counterexample_with_two_matches():
    assert _ids(quality.greedy_one_to_one(COUNTEREXAMPLE)) == [("C1", "R1")]                 # the R1 shortfall
    got, summary = assignment.solve(COUNTEREXAMPLE)
    assert _ids(got) == [("C1", "R2"), ("C2", "R1")] == _ids(quality.one_to_one(COUNTEREXAMPLE))
    assert got == [("C1", "R2", 0.90, 2.0), ("C2", "R1", 0.94, 1.5)]                         # the caller's own values
    assert summary["selected_pairs"] == 2 and summary["eligible_pairs"] == 3 and summary["connected_components"] == 1
    assert summary["total_iou_quanta"] == 1_840_000_000 and summary["total_centroid_distance_quanta"] == 3_500_000
    assert _ids(got) == _brute_force(COUNTEREXAMPLE)


def test_r2_matching_cardinality_takes_priority_over_a_locally_higher_iou_pair():
    # the single best pair (c1–r1, 0.99) blocks both others; two matches of 0.51 each must win over it
    pairs = [("c1", "r1", 0.99, 0.1), ("c1", "r2", 0.51, 4.0), ("c2", "r1", 0.51, 4.0)]
    assert _ids(quality.one_to_one(pairs)) == [("c1", "r2"), ("c2", "r1")]
    # a chain c1–r1–c2–r2–c3–r3 whose strongest links are the two that leave an end over
    chain = [("c1", "r1", 0.6, 1.0), ("c2", "r1", 0.95, 1.0), ("c2", "r2", 0.6, 1.0), ("c3", "r2", 0.95, 1.0), ("c3", "r3", 0.6, 1.0)]
    assert len(quality.greedy_one_to_one(chain)) == 2
    assert _ids(quality.one_to_one(chain)) == [("c1", "r1"), ("c2", "r2"), ("c3", "r3")]


def test_r2_matching_maximises_total_iou_among_maximum_cardinality_assignments():
    # two perfect assignments exist: {c1–r1, c2–r2} = 0.90 + 0.60 and {c1–r2, c2–r1} = 0.80 + 0.80
    pairs = [("c1", "r1", 0.90, 1.0), ("c1", "r2", 0.80, 1.0), ("c2", "r1", 0.80, 1.0), ("c2", "r2", 0.60, 1.0)]
    assert _ids(quality.greedy_one_to_one(pairs)) == [("c1", "r1"), ("c2", "r2")]            # same cardinality, lower total
    got, summary = assignment.solve(pairs)
    assert _ids(got) == [("c1", "r2"), ("c2", "r1")] and summary["total_iou_quanta"] == 1_600_000_000
    # a higher total is never bought with a lost match: 3 matches of 0.5 beat 2 matches of 1.0
    pairs = [("a", "x", 1.0, 0.0), ("b", "y", 1.0, 0.0), ("a", "y", 0.5, 0.0), ("b", "z", 0.5, 0.0), ("c", "x", 0.5, 0.0)]
    assert _ids(quality.one_to_one(pairs)) == [("a", "y"), ("b", "z"), ("c", "x")]


def test_r2_matching_centroid_distance_breaks_equal_total_iou():
    # both perfect assignments total IoU 1.5; distances 1 + 1 = 2 against 0.4 + 2.5 = 2.9
    pairs = [("c1", "r1", 0.8, 1.0), ("c2", "r2", 0.7, 1.0), ("c1", "r2", 0.7, 0.4), ("c2", "r1", 0.8, 2.5)]
    got, summary = assignment.solve(pairs)
    assert _ids(got) == [("c1", "r1"), ("c2", "r2")] and summary["total_centroid_distance_quanta"] == 2_000_000
    # distance never outranks IoU: a far pair with a higher IoU total still wins
    pairs = [("c1", "r1", 0.8, 9.0), ("c1", "r2", 0.7999, 0.0)]
    assert _ids(quality.one_to_one(pairs)) == [("c1", "r1")]
    # … and one reference with two candidates of equal IoU goes to the nearer one
    assert _ids(quality.one_to_one([("c5", "r4", 0.7, 2.0), ("c6", "r4", 0.7, 1.0)])) == [("c6", "r4")]


def test_r2_matching_identifiers_are_the_final_stable_tie_break():
    eq = lambda *ids: [(c, r, 0.75, 1.5) for c, r in ids]                                    # noqa: E731
    # complete 2 × 2, everything equal: the first candidate takes the lower reference id
    assert _ids(quality.one_to_one(eq(("c1", "r1"), ("c1", "r2"), ("c2", "r1"), ("c2", "r2")))) == [("c1", "r1"), ("c2", "r2")]
    # one reference, two equal candidates: being matched beats being unmatched for the FIRST candidate
    assert _ids(quality.one_to_one(eq(("c2", "r1"), ("c1", "r1")))) == [("c1", "r1")]
    # one candidate, two equal references: the lower reference id
    assert _ids(quality.one_to_one(eq(("c1", "r2"), ("c1", "r1")))) == [("c1", "r1")]
    # identifiers are compared as strings (as R1 did): 'c10' sorts before 'c9'
    assert _ids(quality.one_to_one(eq(("c9", "r1"), ("c10", "r1")))) == [("c10", "r1")]
    # complete 4 × 4 with all values equal → the identity assignment, whatever the input order
    full = eq(*[(f"c{i}", f"r{j}") for i in range(4) for j in range(4)])
    for seed in range(10):
        shuffled = full[:]
        random.Random(seed).shuffle(shuffled)
        assert _ids(quality.one_to_one(shuffled)) == [(f"c{i}", f"r{i}") for i in range(4)]
    # a three-way tie in a cycle-free component: c1 gets r1 only if that keeps the cardinality
    assert _ids(quality.one_to_one(eq(("c1", "r1"), ("c2", "r1"), ("c2", "r2")))) == [("c1", "r1"), ("c2", "r2")]
    assert _ids(quality.one_to_one(eq(("c1", "r1"), ("c1", "r2"), ("c2", "r1")))) == [("c1", "r2"), ("c2", "r1")]


def test_r2_matching_is_exact_on_random_graphs_one_to_one_and_order_independent():
    rng = random.Random(20261126)
    for trial in range(400):
        nc, nr = rng.randint(1, 6), rng.randint(1, 6)
        density, mode = rng.choice([0.25, 0.5, 0.8, 1.0]), rng.choice(["continuous", "coarse", "all_equal"])
        pairs = []
        for c in range(nc):
            for r in range(nr):
                if rng.random() < density:
                    iou, cd = {"continuous": (rng.uniform(0.5, 1.0), rng.uniform(0.0, 5.0)),
                               "coarse": (rng.choice([0.5, 0.6, 0.7, 0.8]), rng.choice([1.0, 2.0])),
                               "all_equal": (0.7, 1.0)}[mode]
                    pairs.append((f"c{c}", f"r{r}", iou, cd))
        got = quality.one_to_one(pairs)
        assert _ids(got) == _brute_force(pairs), pairs                                         # all four objectives, exactly
        assert len({c for c, *_ in got}) == len(got) == len({r for _, r, *_ in got})           # no end used twice
        assert set(got) <= set(pairs)                                                          # only eligible pairs, unaltered
        assert len(got) >= len(quality.greedy_one_to_one(pairs))                               # never fewer than greedy
        for _ in range(3):                                                                     # reordered and repeated input
            shuffled = pairs[:]
            rng.shuffle(shuffled)
            assert quality.one_to_one(shuffled) == got
        assert quality.one_to_one(pairs) == got


def test_r2_matching_empty_isolated_and_disconnected_graphs():
    got, summary = assignment.solve([])
    assert got == [] == quality.one_to_one([])
    assert (summary["eligible_pairs"], summary["connected_components"], summary["selected_pairs"], summary["total_iou_quanta"],
            summary["largest_component"]["eligible_pairs"]) == (0, 0, 0, 0, 0)
    assert quality.one_to_one([("c", "r", 0.5, 0.0)]) == [("c", "r", 0.5, 0.0)]
    # five components: an isolated pair, a star on a reference, a star on a candidate, the counterexample, a 2 × 2
    pairs = ([("i1", "j1", 0.7, 1.0)] + [(f"s{k}", "hub", 0.6 + k / 100, 1.0) for k in range(4)]
             + [("fan", f"t{k}", 0.6 + k / 100, 1.0) for k in range(3)]
             + [(f"x{c}", f"y{r}", i, d) for c, r, i, d in COUNTEREXAMPLE]
             + [("p1", "q1", 0.9, 1.0), ("p1", "q2", 0.8, 1.0), ("p2", "q1", 0.8, 1.0), ("p2", "q2", 0.6, 1.0)])
    got, summary = assignment.solve(pairs)
    assert _ids(got) == sorted([("i1", "j1"), ("s3", "hub"), ("fan", "t2"), ("xC1", "yR2"), ("xC2", "yR1"), ("p1", "q2"), ("p2", "q1")])
    assert summary["connected_components"] == 5 and summary["contested_components"] == 4
    assert summary["components_by_eligible_pair_count"] == {"1": 1, "3": 2, "4": 2}
    assert summary["largest_component"]["eligible_pairs"] == 4
    assert (summary["candidates_with_an_eligible_pair"], summary["references_with_an_eligible_pair"]) == (10, 9)
    # the optimum of the whole graph is the union of the optima of its components
    assert _ids(got) == _brute_force(pairs)
    # a candidate id and a reference id may be the same string without being the same node
    assert _ids(quality.one_to_one([("a", "a", 0.9, 1.0), ("b", "a", 0.8, 1.0), ("a", "b", 0.7, 1.0)])) == [("a", "b"), ("b", "a")]


def test_r2_matching_dense_contested_component_reaches_the_perfect_assignment():
    n = 24
    rng = random.Random(5)
    perm = list(range(n))
    rng.shuffle(perm)
    # complete n × n; the planted pairs (c_i, r_perm[i]) have IoU 0.9, every other pair 0.6 → the planted
    # assignment is the unique maximum: n · 0.9 against at most (n − 2) · 0.9 + 2 · 0.6 for any other
    pairs = [(f"c{i:02d}", f"r{j:02d}", 0.9 if perm[i] == j else 0.6, 1.0) for i in range(n) for j in range(n)]
    rng.shuffle(pairs)
    got, summary = assignment.solve(pairs)
    assert _ids(got) == [(f"c{i:02d}", f"r{perm[i]:02d}") for i in range(n)]
    assert summary["selected_pairs"] == n and summary["total_iou_quanta"] == n * 900_000_000
    assert summary["largest_component"] == {"eligible_pairs": n * n, "candidates": n, "references": n}


def test_r2_matching_numeric_policy_quantisation_ties_and_input_validation():
    assert (assignment.IOU_QUANTUM, assignment.DISTANCE_QUANTUM_M) == (1e-9, 1e-6)
    # IoU differences below 1e-9 are a tie (decided by distance), at or above it they decide
    below = [("c1", "r1", 0.9000000001, 2.0), ("c2", "r1", 0.9000000004, 1.0)]
    assert _ids(quality.one_to_one(below)) == [("c2", "r1")]
    assert _ids(quality.one_to_one([("c1", "r1", 0.9000000001, 2.0), ("c2", "r1", 0.9000000004, 2.0)])) == [("c1", "r1")]
    assert _ids(quality.one_to_one([("c1", "r1", 0.900000001, 1.0), ("c2", "r1", 0.900000003, 2.0)])) == [("c2", "r1")]
    # distance differences below 1e-6 m are a tie (decided by identifiers)
    assert _ids(quality.one_to_one([("c2", "r1", 0.9, 1.0000001), ("c1", "r1", 0.9, 1.0000004)])) == [("c1", "r1")]
    # floating-point sums cannot flip a comparison: 0.1 + 0.2 and 0.3 are the SAME total (float sums differ)
    assert 0.1 + 0.2 != 0.3
    pairs = [("c1", "r1", 0.6, 0.1), ("c2", "r2", 0.6, 0.2), ("c1", "r2", 0.6, 0.3), ("c2", "r1", 0.6, 0.0)]
    assert _ids(quality.one_to_one(pairs)) == [("c1", "r1"), ("c2", "r2")]                    # equal totals → identifiers
    # the same pair listed twice with the same measurements is one edge; with different ones it is an error
    assert quality.one_to_one([("c", "r", 0.8, 1.0), ("c", "r", 0.8, 1.0)]) == [("c", "r", 0.8, 1.0)]
    for bad in ([("c", "r", 0.8, 1.0), ("c", "r", 0.7, 1.0)], [("c", "r", float("nan"), 1.0)], [("c", "r", 0.8, float("inf"))],
                [("c", "r", 0.8, -1.0)], [("c", "r", None, 1.0)]):
        with pytest.raises(ValueError):
            quality.one_to_one(bad)
    # the eligibility threshold and the published strategy
    assert quality.MATCH_IOU == 0.5 and quality.MATCHING_STRATEGY["id"] == assignment.STRATEGY_ID
    assert [o[0] for o in quality.MATCHING_STRATEGY["objectives_in_order"]] == ["1", "2", "3", "4"]
    assert "maximum cardinality" in quality.MATCHING_STRATEGY["objectives_in_order"][0]


def test_r2_assessment_counts_follow_the_exact_assignment_and_duplicates_stay_eligibility_based(fxr, tmp_path):
    # candidates C2c = x 600…620 and C2d = x 604…624 (both 10 m deep). Reference Ra = 601…621: IoU 19/21 with C2c and
    # 17/23 with C2d. Reference Rb = 596…616: IoU 16/24 with C2c, 12/28 (< 0.5, not eligible) with C2d.
    # Greedy takes C2c–Ra and strands C2d and Rb; the exact assignment is C2c–Rb, C2d–Ra.
    refs = [{"id": "Ra", "ring": F.rect("nairobi", 601, 1000, 20, 10)}, {"id": "Rb", "ring": F.rect("nairobi", 596, 1000, 20, 10)}]
    cells = sorted({_cell_xy(x, 1005) for x in (606, 610, 611, 614)})
    for b, x in zip(refs, (611, 606)):
        b["h3_r9"] = _cell_xy(x, 1005)
    inventory = sorted((fxr["run"] / "inventory").rglob("*.parquet"))
    before = [hashlib.sha256(f.read_bytes()).hexdigest() for f in inventory]
    rep, g = _assess_r(fxr, tmp_path, cells, refs)
    assert rep["schema"] == "pe-m4-quality-assessment/3" and rep["matching_strategy"]["id"] == assignment.STRATEGY_ID
    ms = rep["matching_summary"]
    assert (ms["eligible_pairs"], ms["selected_pairs"], ms["greedy_r1_selected_pairs"], ms["additional_pairs_over_greedy_r1"]) == (3, 2, 1, 1)
    matches = {m["reference_building_id"]: m for m in rep["one_to_one_matches"]}
    assert matches["Ra"]["iou"] == pytest.approx(17 / 23, abs=3e-3) and matches["Rb"]["iou"] == pytest.approx(16 / 24, abs=3e-3)
    assert matches["Ra"]["candidate_id"] != matches["Rb"]["candidate_id"]
    c, v = g["counts"], g["values"]
    assert g["candidates_in_sampled_cells"] == 2 and g["reference_buildings"] == 2 and g["matched_pairs"] == 2
    assert c["candidates_matched"] == 2 and c["reference_matched"] == 2
    assert v["precision"] == 1.0 and v["recall"] == 1.0 and v["false_positive_rate"] == 0.0     # greedy: 0.5 and 0.5
    assert c["candidates_match_eligible"] == 2 and c["candidates_eligible_but_not_assigned"] == 0
    assert c["references_with_several_eligible_candidates"] == 1                                 # Ra: eligibility, not assignment
    # the two candidates still form ONE duplicate pair (IoU ≥ 0.5 with each other and both eligible for Ra) although
    # the assignment gives them different references: duplicate evidence does not come from the assignment
    assert c["duplicate_pairs"] == 1 and v["duplicate_rate"] == 0.5
    # merge error is coverage-based and equally untouched: each candidate holds ≥ 50 % of both (overlapping) references
    assert c["merge_error_candidates"] == 2 and v["merge_error_rate"] == 1.0
    # the statistics are those of the SELECTED pairs: conventional median of two values, nearest-rank P90
    assert v["iou_median"] == pytest.approx((17 / 23 + 16 / 24) / 2, abs=3e-3)
    assert v["centroid_offset_median_m"] == pytest.approx((3.0 + 4.0) / 2, abs=0.05)             # |614 − 611| and |610 − 606|
    assert v["centroid_offset_p90_m"] == pytest.approx(4.0, abs=0.05)
    md = next((tmp_path / "qa-ref").glob("*/quality-assessment.md")).read_text()
    assert "## Matching" in md and "selected one-to-one pairs: 2" in md
    # the assessment changed nothing in the inventory: every exported dataset is byte-identical
    assert inventory and [hashlib.sha256(f.read_bytes()).hexdigest() for f in inventory] == before


# ---- R2 / Objective B: OSM ring topology and area conservation ------------------------------------
@pytest.fixture(scope="module")
def fx2(tmp_path_factory):
    base = tmp_path_factory.mktemp("m4r2")
    info = F.build_raw(base / "raw", F.r2_extra())
    before = raw.snapshot(base / "raw")
    run_dir = pipeline.Run(_cfg(base / "raw", base / "out", info)).execute()
    return {"base": base, "raw": base / "raw", "info": info, "run": run_dir, "snapshot": before,
            "manifest": json.loads((run_dir / "run-manifest.json").read_text())}


@pytest.fixture()
def q2(fx2):
    con = duckdb.connect()
    con.execute("LOAD spatial")
    _views(con, fx2["run"])
    yield con
    con.close()


def _rel_status(q, ids):
    return dict(q.execute(f"SELECT relation_id, assembly_status FROM rel WHERE relation_id IN ({', '.join(map(str, ids))})").fetchall())


def _excluded_with_evidence(q, rid, reason, members):
    """The relation is in rejected_records with the reason and its members (ref, role, status), its occurrence row keeps
    its identity and tags, every member has its status row; it is not a footprint."""
    row = q.execute("SELECT exclusion_reason, source_members, source_locator, raw_excerpt FROM rej WHERE source_native_id = ?",
                    [f"relation/{rid}"]).fetchone()
    assert row is not None and row[0] == reason, (rid, row)
    assert [(m["ref"], m["role"], m["status"]) for m in json.loads(row[1])] == [(ref, role, "ok") for ref, role in members]
    assert row[2] == f"osm_element:relation/{rid}" and f"status={reason}" in row[3]
    assert q.execute("SELECT count(*) FROM fp WHERE source_native_id = ?", [f"relation/{rid}"]).fetchone()[0] == 0
    assert q.execute("SELECT member_ref, member_role FROM relm WHERE relation_id = ? AND member_status = 'ok' ORDER BY member_index",
                     [rid]).fetchall() == members
    (occ,) = q.execute("SELECT source_native_id, source_properties, record_disposition FROM occ WHERE source_locator = ?",
                       [f"osm_element:relation/{rid}"]).fetchall()
    tags = json.loads(occ[1])
    assert occ[0] == f"relation/{rid}" and tags["type"] == "multipolygon" and tags["building"] == "yes"
    assert occ[2] == f"excluded:{reason}"


def test_r2_osm_every_fixture_relation_has_its_expected_outcome(q2):
    exp = F.R2_OSM_EXPECTED
    assert _rel_status(q2, exp) == {rid: status for rid, (status, _) in exp.items()}
    for rid, (status, built) in exp.items():
        if built:
            gtype, parts, holes, area, _ = _relation(q2, rid)
            assert (parts, holes) == built[:2] and area == pytest.approx(built[2], rel=0.01), rid
            assert gtype == ("POLYGON" if parts == 1 else "MULTIPOLYGON")
    assert q2.execute("SELECT count(*) FROM fp WHERE source_native_id LIKE 'relation/%' AND (NOT ST_IsValid(geometry) "
                      "OR ST_IsEmpty(geometry) OR status <> 'included')").fetchone()[0] == 0


def test_r2_osm_island_inside_a_hole_is_built_with_its_nesting_intact(q2):
    # relation 60: outer 40 × 40, inner 20 × 20, and an OUTER 6 × 6 inside that hole — a legitimate island
    assert q2.execute("SELECT assembly_status, n_outer_rings, n_inner_rings, n_polygons, n_holes, geometry_type, area_conserved "
                      "FROM rel WHERE relation_id = 60").fetchone() == ("built", 2, 1, 2, 1, "MULTIPOLYGON", True)
    parts = q2.execute("""SELECT round(ST_Area_Spheroid(ST_FlipCoordinates(d.geom))), ST_NumInteriorRings(d.geom)
                          FROM (SELECT unnest(ST_Dump(geometry)) AS d FROM fp WHERE source_native_id = 'relation/60')
                          ORDER BY 1""").fetchall()
    assert [p[1] for p in parts] == [0, 1] and parts[0][0] == pytest.approx(36, abs=1) and parts[1][0] == pytest.approx(1200, rel=0.01)
    # the island lies inside the hole of the big part, touching nothing
    assert q2.execute("""WITH d AS (SELECT unnest(ST_Dump(geometry)).geom AS g FROM fp WHERE source_native_id = 'relation/60')
                         SELECT ST_Disjoint(a.g, b.g), ST_Within(a.g, ST_MakePolygon(ST_ExteriorRing(b.g)))
                         FROM d a, d b WHERE ST_Area(a.g) < ST_Area(b.g)""").fetchone() == (True, True)
    # relation 61: the island has a hole of its own — the inner ring goes to the SMALLEST outer ring covering it
    per_part = sorted(q2.execute("""SELECT ST_NumInteriorRings(d.geom) FROM (SELECT unnest(ST_Dump(geometry)) AS d FROM fp
                                    WHERE source_native_id = 'relation/61')""").fetchall())
    assert per_part == [(1,), (1,)]
    areas = q2.execute("SELECT outer_rings_area_m2, inner_rings_area_m2, assembled_area_m2 FROM rel WHERE relation_id = 61").fetchone()
    assert areas[0] == pytest.approx(3600 + 400, rel=0.01) and areas[1] == pytest.approx(1600 + 36, rel=0.01)
    assert areas[2] == pytest.approx(areas[0] - areas[1], rel=1e-12)
    # the same 'island' WITHOUT a hole around it (relation 73) is two overlapping outer rings and is refused
    _excluded_with_evidence(q2, 73, "osm_relation_outer_rings_overlap", [(731, "outer"), (732, "outer")])


def test_r2_osm_overlapping_outer_rings_are_refused_with_a_dedicated_reason(q2):
    _excluded_with_evidence(q2, 62, "osm_relation_outer_rings_overlap", [(621, "outer"), (622, "outer")])    # half overlap
    _excluded_with_evidence(q2, 66, "osm_relation_outer_rings_overlap", [(661, "outer"), (662, "outer")])    # the same ring twice
    # what a 'repairing' assembly would have produced instead: one plausible 30 × 20 polygon, 100 m² short of the rings
    o, i, a, ok = q2.execute("SELECT outer_rings_area_m2, inner_rings_area_m2, assembled_area_m2, area_conserved "
                             "FROM rel WHERE relation_id = 62").fetchone()
    assert o == pytest.approx(800, rel=0.01) and i == 0
    # NOTE: area alone does not see this overlap (the unrepaired parts still add up to Σ outer) — the overlap test does
    assert ok is True and a == pytest.approx(o, rel=1e-12)


def test_r2_osm_overlapping_and_nested_inner_rings_are_refused(q2):
    _excluded_with_evidence(q2, 63, "osm_relation_inner_rings_overlap", [(631, "outer"), (632, "inner"), (633, "inner")])
    _excluded_with_evidence(q2, 65, "osm_relation_inner_rings_overlap", [(651, "outer"), (652, "inner"), (653, "inner")])
    # two inner rings that do NOT overlap stay legitimate (R1 relation 43 pattern, here relation 71's two holes)
    assert _rel_status(q2, [71]) == {71: "built"}


def test_r2_osm_inner_ring_crossing_coinciding_with_or_running_along_its_outer_is_refused(fx2, q2):
    _excluded_with_evidence(q2, 64, "osm_relation_inner_ring_outside_outer", [(641, "outer"), (642, "inner")])   # crosses the shell
    _excluded_with_evidence(q2, 67, "osm_relation_geometry_invalid", [(671, "outer"), (672, "inner")])           # hole = shell
    _excluded_with_evidence(q2, 69, "osm_relation_geometry_invalid", [(691, "outer"), (692, "inner")])           # hole on the shell's edge
    _excluded_with_evidence(q2, 68, "osm_relation_geometry_invalid", [(681, "outer")])                           # bow-tie ring
    _excluded_with_evidence(q2, 70, "osm_relation_no_outer_member", [(701, "inner")])                            # no outer at all
    # the crossing inner ring is the one area evidence does expose: the hole is not inside what was assembled
    assert q2.execute("SELECT area_conserved, area_conservation_residual_m2 > 99 FROM rel WHERE relation_id = 64").fetchone() == (False, True)
    rep = _report(fx2, "geometry-validation")["osm_relations"]
    assert {"osm_relation_inner_rings_overlap", "osm_relation_outer_rings_overlap", "osm_relation_area_not_conserved"} \
        <= set(rep["exclusion_reasons"])
    assert {r["relation_id"]: r["assembly_status"] for r in rep["unbuildable"]} == {
        32: "osm_relation_type_unsupported", **{rid: st for rid, (st, built) in F.R2_OSM_EXPECTED.items() if not built}}


def test_r2_osm_outer_ring_split_over_three_ways_with_holes_in_two_outers(q2):
    gtype, parts, holes, area, members = _relation(q2, 71)
    assert (gtype, parts, holes) == ("MULTIPOLYGON", 2, 2)
    assert [(m["ref"], m["role"]) for m in json.loads(members)] == [(713, "outer"), (714, "inner"), (711, "outer"),
                                                                    (715, "outer"), (716, "inner"), (712, "outer")]
    assert q2.execute("SELECT n_outer_members, n_inner_members, n_outer_rings, n_inner_rings FROM rel WHERE relation_id = 71"
                      ).fetchone() == (4, 2, 2, 2)                                             # 3 open ways → 1 ring, + 1 closed
    per_part = sorted(q2.execute("""SELECT round(ST_Area_Spheroid(ST_FlipCoordinates(d.geom))), ST_NumInteriorRings(d.geom)
                                    FROM (SELECT unnest(ST_Dump(geometry)) AS d FROM fp WHERE source_native_id = 'relation/71')
                                 """).fetchall())
    assert [p[1] for p in per_part] == [1, 1]
    assert per_part[0][0] == pytest.approx(400 - 16, rel=0.01) and per_part[1][0] == pytest.approx(900 - 25, rel=0.01)


def test_r2_osm_area_conservation_holds_for_every_built_relation_within_tolerance(fx2, fxr, q2, qr):
    assert ingest.OSM_AREA_REL_TOLERANCE == 1e-9
    for q, run in ((q2, fx2), (qr, fxr)):
        built = q.execute("SELECT relation_id, outer_rings_area_m2, inner_rings_area_m2, assembled_area_m2, "
                          "area_conservation_residual_m2, area_conserved FROM rel WHERE assembly_status = 'built'").fetchall()
        assert len(built) >= 4
        for rid, o, i, a, res, ok in built:
            assert ok is True and res == a - (o - i) and abs(res) <= 1e-9 * o, rid
            assert abs(res) <= 1e-12 * o, rid               # measured: three orders of magnitude inside the tolerance
            assert a > 0 and o > i >= 0
        # the areas are metric (EPSG:32737 m²) and agree with the footprint's own metric area
        for rid, a, fa in q.execute("SELECT r.relation_id, r.assembled_area_m2, f.area_utm37s_m2 FROM rel r JOIN fp f "
                                    "ON f.source_native_id = r.source_element WHERE r.assembly_status = 'built'").fetchall():
            assert a == pytest.approx(fa, rel=1e-3), rid    # the footprint is snapped to the coordinate grid, the ring is not
        # a relation refused BEFORE ring assembly has no area evidence at all — NULL, never 'conserved'
        assert q.execute("""SELECT count(*) FROM rel WHERE n_outer_rings IS NULL AND (area_conserved IS NOT NULL
                            OR outer_rings_area_m2 IS NOT NULL OR assembled_area_m2 IS NOT NULL)""").fetchone()[0] == 0
        assert q.execute("SELECT count(*) FROM rel WHERE assembly_status = 'built' AND area_conserved IS NOT TRUE").fetchone()[0] == 0
        cons = _report(run, "geometry-validation")["osm_relations"]["area_conservation"]
        assert cons["relative_tolerance"] == 1e-9 and cons["relations_excluded_as_not_conserved"] == 0
        assert cons["max_relative_residual_of_built_relations"] <= 1e-12 and "EPSG:32737" in cons["invariant"]
        stage = json.loads((run["run"] / "state.json").read_text())["stages"]["ingest:osm"]["result"]
        assert stage["relation_assembly"]["area_conservation"]["relations_conserved"] == cons["relations_conserved"]


def _stage_osm(tmp_path, pbf, name, threads=2, grid=None, reach=0.03):
    """ingest.stage_osm on a written PBF, outside the pipeline: the same code path as a run, including the
    reconciliation against the PBF. Returns (connection, stage result). `grid`: the footprint coordinate grid
    (None → the default the pipeline uses); `reach`: how far east / north of the origin the prefilter box goes."""
    con = connect(":memory:", tmp_path / f"tmp-{name}", "1GB", threads)
    ingest.clear_source(con, "osm")
    lon, lat = F.ORIGIN["nairobi"]
    bboxes = [{"county_key": "nairobi", "w": lon - 0.01, "s": lat - 0.01, "e": lon + reach, "n": lat + reach}]
    return con, ingest.stage_osm(con, pbf, raw.OSM_PBF, bboxes, lambda msg: None, coord_grid_deg=grid)


def test_r2_osm_a_valid_assembly_that_does_not_conserve_area_is_excluded(fx2, tmp_path, monkeypatch):
    """Fault injection. With the role-aware assembly a VALID result always conserves area (each ring is used once,
    in its role, unrepaired), so no input file can show the invariant failing; what it guards against is an
    assembly step that returns a plausible, valid geometry that is NOT the member rings — which is injected here."""
    pbf = fx2["raw"] / raw.OSM_PBF
    con, _ = _stage_osm(tmp_path, pbf, "clean")
    clean = dict(con.execute("SELECT relation_id, assembly_status FROM osm_relation").fetchall())
    assert clean[60] == clean[31] == "built" and clean[62] == "osm_relation_outer_rings_overlap"
    con.close()
    original, injected = ingest._build_relation_parts, {}

    def lossy_parts(con):
        original(con)
        # (a) relation 31: the hole is dropped — the shell alone is a perfectly valid polygon
        con.execute("UPDATE rel_part SET part = ST_MakePolygon(ST_ExteriorRing(part)), n_holes = 0 WHERE rel_id = 31")
        # (b) relation 62: the two overlapping outer rings are 'repaired' into their union — one valid polygon
        con.execute("CREATE TEMP TABLE u AS SELECT ST_Union_Agg(part) AS g FROM rel_part WHERE rel_id = 62")
        con.execute("DELETE FROM rel_part WHERE rel_id = 62 AND outer_no > 1")
        con.execute("UPDATE rel_part SET part = (SELECT g FROM u) WHERE rel_id = 62")
        con.execute("DROP TABLE u")
        # (c) relation 60: the island is lost — the remaining polygon with its hole is valid
        con.execute("DELETE FROM rel_part WHERE rel_id = 60 AND n_holes = 0")
        injected.update(con.execute("SELECT rel_id, bool_and(ST_IsValid(part) AND NOT ST_IsEmpty(part)) FROM rel_part "
                                    "WHERE rel_id IN (31, 60, 62) GROUP BY 1").fetchall())
    monkeypatch.setattr(ingest, "_build_relation_parts", lossy_parts)
    con, _ = _stage_osm(tmp_path, pbf, "lossy")
    try:
        assert injected == {31: True, 60: True, 62: True}                       # every injected geometry is VALID …
        got = {r[0]: r[1:] for r in con.execute(
            "SELECT relation_id, assembly_status, area_conserved, outer_rings_area_m2, inner_rings_area_m2, assembled_area_m2, "
            "area_conservation_residual_m2, geom IS NULL FROM osm_relation WHERE relation_id IN (31, 60, 62)").fetchall()}
        for rid in (31, 60, 62):                                                # … and is excluded all the same
            assert got[rid][0] == "osm_relation_area_not_conserved" and got[rid][1] is False and got[rid][6] is True, rid
        assert got[31][5] == pytest.approx(got[31][3], rel=1e-9)                # residual = the dropped hole (≈ +25 m²)
        assert got[60][5] == pytest.approx(-36, rel=0.02)                       # the lost island
        assert got[62][5] == pytest.approx(-200, rel=0.02)                      # the overlap the union swallowed
        # nothing else changed, the record is rejected with its reason, and its member evidence is intact
        after = dict(con.execute("SELECT relation_id, assembly_status FROM osm_relation").fetchall())
        assert {k: v for k, v in after.items() if k not in (31, 60, 62)} == {k: v for k, v in clean.items() if k not in (31, 60, 62)}
        for rid, members in ((31, [(21, "outer"), (22, "inner")]), (62, [(621, "outer"), (622, "outer")]),
                             (60, [(601, "outer"), (602, "inner"), (603, "outer")])):
            reason, g_null, mem, tags = con.execute("SELECT pre_reason, g0 IS NULL, source_members, source_tags FROM stg "
                                                    "WHERE source_native_id = ?", [f"relation/{rid}"]).fetchone()
            assert reason == "osm_relation_area_not_conserved" and g_null
            assert [(m["ref"], m["role"], m["status"]) for m in json.loads(mem)] == [(a, b, "ok") for a, b in members]
            assert json.loads(tags)["type"] == "multipolygon"
            assert con.execute("SELECT count(*) FROM osm_relation_member WHERE relation_id = ?", [rid]).fetchone()[0] == len(members)
    finally:
        con.close()


def test_r2_osm_assembly_is_deterministic_and_independent_of_member_order(fx2, tmp_path):
    def outcome(pbf, name, threads):
        con, res = _stage_osm(tmp_path, pbf, name, threads)
        try:
            return (con.execute("SELECT relation_id, assembly_status, n_polygons, n_holes, hex(ST_AsWKB(geom)), "
                                "outer_rings_area_m2, inner_rings_area_m2, assembled_area_m2 FROM osm_relation ORDER BY 1").fetchall(),
                    res["relation_assembly"]["status_counts"])
        finally:
            con.close()
    pbf = fx2["raw"] / raw.OSM_PBF
    first = outcome(pbf, "a", 2)
    assert outcome(pbf, "b", 2) == first and outcome(pbf, "c", 1) == first and outcome(pbf, "d", 4) == first
    # the same elements with every relation's member list reversed and the ways written in reverse order
    info = fx2["info"]
    rev = tmp_path / "reversed.osm.pbf"
    F.write_pbf(rev, info["osm_nodes"], info["osm_ways"][::-1], [(rid, tags, m[::-1]) for rid, tags, m in info["osm_relations"]])
    again = outcome(rev, "e", 2)
    assert [r[:4] for r in again[0]] == [r[:4] for r in first[0]] and again[1] == first[1]
    con = duckdb.connect()
    con.execute("LOAD spatial")
    try:
        for a, b in zip(first[0], again[0]):                # the same polygon(s); only a ring's start vertex may differ
            if a[4] is not None:
                assert con.execute("SELECT ST_Equals(ST_GeomFromHEXWKB(?), ST_GeomFromHEXWKB(?))", [a[4], b[4]]).fetchone()[0], a[0]
                assert b[7] == pytest.approx(a[7], rel=1e-12)
    finally:
        con.close()
    # relations 60 and 72 are the same shape with the members listed in another order: the same structure results
    shape = {r[0]: r[1:4] for r in first[0]}
    assert shape[60] == shape[72] == ("built", 2, 1)


def test_r2_osm_elements_and_members_reconcile_with_the_written_extract(fx2, q2):
    info = fx2["info"]
    ways = [w for w in info["osm_ways"] if w[1].get("building") not in (None, "no")]
    rels = [r for r in info["osm_relations"] if r[1].get("building") not in (None, "no")]
    recon = json.loads((fx2["run"] / "state.json").read_text())["stages"]["ingest:osm"]["result"]["reconciliation"]
    assert recon["status"] == "PASS"
    assert (recon["building_ways_in_pbf"], recon["building_relations_in_pbf"]) == (len(ways), len(rels))
    assert recon["member_rows_classified"] == recon["members_of_staged_relations_in_pbf"] == sum(len(r[2]) for r in rels)
    # every relation of the written file has one row, every member one row with the role and order as written
    assert sorted(r[0] for r in q2.execute("SELECT relation_id FROM rel").fetchall()) == sorted(r[0] for r in rels)
    written = sorted((r[0], k + 1, m[0], m[1] or None) for r in rels for k, m in enumerate(r[2]))   # '' is stored as NULL
    assert q2.execute("SELECT relation_id, member_index, member_ref, member_role FROM relm ORDER BY 1, 2").fetchall() == written
    # accounting: every OSM element is included, excluded with a reason, or outside the extent — none unaccounted
    acc = [r for r in _report(fx2, "source-accounting")["by_source"] if r["source_key"] == "osm"][0]
    assert acc["rows_read"] == len(ways) + len(rels)
    n_rel_fp = q2.execute("SELECT count(*) FROM fp WHERE source_native_id LIKE 'relation/%'").fetchone()[0]
    n_rel_rej = q2.execute("SELECT count(*) FROM rej WHERE source_native_id LIKE 'relation/%'").fetchone()[0]
    assert n_rel_fp + n_rel_rej == len(rels) and n_rel_fp == sum(1 for s, _ in F.R2_OSM_EXPECTED.values() if s == "built") + 1
    assert raw.snapshot(fx2["raw"]) == fx2["snapshot"]                                          # raw inputs untouched


def test_r2_r1_osm_outcomes_are_unchanged_except_the_more_specific_reason(qr):
    assert _rel_status(qr, [31, 32, 42, 43, 44, 45, 46, 47, 48, 49, 50, 51, 52]) == {
        31: "built", 42: "built", 43: "built", 44: "built", 32: "osm_relation_type_unsupported", 45: "osm_missing_nodes",
        46: "osm_relation_member_missing", 47: "osm_relation_member_role_unsupported", 48: "osm_relation_member_role_unsupported",
        49: "osm_relation_member_type_unsupported", 50: "osm_relation_inner_ring_outside_outer",
        51: "osm_relation_outer_rings_overlap",              # R1: osm_relation_geometry_invalid — still excluded
        52: "osm_relation_ring_not_closed"}
    assert list(ingest.OSM_RELATION_REASONS)[-1] == "osm_relation_unbuildable"
    assert list(ingest.OSM_RELATION_REASONS).index("osm_relation_geometry_invalid") \
        < list(ingest.OSM_RELATION_REASONS).index("osm_relation_area_not_conserved")


# =================================================================================================
# M4 R2 hardening — post-normalisation OSM topology and area, perimeter-aware tolerance, relative ring overlap,
# independent cardinality verification, quantisation boundaries
# =================================================================================================
# ---- hardening / Objective B: matching --------------------------------------------------------------
def _kuhn_max_cardinality(pairs) -> int:
    """Independent maximum-cardinality verifier (Kuhn's augmenting paths on plain dictionaries). It shares no code
    with assignment.py — no solver, no component search, no quantisation — and ignores IoU and distance entirely."""
    adj: dict = {}
    for c, r, *_ in pairs:
        adj.setdefault(str(c), []).append(str(r))
    owner: dict = {}

    def augment(c, seen) -> bool:
        for r in adj[c]:
            if r not in seen:
                seen.add(r)
                if r not in owner or augment(owner[r], seen):
                    owner[r] = c
                    return True
        return False
    return sum(augment(c, set()) for c in adj)


def _graph(rng, nc, nr, density, values=None):
    values = values or (lambda: (round(rng.uniform(0.5, 1.0), 6), round(rng.uniform(0.0, 5.0), 3)))
    pairs = [(f"c{c:03d}", f"r{r:03d}", *values()) for c in range(nc) for r in range(nr) if rng.random() < density]
    rng.shuffle(pairs)
    return pairs


def test_r3_matching_cardinality_is_confirmed_by_an_independent_verifier_on_small_graphs():
    rng = random.Random(20261127)
    for trial in range(300):
        pairs = _graph(rng, rng.randint(1, 6), rng.randint(1, 6), rng.choice([0.2, 0.4, 0.7, 1.0]))
        got = quality.one_to_one(pairs)
        want = _kuhn_max_cardinality(pairs)
        assert len(got) == want == assignment.solve(pairs)[1]["selected_pairs"], pairs
        assert want == len(_brute_force(pairs))                     # the verifier itself against exhaustive enumeration
        assert len({c for c, *_ in got}) == len(got) == len({r for _, r, *_ in got})


def test_r3_matching_cardinality_is_confirmed_by_an_independent_verifier_on_dense_and_large_graphs():
    rng = random.Random(40)
    cases = {"complete 40 × 40": _graph(rng, 40, 40, 1.0), "40 × 40, half the pairs": _graph(rng, 40, 40, 0.5),
             "40 × 40, sparse (deficient)": _graph(rng, 40, 40, 0.04), "60 candidates × 25 references": _graph(rng, 60, 25, 0.6),
             "25 candidates × 60 references": _graph(rng, 25, 60, 0.6),
             "40 × 40, every value equal": _graph(rng, 40, 40, 0.5, lambda: (0.75, 1.5)),
             "300 × 300, 1 %": _graph(rng, 300, 300, 0.01)}
    # a graph where every greedy choice is wrong: c_i's best pair is r_i, but only c_i–r_{i+1} + c_last–r_0 … match everyone
    n = 40
    cases["chain of 40"] = [(f"c{i:03d}", f"r{i:03d}", 0.9, 1.0) for i in range(n)] + \
                           [(f"c{i:03d}", f"r{i + 1:03d}", 0.6, 1.0) for i in range(n)] + [("c999", "r000", 0.6, 1.0)]
    for name, pairs in cases.items():
        got, summary = assignment.solve(pairs)
        want = _kuhn_max_cardinality(pairs)
        assert len(got) == want == summary["selected_pairs"], name
        assert len({c for c, *_ in got}) == len(got) == len({r for _, r, *_ in got}), name
        assert set(got) <= set(pairs), name
        assert len(got) >= len(quality.greedy_one_to_one(pairs)), name
        shuffled = pairs[:]
        rng.shuffle(shuffled)
        assert assignment.solve(shuffled) == (got, summary), name     # the same pairs AND the same summary
    assert _kuhn_max_cardinality(cases["complete 40 × 40"]) == 40
    assert _kuhn_max_cardinality(cases["chain of 40"]) == 41 > len(quality.greedy_one_to_one(cases["chain of 40"]))
    assert _kuhn_max_cardinality(cases["60 candidates × 25 references"]) == 25


def test_r3_matching_quantisation_boundaries_decide_exactly_as_documented():
    one = lambda pairs: _ids(quality.one_to_one(pairs))                                          # noqa: E731
    # IoU: 0.7000000004 and 0.7000000006 lie either side of a half quantum (…000.4 → …000, …000.6 → …001)
    assert round(0.7000000004 * 1e9) == 700_000_000 and round(0.7000000006 * 1e9) == 700_000_001
    assert one([("c1", "r1", 0.7000000006, 4.0), ("c2", "r1", 0.7000000004, 0.1)]) == [("c1", "r1")]   # one quantum more wins
    assert one([("c1", "r1", 0.7000000001, 4.0), ("c2", "r1", 0.7000000004, 0.1)]) == [("c2", "r1")]   # same quantum → distance
    # distance: 1.0000004 m and 1.0000006 m lie either side of a half quantum
    assert round(1.0000004 * 1e6) == 1_000_000 and round(1.0000006 * 1e6) == 1_000_001
    assert one([("c2", "r1", 0.8, 1.0000004), ("c1", "r1", 0.8, 1.0000006)]) == [("c2", "r1")]         # one quantum less wins
    assert one([("c2", "r1", 0.8, 1.0000001), ("c1", "r1", 0.8, 1.0000004)]) == [("c1", "r1")]         # same quantum → ids
    # an exact half is rounded to the even quantum (both values below are exact binary fractions times the scale)
    assert round(0.5000000005 * 1e9) in (500_000_000, 500_000_001)                                # not exactly representable
    assert round(2.5) == 2 and round(3.5) == 4                                                    # the rule itself
    assert one([("c1", "r1", 0.75, 0.0000025), ("c2", "r1", 0.75, 0.0000015)]) == _brute_force(
        [("c1", "r1", 0.75, 0.0000025), ("c2", "r1", 0.75, 0.0000015)])
    # the same boundaries inside the solver (components that are not stars), against exhaustive enumeration
    rng = random.Random(7)
    ious, dists = (0.7, 0.7000000004, 0.7000000006, 0.700000001), (1.0, 1.0000004, 1.0000006, 1.000001)
    for trial in range(300):
        pairs = _graph(rng, rng.randint(2, 5), rng.randint(2, 5), rng.choice([0.5, 0.8, 1.0]),
                       lambda: (rng.choice(ious), rng.choice(dists)))
        got, summary = assignment.solve(pairs)
        assert _ids(got) == _brute_force(pairs), pairs
        assert summary["total_iou_quanta"] == sum(round(p[2] * 1e9) for p in got)                 # recomputed here, not by a helper
        assert summary["total_centroid_distance_quanta"] == sum(round(p[3] * 1e6) for p in got)
    # totals that differ by ONE quantum over a whole assignment decide; the float sums would not be trusted for this
    a = [("c1", "r1", 0.7000000006, 1.0), ("c2", "r2", 0.7, 1.0), ("c1", "r2", 0.7000000004, 1.0), ("c2", "r1", 0.7000000004, 1.0)]
    assert one(a) == [("c1", "r1"), ("c2", "r2")]                                                 # 1 400 000 001 against 1 400 000 000


def test_r3_matching_stars_duplicates_disconnected_components_and_every_input_order():
    import itertools
    # stars, both ways round, with every tie level
    hub = [("c1", "hub", 0.8, 2.0), ("c2", "hub", 0.9, 3.0), ("c3", "hub", 0.9, 1.0), ("c4", "hub", 0.9, 1.0)]
    assert _ids(quality.one_to_one(hub)) == [("c3", "hub")] == _brute_force(hub)                   # IoU, distance, then id
    fan = [("fan", "r3", 0.9, 1.0), ("fan", "r1", 0.8, 0.1), ("fan", "r2", 0.9, 1.0)]
    assert _ids(quality.one_to_one(fan)) == [("fan", "r2")] == _brute_force(fan)
    # duplicates: the same pair twice is ONE eligible pair — alone, in a star and inside a contested component
    lone = [("a", "x", 0.9, 1.0), ("a", "x", 0.9, 1.0)]
    got, summary = assignment.solve(lone)
    assert got == [("a", "x", 0.9, 1.0)] and (summary["eligible_pairs"], summary["connected_components"],
                                              summary["contested_components"]) == (1, 1, 0)
    assert summary["components_by_eligible_pair_count"] == {"1": 1} and summary["largest_component"]["eligible_pairs"] == 1
    square = [("c1", "r1", 0.9, 1.0), ("c1", "r2", 0.8, 1.0), ("c2", "r1", 0.8, 1.0), ("c2", "r2", 0.6, 1.0)]
    got, summary = assignment.solve(square + [square[1], square[2], square[1]])
    assert (got, summary) == assignment.solve(square) and summary["eligible_pairs"] == 4
    for bad in (lone[:1] + [("a", "x", 0.9, 1.5)], square + [("c1", "r2", 0.81, 1.0)], hub + [("c2", "hub", 0.9, 3.5)]):
        with pytest.raises(ValueError, match="listed twice"):
            assignment.solve(bad)
    # a difference below the quantum is not a different measurement
    assert assignment.solve(lone[:1] + [("a", "x", 0.9000000001, 1.0000001)])[1]["eligible_pairs"] == 1
    # identifiers are strings: 1 and '1' are the same node; lists and generators are accepted; tuples come back
    mixed = [[1, "x", 0.9, 1.0], ("1", "y", 0.8, 1.0), (2, "x", 0.7, 1.0)]
    got, summary = assignment.solve(p for p in mixed)
    assert got == [("1", "y", 0.8, 1.0), (2, "x", 0.7, 1.0)]         # two matches: candidate '1' cannot also keep x
    assert summary["candidates_with_an_eligible_pair"] == 2 and summary["eligible_pairs"] == 3
    assert all(type(p) is tuple for p in assignment.solve([list(p) for p in square])[0])
    # disconnected components: the whole is the union of the parts, and the summary counts them
    parts = [lone[:1], hub, fan, [(f"s{c}", f"t{r}", i, d) for c, r, i, d in square],
             [(f"x{c}", f"y{r}", i, d) for c, r, i, d in COUNTEREXAMPLE]]
    whole = [p for part in parts for p in part]
    got, summary = assignment.solve(whole)
    assert sorted(got) == sorted(p for part in parts for p in assignment.solve(part)[0])
    assert (summary["connected_components"], summary["contested_components"]) == (5, 4)
    assert summary["components_by_eligible_pair_count"] == {"1": 1, "3": 2, "4": 2}
    assert summary["total_iou_quanta"] == sum(assignment.solve(part)[1]["total_iou_quanta"] for part in parts)
    assert len(got) == _kuhn_max_cardinality(whole) == 7
    # every one of the 720 orders of a six-pair graph gives the same pairs and the same summary
    six = COUNTEREXAMPLE + [("C3", "R2", 0.9, 2.0), ("C3", "R3", 0.5, 0.0), ("C4", "R3", 0.5, 0.0)]
    first = assignment.solve(six)
    assert _ids(first[0]) == _brute_force(six)
    assert all(assignment.solve(list(order)) == first for order in itertools.permutations(six))
    # nothing at all
    got, summary = assignment.solve(iter(()))
    assert got == [] and summary["selected_pairs"] == summary["eligible_pairs"] == summary["connected_components"] == 0
    assert summary["largest_component"] == {"eligible_pairs": 0, "candidates": 0, "references": 0}


def test_r3_matching_summary_keeps_the_r2_fields_and_the_bulk_loader_is_exact(fxr, tmp_path):
    keys = {"strategy", "candidates_with_an_eligible_pair", "references_with_an_eligible_pair", "eligible_pairs",
            "connected_components", "contested_components", "components_by_eligible_pair_count", "largest_component",
            "selected_pairs", "total_iou_quanta", "total_iou", "total_centroid_distance_quanta", "total_centroid_distance_m"}
    assert set(assignment.solve(COUNTEREXAMPLE)[1]) == keys
    # through the assessor: the R2 comparison fields are still reported next to the exact totals
    refs = [{"id": "Ra", "ring": F.rect("nairobi", 601, 1000, 20, 10)}, {"id": "Rb", "ring": F.rect("nairobi", 596, 1000, 20, 10)}]
    for b, x in zip(refs, (611, 606)):
        b["h3_r9"] = _cell_xy(x, 1005)
    rep, g = _assess_r(fxr, tmp_path, sorted({_cell_xy(x, 1005) for x in (606, 610, 611, 614)}), refs)
    ms = rep["matching_summary"]
    assert set(ms) == keys | {"greedy_r1_selected_pairs", "additional_pairs_over_greedy_r1", "scope"}
    assert (ms["selected_pairs"], ms["greedy_r1_selected_pairs"], ms["additional_pairs_over_greedy_r1"]) == (2, 1, 1)
    matches = rep["one_to_one_matches"]
    assert ms["total_iou_quanta"] == sum(round(m["iou"] * 1e9) for m in matches)
    assert ms["total_centroid_distance_quanta"] == sum(round(m["centroid_distance_m"] * 1e6) for m in matches)
    assert g["counts"]["candidates_matched"] == g["counts"]["reference_matched"] == len(matches) == 2
    # the bulk loader that replaced one INSERT per row: every value arrives bit for bit, in one statement
    con = duckdb.connect()
    try:
        con.execute("CREATE TABLE m (cid VARCHAR, rid VARCHAR, iou DOUBLE, cd DOUBLE)")
        quality.insert_rows(con, "m", {"cid": "VARCHAR", "rid": "VARCHAR", "iou": "DOUBLE", "cd": "DOUBLE"}, [])
        assert con.execute("SELECT count(*) FROM m").fetchone()[0] == 0
        rng = random.Random(3)
        rows_in = [(f"c'{i}\"", f"r{i}é", rng.random(), rng.uniform(0, 5)) for i in range(5000)] + [("c", "r", 0.1 + 0.2, 5e-324)]
        quality.insert_rows(con, "m", {"cid": "VARCHAR", "rid": "VARCHAR", "iou": "DOUBLE", "cd": "DOUBLE"}, rows_in)
        assert sorted(con.execute("SELECT * FROM m").fetchall()) == sorted(rows_in)
    finally:
        con.close()


# ---- hardening / Objective A: OSM after coordinate-grid normalisation -----------------------------
REL_COLS = ("relation_id, assembly_status, n_polygons, n_holes, outer_rings_area_m2, inner_rings_area_m2, assembled_area_m2, "
            "area_conservation_residual_m2, area_conserved, rings_perimeter_m, area_tolerance_m2, "
            "inner_rings_max_shared_area_fraction, outer_rings_max_shared_area_fraction, normalised_n_polygons, normalised_n_holes, "
            "normalised_area_m2, normalised_area_residual_m2, normalised_area_reference, normalisation_preserves_topology, "
            "normalised_area_conserved")


def _relations(con, table="osm_relation"):
    cur = con.execute(f"SELECT {REL_COLS} FROM {table} ORDER BY relation_id")
    names = [d[0] for d in cur.description]
    return {r[0]: dict(zip(names, r)) for r in cur.fetchall()}


@pytest.fixture(scope="module")
def fx3(tmp_path_factory):
    """The hardening fixture, written once: its PBF staged at the default grid (rows of osm_relation and of stg)."""
    base = tmp_path_factory.mktemp("m4r3")
    info = F.build_raw(base / "raw", F.r3_extra())
    before = raw.snapshot(base / "raw")
    con, res = _stage_osm(base, base / "raw" / raw.OSM_PBF, "default", reach=0.04)
    try:
        rel = _relations(con)
        stg = {r[0]: r[1:] for r in con.execute("SELECT source_native_id, pre_reason, g0 IS NULL, source_members, source_tags, "
                                                "source_locator FROM stg WHERE source_native_id LIKE 'relation/%'").fetchall()}
        members = con.execute("SELECT count(*) FROM osm_relation_member").fetchone()[0]
    finally:
        con.close()
    return {"base": base, "raw": base / "raw", "pbf": base / "raw" / raw.OSM_PBF, "info": info, "snapshot": before,
            "result": res, "rel": rel, "stg": stg, "member_rows": members}


def _evidence_kept(stg_row, reason, members):
    """A refused relation keeps its reason, its members (ref, role, status), its tags and its locator; no geometry."""
    pre_reason, no_geometry, source_members, tags, locator = stg_row
    assert pre_reason == reason and no_geometry is True
    assert [(m["ref"], m["role"], m["status"]) for m in json.loads(source_members)] == [(a, b, "ok") for a, b in members]
    assert json.loads(tags)["type"] == "multipolygon" and locator.startswith("osm_element:relation/")


def test_r3_osm_thin_and_tiny_rings_pass_with_the_area_and_perimeter_tolerance(fx3):
    rel = fx3["rel"]
    assert {rid: r["assembly_status"] for rid, r in rel.items() if rid >= 80} == {
        rid: status for rid, (status, _) in F.R3_OSM_EXPECTED.items()}
    assert (ingest.OSM_AREA_REL_TOLERANCE, ingest.OSM_AREA_PERIMETER_TOLERANCE_M) == (1e-9, 1e-6)
    for rid, (status, built) in F.R3_OSM_EXPECTED.items():
        r = rel[rid]
        if r["outer_rings_area_m2"] is not None:            # every relation whose rings were assembled has its tolerance
            assert r["area_tolerance_m2"] == pytest.approx(1e-9 * r["outer_rings_area_m2"] + 1e-6 * r["rings_perimeter_m"], rel=1e-12)
            assert r["area_tolerance_m2"] == pytest.approx(
                ingest.area_tolerance_m2(r["outer_rings_area_m2"], r["rings_perimeter_m"]), rel=1e-12)
        if built:
            assert (r["n_polygons"], r["n_holes"]) == built[:2] and r["assembled_area_m2"] == pytest.approx(built[2], rel=0.02), rid
            assert r["area_conserved"] is True and abs(r["area_conservation_residual_m2"]) <= r["area_tolerance_m2"], rid
            assert r["normalisation_preserves_topology"] is True and r["normalised_area_conserved"] is True, rid
            assert (r["normalised_n_polygons"], r["normalised_n_holes"]) == built[:2], rid
            assert abs(r["normalised_area_residual_m2"]) <= r["area_tolerance_m2"], rid
            assert r["normalised_area_reference"] == "member_rings", rid       # OSM coordinates already lie on the default grid
    # the perimeters are metric and include the inner rings: 2 × (100 + 0.4); 2 × (120 + 1) + 2 × (100 + 0.2); 4 × 2.5 + 4 × 0.5
    assert rel[80]["rings_perimeter_m"] == pytest.approx(200.8, rel=0.01)
    assert rel[81]["rings_perimeter_m"] == pytest.approx(242 + 200.4, rel=0.01)
    assert rel[82]["rings_perimeter_m"] == pytest.approx(12.0, rel=0.01)
    # for these rings the perimeter term IS the tolerance: the relative term is 0.02 %, 0.02 % and 0.05 % of it
    for rid in (80, 81, 82):
        assert 1e-9 * rel[rid]["outer_rings_area_m2"] < 1e-3 * rel[rid]["area_tolerance_m2"]
    post = fx3["result"]["relation_assembly"]["post_normalisation"]
    assert post["coord_grid_deg"] == Params().coord_grid_deg == 1e-7
    assert post["relations_assessed"] == post["topology_preserved"] == post["area_conserved"] == 6      # 5 here + relation 31
    assert post["area_conserved_only_against_normalised_rings"] == 0
    assert post["relations_excluded_topology_changed"] == post["relations_excluded_area_not_conserved_after_normalisation"] == 0
    cons = fx3["result"]["relation_assembly"]["area_conservation"]
    assert (cons["relative_tolerance"], cons["perimeter_tolerance_m"]) == (1e-9, 1e-6)


def test_r3_osm_perimeter_term_admits_a_legitimate_relation_the_relative_term_alone_would_refuse(fx3):
    # relation 85: an island that touches its hole at one point. Normalisation puts a node on the hole's edge there;
    # in the metric CRS the two halves of the edge are not exactly its chord, and the area moves by ≈ 1.8e-6 m².
    r = fx3["rel"][85]
    assert r["assembly_status"] == "built" and (r["n_polygons"], r["n_holes"]) == (2, 1)
    assert r["area_conservation_residual_m2"] == 0.0                               # as assembled: exact
    residual, relative_only = abs(r["normalised_area_residual_m2"]), 1e-9 * r["outer_rings_area_m2"]
    assert residual > relative_only                                                # 1.07 × — R2's tolerance would refuse it
    assert residual < 0.01 * r["area_tolerance_m2"]                                # under 1 % of the hardened tolerance
    assert residual == pytest.approx(1.77e-6, rel=0.05)
    # … and it is the only fixture relation that needs the perimeter term: the others stay inside the relative term
    for rid, x in fx3["rel"].items():
        if x["assembly_status"] == "built" and rid != 85:
            assert abs(x["normalised_area_residual_m2"]) <= 0.06 * 1e-9 * x["outer_rings_area_m2"], rid


def test_r3_osm_rings_that_only_touch_are_not_overlaps_and_an_island_touching_its_hole_is_built(fx3):
    rel, stg = fx3["rel"], fx3["stg"]
    # 83: two inner rings meeting at one point → two holes, built
    assert (rel[83]["assembly_status"], rel[83]["n_polygons"], rel[83]["n_holes"]) == ("built", 1, 2)
    # 84: two inner rings sharing an edge → they touch (no overlap reason), but the polygon is not valid
    assert rel[84]["assembly_status"] == "osm_relation_geometry_invalid"
    _evidence_kept(stg["relation/84"], "osm_relation_geometry_invalid", [(841, "outer"), (842, "inner"), (843, "inner")])
    # 85: an island (outer) inside a hole, touching the hole's edge at one point → two polygons, built
    assert (rel[85]["assembly_status"], rel[85]["n_polygons"], rel[85]["n_holes"]) == ("built", 2, 1)
    # none of them shares interior area: no fraction is recorded at all
    for rid in (83, 84, 85):
        assert rel[rid]["inner_rings_max_shared_area_fraction"] is None and rel[rid]["outer_rings_max_shared_area_fraction"] is None
    assert stg["relation/83"][0] is None and stg["relation/85"][0] is None and stg["relation/83"][1] is False


def test_r3_osm_ring_overlap_is_measured_against_the_smaller_ring(fx3, fx2, q2):
    rel, stg = fx3["rel"], fx3["stg"]
    assert ingest.OSM_RING_OVERLAP_REL_TOLERANCE == 1e-9
    # inner rings of 380 m sharing a corner of 1 × 1 grid unit (≈ 1.2e-4 m²): interiors intersect, by 8.5e-10 of the
    # smaller ring → not called an overlap; the assembly is still invalid and is refused as such
    assert rel[86]["assembly_status"] == "osm_relation_geometry_invalid"
    assert 0 < rel[86]["inner_rings_max_shared_area_fraction"] < 1e-9
    assert rel[86]["inner_rings_max_shared_area_fraction"] == pytest.approx(8.47e-10, rel=0.02)
    # the same rings sharing 2 × 2 grid units → four times the area, 3.4e-9 of the smaller ring → an overlap
    assert rel[87]["assembly_status"] == "osm_relation_inner_rings_overlap"
    assert rel[87]["inner_rings_max_shared_area_fraction"] == pytest.approx(4 * rel[86]["inner_rings_max_shared_area_fraction"], rel=1e-3)
    # the same for two outer rings
    assert rel[88]["assembly_status"] == "osm_relation_geometry_invalid" and rel[89]["assembly_status"] == "osm_relation_outer_rings_overlap"
    assert 0 < rel[88]["outer_rings_max_shared_area_fraction"] < 1e-9 < rel[89]["outer_rings_max_shared_area_fraction"]
    assert rel[89]["outer_rings_max_shared_area_fraction"] == pytest.approx(4 * rel[88]["outer_rings_max_shared_area_fraction"], rel=1e-3)
    for rid in (86, 87):
        assert rel[rid]["outer_rings_max_shared_area_fraction"] is None
        _evidence_kept(stg[f"relation/{rid}"], rel[rid]["assembly_status"],
                       [(rid * 10 + 1, "outer"), (rid * 10 + 2, "inner"), (rid * 10 + 3, "inner")])
    for rid in (88, 89):
        _evidence_kept(stg[f"relation/{rid}"], rel[rid]["assembly_status"], [(rid * 10 + 2, "outer"), (rid * 10 + 3, "outer")])
    # whichever name it gets, a relation whose rings share interior area is never built
    assert all(r["assembly_status"] != "built" for r in rel.values()
               if r["inner_rings_max_shared_area_fraction"] is not None or r["outer_rings_max_shared_area_fraction"] is not None)
    # the R2 fixture's real overlaps, measured: half a ring, a quarter, a whole ring (nested or coincident)
    frac = {r[0]: r[1:] for r in q2.execute("SELECT relation_id, inner_rings_max_shared_area_fraction, "
                                            "outer_rings_max_shared_area_fraction, assembly_status FROM rel").fetchall()}
    assert frac[63][0] == pytest.approx(0.25, rel=1e-3) and frac[65][0] == pytest.approx(1.0, rel=1e-6)      # 5 × 5 of 10 × 10; nested
    assert frac[62][1] == pytest.approx(0.5, rel=1e-3) and frac[66][1] == pytest.approx(1.0, rel=1e-6)       # half; the same ring twice
    assert frac[73][1] == pytest.approx(1.0, rel=1e-6)                                                       # nested outer, no hole
    assert frac[60][:2] == (None, None) and frac[61][:2] == (None, None) and frac[60][2] == "built"          # islands in holes
    overlap = _report(fx2, "geometry-validation")["osm_relations"]["ring_overlap"]
    assert overlap["relative_tolerance"] == 1e-9 and overlap["relations_with_inner_rings_sharing_interior"] == 2
    assert overlap["relations_with_outer_rings_sharing_interior"] == 3 and overlap["of_which_within_tolerance_and_reported_invalid"] == 0


def test_r3_osm_post_normalisation_check_judges_the_geometry_the_footprint_stores(fx2, fxr, q2, qr):
    for q, run in ((q2, fx2), (qr, fxr)):
        rows_ = q.execute("""
            SELECT r.relation_id, r.n_polygons, r.n_holes, r.normalised_n_polygons, r.normalised_n_holes, r.normalised_area_m2,
                   ST_NumGeometries(f.geometry), list_sum(list_transform(ST_Dump(f.geometry), x -> ST_NumInteriorRings(x.geom))),
                   f.area_utm37s_m2, r.normalisation_preserves_topology, r.normalised_area_conserved, r.normalised_area_reference,
                   r.normalised_area_residual_m2, r.area_tolerance_m2
            FROM rel r JOIN fp f ON f.source_native_id = r.source_element WHERE r.assembly_status = 'built'""").fetchall()
        assert len(rows_) >= 4
        for rid, n_p, n_h, norm_p, norm_h, norm_area, fp_p, fp_h, fp_area, topo, cons, ref, res, tol in rows_:
            assert (n_p, n_h) == (norm_p, norm_h) == (fp_p, fp_h), rid          # the footprint has the relation's polygons and holes
            assert norm_area == fp_area, rid                                    # the SAME geometry: equal to the last bit
            assert topo is True and cons is True and ref == "member_rings" and abs(res) <= tol, rid
        # a relation refused before the normalisation check has no normalisation evidence — NULL, never 'preserved'
        assert q.execute("""SELECT count(*) FROM rel WHERE assembly_status NOT IN ('built', 'osm_relation_normalisation_changes_topology')
                            AND NOT (assembly_status = 'osm_relation_area_not_conserved' AND area_conserved)
                            AND (normalisation_preserves_topology IS NOT NULL OR normalised_area_m2 IS NOT NULL
                                 OR normalised_area_conserved IS NOT NULL)""").fetchone()[0] == 0
        assert q.execute("""SELECT count(*) FROM rel WHERE assembly_status = 'built' AND (normalisation_preserves_topology IS NOT TRUE
                            OR normalised_area_conserved IS NOT TRUE OR area_conserved IS NOT TRUE)""").fetchone()[0] == 0
        # the stage used the run's own grid, and the report says what was checked
        stage = json.loads((run["run"] / "state.json").read_text())["stages"]["ingest:osm"]["result"]["relation_assembly"]
        assert stage["post_normalisation"]["coord_grid_deg"] == run["manifest"]["parameters"]["coord_grid_deg"] == 1e-7
        rep = _report(run, "geometry-validation")["osm_relations"]
        assert rep["post_normalisation"]["relations_assessed"] == rep["post_normalisation"]["topology_preserved"] == len(rows_)
        assert rep["post_normalisation"]["relations_excluded_topology_changed"] == 0
        assert rep["area_conservation"]["perimeter_tolerance_m"] == 1e-6
        assert "osm_relation_normalisation_changes_topology" in rep["exclusion_reasons"]
    assert run["manifest"]["pipeline_version"] == "1.3.1"


def test_r3_osm_relations_whose_rings_only_touch_are_built_at_the_default_grid_with_their_members(fx2, q2):
    """Relations 74 (two holes touching at one vertex) and 76 (an island touching its hole's edge at one point) at the
    default grid, 1e-7°: valid, the expected polygons and holes, area conserved as assembled AND after the footprint
    normalisation, member evidence complete. (What a coarse grid does to them: the next test.)"""
    assert fx2["manifest"]["parameters"]["coord_grid_deg"] == 1e-7
    expected = {74: (1, 2, "POLYGON", [(741, "outer"), (742, "inner"), (743, "inner")]),
                76: (2, 1, "MULTIPOLYGON", [(761, "outer"), (762, "inner"), (763, "outer")])}
    for rid, (polygons, holes, gtype, members) in expected.items():
        r = dict(zip(("status", "n_p", "n_h", "norm_p", "norm_h", "conserved", "residual", "tolerance", "topology", "norm_conserved",
                      "reference", "assembled", "normalised"), q2.execute(
            "SELECT assembly_status, n_polygons, n_holes, normalised_n_polygons, normalised_n_holes, area_conserved, "
            "area_conservation_residual_m2, area_tolerance_m2, normalisation_preserves_topology, normalised_area_conserved, "
            "normalised_area_reference, assembled_area_m2, normalised_area_m2 FROM rel WHERE relation_id = ?", [rid]).fetchone()))
        assert r["status"] == "built" and (r["n_p"], r["n_h"]) == (r["norm_p"], r["norm_h"]) == (polygons, holes), rid
        assert r["conserved"] is True and abs(r["residual"]) <= r["tolerance"], rid
        assert r["topology"] is True and r["norm_conserved"] is True and r["reference"] == "member_rings", rid
        assert abs(r["normalised"] - r["assembled"]) <= r["tolerance"], rid                    # the grid moved nothing measurable
        fp_type, fp_parts, fp_holes, fp_area, source_members = _relation(q2, rid)
        valid, status = q2.execute("SELECT ST_IsValid(geometry) AND NOT ST_IsEmpty(geometry), status FROM fp "
                                   "WHERE source_native_id = ?", [f"relation/{rid}"]).fetchone()
        assert (fp_type, fp_parts, fp_holes, valid, status) == (gtype, polygons, holes, True, "included"), rid
        assert fp_area == pytest.approx(F.R2_OSM_EXPECTED[rid][1][2], rel=0.01), rid
        assert [(m["ref"], m["role"], m["status"]) for m in json.loads(source_members)] == [(a, b, "ok") for a, b in members], rid
        assert q2.execute("SELECT member_ref, member_role FROM relm WHERE relation_id = ? AND member_status = 'ok' "
                          "ORDER BY member_index", [rid]).fetchall() == members, rid


def test_r3_osm_normalisation_that_changes_polygons_or_holes_is_excluded_with_evidence(fx3, fx2, tmp_path):
    # the same extracts on a COARSER footprint grid (1e-5° ≈ 1.1 m, 1e-4° ≈ 11 m): what the footprint would then be
    reason = "osm_relation_normalisation_changes_topology"
    con, res = _stage_osm(tmp_path, fx3["pbf"], "g5", grid=1e-5, reach=0.04)
    try:
        rel = _relations(con)
        # the 0.4 m wide ring collapses to nothing; the thin and the tiny hole close: one polygon, NO hole
        assert rel[80]["assembly_status"] == reason and rel[80]["normalised_n_polygons"] is None
        for rid in (81, 82):
            assert rel[rid]["assembly_status"] == reason
            assert (rel[rid]["normalised_n_polygons"], rel[rid]["normalised_n_holes"]) == (1, 0), rid
        for rid in (80, 81, 82):
            assert rel[rid]["area_conserved"] is True and rel[rid]["normalisation_preserves_topology"] is False
            assert rel[rid]["normalised_area_conserved"] is None and rel[rid]["n_polygons"] is None
        # the evidence stays: reason, members, tags, locator, one member row each — and no geometry is staged
        stg = {r[0]: r[1:] for r in con.execute("SELECT source_native_id, pre_reason, g0 IS NULL, source_members, source_tags, "
                                                "source_locator FROM stg WHERE source_native_id LIKE 'relation/8_'").fetchall()}
        _evidence_kept(stg["relation/80"], reason, [(801, "outer")])
        _evidence_kept(stg["relation/81"], reason, [(811, "outer"), (812, "inner")])
        _evidence_kept(stg["relation/82"], reason, [(821, "outer"), (822, "inner")])
        assert con.execute("SELECT count(*) FROM osm_relation_member").fetchone()[0] == fx3["member_rows"]
        assert con.execute("SELECT count(*) FROM occ WHERE source_native_id IN ('relation/80', 'relation/81', 'relation/82')").fetchone()[0] == 3
        # the others keep their polygons and holes although every vertex moved: judged against their rings on the same grid
        for rid in (31, 83, 85):
            assert rel[rid]["assembly_status"] == "built" and rel[rid]["normalised_area_reference"] == "member_rings_normalised", rid
            assert rel[rid]["normalised_area_conserved"] is True
            assert abs(rel[rid]["normalised_area_m2"] - rel[rid]["assembled_area_m2"]) > 100 * rel[rid]["area_tolerance_m2"], rid
        # what is staged for a built relation is still the SOURCE geometry, exactly as at the default grid
        assert rel[83]["assembled_area_m2"] == fx3["rel"][83]["assembled_area_m2"]
        post = res["relation_assembly"]["post_normalisation"]
        assert (post["coord_grid_deg"], post["relations_assessed"], post["topology_preserved"]) == (1e-5, 6, 3)
        assert (post["relations_excluded_topology_changed"], post["area_conserved_only_against_normalised_rings"]) == (3, 3)
        assert res["reconciliation"]["status"] == "PASS"
    finally:
        con.close()
    con, res = _stage_osm(tmp_path, fx2["raw"] / raw.OSM_PBF, "g4", grid=1e-4)
    try:
        rel = _relations(con)
        # 11 m grid: islands vanish or merge (2 polygons → 1), holes close; nothing that changed is built
        assert (rel[60]["normalised_n_polygons"], rel[60]["normalised_n_holes"]) == (1, 1)          # the 6 m island is gone
        assert (rel[71]["normalised_n_polygons"], rel[71]["normalised_n_holes"]) == (1, 0)
        assert (rel[31]["normalised_n_polygons"], rel[31]["normalised_n_holes"]) == (1, 0)          # the 5 m hole is gone
        # Relations 74 and 76 (rings that only TOUCH) are built at the default grid — 1 polygon / 2 holes and 2 polygons /
        # 1 hole (test_r2_osm_every_fixture_relation_has_its_expected_outcome) — and the 11 m grid changes both, measured
        # (M5.1c, .ci-work/m5-1c/osm): 74's two 10 m holes that touch at one vertex become ONE hole; 76's island (diagonals
        # 8 m) vanishes. Each is therefore refused for exactly that reason, with what the normalisation left recorded.
        assert (rel[74]["normalised_n_polygons"], rel[74]["normalised_n_holes"]) == (1, 1)          # 2 holes → 1
        assert (rel[76]["normalised_n_polygons"], rel[76]["normalised_n_holes"]) == (1, 1)          # 2 polygons → 1
        changed = (31, 60, 61, 71, 72, 74, 76)
        assert set(changed) == {rid for rid, (st, built) in F.R2_OSM_EXPECTED.items() if built} | {31}   # every relation built at 1e-7°
        for rid in changed:
            r = rel[rid]
            assert r["assembly_status"] == reason and r["area_conserved"] is True, rid
            assert r["normalisation_preserves_topology"] is False and r["normalised_area_conserved"] is None, rid
            assert r["n_polygons"] is None and r["n_holes"] is None, rid                             # it is not a built relation
        assert res["relation_assembly"]["status_counts"].get("built") is None
        # the rejected geometry is not staged, and the evidence of 74 and 76 stays: reason, members with their roles, tags,
        # locator, one member row and one occurrence each
        stg = {r[0]: r[1:] for r in con.execute("SELECT source_native_id, pre_reason, g0 IS NULL, source_members, source_tags, "
                                                "source_locator FROM stg WHERE source_native_id IN ('relation/74', 'relation/76')"
                                                ).fetchall()}
        _evidence_kept(stg["relation/74"], reason, [(741, "outer"), (742, "inner"), (743, "inner")])
        _evidence_kept(stg["relation/76"], reason, [(761, "outer"), (762, "inner"), (763, "outer")])
        assert con.execute("SELECT relation_id, count(*) FROM osm_relation_member WHERE relation_id IN (74, 76) "
                           "AND member_status = 'ok' GROUP BY 1 ORDER BY 1").fetchall() == [(74, 3), (76, 3)]
        assert con.execute("SELECT count(*) FROM occ WHERE source_native_id IN ('relation/74', 'relation/76')").fetchone()[0] == 2
        assert con.execute("SELECT count(*) FROM stg WHERE source_native_id LIKE 'relation/%' AND g0 IS NOT NULL").fetchone()[0] == 0
        # refusals decided before the grid are untouched by it (75 — holes sharing an edge — is invalid at any grid)
        assert {rid: r["assembly_status"] for rid, r in rel.items() if rid not in changed} == {
            32: "osm_relation_type_unsupported", **{rid: st for rid, (st, built) in F.R2_OSM_EXPECTED.items() if not built}}
        assert rel[75]["assembly_status"] == "osm_relation_geometry_invalid" and rel[75]["normalisation_preserves_topology"] is None
    finally:
        con.close()
    with pytest.raises(InventoryError, match="coord_grid_deg"):
        _stage_osm(tmp_path, fx2["raw"] / raw.OSM_PBF, "bad", grid=0)
    assert raw.snapshot(fx3["raw"]) == fx3["snapshot"]                                             # the raw extract is untouched


def test_r3_osm_normalisation_that_keeps_polygons_and_holes_but_not_area_is_excluded(fx3, tmp_path, monkeypatch):
    """Fault injection: a 'normalisation' that returns a valid geometry with the same polygons and holes but another
    area (here: grown by 1e-6° ≈ 11 cm). Counting rings cannot see it; the post-normalisation area check does."""
    monkeypatch.setattr(ingest, "reduce_precision_sql", lambda geom, grid: f"ST_Buffer({geom}, 1e-6)")
    con, res = _stage_osm(tmp_path, fx3["pbf"], "grown", reach=0.04)
    try:
        rel = _relations(con)
        for rid in (82, 83, 31):                            # relations with a hole: the hole shrank, its ring alone grew
            r = rel[rid]
            assert r["assembly_status"] == "osm_relation_area_not_conserved", rid
            assert r["area_conserved"] is True                                  # as assembled it WAS conserved
            assert r["normalisation_preserves_topology"] is True                # same polygons, same holes, valid
            assert (r["normalised_n_polygons"], r["normalised_n_holes"]) == (
                fx3["rel"][rid]["n_polygons"], fx3["rel"][rid]["n_holes"]), rid
            assert r["normalised_area_conserved"] is False and r["normalised_area_reference"] == "member_rings_normalised"
            assert abs(r["normalised_area_residual_m2"]) > 100 * r["area_tolerance_m2"], rid
            assert r["n_polygons"] is None
        reason, no_geometry = con.execute("SELECT pre_reason, g0 IS NULL FROM stg WHERE source_native_id = 'relation/83'").fetchone()
        assert reason == "osm_relation_area_not_conserved" and no_geometry
        # under the same fault relation 81's 0.2 m wide hole closed and relation 85's island grew into the edge it
        # touched (2 polygons → 1): changes of topology, reported as that
        assert rel[81]["assembly_status"] == "osm_relation_normalisation_changes_topology" and rel[81]["normalised_n_holes"] == 0
        assert rel[85]["assembly_status"] == "osm_relation_normalisation_changes_topology" and rel[85]["normalised_n_polygons"] == 1
        # relation 80 has one ring and no hole: the grown geometry IS its grown ring, so nothing contradicts the member ring
        assert rel[80]["assembly_status"] == "built" and rel[80]["normalised_area_reference"] == "member_rings_normalised"
        post = res["relation_assembly"]["post_normalisation"]
        assert post["relations_excluded_area_not_conserved_after_normalisation"] == 3
        assert (post["relations_assessed"], post["topology_preserved"], post["relations_excluded_topology_changed"]) == (6, 4, 2)
    finally:
        con.close()


def test_r3_osm_area_tolerance_admits_sub_micrometre_noise_and_nothing_larger(fx3, tmp_path, monkeypatch):
    """Fault injection into the assembly: relation 83's polygon grown by a 1e-12° (≈ 0.1 µm) and by a 1e-9° (≈ 0.1 mm)
    buffer. The first is numerical noise (inside 1e-6 m × perimeter, far outside 1e-9 × area); the second is not."""
    original = ingest._build_relation_parts
    observed = {}
    for name, grow in (("noise", 1e-12), ("error", 1e-9)):
        def grown_parts(con, grow=grow):
            original(con)
            con.execute(f"UPDATE rel_part SET part = ST_Buffer(part, {grow!r}, 1, 'CAP_ROUND', 'JOIN_MITRE', 5.0) WHERE rel_id = 83")
        monkeypatch.setattr(ingest, "_build_relation_parts", grown_parts)
        con, _ = _stage_osm(tmp_path, fx3["pbf"], name, reach=0.04)
        try:
            observed[name] = _relations(con)[83]
        finally:
            con.close()
    noise, error = observed["noise"], observed["error"]
    tol = noise["area_tolerance_m2"]
    assert tol == pytest.approx(1e-9 * noise["outer_rings_area_m2"] + 1e-6 * noise["rings_perimeter_m"], rel=1e-12)
    # ≈ 1e-7 m × the outer perimeter (160 m) minus the same on the two holes' perimeters (80 m): about 1e-5 m²
    assert 1e-9 * noise["outer_rings_area_m2"] < abs(noise["area_conservation_residual_m2"]) < tol
    assert noise["area_conserved"] is True and noise["assembly_status"] == "built"
    assert abs(error["area_conservation_residual_m2"]) > tol
    assert error["area_conserved"] is False and error["assembly_status"] == "osm_relation_area_not_conserved"
    assert error["normalisation_preserves_topology"] is None                   # refused before the normalisation check


def test_r3_osm_pipeline_run_on_a_coarser_grid_excludes_and_accounts_for_every_changed_relation(fx3, tmp_path):
    """End to end with Params.coord_grid_deg = 1e-5°: the run's own grid reaches the OSM stage, the relations it would
    have changed are rejected records with their reason and members, and the accounting has no gap."""
    cfg = _cfg(fx3["raw"], tmp_path / "out", fx3["info"], sources=("osm",), params=Params(coord_grid_deg=1e-5))
    run_dir = pipeline.Run(cfg).execute()
    con = duckdb.connect()
    try:
        con.execute("LOAD spatial")
        _views_osm = {"fp": "inventory/source_footprints/source=osm/county=nairobi.parquet", "rej": "diagnostics/rejected_records.parquet",
                      "rel": "diagnostics/osm_relations.parquet", "relm": "diagnostics/osm_relation_members.parquet"}
        for name, glob in _views_osm.items():
            con.execute(f"CREATE VIEW {name} AS SELECT * FROM read_parquet('{run_dir}/{glob}')")
        rej = dict(con.execute("SELECT source_native_id, exclusion_reason FROM rej WHERE source_native_id IN "
                               "('relation/80', 'relation/81', 'relation/82')").fetchall())
        assert rej == {f"relation/{rid}": "osm_relation_normalisation_changes_topology" for rid in (80, 81, 82)}
        members = json.loads(con.execute("SELECT source_members FROM rej WHERE source_native_id = 'relation/81'").fetchone()[0])
        assert [(m["ref"], m["role"], m["status"]) for m in members] == [(811, "outer", "ok"), (812, "inner", "ok")]
        assert con.execute("SELECT count(*) FROM fp WHERE source_native_id IN ('relation/80', 'relation/81', 'relation/82')").fetchone()[0] == 0
        # the relations that survive the coarser grid are footprints with the polygons and holes of their rings
        got = dict(con.execute("""SELECT f.source_native_id, (ST_NumGeometries(f.geometry) = r.n_polygons AND r.normalised_area_m2 = f.area_utm37s_m2)
                                  FROM fp f JOIN rel r ON r.source_element = f.source_native_id""").fetchall())
        assert got == {"relation/31": True, "relation/83": True, "relation/85": True}
        assert con.execute("SELECT count(*) FROM relm").fetchone()[0] == fx3["member_rows"]
    finally:
        con.close()
    acc = [r for r in json.loads((run_dir / "reports/source-accounting.json").read_text())["by_source"] if r["source_key"] == "osm"][0]
    ways = [w for w in fx3["info"]["osm_ways"] if w[1].get("building") not in (None, "no")]
    rels = [r for r in fx3["info"]["osm_relations"] if r[1].get("building") not in (None, "no")]
    assert acc["rows_read"] == len(ways) + len(rels)
    assert acc["rows_read"] == sum(acc[k] for k in ("outside_processing_extent", "exact_duplicate_in_source",
                                                    "variant_of_footprint_in_source", "excluded_with_reason", "included"))
    stage = json.loads((run_dir / "state.json").read_text())["stages"]["ingest:osm"]["result"]["relation_assembly"]
    assert stage["post_normalisation"]["coord_grid_deg"] == 1e-5
    assert stage["post_normalisation"]["relations_excluded_topology_changed"] == 3
    assert raw.snapshot(fx3["raw"]) == fx3["snapshot"]


# ---- R2 follow-up: small-extract assembly, run identity across releases, constrained resources --------------
class _Recording:
    """A DuckDB connection that remembers the statements executed through it (everything else passes through)."""

    def __init__(self, con):
        self._con, self.statements = con, []

    def execute(self, sql, *args):
        self.statements.append(" ".join(sql.split()))
        return self._con.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self._con, name)


def _stage_recorded(tmp_path, pbf, name, threads=2, grid=None, reach=0.04, **kw):
    con = _Recording(connect(":memory:", tmp_path / f"tmp-{name}", "1GB", threads))
    ingest.clear_source(con, "osm")
    lon, lat = F.ORIGIN["nairobi"]
    bboxes = [{"county_key": "nairobi", "w": lon - 0.01, "s": lat - 0.01, "e": lon + reach, "n": lat + reach}]
    con.statements.clear()
    return con, ingest.stage_osm(con, pbf, raw.OSM_PBF, bboxes, lambda msg: None, coord_grid_deg=grid, **kw)


def _assembly_statements(con):
    s = con.statements
    return s[next(i for i, x in enumerate(s) if "TABLE osm_mem AS" in x):
             next(i for i, x in enumerate(s) if x.startswith("DROP TABLE rel_pre")) + 1]


def test_r4_small_extract_assembly_stays_within_its_statement_budget_and_keeps_every_check(fx3, tmp_path):
    """What a small extract pays for is the number and size of the statements, not the geometry: the assembly
    step is nine statements (it was twelve), the normalisation check is part of the statement that writes
    osm_relation, and nothing about the result changed."""
    con, res = _stage_recorded(tmp_path, fx3["pbf"], "budget")
    try:
        asm = _assembly_statements(con)
        made = [x.split(" AS ")[0].split()[-1] for x in asm if x.startswith("CREATE")]
        assert made == ["osm_mem", "rel_pre", "rel_poly", "rel_hole", "rel_part", "osm_relation", "osm_relation_member"]
        assert len(asm) == 9, asm                                   # + the needs-rings count and ONE drop statement
        assert not any("UNION ALL" in x for x in asm)                # a small extract is not cut into slices
        # every check is still in the statement that writes the result — none was traded for the time
        final = next(x for x in asm if "TABLE osm_relation AS" in x)
        for needle in ("ST_ReducePrecision(g_built, 1e-07)", "ST_IsValid(gn)", "ST_NumGeometries(gn)", "ST_NumInteriorRings",
                       "ST_IsValid(g_built)", "ST_Touches(a.poly, b.poly)", "ST_Touches(a.part, b.part)",
                       f"{ingest.OSM_AREA_REL_TOLERANCE!r} * rs.outer_area + {ingest.OSM_AREA_PERIMETER_TOLERANCE_M!r} * rs.perimeter",
                       f"shared <= {ingest.OSM_RING_OVERLAP_REL_TOLERANCE!r} * smaller",
                       "osm_relation_normalisation_changes_topology", "osm_relation_area_not_conserved"):
            assert needle in final, needle
        assert (ingest.OSM_AREA_REL_TOLERANCE, ingest.OSM_AREA_PERIMETER_TOLERANCE_M, ingest.OSM_RING_OVERLAP_REL_TOLERANCE) \
            == (1e-9, 1e-6, 1e-9)
        # the rest of the stage: one way-to-node join for a small extract (not four), one accounting statement, one drop
        assert sum(1 for x in con.statements if x.startswith("INSERT INTO osm_line")) == 1
        assert sum(1 for x in con.statements if x.startswith("INSERT INTO accounting")) == 1
        assert sum(1 for x in con.statements if x.startswith("DROP TABLE IF EXISTS osm_rel")) == 1
        assert dict(con.execute("SELECT bucket, n FROM accounting WHERE source_key = 'osm'").fetchall()).keys() == {
            "rows_read", "outside_processing_extent", "exact_duplicate_in_source", "variant_of_footprint_in_source"}
        # the same rows as the fixture staged at module scope, and no working table left behind
        assert _relations(con) == fx3["rel"] and res["relation_assembly"] == fx3["result"]["relation_assembly"]
        left = {r[0] for r in con.execute("SELECT table_name FROM duckdb_tables()").fetchall()}
        assert not {t for t in left if t.startswith("rel_") or t.startswith("osm_") and t not in ("osm_relation", "osm_relation_member")}
        # at the default grid OSM coordinates are on the grid: no relation needs its rings normalised, so ONE pass
        assert sum(1 for x in asm if "TABLE osm_relation AS" in x) == 1
        assert con.execute("SELECT count(*) FROM osm_relation WHERE normalised_area_reference = 'member_rings_normalised'").fetchone()[0] == 0
    finally:
        con.close()
    # a coarser grid moves the vertices: the statement runs a second time, now with the rings normalised too —
    # and only then
    con, _ = _stage_recorded(tmp_path, fx3["pbf"], "coarse", grid=1e-5)
    try:
        asm = _assembly_statements(con)
        moved = con.execute("SELECT count(*) FROM osm_relation WHERE normalised_area_reference = 'member_rings_normalised'").fetchone()[0]
        assert moved > 0 and sum(1 for x in asm if "TABLE osm_relation AS" in x) == 2
        assert " nr AS (" in [x for x in asm if "TABLE osm_relation AS" in x][1]
        assert " nr AS (" not in [x for x in asm if "TABLE osm_relation AS" in x][0]
    finally:
        con.close()


def _many_relations(path, n, seed=11):
    """n multipolygon relations on a 60 m grid: valid shapes of two to four rings and, every ninth, a defect."""
    rng, nodes, ways, rels = random.Random(seed), {}, [], []

    def way(ring):
        refs = []
        for lon, lat in ring[:-1]:
            nodes[len(nodes) + 1] = (lon, lat)
            refs.append(len(nodes))
        ways.append((len(ways) + 1, {}, refs + [refs[0]]))
        return len(ways)
    side = int(n ** 0.5) + 1
    expected = {}
    for k in range(n):
        x, y = (k % side) * 60.0 + 20, (k // side) * 60.0 + 20
        sq = lambda dx, dy, w: F.rect("nairobi", x + dx, y + dy, w, w)   # noqa: E731
        u = rng.random()
        if k % 9 == 4:      # an inner ring outside its outer
            m, expected[k + 1] = [(way(sq(0, 0, 20)), "outer"), (way(sq(30, 30, 5)), "inner")], "osm_relation_inner_ring_outside_outer"
        elif k % 9 == 8:    # two outer rings that overlap
            m, expected[k + 1] = [(way(sq(0, 0, 20)), "outer"), (way(sq(10, 10, 20)), "outer")], "osm_relation_outer_rings_overlap"
        elif u < 0.3:
            m, expected[k + 1] = [(way(sq(0, 0, 40)), "outer"), (way(sq(10, 10, 10)), "inner")], "built"
        elif u < 0.55:
            m, expected[k + 1] = [(way(sq(0, 0, 20)), "outer"), (way(sq(25, 0, 20)), "outer"), (way(sq(5, 5, 6)), "inner")], "built"
        elif u < 0.8:
            m, expected[k + 1] = [(way(sq(0, 0, 40)), "outer"), (way(sq(5, 5, 8)), "inner"), (way(sq(22, 22, 8)), "inner")], "built"
        else:
            m, expected[k + 1] = [(way(sq(0, 0, 40)), "outer"), (way(sq(10, 10, 20)), "inner"), (way(sq(17, 17, 6)), "outer")], "built"
        rels.append((k + 1, {"type": "multipolygon", "building": "yes"}, m))
    F.write_pbf(path, nodes, ways, rels)
    return expected


def test_r4_slice_count_is_one_per_thread_and_never_more_than_the_work_is_worth():
    assert ingest.slice_count(1, 10 ** 6, 64) == 1                       # one thread: the plain statement
    assert ingest.slice_count(4, 63, 64) == 1 and ingest.slice_count(4, 0, 64) == 1
    assert ingest.slice_count(2, 400, 64) == 2 and ingest.slice_count(4, 400, 64) == 4
    assert ingest.slice_count(4, 130, 64) == 2                           # every slice has at least its minimum
    assert ingest.slice_count(4, 400, 512) == 1 and ingest.slice_count(4, 2000, 512) == 3
    assert ingest.slice_count(64, 10 ** 6, 64) == ingest.OSM_SLICE_MAX
    assert ingest._sliced(f"SELECT 1 FROM t WHERE x{ingest.SLICE_PREDICATE}", "k", 1) == "SELECT 1 FROM t WHERE x"
    two = ingest._sliced(f"SELECT 1 FROM t WHERE x{ingest.SLICE_PREDICATE}", "k", 2)
    assert two.count("UNION ALL") == 1 and "x AND (k % 2 + 2) % 2 = 0" in two and "x AND (k % 2 + 2) % 2 = 1" in two
    # every integer, negative ones included, falls in exactly one slice
    con = duckdb.connect()
    try:
        for slices in (2, 3, 8):
            hits = " + ".join(f"((k % {slices} + {slices}) % {slices} = {i})::INTEGER" for i in range(slices))
            assert con.execute(f"SELECT bool_and({hits} = 1) FROM range(-50, 50) t(k)").fetchone()[0] is True
    finally:
        con.close()


def test_r4_sliced_chunked_and_repeated_assembly_give_identical_rows(tmp_path, monkeypatch):
    """How the work is scheduled — one statement or slices across the threads, one way-to-node chunk or several,
    this execution or the next — changes no row: every column of osm_relation (the geometry and every measured
    area and perimeter, to the last bit), every member row and every staged row."""
    pbf = tmp_path / "many.osm.pbf"
    expected = _many_relations(pbf, 150)

    def rows(name, threads, grid=None, **kw):
        con, res = _stage_recorded(tmp_path, pbf, name, threads, grid, **kw)
        try:
            out = (con.execute("SELECT * EXCLUDE (geom), hex(ST_AsWKB(geom)) FROM osm_relation ORDER BY relation_id").fetchall(),
                   con.execute("SELECT * FROM osm_relation_member ORDER BY relation_id, member_index").fetchall(),
                   con.execute("SELECT footprint_id, pre_reason, hex(ST_AsWKB(g0)), source_members, source_tags FROM stg "
                               "ORDER BY footprint_id").fetchall(),
                   con.execute("SELECT * FROM accounting ORDER BY ALL").fetchall(), res["relation_assembly"]["status_counts"])
            return out, _assembly_statements(con), list(con.statements)
        finally:
            con.close()
    plain, asm, _ = rows("plain", 1)
    assert not any("UNION ALL" in x for x in asm)
    assert {r[0]: r[8] for r in plain[0]} == expected                    # column 9 of osm_relation: assembly_status
    assert plain[4] == {"built": 117, "osm_relation_inner_ring_outside_outer": 17, "osm_relation_outer_rings_overlap": 16}
    assert sum(1 for r in plain[0] if r[6] + r[7] >= 3) > 50               # rings per relation: the sums that had an order
    assert rows("again", 1)[0] == plain                                  # execution to execution
    # default thresholds, 4 threads: 150 relations are worth two normalisation slices, not yet ring slices
    four, asm, _ = rows("four", 4)
    assert four == plain
    assert next(x for x in asm if "TABLE osm_relation AS" in x).count("UNION ALL") == 1
    assert not any("UNION ALL" in x for x in asm if "TABLE rel_poly AS" in x)
    # every step sliced four ways, on four threads and on two
    monkeypatch.setattr(ingest, "OSM_RING_SLICE_MIN_RELATIONS", 8)
    monkeypatch.setattr(ingest, "OSM_NORMALISE_SLICE_MIN_RELATIONS", 8)
    sliced, asm, _ = rows("sliced", 4)
    assert sliced == plain
    assert next(x for x in asm if "TABLE rel_poly AS" in x).count("UNION ALL") == 3
    assert next(x for x in asm if "TABLE osm_relation AS" in x).count("UNION ALL") == 3
    assert "(relation_id % 4 + 4) % 4 = 3" in next(x for x in asm if "TABLE osm_relation AS" in x)
    assert rows("sliced2", 2)[0] == plain and rows("sliced8", 8)[0] == plain
    # the way-to-node join in three chunks instead of the one a small extract gets
    chunked, _, stmts = rows("chunked", 2, chunks=3)
    assert chunked == plain and sum(1 for x in stmts if x.startswith("INSERT INTO osm_line")) == 3
    # … and on a grid that moves the vertices (the second pass, with the rings normalised): sliced = plain there too
    coarse_sliced, asm, _ = rows("coarse-sliced", 4, grid=1e-5)
    assert sum(1 for x in asm if "TABLE osm_relation AS" in x) == 2
    monkeypatch.undo()
    coarse_plain = rows("coarse-plain", 1, grid=1e-5)[0]
    assert coarse_sliced == coarse_plain and coarse_plain != plain
    assert {r[8] for r in coarse_plain[0]} >= {"built", "osm_relation_inner_ring_outside_outer"}


def _identity(**over):
    base = dict(engine={"duckdb": "1.5.6", "extensions": {"spatial": {"version": "x"}}}, params=Params().as_dict(),
                sources=("google", "microsoft", "osm"), inputs={"a.csv.gz": "0" * 64}, crosscheck_boundary_sha256=None,
                code_sha256="c" * 64, pipeline_version="1.2.2")
    return pipeline.run_identity(**{**base, **over})


def test_r4_processing_run_id_is_stable_across_minor_and_patch_releases_and_follows_what_decides_the_rows():
    base = _identity()
    assert re_fullmatch(r"m4run-[0-9a-f]{16}", base["processing_run_id"]) and re_fullmatch(r"m4build-[0-9a-f]{16}", base["build_fingerprint"])
    assert _identity() == base                                                     # deterministic
    # a PATCH or MINOR release, or other code under the same release: the SAME run — but another build of it
    for other in (_identity(pipeline_version="1.2.3"), _identity(pipeline_version="1.3.0"), _identity(pipeline_version="1.99.7"),
                  _identity(code_sha256="d" * 64), _identity(pipeline_version="1.2.3", code_sha256="d" * 64)):
        assert other["processing_run_id"] == base["processing_run_id"] and other["config_sha256"] == base["config_sha256"]
        assert other["build_fingerprint"] != base["build_fingerprint"]
    # a MAJOR release is another run; so is every change of what decides the rows
    assert _identity(pipeline_version="2.0.0")["processing_run_id"] != base["processing_run_id"]
    for change in (dict(params=Params(coord_grid_deg=1e-6).as_dict()), dict(params=Params(match_iou=0.6).as_dict()),
                   dict(inputs={"a.csv.gz": "1" * 64}), dict(inputs={"a.csv.gz": "0" * 64, "b.csv.gz": "0" * 64}),
                   dict(sources=("google", "osm")), dict(crosscheck_boundary_sha256="e" * 64),
                   dict(engine={"duckdb": "1.5.7", "extensions": {"spatial": {"version": "x"}}})):
        assert _identity(**change)["processing_run_id"] != base["processing_run_id"], change
    # what is hashed says so, and the release and the grid stay on record without being (release) or while being (grid) hashed
    ident = base["identity"]
    assert ident["scheme"] == "pe-m4-run-identity/2" and ident["pipeline_compatibility"] == "1"
    assert "pipeline_version" not in ident and "code_sha256" not in ident
    assert ident["params"]["coord_grid_deg"] == 1e-7 and base["pipeline_version"] == "1.2.2"
    assert {"output_schema", "match_ruleset", "engine", "inputs", "params", "sources", "storage_crs", "metric_crs"} <= set(ident)
    assert pipeline.compatibility_line("1.2.2") == "1" and pipeline.compatibility_line("12.0.1") == "12"
    for bad in ("1.2", "v1.2.3", "1.2.3-rc1", ""):
        with pytest.raises(InventoryError, match="MAJOR.MINOR.PATCH"):
            pipeline.compatibility_line(bad)


def re_fullmatch(pattern, text):
    import re
    return re.fullmatch(pattern, text)


def _other_build(monkeypatch, version):
    """The pipeline as another release with other code (what a hardening release is to an execution of the last one)."""
    real = pipeline.code_identity()
    monkeypatch.setattr(pipeline, "PIPELINE_VERSION", version)
    monkeypatch.setattr(pipeline, "code_identity", lambda: {**real, "code_sha256": hashlib.sha256(version.encode()).hexdigest()})


def test_r4_a_patch_release_reproduces_the_run_under_the_same_id_and_compare_says_how(fx, monkeypatch, capsys):
    m0 = fx["manifest"]
    _other_build(monkeypatch, "1.2.99")
    other = pipeline.Run(_cfg(fx["raw"], fx["base"] / "out-patch", fx["info"])).execute()
    m = json.loads((other / "run-manifest.json").read_text())
    assert m["processing_run_id"] == m0["processing_run_id"] and m["config_sha256"] == m0["config_sha256"]
    assert (m0["pipeline_version"], m["pipeline_version"]) == ("1.3.1", "1.2.99")
    assert m["build_fingerprint"] != m0["build_fingerprint"] and m["code"]["code_sha256"] != m0["code"]["code_sha256"]
    # provenance: the release, the grid and what the id is a hash of are all on record
    assert m["parameters"]["coord_grid_deg"] == m0["parameters"]["coord_grid_deg"] == 1e-7
    assert m["run_identity"]["scheme"] == "pe-m4-run-identity/2" and m["run_identity"]["pipeline_compatibility"] == "1"
    assert "params" in m["run_identity"]["hashed"] and "inputs" in m["run_identity"]["hashed"]
    assert [b["event"] for b in m["builds"]] == ["start"] and m["builds"][0]["pipeline_version"] == "1.2.99"
    assert {s["pipeline_version"] for s in m["stages"].values()} == {"1.2.99"}
    con = duckdb.connect()
    try:
        assert con.execute(f"SELECT DISTINCT pipeline_version, processing_run_id FROM read_parquet("
                           f"'{other}/inventory/source_footprints/*/*.parquet')").fetchall() == [("1.2.99", m["processing_run_id"])]
    finally:
        con.close()
    rep = pipeline.compare_runs(fx["run"], other)
    assert rep["status"] == "PASS" and rep["same_processing_run_id"] and not rep["same_pipeline_version"]
    assert (rep["a"]["pipeline_version"], rep["b"]["pipeline_version"]) == ("1.3.1", "1.2.99")
    # the datasets that carry the release in a column agree apart from it — exactly those; every other one as before
    only = sorted(r["path"] for r in rep["datasets"] if r.get("content_equal_ignoring_pipeline_version"))
    assert only and all(p.startswith(("inventory/source_footprints/", "inventory/building_candidates/")) for p in only)
    assert rep["datasets_equal_only_ignoring_pipeline_version"] == len(only)
    assert rep["datasets_content_equal"] + len(only) == rep["datasets_compared"]
    assert all(r["content_equal"] != bool(r.get("content_equal_ignoring_pipeline_version")) for r in rep["datasets"])
    assert main(["compare", str(fx["run"]), str(other)]) == 0
    assert "pipeline versions: 1.3.1 vs 1.2.99" in capsys.readouterr().out
    # … and that tolerance hides nothing else: one changed value in one of those datasets fails the comparison
    tampered = fx["base"] / "out-patch-tampered" / other.name
    shutil.copytree(other, tampered)
    target = next(o for o in m["outputs"] if o["path"] in only and o["rows"] > 0 and "source_footprints" in o["path"])
    con = duckdb.connect()
    try:
        con.execute("LOAD spatial")
        con.execute(f"COPY (SELECT * REPLACE (area_utm37s_m2 + 1 AS area_utm37s_m2) FROM read_parquet('{other / target['path']}')) "
                    f"TO '{tampered / target['path']}' (FORMAT parquet)")
    finally:
        con.close()
    bad = pipeline.compare_runs(fx["run"], tampered)
    assert bad["status"] == "FAIL" and bad["same_processing_run_id"]
    assert [r["path"] for r in bad["datasets"] if r.get("content_equal_ignoring_pipeline_version") is False] == [target["path"]]
    assert main(["compare", str(fx["run"]), str(tampered)]) == 1


def test_r4_a_failed_execution_resumes_under_a_patch_release_but_not_under_a_major_one(fx, monkeypatch):
    out = fx["base"] / "out-resume-patch"
    real = matching.build_pairs

    def boom(*a, **k):
        raise RuntimeError("simulated failure in matching")
    monkeypatch.setattr(matching, "build_pairs", boom)
    with pytest.raises(RuntimeError):
        pipeline.Run(_cfg(fx["raw"], out, fx["info"])).execute()
    (failed,) = list(out.glob("m4run-*"))
    monkeypatch.setattr(matching, "build_pairs", real)
    state = json.loads((failed / "state.json").read_text())
    assert state["processing_run_id"] == fx["manifest"]["processing_run_id"]
    assert [(b["event"], b["pipeline_version"]) for b in state["builds"]] == [("start", "1.3.1")]
    assert not list(failed.glob("*.tmp"))                                   # the checkpoint is written atomically
    # a MAJOR release is another run: it cannot continue this execution
    _other_build(monkeypatch, "2.0.0")
    with pytest.raises(InventoryError, match="cannot resume .* pipeline compatibility line"):
        pipeline.Run(_cfg(fx["raw"], out, fx["info"]), resume_dir=failed).execute()
    assert json.loads((failed / "state.json").read_text()) == state        # … and left it as it was
    # the next PATCH release can — the checkpoint is still the same run's
    _other_build(monkeypatch, "1.2.3")
    done = pipeline.Run(_cfg(fx["raw"], out, fx["info"]), resume_dir=failed).execute()
    assert done == failed
    state = json.loads((failed / "state.json").read_text())
    assert state["status"] == "complete" and state["stages"]["matching"]["attempts"] == 2
    assert state["stages"]["ingest:google"]["attempts"] == 1               # completed stages were not repeated
    m = json.loads((failed / "run-manifest.json").read_text())
    assert m["processing_run_id"] == fx["manifest"]["processing_run_id"] and m["pipeline_version"] == "1.2.3"
    assert [(b["event"], b["pipeline_version"]) for b in m["builds"]] == [("start", "1.3.1"), ("resume", "1.2.3")]
    assert len({b["build_fingerprint"] for b in m["builds"]}) == 2
    # which release ran which stage is on record
    assert m["stages"]["ingest:google"]["pipeline_version"] == m["stages"]["footprints"]["pipeline_version"] == "1.3.1"
    assert m["stages"]["matching"]["pipeline_version"] == m["stages"]["export"]["pipeline_version"] == "1.2.3"
    assert "another build of the same run" in (failed / "logs" / "run.log").read_text()
    # the footprints were written before the failure, by the current release (1.3.0; "1.2.3" stands for any other build of the same MAJOR) — and the outputs equal a run that never failed
    rep = pipeline.compare_runs(fx["run"], failed)
    assert rep["status"] == "PASS" and rep["datasets_content_equal"] == rep["datasets_compared"]
    assert not rep["same_pipeline_version"] and rep["datasets_equal_only_ignoring_pipeline_version"] == 0


def test_r4_resources_fit_a_small_device_and_nothing_is_fetched_once_the_extensions_are_installed(tmp_path):
    from PE.twin.inventory import engine
    # 'auto': min(3 GB, half of physical RAM), at least 512 MB; min(4, CPUs) threads. Explicit values are kept.
    assert engine.auto_resources(physical_mb=16384, cpus=8) == ("3072MB", 4)
    assert engine.auto_resources(physical_mb=4096, cpus=4) == ("2048MB", 4)
    assert engine.auto_resources(physical_mb=2048, cpus=2) == ("1024MB", 2)
    assert engine.auto_resources(physical_mb=768, cpus=1) == ("512MB", 1)
    assert engine.auto_resources("1GB", 3, physical_mb=768, cpus=1) == ("1GB", 3)
    assert engine.auto_resources("auto", "2", physical_mb=2048, cpus=8) == ("1024MB", 2)
    mem, threads = engine.auto_resources()
    assert mem.endswith("MB") and 512 <= int(mem[:-2]) <= 3072 and 1 <= threads <= 4
    with pytest.raises(ValueError):
        engine.auto_resources("1GB", "many")
    # with the extensions in the per-user cache a session only LOADs them: no INSTALL, so no network
    rec = _Recording(duckdb.connect())
    try:
        engine.load_extensions(rec)
        assert rec.statements == ["LOAD spatial", "LOAD h3"]
        assert rec.execute("SELECT ST_AsText(ST_Point(1, 2)), h3_latlng_to_cell(0, 0, 5) IS NOT NULL").fetchone() == ("POINT (1 2)", True)
    finally:
        rec.close()

    class NotInstalledYet(_Recording):                  # the first LOAD fails once: that — only that — installs
        def execute(self, sql, *args):
            if sql == "LOAD spatial" and "LOAD spatial" not in self.statements:
                self.statements.append(sql)
                raise duckdb.IOException("Extension spatial not found")
            return super().execute(sql, *args)
    rec = NotInstalledYet(duckdb.connect())
    try:
        engine.load_extensions(rec)
        assert rec.statements == ["LOAD spatial", "INSTALL spatial", "INSTALL h3 FROM community", "LOAD spatial", "LOAD h3"]
    finally:
        rec.close()
    # a checkpoint is replaced atomically and (durable) flushed: no temporary file is left, the old content is whole
    target = tmp_path / "state" / "state.json"
    engine.write_json(target, {"status": "running", "n": 1}, durable=True)
    engine.write_json(target, {"status": "complete", "n": 2}, durable=True)
    assert json.loads(target.read_text()) == {"status": "complete", "n": 2} and [p.name for p in target.parent.iterdir()] == ["state.json"]

    class Unserialisable:
        def __str__(self):
            raise RuntimeError("cannot be written")
    with pytest.raises(RuntimeError):
        engine.write_json(target, {"x": Unserialisable()}, durable=True)
    assert json.loads(target.read_text()) == {"status": "complete", "n": 2}            # the failed write replaced nothing


# ------------------------------------------------------------------------------------------------
# M4 Stage 3 (real-data execution): consolidate_occurrences at county scale
# ------------------------------------------------------------------------------------------------
# The first real three-county execution failed in ingest:google with DuckDB's OutOfMemoryException: the
# attribute-agreement aggregate kept ordered / DISTINCT lists for every footprint (4,761,336 of them, each with
# a single occurrence), state that cannot spill. It is now evaluated only for footprints with several
# occurrences. These tests fix the two things that must hold: the rows are the ones the aggregate over ALL
# footprints gives, and a source of single-occurrence footprints fits a small memory limit.
def _s3_aggregate_over_all_footprints(source_key: str) -> str:
    """The statement as it was before Stage 3 — every footprint through the aggregate (the reference result)."""
    attrs = ingest.OCC_ATTRIBUTES
    agreed = ", ".join(f"CASE WHEN count(DISTINCT coalesce({a}::VARCHAR, '<NULL>')) = 1 THEN min({a}) END AS {a}" for a in attrs)
    conflicts = "list_filter([" + ", ".join(
        f"CASE WHEN count(DISTINCT coalesce({a}::VARCHAR, '<NULL>')) > 1 THEN '{a}' END" for a in attrs) + "], x -> x IS NOT NULL)"
    values = "to_json(map_from_entries(list_filter([" + ", ".join(
        f"{{'key': '{a}', 'value': CASE WHEN count(DISTINCT coalesce({a}::VARCHAR, '<NULL>')) > 1 "
        f"THEN to_json(list(DISTINCT {a} ORDER BY {a} NULLS FIRST)) END}}" for a in attrs) + "], x -> x.value IS NOT NULL)))::VARCHAR"
    return f"""SELECT footprint_id, count(*) AS n, list(DISTINCT source_file ORDER BY source_file) AS files,
                      count(*) FILTER (WHERE occurrence_role = 'exact_duplicate_in_source') AS n_dup,
                      count(*) FILTER (WHERE occurrence_role = 'variant_of_footprint_in_source') AS n_var,
                      {agreed}, {conflicts} AS conflicts, {values} AS vals
               FROM occ WHERE source_key = '{source_key}' GROUP BY footprint_id"""


def _s3_stage(con, occurrences):
    """occurrences: (footprint_id, file, row, record_sha256, confidence, area, height, lat, lon, properties)."""
    con.execute(ingest.STG_DDL)
    con.execute(ingest.OCC_DDL)
    con.execute(ingest.ACC_DDL)
    con.executemany(
        "INSERT INTO occ VALUES ('google', ?, ? || '#csv_data_row:' || ?, ?, '183', 'csv_data_row', ?, 'csv_data_row:' || ?, "
        "'6GCRMQPX+XX', ?, ?, ?, ?, ?, ?, ?, NULL, NULL)",
        [[fid, f, row, f, row, row, sha, conf, area, height, lat, lon, props]
         for fid, f, row, sha, conf, area, height, lat, lon, props in occurrences])
    # staging writes one stg row per (footprint key, file); consolidate keeps the primary occurrence's
    con.execute(f"""INSERT INTO stg ({ingest.STG_COLS})
                    SELECT 'google', footprint_id, source_file, '183', '6GCRMQPX+XX', NULL, ST_Point(36.8, -1.3), 'x', NULL,
                           NULL, NULL, NULL, NULL, 'csv_data_row:' || min(locator_value), arg_min(record_sha256, locator_value), NULL
                    FROM occ GROUP BY footprint_id, source_file""")


def test_s3_consolidate_occurrences_gives_the_rows_of_the_aggregate_over_all_footprints(tmp_path):
    con = connect(":memory:", tmp_path / "t", "512MB", 2)
    try:
        _s3_stage(con, [
            # one occurrence each — values, a NULL attribute, all attributes NULL
            ("gob:single", "a.csv.gz", 1, "s1", 0.81, 40.0, None, -1.30, 36.80, None),
            ("gob:single_null_conf", "a.csv.gz", 2, "s2", None, 12.5, None, -1.31, 36.81, None),
            ("gob:single_all_null", "b.csv.gz", 1, "s3", None, None, None, None, None, None),
            ("gob:single_props", "b.csv.gz", 2, "s4", 0.9, 30.0, 7.5, -1.32, 36.82, '{"height":7.5}'),
            # byte-identical copies: in one file, and across two files
            ("gob:dup_same_file", "a.csv.gz", 3, "d1", 0.77, 55.0, None, -1.33, 36.83, None),
            ("gob:dup_same_file", "a.csv.gz", 9, "d1", 0.77, 55.0, None, -1.33, 36.83, None),
            ("gob:dup_two_files", "a.csv.gz", 4, "d2", 0.70, 20.0, None, -1.34, 36.84, None),
            ("gob:dup_two_files", "b.csv.gz", 3, "d2", 0.70, 20.0, None, -1.34, 36.84, None),
            # variants: another confidence; a value against NULL; three rows, one a copy; agreeing values, other bytes
            ("gob:var_conf", "a.csv.gz", 5, "v1", 0.66, 80.0, None, -1.35, 36.85, None),
            ("gob:var_conf", "a.csv.gz", 6, "v2", 0.91, 80.0, None, -1.35, 36.85, None),
            ("gob:var_null", "a.csv.gz", 7, "v3", 0.88, None, None, -1.36, 36.86, None),
            ("gob:var_null", "b.csv.gz", 4, "v4", 0.88, 33.0, None, -1.36, 36.86, None),
            ("gob:var_three", "a.csv.gz", 8, "v5", 0.75, 60.0, 3.0, -1.37, 36.87, '{"height":3.0}'),
            ("gob:var_three", "b.csv.gz", 5, "v5", 0.75, 60.0, 3.0, -1.37, 36.87, '{"height":3.0}'),
            ("gob:var_three", "b.csv.gz", 6, "v6", 0.75, 61.0, 9.0, -1.37, 36.87, '{"height":9.0}'),
            ("gob:var_same_values", "a.csv.gz", 10, "v7", 0.8, 44.0, None, -1.38, 36.88, None),
            ("gob:var_same_values", "a.csv.gz", 11, "v8", 0.8, 44.0, None, -1.38, 36.88, None),
        ])
        ingest.consolidate_occurrences(con, "google")
        reference = con.execute(f"""
            SELECT footprint_id, n, files, len(files), n_dup, n_var, source_confidence, source_area_m2, source_height_m,
                   conflicts, CASE WHEN len(conflicts) > 0 THEN vals END
            FROM ({_s3_aggregate_over_all_footprints('google')}) ORDER BY 1""").fetchall()
        got = con.execute("""
            SELECT footprint_id, source_occurrences, source_files, source_file_count, exact_duplicate_occurrences,
                   variant_occurrences, source_confidence, source_area_m2, source_height_m, source_attribute_conflicts,
                   source_attribute_values FROM stg ORDER BY 1""").fetchall()
        assert got == reference and len(got) == 10                         # one row per footprint key, nothing chosen
        by_id = {r[0]: r for r in got}
        assert by_id["gob:single"][1:] == (1, ["a.csv.gz"], 1, 0, 0, 0.81, 40.0, None, [], None)
        assert by_id["gob:single_all_null"][1:] == (1, ["b.csv.gz"], 1, 0, 0, None, None, None, [], None)
        assert by_id["gob:dup_two_files"][1:6] == (2, ["a.csv.gz", "b.csv.gz"], 2, 1, 0) and by_id["gob:dup_two_files"][9] == []
        assert by_id["gob:var_conf"][4:7] == (0, 1, None) and by_id["gob:var_conf"][9] == ["source_confidence"]
        assert json.loads(by_id["gob:var_conf"][10]) == {"source_confidence": [0.66, 0.91]}
        assert by_id["gob:var_null"][9] == ["source_area_m2"] and by_id["gob:var_null"][7] is None      # NULL is a value
        assert by_id["gob:var_three"][1:6] == (3, ["a.csv.gz", "b.csv.gz"], 2, 1, 1)
        assert by_id["gob:var_three"][9] == ["source_area_m2", "source_height_m", "source_properties"]
        assert by_id["gob:var_same_values"][4:6] == (0, 1) and by_id["gob:var_same_values"][9] == []
        roles = dict(con.execute("SELECT occurrence_role, count(*) FROM occ GROUP BY 1").fetchall())
        assert roles == {"primary": 10, "exact_duplicate_in_source": 3, "variant_of_footprint_in_source": 4}
        acc = dict(con.execute("SELECT source_file || '|' || bucket, n FROM accounting").fetchall())
        assert acc == {"a.csv.gz|exact_duplicate_in_source": 1, "b.csv.gz|exact_duplicate_in_source": 2,
                       "a.csv.gz|variant_of_footprint_in_source": 2, "b.csv.gz|variant_of_footprint_in_source": 2}
    finally:
        con.close()


S3_INGEST_MEMORY = {"footprints": 300_000, "memory_limit": "256MB", "threads": 2}


def test_s3_consolidate_occurrences_of_single_occurrence_footprints_fits_a_small_memory_limit(tmp_path, record_testsuite_property):
    """Synthetic regression evidence for the ingestion fix (it is not a county-scale proof): 300 000 footprints of
    which 299 992 have one occurrence, under a 256 MB DuckDB limit on 2 threads, on a file database. Only footprints
    with several occurrences reach the ordered / DISTINCT aggregate, so its state is proportional to them — and the
    eight that do (variants, byte-identical copies in another file, both at once) still get the full duplicate and
    conflict treatment.

    The aggregate over ALL footprints — the statement before Stage 3 — is then run on the same occurrences under
    the same limit. It ran out of memory there when the defect was diagnosed and when this test was written, but
    that depends on the machine and the DuckDB version, so nothing is asserted about it; where it completes, the
    captured working table must equal it completely. Size, limit, runtimes and both outcomes go to the JUnit report."""
    n, limit, threads = (S3_INGEST_MEMORY[k] for k in ("footprints", "memory_limit", "threads"))
    con = _S3Capture(connect(tmp_path / "w.duckdb", tmp_path / "tmp", limit, threads), keep=("occ_agg",))
    try:
        con.execute(ingest.STG_DDL)
        con.execute(ingest.OCC_DDL)
        con.execute(ingest.ACC_DDL)
        con.execute(f"""
            INSERT INTO occ
            SELECT 'google', 'gob:' || lpad(i::VARCHAR, 20, '0'), 'f.csv.gz#csv_data_row:' || i, 'f.csv.gz', '183', 'csv_data_row',
                   i, 'csv_data_row:' || i, '6GCRMQPX+' || i, sha256(i::VARCHAR), 0.7 + (i % 30) / 100.0, 10.0 + i % 500, NULL,
                   -1.2 + i * 1e-7, 36.8 + i * 1e-7, NULL, NULL, NULL
            FROM range(1, {n} + 1) t(i)""")

        def more(where, file, shift, replace):            # further occurrences of footprints that already have one
            con.execute(f"""
                INSERT INTO occ SELECT * REPLACE ('{file}#csv_data_row:' || (locator_value + {shift}) AS occurrence_key,
                                                  '{file}' AS source_file, locator_value + {shift} AS locator_value,
                                                  'csv_data_row:' || (locator_value + {shift}) AS source_locator{replace})
                FROM occ WHERE source_file = 'f.csv.gz' AND locator_value <= {n} AND {where}""")
        # footprints 1–3: a second, different row (another confidence) — a variant with a conflict
        more("locator_value BETWEEN 1 AND 3", "f.csv.gz", 1_000_000, ", 'v' || record_sha256 AS record_sha256, 0.99 AS source_confidence")
        # footprints 4–6: a byte-identical copy in another file — an exact duplicate, no conflict
        more("locator_value BETWEEN 4 AND 6", "g.csv.gz", 0, "")
        # footprints 7–8: a copy in another file AND a variant whose confidence and area both differ
        more("locator_value BETWEEN 7 AND 8", "g.csv.gz", 0, "")
        more("locator_value BETWEEN 7 AND 8", "g.csv.gz", 2_000_000,
             ", 'w' || record_sha256 AS record_sha256, NULL AS source_confidence, 1.5 AS source_area_m2")
        con.execute(f"""INSERT INTO stg ({ingest.STG_COLS})
                        SELECT 'google', footprint_id, source_file, '183', NULL, NULL, ST_Point(36.8, -1.2), 'x', NULL, NULL, NULL,
                               NULL, NULL, 'csv_data_row:' || min(locator_value), NULL, NULL FROM occ GROUP BY footprint_id, source_file""")
        occurrences = con.execute("SELECT count(*) FROM occ").fetchone()[0]
        assert occurrences == n + 3 + 3 + 4
        t0 = time.monotonic()
        ingest.consolidate_occurrences(con, "google")
        seconds = round(time.monotonic() - t0, 2)
        assert con.execute("""SELECT count(*), sum(source_occurrences), count(*) FILTER (WHERE len(source_attribute_conflicts) > 0),
                                     count(*) FILTER (WHERE source_occurrences = 1 AND source_confidence IS NOT NULL
                                                      AND source_files = ['f.csv.gz'] AND source_attribute_values IS NULL
                                                      AND exact_duplicate_occurrences = 0 AND variant_occurrences = 0)
                              FROM stg""").fetchone() == (n, occurrences, 5, n - 8)
        assert con.dropped["occ_multi"] == 8 and con.dropped["occ_agg"] == n          # eight went through the aggregate
        multi = {int(r[0][4:]): r[1:] for r in con.execute("""
            SELECT footprint_id, source_occurrences, source_files, exact_duplicate_occurrences, variant_occurrences,
                   source_confidence, source_area_m2, source_attribute_conflicts, source_attribute_values
            FROM stg WHERE source_occurrences > 1""").fetchall()}
        assert sorted(multi) == [1, 2, 3, 4, 5, 6, 7, 8]
        for i in (1, 2, 3):
            assert multi[i][:5] == (2, ["f.csv.gz"], 0, 1, None) and multi[i][5] == 10.0 + i and multi[i][6] == ["source_confidence"]
            assert json.loads(multi[i][7]) == {"source_confidence": [0.7 + i / 100.0, 0.99]}
        for i in (4, 5, 6):
            assert multi[i] == (2, ["f.csv.gz", "g.csv.gz"], 1, 0, 0.7 + i / 100.0, 10.0 + i, [], None)
        for i in (7, 8):
            assert multi[i][:6] == (3, ["f.csv.gz", "g.csv.gz"], 1, 1, None, None)
            assert multi[i][6] == ["source_confidence", "source_area_m2"]
            assert json.loads(multi[i][7]) == {"source_confidence": [None, 0.7 + i / 100.0], "source_area_m2": [1.5, 10.0 + i]}
        assert sorted(con.execute("SELECT source_file, bucket, n FROM accounting").fetchall()) == [
            ("f.csv.gz", "variant_of_footprint_in_source", 3), ("g.csv.gz", "exact_duplicate_in_source", 5),
            ("g.csv.gz", "variant_of_footprint_in_source", 2)]
        assert con.execute("SELECT count(*) FROM stg WHERE source_file <> 'f.csv.gz'").fetchone()[0] == 0   # the primary's row only
        assert con.execute("SELECT count(*) FROM duckdb_tables() WHERE table_name IN ('occ_agg', 'occ_multi', 'occ_roled')").fetchone()[0] == 0
        t0 = time.monotonic()
        try:
            con.execute(f"CREATE TABLE occ_agg_ref AS {_s3_aggregate_over_all_footprints('google')}")
            reference = "completed"
        except duckdb.Error as exc:                       # typically OutOfMemoryException — recorded, never required
            reference = type(exc).__name__
        ref_seconds = round(time.monotonic() - t0, 2)
        if reference == "completed":
            d = _s3_table_diff(con, "occ_agg_ref", "occ_agg_seen")
            assert d["equal"], d
        for k, v in {"footprints": n, "occurrences": occurrences, "multi_occurrence_footprints": 8, "memory_limit": limit,
                     "threads": threads, "optimised": "completed", "optimised_seconds": seconds,
                     "reference_aggregate_over_all_footprints": reference, "reference_seconds": ref_seconds}.items():
            record_testsuite_property(f"s3_ingest_{k}", v)
    finally:
        con.close()


def _s3_candidate_inputs(con, n: int) -> None:
    """Minimal `footprint`, `match_pair`, `coverage_flag` and `shared_origin_pair` tables for build_candidates:
    n included footprints in a row (google, microsoft, osm in turn); every third triple is linked 'likely_same'
    (a three-source candidate), one pair is a review link between two candidates, one footprint has a coverage flag."""
    con.execute(f"""
        CREATE TABLE footprint AS
        SELECT 'fp:' || lpad(i::VARCHAR, 9, '0') AS footprint_id,
               CASE i % 3 WHEN 0 THEN 'google' WHEN 1 THEN 'microsoft' ELSE 'osm' END AS source_key,
               'footprints.x' AS source_id, 'licence:' || (i % 3) AS licence_id, 'nairobi' AS county_key, 'within' AS county_relation,
               'included' AS status, CASE WHEN i % 3 = 0 THEN 0.7 + (i % 30) / 100.0 END AS source_confidence,
               CASE WHEN i = 5 THEN ['source_confidence'] ELSE []::VARCHAR[] END AS source_attribute_conflicts,
               ST_Point(36.8 + i * 1e-6, -1.3) AS geometry, sha256(i::VARCHAR) AS geometry_sha256, 25.0 AS area_m2,
               36.8 + i * 1e-6 AS centroid_lon, -1.3 AS centroid_lat, 'r5' AS h3_r5, 'r9' AS h3_r9, 'r12' AS h3_r12,
               'm4run-0000000000000000' AS processing_run_id, '0.0.0' AS pipeline_version
        FROM range({n}) t(i)""")
    con.execute("""
        CREATE TABLE match_pair AS
        SELECT 'fp:' || lpad(a::VARCHAR, 9, '0') AS a_footprint_id, 'fp:' || lpad(b::VARCHAR, 9, '0') AS b_footprint_id,
               band AS match_band, 0.9 AS match_confidence, 0.8 AS iou, 1.0 AS centroid_distance_m,
               false AS geometry_conflict, false AS likely_duplicate
        FROM (SELECT i AS a, i + 1 AS b, 'likely_same' AS band FROM range(0, 900, 9) t(i)
              UNION ALL SELECT i, i + 2, 'likely_same' FROM range(0, 900, 9) t(i)
              UNION ALL SELECT i + 1, i + 2, 'likely_same' FROM range(0, 900, 9) t(i)
              UNION ALL SELECT 3, 4, 'review')""")
    con.execute("CREATE TABLE coverage_flag AS SELECT 'fp:000000007' AS footprint_id")
    con.execute("CREATE TABLE shared_origin_pair AS SELECT 'fp:000000000' AS a_footprint_id, 'fp:000000001' AS b_footprint_id")


def test_s3_build_candidates_materialises_each_candidate_aggregate_on_its_own(tmp_path):
    """As CTEs of one statement the eight per-candidate aggregates were evaluated together and ran out of memory on
    the real three-county data (4,563,860 candidates; at 3 GB, and at 5 GB). Each is now a statement of its own, and
    the statement that writes `candidate` only joins them. The results are those of the fixture: statuses, sources,
    licences, review reasons, representative member."""
    n = 3_000
    con = _Recording(connect(":memory:", tmp_path / "tmp", "512MB", 2))
    try:
        _s3_candidate_inputs(con, n)
        con.statements.clear()
        res = matching.build_candidates(con, Params(), "m4run-0000000000000000")
        assert res["candidates"] == n - 200                               # 100 triples → 100 candidates of three members
        assert dict(con.execute("SELECT candidate_status, count(*) FROM candidate GROUP BY 1").fetchall()) == {
            "single_source": n - 300, "multi_source_consistent": 100}
        triple = con.execute("""SELECT member_count, n_sources, member_sources, member_licence_ids, representative_footprint_id,
                                       source_corroboration, shared_origin_links, review_required, detection_confidence
                                FROM candidate c JOIN candidate_member m USING (candidate_id)
                                WHERE m.footprint_id = 'fp:000000000'""").fetchone()
        assert triple == (3, 3, ["google", "microsoft", "osm"], ["licence:0", "licence:1", "licence:2"], "fp:000000000",
                          "multi_source_qualified_suspected_shared_origin", 1, False, 0.7)
        by_member = {r[0]: r[1:] for r in con.execute("""
            SELECT m.footprint_id, c.member_count, c.member_sources, c.review_reasons, c.review_links, c.detection_confidence
            FROM candidate c JOIN candidate_member m USING (candidate_id)
            WHERE m.footprint_id IN ('fp:000000003', 'fp:000000004', 'fp:000000005', 'fp:000000007', 'fp:000000013')""").fetchall()}
        assert by_member["fp:000000003"] == (1, ["google"], ["review_band_link_to_other_candidate"], 1, 0.73)
        assert by_member["fp:000000004"] == (1, ["microsoft"], ["review_band_link_to_other_candidate"], 1, None)
        assert by_member["fp:000000005"] == (1, ["osm"], ["source_attribute_conflict"], 0, None)
        assert by_member["fp:000000007"] == (1, ["microsoft"], ["possible_merged_footprint"], 0, None)
        assert by_member["fp:000000013"] == (1, ["microsoft"], [], 0, None)
        assert con.execute("SELECT count(*), count(DISTINCT candidate_id) FROM candidate_member").fetchone() == (n, n - 200)
        assert con.execute("SELECT count(*) FROM duckdb_tables() WHERE table_name LIKE 'cand\\_%' ESCAPE '\\'").fetchone()[0] == 0
        parts = ["mem", "intra", "ext", "cov", "so", "ac", "det", "lic"]
        made = [st.split()[5] for st in con.statements if st.startswith("CREATE OR REPLACE TEMP TABLE cand_")]
        assert made == [f"cand_{p}" for p in parts]                        # one statement each, in this order
        (final,) = [st for st in con.statements if st.startswith("CREATE OR REPLACE TABLE candidate AS")]
        assert con.statements.index(final) > max(con.statements.index(st) for st in con.statements
                                                 if st.startswith("CREATE OR REPLACE TEMP TABLE cand_"))
        # the final statement aggregates nothing: no GROUP BY, no DISTINCT list, and every part is read from its table
        assert "GROUP BY" not in final and "DISTINCT" not in final and all(f"cand_{p} " in final for p in parts)
    finally:
        con.close()


# ------------------------------------------------------------------------------------------------
# M4 Stage 3 hardening: differential equivalence and bounded memory of the two memory fixes
# ------------------------------------------------------------------------------------------------
# What these tests are evidence of: on ARTIFICIAL inputs, the optimised statements give exactly the rows and column
# types of the statements they replaced, and they complete under a small DuckDB memory limit. They are regression
# evidence. They do not show that a county — let alone a larger extent — fits a given machine; the evidence for the
# real data is the Stage 3 execution record (twin/inventory/README.md).
def _s3_columns(con, table: str) -> list[tuple]:
    return [(r[0], r[1]) for r in con.execute(f"DESCRIBE {table}").fetchall()]


def _s3_table_diff(con, a: str, b: str) -> dict:
    """Every column and every row of two tables, in both directions. Column names, order and types are compared as
    they are; rows are compared as multisets (EXCEPT ALL: a missing, an additional and a repeated row all show), with
    a geometry compared by its WKB bytes. NULLs compare equal to NULLs."""
    ca, cb = _s3_columns(con, a), _s3_columns(con, b)
    sel = ", ".join(f'hex(ST_AsWKB("{c}")) AS "{c}"' if t.startswith("GEOMETRY") else f'"{c}"' for c, t in ca)
    out = {"columns_a": ca, "columns_b": cb, "columns_equal": ca == cb,
           "rows_a": con.execute(f"SELECT count(*) FROM {a}").fetchone()[0],
           "rows_b": con.execute(f"SELECT count(*) FROM {b}").fetchone()[0], "only_in_a": None, "only_in_b": None}
    if ca == cb:
        out["only_in_a"] = con.execute(f"SELECT count(*) FROM (SELECT {sel} FROM {a} EXCEPT ALL SELECT {sel} FROM {b})").fetchone()[0]
        out["only_in_b"] = con.execute(f"SELECT count(*) FROM (SELECT {sel} FROM {b} EXCEPT ALL SELECT {sel} FROM {a})").fetchone()[0]
    out["equal"] = bool(out["columns_equal"] and out["rows_a"] == out["rows_b"] and out["only_in_a"] == 0 and out["only_in_b"] == 0)
    return out


def _s3_reference_build_candidates(con, params: Params, run_id: str, max_iter: int = 64) -> dict:
    """matching.build_candidates as it was BEFORE Stage 3 (commit a71eb47), verbatim: the clustering, the member table and
    the candidate table written by ONE statement whose eight per-candidate aggregates are CTEs. Test-only reference for
    the differential tests below — production has one implementation (the sequential one)."""
    con.execute("""CREATE OR REPLACE TEMP TABLE edge AS
                   SELECT a_footprint_id AS a, b_footprint_id AS b FROM match_pair WHERE match_band = 'likely_same'
                   UNION ALL SELECT b_footprint_id, a_footprint_id FROM match_pair WHERE match_band = 'likely_same'""")
    con.execute("CREATE OR REPLACE TEMP TABLE label AS SELECT DISTINCT a AS id, a AS lab FROM edge")
    iterations = 0
    while True:
        iterations += 1
        if iterations > max_iter:
            raise InventoryError(f"candidate clustering did not converge in {max_iter} iterations")
        con.execute("""CREATE OR REPLACE TEMP TABLE label2 AS
                       SELECT l.id, least(l.lab, coalesce(min(n.lab), l.lab)) AS lab
                       FROM label l LEFT JOIN edge e ON e.a = l.id LEFT JOIN label n ON n.id = e.b GROUP BY l.id, l.lab""")
        changed = con.execute("SELECT count(*) FROM label l JOIN label2 n USING (id) WHERE l.lab <> n.lab").fetchone()[0]
        con.execute("DROP TABLE label")
        con.execute("ALTER TABLE label2 RENAME TO label")
        if changed == 0:
            break
    prio = "CASE f.source_key " + " ".join(f"WHEN {sql_str(s)} THEN {i}" for i, s in enumerate(params.representative_priority)) \
           + " ELSE 99 END"
    con.execute(f"""
        CREATE OR REPLACE TABLE candidate_member AS
        WITH m AS (SELECT f.footprint_id, f.source_key, f.county_key, coalesce(l.lab, f.footprint_id) AS lab,
                          {prio} AS prio, f.source_confidence
                   FROM footprint f LEFT JOIN label l ON l.id = f.footprint_id WHERE f.status = 'included'),
        k AS (SELECT lab, 'm4cand:' || {sql_str(run_id[-12:])} || ':' ||
                          left(sha256(string_agg(footprint_id, '|' ORDER BY footprint_id)), 20) AS candidate_id
              FROM m GROUP BY lab)
        SELECT k.candidate_id, m.county_key, m.footprint_id, m.source_key,
               row_number() OVER (PARTITION BY m.lab ORDER BY m.prio, m.source_confidence DESC NULLS LAST, m.footprint_id) = 1
                   AS is_representative
        FROM m JOIN k USING (lab)""")
    con.execute("DROP TABLE label")
    con.execute("DROP TABLE edge")
    con.execute(f"""
        CREATE OR REPLACE TABLE candidate AS
        WITH mem AS (
            SELECT candidate_id, count(*) AS member_count, count(DISTINCT source_key) AS n_sources,
                   list(DISTINCT source_key ORDER BY source_key) AS member_sources,
                   max(cnt_src) AS max_members_per_source
            FROM (SELECT *, count(*) OVER (PARTITION BY candidate_id, source_key) AS cnt_src FROM candidate_member)
            GROUP BY candidate_id),
        intra AS (   -- pairs with both ends in the candidate
            SELECT ma.candidate_id, count(*) AS n_pairs, count(*) FILTER (WHERE p.match_band = 'likely_same') AS n_same,
                   min(p.match_confidence) AS min_conf, min(p.iou) AS min_iou, max(p.centroid_distance_m) AS max_cd
            FROM match_pair p JOIN candidate_member ma ON ma.footprint_id = p.a_footprint_id
                 JOIN candidate_member mb ON mb.footprint_id = p.b_footprint_id AND mb.candidate_id = ma.candidate_id
            GROUP BY ma.candidate_id),
        ext AS (     -- links leaving the candidate
            SELECT candidate_id, count(*) FILTER (WHERE match_band = 'review') AS n_review,
                   count(*) FILTER (WHERE geometry_conflict) AS n_conflict,
                   count(*) FILTER (WHERE likely_duplicate) AS n_dup
            FROM (SELECT ma.candidate_id, p.match_band, p.geometry_conflict, p.likely_duplicate
                  FROM match_pair p JOIN candidate_member ma ON ma.footprint_id = p.a_footprint_id
                       JOIN candidate_member mb ON mb.footprint_id = p.b_footprint_id WHERE mb.candidate_id <> ma.candidate_id
                  UNION ALL
                  SELECT mb.candidate_id, p.match_band, p.geometry_conflict, p.likely_duplicate
                  FROM match_pair p JOIN candidate_member ma ON ma.footprint_id = p.a_footprint_id
                       JOIN candidate_member mb ON mb.footprint_id = p.b_footprint_id WHERE mb.candidate_id <> ma.candidate_id)
            GROUP BY candidate_id),
        cov AS (SELECT m.candidate_id, count(*) AS n_cov FROM coverage_flag c JOIN candidate_member m USING (footprint_id)
                GROUP BY m.candidate_id),
        so AS (SELECT ma.candidate_id, count(*) AS n_so
               FROM shared_origin_pair s JOIN candidate_member ma ON ma.footprint_id = s.a_footprint_id
                    JOIN candidate_member mb ON mb.footprint_id = s.b_footprint_id AND mb.candidate_id = ma.candidate_id
               GROUP BY ma.candidate_id),
        ac AS (SELECT m.candidate_id, count(*) AS n_ac FROM candidate_member m JOIN footprint f USING (footprint_id)
               WHERE len(f.source_attribute_conflicts) > 0 GROUP BY m.candidate_id),
        det AS (SELECT m.candidate_id, max(f.source_confidence) AS detection_confidence
                FROM candidate_member m JOIN footprint f USING (footprint_id) GROUP BY m.candidate_id),
        lic AS (SELECT m.candidate_id, list(DISTINCT f.licence_id ORDER BY f.licence_id) AS member_licence_ids
                FROM candidate_member m JOIN footprint f USING (footprint_id) GROUP BY m.candidate_id),
        st AS (
            SELECT mem.*, coalesce(i.n_pairs, 0) AS n_pairs, coalesce(i.n_same, 0) AS n_same, i.min_conf, i.min_iou, i.max_cd,
                   coalesce(e.n_review, 0) AS n_review, coalesce(e.n_conflict, 0) AS n_conflict, coalesce(e.n_dup, 0) AS n_dup,
                   coalesce(c.n_cov, 0) AS n_cov, coalesce(so.n_so, 0) AS n_so, coalesce(ac.n_ac, 0) AS n_ac,
                   CASE WHEN mem.member_count = 1 THEN 'single_source'
                        WHEN coalesce(i.n_same, 0) = mem.member_count * (mem.member_count - 1) / 2 AND mem.max_members_per_source = 1
                             THEN 'multi_source_consistent'
                        WHEN coalesce(i.n_same, 0) = mem.member_count * (mem.member_count - 1) / 2 AND mem.n_sources = 1
                             THEN 'within_source_duplicate'
                        ELSE 'ambiguous' END AS candidate_status
            FROM mem LEFT JOIN intra i USING (candidate_id) LEFT JOIN ext e USING (candidate_id) LEFT JOIN cov c USING (candidate_id)
                 LEFT JOIN so USING (candidate_id) LEFT JOIN ac USING (candidate_id))
        SELECT st.candidate_id, f.county_key, f.county_relation,
               f.geometry, f.geometry_sha256, 'representative_member_geometry_unmodified' AS geometry_basis,
               f.footprint_id AS representative_footprint_id, f.source_key AS representative_source_key,
               f.source_id AS representative_source_id, f.licence_id AS representative_licence_id,
               lic.member_licence_ids, st.member_count, st.n_sources, st.member_sources,
               st.candidate_status,
               list_filter([CASE WHEN st.candidate_status = 'ambiguous' THEN 'ambiguous_grouping' END,
                            CASE WHEN st.candidate_status = 'within_source_duplicate' THEN 'likely_duplicate_in_source' END,
                            CASE WHEN st.n_review > 0 THEN 'review_band_link_to_other_candidate' END,
                            CASE WHEN st.n_conflict > 0 THEN 'conflicting_source_geometry' END,
                            CASE WHEN st.n_dup > 0 THEN 'likely_duplicate_of_other_candidate' END,
                            CASE WHEN st.n_cov > 0 THEN 'possible_merged_footprint' END,
                            CASE WHEN st.n_ac > 0 THEN 'source_attribute_conflict' END], x -> x IS NOT NULL) AS review_reasons,
               (st.candidate_status IN ('ambiguous', 'within_source_duplicate') OR st.n_review > 0 OR st.n_conflict > 0
                OR st.n_dup > 0 OR st.n_cov > 0 OR st.n_ac > 0) AS review_required,
               det.detection_confidence,
               CASE WHEN det.detection_confidence IS NULL THEN NULL ELSE 'google source_model_confidence (max over members)' END
                   AS detection_confidence_basis,
               st.min_conf AS match_confidence, st.min_iou AS min_member_iou, st.max_cd AS max_member_centroid_distance_m,
               st.n_review AS review_links, st.n_conflict AS conflict_links,
               st.n_so AS shared_origin_links,
               CASE WHEN st.n_sources = 1 THEN 'single_source'
                    WHEN st.n_so > 0 THEN 'multi_source_qualified_suspected_shared_origin'
                    ELSE 'multi_source_no_shared_origin_signal' END AS source_corroboration,
               f.area_m2, f.centroid_lon, f.centroid_lat, f.h3_r5, f.h3_r9, f.h3_r12,
               NULL::DOUBLE AS height_m, 'unknown' AS height_status,
               NULL::VARCHAR AS stratum_provisional,
               'provisional_candidate_not_a_permanent_identity' AS identity_status,
               'unreviewed' AS review_state, 'NOT ASSESSED' AS quality,
               f.processing_run_id, f.pipeline_version
        FROM st JOIN candidate_member m ON m.candidate_id = st.candidate_id AND m.is_representative
             JOIN footprint f ON f.footprint_id = m.footprint_id
             JOIN det ON det.candidate_id = st.candidate_id JOIN lic ON lic.candidate_id = st.candidate_id""")
    n, nd = con.execute("SELECT count(*), count(DISTINCT candidate_id) FROM candidate").fetchone()
    if n != nd:
        raise InventoryError("candidate_id is not unique — refusing to continue")
    return {"cluster_iterations": iterations, "candidates": n}


S3_CANDIDATE_INPUT_TABLES = ("footprint", "match_pair", "coverage_flag", "shared_origin_pair")
S3_CANDIDATE_PARTS = ("mem", "intra", "ext", "cov", "so", "ac", "det", "lic")


def _s3_input_digest(con) -> list:
    return [con.execute(f"SELECT count(*), bit_xor(md5_number_lower(t::VARCHAR)) FROM {t} t").fetchone()
            for t in S3_CANDIDATE_INPUT_TABLES]


def _s3_differential_candidates(con, run_id: str = "m4run-0000000000000000", reference_first: bool = False) -> dict:
    """Run the production build_candidates and the pre-Stage-3 reference on the SAME input tables (neither writes to
    them — checked) and compare `candidate_member` and `candidate` completely. Leaves opt_* and ref_* copies."""
    before = _s3_input_digest(con)
    runs = [("ref", _s3_reference_build_candidates), ("opt", matching.build_candidates)]
    results = {}
    for name, fn in (runs if reference_first else runs[::-1]):
        results[name] = fn(con, Params(), run_id)
        for t in ("candidate", "candidate_member"):
            con.execute(f"CREATE OR REPLACE TABLE {name}_{t} AS SELECT * FROM {t}")
            con.execute(f"DROP TABLE {t}")
    assert _s3_input_digest(con) == before                                   # both ran on identical inputs
    return {"results": results, "candidate": _s3_table_diff(con, "ref_candidate", "opt_candidate"),
            "candidate_member": _s3_table_diff(con, "ref_candidate_member", "opt_candidate_member")}


S3_FOOTPRINT_DDL = """
    CREATE TABLE footprint (footprint_id VARCHAR, source_key VARCHAR, source_id VARCHAR, licence_id VARCHAR,
        county_key VARCHAR, county_relation VARCHAR, status VARCHAR, source_confidence DOUBLE,
        source_attribute_conflicts VARCHAR[], geometry GEOMETRY, geometry_sha256 VARCHAR, area_m2 DOUBLE,
        centroid_lon DOUBLE, centroid_lat DOUBLE, h3_r5 VARCHAR, h3_r9 VARCHAR, h3_r12 VARCHAR,
        processing_run_id VARCHAR, pipeline_version VARCHAR)"""
S3_PAIR_DDL = """
    CREATE TABLE match_pair (a_footprint_id VARCHAR, b_footprint_id VARCHAR, match_band VARCHAR, match_confidence DOUBLE,
        iou DOUBLE, centroid_distance_m DOUBLE, geometry_conflict BOOLEAN, likely_duplicate BOOLEAN)"""


def _s3_load_candidate_inputs(con, footprints, pairs, coverage, shared) -> None:
    """footprints: (id, source, county, county_relation, status, confidence, licence_id, attribute conflicts);
    pairs: (a, b, band, match_confidence, iou, centroid_distance_m, geometry_conflict, likely_duplicate);
    coverage: footprint ids (one row each — a footprint may be listed more than once); shared: (a, b)."""
    con.execute(S3_FOOTPRINT_DDL)
    con.execute(S3_PAIR_DDL)
    con.execute("CREATE TABLE coverage_flag (footprint_id VARCHAR, other_source_key VARCHAR)")
    con.execute("CREATE TABLE shared_origin_pair (a_footprint_id VARCHAR, b_footprint_id VARCHAR)")
    import pyarrow as pa                                   # one statement per table (executemany costs ~1 ms a row)
    text, real, flag = pa.string(), pa.float64(), pa.bool_()

    def load(name, types, rows, insert):
        if rows:
            con.register("s3_rows", pa.table({f"c{i}": pa.array([r[i] for r in rows], type=t) for i, t in enumerate(types)}))
            try:
                con.execute(insert)
            finally:
                con.unregister("s3_rows")
    fp = []
    for k, (fid, source, county, relation, status, conf, licence, conflicts) in enumerate(footprints):
        x, y = 36.8 + k * 1e-3, -1.3
        fp.append([fid, source, f"footprints.{source}", licence, county, relation, status, conf, conflicts,
                   f"POLYGON(({x} {y}, {x + 1e-4} {y}, {x + 1e-4} {y + 1e-4}, {x} {y + 1e-4}, {x} {y}))",
                   hashlib.sha256(fid.encode()).hexdigest(), 100.0 + k, x + 5e-5, y + 5e-5,
                   f"r5-{k % 2}", f"r9-{k % 5}", f"r12-{k}", "m4run-0000000000000000", "0.0.0"])
    load("footprint", [text] * 7 + [real, pa.list_(text), text, text, real, real, real] + [text] * 5, fp,
         "INSERT INTO footprint SELECT * REPLACE (ST_GeomFromText(c9) AS c9) FROM s3_rows")
    load("match_pair", [text, text, text, real, real, real, flag, flag], [list(p) for p in pairs],
         "INSERT INTO match_pair SELECT * FROM s3_rows")
    load("coverage_flag", [text], [[c] for c in coverage], "INSERT INTO coverage_flag SELECT c0, 'x' FROM s3_rows")
    load("shared_origin_pair", [text, text], [list(x) for x in shared], "INSERT INTO shared_origin_pair SELECT * FROM s3_rows")


def _s3_candidate_cases():
    """A hand-made input in which every behaviour of the candidate table occurs at least once (the test asserts that)."""
    G, M, O, NBO, NKU, MSA = "google", "microsoft", "osm", "nairobi", "nakuru", "mombasa"
    inc, lic = "included", lambda s: f"licence:{s}"   # noqa: E731
    fp = [
        # single-member candidates: with and without a confidence, without a licence id, with an attribute conflict
        ("s_g", G, NBO, "within", inc, 0.80, lic(G), []), ("s_m", M, NBO, "within", inc, None, lic(M), []),
        ("s_o_nolic", O, NKU, "straddles_boundary", inc, None, None, []),
        ("s_g_conflict", G, MSA, "crosscheck_extent_only", inc, 0.90, lic(G), ["source_confidence", "source_area_m2"]),
        ("s_g_excluded", G, NBO, "within", "excluded", 0.99, lic(G), []),          # never a member
        # three sources, a full clique, a shared-origin pair inside it, two coverage flags on one member
        ("t_g", G, NBO, "within", inc, 0.70, lic(G), []), ("t_m", M, NBO, "within", inc, None, lic(M), []),
        ("t_o", O, NBO, "within", inc, None, lic(O), []),
        # two sources in two counties, no shared-origin signal; the google member is the representative
        ("p_m", M, NKU, "within", inc, None, lic(M), []), ("p_g", G, NBO, "straddles_boundary", inc, 0.65, lic(G), []),
        # two sources without google and without any confidence: microsoft represents; one licence id is NULL
        ("q_o", O, MSA, "within", inc, None, None, []), ("q_m", M, MSA, "within", inc, None, lic(M), ["source_height_m"]),
        # within-source duplicates: the higher confidence represents; on a tie (or no confidence) the lower id
        ("w_g1", G, NBO, "within", inc, 0.75, lic(G), []), ("w_g2", G, NBO, "within", inc, 0.90, lic(G), []),
        ("x_o2", O, NKU, "within", inc, None, lic(O), []), ("x_o1", O, NKU, "within", inc, None, lic(O), []),
        # ambiguous: a chain that is not a clique (its third pair is a review link INSIDE the candidate)
        ("a_g", G, NBO, "within", inc, 0.72, lic(G), []), ("a_m", M, NBO, "within", inc, None, lic(M), []),
        ("a_o", O, NBO, "within", inc, None, lic(O), []),
        # ambiguous: a full clique with two members of one source
        ("b_g1", G, MSA, "within", inc, 0.70, lic(G), []), ("b_g2", G, MSA, "within", inc, 0.70, lic(G), []),
        ("b_m", M, MSA, "within", inc, None, lic(M), []),
        # ambiguous: four members, two sources, a pair missing
        ("c_g", G, NKU, "within", inc, None, lic(G), []), ("c_m1", M, NKU, "within", inc, None, lic(M), []),
        ("c_m2", M, NKU, "within", inc, None, lic(M), []), ("c_g2", G, NKU, "within", inc, 0.66, lic(G), []),
    ]
    same, review, distinct = "likely_same", "review", "distinct"
    pairs = [
        ("t_g", "t_m", same, 0.90, 0.91, 0.4, False, False), ("t_g", "t_o", same, 0.88, 0.85, 1.1, False, False),
        ("t_m", "t_o", same, 0.95, 0.99, 0.1, False, False),
        ("p_g", "p_m", same, 0.86, 0.80, 2.5, False, False), ("q_m", "q_o", same, 0.90, 0.77, 0.9, False, False),
        ("w_g1", "w_g2", same, 0.90, 0.93, 0.2, False, True), ("x_o1", "x_o2", same, 0.90, 0.97, 0.0, False, True),
        ("a_g", "a_m", same, 0.90, 0.70, 1.0, False, False), ("a_m", "a_o", same, 0.87, 0.60, 2.0, False, False),
        ("a_g", "a_o", review, 0.55, 0.30, 4.0, True, False),
        ("b_g1", "b_g2", same, 0.90, 0.95, 0.3, False, True), ("b_g1", "b_m", same, 0.90, 0.90, 0.5, False, False),
        ("b_g2", "b_m", same, 0.90, 0.89, 0.6, False, False),
        ("c_g", "c_m1", same, 0.90, 0.80, 1.0, False, False), ("c_g", "c_m2", same, 0.90, 0.81, 1.2, False, False),
        ("c_m1", "c_g2", same, 0.90, 0.82, 1.4, False, False), ("c_m1", "c_m2", review, 0.60, 0.40, 2.9, False, True),
        # links that leave a candidate: review, geometry conflict, likely duplicate — alone and together
        ("s_g", "p_g", review, 0.60, 0.35, 3.5, False, False), ("s_m", "t_m", distinct, 0.20, 0.10, 6.0, True, False),
        ("w_g1", "s_g_conflict", distinct, 0.30, 0.55, 7.0, False, True),
        ("s_o_nolic", "q_o", review, 0.70, 0.45, 2.2, True, True), ("t_o", "a_o", review, 0.52, 0.21, 4.4, False, False),
        ("s_g_excluded", "s_m", same, 0.99, 0.99, 0.0, False, False),            # one end is not in any candidate
    ]
    coverage = ["s_g", "t_m", "t_m", "q_o", "c_m2", "s_g_excluded"]
    shared = [("t_g", "t_m"), ("s_g", "s_m"), ("a_g", "a_o"), ("p_g", "p_m"), ("p_m", "p_g")]   # (s_g, s_m): two candidates
    return fp, pairs, coverage, shared


def test_s3_candidate_tables_equal_the_original_eight_cte_statement_on_every_column_and_row(tmp_path):
    """Differential test of the sequential candidate aggregation against the statement it replaced (a71eb47), on an
    input that holds every behaviour of the candidate table. Every column and every row of `candidate` and
    `candidate_member` is compared, in both directions; the comparison itself is shown to see a single changed value."""
    con = connect(":memory:", tmp_path / "tmp", "512MB", 2)
    try:
        _s3_load_candidate_inputs(con, *_s3_candidate_cases())
        d = _s3_differential_candidates(con)
        assert d["results"]["opt"] == d["results"]["ref"] == {"cluster_iterations": 3, "candidates": 12}
        for t in ("candidate", "candidate_member"):
            assert d[t]["equal"], d[t]
            assert d[t]["only_in_a"] == d[t]["only_in_b"] == 0 and d[t]["rows_a"] == d[t]["rows_b"]
        assert (d["candidate"]["rows_a"], len(d["candidate"]["columns_a"])) == (12, 40)
        assert (d["candidate_member"]["rows_a"], len(d["candidate_member"]["columns_a"])) == (25, 5)
        # … and value by value in Python (exact floats, list order, column order), ordered by the key
        sel = ", ".join(f'hex(ST_AsWKB("{c}"))' if t.startswith("GEOMETRY") else f'"{c}"' for c, t in d["candidate"]["columns_a"])
        assert (con.execute(f"SELECT {sel} FROM opt_candidate ORDER BY candidate_id").fetchall()
                == con.execute(f"SELECT {sel} FROM ref_candidate ORDER BY candidate_id").fetchall())
        assert (con.execute("SELECT * FROM opt_candidate_member ORDER BY candidate_id, footprint_id").fetchall()
                == con.execute("SELECT * FROM ref_candidate_member ORDER BY candidate_id, footprint_id").fetchall())

        # the input really exercises each behaviour (asserted on the optimised result)
        q = lambda sql: con.execute(sql).fetchall()   # noqa: E731
        by = {r[0]: r[1:] for r in q("""
            SELECT m.footprint_id, c.candidate_status, c.member_count, c.n_sources, c.representative_footprint_id,
                   c.source_corroboration, c.shared_origin_links, c.review_links, c.conflict_links, c.review_reasons,
                   c.detection_confidence, c.member_licence_ids, c.match_confidence, c.min_member_iou,
                   c.max_member_centroid_distance_m, c.county_key, c.review_required
            FROM opt_candidate c JOIN opt_candidate_member m USING (candidate_id)""")}
        assert {v[0] for v in by.values()} == {"single_source", "multi_source_consistent", "within_source_duplicate", "ambiguous"}
        assert {r for v in by.values() for r in v[8]} == {
            "ambiguous_grouping", "likely_duplicate_in_source", "review_band_link_to_other_candidate",
            "conflicting_source_geometry", "likely_duplicate_of_other_candidate", "possible_merged_footprint",
            "source_attribute_conflict"}
        assert {v[4] for v in by.values()} == {"single_source", "multi_source_qualified_suspected_shared_origin",
                                               "multi_source_no_shared_origin_signal"}
        assert "s_g_excluded" not in by and len(by) == 25
        assert by["s_g"][:3] == ("single_source", 1, 1) and by["s_g"][9] == 0.80 and by["s_g"][5] == 0   # (s_g, s_m): not internal
        assert by["s_g"][8] == ["review_band_link_to_other_candidate", "possible_merged_footprint"]
        assert by["s_m"][9] is None and by["s_m"][8] == ["conflicting_source_geometry"] and by["s_m"][7] == 1
        assert by["s_o_nolic"][10] == [None] and by["s_o_nolic"][8] == [
            "review_band_link_to_other_candidate", "conflicting_source_geometry", "likely_duplicate_of_other_candidate"]
        assert by["s_g_conflict"][8] == ["likely_duplicate_of_other_candidate", "source_attribute_conflict"]
        assert by["t_g"][:6] == ("multi_source_consistent", 3, 3, "t_g", "multi_source_qualified_suspected_shared_origin", 1)
        assert by["t_g"][6:8] == (1, 1) and by["t_g"][11:14] == (0.88, 0.85, 1.1)          # one review, one conflict link out
        assert by["t_g"][8] == ["review_band_link_to_other_candidate", "conflicting_source_geometry", "possible_merged_footprint"]
        assert by["p_m"][:6] == ("multi_source_consistent", 2, 2, "p_g", "multi_source_qualified_suspected_shared_origin", 2)
        assert by["p_m"][14] == "nairobi"                                           # a member of another county than its candidate
        assert by["q_o"][:5] == ("multi_source_consistent", 2, 2, "q_m", "multi_source_no_shared_origin_signal")
        assert by["q_o"][9] is None and by["q_o"][10] == ["licence:microsoft", None]
        assert by["q_o"][8] == ["review_band_link_to_other_candidate", "conflicting_source_geometry",
                                "likely_duplicate_of_other_candidate", "possible_merged_footprint", "source_attribute_conflict"]
        assert by["w_g1"][:4] == ("within_source_duplicate", 2, 1, "w_g2") and by["w_g1"][9] == 0.90
        assert by["w_g1"][8] == ["likely_duplicate_in_source", "likely_duplicate_of_other_candidate"]
        assert by["x_o2"][:4] == ("within_source_duplicate", 2, 1, "x_o1") and by["x_o2"][15] is True
        assert by["a_o"][:4] == ("ambiguous", 3, 3, "a_g") and by["a_o"][5] == 1 and by["a_o"][11:14] == (0.55, 0.30, 4.0)
        assert by["b_m"][:4] == ("ambiguous", 3, 2, "b_g1") and by["c_m2"][:4] == ("ambiguous", 4, 2, "c_g2")
        assert sum(1 for v in by.values() if not v[15]) == 0 and q("SELECT count(*) FROM opt_candidate WHERE NOT review_required") == [(0,)]

        # the comparison is not blind: one changed value, one missing row and one repeated row are each reported
        con.execute("CREATE TABLE mut AS SELECT * FROM opt_candidate")
        con.execute("UPDATE mut SET review_links = review_links + 1 WHERE representative_footprint_id = 't_g'")
        x = _s3_table_diff(con, "ref_candidate", "mut")
        assert (x["equal"], x["only_in_a"], x["only_in_b"]) == (False, 1, 1)
        con.execute("CREATE OR REPLACE TABLE mut AS SELECT * FROM opt_candidate WHERE representative_footprint_id <> 't_g'")
        x = _s3_table_diff(con, "ref_candidate", "mut")
        assert (x["equal"], x["only_in_a"], x["only_in_b"]) == (False, 1, 0)
        con.execute("INSERT INTO mut SELECT * FROM opt_candidate WHERE representative_footprint_id IN ('t_g', 's_g', 's_g')")
        con.execute("INSERT INTO mut SELECT * FROM opt_candidate WHERE representative_footprint_id = 's_g'")
        x = _s3_table_diff(con, "ref_candidate", "mut")
        assert (x["equal"], x["only_in_a"], x["only_in_b"], x["rows_b"]) == (False, 0, 2, 14)
        con.execute("CREATE OR REPLACE TABLE mut AS SELECT * EXCLUDE (review_links), review_links::INTEGER AS review_links FROM opt_candidate")
        assert _s3_table_diff(con, "ref_candidate", "mut")["columns_equal"] is False
    finally:
        con.close()


def _s3_random_candidate_inputs(seed: int, n: int = 160):
    """A seeded random input: footprints in blocks of at most five (so that clustering converges quickly), random
    links of every band inside and between blocks, random flags, conflicts, statuses, confidences and licence ids."""
    rnd = random.Random(seed)
    sources, counties = ["google", "microsoft", "osm"], ["nairobi", "nakuru", "mombasa"]
    ids = [f"f{seed:02d}-{i:04d}" for i in range(n)]
    fp = []
    for fid in ids:
        s = rnd.choice(sources)
        fp.append((fid, s, rnd.choice(counties), rnd.choice(["within", "straddles_boundary", "crosscheck_extent_only"]),
                   "excluded" if rnd.random() < 0.05 else "included",
                   None if rnd.random() < 0.45 else rnd.choice([0.65, 0.7, 0.7, 0.8125, 0.9]),
                   None if rnd.random() < 0.1 else f"licence:{s}",
                   rnd.sample(["source_confidence", "source_area_m2", "source_height_m"], rnd.choice([0, 0, 0, 1, 2]))))
    pairs, seen = [], set()

    def add(a, b, band):
        if a != b and (a, b) not in seen and (b, a) not in seen:
            seen.add((a, b))
            pairs.append((a, b, band, rnd.choice([0.5, 0.6, 0.85, 0.9, 0.95]), rnd.choice([0.2, 0.5, 0.75, 0.99]),
                          rnd.choice([0.0, 0.5, 2.5, 4.75]), rnd.random() < 0.2, rnd.random() < 0.2))
    for start in range(0, n, 5):
        block = ids[start:start + 5]
        for i, a in enumerate(block):
            for b in block[i + 1:]:
                r = rnd.random()
                if r < 0.35:
                    add(a, b, "likely_same")
                elif r < 0.5:
                    add(a, b, rnd.choice(["review", "distinct"]))
    for _ in range(n // 2):
        a, b = rnd.sample(ids, 2)
        if ids.index(a) // 5 != ids.index(b) // 5:
            add(a, b, rnd.choice(["review", "review", "distinct"]))
    coverage = [rnd.choice(ids) for _ in range(n // 4)]
    shared = [(a, b) for a, b, *_ in rnd.sample(pairs, len(pairs) // 4)] + [tuple(rnd.sample(ids, 2)) for _ in range(5)]
    return fp, pairs, coverage, shared


def test_s3_candidate_tables_equal_the_original_statement_on_seeded_random_inputs(tmp_path):
    """The same complete differential comparison on 24 seeded random inputs (3 840 footprints), in two databases of
    twelve seeds each — in one the optimised implementation runs first, in the other the reference: no input shape
    was chosen by hand, and no result depends on which ran first."""
    seen = {"status": set(), "reasons": set(), "corroboration": set(), "candidates": 0, "members": 0, "multi": 0}
    for half, reference_first in ((range(0, 12), False), (range(12, 24), True)):
        parts = [_s3_random_candidate_inputs(seed) for seed in half]
        con = connect(":memory:", tmp_path / f"tmp-{half[0]}", "512MB", 2)
        try:
            _s3_load_candidate_inputs(con, *(sum((p[k] for p in parts), []) for k in range(4)))
            d = _s3_differential_candidates(con, reference_first=reference_first)
            assert d["candidate"]["equal"] and d["candidate_member"]["equal"], d
            assert d["results"]["opt"] == d["results"]["ref"]
            assert len(d["candidate"]["columns_a"]) == 40 and len(d["candidate_member"]["columns_a"]) == 5
            seen["candidates"] += d["candidate"]["rows_a"]
            seen["members"] += d["candidate_member"]["rows_a"]
            for status, reasons, corr, members in con.execute(
                    "SELECT candidate_status, review_reasons, source_corroboration, member_count FROM opt_candidate").fetchall():
                seen["status"].add(status)
                seen["reasons"].update(reasons)
                seen["corroboration"].add(corr)
                seen["multi"] += members > 1
        finally:
            con.close()
    assert seen["status"] == {"single_source", "multi_source_consistent", "within_source_duplicate", "ambiguous"}
    assert len(seen["reasons"]) == 7 and len(seen["corroboration"]) == 3
    assert (seen["members"], seen["candidates"], seen["multi"]) == (3664, 1495, 843)       # the seeds are fixed: so is this


class _S3Capture(_Recording):
    """A recording connection that also looks at working tables just before the statement that drops them: the row
    count of each (`dropped`), and — for names listed in `keep` — a copy that outlives the drop (`<name>_seen`)."""

    def __init__(self, con, keep=()):
        super().__init__(con)
        self.keep, self.dropped = tuple(keep), {}

    def execute(self, sql, *args):
        if sql.lstrip().upper().startswith("DROP TABLE"):
            for part in sql.split(";"):
                name = part.replace("IF EXISTS", "").split()[-1]
                try:
                    self.dropped[name] = self._con.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
                except duckdb.Error:
                    continue
                if name in self.keep:
                    self._con.execute(f"CREATE OR REPLACE TABLE {name}_seen AS SELECT * FROM {name}")
        return super().execute(sql, *args)


def _s3_candidate_workload(con, blocks: int) -> dict:
    """A regular workload of `blocks` × 12 footprints in which every one of the eight candidate aggregates has work to
    do, with outcomes known in closed form. Per block (ids b … b+11; sources g m o | g m | o g m | g g | m | o):
    a three-source clique (b, b+1, b+2), a two-source pair (b+3, b+4), a chain that is not a clique (b+5 – b+6 – b+7,
    its third pair a review link), a within-source duplicate (b+8, b+9) and two single footprints (b+10, b+11) joined
    by a conflicting review link. Every 2nd block has a likely-duplicate link between two candidates, every 3rd a
    second coverage flag, every 4th an attribute conflict, every 5th a shared-origin pair, every 7th a NULL licence."""
    n = blocks * 12
    con.execute(f"""
        CREATE TABLE footprint AS
        SELECT 'fp:' || lpad(i::VARCHAR, 9, '0') AS footprint_id,
               (['google', 'microsoft', 'osm', 'google', 'microsoft', 'osm', 'google', 'microsoft', 'google', 'google',
                 'microsoft', 'osm'])[i % 12 + 1] AS source_key,
               'footprints.x' AS source_id,
               CASE WHEN i % 12 = 11 AND (i // 12) % 7 = 0 THEN NULL
                    ELSE 'licence:' || (['g', 'm', 'o', 'g', 'm', 'o', 'g', 'm', 'g', 'g', 'm', 'o'])[i % 12 + 1] END AS licence_id,
               (['nairobi', 'nakuru', 'mombasa'])[(i // 12) % 3 + 1] AS county_key, 'within' AS county_relation,
               'included' AS status,
               CASE WHEN i % 12 IN (0, 3, 6, 8, 9) THEN 0.65 + (i % 30) / 100.0 END AS source_confidence,
               CASE WHEN i % 12 = 11 AND (i // 12) % 4 = 0 THEN ['source_area_m2'] ELSE []::VARCHAR[] END AS source_attribute_conflicts,
               ST_Point(36.0 + (i % 1000) * 1e-4, -1.0 - (i // 1000) * 1e-4) AS geometry, md5(i::VARCHAR) AS geometry_sha256,
               20.0 + i % 400 AS area_m2, 36.0 + (i % 1000) * 1e-4 AS centroid_lon, -1.0 - (i // 1000) * 1e-4 AS centroid_lat,
               'r5-' || (i // 60000) AS h3_r5, 'r9-' || (i // 600) AS h3_r9, 'r12-' || i AS h3_r12,
               'm4run-0000000000000000' AS processing_run_id, '0.0.0' AS pipeline_version
        FROM range({n}) t(i)""")
    con.execute(f"""
        CREATE TABLE match_pair AS
        SELECT 'fp:' || lpad((b + x)::VARCHAR, 9, '0') AS a_footprint_id, 'fp:' || lpad((b + y)::VARCHAR, 9, '0') AS b_footprint_id,
               band AS match_band, 0.5 + ((b + x) % 50) / 100.0 AS match_confidence, 0.2 + ((b + y) % 80) / 100.0 AS iou,
               ((b + x + y) % 500) / 100.0 AS centroid_distance_m, conflict AS geometry_conflict, dup AS likely_duplicate
        FROM (SELECT i * 12 AS b FROM range({blocks}) t(i)) blk,
             (VALUES (0, 1, 'likely_same', false, false, 1), (0, 2, 'likely_same', false, false, 1),
                     (1, 2, 'likely_same', false, false, 1), (3, 4, 'likely_same', false, false, 1),
                     (5, 6, 'likely_same', false, false, 1), (6, 7, 'likely_same', false, false, 1),
                     (5, 7, 'review', false, false, 1), (8, 9, 'likely_same', false, true, 1),
                     (10, 11, 'review', true, false, 1), (4, 10, 'distinct', false, true, 2)) v(x, y, band, conflict, dup, every)
        WHERE (b // 12) % every = 0""")
    con.execute(f"""CREATE TABLE coverage_flag AS
                    SELECT 'fp:' || lpad((i * 12 + 10)::VARCHAR, 9, '0') AS footprint_id FROM range({blocks}) t(i)
                    UNION ALL SELECT 'fp:' || lpad((i * 12 + 1)::VARCHAR, 9, '0') FROM range(0, {blocks}, 3) t(i)""")
    con.execute(f"""CREATE TABLE shared_origin_pair AS
                    SELECT 'fp:' || lpad((i * 12)::VARCHAR, 9, '0') AS a_footprint_id,
                           'fp:' || lpad((i * 12 + 1)::VARCHAR, 9, '0') AS b_footprint_id FROM range(0, {blocks}, 5) t(i)""")
    every = lambda k: -(-blocks // k)   # noqa: E731   blocks 0, k, 2k, … → ceil(blocks / k)
    return {
        "footprints": n, "pairs": 9 * blocks + every(2), "candidates": 6 * blocks,
        "parts": {"mem": 6 * blocks, "intra": 4 * blocks, "ext": 2 * blocks + every(2), "cov": blocks + every(3),
                  "so": every(5), "ac": every(4), "det": 6 * blocks, "lic": 6 * blocks},
        "status": {"multi_source_consistent": 2 * blocks, "ambiguous": blocks, "within_source_duplicate": blocks,
                   "single_source": 2 * blocks},
        "reasons": {"ambiguous_grouping": blocks, "likely_duplicate_in_source": blocks,
                    "review_band_link_to_other_candidate": 2 * blocks, "conflicting_source_geometry": 2 * blocks,
                    "likely_duplicate_of_other_candidate": 2 * every(2), "possible_merged_footprint": blocks + every(3),
                    "source_attribute_conflict": every(4)},
        "corroboration": {"single_source": 3 * blocks, "multi_source_qualified_suspected_shared_origin": every(5),
                          "multi_source_no_shared_origin_signal": 3 * blocks - every(5)},
        "review_required": 4 * blocks + every(2) + every(3), "null_licence_candidates": every(7)}


def _s3_assert_candidate_workload(con, expect: dict, table: str = "candidate") -> None:
    group = lambda sql: dict(con.execute(sql).fetchall())   # noqa: E731
    assert group(f"SELECT candidate_status, count(*) FROM {table} GROUP BY 1") == expect["status"]
    assert group(f"SELECT r, count(*) FROM (SELECT unnest(review_reasons) AS r FROM {table}) GROUP BY 1") == expect["reasons"]
    assert group(f"SELECT source_corroboration, count(*) FROM {table} GROUP BY 1") == expect["corroboration"]
    assert con.execute(f"""SELECT count(*), count(DISTINCT candidate_id), count(*) FILTER (WHERE review_required),
                                  count(*) FILTER (WHERE len(list_filter(member_licence_ids, x -> x IS NULL)) > 0), sum(member_count)
                           FROM {table}""").fetchone() == (
        expect["candidates"], expect["candidates"], expect["review_required"], expect["null_licence_candidates"], expect["footprints"])


# Calibrated when the test was written (DuckDB 1.5.6, 2 threads, file database): the optimised path completed this
# workload at 256 MB and 384 MB and one 2.4 times as large at 384 MB, so 384 MB leaves a margin for another machine
# or engine version. At these sizes the pre-Stage-3 statement completes too — the separation seen on the real data
# (4.56 million candidates at 3 GB) does not appear at a size a routine test can afford; see the README.
S3_CANDIDATE_MEMORY = {"blocks": 25_000, "memory_limit": "384MB", "threads": 2}


def test_s3_build_candidates_completes_a_bounded_memory_workload_with_all_eight_aggregates(tmp_path, record_testsuite_property):
    """Synthetic regression evidence for the candidate fix (it is not a county-scale proof): 300 000 footprints,
    237 500 pairs and 150 000 candidates under a 384 MB DuckDB limit on 2 threads, on a file database (as in the pipeline).
    Every one of the eight aggregates has rows; their row counts, the candidate table's statuses, review reasons,
    corroboration and licence lists are checked against closed-form expectations, and no working table is left.

    The pre-Stage-3 statement is then run on the same input under the same limit. Whether it completes depends on
    the machine and the DuckDB version, so nothing is asserted about that; where it does complete, its tables must
    equal the optimised ones completely. Size, limit, runtimes and both outcomes go to the JUnit report."""
    cfg = S3_CANDIDATE_MEMORY
    con = _S3Capture(connect(tmp_path / "w.duckdb", tmp_path / "tmp", cfg["memory_limit"], cfg["threads"]))
    try:
        expect = _s3_candidate_workload(con, cfg["blocks"])
        assert con.execute("SELECT count(*) FROM match_pair").fetchone()[0] == expect["pairs"]
        con.statements.clear()
        t0 = time.monotonic()
        res = matching.build_candidates(con, Params(), "m4run-0000000000000000")
        seconds = round(time.monotonic() - t0, 2)
        assert res == {"cluster_iterations": 3, "candidates": expect["candidates"]}
        assert {k[5:]: v for k, v in con.dropped.items() if k.startswith("cand_")} == expect["parts"]   # all eight, with rows
        made = [st.split()[5] for st in con.statements if st.startswith("CREATE OR REPLACE TEMP TABLE cand_")]
        assert made == [f"cand_{p}" for p in S3_CANDIDATE_PARTS]
        _s3_assert_candidate_workload(con, expect)
        assert con.execute("SELECT count(*) FROM candidate_member").fetchone()[0] == expect["footprints"]
        left = [r[0] for r in con.execute("SELECT table_name FROM duckdb_tables() WHERE temporary OR table_name LIKE 'cand\\_%' "
                                          "ESCAPE '\\' OR table_name IN ('edge', 'label', 'label2')").fetchall()]
        assert left == []
        for t in ("candidate", "candidate_member"):
            con.execute(f"CREATE TABLE opt_{t} AS SELECT * FROM {t}")
        t0 = time.monotonic()
        try:
            _s3_reference_build_candidates(con, Params(), "m4run-0000000000000000")
            reference = "completed"
        except duckdb.Error as exc:                       # typically OutOfMemoryException — recorded, never required
            reference = type(exc).__name__
        ref_seconds = round(time.monotonic() - t0, 2)
        if reference == "completed":
            for t in ("candidate", "candidate_member"):
                d = _s3_table_diff(con, t, f"opt_{t}")
                assert d["equal"], d
        for k, v in {"footprints": expect["footprints"], "pairs": expect["pairs"], "candidates": expect["candidates"],
                     "memory_limit": cfg["memory_limit"], "threads": cfg["threads"], "optimised": "completed",
                     "optimised_seconds": seconds, "reference_eight_cte_statement": reference,
                     "reference_seconds": ref_seconds}.items():
            record_testsuite_property(f"s3_candidates_{k}", v)
    finally:
        con.close()


# ---- ingestion: the working table itself, compared with the aggregate over all footprints -----------------------
S3_OCC_SHAPES = {
    # (footprint_id, file, row, record_sha256, confidence, area, height, latitude, longitude, properties)
    "mixed": [
        ("gob:single", "a.csv.gz", 1, "s1", 0.81, 40.0, None, -1.30, 36.80, None),
        ("gob:single_all_null", "b.csv.gz", 1, "s3", None, None, None, None, None, None),
        ("gob:single_props", "b.csv.gz", 2, "s4", 0.9, 30.0, 7.5, -1.32, 36.82, '{"height":7.5,"confidence":null}'),
        ("gob:dup", "a.csv.gz", 4, "d2", 0.70, 20.0, None, -1.34, 36.84, None),
        ("gob:dup", "b.csv.gz", 3, "d2", 0.70, 20.0, None, -1.34, 36.84, None),
        ("gob:dup_all_null", "a.csv.gz", 12, "d3", None, None, None, None, None, None),
        ("gob:dup_all_null", "a.csv.gz", 13, "d3", None, None, None, None, None, None),
        # a provider centroid that differs (latitude only), then latitude AND longitude against NULL
        ("gob:var_lat", "a.csv.gz", 5, "v1", 0.66, 80.0, None, -1.35, 36.85, None),
        ("gob:var_lat", "a.csv.gz", 6, "v2", 0.66, 80.0, None, -1.3500001, 36.85, None),
        ("gob:var_centroid_null", "a.csv.gz", 7, "v3", 0.88, 33.0, None, None, None, None),
        ("gob:var_centroid_null", "b.csv.gz", 4, "v4", 0.88, 33.0, None, -1.36, 36.86, None),
        # properties only (the Microsoft shape: same geometry, another properties object), and a value against NULL
        ("gob:var_props", "a.csv.gz", 8, "v5", None, None, None, None, None, '{"height":3.0,"confidence":null}'),
        ("gob:var_props", "b.csv.gz", 5, "v6", None, None, None, None, None, '{"height":null,"confidence":null}'),
        ("gob:var_props", "b.csv.gz", 6, "v7", None, None, None, None, None, None),
        # every compared attribute differs, over four rows of which one is a byte-identical copy
        ("gob:var_all", "a.csv.gz", 9, "v8", 0.70, 10.0, 2.0, -1.40, 36.90, '{"a":1}'),
        ("gob:var_all", "a.csv.gz", 10, "v9", 0.71, 11.0, 2.5, -1.41, 36.91, '{"a":2}'),
        ("gob:var_all", "b.csv.gz", 7, "v9", 0.71, 11.0, 2.5, -1.41, 36.91, '{"a":2}'),
        ("gob:var_all", "c.csv.gz", 1, "v10", None, 12.0, None, -1.42, None, None),
        # same values, other bytes: a variant without any conflict
        ("gob:var_same_values", "a.csv.gz", 11, "v11", 0.8, 44.0, None, -1.38, 36.88, None),
        ("gob:var_same_values", "c.csv.gz", 2, "v12", 0.8, 44.0, None, -1.38, 36.88, None),
    ],
    # the two edges of the split: no footprint reaches the aggregate (the real Stage 3 data), every footprint does
    "all_single": [("gob:s%d" % i, "a.csv.gz", i, "h%d" % i, None if i % 3 == 0 else 0.7 + i / 100, 10.0 * i, None,
                    None if i % 4 == 0 else -1.3 - i / 1000, 36.8, None) for i in range(1, 9)],
    "all_multi": [("gob:m%d" % (i // 2), "a.csv.gz", i, "h%d" % (i if i % 4 else i + 1), 0.7 + (i % 3) / 100, 10.0, None,
                   -1.3, 36.8, None) for i in range(2, 14)],
}


@pytest.mark.parametrize("shape", sorted(S3_OCC_SHAPES))
def test_s3_occ_agg_working_table_equals_the_aggregate_over_all_footprints(tmp_path, shape):
    """The optimised consolidate_occurrences writes `occ_agg` in two parts (aggregate for footprints with several
    occurrences, direct rows for the others). The table is captured just before it is dropped and compared — column
    names, order and SQL types, and every row in both directions — with the pre-Stage-3 aggregate over all
    footprints, including the columns that never reach `stg` (provider centroid, properties) and the empty conflict
    list / empty value object of a footprint without a conflict. A second source in the same tables is not touched."""
    con = _S3Capture(connect(":memory:", tmp_path / "t", "512MB", 2), keep=("occ_agg",))
    try:
        _s3_stage(con, S3_OCC_SHAPES[shape])
        # another source that shares the working tables, with a conflict of its own: it must stay as staged
        con.execute("""INSERT INTO occ SELECT 'microsoft', 'msb:' || footprint_id, 'ms/' || occurrence_key, 'ms/' || source_file,
                              source_tile_id, 'geojsonl_line', locator_value, 'geojsonl_line:' || locator_value, NULL, record_sha256,
                              source_confidence, source_area_m2, source_height_m, source_latitude, source_longitude,
                              source_properties, NULL, NULL FROM occ""")
        other = con.execute("SELECT * FROM occ WHERE source_key = 'microsoft' ORDER BY occurrence_key").fetchall()
        ingest.consolidate_occurrences(con, "google")
        con.execute(f"CREATE TABLE occ_agg_ref AS {_s3_aggregate_over_all_footprints('google')}")
        d = _s3_table_diff(con, "occ_agg_ref", "occ_agg_seen")
        assert d["equal"], d
        footprints = len({r[0] for r in S3_OCC_SHAPES[shape]})
        assert d["rows_a"] == d["rows_b"] == footprints and d["only_in_a"] == d["only_in_b"] == 0
        assert d["columns_a"] == [("footprint_id", "VARCHAR"), ("n", "BIGINT"), ("files", "VARCHAR[]"), ("n_dup", "BIGINT"),
                                  ("n_var", "BIGINT"), ("source_confidence", "DOUBLE"), ("source_area_m2", "DOUBLE"),
                                  ("source_height_m", "DOUBLE"), ("source_latitude", "DOUBLE"), ("source_longitude", "DOUBLE"),
                                  ("source_properties", "VARCHAR"), ("conflicts", "VARCHAR[]"), ("vals", "VARCHAR")]
        # a footprint without a conflict: an empty list (not NULL) and the empty JSON object, from either part
        assert con.execute("SELECT DISTINCT conflicts, vals, conflicts IS NULL, vals IS NULL FROM occ_agg_seen "
                           "WHERE len(conflicts) = 0").fetchall() in ([], [([], "{}", False, False)])
        multi = con.dropped["occ_multi"]
        assert multi == len({r[0] for r in S3_OCC_SHAPES[shape]
                             if sum(1 for x in S3_OCC_SHAPES[shape] if x[0] == r[0]) > 1})
        assert {"mixed": (7, 10), "all_single": (0, 8), "all_multi": (6, 6)}[shape] == (multi, footprints)
        assert con.execute("SELECT * FROM occ WHERE source_key = 'microsoft' ORDER BY occurrence_key").fetchall() == other
        if shape != "mixed":
            return
        got = {r[0]: r[1:] for r in con.execute("SELECT * FROM occ_agg_seen").fetchall()}
        assert got["gob:single"] == (1, ["a.csv.gz"], 0, 0, 0.81, 40.0, None, -1.30, 36.80, None, [], "{}")
        assert got["gob:single_all_null"] == (1, ["b.csv.gz"], 0, 0, None, None, None, None, None, None, [], "{}")
        assert got["gob:single_props"][9] == '{"height":7.5,"confidence":null}'
        assert got["gob:dup"] == (2, ["a.csv.gz", "b.csv.gz"], 1, 0, 0.70, 20.0, None, -1.34, 36.84, None, [], "{}")
        assert got["gob:dup_all_null"] == (2, ["a.csv.gz"], 1, 0, None, None, None, None, None, None, [], "{}")
        assert got["gob:var_lat"][2:4] == (0, 1) and got["gob:var_lat"][7] is None and got["gob:var_lat"][10] == ["source_latitude"]
        assert json.loads(got["gob:var_lat"][11]) == {"source_latitude": [-1.3500001, -1.35]}
        assert got["gob:var_centroid_null"][10] == ["source_latitude", "source_longitude"]
        assert json.loads(got["gob:var_centroid_null"][11]) == {"source_latitude": [None, -1.36], "source_longitude": [None, 36.86]}
        assert got["gob:var_props"][:4] == (3, ["a.csv.gz", "b.csv.gz"], 0, 2) and got["gob:var_props"][10] == ["source_properties"]
        assert json.loads(got["gob:var_props"][11]) == {
            "source_properties": [None, '{"height":3.0,"confidence":null}', '{"height":null,"confidence":null}']}
        assert got["gob:var_all"][:4] == (4, ["a.csv.gz", "b.csv.gz", "c.csv.gz"], 1, 2)
        assert got["gob:var_all"][4:10] == (None,) * 6 and got["gob:var_all"][10] == list(ingest.OCC_ATTRIBUTES)
        assert json.loads(got["gob:var_all"][11])["source_confidence"] == [None, 0.7, 0.71]
        assert got["gob:var_same_values"] == (2, ["a.csv.gz", "c.csv.gz"], 0, 1, 0.8, 44.0, None, -1.38, 36.88, None, [], "{}")
        # each occurrence keeps its role; a copy names the first occurrence it repeats (in the same or another file)
        roles = {r[0]: r[1:] for r in con.execute(
            "SELECT occurrence_key, occurrence_role, duplicate_of FROM occ WHERE source_key = 'google'").fetchall()}
        assert roles["b.csv.gz#csv_data_row:3"] == ("exact_duplicate_in_source", "a.csv.gz#csv_data_row:4")
        assert roles["a.csv.gz#csv_data_row:13"] == ("exact_duplicate_in_source", "a.csv.gz#csv_data_row:12")
        assert roles["b.csv.gz#csv_data_row:7"] == ("exact_duplicate_in_source", "a.csv.gz#csv_data_row:10")
        assert roles["a.csv.gz#csv_data_row:10"] == ("variant_of_footprint_in_source", None)
        assert roles["c.csv.gz#csv_data_row:1"] == ("variant_of_footprint_in_source", None)
        assert roles["a.csv.gz#csv_data_row:9"] == ("primary", None)
        assert sorted(con.execute("SELECT occurrence_role, count(*) FROM occ WHERE source_key = 'google' GROUP BY 1").fetchall()) == [
            ("exact_duplicate_in_source", 3), ("primary", 10), ("variant_of_footprint_in_source", 7)]
        acc = dict(con.execute("SELECT source_file || '|' || bucket, n FROM accounting WHERE source_key = 'google'").fetchall())
        assert acc == {"a.csv.gz|exact_duplicate_in_source": 1, "b.csv.gz|exact_duplicate_in_source": 2,
                       "a.csv.gz|variant_of_footprint_in_source": 2, "b.csv.gz|variant_of_footprint_in_source": 3,
                       "c.csv.gz|variant_of_footprint_in_source": 2}
        # … and the footprint (stg) carries the agreed values, NULL where they differ, with every value listed
        stg = {r[0]: r[1:] for r in con.execute("""
            SELECT footprint_id, source_file, source_occurrences, source_file_count, exact_duplicate_occurrences,
                   variant_occurrences, source_confidence, source_area_m2, source_attribute_conflicts, source_attribute_values
            FROM stg WHERE source_key = 'google'""").fetchall()}
        assert stg["gob:var_all"][:7] == ("a.csv.gz", 4, 3, 1, 2, None, None) and stg["gob:var_all"][7] == list(ingest.OCC_ATTRIBUTES)
        assert stg["gob:dup"] == ("a.csv.gz", 2, 2, 1, 0, 0.70, 20.0, [], None) and len(stg) == 10
    finally:
        con.close()
