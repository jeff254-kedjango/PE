"""Multi-scene epochs (M7; Nakuru ascending track 130): one pass can deliver TWO along-track scenes
(slices) over a county. Ordering, job identity, completeness, the per-slice mosaic and the
orchestration around them.

SYNTHETIC fixtures and fakes only: scene lists built here, an in-memory HyP3 stand-in, small numpy
rasters. No ASF / HyP3 / Earthdata call is made and no product is downloaded. These tests establish
the ordering and merging CONTRACT; they are not evidence that a real two-slice stack was ordered,
mosaicked or inverted (NOT RUN — DEFERRED BY OWNER).
"""
from __future__ import annotations

import copy
import dataclasses
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scripts import aois, counties as C, county_pipeline as CP, frame_plan as FP, hyp3_pipeline as HP

FX = Path(__file__).parent / "fixtures" / "frame_plan"
ADM1, ADM3, SNAP = str(FX / "test-adm1.geojson"), str(FX / "test-adm3.geojson"), FX / "catalogue"
TRACK = ("ASCENDING", 130)
T0 = datetime(2025, 1, 1, 15, 0, 0, tzinfo=timezone.utc)
# Two along-track slices of one pass: `a` (frame 1173) ends just north of SEAM, `b` (frame 1178) starts
# just south of it — they share a strip of 2·OVERLAP degrees of latitude.
SEAM, OVERLAP = -0.5, 0.004
RING_A = [(35.0, -1.6), (37.2, -1.6), (37.2, SEAM + OVERLAP), (35.0, SEAM + OVERLAP)]
RING_B = [(35.0, SEAM - OVERLAP), (37.2, SEAM - OVERLAP), (37.2, 0.6), (35.0, 0.6)]


def _wkt(ring) -> str:
    from shapely.geometry import Polygon
    return Polygon(ring).wkt


def _scene(epoch: int, slice_: str, *, start: datetime | None = None, ring=None, frame=None, path=130):
    """One synthetic catalogue scene. Only the fields the Scene class of the code under test has are
    passed, so the same fixture describes the scenes to the code before and after the multi-slice fix."""
    start = start or (T0 + timedelta(days=12 * epoch) + (timedelta(seconds=25) if slice_ == "b" else timedelta()))
    full = {"name": f"S1_E{epoch:02d}_{slice_}", "start_time": start, "path": path, "flight_direction": "ASCENDING",
            "frame": frame if frame is not None else {"a": 1173, "b": 1178}[slice_], "orbit": 60000 + 175 * epoch,
            "footprint_wkt": _wkt(ring or {"a": RING_A, "b": RING_B}[slice_])}
    fields = {f.name for f in dataclasses.fields(HP.Scene)}
    return HP.Scene(**{k: v for k, v in full.items() if k in fields})


def two_slice_stack(n_epochs: int = 6) -> list:
    return [_scene(e, s) for e in range(n_epochs) for s in ("a", "b")]


def _tile(where: str) -> str:
    """A Nakuru tile by its position against the slice seam: `straddle` (needs both slices),
    `south` (wholly inside slice a) or `north` (wholly inside slice b)."""
    for code in C.all_tiles(C.NAKURU):
        _w, s, _e, n = aois.processing_bbox(aois.by_code(code))
        if where == "straddle" and s < SEAM - OVERLAP and n > SEAM + OVERLAP:
            return code
        if where == "south" and n < SEAM - 0.05:
            return code
        if where == "north" and s > SEAM + 0.05:
            return code
    raise AssertionError(where)


def _pairs(monkeypatch, tile: str, scenes: list):
    monkeypatch.setattr(HP, "search_scenes", lambda aoi, *a, **k: list(scenes))
    return HP._resolve_pairs(aois.by_code(tile), "default", explicit=[TRACK])


def _name(tile: str, p) -> str:
    if hasattr(HP, "job_name_of"):
        return HP.job_name_of(tile, p)
    return HP._job_name(tile, p.flight_direction, p.path, p.reference_time, p.secondary_time)


def _slice_of(scene_name: str) -> str:
    return scene_name.rsplit("_", 1)[1]


# ---- the limitation, reproduced (these three fail on the single-scene implementation) ---------------------

def test_a_pair_never_mixes_two_along_track_slices(monkeypatch):
    """Sequential pairing by start time chained slice b of one pass to slice a of the next (the two
    scenes of a pass are 25 s apart): interferograms of scenes that barely overlap."""
    pairs = _pairs(monkeypatch, _tile("straddle"), two_slice_stack())
    assert pairs
    assert [(p.reference, p.secondary) for p in pairs if _slice_of(p.reference) != _slice_of(p.secondary)] == []


def test_a_tile_on_the_slice_seam_gets_one_uniquely_named_job_per_slice_and_epoch_pair(monkeypatch):
    tile = _tile("straddle")
    pairs = _pairs(monkeypatch, tile, two_slice_stack(6))
    by_dates: dict[tuple, list] = {}
    for p in pairs:
        by_dates.setdefault((p.reference_time.date(), p.secondary_time.date()), []).append(p)
    assert len(by_dates) == 5                                                    # 6 epochs → 5 sequential epoch pairs
    assert all(sorted(_slice_of(p.reference) for p in g) == ["a", "b"] for g in by_dates.values())
    names = [_name(tile, p) for p in pairs]
    assert len(names) == len(set(names)) == 10                                   # the job name is the resume handle
    assert all(len(n) <= 20 for n in names)                                      # HyP3's name limit (module comment)


