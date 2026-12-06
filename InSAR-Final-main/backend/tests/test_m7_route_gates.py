"""M7 hardening (2026-12-05): the pre-join quality gates hold on EVERY route into a dataset generation, no default
track silently picks a stack, a pipeline task never activates a generation, the flag reconciliation reads what is
served, and a building without a measured pixel never gets a tier.

The gates (scripts/_verify_prejoin.py): GACOS troposphere, EPSG:4326, velocity neither no-data (all NaN) nor
degenerate (all zero) nor implausible, ≥ 24 epochs, the MintPy products complete. Until this date they ran only
as the `verify` stage of `hyp3_pipeline process`: a manual or resumed `join_insar`, the Celery join and its
flag-triggered re-join (which also published), and `county_pipeline`'s `join_many` joined whatever the MintPy
directory held, and nothing in the manifest showed whether the gates had passed.

SYNTHETIC rasters and contract fixtures only (tests/_m7_helpers.py); no MintPy, HyP3 or network.
"""
from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
import pytest

from scripts import aois, datasets, join_insar, provenance as prov, quality as Q

from ._dataset_helpers import measured_entry, monthly_dates  # noqa: F401
from ._m7_helpers import DEAD_COLS, GRID, JoinInputs, epoch_dates

TRACK = "ASCENDING/57"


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


def _break(ji: JoinInputs, name: str, how: str) -> None:
    st = ji.stacks[name]
    if how == "no_gacos":
        ji.stacks[name] = dataclasses.replace(st, tropo_method="height_correlation")
    elif how == "tropo_unrecorded":
        ji.stacks[name] = dataclasses.replace(st, tropo_method=None)
    elif how == "utm_not_4326":
        ji.stacks[name] = dataclasses.replace(st, epsg=32737)
    elif how == "all_nodata":
        ji.stacks[name] = dataclasses.replace(st, velocity_los_mm_yr=np.full_like(st.velocity_los_mm_yr, np.nan))
    elif how == "degenerate_zero":
        ji.stacks[name] = dataclasses.replace(st, velocity_los_mm_yr=np.zeros_like(st.velocity_los_mm_yr))
    elif how == "implausible":
        ji.stacks[name] = dataclasses.replace(st, velocity_los_mm_yr=np.full_like(st.velocity_los_mm_yr, 900.0))
    elif how == "product_missing":
        (ji.root / "mintpy" / name / "avgSpatialCoh.h5").unlink()
    else:
        raise AssertionError(how)


BREAKS = {"no_gacos": "tropo method = 'height_correlation'", "tropo_unrecorded": "tropo method = 'unset'",
          "utm_not_4326": "EPSG = 32737", "all_nodata": "velocity is entirely NaN",
          "degenerate_zero": "entirely zero", "implausible": "implausible",
          "product_missing": "MintPy products missing: avgSpatialCoh.h5"}


# ---- E: the gates inside the join, on every route ------------------------------------------------------------

@pytest.mark.parametrize("how", sorted(BREAKS))
def test_a_manual_join_applies_every_prejoin_gate_and_nothing_becomes_active(data, inputs, capsys, how):
    inputs.add(inputs.root, "huruma", TRACK, epoch_dates(26))
    _break(inputs, "huruma_ASCENDING_57", how)
    assert join_insar.main(["--aoi", "huruma", "--track", TRACK, "--rebuild-db", "--publish"]) == 1
    err = capsys.readouterr().err
    assert "pre-join gate failed" in err and BREAKS[how] in err
    assert datasets.read_pointer(data) is None                               # nothing was activated
    gens = [g for g in (data / "generations").iterdir()]
    assert len(gens) == 1 and (gens[0] / datasets.MARK_FAILED).exists()       # the candidate is marked failed


def test_a_passing_join_records_the_gates_and_the_validator_requires_them(data, inputs):
    inputs.add(inputs.root, "huruma", TRACK, epoch_dates(26))
    assert join_insar.main(["--aoi", "huruma", "--track", TRACK, "--rebuild-db"]) == 0
    gen = [g for g in (data / "generations").iterdir()][0]
    entry = datasets.load_manifest(gen)["aois"]["huruma"]
    gates = entry["layers"]["velocity"]["quality"]["prejoin_gates"]
    assert [(g["stack"], g["passed"], g["failures"], g["tropo_method"], g["epsg"]) for g in gates] == [
        ("huruma_ASCENDING_57", True, [], "gacos", 4326)]
    assert prov.validate_aoi_entry("huruma", entry) == []
    # the manifest-level gate: no record, a failed record, a stack without a record → the entry is invalid
    for forge, msg in ((lambda q: q.pop("prejoin_gates"), "records no pre-join gate result"),
                       (lambda q: q["prejoin_gates"][0].update(passed=False, failures=["tropo method = 'unset'"]),
                        "did not pass the pre-join gates: tropo method"),
                       (lambda q: q["prejoin_gates"][0].update(stack="other"), "stack huruma_ASCENDING_57 has no pre-join")):
        e = json.loads(json.dumps(entry))
        for layer in ("velocity", "displacement_time_series", "coherence"):
            forge(e["layers"][layer]["quality"])
        assert any(msg in x for x in prov.validate_aoi_entry("huruma", e)), msg


