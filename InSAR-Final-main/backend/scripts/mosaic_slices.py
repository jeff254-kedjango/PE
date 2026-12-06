"""Mosaic the along-track slices of ONE epoch pair of one county tile (M7; Nakuru ascending 130).

A pass can deliver two scenes over a tile that lies on a slice seam. HyP3 InSAR_GAMMA makes one
interferogram per scene pair, so such an epoch pair arrives as one product PER SLICE
(scripts/hyp3_pipeline.plan_slice_pairs). The clip stage (scripts/clip_to_common_grid.py) first warps
every slice onto the tile's common grid — after that the slices are arrays of identical shape — and
then calls this module, which writes ONE product directory per epoch pair, the unit MintPy loads.

    python -m scripts.mosaic_slices --out OUT_DIR SLICE_DIR SLICE_DIR [SLICE_DIR …]

What is merged, and how
  * unwrapped phase: each slice was unwrapped on its own, against its own reference, so two slices
    differ by an unknown constant. It is estimated as the MEDIAN difference over the pixels both
    slices hold (the seam strip), applied to the later slice, and the gaps of the first slice are
    then filled from it. The mosaic is REFUSED — nothing is written — when the slices share fewer
    than MIN_OVERLAP_PX valid pixels, or when their difference in the shared strip is not a constant
    (robust spread above MAX_RESIDUAL_RAD: an unwrapping error or a mis-registration). A guessed
    offset would put a step through the tile, and every building beyond it would move by it.
  * coherence, DEM, incidence, water mask: the same quantity in every slice — the first slice that
    holds a pixel gives it (for the 0/1 water mask this is "land where any slice says land").
  * the HyP3 metadata sidecar and the file names are the FIRST slice's (the slices of one pass share
    the orbit and differ by seconds); `mosaic.json` in the output records every slice, the offsets
    and the overlap statistics.

HyP3 no-data is 0 in every raster type (scripts/clip_to_common_grid.py warps with -dstnodata 0).

A non-finite pixel (NaN, ±inf) is not a measurement: it never fills a gap, never counts as shared seam data, and
where no slice holds a valid value the product has no-data 0 — never NaN or ±inf (/3; a /2 product may hold them).

Currentness and replacement
  * `is_current` compares CONTENT: mosaic.json records the size and SHA-256 of every file of every slice directory
    (rasters, the metadata sidecar, and the GDAL sidecars `*.aux.xml` / world files that change what GDAL reads —
    PAM georeferencing has priority over the TIFF's own) in order, and of every output; the processing version
    (FORMAT), the thresholds and the method; and a digest of the record itself. A re-delivered slice with its old
    mtime, another directory of the same name, an output or a record changed after the mosaic, another threshold
    in a later code version: not current. Cost: SHA-256 at ~270 MB/s measured on the development machine; a
    clipped slice is small (docs/DATASETS.md "Slice mosaics").
  * One build per product at a time: an exclusive flock on `.<name>.lock` beside the product (the kernel releases
    it when the holder dies, so a lock file left by a killed process never blocks; the file is removed on release).
    A second process waits, then finds the product current. `recover` runs only under the lock, so it never
    removes another live build's directory.
  * The product is built in a hidden sibling directory, every raster is read back and compared, the inputs are
    re-checked, and only then is it swapped in by two renames on one filesystem; a failure at any point leaves
    the previous product (stale, never current) and no partial one. `recover` completes an interrupted swap.
  * The destination must be absent, or a real directory that is empty or holds a mosaic record: a symbolic link,
    a file or a directory this module did not write is refused and left untouched. Leftovers in the product's
    hidden namespace are removed as entries (a link there is unlinked, never followed).
  * With GDAL, every raster of every slice must be on the first phase raster's grid (size, geotransform,
    CRS), have ONE band, the pixel type of the same raster of the first slice, and no-data 0 or none — equal
    array shapes alone do not make one grid.

Verification state: the arithmetic, the refusals, currentness and replacement are tested on synthetic arrays
(tests/test_multi_slice_acquisition.py, tests/test_mosaic_currentness.py) and the production GDAL path on
synthetic GeoTIFFs created and reopened with GDAL (tests/test_mosaic_gdal.py; tests/test_mosaic_hardening_gdal.py:
real processes killed with SIGKILL mid-build and mid-swap, concurrent builds, kernel-refused writes and renames,
non-finite values, pixel types, sidecars, destinations — system GDAL 3.4, not the MintPy conda environment). Mosaicking REAL per-slice HyP3 products — whether a constant offset over the seam strip is
adequate, whether the strip is wide and coherent enough — was NOT RUN (docs/REAL_DATA_CHECKS.md).

Needs numpy; reading and writing GeoTIFFs needs GDAL's Python bindings (`osgeo`), which the MintPy
conda env has — the clip stage runs this module there. Exit status: 0 written (or already current),
1 refused / failed (nothing written), 2 usage error.
"""
from __future__ import annotations

