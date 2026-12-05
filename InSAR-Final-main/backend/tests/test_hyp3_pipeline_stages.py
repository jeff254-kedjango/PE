"""D4 (01-current-state-audit §6): scripts/hyp3_pipeline.py claimed MintPy execution, joining and seed
commitment while `run_mintpy` / `join_to_footprints` raised NotImplementedError. The stages now run the
existing entry points; what cannot run in an environment says so.

External tools are a STUB runner here (no GDAL, MintPy, h5py or Earthdata login in the locked test
environment). The join itself is executed for real on synthetic rasters in
tests/test_generation_lifecycle.py. A real run of the chain on county data: NOT RUN — DEFERRED BY OWNER.
"""
from __future__ import annotations

import ast
import inspect
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scripts import hyp3_pipeline as HP


class Runner:
    def __init__(self, exit_codes=None, on_call=None):
        self.calls, self.exit_codes, self.on_call = [], exit_codes or {}, on_call

    def __call__(self, args, env):
        self.calls.append((list(args), dict(env)))
        if self.on_call:
            self.on_call(args)
        return self.exit_codes.get(args[1], 0)


def _mintpy_outputs(root: Path, name: str = "huruma_ASCENDING_57") -> None:
    (root / name).mkdir(parents=True, exist_ok=True)
    for f in ("velocity.h5", "timeseries.h5"):
        (root / name / f).write_bytes(b"\x89HDF\r\n\x1a\n")


def test_no_stage_is_a_not_implemented_stub_any_more():
    tree = ast.parse(inspect.getsource(HP))
    raises = [n for n in ast.walk(tree) if isinstance(n, ast.Raise) and n.exc is not None
              and "NotImplementedError" in ast.dump(n.exc)]
    assert raises == []
    assert not hasattr(HP, "load_into_duckdb")          # the unvalidated direct-to-DuckDB loader is gone
    for fn in (HP.run_mintpy, HP.join_to_footprints, HP.process, HP.run_stage):
        assert callable(fn) and fn.__doc__


def test_the_chain_runs_the_documented_entry_points_in_order(tmp_path, monkeypatch):
    monkeypatch.setattr(HP, "MINTPY_DIR", tmp_path)
    runner = Runner(on_call=lambda a: _mintpy_outputs(tmp_path) if a[1] == "scripts.mintpy_run" else None)
    recs = HP.process("huruma", "ASCENDING/57", runner=runner, log=lambda *_: None)
    assert [r["stage"] for r in recs] == list(HP.STAGES) == ["clip", "reproject", "mintpy", "verify", "join"]
    assert all(r["status"] == "done" for r in recs)
    assert [" ".join(a) for a, _ in runner.calls] == [
        "-m scripts.clip_to_common_grid --aoi huruma",
        "-m scripts.reproject_hyp3 --aoi huruma --src data/hyp3_work_clipped",
        "-m scripts.mintpy_run --aoi huruma --track ASCENDING/57",
        "-m scripts._verify_prejoin --aoi huruma --track ASCENDING/57",
        "-m scripts.join_insar --aoi huruma --track ASCENDING/57 --rebuild-db"]       # a candidate: no --publish
    assert runner.calls[2][1] == {"HYP3_WORK_DIR": "data/hyp3_work_4326"}             # MintPy loads the 4326 mirror
    assert all(env == {} for (_, env) in runner.calls[:2] + runner.calls[3:])


def test_publish_is_explicit_and_only_reaches_the_join(tmp_path, monkeypatch):
    monkeypatch.setattr(HP, "MINTPY_DIR", tmp_path)
    _mintpy_outputs(tmp_path)
    runner = Runner()
    HP.process("huruma", publish=True, runner=runner, log=lambda *_: None)
    assert [a[-1] for a, _ in runner.calls] == ["huruma", "data/hyp3_work_clipped", "ASCENDING/57", "ASCENDING/57", "--publish"]
    assert sum("--publish" in a for a, _ in runner.calls) == 1


