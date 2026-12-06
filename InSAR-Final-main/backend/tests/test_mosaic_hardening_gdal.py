"""The slice mosaic (scripts/mosaic_slices.py) under REAL failures, on REAL GDAL GeoTIFFs (M7 hardening, 2026-12-06).

What is real here: GeoTIFFs written and reopened by GDAL (system Python 3 + GDAL 3.4, INSAR_GDAL_PYTHON); the
production CLI (`python -m scripts.mosaic_slices`) in separate OS processes; process death by SIGKILL sent from this
test to a running build; concurrent builds as separate processes; a write refused by the kernel (RLIMIT_FSIZE, the
process's own file-size limit → EFBIG) and a rename refused by the kernel (the parent directory made read-only,
EACCES); every file-system state inspected on disk afterwards. The only instrumentation is the moment: the driver
(tests/gdal_mosaic_driver.py `cli`) stops a build at a named point so that the SIGKILL lands there, or makes the
directory read-only right after the first rename. Nothing is mocked: no file operation is replaced by a fake.

Not real: the rasters are SYNTHETIC (small phase ramps, constant ancillaries, never a HyP3 product); the MintPy conda
environment is not used; a power loss (as opposed to a process death) is not simulated — what reaches the disk
after one depends on the file system (the module fsyncs the record and both directories).

Requires a Python with GDAL like tests/test_mosaic_gdal.py (a failure, not a skip, under the CI guard).
"""
from __future__ import annotations

import json
import os
import resource
import signal
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest

from tests.test_mosaic_gdal import (BACKEND, DRIVER, EPSG, GT, SHAPE, Gdal, _env, _hidden, _tree,  # noqa: F401
                                    gd, gdal_py, make_slices)

OUT_NAME = "n-A130-250101250113-m2"
NAME_A = "S1AA_20250101T150000_20250113T150000_VVP012_INT80_G_ueF_A001"
NAME_B = "S1AA_20250101T150025_20250113T150025_VVP012_INT80_G_ueF_B002"

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="real-process fault tests need Linux semantics")


# ---- helpers ------------------------------------------------------------------------------------------

def _current(gd: Gdal, out: Path, slices: list[Path], **patch) -> bool:
    doc = {"slices": [str(s) for s in slices], "out": str(out)}
    if patch:
        doc["patch"] = patch
    return gd.run("current", doc)["current"]


def _change_phase(gd: Gdal, slice_dir: Path, delta: float) -> None:
    """Re-deliver a slice's phase with other values (a rebuild becomes due)."""
    p = next(slice_dir.glob("*_unw_phase.tif"))
    _, arr = gd.inspect(p)
    gd.make(p, np.where(arr != 0, arr + delta, 0).astype(np.float32), "Float32")


def _spawn_cli(gd: Gdal, out: Path, slices: list[Path], *, pause: str | None = None, marker: Path | None = None,
               deny_rename_at: str | None = None, preexec=None) -> subprocess.Popen:
    """The production CLI in its own process, optionally stopped at a fault point (driver `cli`)."""
    argv = ["--out", str(out), *map(str, slices)]
    if pause is None and deny_rename_at is None:
        cmd = [str(gd.py), "-m", "scripts.mosaic_slices", *argv]
    else:
        spec = gd._spec({"argv": argv, "pause": pause, "marker": str(marker) if marker else None,
                         "deny_rename_at": deny_rename_at})
        cmd = [str(gd.py), str(DRIVER), str(BACKEND), "cli", str(spec)]
    return subprocess.Popen(cmd, cwd=str(BACKEND), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            env=_env(PYTHONPATH=str(BACKEND)), preexec_fn=preexec)


def _wait_for(path: Path, proc: subprocess.Popen, timeout: float = 120.0) -> None:
    end = time.monotonic() + timeout
    while not path.exists():
        if proc.poll() is not None:
            out, err = proc.communicate()
            pytest.fail(f"the build ended (rc={proc.returncode}) before reaching its fault point:\n{out}\n{err}")
        if time.monotonic() > end:
            proc.kill()
            pytest.fail(f"the build did not reach its fault point within {timeout}s")
        time.sleep(0.02)