def test_the_orchestrator_orders_a_stack_that_needs_two_scenes_per_epoch(tmp_path):
    plan_dir = tmp_path / "p"
    FP.write_plan(FP.build_plan(SNAP, ADM1, ADM3, ["nairobi"]), plan_dir)
    plan = copy.deepcopy(FP.load_plan(plan_dir))
    for t in plan["counties"][0]["tracks"]:
        if t["stack_id"] == "nairobi_ASCENDING_130":
            t["county_coverage"]["scenes_needed_per_regular_epoch"] = 2
    doc = CP.build_run(plan, ADM1, ["nairobi"])
    stack = doc["stacks"]["nairobi_ASCENDING_130"]
    assert stack["orderable"] is True and stack["scenes_needed_per_epoch"] == 2 and stack["not_orderable_reason"] is None
    west = next(u for u in doc["tiles"].values() if u["ascending_stack"] == "nairobi_ASCENDING_130")
    assert [(s["step"].split(":")[0], s["state"]) for s in west["steps"]] == [
        ("acquire", "pending"), ("clip", "pending"), ("reproject", "pending"), ("mintpy", "pending"), ("verify", "pending")]


# ---- planning: which slices a tile needs, and what is never ordered in part -------------------------------

def test_a_tile_inside_one_slice_gets_one_job_per_epoch_pair_on_that_slice(monkeypatch):
    for where, frame in (("south", 1173), ("north", 1178)):
        tile = _tile(where)
        report: dict = {}
        monkeypatch.setattr(HP, "search_scenes", lambda aoi, *a, **k: two_slice_stack(6))
        pairs = HP._resolve_pairs(aois.by_code(tile), "default", explicit=[TRACK], report=report)
        assert len(pairs) == 5 and {p.slice_frame for p in pairs} == {frame}
        doc = report["ASCENDING/130"]
        assert doc["jobs"] == 5 and doc["multi_slice_groups"] == 0 and doc["epochs_dropped"] == []
        assert [len(g["jobs"]) for g in doc["groups"]] == [1] * 5


def test_two_frames_of_one_track_and_date_never_share_a_key(monkeypatch):
    """Nairobi and Nakuru are both on ascending 130, on different frames, and their tile codes start
    with the same letter: track + dates alone would hand one county the other's product."""
    south = _pairs(monkeypatch, _tile("south"), two_slice_stack(3))
    north = _pairs(monkeypatch, _tile("north"), two_slice_stack(3))
    assert {(p.reference_time.date(), p.secondary_time.date()) for p in south} == \
           {(p.reference_time.date(), p.secondary_time.date()) for p in north}
    assert not {HP.key_of(p) for p in south} & {HP.key_of(p) for p in north}
    assert HP.key_of(south[0]) == "A130-25010112-1173" and HP.job_name_of(_tile("south"), south[0]) == "n-A130-25010112-1173"
    # the same slice ordered for two tiles IS the same product: the key is tile-independent, so it is reused
    assert {HP.key_of(p) for p in south} <= {HP.key_of(p) for p in _pairs(monkeypatch, _tile("straddle"), two_slice_stack(3))}


def test_the_plan_is_deterministic_and_independent_of_the_catalogue_order(monkeypatch):
    tile = _tile("straddle")
    scenes = two_slice_stack(5)
    a = [(HP.key_of(p), p.reference, p.secondary) for p in _pairs(monkeypatch, tile, scenes)]
    b = [(HP.key_of(p), p.reference, p.secondary) for p in _pairs(monkeypatch, tile, list(reversed(scenes)))]
    assert a == b and len(a) == 8


def test_a_pass_that_does_not_hold_the_tile_is_left_out_and_listed_never_ordered_in_part(monkeypatch):
    """Epoch 2 delivered slice a only: the tile on the seam is half covered that day. The pass is
    dropped and the neighbours are paired across it (24 days, the baseline limit)."""
    tile = _tile("straddle")
    scenes = [s for s in two_slice_stack(5) if s.name != "S1_E02_b"]
    report: dict = {}
    monkeypatch.setattr(HP, "search_scenes", lambda aoi, *a, **k: scenes)
    pairs = HP._resolve_pairs(aois.by_code(tile), "default", explicit=[TRACK], report=report)
    doc = report["ASCENDING/130"]
    assert [d["date"] for d in doc["epochs_dropped"]] == ["2025-01-25"] and 0 < doc["epochs_dropped"][0]["covered_fraction"] < 1
    assert "hold less of the tile box than a regular pass" in doc["epochs_dropped"][0]["reason"]
    assert doc["box_covered_fraction"] == 1.0
    assert all("E02" not in p.reference and "E02" not in p.secondary for p in pairs)
    assert [(g["reference_date"], g["secondary_date"], g["days"], len(g["jobs"])) for g in doc["groups"]] == [
        ("2025-01-01", "2025-01-13", 12, 2), ("2025-01-13", "2025-02-06", 24, 2), ("2025-02-06", "2025-02-18", 12, 2)]
    # two passes left out in a row: the interval exceeds the baseline limit — a network break, stated
    scenes = [s for s in two_slice_stack(6) if s.name not in ("S1_E02_b", "S1_E03_b")]
    _, docs = HP.plan_slice_pairs(scenes, aois.processing_bbox(aois.by_code(tile)))
    assert docs["ASCENDING/130"]["network_breaks"] == [{"from": "2025-01-13", "to": "2025-02-18", "days": 36}]
    # the same catalogue for a tile wholly inside slice a: nothing is dropped
    _, docs = HP.plan_slice_pairs(scenes, aois.processing_bbox(aois.by_code(_tile("south"))))
    assert docs["ASCENDING/130"]["epochs_dropped"] == [] and docs["ASCENDING/130"]["jobs"] == 5


