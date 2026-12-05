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

Verification state: the arithmetic and the refusals are tested on synthetic arrays
(tests/test_multi_slice_acquisition.py), and the GeoTIFF reading and writing was exercised once on
synthetic GeoTIFFs with GDAL. Mosaicking REAL per-slice HyP3 products — whether a constant offset
over the seam strip is adequate, whether the strip is wide and coherent enough — was NOT RUN.

Needs numpy; reading and writing GeoTIFFs needs GDAL's Python bindings (`osgeo`), which the MintPy
conda env has — the clip stage runs this module there. Exit status: 0 written (or already current),
1 refused / failed (nothing written), 2 usage error.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

FORMAT = "pe-insar-slice-mosaic/1"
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


def merge_fill(arrays: list[np.ndarray]) -> np.ndarray:
    """First-valid-wins merge of same-shape arrays (no-data 0)."""
    if not arrays:
        raise MosaicRefused("nothing to merge")
    out = np.array(arrays[0], copy=True)
    for a in arrays[1:]:
        if a.shape != out.shape:
            raise MosaicRefused(f"slices are not on one grid: {out.shape} against {a.shape}")
        take = ~_valid(out) & _valid(a)
        out[take] = a[take]
    return out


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
    return out, records


# ---- GeoTIFF reading and writing (GDAL) ---------------------------------------------------------------

def read_raster(path: Path) -> np.ndarray:
    from osgeo import gdal
    ds = gdal.Open(str(path))
    if ds is None:
        raise MosaicRefused(f"cannot open {path}")
    return ds.GetRasterBand(1).ReadAsArray()


def write_like(template: Path, out: Path, array: np.ndarray) -> None:
    """`array` as a GeoTIFF with the grid, projection, data type and no-data of `template`."""
    from osgeo import gdal, gdal_array
    src = gdal.Open(str(template))
    if src is None:
        raise MosaicRefused(f"cannot open {template}")
    band = src.GetRasterBand(1)
    if (src.RasterYSize, src.RasterXSize) != tuple(array.shape):
        raise MosaicRefused(f"{template.name}: grid {src.RasterYSize}x{src.RasterXSize} against {array.shape}")
    dst = gdal.GetDriverByName("GTiff").Create(str(out), src.RasterXSize, src.RasterYSize, 1, band.DataType)
    dst.SetGeoTransform(src.GetGeoTransform())
    dst.SetProjection(src.GetProjection())
    ob = dst.GetRasterBand(1)
    ob.SetNoDataValue(0)
    ob.WriteArray(np.asarray(array).astype(gdal_array.GDALTypeCodeToNumericTypeCode(band.DataType), copy=False))
    ob.FlushCache()
    dst.FlushCache()
    dst = None  # noqa: F841 — closes the dataset


def _one(slice_dir: Path, suffix: str):
    hits = sorted(Path(slice_dir).glob(f"*{suffix}"))
    return hits[0] if hits else None


def _meta_txt(slice_dir: Path):
    return next((p for p in sorted(Path(slice_dir).glob("*.txt")) if not p.name.endswith(".README.md.txt")), None)


def is_current(out_dir: Path, slice_dirs: list[Path]) -> bool:
    """True when `out_dir` is a finished mosaic of exactly these slices and no slice raster is newer."""
    try:
        doc = json.loads((Path(out_dir) / MOSAIC_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if doc.get("format") != FORMAT or [s.get("dir") for s in doc.get("slices", [])] != [Path(d).name for d in slice_dirs]:
        return False
    stamp = (Path(out_dir) / MOSAIC_FILE).stat().st_mtime
    return all(p.stat().st_mtime <= stamp for d in slice_dirs for p in Path(d).glob("*.tif"))


def mosaic_group(slice_dirs: list[Path], out_dir: Path, *, read=read_raster, write=write_like) -> dict:
    """Merge the clipped slices of one epoch pair into `out_dir` (built aside, then moved into place:
    a refused or interrupted mosaic leaves no directory MintPy could load). Returns the record
    written to mosaic.json. `read` / `write` are injectable (tests have no GDAL)."""
    slice_dirs = [Path(d) for d in slice_dirs]
    out_dir = Path(out_dir)
    if len(slice_dirs) < 2:
        raise MosaicRefused("a mosaic needs at least two slices")
    for d in slice_dirs:
        lacking = [s for s in REQUIRED_SUFFIXES if _one(d, s) is None]
        if lacking or _meta_txt(d) is None:
            raise MosaicRefused(f"slice {d.name} is incomplete (no {lacking or ['metadata .txt']}): not mosaicked")
    tmp = out_dir.with_name(f".{out_dir.name}.tmp-{os.getpid()}")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        first = slice_dirs[0]
        phase_files = [_one(d, PHASE_SUFFIX) for d in slice_dirs]
        merged, records = merge_phase([read(p) for p in phase_files])
        write(phase_files[0], tmp / phase_files[0].name, merged)
        types = [PHASE_SUFFIX]
        for suffix in FILL_SUFFIXES:
            files = [_one(d, suffix) for d in slice_dirs]
            if all(f is None for f in files):
                continue                                    # no slice has this type (as in the single-slice clip)
            if any(f is None for f in files):
                raise MosaicRefused(f"only some slices have a {suffix} raster: not mosaicked")
            write(files[0], tmp / files[0].name, merge_fill([read(f) for f in files]))
            types.append(suffix)
        txt = _meta_txt(first)
        shutil.copy2(txt, tmp / txt.name)
        doc = {"format": FORMAT, "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
               "slices": [{"dir": d.name, "unw_phase": p.name, **r} for d, p, r in zip(slice_dirs, phase_files, records)],
               "raster_types": types, "metadata_from": first.name,
               "thresholds": {"min_overlap_px": MIN_OVERLAP_PX, "max_residual_rad": round(MAX_RESIDUAL_RAD, 6)},
               "method": "median phase offset over the shared valid pixels; first valid slice elsewhere"}
        (tmp / MOSAIC_FILE).write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        shutil.rmtree(out_dir, ignore_errors=True)
        os.replace(tmp, out_dir)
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