def test_a_failing_stage_stops_the_chain_and_says_what_it_needs(tmp_path, monkeypatch):
    monkeypatch.setattr(HP, "MINTPY_DIR", tmp_path)
    runner = Runner(exit_codes={"scripts.mintpy_run": 1})
    with pytest.raises(HP.StageFailed) as e:
        HP.process("huruma", runner=runner, log=lambda *_: None)
    assert e.value.stage == "mintpy" and "exited 1" in str(e.value)
    assert "MintPy conda env" in str(e.value) and "OpenSARLab" in str(e.value) and "--from-stage verify" in str(e.value)
    assert [a[1] for a, _ in runner.calls] == ["scripts.clip_to_common_grid", "scripts.reproject_hyp3", "scripts.mintpy_run"]


def test_a_failed_gate_never_reaches_the_join(tmp_path, monkeypatch):
    monkeypatch.setattr(HP, "MINTPY_DIR", tmp_path)
    runner = Runner(exit_codes={"scripts._verify_prejoin": 1})
    with pytest.raises(HP.StageFailed, match=r"\[verify\]"):
        HP.join_to_footprints("huruma", "ASCENDING/57", runner=runner)
    assert [a[1] for a, _ in runner.calls] == ["scripts._verify_prejoin"]             # the join was never started


def test_mintpy_that_exits_zero_without_outputs_is_a_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(HP, "MINTPY_DIR", tmp_path)
    with pytest.raises(HP.StageFailed, match="finished without"):
        HP.run_mintpy("huruma", "ASCENDING/57", runner=Runner())
    _mintpy_outputs(tmp_path)
    assert HP.run_mintpy("huruma", "ASCENDING/57", runner=Runner()) == tmp_path / "huruma_ASCENDING_57"


def test_a_tool_that_cannot_be_started_is_reported_not_swallowed():
    def missing(args, env):
        raise FileNotFoundError("conda")
    with pytest.raises(HP.StageFailed, match="could not be started .*FileNotFoundError.*gdalwarp"):
        HP.run_stage("clip", "huruma", runner=missing)


def test_resume_from_a_stage_and_dry_run(tmp_path, monkeypatch):
    monkeypatch.setattr(HP, "MINTPY_DIR", tmp_path)
    runner = Runner()
    recs = HP.process("huruma", from_stage="verify", runner=runner, log=lambda *_: None)   # SBAS ran elsewhere
    assert [r["stage"] for r in recs] == ["verify", "join"]
    assert [a[1] for a, _ in runner.calls] == ["scripts._verify_prejoin", "scripts.join_insar"]
    dry, lines = Runner(), []
    recs = HP.process("huruma", dry_run=True, runner=dry, log=lines.append)
    assert dry.calls == [] and [r["status"] for r in recs] == ["planned"] * 5
    assert all("(dry run: not executed)" in l for l in lines)
    with pytest.raises(ValueError, match="unknown stage"):
        HP.process("huruma", from_stage="download", runner=dry)
    with pytest.raises(KeyError):
        HP.process("atlantis", runner=dry)
    assert dry.calls == []


def test_the_cli_exits_nonzero_naming_the_failed_stage_and_leaves_the_dataset_alone(monkeypatch, capsys):
    monkeypatch.setattr(HP, "_run_module", lambda args, env: 7)
    monkeypatch.setattr("sys.argv", ["hyp3_pipeline", "process", "--aoi", "huruma"])
    with pytest.raises(SystemExit) as e:
        HP.main()
    assert "[clip]" in str(e.value) and "exited 7" in str(e.value) and "active dataset generation is unchanged" in str(e.value)
    monkeypatch.setattr("sys.argv", ["hyp3_pipeline", "process", "--aoi", "huruma", "--dry-run"])
    HP.main()
    assert "dry run: nothing was executed" in capsys.readouterr().out


def test_the_docstring_states_what_runs_and_what_does_not():
    doc = HP.__doc__
    assert "SKELETON" not in doc and "commit the resulting" not in doc
    for needle in ("NOT RUN — DEFERRED BY OWNER", "never activates anything unless `--publish`",
                   "MintPy is not a universal prerequisite", "Earthdata is needed only to ORDER and DOWNLOAD",
                   "anonymous catalogue query", "python -m scripts.datasets activate <id>",
                   "one InSAR_GAMMA job per slice", "a half-covered tile is never built",
                   "a real two-slice order and mosaic were NOT RUN"):
        assert needle in " ".join(doc.split()), needle