def test_activation_and_rollback_refuse_a_generation_whose_gates_are_not_recorded(data, inputs):
    """A generation joined before the gates were recorded (or forged without them) is not activatable — by
    `datasets activate`, by a rollback to it, or by the twin publication (the same validator)."""
    inputs.add(inputs.root, "huruma", TRACK, epoch_dates(26))
    assert join_insar.main(["--aoi", "huruma", "--track", TRACK, "--rebuild-db"]) == 0
    gen = [g for g in (data / "generations").iterdir()][0]
    datasets.validate_generation(gen)                                        # as written: valid
    import os
    os.chmod(gen, 0o755)
    m = json.loads((gen / "manifest.json").read_text())
    for layer in ("velocity", "displacement_time_series", "coherence"):
        m["aois"]["huruma"]["layers"][layer]["quality"].pop("prejoin_gates")
    mf = gen / "manifest.json"
    os.chmod(mf, 0o644)
    mf.write_text(json.dumps(m))
    with pytest.raises(datasets.DatasetError, match="records no pre-join gate result"):
        datasets.activate(data, gen.name)
    assert datasets.read_pointer(data) is None


def test_a_failing_descending_stack_is_not_used_by_the_join(data, inputs, capsys):
    inputs.add(inputs.root, "kilimani", "ASCENDING/57", epoch_dates(26))
    inputs.add(inputs.root, "kilimani", "DESCENDING/79", epoch_dates(26))
    _break(inputs, "kilimani_DESCENDING_79", "no_gacos")
    assert join_insar.main(["--aoi", "kilimani", "--track", "ASCENDING/57", "--rebuild-db", "--publish"]) == 0
    assert "the descending stack is NOT used" in capsys.readouterr().err
    e = datasets.load_active_manifest(data)["aois"]["kilimani"]
    assert e["processing_mode"]["processed"] == "single_look" and e["flight_directions"] == ["ASCENDING"]
    assert [g["stack"] for g in e["layers"]["velocity"]["quality"]["prejoin_gates"]] == ["kilimani_ASCENDING_57"]


def test_the_county_join_route_applies_the_gates(data, inputs):
    from scripts import counties
    county = counties.by_code("nairobi")
    tiles = counties.all_tiles(county)[:2]
    inputs.add(inputs.root, "huruma", TRACK, epoch_dates(26))
    inputs.add(inputs.root, "kilimani", TRACK, epoch_dates(26))
    _break(inputs, "kilimani_ASCENDING_57", "degenerate_zero")
    res = join_insar.join_many([("huruma", TRACK), ("kilimani", TRACK)], data_dir=data, log=lambda *_: None)
    assert res["state"] == "candidate" and res["joined"] == ["huruma"]
    assert "pre-join gate failed" in res["failed"]["kilimani"] and "entirely zero" in res["failed"]["kilimani"]
    assert datasets.read_pointer(data) is None                               # join_many never activates
    assert tiles                                                             # (county tiles exist; joined the same way)


# ---- E: tracks --------------------------------------------------------------------------------------------------

def test_no_entry_point_defaults_a_track_it_cannot_determine(data, capsys):
    from scripts import counties
    assert aois.resolve_track("mombasa") == "ASCENDING/159"                  # was ASCENDING/57 everywhere
    assert aois.resolve_track("huruma") == "ASCENDING/57" and aois.resolve_track("kileleshwa") == "ASCENDING/57"
    assert aois.resolve_track("mombasa", "DESCENDING/6") == "DESCENDING/6"
    with pytest.raises(ValueError):
        aois.resolve_track("huruma", "ASCENDING57")
    tile = counties.all_tiles(counties.by_code("nakuru"))[0]
    with pytest.raises(aois.TrackRequired, match="county processing tile"):
        aois.resolve_track(tile)
    assert join_insar.main(["--aoi", tile, "--rebuild-db"]) == 2
    assert "county processing tile" in capsys.readouterr().err
    assert datasets.read_pointer(data) is None and not (data / "generations").exists()


