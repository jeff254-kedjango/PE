"""M7 §4.6 quality and acceptance engineering (scripts/quality.py; 05 §6.6).

Fixtures are SYNTHETIC rasters / contract entries: a pass here shows that each gate and report behaves
as specified. It is not evidence of real-world county-scale quality (NOT RUN — DEFERRED BY OWNER).
"""
from __future__ import annotations

import importlib
import json
from datetime import date
from pathlib import Path

import numpy as np
import pytest
import shapely

from scripts import _verify_prejoin, datasets, join_insar, quality as Q
from scripts import provenance as prov

from ._dataset_helpers import make_generation, measured_entry, monthly_dates, template  # noqa: F401
from ._m7_helpers import DEAD_COLS, GRID, STEP, JoinInputs, epoch_dates

TRACK = "ASCENDING/57"
NOW = date(2026, 12, 4)


@pytest.fixture
def data(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("INSAR_DATA_DIR", str(d))
    monkeypatch.delenv(Q.CLOSURE_THRESHOLD_ENV, raising=False)
    for var in ("INSAR_ENV", "INSAR_JWT_PUBLIC_KEY", "INSAR_JWT_PUBLIC_KEY_PATH", "REDIS_URL"):
        monkeypatch.delenv(var, raising=False)
    return d


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    ji = JoinInputs()
    ji.root = tmp_path / "inputs"
    ji.install(monkeypatch, ji.root)
    return ji


def _measured(data, inputs, dates, **kw) -> Path:
    inputs.add(inputs.root, "huruma", TRACK, dates, **kw)
    assert join_insar.main(["--aoi", "huruma", "--track", TRACK, "--rebuild-db", "--publish"]) == 0
    return datasets.generation_dir(data, datasets.read_pointer(data)["generation_id"])


# ---- the ≥ 24-epoch gate ------------------------------------------------------------------------------------

def test_the_threshold_values_are_the_specified_ones():
    assert (Q.MIN_EPOCHS, Q.MAX_GAP_DAYS, Q.FRESHNESS_DAYS, Q.NOT_VALIDATED) == (24, 36, 90, "NOT VALIDATED")
    assert set(Q.PROVISIONAL) == {"max_gap_days", "freshness_days"}          # the epoch floor is not provisional


@pytest.mark.parametrize("n,ok", [(0, False), (1, False), (23, False), (24, True), (61, True)])
def test_epoch_gate_boundary(n, ok):
    dates = epoch_dates(n) if n else []
    assert Q.temporal_check(dates)["meets_min_epochs"] is ok
    if ok:
        assert Q.require_min_epochs(dates)["n_epochs"] == n
    else:
        with pytest.raises(Q.GateFailed, match=f"only {n} epochs"):
            Q.require_min_epochs(dates, what="stack")


def test_duplicate_dates_do_not_count_twice_and_mintpy_dates_are_understood():
    assert Q.temporal_check(["20250101", "2025-01-01", "20250113"])["n_epochs"] == 2
    assert Q.temporal_check(epoch_dates(23) + epoch_dates(23))["meets_min_epochs"] is False


def test_prejoin_gates_fail_a_short_stack_and_flag_a_long_gap_without_h5py():
    vel = np.full((40, 40), -0.004, dtype=np.float32)
    fails, flags = _verify_prejoin.evaluate("gacos", 4326, vel, epoch_dates(23), log=lambda *_: None)
    assert fails == ["only 23 epochs (emit_parquet requires >= 24)"] and flags == []
    fails, flags = _verify_prejoin.evaluate("gacos", 4326, vel, epoch_dates(26, gap_after=10), log=lambda *_: None)
    assert fails == [] and len(flags) == 1 and "60 days" in flags[0] and "FLAGGED" in flags[0]
    fails, _ = _verify_prejoin.evaluate("height_correlation", 32737, np.zeros((4, 4), dtype=np.float32), None, log=lambda *_: None)
    assert len(fails) == 4 and any("timeseries.h5 missing" in f for f in fails)       # the existing gates still fire


def test_a_short_descending_stack_is_not_used_and_no_horizontal_drift_is_produced(data, inputs, capsys):
    inputs.add(inputs.root, "kilimani", "ASCENDING/57", epoch_dates(26))
    inputs.add(inputs.root, "kilimani", "DESCENDING/79", epoch_dates(20))            # below the gate
    assert join_insar.main(["--aoi", "kilimani", "--track", "ASCENDING/57", "--rebuild-db", "--publish"]) == 0
    assert "the descending stack is NOT used" in capsys.readouterr().err
    e = datasets.load_active_manifest(data)["aois"]["kilimani"]
    assert e["processing_mode"] == {"configured": "decomposition", "processed": "single_look"}
    assert e["flight_directions"] == ["ASCENDING"] and e["layers"]["horizontal_drift"]["classification"] == "unavailable"
    assert "configured for decomposition but processed single_look" in e["limitations"]
    assert Q.aoi_quality(e)["horizontal_drift"]["reportable"] is False
    assert [s["stack"] for s in e["layers"]["velocity"]["quality"]["stacks"]] == ["kilimani_ASCENDING_57"]


def test_a_descending_only_join_is_single_look_and_is_not_decomposed_against_itself(data, inputs):
    inputs.add(inputs.root, "kilimani", "DESCENDING/79", epoch_dates(26))
    assert join_insar.main(["--aoi", "kilimani", "--track", "DESCENDING/79", "--rebuild-db", "--publish"]) == 0
    e = datasets.load_active_manifest(data)["aois"]["kilimani"]
    assert e["flight_directions"] == ["DESCENDING"] and e["processing_mode"]["processed"] == "single_look"
    assert e["layers"]["horizontal_drift"]["classification"] == "unavailable"
    assert [s["stack"] for s in e["layers"]["velocity"]["quality"]["stacks"]] == ["kilimani_DESCENDING_79"]
    assert len(e["layers"]["velocity"]["inputs"]) == 4                      # one stack's products, once


def test_two_stacks_that_both_pass_are_both_recorded(data, inputs):
    inputs.add(inputs.root, "kilimani", "ASCENDING/57", epoch_dates(26))
    inputs.add(inputs.root, "kilimani", "DESCENDING/79", epoch_dates(25, first="2025-04-10"))
    assert join_insar.main(["--aoi", "kilimani", "--track", "ASCENDING/57", "--rebuild-db", "--publish"]) == 0
    e = datasets.load_active_manifest(data)["aois"]["kilimani"]
    stacks = e["layers"]["velocity"]["quality"]["stacks"]
    assert [(s["stack"], s["orbit_direction"], s["n_epochs"], s["meets_min_epochs"]) for s in stacks] == [
        ("kilimani_ASCENDING_57", "ASCENDING", 26, True), ("kilimani_DESCENDING_79", "DESCENDING", 25, True)]
    assert e["flight_directions"] == ["ASCENDING", "DESCENDING"]


# ---- the 36-day gap check --------------------------------------------------------------------------------------

@pytest.mark.parametrize("gap,flagged", [(36, False), (37, True), (60, True)])
def test_gap_boundary_is_flagged_not_failed(gap, flagged):
    t = Q.temporal_check(epoch_dates(26, gap_after=5, gap_days=gap))
    assert t["meets_min_epochs"] is True and t["max_interval_days"] == gap
    assert (t["gap_check"] == "flagged") is flagged and bool(t["gaps_over_limit"]) is flagged
    assert t["max_gap_days_status"] == "provisional"
    if flagged:
        assert t["gaps_over_limit"][0]["days"] == gap


def test_a_flagged_gap_travels_with_the_generation_the_status_and_the_api(data, inputs, capsys):
    dates = epoch_dates(26, gap_after=10)
    gen = _measured(data, inputs, dates)
    assert "FLAGGED in the manifest" in capsys.readouterr().err
    e = datasets.load_manifest(gen)["aois"]["huruma"]
    q = e["layers"]["velocity"]["quality"]
    gap = {"from": dates[10], "to": dates[11], "days": 60}
    assert q["temporal_gap_check"] == "flagged" and q["stacks"][0]["gaps_over_limit"] == [gap]
    assert any("temporal gap of 60 days" in x and "flagged, not concealed" in x for x in e["limitations"])
    assert any("temporal gap of 60 days" in x for x in e["layers"]["velocity"]["limitations"])
    assert prov.validate_aoi_entry("huruma", e) == []                    # flagged, still a valid generation
    st = datasets.status(data)
    assert st["valid"] and st["quality"]["huruma"]["temporal_gaps_flagged"] == [{"stack": "huruma_ASCENDING_57", **gap}]
    from fastapi.testclient import TestClient
    from app import config, main
    importlib.reload(config)
    importlib.reload(main)
    with TestClient(main.app) as client:
        h = client.get("/health/dataset").json()
        assert h["quality"]["huruma"]["temporal_gaps_flagged"] == [{"stack": "huruma_ASCENDING_57", **gap}]
        assert h["quality"]["huruma"]["meets_min_epochs"] is True
        import struct
        payload = client.get("/aoi/huruma/bundle").content
        hdr = json.loads(payload[4:4 + struct.unpack("<I", payload[:4])[0]])
        bq = hdr["dataset"]["quality"]
        assert bq["temporal_gaps_flagged"][0]["days"] == 60 and bq["external_validation"] == "NOT VALIDATED"
        assert bq["deformation_origin"] == "satellite_derived" and bq["horizontal_drift"]["reportable"] is False
        assert bq["freshness"] == {"last_acquisition": dates[-1], "limit_days": 90, "limit_status": "provisional", "applies": True}


# ---- freshness (90 days, provisional) ------------------------------------------------------------------------------

@pytest.mark.parametrize("last,state,age", [("2026-09-05", "fresh", 90), ("2026-09-04", "stale", 91), ("2026-12-04", "fresh", 0)])
def test_freshness_boundary(last, state, age):
    f = Q.freshness(last, now=NOW)
    assert (f["state"], f["age_days"], f["limit_days"], f["limit_status"]) == (state, age, 90, "provisional")


def test_simulated_or_missing_deformation_is_never_fresh(tmp_path):
    assert Q.freshness(None, now=NOW)["state"] == "not_applicable"
    synth = datasets.seeded_entry(__import__("scripts.aois", fromlist=["x"]).HURUMA, "synthetic")
    assert Q.entry_freshness(synth, now=NOW)["state"] == "not_applicable"
    q = Q.aoi_quality(synth, now=NOW)
    assert q["deformation_origin"] == "simulated" and q["stacks"] == [] and q["meets_min_epochs"] is None
    assert q["horizontal_drift"]["reportable"] is False and q["external_validation"] == "NOT VALIDATED"
    e = measured_entry("huruma", tmp_path)                                 # newest acquisition 2026-05-01
    assert Q.entry_freshness(e, now=NOW) == {"limit_days": 90, "limit_status": "provisional", "state": "stale",
                                              "last_acquisition": "2026-05-01", "age_days": 217}
    assert Q.entry_freshness(e, now=date(2026, 6, 1))["state"] == "fresh"


def test_a_stale_stack_is_reported_by_status_and_api_and_stays_valid(data, inputs):
    _measured(data, inputs, epoch_dates(26, first="2025-01-04"))            # ends 2025-10-31: stale today
    st = datasets.status(data)
    assert st["valid"] is True and st["stale_aois"] == ["huruma"]
    assert st["quality"]["huruma"]["freshness"]["state"] == "stale"
    from fastapi.testclient import TestClient
    from app import config, main
    importlib.reload(config)
    importlib.reload(main)
    with TestClient(main.app) as client:
        r = client.get("/health/dataset")
        assert r.status_code == 200 and r.json()["stale_aois"] == ["huruma"]
        assert r.json()["quality"]["huruma"]["freshness"]["age_days"] > 90


def test_a_synthetic_generation_reports_not_applicable_never_fresh_or_stale(data, template):
    make_generation(data, template, activate=True)
    st = datasets.status(data)
    assert st["stale_aois"] == [] and {q["freshness"]["state"] for q in st["quality"].values()} == {"not_applicable"}
    assert {q["deformation_origin"] for q in st["quality"].values()} == {"simulated"}


# ---- velocity σ and closure residual -------------------------------------------------------------------------------

def test_sigma_is_summarised_and_null_means_not_measured():
    r = Q.sigma_report([0.5, 1.5, None, float("nan"), 2.5])
    assert (r["n_total"], r["n_with_value"], r["n_without_value"]) == (5, 3, 2)
    assert (r["min"], r["median"], r["max"]) == (0.5, 1.5, 2.5) and r["quantity"] == "velocity_sigma_mm_yr"


def test_closure_has_no_built_in_threshold(monkeypatch):
    monkeypatch.delenv(Q.CLOSURE_THRESHOLD_ENV, raising=False)
    assert Q.closure_threshold() is None
    none = Q.closure_report([None, float("nan")])
    assert none["status"] == "NOT AVAILABLE" and "no triplets" in none["reason"] and none["n_over_threshold"] is None
    rep = Q.closure_report([0.2, 0.9, None])
    assert rep["status"] == "REPORTED — THRESHOLD NOT SET" and rep["threshold_rad"] is None and rep["n_over_threshold"] is None
    assert (rep["n_with_value"], rep["max"]) == (2, 0.9) and "deferred to the real-data phase" in rep["reason"]


def test_a_configured_closure_threshold_flags_exceedances_and_is_labelled_an_operator_setting(monkeypatch):
    monkeypatch.setenv(Q.CLOSURE_THRESHOLD_ENV, "0.5")
    assert Q.closure_threshold() == 0.5
    rep = Q.closure_report([0.2, 0.9, 0.7, None], Q.closure_threshold())
    assert rep["status"] == "FLAGGED" and rep["n_over_threshold"] == 2 and rep["threshold_source"] == Q.CLOSURE_THRESHOLD_ENV
    assert "not a validated limit" in rep["reason"]
    assert Q.closure_report([0.2, 0.3], 0.5)["status"] == "WITHIN CONFIGURED THRESHOLD"
    for bad in ("abc", "0", "-1", "nan"):
        monkeypatch.setenv(Q.CLOSURE_THRESHOLD_ENV, bad)
        with pytest.raises(Q.Refused):
            Q.closure_threshold()


# ---- per-ward measured-pixel fraction ---------------------------------------------------------------------------------

def test_ward_coverage_counts_every_building_once_and_hides_nothing():
    wards = [{"ward_id": "A", "name": "A", "geometry": shapely.box(0, 0, 1, 1)},
             {"ward_id": "B", "name": "B", "geometry": shapely.box(1, 0, 2, 1)},
             {"ward_id": "C", "name": "C", "geometry": shapely.box(5, 5, 6, 6)}]
    b = [{"lon": 0.2, "lat": 0.5, "measured": True, "defensible": True},
         {"lon": 0.4, "lat": 0.5, "measured": True, "defensible": False},
         {"lon": 0.6, "lat": 0.5, "measured": False, "defensible": False},
         {"lon": 0.8, "lat": 0.5, "measured": False, "defensible": False},
         {"lon": 1.0, "lat": 0.5, "measured": True, "defensible": True},        # on the shared edge: counted once
         {"lon": 1.5, "lat": 0.5, "measured": False, "defensible": False},
         {"lon": 9.0, "lat": 9.0, "measured": True, "defensible": True}]        # in no ward
    cov = Q.ward_coverage(b, wards)
    rows = {r["ward_id"]: r for r in cov["wards"]}
    assert (rows["A"]["buildings"], rows["A"]["measured"], rows["A"]["unmeasured"]) == (5, 3, 2)
    assert rows["A"]["measured_fraction"] == 0.6 and rows["A"]["defensible_fraction"] == 0.4
    assert rows["B"]["buildings"] == 1 and rows["B"]["measured_fraction"] == 0.0
    assert rows["C"]["buildings"] == 0 and rows["C"]["measured_fraction"] is None        # nothing to measure ≠ 0 or 1
    assert cov["outside_ward_boundaries"] == {"buildings": 1, "measured": 1}
    assert sum(r["buildings"] for r in cov["wards"]) + cov["outside_ward_boundaries"]["buildings"] == len(b)
    assert cov["total"] == {"buildings": 7, "measured": 4, "unmeasured": 3, "measured_fraction": round(4 / 7, 6)}
    assert "NOT stable and NOT safe" in cov["definitions"]["unmeasured"]
    assert Q.ward_coverage([], wards)["total"]["measured_fraction"] is None


def test_generation_report_gives_per_ward_fractions_sigma_closure_and_not_validated(data, inputs, tmp_path):
    from scripts import aois
    gen = _measured(data, inputs, epoch_dates(26), closure=0.4)
    lon0, lat0 = aois.HURUMA.center_lon, aois.HURUMA.center_lat
    half = GRID / 2 * STEP
    west = shapely.box(lon0 - half - 1e-3, lat0 - half - 1e-3, lon0 - half + 3 * STEP, lat0 + half + 1e-3)   # 3 columns
    east = shapely.box(lon0 - half + 3 * STEP, lat0 - half - 1e-3, lon0 + half + 1e-3, lat0 + half + 1e-3)   # 9 columns
    wards = tmp_path / "wards.geojson"
    wards.write_text(json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"shapeName": "Test West", "shapeID": "T-W"}, "geometry": shapely.geometry.mapping(west)},
        {"type": "Feature", "properties": {"shapeName": "Test East", "shapeID": "T-E"}, "geometry": shapely.geometry.mapping(east)},
        {"type": "Feature", "properties": {"shapeName": "Far", "shapeID": "T-F"}, "geometry": shapely.geometry.mapping(shapely.box(10, 10, 11, 11))}]}))
    rep = Q.generation_report(gen, wards_spec=str(wards), now=NOW)
    assert rep["format"] == Q.REPORT_FORMAT and rep["data_origin"] == "satellite_derived"
    assert rep["external_validation"]["status"] == "NOT VALIDATED" and "no GNSS or levelling reference data" in rep["external_validation"]["reason"]
    a = rep["aois"]["huruma"]
    n_dead = GRID * len(DEAD_COLS)
    assert a["buildings"] == {"total": 144, "measured": 144 - n_dead, "unmeasured": n_dead,
                              "defensible": a["buildings"]["defensible"], "measured_fraction": round((144 - n_dead) / 144, 6)}
    w = {r["name"]: r for r in a["ward_coverage"]["wards"]}
    assert set(w) == {"Test West", "Test East"}                               # only wards meeting the AOI are loaded
    assert (w["Test West"]["buildings"], w["Test West"]["measured"]) == (3 * GRID, GRID)        # 2 of its 3 columns are dead
    assert w["Test West"]["measured_fraction"] == round(1 / 3, 6) and w["Test West"]["unmeasured"] == 2 * GRID
    assert (w["Test East"]["buildings"], w["Test East"]["measured_fraction"]) == (9 * GRID, 1.0)
    assert a["ward_coverage"]["outside_ward_boundaries"]["buildings"] == 0
    assert a["ward_boundaries"]["sha256"] == datasets.sha256_file(wards)
    assert a["velocity_sigma"]["n_with_value"] == 144 - n_dead and a["velocity_sigma"]["n_without_value"] == n_dead
    assert a["closure"]["status"] == "REPORTED — THRESHOLD NOT SET" and a["closure"]["n_with_value"] == 144 - n_dead
    assert round(a["closure"]["median"], 3) == 0.4
    assert a["defensibility_gate"]["r2_min"] == 0.7 and a["defensibility_gate"]["sigma_max_mm_yr"] > 0     # the existing gate
    assert a["meets_min_epochs"] is True and a["external_validation"] == "NOT VALIDATED"
    assert a["horizontal_drift"]["reportable"] is False and a["horizontal_drift"]["buildings_decomposed_2look"] == 0
    assert rep["thresholds"]["closure_threshold_status"].startswith("NOT SET")
    assert Q.ENGINEERING_NOTICE in rep["limitations"] and Q.SYNTHETIC_NOTICE not in rep["limitations"]
    no_wards = Q.generation_report(gen, now=NOW)["aois"]["huruma"]["ward_coverage"]
    assert no_wards["wards"] == [] and "not computed" in no_wards["wards_status"] and no_wards["total"]["buildings"] == 144


