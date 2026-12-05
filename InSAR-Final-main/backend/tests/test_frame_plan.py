"""County Sentinel-1 frame and coverage planning (scripts/frame_plan.py, scripts/counties.py) — offline.

Fixture: tests/fixtures/frame_plan — an EXCERPT of real ASF catalogue metadata (epochs deliberately
left out) and TEST boundary rectangles. The assertions are about the planner's behaviour on these
inputs; they say nothing about real availability, and a plan is never a coverage result.
"""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from scripts import aois, counties as C, frame_plan as FP, quality

FX = Path(__file__).parent / "fixtures" / "frame_plan"
ADM1, ADM3, SNAP = str(FX / "test-adm1.geojson"), str(FX / "test-adm3.geojson"), FX / "catalogue"


@pytest.fixture(scope="module")
def plan() -> dict:
    return FP.build_plan(SNAP, ADM1, ADM3, ["nairobi"])


def _track(plan, tid):
    return next(t for t in plan["counties"][0]["tracks"] if t["track_id"] == tid)


def _ward(track, name):
    return next(w for w in track["wards"] if w["name"] == name)


# ---- tracks, frames, temporal coverage -----------------------------------------------------------------

def test_tracks_directions_and_frames_come_from_the_catalogue(plan):
    c = plan["counties"][0]
    assert [(t["flight_direction"], t["relative_orbit"]) for t in c["tracks"]] == [
        ("ASCENDING", 57), ("ASCENDING", 130), ("DESCENDING", 79)]
    a57 = _track(plan, "ASCENDING/57")
    assert a57["stack_id"] == "nairobi_ASCENDING_57" and a57["scenes"] == 26 and a57["platforms"] == {"Sentinel-1A": 26}
    assert [(s["slice"], s["nominal_frame"], s["epochs"]) for s in a57["slices"]] == [("a", 1173, 1), ("b", 1176, 25)]
    for s in a57["slices"]:
        assert s["representative_footprint_wkt"].startswith("POLYGON") and len(s["all_footprints_bounds"]) == 4
    assert a57["off_nominal_slice_epochs"] == ["2024-12-27"]
    assert c["coverage_state"] == "not_acquired"                     # a plan is never coverage


def test_epoch_count_cadence_and_the_24_epoch_requirement(plan):
    t = _track(plan, "ASCENDING/57")["temporal"]
    assert (t["epochs"], t["first"], t["last"]) == (26, "2024-12-03", "2025-10-11")
    assert t["median_interval_days"] == 12 and t["meets_min_epochs"] is True and t["min_epochs"] == quality.MIN_EPOCHS == 24
    d = _track(plan, "DESCENDING/79")["temporal"]
    assert d["epochs"] == 20 and d["meets_min_epochs"] is False
    roles = {s["stack_id"]: s["role"] for s in plan["counties"][0]["candidate_stacks"]}
    assert roles == {"nairobi_ASCENDING_57": "required", "nairobi_ASCENDING_130": "required",
                     "nairobi_DESCENDING_79": "not_eligible"}


def test_a_gap_above_36_days_is_flagged_never_concealed(plan):
    a130 = _track(plan, "ASCENDING/130")
    t = a130["temporal"]
    assert t["max_gap_days"] == quality.MAX_GAP_DAYS == 36
    assert t["gaps_over_36_days"] == [{"from": "2025-05-13", "to": "2025-07-12", "days": 60}]
    assert t["meets_min_epochs"] is True                              # enough epochs — and still flagged
    assert t["network_breaks_over_24_days"] == t["gaps_over_36_days"]
    assert any("disconnected network" in r for r in a130["processing_requirements"])
    assert _ward(a130, "Test West")["planning_state"] == "plannable_with_flagged_gaps"
    assert _ward(a130, "Test West")["gaps_over_36_days"] == 1
    md = FP.render_markdown(plan)
    assert "gap 2025-05-13 → 2025-07-12: 60 days (> 36: flagged)" in md
    assert _track(plan, "ASCENDING/57")["temporal"]["gaps_over_36_days"] == []