import argparse
import contextlib
import errno
import fcntl
import hashlib
import json
import os
import secrets
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

# /2: content identity of inputs and outputs. /3: every file of a slice directory is an input (GDAL sidecars), no
# non-finite value in a product, thresholds + method + a record digest in the identity. An older mosaic is rebuilt.
FORMAT = "pe-insar-slice-mosaic/3"
METHOD = "median phase offset over the shared valid pixels; first valid slice elsewhere; non-finite → no-data 0"
LOCK_TIMEOUT_S = float(os.environ.get("INSAR_MOSAIC_LOCK_TIMEOUT_S", "3600"))
MOSAIC_FILE = "mosaic.json"
# Fewer shared valid pixels than this (on the ~80 m clip grid) and the offset is not estimated.
MIN_OVERLAP_PX = 25
# Robust spread (1.4826 · MAD) of the slice difference over the shared pixels, in radians. A constant
# offset leaves interferometric noise only; half a cycle of spread means the slices disagree.
MAX_RESIDUAL_RAD = float(np.pi / 2)
PHASE_SUFFIX = "_unw_phase.tif"
FILL_SUFFIXES = ("_corr.tif", "_dem.tif", "_inc_map.tif", "_water_mask.tif")
REQUIRED_SUFFIXES = (PHASE_SUFFIX, "_corr.tif")


class MosaicRefused(RuntimeError):
    """The slices cannot be merged into one defensible product (nothing was written)."""


def _valid(a: np.ndarray) -> np.ndarray:
    return np.isfinite(a) & (a != 0)


def _no_data_where_invalid(out: np.ndarray) -> np.ndarray:
    """NaN / ±inf are not measurements: written as HyP3's no-data 0 (MintPy reads ±inf as data)."""
    if np.issubdtype(out.dtype, np.floating):
        out[~np.isfinite(out)] = 0
    return out


def merge_fill(arrays: list[np.ndarray]) -> np.ndarray:
    """First-valid-wins merge of same-shape arrays (no-data 0; a non-finite value is no-data)."""
    if not arrays:
        raise MosaicRefused("nothing to merge")
    out = np.array(arrays[0], copy=True)
    for a in arrays[1:]:
        if a.shape != out.shape:
            raise MosaicRefused(f"slices are not on one grid: {out.shape} against {a.shape}")
        take = ~_valid(out) & _valid(a)
        out[take] = a[take]
    return _no_data_where_invalid(out)


