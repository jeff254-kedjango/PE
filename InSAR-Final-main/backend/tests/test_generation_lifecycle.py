"""M7 §4.4 — the generation lifecycle, exercised END TO END through the real join.

The REAL `scripts.join_insar` (run_join → emit_parquet → measured_entry) joins a small SYNTHETIC
raster stack (tests/_m7_helpers.py: stubs stand in for h5py / pyproj / MintPy / network sources) to
synthetic footprints; the REAL `scripts.datasets` lifecycle finalizes, validates, activates and rolls
back. What these tests establish is the CONTRACT — every generation keeps its identity, sources,
configuration, hashed inputs, validation result, quality metadata, lineage, publication status and
history, and none becomes active merely because files exist. Their numbers are generated test
material: a pass here is not evidence about real stacks or real-world county-scale quality.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from scripts import datasets, join_insar, quality, seed_synthetic
from scripts import provenance as prov

from ._dataset_helpers import make_generation, template  # noqa: F401
from ._m7_helpers import DEAD_COLS, GRID, JoinInputs, epoch_dates

TRACK = "ASCENDING/57"


@pytest.fixture
def data(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("INSAR_DATA_DIR", str(d))
    monkeypatch.delenv(quality.CLOSURE_THRESHOLD_ENV, raising=False)
    return d


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    ji = JoinInputs()
    ji.root = tmp_path / "inputs"
    ji.install(monkeypatch, ji.root)
    return ji


def _join(inputs, *args) -> int:
    return join_insar.main(["--aoi", "huruma", "--track", TRACK, *args])


def _generations(data: Path) -> dict:
    return {g["generation_id"]: g for g in datasets.list_generations(data)}


# ---- a candidate is not a served generation ----------------------------------------------------------

def test_a_join_ends_in_a_validated_candidate_that_is_not_active(data, inputs, capsys):
    inputs.add(inputs.root, "huruma", TRACK, epoch_dates(26))
    assert _join(inputs, "--rebuild-db") == 0
    (gid, g), = _generations(data).items()
    assert g["state"] == "finalized" and g["active"] is False
    assert datasets.read_pointer(data) is None                    # files exist; nothing is active
    assert "NOT active" in capsys.readouterr().out
    st = datasets.status(data)
    assert st["active"] is None and st["valid"] is False


def test_partitions_without_finalize_can_never_be_activated(data, inputs):
    inputs.add(inputs.root, "huruma", TRACK, epoch_dates(26))
    assert _join(inputs) == 0                                      # no --rebuild-db: partitions only
    (gid, g), = _generations(data).items()
    assert g["state"] == "candidate"
    assert (data / "generations" / gid / "parquet" / "buildings" / "aoi=huruma" / "data.parquet").exists()
    with pytest.raises(datasets.DatasetError):
        datasets.activate(data, gid)
    assert datasets.read_pointer(data) is None
    rejected = [r for r in datasets.read_audit_log(data)[0] if r.get("event") == "rejected"]
    assert rejected and rejected[-1]["generation_id"] == gid


def test_publish_requires_finalize(data, inputs):
    inputs.add(inputs.root, "huruma", TRACK, epoch_dates(26))
    assert _join(inputs, "--publish") == 2                         # --publish without --rebuild-db
    assert _generations(data) == {}


# ---- what every generation preserves -------------------------------------------------------------------

def test_a_generation_preserves_identity_sources_configuration_inputs_and_quality(data, inputs):
    dates = epoch_dates(26)
    inputs.add(inputs.root, "huruma", TRACK, dates, closure=0.4)
    assert _join(inputs, "--rebuild-db", "--publish") == 0
    ptr = datasets.read_pointer(data)
    gen = datasets.generation_dir(data, ptr["generation_id"])
    raw = (gen / "manifest.json").read_bytes()
    m = json.loads(raw)
    # immutable identity: the id is the directory, the manifest names it, the pointer pins its bytes
    assert m["generation_id"] == gen.name == ptr["generation_id"]
    assert hashlib.sha256(raw).hexdigest() == ptr["manifest_sha256"]
    assert not os.access(gen / "manifest.json", os.W_OK) and not os.access(gen, os.W_OK)     # sealed
    assert m["producer"] == {"tool": "join_insar", "aoi": "huruma", "track": TRACK}
    e = m["aois"]["huruma"]
    assert e["status"] == "insar" and e["producer"] == "join_insar" and e["generation_id"] == gen.name
    vel = e["layers"]["velocity"]
    # source / acquisition identifiers, frame (stack) and temporal configuration
    assert vel["classification"] == "measured" and vel["source_id"] == "huruma_ASCENDING_57"
    assert e["flight_directions"] == ["ASCENDING"] and e["acquisition_range"] == [dates[0], dates[-1]]
    assert vel["date_range"] == [dates[0], dates[-1]]
    assert e["processing_mode"] == {"configured": "single_look", "processed": "single_look"}
    # processing configuration + version: the SHA-256 of the MintPy configuration of the run
    cfg = inputs.root / "mintpy" / "huruma_ASCENDING_57" / "huruma_ASCENDING_57.txt"
    assert vel["config_id"] == "sha256:" + datasets.sha256_file(cfg)
    # input manifests + checksums: raster lineage (the four MintPy products) and the footprint input
    assert len(vel["inputs"]) == 4
    for i in vel["inputs"]:
        assert datasets.sha256_file(Path(i["path"])) == i["sha256"] and Path(i["path"]).stat().st_size == i["bytes"]
    fp = e["layers"]["footprints"]
    assert fp["classification"] == "external" and fp["source_code"] == "open_buildings"
    assert fp["inputs"][0]["sha256"] == datasets.sha256_file(inputs.root / "footprints" / "huruma.parquet")
    # quality metadata: the epoch gate, the gap check, external validation
    q = vel["quality"]
    assert q["n_epochs"] == 26 and q["min_epochs"] == 24 and q["temporal_gap_check"] == "within_limit"
    assert q["external_validation"] == "NOT VALIDATED"
    assert [(s["stack"], s["n_epochs"], s["meets_min_epochs"], s["gaps_over_limit"]) for s in q["stacks"]] == [
        ("huruma_ASCENDING_57", 26, True, [])]
    # validation results and every artifact's checksum
    assert {k: m["validation"][k] for k in ("parquet", "database", "provenance", "evidence")} == dict.fromkeys(
        ("parquet", "database", "provenance", "evidence"), "passed")
    assert {a["path"] for a in m["artifacts"]} >= {"demo.duckdb", "parquet/buildings/aoi=huruma/data.parquet",
                                                    "parquet/subsidence/aoi=huruma/data.parquet",
                                                    "validation/receipts.json"}
    for a in m["artifacts"]:
        assert datasets.sha256_file(gen / a["path"]) == a["sha256"]
    # building-summary lineage: rows keep native ids, the source footprint ids and the closure residual
    b = pq.read_table(gen / "parquet" / "buildings" / "aoi=huruma" / "data.parquet").to_pydict()
    assert len(b["building_id"]) == GRID * GRID == e["counts"]["buildings"]
    assert set(b["footprint_source"]) == {"open_buildings"} and all(str(x).startswith("ob-huruma-") for x in b["open_buildings_id"])
    dead = [i for i, s in enumerate(b["velocity_sigma_mm_yr"]) if s is None]
    assert len(dead) == GRID * len(DEAD_COLS)                     # buildings on incoherent pixels: no σ, no value
    assert all(b["closure_rms_rad"][i] is None for i in dead)
    assert {round(v, 3) for i, v in enumerate(b["closure_rms_rad"]) if i not in dead} == {0.4}
    assert all(b["decomposition_mode"][i] == "los_1look" for i in range(len(b["building_id"])))
    # publication status and history
    log = [r for r in datasets.read_audit_log(data)[0] if r.get("event") == "commit"]
    assert [(r["generation_id"], r["action"]) for r in log] == [(gen.name, "join_insar")]
    assert prov.validate_aoi_entry("huruma", e) == []


def test_activation_history_rollback_and_previous_generations_stay_on_disk(data, inputs, template):
    synth = make_generation(data, template, activate=True)                 # generation 1: synthetic, active
    inputs.add(inputs.root, "huruma", TRACK, epoch_dates(26))
    assert _join(inputs, "--rebuild-db") == 0                              # generation 2: candidate
    cand = next(g for g in _generations(data) if g != synth.name)
    assert datasets.read_pointer(data)["generation_id"] == synth.name      # still the synthetic one
    assert prov.get_provenance("huruma") == "synthetic"
    ptr = datasets.activate(data, cand)
    assert ptr["generation_id"] == cand and ptr["previous_generation_id"] == synth.name
    assert prov.get_provenance("huruma") == "insar" and prov.get_provenance("mombasa") == "synthetic"
    m = datasets.load_active_manifest(data)
    assert m["aois"]["mombasa"]["carried_from"] == synth.name              # carried over, byte for byte
    assert datasets.sha256_file(synth / "parquet" / "buildings" / "aoi=mombasa" / "data.parquet") == \
        datasets.sha256_file(data / "generations" / cand / "parquet" / "buildings" / "aoi=mombasa" / "data.parquet")
    back = datasets.rollback(data)
    assert back["generation_id"] == synth.name and back["previous_generation_id"] == cand
    assert prov.get_provenance("huruma") == "synthetic"                    # rollback: the measured one is no longer served
    datasets.validate_generation(data / "generations" / cand)              # … and is still intact on disk
    commits = [(r["generation_id"], r["action"]) for r in datasets.read_audit_log(data)[0] if r.get("event") == "commit"]
    assert commits == [(synth.name, "activate"), (cand, "activate"), (synth.name, "rollback")]
    assert datasets.verify_audit(data)["consistent"]
    assert {g["generation_id"] for g in datasets.list_generations(data) if g["state"] == "finalized"} == {synth.name, cand}


def test_synthetic_seeding_never_replaces_a_measured_aoi(data, inputs, capsys):
    inputs.add(inputs.root, "huruma", TRACK, epoch_dates(26))
    assert _join(inputs, "--rebuild-db", "--publish") == 0
    measured = datasets.read_pointer(data)["generation_id"]
    seed_synthetic.seed(["huruma", "mombasa"], publish=True, data_dir=data)
    m = datasets.load_active_manifest(data)
    assert m["aois"]["huruma"]["status"] == "insar" and m["aois"]["huruma"]["carried_from"] == measured
    assert m["aois"]["mombasa"]["status"] == "synthetic"
    assert "MEASURED" in capsys.readouterr().out


# ---- invalid generations are refused ---------------------------------------------------------------------

def test_a_short_stack_is_refused_before_anything_is_written(data, inputs, capsys):
    inputs.add(inputs.root, "huruma", TRACK, epoch_dates(23))             # one epoch short of the gate
    assert _join(inputs, "--rebuild-db", "--publish") == 1
    (gid, g), = _generations(data).items()
    assert g["state"] == "failed" and datasets.read_pointer(data) is None
    assert "only 23 epochs (>= 24 required" in capsys.readouterr().err
    assert not (data / "generations" / gid / "parquet" / "buildings").exists()
    with pytest.raises(datasets.DatasetError):
        datasets.activate(data, gid)


def test_missing_inputs_fail_the_candidate_and_never_fall_back_to_synthetic(data, inputs, template):
    synth = make_generation(data, template, activate=True)
    assert _join(inputs, "--rebuild-db", "--publish") == 1               # no MintPy run directory at all
    assert datasets.read_pointer(data)["generation_id"] == synth.name
    failed = [g for g in datasets.list_generations(data) if g["state"] == "failed"]
    assert len(failed) == 1


def _edit_manifest(gen: Path, change) -> None:
    m = json.loads((gen / "manifest.json").read_text())
    change(m)
    (gen / "manifest.json").write_text(json.dumps(m))


@pytest.mark.parametrize("tamper,match", [
    (lambda gen: (gen / "parquet" / "buildings" / "aoi=huruma" / "data.parquet").write_bytes(b"PAR1"), "checksum|parquet"),
    (lambda gen: (gen / "extra.bin").write_bytes(b"x"), "not listed|unlisted|artifact"),
    (lambda gen: _edit_manifest(gen, lambda m: m["aois"]["huruma"].update(status="partial")), "contradicts its layers"),
    (lambda gen: _edit_manifest(gen, lambda m: m["aois"]["huruma"]["layers"]["velocity"]["quality"]["stacks"][0].update(n_epochs=5)),
     "5 epochs"),
])
def test_a_tampered_generation_is_refused_at_activation_and_the_active_one_stays(data, inputs, template, tamper, match):
    synth = make_generation(data, template, activate=True)
    inputs.add(inputs.root, "huruma", TRACK, epoch_dates(26))
    assert _join(inputs, "--rebuild-db") == 0
    cand = next(g for g in _generations(data) if g != synth.name)
    gen = data / "generations" / cand
    os.chmod(gen, 0o755)
    for p in gen.rglob("*"):
        os.chmod(p, 0o755 if p.is_dir() else 0o644)
    tamper(gen)
    with pytest.raises(datasets.DatasetError, match=match):
        datasets.activate(data, cand)
    assert datasets.read_pointer(data)["generation_id"] == synth.name
    assert datasets.status(data)["valid"] is True


def test_a_manifest_claiming_measured_velocity_below_the_epoch_floor_never_validates(data, inputs):
    """The gate is also in the manifest validator: forging the epoch count (or deleting it) of an
    otherwise intact measured entry is refused wherever a manifest is read."""
    inputs.add(inputs.root, "huruma", TRACK, epoch_dates(26))
    assert _join(inputs, "--rebuild-db", "--publish") == 0
    e = datasets.load_active_manifest(data)["aois"]["huruma"]
    assert prov.validate_aoi_entry("huruma", e) == []
    short = json.loads(json.dumps(e))
    for name in ("velocity", "displacement_time_series", "coherence"):
        short["layers"][name]["quality"]["stacks"][0]["n_epochs"] = 12
    assert any("12 epochs" in x and "24" in x for x in prov.validate_aoi_entry("huruma", short))
    unrecorded = json.loads(json.dumps(e))
    unrecorded["layers"]["velocity"]["quality"] = {}
    assert any("records no epoch count" in x for x in prov.validate_aoi_entry("huruma", unrecorded))


# ---- several AOIs in one candidate (county tiles) -----------------------------------------------------------

def test_join_many_builds_one_candidate_reports_failed_units_and_activates_nothing(data, inputs, template):
    synth = make_generation(data, template, activate=True)
    tiles = ["nairobi_t03_04", "nairobi_t03_05", "nairobi_t03_06"]
    inputs.add(inputs.root, tiles[0], "ASCENDING/130", epoch_dates(26))
    inputs.add(inputs.root, tiles[1], "ASCENDING/130", epoch_dates(20))      # fails the epoch gate
    res = join_insar.join_many([(t, "ASCENDING/130") for t in tiles], data_dir=data, log=lambda *_: None)
    assert res["state"] == "candidate" and res["joined"] == [tiles[0]]
    assert set(res["failed"]) == {tiles[1], tiles[2]}
    assert "only 20 epochs" in res["failed"][tiles[1]] and "missing MintPy run dir" in res["failed"][tiles[2]]
    assert datasets.read_pointer(data)["generation_id"] == synth.name       # nothing was activated
    gen = data / "generations" / res["generation_id"]
    m = datasets.load_manifest(gen)
    assert set(m["aois"]) == {"huruma", "mombasa", tiles[0]}                 # the active AOIs are carried over
    assert m["aois"][tiles[0]]["status"] == "insar"
    assert sorted(p.name for p in (gen / "parquet" / "buildings").iterdir()) == ["aoi=huruma", "aoi=mombasa", f"aoi={tiles[0]}"]
    reg = pq.read_table(gen / "parquet" / "aoi_registry.parquet").to_pydict()
    assert reg["aoi_code"] == ["huruma", "mombasa", tiles[0]]                # a tile is a partition like any AOI
    datasets.validate_generation(gen)


def test_join_many_with_no_joinable_unit_fails_the_candidate(data, inputs):
    res = join_insar.join_many([("nairobi_t03_04", "ASCENDING/130")], data_dir=data, log=lambda *_: None)
    assert res["state"] == "failed" and res["joined"] == []
    assert _generations(data)[res["generation_id"]]["state"] == "failed"


# ---- a failed or empty join never takes a served AOI out of service (M7 hardening, 2026-12-05) ------------

def _shift_footprints_off_the_grid(inputs, code: str) -> None:
    import pyarrow as pa
    fp = inputs.root / "footprints" / f"{code}.parquet"
    t = pq.read_table(fp)
    lon = pa.array([x + 1.0 for x in t.column("centroid_lon").to_pylist()], pa.float64())
    pq.write_table(t.set_column(t.schema.get_field_index("centroid_lon"), "centroid_lon", lon), fp)


def test_a_join_with_no_footprint_on_the_grid_fails_and_never_publishes_a_generation_without_the_aoi(
        data, inputs, template, capsys):
    """Regression: run_join returned without writing, the candidate was finalized from the carried
    AOIs alone, and --publish activated a generation WITHOUT the joined AOI, printing success."""
    synth = make_generation(data, template, activate=True)                 # serves huruma + mombasa
    inputs.add(inputs.root, "huruma", TRACK, epoch_dates(26))
    _shift_footprints_off_the_grid(inputs, "huruma")
    assert _join(inputs, "--rebuild-db", "--publish") == 1
    err = capsys.readouterr().err
    assert "no footprint inside the stack's grid" in err and "FAILED" in err
    assert datasets.read_pointer(data)["generation_id"] == synth.name      # still served, with huruma
    assert sorted(datasets.load_active_manifest(data)["aois"]) == ["huruma", "mombasa"]
    failed = [g for g in _generations(data).values() if g["generation_id"] != synth.name]
    assert [g["state"] for g in failed] == ["failed"]
    assert _join(inputs) == 1                                              # … and without --rebuild-db as well


def test_join_many_keeps_a_served_aoi_whose_rejoin_failed_and_records_every_failed_unit(data, inputs, template):
    """Regression: a unit that failed was dropped from the candidate even when the active generation
    served its AOI — activating the candidate took it out of service, and the manifest did not say so."""
    synth = make_generation(data, template, activate=True)                 # serves huruma + mombasa
    tile = "nairobi_t03_04"
    inputs.add(inputs.root, tile, "ASCENDING/130", epoch_dates(26))
    res = join_insar.join_many([("huruma", "ASCENDING/99"), (tile, "ASCENDING/130"), ("nairobi_t03_05", "ASCENDING/130")],
                               data_dir=data, log=lambda *_: None)
    assert res["state"] == "candidate" and res["joined"] == [tile]
    assert set(res["failed"]) == {"huruma", "nairobi_t03_05"} and res["kept_from_active"] == ["huruma"]
    gen = data / "generations" / res["generation_id"]
    m = datasets.load_manifest(gen)
    assert set(m["aois"]) == {"huruma", "mombasa", tile}
    assert m["aois"]["huruma"]["carried_from"] == synth.name               # the ACTIVE huruma, byte for byte
    active_part = synth / "parquet" / "buildings" / "aoi=huruma" / "data.parquet"
    assert (gen / "parquet" / "buildings" / "aoi=huruma" / "data.parquet").read_bytes() == active_part.read_bytes()
    assert [(u["aoi"], u["kept_from_active"]) for u in m["producer"]["failed_units"]] == [
        ("huruma", True), ("nairobi_t03_05", False)]
    assert all(u["reason"] for u in m["producer"]["failed_units"])
    assert m["producer"]["units"] == [{"aoi": tile, "track": "ASCENDING/130"}]
    datasets.validate_generation(gen)
    assert datasets.read_pointer(data)["generation_id"] == synth.name      # nothing was activated
    # a unit whose footprints are all off the grid is a failed unit like any other
    inputs.add(inputs.root, "nairobi_t03_06", "ASCENDING/130", epoch_dates(26))
    _shift_footprints_off_the_grid(inputs, "nairobi_t03_06")
    res = join_insar.join_many([(tile, "ASCENDING/130"), ("nairobi_t03_06", "ASCENDING/130")], data_dir=data,
                               log=lambda *_: None)
    assert res["joined"] == [tile] and res["failed"] == {"nairobi_t03_06": join_insar.NO_FOOTPRINT_ON_GRID}
    assert res["kept_from_active"] == []