def test_irregular_epochs_are_listed_and_left_out_of_the_stack_footprint(plan):
    cc = _track(plan, "ASCENDING/130")["county_coverage"]
    assert (cc["epochs"], cc["epochs_regular"], cc["epochs_irregular"]) == (30, 29, 1)
    assert [e["date"] for e in cc["irregular_epochs"]] == ["2024-12-20"]
    assert _track(plan, "ASCENDING/130")["temporal"]["epochs"] == 29


# ---- spatial coverage: county, wards, overlaps, gaps ------------------------------------------------------

def test_partial_footprints_wards_and_stack_assignment(plan):
    c = plan["counties"][0]
    a57, a130 = _track(plan, "ASCENDING/57"), _track(plan, "ASCENDING/130")
    assert 0.77 < a57["county_coverage"]["stack_footprint_fraction"] < 0.78
    assert a57["county_coverage"]["covers_whole_county"] is False
    assert any("needs another track of the same direction" in r for r in a57["processing_requirements"])
    # a ward counts for a stack only when the WHOLE ward is inside ≥ 24 epochs
    assert _ward(a57, "Test East")["planning_state"] == "plannable" and _ward(a57, "Test East")["epochs_full"] == 26
    west = _ward(a57, "Test West")
    assert west["planning_state"] == "partial_footprint_only" and west["epochs_full"] == 0 and west["max_covered_fraction"] < 0.2
    centre = _ward(a57, "Test Centre")                                 # 99.9 % is not the whole ward
    assert centre["planning_state"] == "partial_footprint_only" and 0.99 < centre["max_covered_fraction"] < 0.999
    wards = {w["name"]: w for w in c["wards"]}
    assert wards["Test East"]["ascending_stack"] == "nairobi_ASCENDING_57"
    assert wards["Test West"]["ascending_stack"] == wards["Test Centre"]["ascending_stack"] == "nairobi_ASCENDING_130"
    assert all(w["descending_stack"] is None and w["planning_state"] == "ascending_only" for w in wards.values())
    assert c["ward_state_counts"] == {"ascending_only": 3}


def test_overlaps_and_spatial_gaps_are_reported(plan):
    c = plan["counties"][0]
    ov = {tuple(o["tracks"]): o for o in c["track_overlaps"]}
    assert set(ov) == {("ASCENDING/57", "ASCENDING/130"), ("ASCENDING/57", "DESCENDING/79"), ("ASCENDING/130", "DESCENDING/79")}
    assert ov[("ASCENDING/57", "ASCENDING/130")]["kind"] == "same direction (ascending)"
    assert 0.59 < ov[("ASCENDING/57", "ASCENDING/130")]["overlap_county_fraction"] < 0.62
    assert ov[("ASCENDING/57", "DESCENDING/79")]["kind"] == "ascending+descending"
    g = c["spatial_gaps"]
    assert g["county_fraction_outside_required_ascending_stacks"] == 0.0
    assert g["county_fraction_outside_required_descending_stacks"] == 1.0     # no eligible descending stack
    assert g["wards_ascending_only"] == ["Test Centre", "Test East", "Test West"] and g["wards_without_a_24_epoch_stack"] == []


def test_decomposition_is_not_plannable_without_an_eligible_descending_stack(plan):
    d = plan["counties"][0]["decomposition"]
    assert d["plannable"] is False and d["wards_with_both_directions"] == 0 and d["descending_stacks"] == []
    assert d["common_window"] is None and "no ward is seen whole by both" in d["note"]


def test_wards_are_assigned_by_area_and_minority_wards_are_listed_not_dropped(plan):
    a = plan["counties"][0]["wards_assignment"]
    assert a["wards"] == 3 and a["wards_straddling_county_boundary"] == 0
    assert [m["name"] for m in a["wards_partly_inside_not_assigned"]] == ["Test Fringe"]
    assert 0.24 < a["wards_partly_inside_not_assigned"][0]["area_inside_county_fraction"] < 0.26
    assert 0.91 < a["county_area_inside_assigned_wards_fraction"] < 0.92       # the fringe ward's share is not counted
    assert "Test Far" not in json.dumps(plan)