def test_a_pass_sliced_at_another_position_gives_an_uncoverable_pair_not_a_partial_order():
    """Epoch 1 was sliced half a frame further north: each of its scenes shares only part of the tile
    with the slices of epochs 0 and 2. Whatever the shared parts cannot hold together is not ordered."""
    tile = _tile("straddle")
    w, s, e, n = aois.processing_bbox(aois.by_code(tile))
    mid = (s + n) / 2
    low = [(35.0, -1.6), (37.2, -1.6), (37.2, mid - 0.004), (35.0, mid - 0.004)]       # stops short of the tile's middle
    high = [(35.0, mid + 0.004), (37.2, mid + 0.004), (37.2, 0.6), (35.0, 0.6)]        # starts beyond it
    scenes = [_scene(0, "a", ring=low + [], frame=1173), _scene(0, "b", ring=[(35.0, mid - 0.004), (37.2, mid - 0.004), (37.2, 0.6), (35.0, 0.6)], frame=1178),
              _scene(1, "a", ring=low, frame=1171), _scene(1, "b", ring=high, frame=1176)]
    pairs, docs = HP.plan_slice_pairs(scenes, (w, s, e, n))
    doc = docs["ASCENDING/130"]
    # pass 1 itself leaves a strip of the tile uncovered: it is dropped, and with it every pair
    assert pairs == [] and doc["groups"] == [] and [d["date"] for d in doc["epochs_dropped"]] == ["2025-01-13"]
    # both passes hold the tile, but no slice pair shares all of it and together they miss a strip
    scenes[2] = _scene(1, "a", ring=[(35.0, -1.6), (37.2, -1.6), (37.2, mid + 0.006), (35.0, mid + 0.006)], frame=1171)
    scenes[1] = _scene(0, "b", ring=[(35.0, mid + 0.002), (37.2, mid + 0.002), (37.2, 0.6), (35.0, 0.6)], frame=1178)
    scenes[0] = _scene(0, "a", ring=[(35.0, -1.6), (37.2, -1.6), (37.2, mid + 0.003), (35.0, mid + 0.003)], frame=1173)
    scenes[3] = _scene(1, "b", ring=[(35.0, mid + 0.005), (37.2, mid + 0.005), (37.2, 0.6), (35.0, 0.6)], frame=1176)
    pairs, docs = HP.plan_slice_pairs(scenes, (w, s, e, n))
    doc = docs["ASCENDING/130"]
    assert pairs == [] and doc["epochs_dropped"] == [] and doc["groups"] == []
    assert len(doc["pairs_uncoverable"]) == 1 and 0.9 < doc["pairs_uncoverable"][0]["covered_fraction"] < 0.999
    assert "not ordered in part" in doc["pairs_uncoverable"][0]["reason"]


def test_a_tile_on_the_edge_of_the_tracks_footprint_is_ordered_and_its_coverage_is_stated():
    """The orchestrator lists a tile a stack sees only partly (`partial_stack_coverage`) and still
    processes it: its buildings outside the footprint stay unmeasured. Every pass holds the same
    part of such a tile, so the passes are regular and the tile is ordered — with the share stated."""
    tile = _tile("south")
    w, s, e, n = aois.processing_bbox(aois.by_code(tile))
    edge = w + 0.6 * (e - w)                                               # the track's footprint ends inside the tile
    ring = [(35.0, -1.6), (edge, -1.6), (edge, SEAM + OVERLAP), (35.0, SEAM + OVERLAP)]
    scenes = [_scene(i, "a", ring=ring) for i in range(4)]
    pairs, docs = HP.plan_slice_pairs(scenes, (w, s, e, n))
    doc = docs["ASCENDING/130"]
    assert len(pairs) == 3 and doc["epochs_dropped"] == [] and doc["pairs_uncoverable"] == []
    assert abs(doc["box_covered_fraction"] - 0.6) < 1e-6
    # one pass that holds even less of it is irregular and left out
    short = [(35.0, -1.6), (w + 0.3 * (e - w), -1.6), (w + 0.3 * (e - w), SEAM + OVERLAP), (35.0, SEAM + OVERLAP)]
    scenes[1] = _scene(1, "a", ring=short)
    _, docs = HP.plan_slice_pairs(scenes, (w, s, e, n))
    assert [d["date"] for d in docs["ASCENDING/130"]["epochs_dropped"]] == ["2025-01-13"]


def test_slices_cannot_be_identified_without_catalogue_metadata_and_that_is_refused(monkeypatch):
    tile = _tile("straddle")
    for field in ("frame", "orbit", "footprint_wkt"):
        scenes = two_slice_stack(3)
        scenes[2] = dataclasses.replace(scenes[2], **{field: None})
        with pytest.raises(HP.AcquisitionRefused, match="no frame number, orbit or outline"):
            _pairs(monkeypatch, tile, scenes)
    # two granules of one pass with the same frame number (a reprocessed duplicate): the pass is left out
    scenes = two_slice_stack(3) + [dataclasses.replace(_scene(1, "a"), name="S1_E01_a_dup")]
    _, docs = HP.plan_slice_pairs(scenes, aois.processing_bbox(aois.by_code(tile)))
    assert [d["date"] for d in docs["ASCENDING/130"]["epochs_dropped"]] == ["2025-01-13"]
    assert "same frame number" in docs["ASCENDING/130"]["epochs_dropped"][0]["reason"]
    with pytest.raises(RuntimeError, match="no default track configured"):
        monkeypatch.setattr(HP, "search_scenes", lambda aoi, *a, **k: two_slice_stack(3))
        HP._resolve_pairs(aois.by_code(tile), "default")


def test_the_five_demonstrated_aois_are_paired_and_named_exactly_as_before(monkeypatch):
    """The MVP's ordering is not touched: no slice in the key, no acquisition manifest."""
    scenes = [HP.Scene(f"S1_A57_{i:02d}", T0 + timedelta(days=12 * i), 57, "ASCENDING") for i in range(4)]
    monkeypatch.setattr(HP, "search_scenes", lambda aoi, *a, **k: scenes)
    report: dict = {}
    pairs = HP._resolve_pairs(aois.HURUMA, "default", report=report)
    assert report == {} and [HP.job_name_of("huruma", p) for p in pairs] == [
        "h-A57-250101250113", "h-A57-250113250125", "h-A57-250125250206"]
    assert not HP.is_slice_aware(aois.HURUMA) and HP.is_slice_aware(aois.by_code(_tile("south")))


