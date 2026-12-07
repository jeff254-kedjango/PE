"""
Stage A: clip all HyP3 pairs to one common AOI grid.

Why this stage exists
---------------------
HyP3 InSAR_GAMMA delivers each pair as a full Sentinel-1 frame in UTM (37S /
EPSG:32737 for Nairobi + Mombasa). Across the 58 Huruma pairs those frames span
**10 distinct grid sizes** — only 30 share the dominant 3675×2963. MintPy's
`load_data` requires byte-identical dimensions and **silently drops** any pair
that doesn't match, so a naive load keeps 30 of 58 and throws away nearly half
the temporal density without warning.

The fix is not to reproject (that's `reproject_hyp3.py`, the next stage) but to
**crop** every pair to one fixed extent: the AOI's processing box (`processing_bbox`,
wide enough to contain the reference anchor — see scripts/aois.py). We snap that
box to a whole-pixel UTM grid at the native ~80 m HyP3 look size and warp every
raster onto exactly that grid. After this stage all pairs are identical (W,H), so
MintPy keeps all 58.

Pipeline order (Stage A runs FIRST):

    python -m scripts.clip_to_common_grid --aoi huruma
    python -m scripts.reproject_hyp3 --aoi huruma --src data/hyp3_work_clipped
    HYP3_WORK_DIR=data/hyp3_work_4326 python -m scripts.mintpy_run --aoi huruma

Clipping runs through `conda run -n mintpy gdalwarp` so PROJ's data dir resolves
from the mintpy env (a bare gdalwarp on PATH fails to open proj.db) — same reason
as reproject_hyp3.

County tiles with an acquisition manifest (scripts/hyp3_pipeline.py, `acquisition-<D><path>.json`)
-------------------------------------------------------------------------------------------------
A county tile is clipped from what was PLANNED for it, not from whatever directories exist:
  * every planned, not waived epoch pair must have EVERY slice on disk — otherwise the stage fails
    before it writes anything (`IncompleteAcquisition`): a tile is never built from half its slices;
  * an epoch pair with one slice is clipped as above;
  * an epoch pair with two slices (a tile on a slice seam — Nakuru ascending 130) has each slice
    clipped onto the common grid in data/hyp3_work_slices_clipped/<tile>/ and the slices mosaicked
    into ONE product directory `<letter>-<D><path>-<ref><sec>-m<N>` (scripts/mosaic_slices.py), so
    that MintPy sees one interferogram per epoch pair;
  * a clipped directory of a planned track that is no longer expected (a waived pair, a slice of an
    earlier plan) is removed from the clipped tree and from the EPSG:4326 mirror.
The five demonstrated AOIs have no manifest and are clipped exactly as before.

Complexity: O(#pairs × #raster-types) gdalwarp calls; each warp is GDAL-vectorized
over pixels (no per-pixel Python). The output grid is small (~126×125 for Huruma),
so this is far cheaper than the full-frame reproject that would otherwise run.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

from datetime import date

from scripts.aois import AOI, by_code, processing_bbox

BACKEND_DIR = Path(__file__).resolve().parents[1]
SRC_WORK_DIR = BACKEND_DIR / "data" / "hyp3_work"
DST_WORK_DIR = BACKEND_DIR / "data" / "hyp3_work_clipped"
# Clipped SLICES of multi-slice epoch pairs: inputs of the mosaic, never loaded by MintPy.
SLICE_WORK_DIR = BACKEND_DIR / "data" / "hyp3_work_slices_clipped"
# The EPSG:4326 mirror scripts/reproject_hyp3.py writes from the clipped tree.
MIRROR_WORK_DIR = BACKEND_DIR / "data" / "hyp3_work_4326"


class IncompleteAcquisition(RuntimeError):
    """A planned epoch pair of a county tile lacks a slice (nothing was clipped)."""

MINTPY_PREFIX = Path(os.environ.get("MINTPY_PREFIX", str(Path.home() / "miniforge3"))).resolve()
MINTPY_ENV = os.environ.get("MINTPY_ENV", "mintpy")

# HyP3 GAMMA products for our AOIs are UTM 37S. We clip *within* that CRS (no
# reprojection here) so the warp is a pure crop+regrid, leaving the UTM→4326 step
# to reproject_hyp3. Both AOIs fall in 37S; if a future AOI needs a different zone
# this constant is the single place to revisit.
TARGET_EPSG = "EPSG:32737"
# Native HyP3 GAMMA look size. Going finer oversamples and implies precision the
# data doesn't carry; coarser throws away resolution we have.
TARGET_RES_M = 80.0

# Same five raster types and resampling kernels as reproject_hyp3: continuous
# fields → bilinear, the categorical 0/1 water mask → nearest (never invent
# fractional land/water).
RESAMPLE = {
    "_unw_phase.tif": "bilinear",
    "_corr.tif": "bilinear",
    "_dem.tif": "bilinear",
    "_inc_map.tif": "bilinear",
    "_water_mask.tif": "near",
}


def hyp3_meta_txt(pair_dir: Path) -> Path | None:
    """The real HyP3 product metadata sidecar in `pair_dir`, or None.

    A pair dir can contain TWO `*.txt` files: the product metadata
    `{product}.txt` (which `prep_hyp3` reads for orbit/baseline) AND a
    `{product}.README.md.txt` doc that some HyP3 deliveries include. A bare
    `glob("*.txt")` returns them in arbitrary order, so it would non-
    deterministically copy the README and leave MintPy unable to find the
    metadata (FileNotFoundError mid-load). Select the metadata explicitly by
    excluding the README variant. ~37% of the Kileleshwa pairs carry the README;
    South C carried none, which is why this only surfaced now.
    """
    return next(
        (p for p in sorted(pair_dir.glob("*.txt"))
         if not p.name.endswith(".README.md.txt")),
        None,
    )


def common_grid(aoi: AOI) -> tuple[float, float, float, float, int, int]:
    """The one UTM extent + pixel size every pair is clipped to.

    Transforms the AOI processing bbox (lon/lat) corners into TARGET_EPSG, snaps
    the extent outward to a whole-TARGET_RES_M grid, and derives integer (W, H).
    Deterministic from the AOI alone, so every pair lands on a byte-identical grid.

    Returns (minx, miny, maxx, maxy, W, H) in TARGET_EPSG metres.
    """
    from pyproj import Transformer

    minlon, minlat, maxlon, maxlat = processing_bbox(aoi)
    t = Transformer.from_crs("EPSG:4326", TARGET_EPSG, always_xy=True)
    xs: list[float] = []
    ys: list[float] = []
    for lon in (minlon, maxlon):
        for lat in (minlat, maxlat):
            x, y = t.transform(lon, lat)
            xs.append(x)
            ys.append(y)
    minx = math.floor(min(xs) / TARGET_RES_M) * TARGET_RES_M
    miny = math.floor(min(ys) / TARGET_RES_M) * TARGET_RES_M
    maxx = math.ceil(max(xs) / TARGET_RES_M) * TARGET_RES_M
    maxy = math.ceil(max(ys) / TARGET_RES_M) * TARGET_RES_M
    W = int(round((maxx - minx) / TARGET_RES_M))
    H = int(round((maxy - miny) / TARGET_RES_M))
    return minx, miny, maxx, maxy, W, H


def _conda_gdalwarp(
    src: Path, dst: Path, resample: str, grid: tuple[float, float, float, float, int, int]
) -> None:
    """Crop+regrid one raster onto the common grid via the mintpy env's gdalwarp.

    `-te <minx miny maxx maxy>` with `-ts W H` pins the *exact same* output grid
    for every pair regardless of its input frame, which is what makes MintPy keep
    all 58. `-srcnodata 0 -dstnodata 0`: HyP3's NO_DATA is 0 and products are
    0-padded outside the burst — without explicit nodata, bilinear blends that
    0-fill into real phase at the edges (same reasoning as reproject_hyp3).
    """
    minx, miny, maxx, maxy, W, H = grid
    conda_bin = MINTPY_PREFIX / "bin" / "conda"
    if not conda_bin.exists():
        raise FileNotFoundError(
            f"conda not found at {conda_bin}. Run scripts/setup_mintpy_env.sh first."
        )
    cmd = [
        str(conda_bin), "run", "-n", MINTPY_ENV, "gdalwarp",
        "-overwrite", "-q",
        "-t_srs", TARGET_EPSG,
        "-te", str(minx), str(miny), str(maxx), str(maxy),
        "-ts", str(W), str(H),
        "-r", resample,
        "-srcnodata", "0", "-dstnodata", "0",
        str(src), str(dst),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(
            f"gdalwarp failed for {src.name} (rc={proc.returncode}):\n{proc.stderr}"
        )


# What a clipped pair was made from (M7 hardening, 2026-12-06). Until then a pair was current when its outputs were
# NEWER than its sources: a slice re-delivered with its old modification time (cp -p, rsync -t, an archive restore)
# kept its stale clip — and, for a multi-slice pair, the slice mosaic (content-checked itself) read that stale clip.
# The record lists every source file the clip reads (each raster, its GDAL sidecars `<raster>.*`, the metadata
# sidecar) by size, mtime, ctime, inode and SHA-256. A file whose stat fingerprint is unchanged was not written since
# (any write changes ctime, which no tool can set back); otherwise its SHA-256 decides. Hidden: MintPy's load glob
# and the mosaic's rasters ignore it (the mosaic records it as part of the slice's content).
CLIP_SOURCE_RECORD = ".pe-clip-source.json"
CLIP_SOURCE_FORMAT = "pe-insar-clip-source/1"


def _clip_sources(src_pair: Path) -> list[Path]:
    rasters = [r for r in (next(src_pair.glob(f"*{suffix}"), None) for suffix in RESAMPLE) if r is not None]
    names = {r.name for r in rasters}
    files = [p for p in src_pair.iterdir() if p.is_file()
             and (p.name in names or any(p.name.startswith(n + ".") for n in names))]
    txt = hyp3_meta_txt(src_pair)
    return sorted(set(files + ([txt] if txt else [])))


def _sha256(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _stat_key(st: os.stat_result) -> list[int]:
    return [st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino]


def _source_identity(src_pair: Path) -> list[dict]:
    out = []
    for p in _clip_sources(src_pair):
        st = p.stat()
        out.append({"name": p.name, "stat": _stat_key(st), "sha256": _sha256(p)})
    return out


def _sources_unchanged(src_pair: Path, dst_pair: Path) -> bool:
    try:
        doc = json.loads((dst_pair / CLIP_SOURCE_RECORD).read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or doc.get("format") != CLIP_SOURCE_FORMAT:
            return False
        recorded = doc.get("sources")
        files = _clip_sources(src_pair)
        if not isinstance(recorded, list) or [r.get("name") for r in recorded] != [p.name for p in files]:
            return False
        for r, p in zip(recorded, files):
            if r.get("stat") == _stat_key(p.stat()):
                continue                                  # not written since it was clipped
            if r.get("sha256") != _sha256(p):
                return False
        return True
    except (OSError, ValueError, AttributeError):
        return False


def _write_source_record(src_pair: Path, dst_pair: Path, sources: list[dict]) -> None:
    tmp = dst_pair / f"{CLIP_SOURCE_RECORD}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps({"format": CLIP_SOURCE_FORMAT, "source_dir": src_pair.name, "sources": sources},
                           indent=1, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, dst_pair / CLIP_SOURCE_RECORD)


def _pair_is_current(src_pair: Path, dst_pair: Path) -> bool:
    """True iff every needed output exists, is newer than its source, and the sources are the ones the pair was
    clipped from (`CLIP_SOURCE_RECORD`: content, not only timestamps).

    Lets re-runs skip finished pairs (idempotent). A missing/stale output for any
    raster type, a missing .txt sidecar, or a source changed since the clip (whatever its mtime) forces the pair
    to re-run.
    """
    txt = hyp3_meta_txt(src_pair)
    if txt is None or not (dst_pair / txt.name).exists():
        return False
    if not _sources_unchanged(src_pair, dst_pair):
        return False
    for suffix in RESAMPLE:
        src = next(src_pair.glob(f"*{suffix}"), None)
        if src is None:
            continue  # source lacks this type; nothing to (re)produce
        dst = dst_pair / src.name
        if not dst.exists() or dst.stat().st_mtime < src.stat().st_mtime:
            return False
    return True


def clip_pair(
    src_pair: Path, dst_pair: Path, grid: tuple[float, float, float, float, int, int]
) -> int:
    """Clip all raster types in one pair dir onto the common grid; copy the .txt.

    Returns the number of rasters warped. As in reproject_hyp3 we copy the
    {product}.txt metadata sidecar (prep_hyp3 reads it for orbit/baseline and
    aborts the load if it's missing) but NOT the stale .rsc — georeferencing is
    re-derived from each clipped GeoTIFF header downstream.
    """
    dst_pair.mkdir(parents=True, exist_ok=True)
    # Not current until the very end: an interrupted re-clip never leaves an old record beside new partial rasters.
    (dst_pair / CLIP_SOURCE_RECORD).unlink(missing_ok=True)
    sources = _source_identity(src_pair)
    warped = 0
    for suffix, resample in RESAMPLE.items():
        src = next(src_pair.glob(f"*{suffix}"), None)
        if src is None:
            print(f"    ! {src_pair.name}: no {suffix} — skipping type", file=sys.stderr)
            continue
        _conda_gdalwarp(src, dst_pair / src.name, resample, grid)
        warped += 1

    txt = hyp3_meta_txt(src_pair)
    if txt is None:
        raise FileNotFoundError(
            f"{src_pair.name}: missing *.txt metadata sidecar (prep_hyp3 requires it)"
        )
    shutil.copy2(txt, dst_pair / txt.name)
    if _source_identity(src_pair) != sources:
        raise RuntimeError(f"{src_pair.name}: a source changed while it was being clipped — run the clip again")
    _write_source_record(src_pair, dst_pair, sources)
    return warped


def _conda_mosaic(slice_dirs: list[Path], out_dir: Path) -> None:
    """Mosaic the clipped slices of one epoch pair through the mintpy env's Python (GDAL bindings)."""
    conda_bin = MINTPY_PREFIX / "bin" / "conda"
    if not conda_bin.exists():
        raise FileNotFoundError(
            f"conda not found at {conda_bin}. Run scripts/setup_mintpy_env.sh first."
        )
    cmd = [str(conda_bin), "run", "-n", MINTPY_ENV, "python", "-m", "scripts.mosaic_slices",
           "--out", str(out_dir), *(str(d) for d in slice_dirs)]
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=str(BACKEND_DIR))  # nosec B603  # no shell; argv is the mintpy environment's conda, a fixed module name and local directory paths as separate list items
    if proc.returncode != 0:
        raise RuntimeError(f"slice mosaic failed for {out_dir.name} (rc={proc.returncode}):\n{proc.stderr}")