# ---- synthetic scenes: slices, mosaicking, platforms --------------------------------------------------------

def _scene(name, d, orbit, ring, frame, path=130, platform="Sentinel-1A"):
    from shapely.geometry import Polygon
    return {"name": name, "date": d, "start": d + "T15:00:00Z", "direction": "ASCENDING", "path": path, "orbit": orbit,
            "platform": platform, "frame": frame, "polarization": "VV+VH", "geom": Polygon(ring)}


def test_a_stack_that_needs_two_scenes_per_epoch_is_flagged_with_how_it_is_ordered():
    from datetime import date, timedelta
    from shapely.geometry import box
    county = box(36.0, -1.0, 36.4, 0.0)
    proj = FP._Local(-0.5)
    scenes = []
    for i in range(25):
        d = (date(2025, 1, 1) + timedelta(days=12 * i)).isoformat()
        scenes.append(_scene(f"S{i}a", d, 1000 + i, [(35.5, -1.5), (37.0, -1.5), (37.0, -0.45), (35.5, -0.45)], 1173,
                             platform="Sentinel-1A" if i % 2 else "Sentinel-1D"))
        scenes.append(_scene(f"S{i}b", d, 1000 + i, [(35.5, -0.55), (37.0, -0.55), (37.0, 0.5), (35.5, 0.5)], 1178,
                             platform="Sentinel-1A" if i % 2 else "Sentinel-1D"))
    ward = {"ward_id": "w", "name": "W", "area_km2": 1.0, "area_inside_county_fraction": 1.0,
            "straddles_county_boundary": False, "_geom_m": proj(box(36.1, -0.6, 36.3, -0.4))}     # straddles the slices
    t = FP._track_plan("nakuru", "ASCENDING", 130, scenes, proj(county), proj, [ward])
    cc = t["county_coverage"]
    assert cc["covers_whole_county"] and cc["regular_epochs_needing_more_than_one_scene"] == 25
    assert cc["scenes_needed_per_regular_epoch"] == 2 and t["scenes_per_epoch"] == {"2": 25}
    assert [(s["slice"], s["nominal_frame"]) for s in t["slices"]] == [("a", 1173), ("b", 1178)]
    need = next(r for r in t["processing_requirements"] if "more than one along-track scene" in r)
    assert "25 of 25 regular epochs" in need and "one InSAR_GAMMA job per along-track slice" in need
    assert "synthetic scenes and rasters only" in need and "NOT RUN" in need       # … and what was not verified
    assert any("more than one Sentinel-1 unit" in r and "NOT VERIFIED" in r for r in t["processing_requirements"])
    assert t["wards"][0]["planning_state"] == "plannable" and t["temporal"]["epochs"] == 25


def test_temporal_statistics_on_plain_dates():
    t = FP.temporal(["2025-01-01", "2025-01-13", "2025-03-01", "2025-03-13"])
    assert (t["epochs"], t["span_days"], t["max_interval_days"]) == (4, 71, 47)
    assert t["gaps_over_36_days"] == [{"from": "2025-01-13", "to": "2025-03-01", "days": 47}]
    assert t["sequential_pairs_within_24_days"] == 2 and t["meets_min_epochs"] is False
    assert FP.temporal([])["epochs"] == 0 and FP.temporal([])["meets_min_epochs"] is False


# ---- provenance, determinism, manifest ------------------------------------------------------------------------

