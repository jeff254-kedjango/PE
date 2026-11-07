"""scripts/check_coverage.py on deterministic artifact trees (no downloads, no credentials).

Raw HyP3 pairs are directories of small files with GeoTIFF magic bytes; MintPy products carry the
HDF5 signature; footprints are real GeoParquet built here. Each test builds exactly the artifacts
it needs, under a private Paths().
"""
from __future__ import annotations

import dataclasses

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from shapely.geometry import box

from scripts import aois, check_coverage as cc

TIFF = b"II*\x00" + b"\x00" * 64
HDF5 = b"\x89HDF\r\n\x1a\n" + b"\x00" * 64


@pytest.fixture
def paths(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("INSAR_DATA_DIR", str(d))           # no published generation
    return cc.Paths(work=tmp_path / "hyp3", mintpy=tmp_path / "mintpy", gacos=tmp_path / "gacos",
                    footprints=tmp_path / "fp", data=d)


def raw(paths, code, letter, path, dates=("240606", "240618", "240630"), skip=(), corrupt=()):
    """A connected chain of pairs on one track: d0-d1, d1-d2, …"""
    for a, b in zip(dates, dates[1:]):
        d = paths.work / code / f"x-{letter}{path}-{a}{b}"
        d.mkdir(parents=True)
        for suffix in cc.PAIR_PRODUCTS:
            if suffix in skip:
                continue
            (d / f"S1_{a}_{b}{suffix}").write_bytes(b"not a tiff" if suffix in corrupt else TIFF)


def mintpy(paths, code, flight, path, skip=(), corrupt=()):
    run = paths.mintpy / f"{code}_{flight}_{path}"
    (run / "inputs").mkdir(parents=True)
    for rel in ("timeseries.h5", "velocity.h5", "avgSpatialCoh.h5", "inputs/geometryGeo.h5"):
        if rel not in skip:
            (run / rel).write_bytes(b"garbage" if rel in corrupt else HDF5)


def footprints(paths, code, n=3, *, invalid=False, null_ids=False):
    paths.footprints.mkdir(parents=True, exist_ok=True)
    geoms = [box(36.8 + i * 1e-4, -1.26, 36.8 + i * 1e-4 + 5e-5, -1.26 + 5e-5).wkb for i in range(n)]
    if invalid and n:
        from shapely.geometry import Polygon
        geoms[0] = Polygon([(0, 0), (1, 1), (1, 0), (0, 1), (0, 0)]).wkb          # self-intersecting
    pq.write_table(pa.table({"geom_wkb": pa.array(geoms, pa.binary()),
                             "open_buildings_id": pa.array([None if null_ids else f"ob{i}" for i in range(n)],
                                                           pa.string()),
                             "osm_id": pa.array([None] * n, pa.int64())}),
                   paths.footprints / f"{code}.parquet")


HURUMA, KILELESHWA, MOMBASA = aois.by_code("huruma"), aois.by_code("kileleshwa"), aois.by_code("mombasa")


def test_26_single_look_aoi_advances_through_every_artifact_gate(paths):
    assert cc.audit_aoi(HURUMA, paths).stage == "not-downloaded"
    raw(paths, "huruma", "A", 57)
    r = cc.audit_aoi(HURUMA, paths)
    assert r.stage == "ready-for-mintpy" and not r.decomposition_ready
    assert r.measured["ASCENDING/57"] == {"pairs": 2, "acquisitions": 3, "first": "20240606",
                                          "last": "20240630", "network_components": 1}
    mintpy(paths, "huruma", "ASCENDING", 57)
    assert cc.audit_aoi(HURUMA, paths).stage == "mintpy-outputs-available"
    footprints(paths, "huruma")
    r = cc.audit_aoi(HURUMA, paths)
    assert r.stage == "ready-for-join" and cc.meets(r.stage, "ready-for-join")
    assert not cc.meets(r.stage, "published-verified")


def test_21_a_missing_required_track_fails_the_gate(paths):
    raw(paths, "kileleshwa", "A", 57)                          # decomposition AOI: DESC 79 absent
    r = cc.audit_aoi(KILELESHWA, paths)
    assert r.stage == "downloaded-incomplete" and not r.decomposition_ready
    assert any("DESCENDING/79: no raw HyP3 pairs" in p for p in r.problems)
    raw(paths, "huruma", "D", 79)                               # a pair on an UNCONFIGURED track …
    raw(paths, "huruma", "A", 58)                               # … or the wrong path never counts
    assert cc.audit_aoi(HURUMA, paths).stage == "not-downloaded"


def test_21b_incomplete_or_disconnected_stacks_are_not_ready(paths):
    raw(paths, "huruma", "A", 57, skip=("_corr.tif",))
    r = cc.audit_aoi(HURUMA, paths)
    assert r.stage == "downloaded-incomplete" and any("missing product" in p for p in r.problems)


def test_21c_disconnected_network_is_reported(paths):
    raw(paths, "huruma", "A", 57, dates=("240606", "240618"))
    raw(paths, "huruma", "A", 57, dates=("250101", "250113"))
    r = cc.audit_aoi(HURUMA, paths)
    assert r.stage == "downloaded-incomplete" and r.measured["ASCENDING/57"]["network_components"] == 2


def test_21d_a_corrupt_raw_product_is_a_failed_validation(paths):
    raw(paths, "huruma", "A", 57, corrupt=("_unw_phase.tif",))
    assert cc.audit_aoi(HURUMA, paths).stage == cc.FAILED


def test_22_a_missing_mintpy_run_directory_fails_the_gate(paths):
    raw(paths, "kileleshwa", "A", 57)
    raw(paths, "kileleshwa", "D", 79)
    mintpy(paths, "kileleshwa", "ASCENDING", 57)               # DESC run never made
    r = cc.audit_aoi(KILELESHWA, paths)
    assert r.stage == "ready-for-mintpy" and r.decomposition_ready
    assert any("kileleshwa_DESCENDING_79 missing" in p for p in r.problems)
    assert not cc.meets(r.stage, "mintpy-outputs-available")


@pytest.mark.parametrize("product", ["velocity.h5", "timeseries.h5", "avgSpatialCoh.h5", "inputs/geometryGeo.h5"])
def test_23_missing_or_unreadable_mintpy_products_fail_the_gate(paths, product):
    raw(paths, "huruma", "A", 57)
    mintpy(paths, "huruma", "ASCENDING", 57, skip=(product,))
    r = cc.audit_aoi(HURUMA, paths)
    assert r.stage == "ready-for-mintpy" and any("product(s) missing" in p for p in r.problems)
    import shutil
    shutil.rmtree(paths.mintpy)
    mintpy(paths, "huruma", "ASCENDING", 57, corrupt=(product,))
    r = cc.audit_aoi(HURUMA, paths)
    assert r.stage == cc.FAILED and any("not valid HDF5" in p for p in r.problems)


@pytest.mark.parametrize("kind", ["empty", "invalid-geometry", "null-ids", "unreadable"])
def test_24_invalid_or_empty_footprints_fail_join_readiness(paths, kind):
    raw(paths, "huruma", "A", 57)
    mintpy(paths, "huruma", "ASCENDING", 57)
    if kind == "unreadable":
        paths.footprints.mkdir(parents=True)
        (paths.footprints / "huruma.parquet").write_bytes(b"not parquet")
    else:
        footprints(paths, "huruma", n=0 if kind == "empty" else 3, invalid=kind == "invalid-geometry",
                   null_ids=kind == "null-ids")
    r = cc.audit_aoi(HURUMA, paths)
    assert r.stage == cc.FAILED and not cc.meets(r.stage, "ready-for-join")


def test_25_gacos_is_required_only_when_configured_mandatory(paths):
    raw(paths, "huruma", "A", 57)
    (paths.gacos / "huruma").mkdir(parents=True)
    (paths.gacos / "huruma" / "20240606.ztd.tif").write_bytes(TIFF)          # 1 of 3 dates
    optional = cc.audit_aoi(HURUMA, paths)
    assert optional.stage == "ready-for-mintpy"
    assert optional.measured["gacos"] == {"required": False, "dates": 3, "covered": 1}
    mandatory = cc.audit_aoi(dataclasses.replace(HURUMA, gacos_required=True), paths)
    assert mandatory.stage == "downloaded-incomplete"
    assert any("GACOS required: 2 acquisition date(s)" in p for p in mandatory.problems)


def test_27_two_track_aois_need_validated_products_from_both_tracks(paths):
    raw(paths, "kileleshwa", "A", 57)
    raw(paths, "kileleshwa", "D", 79, skip=("_unw_phase.tif",))
    r = cc.audit_aoi(KILELESHWA, paths)
    assert r.stage == "downloaded-incomplete" and not r.decomposition_ready
    import shutil
    shutil.rmtree(paths.work / "kileleshwa")
    raw(paths, "kileleshwa", "A", 57)
    raw(paths, "kileleshwa", "D", 79)
    r = cc.audit_aoi(KILELESHWA, paths)
    assert r.stage == "ready-for-mintpy" and r.decomposition_ready
    for f, p in (("ASCENDING", 57), ("DESCENDING", 79)):
        mintpy(paths, "kileleshwa", f, p)
    footprints(paths, "kileleshwa")
    assert cc.audit_aoi(KILELESHWA, paths).stage == "ready-for-join"


def test_28_selected_aois_are_judged_alone_and_the_gate_sets_the_exit_code(paths, capsys):
    raw(paths, "huruma", "A", 57)
    mintpy(paths, "huruma", "ASCENDING", 57)
    footprints(paths, "huruma")
    assert cc.main(["--aoi", "huruma", "--require", "ready-for-join"], paths) == 0      # Mombasa absent: irrelevant
    assert cc.main(["--aoi", "huruma", "--aoi", "mombasa", "--require", "ready-for-join"], paths) == 1
    assert "['mombasa'] below --require ready-for-join" in capsys.readouterr().out
    assert cc.main(["--aoi", "mombasa"], paths) == 0                                    # report only


def test_mintpy_contents_are_reported_not_verified_without_h5py(paths):
    raw(paths, "huruma", "A", 57)
    mintpy(paths, "huruma", "ASCENDING", 57)
    r = cc.audit_aoi(HURUMA, paths)
    try:
        import h5py  # noqa: F401
        pytest.skip("h5py installed: the deep HDF5 checks run instead (not the case in the locked env)")
    except ImportError:
        assert any("h5py not installed" in n for n in r.not_verified)