# ---- submission, polling, completeness: a HyP3 stand-in ----------------------------------------------------

class Batch(list):
    def __iadd__(self, other):
        self.extend(other if isinstance(other, list) else [other])
        return self


class FakeJob:
    def __init__(self, hyp3, name, granules, status):
        self.hyp3, self.name, self.status, self.is_expired = hyp3, name, status, False
        self.job_parameters = {"granules": list(granules)}
        self.job_id = f"id-{len(hyp3.jobs)}"

    def succeeded(self):
        return self.status == "SUCCEEDED"

    def failed(self):
        return self.status == "FAILED"

    def expired(self):
        return self.is_expired

    def download_files(self, dest, create=True):
        import zipfile
        self.hyp3.downloads.append(self.name)
        z = Path(dest) / f"{self.name}.zip"
        prod = f"S1AA_{self.name}_INT80"
        with zipfile.ZipFile(z, "w") as zf:
            for suffix in ("_unw_phase.tif", "_corr.tif", ".txt"):
                zf.writestr(f"{prod}/{prod}{suffix}", b"II*\x00" + self.name.encode())
        return [z]


class FakeHyP3:
    """In-memory stand-in for hyp3_sdk.HyP3: jobs live "server-side" in `jobs`; `outcome(name)` decides
    how a newly submitted job ends (default SUCCEEDED)."""

    def __init__(self, outcome=None):
        self.jobs, self.submitted, self.downloads = [], [], []
        self.outcome = outcome or (lambda name: "SUCCEEDED")

    def find_jobs(self, job_type=None):
        return list(self.jobs)

    def submit_insar_job(self, granule1, granule2, name, **kw):
        job = FakeJob(self, name, [granule1, granule2], self.outcome(name))
        self.jobs.append(job)
        self.submitted.append(name)
        return Batch([job])

    def watch(self, batch):
        return batch

    def my_info(self):
        return {"remaining_credits": 10_000}


@pytest.fixture
def work(tmp_path, monkeypatch):
    import sys
    import types
    fake_sdk = types.ModuleType("hyp3_sdk")
    fake_sdk.Batch = Batch
    monkeypatch.setitem(sys.modules, "hyp3_sdk", fake_sdk)
    monkeypatch.setattr(HP, "WORK_DIR", tmp_path / "hyp3_work")
    monkeypatch.setattr(HP, "search_scenes", lambda aoi, *a, **k: two_slice_stack(4))
    return tmp_path / "hyp3_work"


def _submit(monkeypatch, hyp3, tile, *, watch=True, capsys=None):
    import argparse
    monkeypatch.setattr(HP, "_connect_hyp3", lambda: hyp3)
    args = argparse.Namespace(aoi=[tile], tracks="default", track=["ASCENDING/130"], all_tracks=False,
                              watch=watch, yes=True, start=None, end=None)
    try:
        HP._cmd_submit(args)
        return 0, ""
    except SystemExit as e:
        return 1, str(e.code)


def test_every_slice_is_submitted_once_downloaded_and_recorded_and_a_second_run_orders_nothing(work, monkeypatch):
    tile, hyp3 = _tile("straddle"), FakeHyP3()
    assert _submit(monkeypatch, hyp3, tile) == (0, "")
    assert len(hyp3.submitted) == len(set(hyp3.submitted)) == 6                       # 3 epoch pairs × 2 slices
    doc = HP.load_acquisition(HP.acquisition_path(work / tile, "ASCENDING/130"))
    assert doc["aoi"] == tile and doc["jobs"] == 6 and doc["multi_slice_groups"] == 3 and doc["waived"] == {}
    assert doc["window"] == [HP.START.isoformat(), HP.END.isoformat()]
    assert [[j["reference_frame"] for j in g["jobs"]] for g in doc["groups"]] == [[1173, 1178]] * 3
    assert sorted(f"n-{j['key']}" for g in doc["groups"] for j in g["jobs"]) == sorted(hyp3.submitted)
    assert HP.acquisition_missing(work / tile, doc) == []
    for g in doc["groups"]:
        for j in g["jobs"]:
            d = HP.find_product_dir(work / tile, j["key"])
            assert d is not None and HP._granules_of_dir(d) == {j["reference"], j["secondary"]}
    # idempotent: nothing is ordered or downloaded again
    assert _submit(monkeypatch, hyp3, tile) == (0, "")
    assert len(hyp3.submitted) == 6 and len(hyp3.downloads) == 6
    # a sibling tile wholly inside slice a: its three products exist already → linked, not ordered
    south = _tile("south")
    assert _submit(monkeypatch, hyp3, south) == (0, "")
    assert len(hyp3.submitted) == 6 and len(hyp3.downloads) == 6
    assert sorted(p.name for p in (work / south).iterdir() if p.is_symlink()) == sorted(
        n for n in hyp3.submitted if n.endswith("-1173"))


def test_one_failed_slice_makes_the_acquisition_incomplete_and_only_it_is_ordered_again(work, monkeypatch):
    tile = _tile("straddle")
    bad = "n-A130-25011312-1178"
    state = {"fail": True}
    hyp3 = FakeHyP3(lambda name: "FAILED" if name == bad and state["fail"] else "SUCCEEDED")
    rc, msg = _submit(monkeypatch, hyp3, tile)
    assert rc == 1 and "1 epoch pair(s) are incomplete" in msg and "Nothing downstream may run" in msg
    doc = HP.load_acquisition(HP.acquisition_path(work / tile, "ASCENDING/130"))
    assert HP.acquisition_missing(work / tile, doc) == [
        {"pair": "2025-01-13_2025-01-25", "missing": ["A130-25011312-1178"], "present": ["A130-25011312-1173"]}]
    assert len(hyp3.downloads) == 5                                                   # the good slices are kept
    # the next run orders the failed slice only; it fails again → still incomplete, still exit 1
    assert _submit(monkeypatch, hyp3, tile)[0] == 1
    assert hyp3.submitted.count(bad) == 2 and len(hyp3.submitted) == 7 and len(hyp3.downloads) == 5
    # … and once it succeeds the acquisition is complete
    state["fail"] = False
    assert _submit(monkeypatch, hyp3, tile) == (0, "")
    assert hyp3.submitted.count(bad) == 3 and len(hyp3.submitted) == 8 and len(hyp3.downloads) == 6
    assert HP.acquisition_missing(work / tile, doc) == []