# ---- ordering: explicit tracks, tiles, and the job-key limitation --------------------------------------------

# A scene outline that holds every Nairobi tile, and the catalogue fields a county tile is ordered with.
_OUTLINE = "POLYGON ((36 -2, 38 -2, 38 0, 36 0, 36 -2))"


def _scenes(direction, path, n, start=datetime(2025, 1, 1, tzinfo=timezone.utc)):
    return [HP.Scene(f"S1_{direction[0]}{path}_{i:02d}", start + timedelta(days=12 * i), path, direction,
                     frame=1176, orbit=50000 + 175 * i + path, footprint_wkt=_OUTLINE) for i in range(n)]


def test_an_explicit_track_orders_exactly_that_stack(monkeypatch):
    from scripts import aois
    scenes = _scenes("ASCENDING", 57, 5) + _scenes("ASCENDING", 130, 4) + _scenes("DESCENDING", 79, 3)
    monkeypatch.setattr(HP, "search_scenes", lambda aoi: scenes)
    tile = aois.by_code("nairobi_t03_04")
    pairs = HP._resolve_pairs(tile, "default", explicit=[HP.parse_track("ASCENDING/130")])
    assert len(pairs) == 3 and {(p.flight_direction, p.path) for p in pairs} == {("ASCENDING", 130)}
    assert {p.slice_frame for p in pairs} == {1176}                                # a tile's pairs carry their slice
    assert {p.slice_frame for p in HP._resolve_pairs(aois.HURUMA, "default")} == {None}   # the five AOIs: no slice
    with pytest.raises(RuntimeError, match="no scene pairs on"):
        HP._resolve_pairs(tile, "default", explicit=[("DESCENDING", 6)])
    with pytest.raises(RuntimeError, match="no default track configured"):      # a tile has no DEFAULT_TRACKS entry
        HP._resolve_pairs(tile, "default")
    assert len(HP._resolve_pairs(aois.HURUMA, "default")) == 4                    # the five AOIs: unchanged
    for bad in ("57", "ASCENDING", "UP/57", "ASCENDING/x"):
        with pytest.raises(ValueError):
            HP.parse_track(bad)


def test_the_job_key_of_the_five_aois_is_unchanged_and_a_tile_key_carries_the_slice():
    """The key without a slice is the resume handle of every product already ordered: it must not
    change. Two along-track scenes of one pass would share it — a county tile's key has the frame."""
    a = datetime(2025, 1, 1, tzinfo=timezone.utc)
    b = a + timedelta(days=12)
    assert HP._pair_key("ASCENDING", 130, a, b) == "A130-250101250113"
    assert HP._job_name("huruma", "ASCENDING", 57, a, b) == "h-A57-250101250113"
    assert len(HP._job_name("nakuru_t10_10", "ASCENDING", 130, a, b)) <= 20       # HyP3's name limit still holds
    assert HP._pair_key("ASCENDING", 130, a, b, 1173) == "A130-25010112-1173"
    assert HP._pair_key("ASCENDING", 130, a, b, 1173) != HP._pair_key("ASCENDING", 130, a, b, 1178)
    assert len(HP._job_name("nakuru_t10_10", "ASCENDING", 175, a, a + timedelta(days=24), 9999)) == HP.HYP3_NAME_MAX == 20
    for bad in ((a, a, 1173), (a, a + timedelta(days=100), 1173), (a, b, 10000), (a, b, -1)):
        with pytest.raises(ValueError):
            HP._pair_key("ASCENDING", 130, *bad)


def test_osl_fetch_reads_the_documented_password_variable(monkeypatch):
    import types
    import sys
    from scripts import osl_fetch_hyp3 as O
    seen = {}
    fake = types.ModuleType("hyp3_sdk")
    fake.HyP3 = lambda **kw: seen.update(kw) or "client"
    monkeypatch.setitem(sys.modules, "hyp3_sdk", fake)
    monkeypatch.setenv("EARTHDATA_USER", "u")
    monkeypatch.setenv("EARTHDATA_PASS", "documented")
    monkeypatch.delenv("NAS_PASS", raising=False)
    assert O._connect() == "client" and seen == {"username": "u", "password": "documented"}