def test_the_join_without_a_track_uses_mombasa_s_own_track(data, inputs):
    inputs.add(inputs.root, "mombasa", "ASCENDING/159", epoch_dates(26))
    assert join_insar.main(["--aoi", "mombasa", "--rebuild-db", "--publish"]) == 0
    e = datasets.load_active_manifest(data)["aois"]["mombasa"]
    assert e["layers"]["velocity"]["source_id"] == "mombasa_ASCENDING_159"


# ---- E/H: the Celery routes -------------------------------------------------------------------------------------

@pytest.fixture
def eager():
    from scripts.pipeline.celery_app import app
    app.conf.task_always_eager = True
    app.conf.task_eager_propagates = True
    yield
    app.conf.task_always_eager = False
    app.conf.task_eager_propagates = False


def test_the_flag_rebuild_of_a_measured_aoi_rejoins_its_recorded_track_into_a_candidate_never_published(
        data, inputs, eager, monkeypatch):
    from scripts.pipeline import tasks
    inputs.add(inputs.root, "mombasa", "ASCENDING/159", epoch_dates(26))
    assert join_insar.main(["--aoi", "mombasa", "--track", "ASCENDING/159", "--rebuild-db", "--publish"]) == 0
    active = datasets.read_pointer(data)["generation_id"]
    calls = []
    monkeypatch.setattr(tasks.mintpy_gate, "run", lambda aoi, track=None: calls.append(("gate", aoi, track)) or "ok")
    monkeypatch.setattr(tasks, "_run_module", lambda module, args, **k: calls.append((module, args)) or "joined")
    msg = tasks.rebuild_aoi.run("mombasa")
    assert "candidate, NOT activated" in msg and "[ASCENDING/159]" in msg
    assert calls == [("gate", "mombasa", "ASCENDING/159"),
                     ("scripts.join_insar", ["--aoi", "mombasa", "--track", "ASCENDING/159", "--rebuild-db"])]
    assert datasets.read_pointer(data)["generation_id"] == active             # nothing was activated
    with pytest.raises(tasks.StageError, match="was joined from ASCENDING/159"):
        tasks.rebuild_aoi.run("mombasa", "ASCENDING/57")
    with pytest.raises(tasks.StageError, match="never activates"):
        tasks.join.run("mombasa", "ASCENDING/159", True, True)


def test_celery_entry_points_refuse_a_county_tile_without_a_track(eager, monkeypatch):
    from scripts import counties
    from scripts.pipeline import tasks
    tile = counties.all_tiles(counties.by_code("nakuru"))[0]
    monkeypatch.setattr(tasks, "_run_module", lambda *a, **k: pytest.fail("nothing may run without a track"))
    for call in (lambda: tasks.refresh_aoi.run(tile), lambda: tasks.rebuild_from_sbas.run(tile),
                 lambda: tasks.join.run(tile)):
        with pytest.raises(tasks.StageError, match="county processing tile"):
            call()


def test_the_flag_reconciliation_reads_the_served_generation_not_the_legacy_database(data, inputs, monkeypatch,
                                                                                    tmp_path):
    import duckdb
    from scripts.pipeline import reconcile_flags as rf
    import scripts.structural_flags as sf
    inputs.add(inputs.root, "huruma", TRACK, epoch_dates(26))
    assert join_insar.main(["--aoi", "huruma", "--track", TRACK, "--rebuild-db", "--publish"]) == 0
    monkeypatch.setattr(rf, "DB_PATH", None)
    flags = tmp_path / "flags"
    flags.mkdir()
    monkeypatch.setattr(sf, "FLAGS_DIR", flags)
    # a stale legacy demo.duckdb next to the generations must not be what is compared
    legacy = data / "demo.duckdb"
    c = duckdb.connect(str(legacy))
    c.execute("CREATE TABLE buildings (aoi_code VARCHAR, building_id BIGINT, structural_flag_state UTINYINT)")
    c.execute("INSERT INTO buildings VALUES ('huruma', 1, 2)")
    c.close()
    assert rf._served_db() == datasets.active_db_path(data)
    assert rf.find_drifted_aois() == []                                     # the served generation: in sync
    bid = pq.read_table(datasets.active_parquet_dir(data) / "buildings" / "aoi=huruma",
                        columns=["building_id"]).column("building_id").to_pylist()[0]
    (flags / "huruma.json").write_text(json.dumps({"as_of": "2026-12-01", "flags": {
        str(bid): {"state": 2, "observed_at": "2026-12-01", "source": "authority"}}}))
    assert rf.find_drifted_aois() == ["huruma"]


# ---- F: no tier without a measurement -----------------------------------------------------------------------