def merge_phase(arrays: list[np.ndarray], *, min_overlap_px: int = MIN_OVERLAP_PX,
                max_residual_rad: float = MAX_RESIDUAL_RAD) -> tuple[np.ndarray, list[dict]]:
    """Unwrapped-phase mosaic: each further slice is shifted by the median difference to the mosaic so
    far over their shared valid pixels, then fills the mosaic's gaps. Returns (mosaic, one record per
    slice: offset_rad, overlap_px, residual_spread_rad, filled_px). Raises MosaicRefused instead of
    guessing (module docstring)."""
    if not arrays:
        raise MosaicRefused("nothing to merge")
    out = np.array(arrays[0], dtype=np.float64, copy=True)
    records = [{"offset_rad": 0.0, "overlap_px": None, "residual_spread_rad": None, "filled_px": int(_valid(out).sum())}]
    for i, a in enumerate(arrays[1:], start=2):
        if a.shape != out.shape:
            raise MosaicRefused(f"slices are not on one grid: {out.shape} against {a.shape}")
        a = np.asarray(a, dtype=np.float64)
        both = _valid(out) & _valid(a)
        n = int(both.sum())
        if n < min_overlap_px:
            raise MosaicRefused(
                f"slice {i} shares {n} valid pixel(s) with the slices before it (at least {min_overlap_px} are "
                "needed): the phase offset between separately unwrapped slices cannot be estimated")
        diff = out[both] - a[both]
        offset = float(np.median(diff))
        spread = float(1.4826 * np.median(np.abs(diff - offset)))
        if not np.isfinite(offset) or spread > max_residual_rad:
            raise MosaicRefused(
                f"slice {i} does not differ from the slices before it by a constant over the shared pixels "
                f"(robust spread {spread:.2f} rad, limit {max_residual_rad:.2f}): an unwrapping error or a "
                "mis-registration — not mosaicked")
        take = ~_valid(out) & _valid(a)
        shifted = a[take] + offset
        # 0 is no-data: a shifted value that lands exactly on it would be read as a hole downstream
        shifted[shifted == 0] = np.finfo(np.float32).tiny
        out[take] = shifted
        records.append({"offset_rad": round(offset, 6), "overlap_px": n, "residual_spread_rad": round(spread, 6),
                        "filled_px": int(take.sum())})
    return _no_data_where_invalid(out), records


# ---- GeoTIFF reading and writing (GDAL) ---------------------------------------------------------------

def _gdal():
    from osgeo import gdal
    return gdal


def read_raster(path: Path) -> np.ndarray:
    """Band 1 of a slice raster. Refused unless its no-data is HyP3's 0 (or unset): a slice whose holes
    are another value would have them read as data, and the merge would fill nothing and offset garbage."""
    ds = _gdal().Open(str(path))
    if ds is None:
        raise MosaicRefused(f"cannot open {path}")
    band = ds.GetRasterBand(1)
    nodata = band.GetNoDataValue()
    if nodata is not None and nodata != 0:
        raise MosaicRefused(f"{Path(path).name}: no-data value {nodata!r}; the slice contract is HyP3's 0")
    arr = band.ReadAsArray()
    if arr is None:
        raise MosaicRefused(f"cannot read {path}")
    return arr


def read_grid(path: Path) -> dict:
    """The georeferencing of a raster: size, geotransform, CRS (as PROJ string, so equal CRSs written
    differently compare equal), band count and the pixel type of band 1."""
    from osgeo import osr
    ds = _gdal().Open(str(path))
    if ds is None:
        raise MosaicRefused(f"cannot open {path}")
    srs = osr.SpatialReference()
    wkt = ds.GetProjection()
    crs = None
    if wkt and srs.ImportFromWkt(wkt) == 0:
        crs = srs.ExportToProj4().strip()
    band = ds.GetRasterBand(1) if ds.RasterCount else None
    return {"size": [ds.RasterXSize, ds.RasterYSize], "geotransform": [float(v) for v in ds.GetGeoTransform()],
            "crs": crs, "bands": ds.RasterCount,
            "dtype": _gdal().GetDataTypeName(band.DataType) if band is not None else None}


def _same_grid(a: dict, b: dict) -> bool:
    if a["size"] != b["size"] or a["crs"] != b["crs"] or a["crs"] is None:
        return False
    # an eighth of a pixel: the slices were warped onto ONE grid; anything more is another grid
    px = max(abs(a["geotransform"][1]), abs(a["geotransform"][5])) or 1.0
    return all(abs(x - y) <= px / 8 for x, y in zip(a["geotransform"], b["geotransform"]))


