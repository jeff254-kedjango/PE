"""The slice mosaic's PRODUCTION GDAL path on real GeoTIFFs (M7; scripts/mosaic_slices.py).

The insar virtualenv has no GDAL bindings, so these tests run a Python that has them — INSAR_GDAL_PYTHON, by
default the system /usr/bin/python3 (the precedent: TWIN_M3_PYTHON in twin/tests/conftest.py) — in a
subprocess. What is REAL here: GeoTIFFs created by GDAL (size, geotransform, EPSG:32737, data type, no-data 0
as HyP3 delivers them after the clip stage's `-dstnodata 0`), `mosaic_group` / `read_raster` / `read_grid` /
`write_like` with their production defaults (no injected NumPy reader or writer), the module's CLI exactly as
the clip stage calls it (`python -m scripts.mosaic_slices --out OUT SLICE SLICE`), and every output reopened with
GDAL. What is NOT real: the rasters are SYNTHETIC (a phase ramp, constant ancillaries), small (40 × 30 px) and
were never a HyP3 product; the MintPy conda environment that runs this module in production is not used (it
is not installed on the test machine). A failure injected into the writer is the only stand-in.

Without a Python with GDAL these tests FAIL (CI: PE_CI_GUARD=1, or INSAR_REQUIRE_GDAL_TESTS=1); a plain local
run without GDAL skips them, and the CI guard turns that skip into a failure too.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import numpy as np
import pytest

BACKEND = Path(__file__).resolve().parents[1]
DRIVER = Path(__file__).with_name("gdal_mosaic_driver.py")
SHAPE = (40, 30)                                    # rows, cols on the ~80 m clip grid
GT = [500000.0, 80.0, 0.0, 9950000.0, 0.0, -80.0]
EPSG = 32737
OFFSET = 7.5                                        # rad between the separately unwrapped slices
SEAM, OVERLAP = 20, 4                               # slice a holds rows < 24, slice b rows >= 16
GAP = (slice(30, 34), slice(0, 5))                  # no data in either slice


def _gdal_python() -> Path | None:
    p = Path(os.environ.get("INSAR_GDAL_PYTHON", "/usr/bin/python3"))
    if not p.exists():
        return None
    ok = subprocess.run([str(p), "-c", "from osgeo import gdal, gdal_array, osr; import numpy"],
                        capture_output=True, env=_env()).returncode == 0
    return p if ok else None


def _env(**extra) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV")}
    return {**env, **extra}


@pytest.fixture(scope="module")
def gdal_py():
    py = _gdal_python()
    if py is None:
        reason = ("no Python with GDAL bindings for the production mosaic tests (set INSAR_GDAL_PYTHON; default "
                  "/usr/bin/python3 with python3-gdal and numpy)")
        if os.environ.get("PE_CI_GUARD") == "1" or os.environ.get("INSAR_REQUIRE_GDAL_TESTS") == "1":
            pytest.fail(reason + " — required here: a failure, not a skip")
        pytest.skip(reason)
    return py


class Gdal:
    def __init__(self, py: Path, tmp: Path):
        self.py, self.tmp, self.n = py, tmp, 0
        tmp.mkdir(parents=True, exist_ok=True)

    def _spec(self, doc: dict) -> Path:
        self.n += 1
        p = self.tmp / f"spec-{self.n}.json"
        p.write_text(json.dumps(doc))
        return p

    def run(self, cmd: str, doc: dict) -> dict:
        r = subprocess.run([str(self.py), str(DRIVER), str(BACKEND), cmd, str(self._spec(doc))],
                           capture_output=True, text=True, env=_env(), timeout=120)
        assert r.returncode == 0, r.stderr[-3000:]
        return json.loads(r.stdout.strip().splitlines()[-1])

    def item(self, path: Path, arr: np.ndarray, dtype: str, *, gt=GT, epsg=EPSG, nodata=0) -> dict:
        self.n += 1
        npy = self.tmp / f"arr-{self.n}.npy"
        np.save(npy, arr)
        path.parent.mkdir(parents=True, exist_ok=True)
        return {"path": str(path), "npy": str(npy), "geotransform": gt, "epsg": epsg, "dtype": dtype, "nodata": nodata}

    def make(self, path: Path, arr: np.ndarray, dtype: str, **kw) -> Path:
        assert self.run("make", {"items": [self.item(path, arr, dtype, **kw)]})["ok"]
        return path

    def inspect(self, path: Path) -> tuple[dict, np.ndarray]:
        self.n += 1
        npy = self.tmp / f"out-{self.n}.npy"
        meta = self.run("inspect", {"path": str(path), "npy_out": str(npy)})
        assert meta["ok"], meta
        return meta, np.load(npy)

    def cli(self, out: Path, slices: list[Path]) -> subprocess.CompletedProcess:
        """The production entry point, as scripts/clip_to_common_grid._conda_mosaic runs it."""
        return subprocess.run([str(self.py), "-m", "scripts.mosaic_slices", "--out", str(out), *map(str, slices)],
                              cwd=str(BACKEND), capture_output=True, text=True, env=_env(PYTHONPATH=str(BACKEND)),
                              timeout=120)


@pytest.fixture
def gd(gdal_py, tmp_path):
    return Gdal(gdal_py, tmp_path / "work")


def _truth():
    yy, xx = np.mgrid[0:SHAPE[0], 0:SHAPE[1]]
    return yy, (0.3 * yy + 0.1 * xx + 2.0).astype(np.float32)


def make_slices(gd: Gdal, root: Path, *, b_gt=GT, b_epsg=EPSG, b_nodata=0, skip_b=()) -> tuple[Path, Path]:
    """Two clipped slices of one epoch pair with all five HyP3 raster types and a metadata sidecar."""
    rng = np.random.default_rng(11)
    yy, truth = _truth()
    in_a, in_b = yy < SEAM + OVERLAP, yy >= SEAM - OVERLAP
    a_ph = np.where(in_a, truth + rng.normal(0, 0.05, SHAPE), 0).astype(np.float32)
    b_ph = np.where(in_b, truth - OFFSET + rng.normal(0, 0.05, SHAPE), 0).astype(np.float32)
    for arr in (a_ph, b_ph):
        arr[GAP] = 0
    water_a = np.where(in_a, 1, 0).astype(np.uint8)
    water_b = np.where(in_b, 1, 0).astype(np.uint8)
    water_a[18:22, 10:15] = 0             # slice a says water in the overlap …
    water_b[18:20, 10:15] = 1             # … slice b says land for two of those rows
    water_b[20:22, 10:15] = 0             # … and water for the other two (water in both)
    rasters = {
        "a": {"_unw_phase.tif": (a_ph, "Float32"), "_corr.tif": (np.where(in_a, 0.8, 0).astype(np.float32), "Float32"),
              "_dem.tif": (np.where(in_a, 1500.0, 0).astype(np.float32), "Float32"),
              "_inc_map.tif": (np.where(in_a, 0.61, 0).astype(np.float32), "Float32"),
              "_water_mask.tif": (water_a, "Byte")},
        "b": {"_unw_phase.tif": (b_ph, "Float32"), "_corr.tif": (np.where(in_b, 0.6, 0).astype(np.float32), "Float32"),
              "_dem.tif": (np.where(in_b, 1600.0, 0).astype(np.float32), "Float32"),
              "_inc_map.tif": (np.where(in_b, 0.66, 0).astype(np.float32), "Float32"),
              "_water_mask.tif": (water_b, "Byte")},
    }
    dirs, items = [], []
    for key, frame, name in (("a", 1173, "S1AA_20250101T150000_20250113T150000_VVP012_INT80_G_ueF_A001"),
                             ("b", 1178, "S1AA_20250101T150025_20250113T150025_VVP012_INT80_G_ueF_B002")):
        d = root / f"n-A130-25010112-{frame}"
        for suffix, (arr, dtype) in rasters[key].items():
            if key == "b" and suffix in skip_b:
                continue
            items.append(gd.item(d / f"{name}{suffix}", arr, dtype, gt=b_gt if key == "b" else GT,
                                 epsg=b_epsg if key == "b" else EPSG, nodata=b_nodata if key == "b" else 0))
        (d / f"{name}.txt").write_text(f"Reference Granule: {name}\nBaseline: 12.3\n")
        (d / f"{name}.README.md.txt").write_text("readme")
        dirs.append(d)
    assert gd.run("make", {"items": items})["ok"]
    return dirs[0], dirs[1]


def _tree(d: Path) -> dict:
    return {p.name: p.read_bytes() for p in sorted(d.iterdir())}


def _hidden(parent: Path) -> list[str]:
    return sorted(p.name for p in parent.iterdir() if p.name.startswith("."))


def test_the_production_cli_mosaics_real_geotiffs_with_the_documented_semantics(gd, tmp_path):
    s1, s2 = make_slices(gd, tmp_path / "slices")
    out = tmp_path / "clipped" / "n-A130-250101250113-m2"
    r = gd.cli(out, [s1, s2])
    assert r.returncode == 0, r.stderr
    name = "S1AA_20250101T150000_20250113T150000_VVP012_INT80_G_ueF_A001"
    assert sorted(p.name for p in out.iterdir()) == sorted(
        [f"{name}{s}" for s in ("_unw_phase.tif", "_corr.tif", "_dem.tif", "_inc_map.tif", "_water_mask.tif")]
        + [f"{name}.txt", "mosaic.json"])                                     # the FIRST slice's names, no README
    assert (out / f"{name}.txt").read_text().startswith(f"Reference Granule: {name}")
    yy, truth = _truth()
    outs = {}
    for suffix, dtype in (("_unw_phase.tif", "Float32"), ("_corr.tif", "Float32"), ("_dem.tif", "Float32"),
                          ("_inc_map.tif", "Float32"), ("_water_mask.tif", "Byte")):
        meta, arr = gd.inspect(out / f"{name}{suffix}")
        # the grid, CRS, type and no-data of the inputs — reopened with GDAL
        assert meta["size"] == [SHAPE[1], SHAPE[0]] and meta["bands"] == 1
        assert meta["geotransform"] == GT and meta["epsg"] == str(EPSG)
        assert meta["dtype"] == dtype and meta["nodata"] == 0
        assert arr.shape == SHAPE
        outs[suffix] = arr
    ph = outs["_unw_phase.tif"]
    # phase: slice b brought onto slice a's reference — no step across the seam, the gap stays no-data
    assert np.all(ph[GAP] == 0)
    valid = np.ones(SHAPE, bool)
    valid[GAP] = False
    assert np.all(ph[valid] != 0) and float(np.abs(ph[valid] - truth[valid]).max()) < 0.3
    doc = json.loads((out / "mosaic.json").read_text())
    assert abs(doc["slices"][1]["offset_rad"] - OFFSET) < 0.05 and doc["slices"][1]["overlap_px"] == 2 * OVERLAP * SHAPE[1]
    assert doc["verified"] is True and doc["raster_types"] == ["_unw_phase.tif", "_corr.tif", "_dem.tif",
                                                               "_inc_map.tif", "_water_mask.tif"]
    # coherence / DEM / incidence: the first slice that holds a pixel gives it (overlap rows → slice a)
    overlap = (yy >= SEAM - OVERLAP) & (yy < SEAM + OVERLAP)
    for suffix, va, vb in (("_corr.tif", 0.8, 0.6), ("_dem.tif", 1500.0, 1600.0), ("_inc_map.tif", 0.61, 0.66)):
        arr = outs[suffix]
        assert np.all(arr[(yy < SEAM + OVERLAP)] == np.float32(va)), suffix
        assert np.all(arr[(yy >= SEAM + OVERLAP)] == np.float32(vb)), suffix
        assert np.all(arr[overlap] == np.float32(va)), suffix
    # water mask (1 land, 0 water/no-data): land where ANY slice says land
    wm = outs["_water_mask.tif"]
    assert np.all(wm[18:20, 10:15] == 1)                                   # a: water, b: land → land
    assert np.all(wm[20:22, 10:15] == 0)                                   # water in both → 0
    assert np.all(wm[:18, :] == 1) and np.all(wm[24:, :] == 1)
    # identity: every input and output is recorded by size + SHA-256
    assert [s["dir"] for s in doc["inputs"]] == [s1.name, s2.name]
    assert {f["name"] for f in doc["outputs"]} == set(p.name for p in out.iterdir()) - {"mosaic.json"}
    # a second run is a no-op: nothing is rewritten
    before = {p.name: p.stat().st_mtime_ns for p in out.iterdir()}
    r2 = gd.cli(out, [s1, s2])
    assert r2.returncode == 0 and "mosaic up to date" in r2.stdout
    assert {p.name: p.stat().st_mtime_ns for p in out.iterdir()} == before
    assert _hidden(out.parent) == []


def test_a_changed_or_replaced_input_is_not_current_whatever_its_timestamp(gd, tmp_path):
    s1, s2 = make_slices(gd, tmp_path / "slices")
    out = tmp_path / "clipped" / "n-A130-250101250113-m2"
    assert gd.cli(out, [s1, s2]).returncode == 0
    assert gd.run("current", {"slices": [str(s1), str(s2)], "out": str(out)})["current"] is True
    # slice b re-delivered with other values, its old modification time preserved (cp -p, rsync -t, a restore)
    phase_b = next(s2.glob("*_unw_phase.tif"))
    st = phase_b.stat()
    _, arr = gd.inspect(phase_b)
    gd.make(phase_b, np.where(arr != 0, arr + 1.0, 0).astype(np.float32), "Float32")
    os.utime(phase_b, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert phase_b.stat().st_mtime_ns == st.st_mtime_ns
    assert gd.run("current", {"slices": [str(s1), str(s2)], "out": str(out)})["current"] is False
    r = gd.cli(out, [s1, s2])
    assert r.returncode == 0 and "mosaic of 2 slices" in r.stdout          # rebuilt, not "up to date"
    assert abs(json.loads((out / "mosaic.json").read_text())["slices"][1]["offset_rad"] - (OFFSET - 1.0)) < 0.05
    # a different directory of the same name, with OLDER files
    other = tmp_path / "elsewhere" / s2.name
    other.parent.mkdir()
    os.rename(s2, other)
    _a, _b = make_slices(gd, tmp_path / "again")
    os.rename(_b, s2)                                                      # same name, original content
    for p in s2.iterdir():
        os.utime(p, (1, 1))
    assert gd.run("current", {"slices": [str(s1), str(s2)], "out": str(out)})["current"] is False
    # an output altered or removed after the mosaic: not current either
    assert gd.cli(out, [s1, s2]).returncode == 0
    assert gd.run("current", {"slices": [str(s1), str(s2)], "out": str(out)})["current"] is True
    next(out.glob("*_dem.tif")).unlink()
    assert gd.run("current", {"slices": [str(s1), str(s2)], "out": str(out)})["current"] is False


def test_partial_ancillary_inputs_are_refused_and_nothing_is_written(gd, tmp_path):
    s1, s2 = make_slices(gd, tmp_path / "slices", skip_b=("_dem.tif",))
    out = tmp_path / "clipped" / "n-A130-250101250113-m2"
    r = gd.cli(out, [s1, s2])
    assert r.returncode == 1 and "only some slices have a _dem.tif raster" in r.stderr and s2.name in r.stderr
    assert not out.exists() and _hidden(out.parent) == []


@pytest.mark.parametrize("case", ["shifted_one_pixel", "other_crs", "other_nodata"])
def test_slices_off_the_grid_or_off_the_nodata_contract_are_refused(gd, tmp_path, case):
    kw = {"shifted_one_pixel": {"b_gt": [GT[0] + 80.0, *GT[1:]]},
          "other_crs": {"b_epsg": 32736},
          "other_nodata": {"b_nodata": -9999}}[case]
    s1, s2 = make_slices(gd, tmp_path / "slices", **kw)
    out = tmp_path / "clipped" / "n-A130-250101250113-m2"
    r = gd.cli(out, [s1, s2])
    assert r.returncode == 1, r.stdout
    assert ("not on the grid" in r.stderr) if case != "other_nodata" else ("no-data value -9999" in r.stderr)
    assert not out.exists() and _hidden(out.parent) == []


@pytest.mark.parametrize("fail", ["raise_after_first_write", "corrupt_after_write"])
def test_a_failed_output_keeps_the_previous_valid_mosaic_and_leaves_nothing_partial(gd, tmp_path, fail):
    s1, s2 = make_slices(gd, tmp_path / "slices")
    out = tmp_path / "clipped" / "n-A130-250101250113-m2"
    assert gd.cli(out, [s1, s2]).returncode == 0
    previous = _tree(out)
    # new input → a rebuild is due; its output writing fails part way
    phase_b = next(s2.glob("*_unw_phase.tif"))
    _, arr = gd.inspect(phase_b)
    gd.make(phase_b, np.where(arr != 0, arr + 0.5, 0).astype(np.float32), "Float32")
    res = gd.run("mosaic", {"slices": [str(s1), str(s2)], "out": str(out), "fail": fail})
    assert res["ok"] is False
    if fail == "raise_after_first_write":
        assert res["error"] == "OSError" and "No space left" in res["message"]
    else:
        # the truncated raster is caught when it is read back: GDAL cannot read it, or it reads other values
        assert res["error"] == "MosaicRefused" and ("does not read back" in res["message"]
                                                     or "cannot read" in res["message"]), res
    assert _tree(out) == previous                                           # the previous product, byte for byte
    assert _hidden(out.parent) == []                                        # no partial build directory left
    assert gd.run("current", {"slices": [str(s1), str(s2)], "out": str(out)})["current"] is False   # stale, not current
    # the next run builds it
    assert gd.cli(out, [s1, s2]).returncode == 0
    assert gd.run("current", {"slices": [str(s1), str(s2)], "out": str(out)})["current"] is True


def test_an_interrupted_swap_is_recovered_on_the_next_run(gd, tmp_path):
    s1, s2 = make_slices(gd, tmp_path / "slices")
    out = tmp_path / "clipped" / "n-A130-250101250113-m2"
    assert gd.cli(out, [s1, s2]).returncode == 0
    previous = _tree(out)
    # a crash between "move the previous product aside" and "move the new one in", with a half-built directory
    os.rename(out, out.with_name(f".{out.name}.prev-4242-deadbeef"))
    half = out.with_name(f".{out.name}.tmp-4242-deadbeef")
    half.mkdir()
    (half / "partial_unw_phase.tif").write_bytes(b"II*\x00")
    r = gd.cli(out, [s1, s2])
    # the previous product is put back, found current (same inputs) and kept; the half-built one is removed
    assert r.returncode == 0 and "mosaic up to date" in r.stdout, r.stdout + r.stderr
    assert _tree(out) == previous
    assert _hidden(out.parent) == []
    assert gd.run("current", {"slices": [str(s1), str(s2)], "out": str(out)})["current"] is True