def test_a_failed_job_listed_before_its_running_resubmission_is_not_ordered_a_third_time(work, monkeypatch):
    """Regression: the lookup kept the FIRST job of a key unless a later one had succeeded, so a
    failed job followed by its still-running resubmission was ordered — and charged — on every run."""
    tile = _tile("south")
    hyp3 = FakeHyP3()
    pairs = HP._resolve_pairs(aois.by_code(tile), "default", explicit=[TRACK])
    first = pairs[0]
    name = HP.job_name_of(tile, first)
    hyp3.jobs += [FakeJob(hyp3, name, [first.reference, first.secondary], "FAILED"),
                  FakeJob(hyp3, name, [first.reference, first.secondary], "RUNNING")]
    batch = HP.submit_hyp3(tile, pairs, hyp3=hyp3)
    assert name not in hyp3.submitted and len(hyp3.submitted) == len(pairs) - 1
    assert sum(1 for j in batch if j.name == name) == 1 and next(j for j in batch if j.name == name).status == "RUNNING"
    # a succeeded job whose files have expired is not downloadable: it is ordered again
    hyp3 = FakeHyP3()
    done = FakeJob(hyp3, name, [first.reference, first.secondary], "SUCCEEDED")
    done.is_expired = True
    hyp3.jobs.append(done)
    HP.submit_hyp3(tile, pairs[:1], hyp3=hyp3)
    assert hyp3.submitted == [name]


def test_a_key_is_never_reused_for_other_granules(work, monkeypatch):
    tile = _tile("south")
    pairs = HP._resolve_pairs(aois.by_code(tile), "default", explicit=[TRACK])
    hyp3 = FakeHyP3()
    hyp3.jobs.append(FakeJob(hyp3, HP.job_name_of(tile, pairs[0]), [pairs[0].reference, "S1_SOMETHING_ELSE"], "SUCCEEDED"))
    with pytest.raises(HP.AcquisitionRefused, match="other granules"):
        HP.submit_hyp3(tile, pairs, hyp3=hyp3)
    assert hyp3.submitted == []
    # the same check for a product on disk (a sibling tile's download)
    other = work / _tile("north") / HP.job_name_of(tile, pairs[0])
    other.mkdir(parents=True)
    for suffix in ("_unw_phase.tif", "_corr.tif"):
        (other / f"p{suffix}").write_bytes(b"II*\x00")
    (other / HP.GRANULES_FILE).write_text('{"granules": ["x", "y"]}')
    with pytest.raises(HP.AcquisitionRefused, match="other granules"):
        HP.submit_hyp3(tile, pairs, hyp3=FakeHyP3())


def test_waiving_a_pair_is_explicit_whole_and_survives_a_replan(work, monkeypatch):
    tile = _tile("straddle")
    bad = "n-A130-25011312-1178"
    hyp3 = FakeHyP3(lambda name: "FAILED" if name == bad else "SUCCEEDED")
    assert _submit(monkeypatch, hyp3, tile)[0] == 1
    with pytest.raises(HP.AcquisitionRefused, match="needs a reason"):
        HP.waive_group(tile, "ASCENDING/130", "2025-01-13_2025-01-25", "  ")
    with pytest.raises(HP.AcquisitionRefused, match="not a planned epoch pair"):
        HP.waive_group(tile, "ASCENDING/130", "2025-01-13_2025-02-06", "x")
    doc = HP.waive_group(tile, "ASCENDING/130", "2025-01-13_2025-01-25", "GAMMA fails on this pair")
    assert doc["waived"]["2025-01-13_2025-01-25"]["reason"] == "GAMMA fails on this pair"
    assert HP.acquisition_missing(work / tile, doc) == []
    n = len(hyp3.submitted)
    assert _submit(monkeypatch, hyp3, tile) == (0, "")                               # neither slice of it is ordered again
    assert len(hyp3.submitted) == n
    again = HP.load_acquisition(HP.acquisition_path(work / tile, "ASCENDING/130"))
    assert list(again["waived"]) == ["2025-01-13_2025-01-25"] and len(again["groups"]) == 3


def test_an_unreadable_or_incomplete_manifest_is_refused_never_ignored(work):
    d = work / "nakuru_t00_00"
    d.mkdir(parents=True)
    assert HP.load_acquisitions(d) == [] and HP.load_acquisitions(work / "absent") == []
    p = d / "acquisition-A130.json"
    for bad in ("{", '{"format": "other"}', '{"format": "pe-insar-acquisition/1", "track": "ASCENDING/130", "groups": [{}]}',
                '{"format": "pe-insar-acquisition/1", "track": "ASCENDING/130", "groups": '
                '[{"reference_date": "2025-01-01", "secondary_date": "2025-01-13", "jobs": []}]}'):
        p.write_text(bad)
        with pytest.raises(HP.AcquisitionRefused):
            HP.load_acquisitions(d)


# ---- clip + mosaic -----------------------------------------------------------------------------------------

@pytest.fixture
def clip(work, tmp_path, monkeypatch):
    from scripts import clip_to_common_grid as CL
    monkeypatch.setattr(CL, "SRC_WORK_DIR", work)
    monkeypatch.setattr(CL, "DST_WORK_DIR", tmp_path / "clipped")
    monkeypatch.setattr(CL, "SLICE_WORK_DIR", tmp_path / "slices")
    monkeypatch.setattr(CL, "MIRROR_WORK_DIR", tmp_path / "mirror")
    monkeypatch.setattr(CL, "common_grid", lambda aoi: (0.0, 0.0, 800.0, 800.0, 10, 10))     # no pyproj here
    monkeypatch.setattr(CL, "_conda_gdalwarp", lambda src, dst, resample, grid: dst.write_bytes(src.read_bytes()))
    return CL