def _sigkill(proc: subprocess.Popen) -> None:
    assert proc.poll() is None, "the process must still be running when it is killed"
    os.kill(proc.pid, signal.SIGKILL)
    proc.communicate(timeout=60)
    assert proc.returncode == -signal.SIGKILL


def _built(tmp_path: Path, gd: Gdal):
    s1, s2 = make_slices(gd, tmp_path / "slices")
    out = tmp_path / "clipped" / OUT_NAME
    r = gd.cli(out, [s1, s2])
    assert r.returncode == 0, r.stderr
    return s1, s2, out


# ---- 1. correctness and currentness on real GeoTIFFs ---------------------------------------------------

def test_nan_and_infinities_never_reach_the_product_and_zero_stays_no_data(gd, tmp_path):
    """HyP3's no-data is 0. A non-finite pixel is not a measurement: where no slice holds a valid value the product
    has no-data 0, never NaN or ±inf (MintPy reads a non-zero, non-NaN value as data). Where slice a is non-finite
    and slice b valid, b fills it."""
    s1, s2 = make_slices(gd, tmp_path / "slices")
    ph_a, ph_b = next(s1.glob("*_unw_phase.tif")), next(s2.glob("*_unw_phase.tif"))
    corr_a = next(s1.glob("*_corr.tif"))
    _, a = gd.inspect(ph_a)
    _, b = gd.inspect(ph_b)
    _, ca = gd.inspect(corr_a)
    a, b, ca = a.copy(), b.copy(), ca.copy()
    a[30, 10], a[31, 10], a[32, 10] = np.nan, np.inf, -np.inf       # rows ≥ 24: slice a has no data there …
    b[30, 10], b[31, 10] = 0, 0                                       # … and slice b none for two of them
    a[2, 3], a[3, 3] = np.nan, np.inf                                 # slice a only (rows < 16), b has no data
    a[10, 10] = np.nan                                                # rows < 16 again
    a[18, 7] = np.inf                                                 # overlap: slice b is valid there
    ca[1, 1], ca[2, 2] = np.nan, -np.inf
    gd.make(ph_a, a, "Float32")
    gd.make(ph_b, b, "Float32")
    gd.make(corr_a, ca, "Float32")
    out = tmp_path / "clipped" / OUT_NAME
    r = gd.cli(out, [s1, s2])
    assert r.returncode == 0, r.stderr
    _, ph = gd.inspect(next(out.glob("*_unw_phase.tif")))
    _, corr = gd.inspect(next(out.glob("*_corr.tif")))
    assert np.isfinite(ph).all() and np.isfinite(corr).all()
    assert ph[30, 10] == 0 and ph[31, 10] == 0                       # neither slice: no-data
    assert ph[32, 10] != 0 and np.isfinite(ph[32, 10])               # slice b filled it (shifted onto a)
    assert ph[2, 3] == 0 and ph[3, 3] == 0 and ph[10, 10] == 0
    assert ph[18, 7] != 0                                            # b fills a's non-finite overlap pixel
    assert corr[1, 1] == 0 and corr[2, 2] == 0
    doc = json.loads((out / "mosaic.json").read_text())
    assert doc["slices"][1]["overlap_px"] == 2 * 4 * SHAPE[1] - 1    # the inf pixel is not shared data


def test_a_measured_value_shifted_onto_zero_stays_a_measurement(gd, tmp_path):
    """0 is HyP3's no-data. A slice-b phase that the seam offset moves to exactly 0.0 is a measurement: it is written
    as the smallest positive float32, never as 0 (which every later stage would read as a hole)."""
    s1, s2 = make_slices(gd, tmp_path / "slices")
    yy = np.mgrid[0:SHAPE[0], 0:SHAPE[1]][0]
    a = np.where(yy < 24, 5.0, 0).astype(np.float32)                # exact values: the offset is exactly 3.0
    b = np.where(yy >= 16, 2.0, 0).astype(np.float32)
    b[35, 10] = -3.0                                                  # → 0.0 after the offset
    gd.make(next(s1.glob("*_unw_phase.tif")), a, "Float32")
    gd.make(next(s2.glob("*_unw_phase.tif")), b, "Float32")
    out = tmp_path / "clipped" / OUT_NAME
    r = gd.cli(out, [s1, s2])
    assert r.returncode == 0, r.stderr
    _, ph = gd.inspect(next(out.glob("*_unw_phase.tif")))
    assert json.loads((out / "mosaic.json").read_text())["slices"][1]["offset_rad"] == 3.0
    assert ph[35, 10] == np.finfo(np.float32).tiny and ph[35, 11] == np.float32(5.0)
    assert np.all(ph[yy < 24] == np.float32(5.0))