def test_a_report_on_synthetic_data_says_so_first(data, template, monkeypatch):
    gen = make_generation(data, template, activate=True)
    rep = Q.generation_report(gen, now=NOW)
    assert rep["data_origin"] == "simulated" and rep["limitations"][0] == Q.SYNTHETIC_NOTICE
    for a in rep["aois"].values():
        assert a["deformation_origin"] == "simulated" and a["freshness"]["state"] == "not_applicable"
        assert a["horizontal_drift"]["reportable"] is False and a["external_validation"] == "NOT VALIDATED"
    monkeypatch.setenv(Q.CLOSURE_THRESHOLD_ENV, "0.3")
    flagged = Q.generation_report(gen, now=NOW)
    assert flagged["thresholds"]["closure_rms_max_rad"] == 0.3 and flagged["thresholds"]["closure_threshold_status"] == "configured by the operator"
    assert all(a["closure"]["n_over_threshold"] is not None for a in flagged["aois"].values())


def test_only_finalized_generations_are_reported(data, inputs):
    inputs.add(inputs.root, "huruma", TRACK, epoch_dates(26))
    assert join_insar.main(["--aoi", "huruma", "--track", TRACK]) == 0       # a candidate
    gid = datasets.list_generations(data)[0]["generation_id"]
    with pytest.raises(Q.Refused, match="is candidate"):
        Q.generation_report(data / "generations" / gid)


