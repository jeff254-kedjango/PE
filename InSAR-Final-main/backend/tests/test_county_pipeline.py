"""County orchestration (scripts/county_pipeline.py): the existing chain driven per stack and tile —
partitioning, dry run, resumability, multi-slice stacks, and one candidate generation per join.

External tools are a STUB runner (the locked test environment has no GDAL / MintPy / Earthdata login):
these tests establish the orchestration contract, not that county data was processed
(NOT RUN — DEFERRED BY OWNER).
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from scripts import county_pipeline as CP, counties as C, datasets, frame_plan as FP

from ._dataset_helpers import make_generation, template  # noqa: F401
from ._m7_helpers import JoinInputs, epoch_dates

FX = Path(__file__).parent / "fixtures" / "frame_plan"
ADM1, ADM3, SNAP = str(FX / "test-adm1.geojson"), str(FX / "test-adm3.geojson"), FX / "catalogue"


@pytest.fixture(scope="module")
def plan_dir(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("plan") / "p"
    FP.write_plan(FP.build_plan(SNAP, ADM1, ADM3, ["nairobi"]), out)
    return out


@pytest.fixture
def run_dir(tmp_path, plan_dir) -> Path:
    d = tmp_path / "run"
    CP.init_run(d, plan_dir, ADM1, ["nairobi"])
    return d


class Runner:
    """Stands in for `python -m scripts.<module>`: records every command; fails where told to."""

    def __init__(self, fail=None):
        self.calls, self.fail = [], fail or (lambda args: 0)

    def __call__(self, args, env):
        self.calls.append((" ".join(args), dict(env)))
        return self.fail(args)


def test_init_partitions_the_county_into_stacks_and_tiles_inside_the_outline(run_dir, plan_dir):
    doc = CP.load_run(run_dir)
    assert doc["frame_plan_id"] == FP.load_plan(plan_dir)["plan_id"] and doc["counties"] == ["nairobi"]
    assert set(doc["stacks"]) == {"nairobi_ASCENDING_57", "nairobi_ASCENDING_130"}      # the plan's required stacks
    assert all(s["orderable"] and s["epochs"] >= 24 for s in doc["stacks"].values())
    assert doc["stacks"]["nairobi_ASCENDING_130"]["gaps_over_36_days"] == [{"from": "2025-05-13", "to": "2025-07-12", "days": 60}]
    for tile, unit in doc["tiles"].items():
        county, row, col = C.parse_tile(tile)
        assert county.code == "nairobi" and unit["bbox"] == [round(v, 7) for v in C.tile_bbox(county, row, col)]
        assert unit["area_inside_county_fraction"] > 0 and unit["descending_stack"] is None
        steps = [s["step"] for s in unit["steps"]]
        sid = unit["ascending_stack"]
        assert steps == [f"acquire:{sid}", "clip", "reproject", f"mintpy:{sid}", f"verify:{sid}"]
        assert all(s["state"] == "pending" for s in unit["steps"])
    assert 0 < len(doc["tiles"]) < len(C.all_tiles(C.NAIROBI))            # grid cells outside the outline are skipped
    used = {u["ascending_stack"] for u in doc["tiles"].values()}
    assert used == {"nairobi_ASCENDING_57", "nairobi_ASCENDING_130"}       # west tiles on 130, east tiles on 57
    st = CP.status(run_dir)
    assert st["tiles"] == len(doc["tiles"]) and st["steps"]["done"] == 0 and st["tiles_without_descending_stack"] == st["tiles"]
    assert st["tiles_with_partial_stack_coverage"] == sum(1 for u in doc["tiles"].values() if u["partial_stack_coverage"])
    with pytest.raises(CP.Refused, match="never re-initialised"):
        CP.init_run(run_dir, plan_dir, ADM1, ["nairobi"])


def test_a_dry_run_prints_the_existing_entry_points_and_changes_nothing(run_dir):
    before = (run_dir / CP.RUN_FILE).read_bytes()
    runner, lines = Runner(), []
    tile = sorted(CP.load_run(run_dir)["tiles"])[0]
    s = CP.run_steps(run_dir, tiles=[tile], dry_run=True, runner=runner, log=lines.append)
    assert runner.calls == [] and s["steps_run"] == 0
    assert (run_dir / CP.RUN_FILE).read_bytes() == before
    sid = CP.load_run(run_dir)["tiles"][tile]["ascending_stack"]
    track = sid.split("_", 1)[1].replace("_", "/")
    w0, w1 = CP.load_run(run_dir)["window"]                              # the frame plan's catalogue window
    assert [w0, w1] == FP.build_plan(SNAP, ADM1, ADM3, ["nairobi"])["window"]
    assert [l.split("] ", 1)[1].replace("  (dry run: not executed)", "") for l in lines] == [
        f"python -m scripts.hyp3_pipeline submit --aoi {tile} --track {track} --start {w0} --end {w1} --watch -y",
        f"python -m scripts.clip_to_common_grid --aoi {tile}",
        f"python -m scripts.reproject_hyp3 --aoi {tile} --src data/hyp3_work_clipped",
        f"HYP3_WORK_DIR=data/hyp3_work_4326 python -m scripts.mintpy_run --aoi {tile} --track {track}",
        f"python -m scripts._verify_prejoin --aoi {tile} --track {track}"]


def test_a_failed_step_stops_its_tile_only_and_a_rerun_resumes_where_it_stopped(run_dir):
    tiles = sorted(CP.load_run(run_dir)["tiles"])[:2]
    bad = tiles[0]
    runner = Runner(lambda args: 3 if "scripts.mintpy_run" in args and bad in args else 0)
    s = CP.run_steps(run_dir, tiles=tiles, runner=runner, log=lambda *_: None)
    assert s["steps_failed"] == 1 and s["tiles_complete"] == 1 and bad in s["tiles_stopped"]
    doc = CP.load_run(run_dir)
    assert [x["state"] for x in doc["tiles"][bad]["steps"]] == ["done", "done", "done", "failed", "pending"]
    assert doc["tiles"][bad]["steps"][3]["reason"] == "exit 3"
    assert all(x["state"] == "done" for x in doc["tiles"][tiles[1]]["steps"])
    assert CP.tile_ready(doc["tiles"][tiles[1]]) and not CP.tile_ready(doc["tiles"][bad])
    n_before = len(runner.calls)
    # a second run: nothing that is done is run again; the failed step stays failed until reset
    runner2 = Runner()
    CP.run_steps(run_dir, tiles=tiles, runner=runner2, log=lambda *_: None)
    assert [c for c, _ in runner2.calls] == [f"-m scripts.mintpy_run --aoi {bad} --track "
                                             + doc["stacks"][doc["tiles"][bad]["ascending_stack"]]["track"],
                                             f"-m scripts._verify_prejoin --aoi {bad} --track "
                                             + doc["stacks"][doc["tiles"][bad]["ascending_stack"]]["track"]]
    assert all(x["state"] == "done" for x in CP.load_run(run_dir)["tiles"][bad]["steps"])
    assert n_before == 4 + 5
    assert runner.calls[3][1] == {"HYP3_WORK_DIR": "data/hyp3_work_4326"}


def test_retry_resets_failed_steps_only(run_dir):
    tile = sorted(CP.load_run(run_dir)["tiles"])[0]
    CP.run_steps(run_dir, tiles=[tile], runner=Runner(lambda a: 1 if "scripts.clip_to_common_grid" in a else 0),
                 log=lambda *_: None)
    assert [x["state"] for x in CP.load_run(run_dir)["tiles"][tile]["steps"]][:3] == ["done", "failed", "pending"]
    assert CP.retry_failed(run_dir, [tile]) == 1
    assert [x["state"] for x in CP.load_run(run_dir)["tiles"][tile]["steps"]][:3] == ["done", "pending", "pending"]
    assert CP.retry_failed(run_dir) == 0


def test_a_tool_that_cannot_be_started_is_a_failed_step_with_its_reason(run_dir):
    tile = sorted(CP.load_run(run_dir)["tiles"])[0]

    def missing(args, env):
        raise FileNotFoundError("gdalwarp")
    s = CP.run_steps(run_dir, tiles=[tile], runner=missing, log=lambda *_: None)
    assert s["steps_failed"] == 1
    st = CP.load_run(run_dir)["tiles"][tile]["steps"][0]
    assert st["state"] == "failed" and "could not be started: FileNotFoundError" in st["reason"]


def test_a_run_file_written_while_multi_slice_stacks_were_unsupported_still_orders_nothing_for_them(plan_dir, tmp_path):
    """Until 2026-12-05 a stack needing two scenes per epoch was `unsupported`. Such stacks are now
    ordered per slice (tests/test_multi_slice_acquisition.py); a run file from before keeps its
    `unsupported` steps, which are still reported and never executed — a run is never re-planned."""
    plan = copy.deepcopy(FP.load_plan(plan_dir))
    for t in plan["counties"][0]["tracks"]:
        if t["stack_id"] == "nairobi_ASCENDING_130":
            t["county_coverage"]["scenes_needed_per_regular_epoch"] = 2
    doc = CP.build_run(plan, ADM1, ["nairobi"])
    assert doc["stacks"]["nairobi_ASCENDING_130"]["orderable"] is True     # what a run planned today says
    assert "one HyP3 job per slice" in doc["stacks"]["nairobi_ASCENDING_130"]["ordering"]
    west = next(u for u in doc["tiles"].values() if u["ascending_stack"] == "nairobi_ASCENDING_130")
    # the run file as the earlier implementation wrote it
    doc["stacks"]["nairobi_ASCENDING_130"].update(orderable=False, not_orderable_reason="multi-slice ordering is not implemented")
    west["steps"] = [{"step": "acquire:nairobi_ASCENDING_130", "state": "unsupported",
                      "reason": "multi-slice ordering is not implemented"}]
    d = tmp_path / "run"
    d.mkdir()
    CP.save_run(d, doc)
    runner, lines = Runner(), []
    s = CP.run_steps(d, tiles=[west["tile"]], runner=runner, log=lines.append)
    assert runner.calls == [] and s["steps_run"] == 0                     # nothing was ordered, nothing downstream ran
    assert s["tiles_stopped"][west["tile"]].endswith("unsupported") and "UNSUPPORTED" in lines[0]
    assert not CP.tile_ready(CP.load_run(d)["tiles"][west["tile"]])
    assert CP.join_ready(d, joiner=lambda *a, **k: pytest.fail("nothing to join"))["state"] == "nothing_to_join"


def test_unknown_tiles_and_plans_are_refused(run_dir, tmp_path, plan_dir):
    with pytest.raises(CP.Refused, match="not tiles of this run"):
        CP.run_steps(run_dir, tiles=["mombasa_t00_00"], runner=Runner())
    with pytest.raises(CP.Refused, match="no readable county run"):
        CP.load_run(tmp_path / "none")
    with pytest.raises(CP.Refused, match="has no county 'mombasa'"):
        CP.build_run(FP.load_plan(plan_dir), ADM1, ["mombasa"])
    with pytest.raises(CP.Refused, match="frame plan invalid"):
        CP.init_run(tmp_path / "r2", tmp_path / "no-plan", ADM1, ["nairobi"])


def test_join_builds_one_validated_candidate_for_the_ready_tiles_and_activates_nothing(run_dir, tmp_path, monkeypatch, template):
    """The REAL join (scripts.join_insar.join_many) over SYNTHETIC rasters, through the orchestrator."""
    data = tmp_path / "data"
    data.mkdir()
    synth = make_generation(data, template, activate=True)
    doc = CP.load_run(run_dir)
    ready, failing, pending = sorted(doc["tiles"])[:3]
    CP.run_steps(run_dir, tiles=[ready, failing], runner=Runner(), log=lambda *_: None)
    inputs = JoinInputs()
    inputs.install(monkeypatch, tmp_path / "inputs")
    track = doc["stacks"][doc["tiles"][ready]["ascending_stack"]]["track"]
    inputs.add(tmp_path / "inputs", ready, track, epoch_dates(26))          # `failing` has no MintPy outputs
    res = CP.join_ready(run_dir, data_dir=data, log=lambda *_: None)
    assert res["state"] == "candidate" and res["joined"] == [ready] and set(res["failed"]) == {failing}
    after = CP.load_run(run_dir)
    assert after["tiles"][ready]["join"] == {"state": "joined", "generation_id": res["generation_id"], "status": "insar"}
    assert after["tiles"][failing]["join"]["state"] == "failed" and "missing MintPy run dir" in after["tiles"][failing]["join"]["reason"]
    assert after["tiles"][pending]["join"] is None
    g = after["generations"][-1]
    assert g["state"] == "candidate" and g["activated"] is False and g["tiles"] == [ready]
    assert g["activate_with"] == f"python -m scripts.datasets activate {res['generation_id']}"
    assert datasets.read_pointer(data)["generation_id"] == synth.name       # the served generation is unchanged
    m = datasets.load_manifest(data / "generations" / res["generation_id"])
    assert set(m["aois"]) == {"huruma", "mombasa", ready} and m["producer"]["county_run"] == doc["frame_plan_id"]
    assert (data / "generations" / res["generation_id"] / "parquet" / "subsidence" / f"aoi={ready}" / "data.parquet").exists()
    st = CP.status(run_dir)
    assert st["tiles_joined"] == 1 and st["tiles_ready_to_join"] == 1       # the failed tile is still ready to retry
    # joining again does not re-join the joined tile
    again = CP.join_ready(run_dir, data_dir=data, joiner=lambda units, **k: {
        "generation_id": "gen-x", "state": "failed", "joined": [], "failed": {u[0]: "still missing" for u in units}, "statuses": {}})
    assert set(again["failed"]) == {failing}


def test_cli_init_status_and_dry_run(tmp_path, plan_dir, capsys):
    d = tmp_path / "cli-run"
    assert CP.main(["init", "--frame-plan", str(plan_dir), "--county-boundaries", ADM1, "--county", "nairobi",
                    "--max-tiles", "2", "--run-dir", str(d)]) == 0
    st = json.loads(capsys.readouterr().out)
    assert st["tiles"] == 2 and st["steps"]["pending"] == 10
    assert CP.main(["run", "--run-dir", str(d), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert out.count("(dry run: not executed)") == 10 and '"dry_run": true' in out
    assert CP.main(["status", "--run-dir", str(d)]) == 0
    assert json.loads(capsys.readouterr().out)["steps"]["pending"] == 10
    assert CP.main(["status", "--run-dir", str(tmp_path / "none")]) == 1