@pytest.mark.parametrize("case", ["phase_dtype", "corr_dtype", "two_bands"])
def test_a_slice_of_another_pixel_type_or_band_count_is_refused(gd, tmp_path, case):
    """Equal grids are not enough: the slices of one epoch pair carry the same pixel type per raster and one band
    (only band 1 is read — a second band would be dropped silently)."""
    s1, s2 = make_slices(gd, tmp_path / "slices")
    suffix = "_corr.tif" if case == "corr_dtype" else "_unw_phase.tif"
    p = next(s2.glob(f"*{suffix}"))
    _, arr = gd.inspect(p)
    if case == "two_bands":
        assert gd.run("make", {"items": [{**gd.item(p, arr.astype(np.float32), "Float32"), "bands": 2}]})["ok"]
    else:
        gd.make(p, arr.astype(np.float64), "Float64")
    out = tmp_path / "clipped" / OUT_NAME
    r = gd.cli(out, [s1, s2])
    assert r.returncode == 1, r.stdout
    assert ("band" in r.stderr) if case == "two_bands" else ("pixel type" in r.stderr), r.stderr
    assert not out.exists() and _hidden(out.parent) == []


@pytest.mark.parametrize("damage", ["truncated", "empty", "not_a_tiff"])
def test_a_damaged_input_raster_is_refused_and_the_previous_product_kept(gd, tmp_path, damage):
    s1, s2, out = _built(tmp_path, gd)
    previous = _tree(out)
    p = next(s2.glob("*_corr.tif"))
    data = p.read_bytes()
    p.write_bytes({"truncated": data[: len(data) // 2], "empty": b"", "not_a_tiff": b"<html>error</html>"}[damage])
    r = gd.cli(out, [s1, s2])
    assert r.returncode == 1 and "ERROR" in r.stderr, r.stdout + r.stderr
    assert _tree(out) == previous and _hidden(out.parent) == []
    assert _current(gd, out, [s1, s2]) is False                       # stale: never current with a damaged input


def test_a_changed_output_or_record_is_not_current_even_with_size_and_mtime_preserved(gd, tmp_path):
    s1, s2, out = _built(tmp_path, gd)
    # one byte of an output raster flipped in place: same size, same mtime
    dem = next(out.glob("*_dem.tif"))
    st = dem.stat()
    data = bytearray(dem.read_bytes())
    data[-1] ^= 0xFF
    dem.write_bytes(bytes(data))
    os.utime(dem, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert dem.stat().st_size == st.st_size and dem.stat().st_mtime_ns == st.st_mtime_ns
    assert _current(gd, out, [s1, s2]) is False
    r = gd.cli(out, [s1, s2])
    assert r.returncode == 0 and "mosaic of 2 slices" in r.stdout
    assert _current(gd, out, [s1, s2]) is True
    # the record itself: truncated (an incomplete manifest), or edited (offsets, raster types)
    rec = out / "mosaic.json"
    text = rec.read_text()
    rec.write_text(text[: len(text) // 2])
    assert _current(gd, out, [s1, s2]) is False
    assert gd.cli(out, [s1, s2]).returncode == 0 and _current(gd, out, [s1, s2]) is True
    doc = json.loads(rec.read_text())
    doc["slices"][1]["offset_rad"] = 0.0
    rec.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    assert _current(gd, out, [s1, s2]) is False
    assert gd.cli(out, [s1, s2]).returncode == 0 and _current(gd, out, [s1, s2]) is True
    assert json.loads(rec.read_text())["slices"][1]["offset_rad"] != 0.0
    # an extra file dropped into the product is not part of a verified product either
    (out / "stray.tif").write_bytes(b"II*\x00")
    assert _current(gd, out, [s1, s2]) is False


def test_a_sidecar_that_changes_what_gdal_reads_invalidates_the_product(gd, tmp_path):
    """GDAL reads georeferencing and no-data from a `.aux.xml` sidecar too (PAM has priority over the TIFF's own
    geotransform). A sidecar that appears or changes next to an input raster changes the input: not current."""
    s1, s2, out = _built(tmp_path, gd)
    corr_b = next(s2.glob("*_corr.tif"))
    aux = corr_b.with_name(corr_b.name + ".aux.xml")
    aux.write_text("<PAMDataset>\n  <GeoTransform>  5.0008000000000000e+05,  8.0000000000000000e+01,  0.0e+00,  "
                   "9.9500000000000000e+06,  0.0e+00, -8.0000000000000000e+01</GeoTransform>\n</PAMDataset>\n")
    meta, _ = gd.inspect(corr_b)
    assert meta["geotransform"][0] == 500080.0                        # GDAL really reads the sidecar
    assert _current(gd, out, [s1, s2]) is False
    r = gd.cli(out, [s1, s2])
    assert r.returncode == 1 and "not on the grid" in r.stderr          # and the shifted grid is refused
    aux.unlink()
    assert _current(gd, out, [s1, s2]) is True                         # the product of the original inputs
    # the metadata sidecar of a slice (orbit, baseline) is an input as well
    txt = next(p for p in s2.glob("*.txt") if not p.name.endswith(".README.md.txt"))
    st = txt.stat()
    txt.write_text(txt.read_text().replace("12.3", "45.6"))
    os.utime(txt, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert _current(gd, out, [s1, s2]) is False


def test_slice_addition_removal_replacement_and_reordering_make_the_product_stale(gd, tmp_path):
    s1, s2, out = _built(tmp_path, gd)
    assert _current(gd, out, [s1, s2]) is True
    assert _current(gd, out, [s2, s1]) is False                        # reordered
    assert _current(gd, out, [s1]) is False                            # a slice removed
    t1, t2 = make_slices(gd, tmp_path / "third")
    s3 = tmp_path / "slices" / "n-A130-25010112-1183"
    os.rename(t2, s3)
    assert _current(gd, out, [s1, s2, s3]) is False                    # a slice added
    # replaced: another product under the same directory name, timestamps made older
    s2_old = tmp_path / "old-b"
    os.rename(s2, s2_old)
    os.rename(t1, s2)                                                  # slice a's content in slice b's place
    for p in s2.iterdir():
        os.utime(p, (1, 1))
    assert _current(gd, out, [s1, s2]) is False
    # a one-slice "mosaic" is never built: the clip stage clips a single-slice pair directly (no mosaic)
    r = gd.cli(tmp_path / "clipped" / "n-A130-250101250113-m1", [s1])
    assert r.returncode == 1 and "at least two slices" in r.stderr
    assert not (tmp_path / "clipped" / "n-A130-250101250113-m1").exists()


def test_a_new_processing_version_or_threshold_makes_the_product_stale(gd, tmp_path):
    s1, s2, out = _built(tmp_path, gd)
    assert _current(gd, out, [s1, s2]) is True
    assert _current(gd, out, [s1, s2], FORMAT="pe-insar-slice-mosaic/99") is False
    assert _current(gd, out, [s1, s2], MIN_OVERLAP_PX=26) is False
    assert _current(gd, out, [s1, s2], MAX_RESIDUAL_RAD=1.0) is False


# ---- 2. replacement and recovery under real failures ---------------------------------------------------

def _limit_file_size(limit: int):
    def pre():
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)                  # EFBIG instead of a signal
        resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
    return pre


def test_a_write_refused_by_the_kernel_keeps_the_previous_product(gd, tmp_path):
    s1, s2, out = _built(tmp_path, gd)
    previous = _tree(out)
    _change_phase(gd, s2, 0.5)
    p = _spawn_cli(gd, out, [s1, s2], preexec=_limit_file_size(2048))   # a raster is ~5 KB: its write fails
    so, se = p.communicate(timeout=120)
    assert p.returncode == 1, so + se
    assert _tree(out) == previous and _hidden(out.parent) == []
    assert _current(gd, out, [s1, s2]) is False
    r = gd.cli(out, [s1, s2])                                          # the limit lifted: built
    assert r.returncode == 0 and "mosaic of 2 slices" in r.stdout and _current(gd, out, [s1, s2]) is True


@pytest.mark.parametrize("point", ["written", "aside", "swapped"])
def test_sigkill_of_a_real_build_is_recovered_by_the_next_run(gd, tmp_path, point):
    s1, s2, out = _built(tmp_path, gd)
    previous = _tree(out)
    _change_phase(gd, s2, 0.5)
    marker = tmp_path / f"at-{point}"
    p = _spawn_cli(gd, out, [s1, s2], pause=point, marker=marker)
    _wait_for(marker, p)
    _sigkill(p)
    hidden = _hidden(out.parent)
    if point == "written":
        assert _tree(out) == previous                                  # untouched while the new one was built
        assert any(".tmp-" in h for h in hidden)
        assert _current(gd, out, [s1, s2]) is False                    # stale, never presented as current
    elif point == "aside":
        assert not out.exists() and any(".prev-" in h for h in hidden)
        gd.run("recover", {"out": str(out)})                           # recovery alone restores it, byte for byte
        assert _tree(out) == previous and _hidden(out.parent) == []
        assert _current(gd, out, [s1, s2]) is False
    else:
        assert _current(gd, out, [s1, s2]) is True                     # the new product is complete and verified
        assert any(".prev-" in h for h in hidden)
    r = gd.cli(out, [s1, s2])
    assert r.returncode == 0, r.stderr
    assert _current(gd, out, [s1, s2]) is True
    assert _hidden(out.parent) == []                                   # no build, previous or lock artefact left
    if point == "swapped":
        assert "mosaic up to date" in r.stdout


def test_a_rename_refused_by_the_kernel_keeps_the_previous_product_recoverable(gd, tmp_path):
    if os.geteuid() == 0:
        pytest.fail("run as an ordinary user: root ignores the directory mode this test relies on")
    s1, s2, out = _built(tmp_path, gd)
    previous = _tree(out)
    _change_phase(gd, s2, 0.5)
    p = _spawn_cli(gd, out, [s1, s2], deny_rename_at="aside")
    so, se = p.communicate(timeout=120)
    os.chmod(out.parent, 0o755)
    assert p.returncode == 1 and "Permission denied" in se, so + se
    # both the swap-in and the put-back were refused: the previous product sits intact beside the path
    assert not out.exists()
    prev = [out.parent / h for h in _hidden(out.parent) if ".prev-" in h]
    assert len(prev) == 1 and _tree(prev[0]) == previous
    r = gd.cli(out, [s1, s2])                                          # recover, then rebuild
    assert r.returncode == 0 and "mosaic of 2 slices" in r.stdout, r.stderr
    assert _current(gd, out, [s1, s2]) is True and _hidden(out.parent) == []


def test_a_second_build_waits_for_the_first_and_never_destroys_its_work(gd, tmp_path):
    """Two processes building the same product: the second waits on the product lock (it does not "recover" the
    first one's build directory from under it). When the first is killed, its lock dies with it (flock), and the
    second completes."""
    s1, s2, out = _built(tmp_path, gd)
    _change_phase(gd, s2, 0.5)
    marker = tmp_path / "a-written"
    a = _spawn_cli(gd, out, [s1, s2], pause="written", marker=marker)
    _wait_for(marker, a)
    a_build = [out.parent / h for h in _hidden(out.parent) if ".tmp-" in h]
    assert len(a_build) == 1
    a_files = sorted(p.name for p in a_build[0].iterdir())
    b = _spawn_cli(gd, out, [s1, s2])
    try:
        time.sleep(3.0)
        assert b.poll() is None, "the second build did not wait for the first: " + "".join(b.communicate())
        assert a_build[0].is_dir() and sorted(p.name for p in a_build[0].iterdir()) == a_files
    finally:
        _sigkill(a)
    so, se = b.communicate(timeout=120)
    assert b.returncode == 0 and "mosaic of 2 slices" in so, so + se
    assert _current(gd, out, [s1, s2]) is True and _hidden(out.parent) == []


def test_concurrent_builds_of_one_product_build_it_once(gd, tmp_path):
    s1, s2 = make_slices(gd, tmp_path / "slices")
    out = tmp_path / "clipped" / OUT_NAME
    procs = [_spawn_cli(gd, out, [s1, s2]) for _ in range(4)]
    results = [p.communicate(timeout=180) for p in procs]
    assert [p.returncode for p in procs] == [0, 0, 0, 0], results
    built = [so for so, _ in results if "mosaic of 2 slices" in so]
    assert len(built) == 1 and sum("mosaic up to date" in so for so, _ in results) == 3, results
    assert _current(gd, out, [s1, s2]) is True and _hidden(out.parent) == []


def test_a_stale_lock_file_left_by_a_dead_process_does_not_block(gd, tmp_path):
    s1, s2 = make_slices(gd, tmp_path / "slices")
    out = tmp_path / "clipped" / OUT_NAME
    out.parent.mkdir(parents=True)
    (out.parent / f".{OUT_NAME}.lock").write_text("pid 4242 (dead)\n")
    r = gd.cli(out, [s1, s2])
    assert r.returncode == 0, r.stderr
    assert _current(gd, out, [s1, s2]) is True and _hidden(out.parent) == []


@pytest.mark.parametrize("kind", ["symlink_to_dir", "dangling_symlink", "regular_file", "foreign_directory",
                                  "symlinked_lock"])
def test_an_unexpected_destination_is_refused_and_left_untouched(gd, tmp_path, kind):
    s1, s2 = make_slices(gd, tmp_path / "slices")
    out = tmp_path / "clipped" / OUT_NAME
    out.parent.mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "keep.txt").write_text("not a mosaic")
    victim = tmp_path / "victim.txt"
    victim.write_text("do not touch")
    if kind == "symlink_to_dir":
        out.symlink_to(elsewhere, target_is_directory=True)
    elif kind == "dangling_symlink":
        out.symlink_to(tmp_path / "nowhere")
    elif kind == "regular_file":
        out.write_text("a file, not a product directory")
    elif kind == "foreign_directory":
        out.mkdir()
        (out / "notes.txt").write_text("somebody's work, no mosaic record")
    else:
        (out.parent / f".{OUT_NAME}.lock").symlink_to(victim)
    before_parent = sorted(p.name for p in out.parent.iterdir())
    before_out = (os.readlink(out) if out.is_symlink() else
                  (_tree(out) if out.is_dir() else (out.read_bytes() if out.exists() else None)))
    r = gd.cli(out, [s1, s2])
    assert r.returncode == 1 and "ERROR" in r.stderr, r.stdout + r.stderr
    assert sorted(p.name for p in out.parent.iterdir()) == before_parent
    after_out = (os.readlink(out) if out.is_symlink() else
                 (_tree(out) if out.is_dir() else (out.read_bytes() if out.exists() else None)))
    assert after_out == before_out
    assert _tree(elsewhere) == {"keep.txt": b"not a mosaic"} and victim.read_text() == "do not touch"


def test_leftovers_in_the_products_namespace_are_cleaned_without_following_links(gd, tmp_path):
    """Build and previous directories of a crashed run are removed; an entry of that name that is a symbolic link
    or a file is removed as an entry — its target is never followed or emptied."""
    s1, s2, out = _built(tmp_path, gd)
    target = tmp_path / "precious"
    target.mkdir()
    (target / "data.bin").write_bytes(b"\x01" * 10)
    (out.parent / f".{OUT_NAME}.tmp-1-aa").symlink_to(target, target_is_directory=True)
    (out.parent / f".{OUT_NAME}.prev-1-bb").symlink_to(target, target_is_directory=True)
    (out.parent / f".{OUT_NAME}.tmp-2-cc").write_text("junk")
    half = out.parent / f".{OUT_NAME}.tmp-3-dd"
    half.mkdir()
    (half / "x_unw_phase.tif").write_bytes(b"II*\x00")
    r = gd.cli(out, [s1, s2])
    assert r.returncode == 0 and "mosaic up to date" in r.stdout, r.stderr
    assert _hidden(out.parent) == []
    assert (target / "data.bin").read_bytes() == b"\x01" * 10