def test_the_join_stores_no_tier_for_an_unmeasured_building(data, inputs):
    inputs.add(inputs.root, "huruma", TRACK, epoch_dates(26))
    assert join_insar.main(["--aoi", "huruma", "--track", TRACK, "--rebuild-db", "--publish"]) == 0
    t = pq.read_table(datasets.active_parquet_dir(data) / "buildings" / "aoi=huruma",
                      columns=["velocity_sigma_mm_yr", "danger_level", "structural_flag_state"]).to_pydict()
    unmeasured = [i for i, s in enumerate(t["velocity_sigma_mm_yr"]) if s is None]
    measured = [i for i, s in enumerate(t["velocity_sigma_mm_yr"]) if s is not None]
    assert len(unmeasured) == GRID * len(DEAD_COLS) and measured
    assert all(t["danger_level"][i] is None for i in unmeasured)             # was 0 = STABLE
    assert all(t["danger_level"][i] is not None for i in measured)
    # the served database reads the same (the Weespas resolver's _TIER_SQL maps NULL to "no tier")
    import duckdb
    con = duckdb.connect(str(datasets.active_db_path(data)), read_only=True)
    try:
        n = con.execute("SELECT count(*) FROM buildings WHERE velocity_sigma_mm_yr IS NULL AND danger_level IS NULL"
                        ).fetchone()[0]
        tier = con.execute("SELECT count(*) FROM buildings WHERE (CASE WHEN velocity_sigma_mm_yr IS NULL AND "
                           "danger_level = 0 THEN NULL ELSE danger_level END) IS NULL").fetchone()[0]
    finally:
        con.close()
    assert n == len(unmeasured) == tier


def test_the_processing_chain_resolves_the_track_before_any_stage_runs():
    from scripts import counties, hyp3_pipeline as HP
    recs = HP.process("mombasa", dry_run=True, log=lambda *_: None)
    assert [r["command"].split("--track ")[-1] for r in recs if r["stage"] in ("mintpy", "verify", "join")] == [
        "ASCENDING/159", "ASCENDING/159", "ASCENDING/159 --rebuild-db"]
    tile = counties.all_tiles(counties.by_code("nakuru"))[0]
    with pytest.raises(aois.TrackRequired):
        HP.process(tile, runner=lambda *a: pytest.fail("no stage may run without a track"), log=lambda *_: None)
    assert HP.stage_command("clip", tile)[0][-1] == tile                     # orbit-agnostic stages need none


@pytest.mark.parametrize("bad", ["velocity_nan", "velocity_pos_inf", "velocity_neg_inf", "coherence_nan",
                                 "coherence_inf"])
def test_a_non_finite_measurement_never_becomes_a_tier_or_stable(data, inputs, bad):
    """Pixels inside the coherent area whose velocity or coherence is NaN / ±inf (a damaged or partly masked MintPy
    product) are not measurements: their buildings are stored unmeasured (σ NULL) with no tier — never STABLE (0),
    never a tier computed from an infinite rate. The rest of the stack is joined and validated as usual."""
    inputs.add(inputs.root, "huruma", TRACK, epoch_dates(26))
    name = f"huruma_{TRACK.replace('/', '_')}"
    st = inputs.stacks[name]
    bad_px = [(r, 6) for r in range(0, GRID, 3)]                          # column 6: coherent (DEAD_COLS are 0, 1)
    v, vl, coh = st.velocity_mm_yr.copy(), st.velocity_los_mm_yr.copy(), st.coherence.copy()
    val = {"velocity_nan": np.nan, "velocity_pos_inf": np.inf, "velocity_neg_inf": -np.inf,
           "coherence_nan": np.nan, "coherence_inf": np.inf}[bad]
    for r, c in bad_px:
        if bad.startswith("velocity"):
            v[r, c], vl[r, c] = val, val
        else:
            coh[r, c] = val
    inputs.stacks[name] = dataclasses.replace(st, velocity_mm_yr=v, velocity_los_mm_yr=vl, coherence=coh)
    # a few bad pixels are not a no-data / degenerate stack: the gates pass and the stack is joined
    assert join_insar.main(["--aoi", "huruma", "--track", TRACK, "--rebuild-db", "--publish"]) == 0
    t = pq.read_table(datasets.active_parquet_dir(data) / "buildings" / "aoi=huruma",
                      columns=["velocity_sigma_mm_yr", "velocity_accel_mm_yr2", "danger_level"]).to_pydict()
    unmeasured = [i for i, s in enumerate(t["velocity_sigma_mm_yr"]) if s is None]
    assert len(unmeasured) == GRID * len(DEAD_COLS) + len(bad_px)
    assert all(t["danger_level"][i] is None for i in unmeasured)
    assert all(v is None or np.isfinite(v) for v in t["velocity_accel_mm_yr2"])
    assert all(t["velocity_accel_mm_yr2"][i] is None for i in unmeasured)
    assert not any(t["danger_level"][i] == 0 for i in unmeasured)