# ---- external validation (GNSS / levelling) -------------------------------------------------------------------------------

def _reference(points, *, synthetic, kind="gnss"):
    return {"format": Q.REFERENCE_FORMAT, "kind": kind, "synthetic": synthetic,
            "source": {"name": "TEST reference", "citation": "generated for tests"}, "points": points}


BLD = [{"lon": 36.8740, "lat": -1.2510, "measured": True, "velocity_mm_yr": -4.0},
       {"lon": 36.8741, "lat": -1.2510, "measured": True, "velocity_mm_yr": -6.0},
       {"lon": 36.8742, "lat": -1.2510, "measured": False, "velocity_mm_yr": None},
       {"lon": 36.9000, "lat": -1.2510, "measured": True, "velocity_mm_yr": 30.0}]
PT = {"id": "P1", "lon": 36.87405, "lat": -1.2510, "vertical_velocity_mm_yr": -4.5, "sigma_mm_yr": 0.5}


def test_without_reference_data_the_status_is_exactly_not_validated():
    r = Q.external_validation(BLD, None)
    assert r["status"] == "NOT VALIDATED" and r["compared"] == 0 and r["comparisons"] == []
    assert Q.external_validation(None, None, radius_m=50, tolerance_mm_yr=2)["status"] == "NOT VALIDATED"