class Mosaic:
    def __init__(self):
        self.calls = []

    def __call__(self, slice_dirs, out_dir):
        self.calls.append(([d.name for d in slice_dirs], out_dir.name))
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "merged_unw_phase.tif").write_bytes(b"II*\x00")


def test_clip_refuses_a_tile_with_a_missing_slice_and_writes_nothing(work, clip, monkeypatch, tmp_path):
    tile = _tile("straddle")
    hyp3 = FakeHyP3(lambda name: "FAILED" if name == "n-A130-25011312-1178" else "SUCCEEDED")
    assert _submit(monkeypatch, hyp3, tile)[0] == 1
    mosaic = Mosaic()
    with pytest.raises(clip.IncompleteAcquisition, match=r"2025-01-13_2025-01-25: no product for \['A130-25011312-1178'\]"):
        clip.clip_aoi(tile, mosaic=mosaic)
    assert mosaic.calls == [] and not (tmp_path / "clipped").exists() and not (tmp_path / "slices").exists()
    # a manifest that cannot be read is refused too — the stage does not fall back to "clip what is there"
    HP.acquisition_path(work / tile, "ASCENDING/130").write_text("{")
    with pytest.raises(HP.AcquisitionRefused):
        clip.clip_aoi(tile, mosaic=mosaic)


def test_clip_gives_mintpy_one_directory_per_epoch_pair(work, clip, monkeypatch, tmp_path):
    tile = _tile("straddle")
    assert _submit(monkeypatch, FakeHyP3(), tile) == (0, "")
    mosaic = Mosaic()
    out = clip.clip_aoi(tile, mosaic=mosaic)
    assert sorted(p.name for p in out.iterdir()) == [
        "n-A130-250101250113-m2", "n-A130-250113250125-m2", "n-A130-250125250206-m2"]
    assert mosaic.calls[0] == (["n-A130-25010112-1173", "n-A130-25010112-1178"], "n-A130-250101250113-m2")
    assert len(list((tmp_path / "slices" / tile).iterdir())) == 6                    # the slices are staged apart
    import fnmatch
    assert all(fnmatch.fnmatch(p.name, "*-A130-*") for p in out.iterdir())           # the MintPy load glob of the track
    # waive one pair after the fact: its mosaic leaves the clipped tree and the 4326 mirror
    (tmp_path / "mirror" / tile / "n-A130-250113250125-m2").mkdir(parents=True)
    (tmp_path / "mirror" / tile / "n-A130-250101250113-m2").mkdir()
    HP.waive_group(tile, "ASCENDING/130", "2025-01-13_2025-01-25", "test")
    clip.clip_aoi(tile, mosaic=mosaic)
    assert sorted(p.name for p in out.iterdir()) == ["n-A130-250101250113-m2", "n-A130-250125250206-m2"]
    assert sorted(p.name for p in (tmp_path / "mirror" / tile).iterdir()) == ["n-A130-250101250113-m2"]
    assert len(list((tmp_path / "slices" / tile).iterdir())) == 4


def test_clip_of_a_single_slice_tile_and_of_an_aoi_without_a_manifest(work, clip, monkeypatch, tmp_path):
    tile = _tile("south")
    assert _submit(monkeypatch, FakeHyP3(), tile) == (0, "")
    stray = work / tile / "n-A130-24120112-1173"                                      # on disk, not in the plan
    stray.mkdir()
    for suffix in ("_unw_phase.tif", "_corr.tif", ".txt"):
        (stray / f"p{suffix}").write_bytes(b"II*\x00")
    mosaic = Mosaic()
    out = clip.clip_aoi(tile, mosaic=mosaic)
    assert mosaic.calls == [] and sorted(p.name for p in out.iterdir()) == [
        "n-A130-25010112-1173", "n-A130-25011312-1173", "n-A130-25012512-1173"]      # the unplanned directory is not clipped
    # the five AOIs: no manifest → every directory is clipped, as before
    legacy = work / "huruma" / "h-A57-250101250113"
    legacy.mkdir(parents=True)
    for suffix in ("_unw_phase.tif", "_corr.tif", ".txt"):
        (legacy / f"p{suffix}").write_bytes(b"II*\x00")
    assert [p.name for p in clip.clip_aoi("huruma").iterdir()] == ["h-A57-250101250113"]


def _redeliver_keeping_size_and_mtime(path: Path, content: bytes) -> None:
    st = path.stat()
    assert len(content) == st.st_size
    path.write_bytes(content)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert path.stat().st_mtime_ns == st.st_mtime_ns and path.stat().st_size == st.st_size