def test_the_plan_records_its_sources_query_and_snapshot_hashes(plan):
    src = plan["source"]
    assert src["catalogue"]["endpoint"] == FP.ASF_SEARCH_URL
    assert src["catalogue"]["catalogue_json_sha256"] == hashlib.sha256((SNAP / "catalogue.json").read_bytes()).hexdigest()
    cat = plan["counties"][0]["catalogue"]
    assert cat["sha256"] == hashlib.sha256((SNAP / "nairobi.geojson").read_bytes()).hexdigest()
    assert cat["retrieved_utc"] == "2026-12-04T20:18:36Z" and cat["scenes"] == 77
    assert cat["query"]["platform"] == "Sentinel-1" and cat["query"]["processingLevel"] == "SLC"
    assert cat["query_polygon_covers_county_fraction"] == 1.0
    assert src["county_boundaries"]["sha256"] == hashlib.sha256(Path(ADM1).read_bytes()).hexdigest()
    assert src["ward_boundaries"]["sha256"] == hashlib.sha256(Path(ADM3).read_bytes()).hexdigest()
    text = " ".join(plan["limitations"])
    for needle in ("nothing was ordered, downloaded or processed", "not_acquired", "NOT RUN — DEFERRED BY OWNER",
                   "not legally authoritative", "a covered ward is not a measured ward"):
        assert needle in text
    assert plan["thresholds"]["max_gap_days_status"] == "provisional (05 §6.6)"


def test_the_plan_is_deterministic_and_its_id_is_its_content(plan):
    again = FP.build_plan(SNAP, ADM1, ADM3, ["nairobi"])
    assert FP._canonical(again) == FP._canonical(plan)
    body = {k: v for k, v in plan.items() if k != "plan_id"}
    assert plan["plan_id"] == "frame-plan-20261204-" + hashlib.sha256(FP._canonical(body)).hexdigest()[:12]


def test_write_verify_and_tamper_detection(plan, tmp_path):
    out = tmp_path / "plan"
    manifest = FP.write_plan(plan, out, now=lambda: "2026-12-04T00:00:00Z")
    assert {f["path"] for f in manifest["files"]} == set(FP.PLAN_FILES)
    assert manifest["plan_id"] == plan["plan_id"] and set(manifest["planner"]["code_sha256"]) == {
        "frame_plan.py", "counties.py", "quality.py"}
    assert FP.verify_plan(out) == [] and FP.load_plan(out)["plan_id"] == plan["plan_id"]
    with pytest.raises(FP.Refused, match="never overwritten"):
        FP.write_plan(plan, out)
    csv = (out / "wards.csv").read_text().splitlines()
    assert csv[0].startswith("county,ward_id,ward,") and len(csv) == 1 + 3 * 3
    (out / "frame-plan.md").write_text((out / "frame-plan.md").read_text() + "edited\n")
    assert any("frame-plan.md" in e for e in FP.verify_plan(out))
    with pytest.raises(FP.Refused, match="frame plan invalid"):
        FP.load_plan(out)


def test_an_edited_or_truncated_snapshot_is_refused(tmp_path):
    snap = tmp_path / "snap"
    shutil.copytree(SNAP, snap)
    g = snap / "nairobi.geojson"
    doc = json.loads(g.read_text())
    doc["features"] = doc["features"][:-1]
    g.write_text(json.dumps(doc))
    with pytest.raises(FP.Refused, match="does not match the snapshot's SHA-256"):
        FP.build_plan(snap, ADM1, ADM3, ["nairobi"])
    with pytest.raises(FP.Refused, match="not a pe-insar-s1-catalogue/1 snapshot|unreadable"):
        FP.build_plan(tmp_path / "nothing", ADM1, ADM3, ["nairobi"])
    with pytest.raises(FP.Refused, match="no county"):
        FP.build_plan(SNAP, ADM1, ADM3, ["mombasa"])


def test_scenes_without_required_metadata_are_left_out_and_reported(tmp_path):
    snap = tmp_path / "snap"
    shutil.copytree(SNAP, snap)
    doc = json.loads((snap / "nairobi.geojson").read_text())
    doc["features"][0]["properties"]["orbit"] = None
    del doc["features"][1]["properties"]["frameNumber"]
    raw = json.dumps(doc).encode()
    (snap / "nairobi.geojson").write_bytes(raw)
    cat = json.loads((snap / "catalogue.json").read_text())
    cat["counties"]["Nairobi"]["sha256"] = hashlib.sha256(raw).hexdigest()
    (snap / "catalogue.json").write_text(json.dumps(cat))
    c = FP.build_plan(snap, ADM1, ADM3, ["nairobi"])["counties"][0]
    assert len(c["catalogue"]["scenes_left_out"]) == 1 and "['orbit']" in c["catalogue"]["scenes_left_out"][0]
    assert c["catalogue"]["optional_properties_missing_on_some_scenes"] == ["frameNumber"]
    assert sum(t["scenes"] for t in c["tracks"]) == 76