def _remove(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _clip_planned(aoi_code: str, src_aoi: Path, dst_aoi: Path, manifests: list[dict], grid, *,
                  force: bool, mosaic) -> dict:
    """The manifest-driven clip of a county tile (module docstring). Returns counts."""
    from scripts import hyp3_pipeline as HP

    tags = {}
    for m in manifests:
        flight, path = HP.parse_track(m["track"])
        tags[HP.track_tag(flight, path)] = m

    def tag_of(name: str):
        key = HP._dir_key(name)
        return key.split("-", 1)[0] if key else None

    # 1. completeness first: nothing is clipped for a tile that lacks a planned slice
    problems = [f"{m['track']} {miss['pair']}: no product for {miss['missing']}"
                + (f" (on disk: {miss['present']})" if miss["present"] else "")
                for m in manifests for miss in HP.acquisition_missing(src_aoi, m)]
    if problems:
        raise IncompleteAcquisition(
            f"{aoi_code}: {len(problems)} planned epoch pair(s) are incomplete — " + "; ".join(problems[:5])
            + ("; …" if len(problems) > 5 else "")
            + ". Order them again (`hyp3_pipeline submit --aoi … --track … --watch`) or waive the whole pair "
              "(`hyp3_pipeline waive`). Nothing was clipped.")

    counts = {"clipped": 0, "skipped": 0, "mosaicked": 0, "waived": 0, "ignored": 0, "removed": 0}
    expected: set[str] = set()
    stage_aoi = SLICE_WORK_DIR / aoi_code
    stage_expected: set[str] = set()
    for tag, m in sorted(tags.items()):
        for g in m["groups"]:
            if HP.group_id(g) in m.get("waived", {}):
                counts["waived"] += 1
                continue
            srcs = [HP.find_product_dir(src_aoi, j["key"]) for j in g["jobs"]]
            if len(srcs) == 1:
                dst_pair = dst_aoi / srcs[0].name
                expected.add(dst_pair.name)
                if not force and _pair_is_current(srcs[0], dst_pair):
                    counts["skipped"] += 1
                    continue
                clip_pair(srcs[0], dst_pair, grid)
                counts["clipped"] += 1
                continue
            staged = []
            for src_pair in srcs:
                st = stage_aoi / src_pair.name
                stage_expected.add(st.name)
                if force or not _pair_is_current(src_pair, st):
                    clip_pair(src_pair, st, grid)
                    counts["clipped"] += 1
                else:
                    counts["skipped"] += 1
                staged.append(st)
            ref, sec = date.fromisoformat(g["reference_date"]), date.fromisoformat(g["secondary_date"])
            out = dst_aoi / f"{srcs[0].name.split('-', 1)[0]}-{tag}-{ref:%y%m%d}{sec:%y%m%d}-m{len(staged)}"
            expected.add(out.name)
            mosaic(staged, out)                       # refuses (raises) rather than guess; idempotent
            counts["mosaicked"] += 1
    # 2. tracks of this tile that have no manifest: clipped as before
    for src_pair in sorted(p for p in src_aoi.iterdir() if p.is_dir()):
        if tag_of(src_pair.name) in tags:
            if src_pair.name not in expected and src_pair.name not in stage_expected:
                counts["ignored"] += 1                # on disk but not planned (or waived): never clipped
            continue
        dst_pair = dst_aoi / src_pair.name
        expected.add(dst_pair.name)
        if not force and _pair_is_current(src_pair, dst_pair):
            counts["skipped"] += 1
            continue
        clip_pair(src_pair, dst_pair, grid)
        counts["clipped"] += 1
    # 3. derived directories of a planned track that are no longer expected must not reach MintPy
    for tree, keep in ((dst_aoi, expected), (MIRROR_WORK_DIR / aoi_code, expected), (stage_aoi, stage_expected)):
        if not tree.is_dir():
            continue
        for d in sorted(tree.iterdir()):
            if d.name.startswith(".") or d.name in keep or tag_of(d.name) not in tags:
                continue
            _remove(d)
            counts["removed"] += 1
    return counts


def clip_aoi(aoi_code: str, force: bool = False, *, mosaic=None) -> Path:
    """Clip every pair for one AOI onto its common grid. Returns the mirror dir.

    `mosaic(slice_dirs, out_dir)` merges the clipped slices of a multi-slice epoch pair (default:
    scripts.mosaic_slices in the mintpy env); injectable for tests."""
    from scripts import hyp3_pipeline as HP

    aoi = by_code(aoi_code)
    src_aoi = SRC_WORK_DIR / aoi_code
    dst_aoi = DST_WORK_DIR / aoi_code
    if not src_aoi.is_dir():
        raise FileNotFoundError(f"no HyP3 products for AOI '{aoi_code}' at {src_aoi}")

    manifests = HP.load_acquisitions(src_aoi)          # unreadable manifest: refused, never ignored
    if manifests:
        grid = common_grid(aoi)
        minx, miny, maxx, maxy, W, H = grid
        print(f"  clipping '{aoi_code}' from its acquisition manifest(s) "
              f"({', '.join(m['track'] for m in manifests)}) → {dst_aoi}")
        print(f"  common grid: {W}×{H} px @ {TARGET_RES_M:.0f} m in {TARGET_EPSG} "
              f"te=({minx:.0f} {miny:.0f} {maxx:.0f} {maxy:.0f})")
        c = _clip_planned(aoi_code, src_aoi, dst_aoi, manifests, grid, force=force, mosaic=mosaic or _conda_mosaic)
        print(f"  ✓ clipped {c['clipped']}, skipped {c['skipped']} up-to-date, mosaicked {c['mosaicked']} multi-slice "
              f"pair(s); {c['waived']} waived, {c['ignored']} unplanned dir(s) ignored, {c['removed']} stale removed")
        return dst_aoi

    pairs = sorted(p for p in src_aoi.iterdir() if p.is_dir())
    if not pairs:
        raise FileNotFoundError(f"no pair dirs under {src_aoi}")

    grid = common_grid(aoi)
    minx, miny, maxx, maxy, W, H = grid
    print(f"  clipping {len(pairs)} pair(s) for '{aoi_code}' → {dst_aoi}")
    print(f"  common grid: {W}×{H} px @ {TARGET_RES_M:.0f} m in {TARGET_EPSG} "
          f"te=({minx:.0f} {miny:.0f} {maxx:.0f} {maxy:.0f})")
    done = skipped = 0
    for src_pair in pairs:
        dst_pair = dst_aoi / src_pair.name
        if not force and _pair_is_current(src_pair, dst_pair):
            skipped += 1
            continue
        clip_pair(src_pair, dst_pair, grid)
        done += 1
    print(f"  ✓ clipped {done}, skipped {skipped} up-to-date")
    return dst_aoi


def main() -> None:
    p = argparse.ArgumentParser(
        description="Clip HyP3 GAMMA products to one common AOI grid for MintPy"
    )
    p.add_argument("--aoi", required=True, help="AOI code, e.g. huruma")
    p.add_argument("--force", action="store_true",
                   help="re-warp even if outputs look up-to-date")
    args = p.parse_args()

    from scripts.hyp3_pipeline import AcquisitionRefused
    try:
        dst = clip_aoi(args.aoi, force=args.force)
    except (IncompleteAcquisition, AcquisitionRefused) as e:
        sys.exit(f"ERROR: {e}")
    print(f"\n  clipped tree: {dst}")
    print(f"  next: python -m scripts.reproject_hyp3 --aoi {args.aoi} "
          f"--src {DST_WORK_DIR.relative_to(BACKEND_DIR)}")


if __name__ == "__main__":
    main()