def test_a_slice_redelivered_with_its_old_size_and_mtime_is_clipped_again_before_the_mosaic(work, clip, monkeypatch,
                                                                                             tmp_path):
    """Until 2026-12-06 the clip stage skipped a pair whose outputs were newer than its sources: a slice re-delivered
    with its old modification time (cp -p, rsync -t, a restore) kept its stale clip, and the slice mosaic — which
    checks its own inputs by content — mosaicked that stale clip and called the result current."""
    tile = _tile("straddle")
    assert _submit(monkeypatch, FakeHyP3(), tile) == (0, "")
    mosaic = Mosaic()
    clip.clip_aoi(tile, mosaic=mosaic)
    src = HP.find_product_dir(work / tile, "A130-25010112-1178")
    raster = next(src.glob("*_unw_phase.tif"))
    staged = tmp_path / "slices" / tile / src.name / raster.name
    assert staged.read_bytes() == raster.read_bytes()
    counts_before = staged.stat().st_mtime_ns
    new = bytes(b ^ 0x01 for b in raster.read_bytes())
    _redeliver_keeping_size_and_mtime(raster, new)
    clip.clip_aoi(tile, mosaic=mosaic)
    assert staged.read_bytes() == new                                  # re-clipped: the mosaic sees the new slice
    assert staged.stat().st_mtime_ns >= counts_before
    # the metadata sidecar (orbit, baseline) is a source too
    txt = clip.hyp3_meta_txt(src)
    _redeliver_keeping_size_and_mtime(txt, bytes(b ^ 0x01 for b in txt.read_bytes()))
    clip.clip_aoi(tile, mosaic=mosaic)
    assert (tmp_path / "slices" / tile / src.name / txt.name).read_bytes() == txt.read_bytes()
    # unchanged sources are not clipped again (moved: new ctime, same content → still current)
    marker = {p.name: p.stat().st_mtime_ns for p in (tmp_path / "slices" / tile / src.name).iterdir()}
    clip.clip_aoi(tile, mosaic=mosaic)
    assert {p.name: p.stat().st_mtime_ns for p in (tmp_path / "slices" / tile / src.name).iterdir()} == marker


def test_a_single_slice_pair_and_a_legacy_aoi_are_clipped_again_when_a_source_changes_in_place(work, clip, monkeypatch,
                                                                                               tmp_path):
    """The no-mosaic path (one slice per epoch pair, and the five AOIs without a manifest): the same content rule."""
    legacy = work / "huruma" / "h-A57-250101250113"
    legacy.mkdir(parents=True)
    for suffix in ("_unw_phase.tif", "_corr.tif", ".txt"):
        (legacy / f"p{suffix}").write_bytes(b"II*\x00" + suffix.encode())
    out = clip.clip_aoi("huruma")
    dst = out / legacy.name / "p_corr.tif"
    assert dst.read_bytes() == b"II*\x00_corr.tif"
    _redeliver_keeping_size_and_mtime(legacy / "p_corr.tif", b"II*\x00_CORR.TIF")
    clip.clip_aoi("huruma")
    assert dst.read_bytes() == b"II*\x00_CORR.TIF"
    # a GDAL sidecar next to a source raster changes what gdalwarp reads: a source as well
    (legacy / "p_corr.tif.aux.xml").write_text("<PAMDataset/>")
    assert not clip._pair_is_current(legacy, out / legacy.name)
    clip.clip_aoi("huruma")
    assert clip._pair_is_current(legacy, out / legacy.name)
    # an interrupted re-clip leaves no record: the pair is not current
    (out / legacy.name / clip.CLIP_SOURCE_RECORD).unlink()
    assert not clip._pair_is_current(legacy, out / legacy.name)


def _slices(shape=(40, 30), seam=20, overlap=4, offset=7.5, noise=0.05, seed=3):
    """Two synthetic unwrapped-phase slices of one ramp: `a` holds the rows above the seam, `b` the
    rows below; they share 2·overlap rows; `b` is shifted by `offset` rad (its own unwrapping reference)."""
    import numpy as np
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:shape[0], 0:shape[1]]
    truth = (0.3 * yy + 0.1 * xx + 2.0).astype(np.float32)
    a = np.where(yy < seam + overlap, truth + rng.normal(0, noise, shape), 0).astype(np.float32)
    b = np.where(yy >= seam - overlap, truth - offset + rng.normal(0, noise, shape), 0).astype(np.float32)
    return truth, a, b


def test_the_phase_mosaic_removes_the_offset_between_separately_unwrapped_slices():
    import numpy as np
    from scripts import mosaic_slices as M
    truth, a, b = _slices()
    merged, rec = M.merge_phase([a, b])
    assert abs(rec[1]["offset_rad"] - 7.5) < 0.05 and rec[1]["overlap_px"] == 8 * 30 and rec[1]["residual_spread_rad"] < 0.2
    assert np.all(merged != 0) and float(np.abs(merged - truth).max()) < 0.4          # no step across the seam
    naive = M.merge_fill([a, b])                                                      # what a plain mosaic would give
    assert float(np.abs(naive - truth).max()) > 7.0
    # no-data stays no-data where neither slice has a value
    a2, b2 = a.copy(), b.copy()
    a2[:, 0] = 0
    b2[:, 0] = 0
    assert np.all(M.merge_phase([a2, b2])[0][:, 0] == 0)


def test_the_phase_mosaic_is_refused_rather_than_guessed():
    import numpy as np
    from scripts import mosaic_slices as M
    _, a, b = _slices(overlap=0)                                                      # the slices do not overlap
    with pytest.raises(M.MosaicRefused, match="shares 0 valid pixel"):
        M.merge_phase([a, b])
    _, a, b = _slices()
    b[16:24, :15] += 2 * np.pi * 3                                                    # an unwrapping jump in the strip
    with pytest.raises(M.MosaicRefused, match="does not differ from the slices before it by a constant"):
        M.merge_phase([a, b])
    with pytest.raises(M.MosaicRefused, match="not on one grid"):
        M.merge_phase([a, b[:-1]])
    assert M.merge_fill([np.array([[0, 2.0]]), np.array([[5.0, 9.0]])]).tolist() == [[5.0, 2.0]]
    assert M.merge_fill([np.array([[0, 1]], dtype=np.uint8), np.array([[1, 0]], dtype=np.uint8)]).tolist() == [[1, 1]]


def _write_slice(d: Path, name: str, phase, corr):
    import numpy as np
    d.mkdir(parents=True)
    for suffix, arr in (("_unw_phase.tif", phase), ("_corr.tif", corr)):
        with open(d / f"{name}{suffix}", "wb") as f:
            np.save(f, arr)
    (d / f"{name}.txt").write_text(f"Reference Granule: {name}\n")
    (d / f"{name}.README.md.txt").write_text("readme")