# ---- fetching (no network in tests) ------------------------------------------------------------------------------

def test_fetch_writes_a_snapshot_with_query_hash_and_retrieval_time_and_never_overwrites(tmp_path):
    fc, src = FP.read_boundary(ADM1)
    geoms = FP.county_geometries(fc, [C.NAIROBI])
    payload = (SNAP / "nairobi.geojson").read_bytes()
    seen = []

    def http_get(url):
        seen.append(url)
        return payload
    doc = FP.fetch_catalogue(tmp_path / "s", geoms, src, start="2024-12-01", end="2026-01-31",
                             http_get=http_get, now=lambda: "2026-12-04T00:00:00Z")
    assert len(seen) == 1 and seen[0].startswith(FP.ASF_SEARCH_URL + "?") and "processingLevel=SLC" in seen[0]
    meta = doc["counties"]["Nairobi"]
    assert meta == {"file": "nairobi.geojson", "query": meta["query"], "retrieved_utc": "2026-12-04T00:00:00Z",
                    "scenes": 77, "sha256": hashlib.sha256(payload).hexdigest()}
    from shapely import wkt
    assert wkt.loads(meta["query"]["intersectsWith"]).contains(geoms["nairobi"][0])      # a superset of the county
    assert doc["boundaries_sha256"] == src["sha256"]
    FP.build_plan(tmp_path / "s", ADM1, ADM3, ["nairobi"])                                # the snapshot is usable offline
    with pytest.raises(FP.Refused, match="never overwritten"):
        FP.fetch_catalogue(tmp_path / "s", geoms, src, start="2024-12-01", end="2026-01-31", http_get=http_get)
    with pytest.raises(FP.Refused, match="did not return a GeoJSON"):
        FP.fetch_catalogue(tmp_path / "bad", geoms, src, start="2024-12-01", end="2026-01-31", http_get=lambda u: b"<html>")
    with pytest.raises(FP.Refused, match="HTTPS only"):
        FP._http_get("http://example.invalid/search")