def write_like(template: Path, out: Path, array: np.ndarray) -> None:
    """`array` as a GeoTIFF with the grid, projection and data type of `template`, no-data 0. Raises
    OSError when GDAL cannot create or write the file (GDAL reports most failures as a return value)."""
    gdal = _gdal()
    from osgeo import gdal_array
    src = gdal.Open(str(template))
    if src is None:
        raise MosaicRefused(f"cannot open {template}")
    band = src.GetRasterBand(1)
    if (src.RasterYSize, src.RasterXSize) != tuple(array.shape):
        raise MosaicRefused(f"{template.name}: grid {src.RasterYSize}x{src.RasterXSize} against {array.shape}")
    dst = gdal.GetDriverByName("GTiff").Create(str(out), src.RasterXSize, src.RasterYSize, 1, band.DataType)
    if dst is None:
        raise OSError(f"GDAL could not create {out}: {gdal.GetLastErrorMsg()}")
    try:
        if dst.SetGeoTransform(src.GetGeoTransform()) != 0 or dst.SetProjection(src.GetProjection()) != 0:
            raise OSError(f"GDAL could not georeference {out}: {gdal.GetLastErrorMsg()}")
        ob = dst.GetRasterBand(1)
        ob.SetNoDataValue(0)
        data = np.asarray(array).astype(gdal_array.GDALTypeCodeToNumericTypeCode(band.DataType), copy=False)
        if ob.WriteArray(data) != 0:
            raise OSError(f"GDAL could not write {out}: {gdal.GetLastErrorMsg()}")
        ob.FlushCache()
        dst.FlushCache()
    finally:
        dst = None  # noqa: F841 — closes (and finishes writing) the dataset


def _one(slice_dir: Path, suffix: str):
    hits = sorted(Path(slice_dir).glob(f"*{suffix}"))
    return hits[0] if hits else None


def _meta_txt(slice_dir: Path):
    return next((p for p in sorted(Path(slice_dir).glob("*.txt")) if not p.name.endswith(".README.md.txt")), None)


# ---- identity of inputs and outputs ---------------------------------------------------------------------
# Currentness is decided by CONTENT, not by modification times or directory names: a slice re-downloaded or
# re-clipped with its old mtime preserved (cp -p, rsync -t, an archive restore), or another directory of the
# same name, is a different input. SHA-256 of every input raster and of the metadata sidecar: measured at
# ~270 MB/s on the development machine (docs/DATASETS.md "Slice mosaics"); a clipped slice of a 5 km county
# tile is well under 1 MB per raster, so the check costs milliseconds per epoch pair.

def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _file_record(path: Path) -> dict:
    return {"name": path.name, "bytes": path.stat().st_size, "sha256": _sha256(path)}


def input_identity(slice_dirs: list[Path]) -> list[dict]:
    """Per slice, in the given (along-track) order: its directory name and the size + SHA-256 of EVERY file it
    holds — the rasters, the metadata sidecar, and any GDAL sidecar (`<raster>.aux.xml`, a world file, an overview),
    which changes what GDAL reads from a raster whose own bytes did not change."""
    out = []
    for d in slice_dirs:
        d = Path(d)
        files = sorted(p for p in d.iterdir() if p.is_file())
        out.append({"dir": d.name, "files": [_file_record(p) for p in files]})
    return out


def _thresholds() -> dict:
    return {"min_overlap_px": MIN_OVERLAP_PX, "max_residual_rad": round(float(MAX_RESIDUAL_RAD), 6)}