def test_a_synthetic_reference_exercises_the_comparison_and_stays_not_validated():
    r = Q.external_validation(BLD, _reference([PT], synthetic=True), radius_m=50, tolerance_mm_yr=2)
    assert r["status"] == "NOT VALIDATED" and "SYNTHETIC" in r["reason"]
    assert r["compared"] == 1 and r["comparisons"][0] == {
        "id": "P1", "buildings": 2, "insar_median_mm_yr": -5.0, "reference_mm_yr": -4.5,
        "reference_sigma_mm_yr": 0.5, "difference_mm_yr": -0.5}              # unmeasured and distant buildings excluded
    assert r["rmse_mm_yr"] == 0.5


def test_real_reference_needs_a_radius_and_a_tolerance_given_by_the_operator():
    ref = _reference([PT, {"id": "P2", "lon": 30.0, "lat": 2.0, "vertical_velocity_mm_yr": 0.0}], synthetic=False, kind="levelling")
    assert Q.external_validation(BLD, ref)["status"] == "NOT VALIDATED"                       # no radius: nothing compared
    no_tol = Q.external_validation(BLD, ref, radius_m=50)
    assert no_tol["status"] == "COMPARED — NO ACCEPTANCE TOLERANCE GIVEN" and no_tol["compared"] == 1
    assert no_tol["comparisons"][1] == {"id": "P2", "buildings": 0, "difference_mm_yr": None,
                                        "note": "no measured building within the radius"}
    assert Q.external_validation(BLD, ref, radius_m=50, tolerance_mm_yr=1.0)["status"] == "VALIDATED WITHIN GIVEN TOLERANCE"
    assert Q.external_validation(BLD, ref, radius_m=50, tolerance_mm_yr=0.1)["status"] == "DISAGREES WITH REFERENCE"
    assert Q.external_validation([], ref, radius_m=50, tolerance_mm_yr=1.0)["status"] == "NOT VALIDATED"