def test_cli_plan_and_verify(tmp_path, capsys):
    out = tmp_path / "p"
    assert FP.main(["plan", "--catalogue", str(SNAP), "--county-boundaries", ADM1, "--ward-boundaries", ADM3,
                    "--county", "nairobi", "--out", str(out)]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["counties"]["nairobi"]["decomposition_wards"] == [0, 3]
    assert FP.main(["verify", str(out)]) == 0
    assert FP.main(["plan", "--catalogue", str(SNAP), "--county-boundaries", ADM1, "--ward-boundaries", ADM3,
                    "--county", "nairobi", "--out", str(out)]) == 1                      # refuses to overwrite
    assert FP.main(["plan", "--catalogue", str(SNAP), "--county-boundaries", str(tmp_path / "none.geojson"),
                    "--ward-boundaries", ADM3, "--out", str(tmp_path / "q")]) == 1
    assert "ERROR" in capsys.readouterr().err


# ---- county configuration ------------------------------------------------------------------------------------------

def test_the_three_counties_are_configured_and_are_not_the_five_aois_renamed():
    assert [c.code for c in C.COUNTIES] == ["nairobi", "mombasa", "nakuru"]
    assert {a.code for a in aois.REGISTRY} == {"huruma", "mombasa", "kileleshwa", "kilimani", "south_c"}   # unchanged
    for c in C.COUNTIES:
        w, s, e, n = c.bbox
        assert (e - w) * 111 > 20 and (n - s) * 111 > 20                # tens of km — a county, not a 2 km tile
    assert C.NAKURU.bbox[3] - C.NAKURU.bbox[1] > 1.0


def test_configured_stacks_are_the_required_stacks_of_the_real_plan():
    real = json.loads((FX / "real-plan-summary.json").read_text())
    assert real["plan_id"] == C.FRAME_PLAN_ID
    want = {}
    for code, c in real["counties"].items():
        for s in c["candidate_stacks"]:
            if s["role"] == "required":
                want[s["stack_id"]] = (s["scenes_needed_per_regular_epoch"], round(s["stack_footprint_fraction"], 3))
            assert s["meets_min_epochs"] is True or s["role"] == "not_eligible"
    assert {s.stack_id: (s.scenes_per_epoch, s.county_fraction) for s in C.STACKS} == want
    # Nakuru is justified by source metadata: an ascending and a descending stack with ≥ 24 epochs each
    nak = {s["stack_id"]: s for s in real["counties"]["nakuru"]["candidate_stacks"]}
    assert nak["nakuru_ASCENDING_130"]["epochs_regular"] >= 24 and nak["nakuru_DESCENDING_152"]["epochs_regular"] >= 24
    assert nak["nakuru_ASCENDING_130"]["wards_meeting_min_epochs"] == real["counties"]["nakuru"]["wards"] == 56
    assert real["counties"]["nakuru"]["decomposition"]["wards_with_both_directions"] == 56
    assert nak["nakuru_ASCENDING_130"]["scenes_needed_per_regular_epoch"] == 2      # … and it needs two scenes per epoch
    assert real["counties"]["nairobi"]["wards"] == 85 and real["counties"]["mombasa"]["wards"] == 29
    for code in real["counties"]:
        b, cfg = real["counties"][code]["bounds"], C.by_code(code).bbox
        assert cfg[0] <= b[0] and cfg[1] <= b[1] and cfg[2] >= b[2] and cfg[3] >= b[3]      # the grid frame holds the county
        assert all(abs(x - y) < 0.002 for x, y in zip(cfg, b))


def test_tiles_are_aoi_shaped_units_resolved_only_for_the_pipeline():
    tiles = C.all_tiles(C.NAIROBI)
    assert len(tiles) == len(set(tiles)) and tiles[0] == "nairobi_t00_00"
    assert C.tile_rows(C.NAIROBI) == 7 and len(C.all_tiles(C.NAKURU)) > 700
    a = aois.by_code("nairobi_t03_04")
    assert a.code == "nairobi_t03_04" and a.side_m == C.TILE_SIDE_M and a.external_anchor is False
    assert a.tracks == (("ASCENDING", 57), ("ASCENDING", 130), ("DESCENDING", 79)) and a.processing_mode == "decomposition"
    assert a.n_synthetic_buildings == 0
    got, want = aois.bbox(a), C.tile_bbox(C.NAIROBI, 3, 4)
    assert all(abs(x - y) < 1e-9 for x, y in zip(got, want))            # the tile's grid cell IS its AOI box
    # rows stack exactly and neighbours in a row share an edge: no gap, no overlap
    assert abs(C.tile_bbox(C.NAIROBI, 3, 4)[2] - C.tile_bbox(C.NAIROBI, 3, 5)[0]) < 1e-12
    assert abs(C.tile_bbox(C.NAIROBI, 3, 4)[3] - C.tile_bbox(C.NAIROBI, 4, 4)[1]) < 1e-12
    for bad in ("nairobi_t99_00", "nairobi_t03_99", "kisumu_t00_00", "nairobi", "nope", "nairobi_t3_4"):
        with pytest.raises(KeyError):
            aois.by_code(bad)
    assert all(not c.startswith(("nairobi_t", "nakuru_t", "mombasa_t")) for c in (x.code for x in aois.REGISTRY))
    assert C.stack_by_id("nakuru_ASCENDING_130").track == "ASCENDING/130" and len(C.stacks_of("nairobi")) == 3