def _doc_digest(doc: dict) -> str:
    body = {k: v for k, v in doc.items() if k != "record_sha256"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _output_identity(out_dir: Path) -> list[dict]:
    return [_file_record(p) for p in sorted(Path(out_dir).iterdir()) if p.name != MOSAIC_FILE]


def is_current(out_dir: Path, slice_dirs: list[Path]) -> bool:
    """True only when `out_dir` is a complete, verified mosaic of exactly these slices, in this order, with
    byte-identical inputs (size + SHA-256) and byte-identical outputs, made by this processing version with
    these thresholds. Anything else — another format, a changed or replaced input whatever its mtime, a missing,
    extra or altered output, an edited record — is not current."""
    out_dir = Path(out_dir)
    if out_dir.is_symlink() or not out_dir.is_dir():
        return False
    try:
        doc = json.loads((out_dir / MOSAIC_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(doc, dict) or doc.get("format") != FORMAT or doc.get("verified") is not True:
        return False
    if doc.get("record_sha256") != _doc_digest(doc):                   # the record was edited or is incomplete
        return False
    if doc.get("thresholds") != _thresholds() or doc.get("method") != METHOD:
        return False                                                    # made with other processing parameters
    if [s.get("dir") for s in doc.get("slices", [])] != [Path(d).name for d in slice_dirs]:
        return False
    try:
        return doc.get("inputs") == input_identity(slice_dirs) and doc.get("outputs") == _output_identity(out_dir)
    except OSError:
        return False


# ---- building aside, verifying and swapping in ----------------------------------------------------------

def _siblings(out_dir: Path, kind: str) -> list[Path]:
    return sorted(out_dir.parent.glob(f".{out_dir.name}.{kind}-*")) if out_dir.parent.is_dir() else []


def _real_dir(p: Path) -> bool:
    return p.is_dir() and not p.is_symlink()


def _remove_entry(p: Path) -> None:
    """Remove `p` itself: a directory tree, or a file / symbolic link as an entry (a link is never followed)."""
    if _real_dir(p):
        shutil.rmtree(p, ignore_errors=True)
    else:
        try:
            p.unlink()
        except OSError:
            pass


def check_destination(out_dir: Path) -> None:
    """Refuse a destination this module must not replace: a symbolic link (dangling or not), anything that is not
    a directory, or a directory that holds neither nothing nor a mosaic record (another tool's or a person's)."""
    out_dir = Path(out_dir)
    if out_dir.is_symlink():
        raise MosaicRefused(f"{out_dir} is a symbolic link: a mosaic product is a real directory — not replaced")
    if not out_dir.exists():
        return
    if not out_dir.is_dir():
        raise MosaicRefused(f"{out_dir} exists and is not a directory — not replaced")
    entries = list(out_dir.iterdir())
    if entries and not (out_dir / MOSAIC_FILE).is_file():
        raise MosaicRefused(f"{out_dir} holds files but no {MOSAIC_FILE}: not a mosaic product of this module — "
                            "not replaced (move it away if it is no longer needed)")


@contextlib.contextmanager
def product_lock(out_dir: Path, *, timeout_s: float | None = None):
    """Exclusive build lock of ONE product: flock on `.<name>.lock` beside it. flock is released by the kernel when
    the holder exits or is killed, so a lock FILE left by a dead process never blocks. The file is removed on
    release; a waiter that acquired the lock on a file that was removed meanwhile retries on the new one. A lock
    path that is a symbolic link is refused (O_NOFOLLOW). Re-entrant within one process."""
    out_dir = Path(out_dir).absolute()
    key = str(out_dir)
    if key in _HELD:
        yield
        return
    path = out_dir.with_name(f".{out_dir.name}.lock")
    deadline = time.monotonic() + (LOCK_TIMEOUT_S if timeout_s is None else timeout_s)
    while True:
        try:
            fd = os.open(str(path), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
        except OSError as e:
            if e.errno == errno.ELOOP:
                raise MosaicRefused(f"{path} is a symbolic link: not used as the product lock") from e
            raise
        try:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > deadline:
                        raise MosaicRefused(f"{out_dir.name}: another build of this product holds {path.name} "
                                            "(still running after the lock timeout)") from None
                    time.sleep(0.05)
            try:
                same = os.fstat(fd).st_ino == os.lstat(path).st_ino
            except FileNotFoundError:
                same = False
        except BaseException:
            os.close(fd)
            raise
        if same:
            break
        os.close(fd)                                    # the holder removed the file while we waited: retry
    _HELD.add(key)
    try:
        yield
    finally:
        _HELD.discard(key)
        try:
            path.unlink()                               # under the lock: nobody else holds this inode
        except OSError:
            pass
        os.close(fd)


_HELD: set[str] = set()


def recover(out_dir: Path) -> None:
    """Finish or undo a swap that was interrupted (a crash between the two renames of `_swap_in`): when the
    product directory is missing and a previous one was moved aside, the previous one is put back; leftover
    build and previous entries are removed (a link or file of such a name as an entry, never followed). They are
    hidden (leading dot), so neither MintPy's load glob nor the reproject stage reads them in the meantime. Runs
    under the product lock: another live build's directory is never removed."""
    out_dir = Path(out_dir)
    with product_lock(out_dir):
        prev = _siblings(out_dir, "prev")
        real_prev = [p for p in prev if _real_dir(p)]
        if not out_dir.exists() and not out_dir.is_symlink() and real_prev:
            os.rename(real_prev[-1], out_dir)
            prev = [p for p in prev if p != real_prev[-1]]
        for d in prev + _siblings(out_dir, "tmp"):
            _remove_entry(d)


def _swap_in(tmp: Path, out_dir: Path) -> None:
    """Replace `out_dir` by the finished `tmp` (same parent → same filesystem → atomic renames). The previous
    product is moved aside first and removed only after the new one is in place; if the second rename fails
    the previous product is put back."""
    prev = out_dir.with_name(f".{out_dir.name}.prev-{os.getpid()}-{secrets.token_hex(4)}")
    had_previous = out_dir.exists()
    if had_previous:
        os.rename(out_dir, prev)
    try:
        os.rename(tmp, out_dir)
    except BaseException:
        if had_previous and not out_dir.exists():
            os.rename(prev, out_dir)
        raise
    if had_previous:
        _remove_entry(prev)


def _fsync_dir(d: Path) -> None:
    try:
        fd = os.open(str(d), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def mosaic_group(slice_dirs: list[Path], out_dir: Path, *, read=read_raster, write=write_like, grid=None) -> dict:
    """Merge the clipped slices of one epoch pair into `out_dir`. The product is built in a hidden sibling
    directory (same filesystem), every raster is read back and compared with what was meant to be written,
    the inputs are checked not to have changed meanwhile, and only then is it swapped in (`_swap_in`): a
    refused, failed or interrupted mosaic leaves the previous valid product — or nothing — never a partial
    one, and never one that `is_current` accepts. Returns the record written to mosaic.json.

    `read` / `write` are injectable (tests without GDAL). `grid(path)` returns the georeferencing of a raster
    (`read_grid`); with the production reader it defaults to GDAL and every raster of every slice must be on
    the first phase raster's grid — the arrays alone would merge two grids of equal shape."""
    slice_dirs = [Path(d) for d in slice_dirs]
    out_dir = Path(out_dir)
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    with product_lock(out_dir):
        return _mosaic_group_locked(slice_dirs, out_dir, read=read, write=write, grid=grid)


def _mosaic_group_locked(slice_dirs: list[Path], out_dir: Path, *, read, write, grid) -> dict:
    if grid is None and read is read_raster:
        grid = read_grid
    if len(slice_dirs) < 2:
        raise MosaicRefused("a mosaic needs at least two slices")
    if len({d.resolve() for d in slice_dirs}) != len(slice_dirs):
        raise MosaicRefused("a slice is listed twice")
    for d in slice_dirs:
        lacking = [s for s in REQUIRED_SUFFIXES if _one(d, s) is None]
        if lacking or _meta_txt(d) is None:
            raise MosaicRefused(f"slice {d.name} is incomplete (no {lacking or ['metadata .txt']}): not mosaicked")
    check_destination(out_dir)
    recover(out_dir)
    check_destination(out_dir)
    inputs = input_identity(slice_dirs)
    tmp = out_dir.with_name(f".{out_dir.name}.tmp-{os.getpid()}-{secrets.token_hex(4)}")
    tmp.mkdir()
    try:
        first = slice_dirs[0]
        phase_files = [_one(d, PHASE_SUFFIX) for d in slice_dirs]
        plan = [(PHASE_SUFFIX, phase_files)]
        for suffix in FILL_SUFFIXES:
            files = [_one(d, suffix) for d in slice_dirs]
            if all(f is None for f in files):
                continue                                    # no slice has this type (as in the single-slice clip)
            if any(f is None for f in files):
                lacking = [d.name for d, f in zip(slice_dirs, files) if f is None]
                raise MosaicRefused(f"only some slices have a {suffix} raster (missing in {lacking}): the slices of "
                                    "one epoch pair must carry the same raster types — not mosaicked")
            plan.append((suffix, files))
        if grid is not None:
            ref = grid(phase_files[0])
            for suffix, files in plan:
                first_type = None
                for f in files:
                    g = grid(f)
                    if g.get("bands", 1) != 1:
                        raise MosaicRefused(f"{f.parent.name}/{f.name} has {g.get('bands')} bands (one band per raster "
                                            "is the slice contract; only band 1 would be read): not mosaicked")
                    first_type = first_type or g.get("dtype")
                    if g.get("dtype") != first_type:
                        raise MosaicRefused(f"{f.parent.name}/{f.name} has pixel type {g.get('dtype')}, the same "
                                            f"raster of {files[0].parent.name} {first_type}: not mosaicked")
                    if not _same_grid(ref, g):
                        raise MosaicRefused(f"{f.parent.name}/{f.name} is not on the grid of {phase_files[0].name} "
                                            f"({g['size']} {g['geotransform']} {g['crs']} against {ref['size']} "
                                            f"{ref['geotransform']} {ref['crs']}): not mosaicked")
        written: dict[str, np.ndarray] = {}
        merged, records = merge_phase([read(p) for p in phase_files])
        written[phase_files[0].name] = merged
        types = [PHASE_SUFFIX]
        for suffix, files in plan[1:]:
            written[files[0].name] = merge_fill([read(f) for f in files])
            types.append(suffix)
        for suffix, files in plan:
            write(files[0], tmp / files[0].name, written[files[0].name])
        # verify: every raster reads back as what was meant (in the stored data type) and on the input grid
        for name, arr in written.items():
            got = np.asarray(read(tmp / name))
            want = np.asarray(arr).astype(got.dtype, copy=False)
            if got.shape != want.shape or not np.array_equal(got, want, equal_nan=np.issubdtype(got.dtype, np.floating)):
                raise MosaicRefused(f"{name}: the written raster does not read back as the mosaic (write failed)")
            if grid is not None and not _same_grid(grid(phase_files[0]), grid(tmp / name)):
                raise MosaicRefused(f"{name}: the written raster is not on the input grid")
        txt = _meta_txt(first)
        shutil.copy2(txt, tmp / txt.name)
        if input_identity(slice_dirs) != inputs:
            raise MosaicRefused("a slice changed while it was being mosaicked: not mosaicked (run again)")
        doc = {"format": FORMAT, "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
               "slices": [{"dir": d.name, "unw_phase": p.name, **r} for d, p, r in zip(slice_dirs, phase_files, records)],
               "raster_types": types, "metadata_from": first.name,
               "thresholds": _thresholds(), "method": METHOD,
               "inputs": inputs, "outputs": _output_identity(tmp), "verified": True,
               "identity": "size + SHA-256 of every file of every slice directory and of every output; format, "
                           "thresholds and method; record_sha256 over this record"}
        doc["record_sha256"] = _doc_digest(doc)
        with open(tmp / MOSAIC_FILE, "w", encoding="utf-8") as f:
            f.write(json.dumps(doc, indent=1, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        _fsync_dir(tmp)
        _swap_in(tmp, out_dir)
        _fsync_dir(out_dir.parent)
        return doc
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m scripts.mosaic_slices", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=Path, help="the product directory of the epoch pair")
    ap.add_argument("slices", nargs="+", type=Path, help="clipped slice product directories, in along-track order")
    a = ap.parse_args(argv)
    try:
        check_destination(a.out)
        a.out.parent.mkdir(parents=True, exist_ok=True)
        with product_lock(a.out):                       # one build of this product at a time
            recover(a.out)                              # an interrupted swap of an earlier run
            if is_current(a.out, a.slices):
                print(f"  {a.out.name}: mosaic up to date")
                return 0
            doc = mosaic_group(a.slices, a.out)
    except MosaicRefused as e:
        print(f"ERROR: {a.out.name}: {e}", file=sys.stderr)
        return 1
    except (OSError, ImportError) as e:
        print(f"ERROR: {a.out.name}: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    print(f"  {a.out.name}: mosaic of {len(doc['slices'])} slices; offsets (rad) "
          + ", ".join(str(s["offset_rad"]) for s in doc["slices"][1:]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