@pytest.mark.parametrize("mutate,msg", [
    (lambda d: d.update(format="x"), "not a pe-insar-validation-reference/1"),
    (lambda d: d.update(kind="rumour"), "reference kind"),
    (lambda d: d.update(source={"name": "x"}), "names its source"),
    (lambda d: d.pop("synthetic"), "states whether it is synthetic"),
    (lambda d: d.update(points=[]), "at least one point"),
    (lambda d: d["points"][0].update(vertical_velocity_mm_yr=float("nan")), "finite numbers"),
])
def test_unattributed_or_malformed_reference_data_is_refused(mutate, msg):
    doc = _reference([dict(PT)], synthetic=False)
    mutate(doc)
    with pytest.raises(Q.Refused, match=msg):
        Q.check_reference(doc)


def test_a_reference_cannot_validate_a_generation_without_measured_deformation(data, template, tmp_path):
    gen = make_generation(data, template, activate=True)
    rep = Q.generation_report(gen, reference=_reference([PT], synthetic=False), radius_m=5000, tolerance_mm_yr=100, now=NOW)
    assert rep["external_validation"]["status"] == "NOT VALIDATED" and "nothing to validate" in rep["external_validation"]["reason"]


def test_cli_report(data, template, tmp_path, capsys):
    make_generation(data, template, activate=True)
    out = tmp_path / "q.json"
    assert Q.main(["--data-dir", str(data), "report", "--out", str(out)]) == 0
    assert "external validation: NOT VALIDATED" in capsys.readouterr().out
    assert json.loads(out.read_text())["data_origin"] == "simulated"
    assert Q.main(["--data-dir", str(tmp_path / "empty"), "report"]) == 1
    assert "no active dataset generation" in capsys.readouterr().err