def test_a_mosaic_is_one_product_directory_with_its_record_and_a_refusal_leaves_nothing(tmp_path):
    import json
    import numpy as np
    from scripts import mosaic_slices as M

    def read(p):
        with open(p, "rb") as f:
            return np.load(f)

    def write(template, out, arr):
        with open(out, "wb") as f:
            np.save(f, arr)
    truth, a, b = _slices()
    corr = np.where(a != 0, 0.8, 0).astype(np.float32), np.where(b != 0, 0.6, 0).astype(np.float32)
    s1, s2 = tmp_path / "st" / "n-A130-25010112-1173", tmp_path / "st" / "n-A130-25010112-1178"
    _write_slice(s1, "S1AA_a", a, corr[0])
    _write_slice(s2, "S1AA_b", b, corr[1])
    out = tmp_path / "clipped" / "n-A130-250101250113-m2"
    doc = M.mosaic_group([s1, s2], out, read=read, write=write)
    assert sorted(p.name for p in out.iterdir()) == ["S1AA_a.txt", "S1AA_a_corr.tif", "S1AA_a_unw_phase.tif", "mosaic.json"]
    assert json.loads((out / "mosaic.json").read_text()) == doc and doc["metadata_from"] == s1.name
    assert [s["dir"] for s in doc["slices"]] == [s1.name, s2.name] and abs(doc["slices"][1]["offset_rad"] - 7.5) < 0.05
    assert float(np.abs(read(out / "S1AA_a_unw_phase.tif") - truth).max()) < 0.4
    merged_corr = read(out / "S1AA_a_corr.tif")
    assert merged_corr[0, 0] == np.float32(0.8) and merged_corr[-1, 0] == np.float32(0.6) and np.all(merged_corr != 0)
    assert M.is_current(out, [s1, s2]) and not M.is_current(out, [s2, s1]) and not M.is_current(tmp_path / "none", [s1, s2])
    # a slice without its coherence raster, or with no shared pixels: refused, and no directory is left behind
    bad = tmp_path / "st" / "n-A130-25011312-1178"
    _write_slice(bad, "S1AA_c", _slices(seam=30, overlap=0)[2], corr[1])          # starts beyond the first slice
    out2 = tmp_path / "clipped" / "n-A130-250113250125-m2"
    with pytest.raises(M.MosaicRefused, match="shares 0 valid pixel"):
        M.mosaic_group([s1, bad], out2, read=read, write=write)
    (bad / "S1AA_c_corr.tif").unlink()
    with pytest.raises(M.MosaicRefused, match="incomplete"):
        M.mosaic_group([s1, bad], out2, read=read, write=write)
    with pytest.raises(M.MosaicRefused, match="at least two slices"):
        M.mosaic_group([s1], out2, read=read, write=write)
    assert sorted(p.name for p in (tmp_path / "clipped").iterdir()) == [out.name]
    assert M.main(["--out", str(out), str(s1), str(s2)]) == 0                         # current: nothing is read again


# ---- orchestration and readiness ---------------------------------------------------------------------------

def test_a_failed_acquisition_stops_the_tile_and_a_retry_runs_it_again(tmp_path):
    plan_dir = tmp_path / "p"
    FP.write_plan(FP.build_plan(SNAP, ADM1, ADM3, ["nairobi"]), plan_dir)
    run = tmp_path / "run"
    CP.init_run(run, plan_dir, ADM1, ["nairobi"], max_tiles=1)
    tile = next(iter(CP.load_run(run)["tiles"]))
    calls = []

    def runner(args, env):
        calls.append(args[1] if args[1] != "scripts.hyp3_pipeline" else "acquire")
        return 1 if args[1] == "scripts.hyp3_pipeline" and calls.count("acquire") == 1 else 0   # a slice failed once
    s = CP.run_steps(run, runner=runner, log=lambda *_: None)
    assert s["steps_failed"] == 1 and calls == ["acquire"] and not CP.tile_ready(CP.load_run(run)["tiles"][tile])
    assert CP.join_ready(run, joiner=lambda *a, **k: pytest.fail("nothing to join"))["state"] == "nothing_to_join"
    assert CP.retry_failed(run) == 1
    s = CP.run_steps(run, runner=runner, log=lambda *_: None)
    assert s["steps_failed"] == 0 and s["tiles_complete"] == 1 and calls[1] == "acquire" and len(calls) == 6
    st = CP.status(run)
    assert st["window"] == CP.load_run(run)["window"] and all(v["ordering"] for v in st["stacks"].values())


def test_a_plan_without_a_usable_window_is_refused(tmp_path):
    plan = FP.build_plan(SNAP, ADM1, ADM3, ["nairobi"])
    for bad in (None, [], ["2024-12-01"], ["2026-01-01", "2025-01-01"], ["yesterday", "today"]):
        broken = {**plan, "window": bad}
        with pytest.raises(CP.Refused, match="no usable catalogue window"):
            CP.build_run(broken, ADM1, ["nairobi"])


def test_the_readiness_audit_reads_slice_products_and_reports_a_missing_slice(work, monkeypatch):
    from scripts import check_coverage as cc
    tile = _tile("straddle")
    hyp3 = FakeHyP3(lambda name: "FAILED" if name == "n-A130-25011312-1178" else "SUCCEEDED")
    assert _submit(monkeypatch, hyp3, tile)[0] == 1
    pairs = cc._track_pairs(aois.by_code(tile), "ASCENDING", 130, cc.Paths(work=work))
    assert len(pairs) == 5 and {(a, b) for _, a, b in pairs} == {
        ("20250101", "20250113"), ("20250113", "20250125"), ("20250125", "20250206")}
    assert cc._acquisition_problems(aois.by_code(tile), "ASCENDING", 130, cc.Paths(work=work)) == [
        "1 planned epoch pair(s) lack a slice, e.g. 2025-01-13_2025-01-25: ['A130-25011312-1178']"]
    assert cc._acquisition_problems(aois.HURUMA, "ASCENDING", 57, cc.Paths(work=work)) == []
