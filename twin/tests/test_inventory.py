"""M4 county-wide building inventory (twin/inventory) — pipeline, provenance, matching, quality.

Everything here runs on ARTIFICIAL fixtures (tests/inventory_fixture.py): geometry invented to give
known outcomes. No test result is evidence about a real building.
"""
from __future__ import annotations

import gzip
import json
import shutil
from pathlib import Path

import duckdb
import pytest

from PE.twin.inventory import matching, pipeline, quality, raw
from PE.twin.inventory.__main__ import main
from PE.twin.inventory.config import Params, RunConfig
from PE.twin.inventory.engine import InventoryError, connect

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
    rep = _assess(fx, tmp_path, [{"h3_r9": nakuru_cell, "county": "nakuru", "stratum": "urban"}],
                  [{"id": "R1", "h3_r9": nakuru_cell, "ring": F.rect("nakuru", 1, 0, 10, 10)},
                   {"id": "R2", "h3_r9": nakuru_cell, "ring": F.rect("nakuru", 40, 0, 10, 10)}])
    assert rep["evidence_class"] == "artificial_test_fixture" and rep["decision"]["status"] == "NOT_VERIFIED"
    assert "ARTIFICIAL" in rep["decision"]["reason"]
    v = {m: _row(rep, "nakuru", "urban", m) for m in ("precision", "recall", "duplicate_rate", "centroid_offset_median_m",
                                                      "centroid_offset_p90_m", "iou_median", "merge_error_rate")}
    assert v["precision"]["value"] == 1.0 and v["recall"]["value"] == 0.5
    assert v["duplicate_rate"]["value"] == 0 and v["merge_error_rate"]["value"] == 0
    assert v["iou_median"]["value"] == pytest.approx(90 / 110, abs=2e-3)
    assert v["centroid_offset_median_m"]["value"] == pytest.approx(1.0, abs=0.02)
    assert v["centroid_offset_p90_m"]["value"] == pytest.approx(1.0, abs=0.02)
    assert v["recall"]["meets_threshold"] is False and v["precision"]["meets_threshold"] is True
    assert {r["status"] for r in v.values()} == {"NOT_VERIFIED"}             # a fixture never yields PASS or FAIL
    assert v["precision"]["wilson_95"] == quality.wilson(1, 1)
    assert _row(rep, "nakuru", "urban", "false_positive_rate")["status"] == "INFORMATIONAL"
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
    rep = _assess(fx, tmp_path, [{"h3_r9": c, "county": "nairobi", "stratum": "urban"} for c in cells],
                  [{"id": 1, "h3_r9": cells[0], "ring": F.rect("nairobi", 200, 0, 10, 10)},
                   {"id": 2, "h3_r9": cells[0], "ring": F.rect("nairobi", 218, 0, 10, 10)},
                   {"id": 3, "h3_r9": cells[0], "ring": F.rect("nairobi", 300, 0, 10, 10)}])
    g = [m for m in rep["measured_groups"] if (m["county"], m["stratum"]) == ("nairobi", "urban")][0]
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
                   {"h3_r9": mcell, "county": "mombasa", "stratum": "urban", "reviewer_b": "fixture-reviewer-1"},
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