# ---- M7 hardening (2026-12-05): freshness of a two-stack AOI, malformed stack records ------------------------------

def test_an_aoi_is_as_fresh_as_its_oldest_stack(tmp_path):
    """Regression: freshness was read from the end of `date_range`, which spans BOTH stacks — a
    decomposition AOI whose ascending stack (the served series) ended 217 days ago read as fresh
    because its descending stack was 14 days old."""
    from ._dataset_helpers import twelve_day_dates
    asc = monthly_dates()                                                   # … 2026-05-01
    desc = twelve_day_dates(first="2025-04-01", last="2026-11-20")
    e = measured_entry("huruma", tmp_path / "m", mode="decomposition", asc_dates=asc, desc_dates=desc)
    stacks = e["layers"]["velocity"]["quality"]["stacks"]
    assert sorted(s["last"] for s in stacks) == [asc[-1], desc[-1]] and e["layers"]["velocity"]["date_range"][1] == desc[-1]
    f = Q.entry_freshness(e, now=date(2026, 12, 4))
    assert f["state"] == "stale" and f["last_acquisition"] == asc[-1] and f["age_days"] == (date(2026, 12, 4) - date.fromisoformat(asc[-1])).days
    assert Q.aoi_quality(e, now=date(2026, 12, 4))["freshness"]["state"] == "stale"
    # both stacks recent → fresh, reported from the older of the two
    e2 = measured_entry("huruma", tmp_path / "m2", mode="decomposition",
                        asc_dates=twelve_day_dates(first="2025-04-01", last="2026-11-08"), desc_dates=desc)
    f2 = Q.entry_freshness(e2, now=date(2026, 12, 4))
    assert f2["state"] == "fresh" and f2["last_acquisition"] == min(s["last"] for s in e2["layers"]["velocity"]["quality"]["stacks"])
    # an entry without per-stack records (written before they existed) keeps the recorded range
    legacy = json.loads(json.dumps(e))
    del legacy["layers"]["velocity"]["quality"]["stacks"]
    assert Q.entry_freshness(legacy, now=date(2026, 12, 4))["last_acquisition"] == desc[-1]


def test_a_stack_record_that_is_not_an_object_fails_the_manifest_epoch_gate(tmp_path):
    """Regression: non-object items in `quality.stacks` were skipped, so a measured entry with
    `stacks: ["name"]` passed the manifest-level ≥ 24-epoch gate with no epoch count at all."""
    e = measured_entry("huruma", tmp_path / "m")
    assert Q.entry_temporal_errors("huruma", e) == []
    e["layers"]["velocity"]["quality"]["stacks"] = ["huruma_ASCENDING_57"]
    errs = Q.entry_temporal_errors("huruma", e)
    assert len(errs) == 1 and "records no epoch count for stack #1" in errs[0]
