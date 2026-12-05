"""M7 §4.5 — building-level InSAR summaries keyed by the permanent identity `wsp_id`
(scripts/building_summaries.py; GET /buildings/summaries).

`wsp_id` reaches a summary ONLY through the identity map the twin's registry produced for the
generation (scripts/building_references.py, the existing M5.2 mechanism): it is never copied or
derived from the InSAR `building_id`. Unlinked buildings are reported `unresolved`; buildings without
a measured pixel are `unobserved` (ADR-0009 `unavailable`) — never stable. SYNTHETIC fixtures.
"""
from __future__ import annotations

import importlib
import json
import stat
from datetime import date
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from scripts import building_references as br, building_summaries as BS, datasets, join_insar

from ._dataset_helpers import make_generation, template  # noqa: F401
from ._m7_helpers import DEAD_COLS, GRID, JoinInputs, epoch_dates
from .test_building_references import result_doc

NOW = date(2026, 12, 4)
W1, W2 = "wsp:building:01M8HR6FWM27TH6T93MWHCHKDC", "wsp:building:01M8HR6FWM27TH6T93MWHCHKDD"


@pytest.fixture
def data(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("INSAR_DATA_DIR", str(d))
    for var in ("INSAR_ENV", "INSAR_JWT_PUBLIC_KEY", "INSAR_JWT_PUBLIC_KEY_PATH", "REDIS_URL"):
        monkeypatch.delenv(var, raising=False)
    return d


@pytest.fixture
def measured(data, tmp_path, monkeypatch):
    """An ACTIVE generation whose huruma AOI was joined by the real join from a synthetic stack that
    ends on 2026-11-20 (fresh on NOW)."""
    ji = JoinInputs()
    ji.install(monkeypatch, tmp_path / "inputs")
    ji.add(tmp_path / "inputs", "huruma", "ASCENDING/57", epoch_dates(26, first="2026-01-24"), closure=0.3)
    assert join_insar.main(["--aoi", "huruma", "--track", "ASCENDING/57", "--rebuild-db", "--publish"]) == 0
    return datasets.generation_dir(data, datasets.read_pointer(data)["generation_id"])


def _apply(data, gen, entries) -> None:
    br.apply_result(result_doc(entries, gen.name), data)


def _by_id(doc) -> dict:
    return {r["native"]["building_id"]: r for r in doc["summaries"]}


# ---- identity -------------------------------------------------------------------------------------------------

def test_without_an_identity_map_every_building_is_reported_unresolved_none_is_dropped(data, measured):
    doc = BS.export(data, now=NOW)
    assert doc["format"] == BS.FORMAT and doc["identity"]["map"] == "no identity map"
    assert doc["counts"]["buildings"] == GRID * GRID == len(doc["summaries"])
    assert doc["counts"]["identity_resolved"] == 0 and doc["counts"]["identity_unresolved"] == GRID * GRID
    assert all(r["wsp_id"] is None and r["identity"]["state"] == "unresolved" for r in doc["summaries"])


def test_wsp_id_comes_only_from_the_twin_registry_result_for_this_generation(data, measured):
    _apply(data, measured, [
        {"external_id": "insar:huruma:building:5", "status": "linked", "wsp_id": W1},
        {"external_id": "insar:huruma:building:6", "status": "already_linked", "wsp_id": W2},
        {"external_id": "insar:huruma:building:7", "status": "unresolved"},
        {"external_id": "insar:huruma:building:8", "status": "ambiguous"},
        {"external_id": "insar:huruma:building:9", "status": "conflict", "wsp_id": W1},     # not a link: no identity
        {"external_id": "insar:huruma:building:10", "status": "linked", "wsp_id": "wsp:building:not-canonical"},
        # a link to an identity the twin reports retired / withdrawn is not a current identity (2026-12-05)
        {"external_id": "insar:huruma:building:11", "status": "already_linked", "wsp_id": W2, "asset_status": "retired"}])
    rows = _by_id(BS.export(data, now=NOW))
    assert rows[5]["wsp_id"] == W1 and rows[6]["wsp_id"] == W2
    assert rows[5]["identity"] == {"state": "resolved", "source_id": "insar.building_id",
                                   "external_id": "insar:huruma:building:5", "lifecycle_checked": False,
                                   "records_for_wsp_id": 1}
    for bid in (7, 8, 9, 10, 11):
        assert rows[bid]["wsp_id"] is None and rows[bid]["identity"]["state"] == "unresolved"
    doc = BS.export(data, now=NOW)
    assert doc["counts"]["identity_resolved"] == 2 and doc["counts"]["identity_unresolved"] == GRID * GRID - 2
    assert doc["identity"]["map"] == "applied" and "asset_xref" in doc["identity"]["mechanism"]


def test_wsp_id_is_never_derived_from_the_building_number(data, measured):
    """No summary carries an identity made from its native id, with or without a map."""
    _apply(data, measured, [{"external_id": "insar:huruma:building:5", "status": "linked", "wsp_id": W1}])
    for r in BS.export(data, now=NOW)["summaries"]:
        bid = r["native"]["building_id"]
        if r["wsp_id"] is not None:
            assert br.is_canonical_wsp_id(r["wsp_id"]) and r["wsp_id"] == W1 and bid == 5
        assert str(bid) != str(r["wsp_id"]) and f":{bid}" not in str(r["wsp_id"] or "")


def test_a_map_of_another_generation_gives_no_identity(data, measured, template):
    _apply(data, measured, [{"external_id": "insar:huruma:building:5", "status": "linked", "wsp_id": W1}])
    assert _by_id(BS.export(data, now=NOW))[5]["wsp_id"] == W1
    make_generation(data, template, activate=True)                         # a new generation: new row indices
    doc = BS.export(data, now=NOW)
    assert doc["identity"]["map"] == "no identity map" and doc["counts"]["identity_resolved"] == 0


# ---- native ids, source ids, lineage -----------------------------------------------------------------------------

def test_native_ids_source_footprint_ids_geometry_and_lineage_are_preserved(data, measured, tmp_path):
    import hashlib
    _apply(data, measured, [{"external_id": "insar:huruma:building:5", "status": "linked", "wsp_id": W1}])
    doc = BS.export(data, now=NOW)
    b = pq.read_table(measured / "parquet" / "buildings" / "aoi=huruma" / "data.parquet",
                      columns=["building_id", "open_buildings_id", "osm_id", "footprint_source", "geom_wkb"]).to_pydict()
    rows = _by_id(doc)
    for bid, ob, osm, src, wkb in zip(*(b[k] for k in ("building_id", "open_buildings_id", "osm_id", "footprint_source", "geom_wkb"))):
        n = rows[bid]["native"]
        assert n == {"building_id": bid, "aoi_code": "huruma", "footprint_source": src,
                     "source_footprint_id": {"open_buildings_id": ob, "osm_id": osm},
                     "footprint_geometry_sha256": hashlib.sha256(wkb).hexdigest()}
    assert rows[5]["native"]["building_id"] == 5 and rows[5]["native"]["source_footprint_id"]["open_buildings_id"] == "ob-huruma-0005"
    manifest = datasets.load_manifest(measured)
    assert doc["generation"]["generation_id"] == measured.name
    assert doc["generation"]["manifest_sha256"] == datasets.sha256_file(measured / "manifest.json")
    ctx = doc["aois"]["huruma"]
    vel = manifest["aois"]["huruma"]["layers"]["velocity"]
    assert ctx["stacks"] == ["huruma_ASCENDING_57"] and ctx["flight_directions"] == ["ASCENDING"]
    assert ctx["acquisition_range"] == manifest["aois"]["huruma"]["acquisition_range"]
    assert ctx["processing_config_id"] == vel["config_id"] and ctx["processing_mode"]["processed"] == "single_look"
    assert [(i["path"], i["sha256"]) for i in ctx["raster_lineage"]] == [(i["path"], i["sha256"]) for i in vel["inputs"]]
    assert len(ctx["raster_lineage"]) == 4
    fp = manifest["aois"]["huruma"]["layers"]["footprints"]
    assert ctx["footprints"]["source_code"] == "open_buildings"
    assert ctx["footprints"]["version_inputs"] == [{"path": fp["inputs"][0]["path"], "sha256": fp["inputs"][0]["sha256"]}]
    # the generation itself was not touched by reading or by applying identities
    datasets.validate_generation(measured)


# ---- measurement state -----------------------------------------------------------------------------------------------

def test_a_building_without_a_measured_pixel_is_unobserved_never_stable(data, measured):
    doc = BS.export(data, now=NOW)
    unobserved = [r for r in doc["summaries"] if r["measurement"]["state"] == "unobserved"]
    assert len(unobserved) == GRID * len(DEAD_COLS) == doc["counts"]["unobserved"]
    for r in unobserved:
        m = r["measurement"]
        assert m["coverage_state"] == "unavailable" and m["deformation_origin"] == "unavailable"
        assert m["measured_pixels"] == 0 and m["defensible"] is None
        for k in ("velocity_mm_yr", "velocity_sigma_mm_yr", "coherence", "trend_r2", "closure_rms_rad", "observed_until"):
            assert m[k] is None
        assert m["danger_tier"] != "STABLE" and m["classification"] != "STABLE_ANCHOR"
        assert m["danger_tier"] == "NO_DATA"
        assert r["horizontal_drift"] == {"state": "unavailable", "velocity_ew_mm_yr": None,
                                         "velocity_ew_sigma_mm_yr": None, "reason": "no measured pixel"}
    json.dumps(doc, allow_nan=False)                                       # no NaN anywhere: missing is null


def test_a_measured_building_exposes_velocity_sigma_coherence_r2_and_closure(data, measured):
    doc = BS.export(data, now=NOW)
    got = [r for r in doc["summaries"] if r["measurement"]["state"] == "measured"]
    assert len(got) == GRID * (GRID - len(DEAD_COLS)) == doc["counts"]["measured"] and doc["counts"]["simulated"] == 0
    for r in got:
        m = r["measurement"]
        assert m["coverage_state"] == "processed_awaiting_qc" and m["deformation_origin"] == "satellite_derived"
        assert m["measured_pixels"] == 1 and m["buildings_sharing_pixel"] == 1
        assert isinstance(m["velocity_mm_yr"], float) and m["velocity_sigma_mm_yr"] > 0
        assert 0 <= m["coherence"] <= 1 and round(m["closure_rms_rad"], 3) == 0.3 and m["trend_r2"] is not None
        assert isinstance(m["defensible"], bool) and m["observed_until"] == "2026-11-20"
    assert doc["data_origin"] == "satellite_derived"
    assert "external validation: NOT VALIDATED" in doc["limitations"]


def test_a_stale_measured_stack_is_outdated_not_awaiting_qc(data, measured):
    doc = BS.export(data, now=date(2027, 6, 1))
    states = {r["measurement"]["coverage_state"] for r in doc["summaries"]}
    assert states == {"outdated", "unavailable"} and doc["aois"]["huruma"]["quality"]["freshness"]["state"] == "stale"


def test_simulated_data_is_never_labelled_measured(data, template):
    make_generation(data, template, activate=True)
    doc = BS.export(data, now=NOW)
    assert doc["data_origin"] == "simulated" and doc["counts"]["measured"] == 0
    assert doc["counts"]["simulated"] + doc["counts"]["unobserved"] == doc["counts"]["buildings"] > 0
    for r in doc["summaries"]:
        m = r["measurement"]
        assert m["state"] in ("simulated", "unobserved") and m["measured_pixels"] == 0
        assert m["coverage_state"] in ("not_acquired", "unavailable")
        assert r["horizontal_drift"]["state"] == "unavailable"             # simulated drift is not a validated drift
    assert doc["limitations"][0].startswith("SYNTHETIC generation")
    assert all(c["stacks"] == [] and c["raster_lineage"] == [] and c["processing_config_id"] is None for c in doc["aois"].values())


# ---- horizontal drift only with a validated decomposition ----------------------------------------------------------------

def test_single_look_never_reports_horizontal_drift(data, measured):
    for r in BS.export(data, now=NOW)["summaries"]:
        assert r["horizontal_drift"]["state"] == "unavailable" and r["horizontal_drift"]["velocity_ew_mm_yr"] is None
    assert BS.export(data, now=NOW)["counts"]["horizontal_drift_measured"] == 0


def test_decomposed_buildings_report_drift_only_when_both_stacks_passed(data, tmp_path, monkeypatch):
    ji = JoinInputs()
    ji.install(monkeypatch, tmp_path / "inputs")
    ji.add(tmp_path / "inputs", "kilimani", "ASCENDING/57", epoch_dates(26, first="2026-01-24"))
    ji.add(tmp_path / "inputs", "kilimani", "DESCENDING/79", epoch_dates(25, first="2026-02-01"))
    assert join_insar.main(["--aoi", "kilimani", "--track", "ASCENDING/57", "--rebuild-db", "--publish"]) == 0
    e = datasets.load_active_manifest(data)["aois"]["kilimani"]
    assert e["processing_mode"]["processed"] == "decomposition" and e["layers"]["horizontal_drift"]["classification"] == "measured"
    doc = BS.export(data, now=NOW)
    drift = [r for r in doc["summaries"] if r["horizontal_drift"]["state"] == "measured"]
    assert len(drift) == doc["counts"]["horizontal_drift_measured"] == GRID * (GRID - len(DEAD_COLS))
    for r in drift:
        assert r["measurement"]["state"] == "measured" and r["horizontal_drift"]["velocity_ew_mm_yr"] is not None
        assert r["horizontal_drift"]["velocity_ew_sigma_mm_yr"] is not None and r["horizontal_drift"]["reason"] is None
    for r in doc["summaries"]:
        if r["measurement"]["state"] == "unobserved":
            assert r["horizontal_drift"]["state"] == "unavailable"
    assert doc["aois"]["kilimani"]["stacks"] == ["kilimani_ASCENDING_57", "kilimani_DESCENDING_79"]


# ---- CLI and API ---------------------------------------------------------------------------------------------------------

def test_cli_export_writes_a_private_file_and_counts(data, measured, tmp_path, capsys):
    out = tmp_path / "s.json"
    assert BS.main(["--data-dir", str(data), "export", "--out", str(out)]) == 0
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    printed = json.loads(capsys.readouterr().out)
    assert printed["buildings"] == GRID * GRID and printed["identity_unresolved"] == GRID * GRID
    assert printed["unobserved"] == GRID * len(DEAD_COLS) and printed["identity_map"] == "no identity map"
    assert BS.main(["--data-dir", str(tmp_path / "empty"), "export", "--out", str(tmp_path / "x.json")]) == 1
    assert BS.main(["--data-dir", str(data), "export", "--aoi", "atlantis", "--out", str(tmp_path / "y.json")]) == 1
    assert not (tmp_path / "y.json").exists()


def _client():
    from fastapi.testclient import TestClient
    from app import config, main
    importlib.reload(config)
    importlib.reload(main)
    return TestClient(main.app)


def test_api_summaries_carry_wsp_id_unresolved_and_unobserved_states(data, measured):
    _apply(data, measured, [{"external_id": "insar:huruma:building:5", "status": "linked", "wsp_id": W1}])
    with _client() as client:
        r = client.get("/buildings/summaries", params={"aoi": "huruma", "limit": 5000})
        assert r.status_code == 200
        body = r.json()
        assert body["format"] == BS.FORMAT and body["generation_id"] == measured.name and body["count"] == GRID * GRID
        assert body["counts"]["identity_resolved"] == 1 and body["counts"]["unobserved"] == GRID * len(DEAD_COLS)
        rows = {s["native"]["building_id"]: s for s in body["summaries"]}
        assert rows[5]["wsp_id"] == W1 and rows[6]["wsp_id"] is None and rows[6]["identity"]["state"] == "unresolved"
        dead = next(s for s in body["summaries"] if s["measurement"]["state"] == "unobserved")
        assert dead["measurement"]["coverage_state"] == "unavailable" and dead["measurement"]["danger_tier"] == "NO_DATA"
        assert "NaN" not in r.text and body["aoi"]["quality"]["external_validation"] == "NOT VALIDATED"
        page = client.get("/buildings/summaries", params={"aoi": "huruma", "limit": 10, "offset": 140}).json()
        assert page["count"] == 4 and [s["native"]["building_id"] for s in page["summaries"]] == [140, 141, 142, 143]
        assert client.get("/buildings/summaries", params={"aoi": "atlantis"}).status_code == 404
        assert client.get("/buildings/summaries", params={"aoi": "huruma", "limit": 0}).status_code == 422
        # the wsp_id of the summary and of the existing building endpoints agree (one identity map)
        ts = client.get("/buildings/5/timeseries", params={"aoi": "huruma"}).json()
        assert ts["wsp_id"] == W1


def test_api_summaries_of_a_synthetic_generation_are_simulated(data, template):
    make_generation(data, template, activate=True)
    with _client() as client:
        body = client.get("/buildings/summaries", params={"aoi": "huruma", "limit": 50}).json()
        assert body["aoi"]["deformation_origin"] == "simulated" and body["counts"]["measured"] == 0
        assert {s["measurement"]["state"] for s in body["summaries"]} <= {"simulated", "unobserved"}
        h = client.get("/health/dataset").json()
        assert h["quality"]["huruma"]["deformation_origin"] == "simulated" and h["stale_aois"] == []


def test_several_records_linked_to_one_wsp_id_stay_distinct_and_are_counted(data, measured):
    """Two InSAR records of one generation linked to ONE identity: two summaries, each with its own measurement and
    lineage, both saying how many records carry the identity — never one merged or averaged record (the aggregation
    rule for one identity is an Owner decision that is not set)."""
    _apply(data, measured, [{"external_id": "insar:huruma:building:5", "status": "linked", "wsp_id": W1},
                            {"external_id": "insar:huruma:building:6", "status": "linked", "wsp_id": W1},
                            {"external_id": "insar:huruma:building:7", "status": "linked", "wsp_id": W2}])
    doc = BS.export(data, now=NOW)
    rows = _by_id(doc)
    assert len(doc["summaries"]) == GRID * GRID                              # nothing collapsed
    assert [rows[b]["wsp_id"] for b in (5, 6, 7)] == [W1, W1, W2]
    assert [rows[b]["identity"]["records_for_wsp_id"] for b in (5, 6, 7)] == [2, 2, 1]
    assert rows[5]["native"]["building_id"] != rows[6]["native"]["building_id"]
    assert rows[8]["identity"]["records_for_wsp_id"] is None
