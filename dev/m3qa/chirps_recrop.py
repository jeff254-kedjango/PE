"""CHIRPS v3 monthly re-crop for the CORRECTED processing extents (owner decision: correct the Nakuru coverage gap).

The original crops (`rainfall/chirps_v3/monthly_m3_extent/`, 92 × 95 cells) were cut for the superseded extents and
miss a 0.167 km² sliver north of Nakuru's corrected extent. This command re-cuts every month from the SAME source
the original acquisition used — the CHIRPS v3.0 monthly COGs on the BaobabTech data-geo mirror (third-party
mirror of the CHC files), each URL taken from the month's own manifest record — with the SAME method:
HTTP range reads through GDAL /vsicurl/ and `gdal_translate -srcwin` over whole source pixels (no reprojection,
no resampling, no interpolation), Float32, NoData −9999 assigned exactly as before.

The window is the source-grid window covering the union of the three corrected extents plus one cell, snapped
outward to whole source pixels. Every new crop is checked before it is kept:
  * the remote file size equals the size the mirror manifest published for that month (same file);
  * geotransform on the source lattice; same CRS, pixel size, data type and NoData;
  * the cells it shares with the original crop are BIT-IDENTICAL to the original crop;
  * all valid values finite and ≥ 0.

Writes ONLY:  DATA_ROOT/rainfall/chirps_v3/monthly_m3_extent_v2/chirps-v3.0.YYYY.MM.tif   (new directory)
              DATA_ROOT/rainfall/chirps_v3/monthly_m3_extent_v2/_provenance/recrop-record.json
The original crops are never touched. Resumable: a month already recorded with a matching SHA-256 is skipped.
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import math
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from osgeo import gdal

from . import derived, extents, geo, spec

OLD_DS = "chirps_v3_monthly_m3_extent"
NEW_DS = "chirps_v3_monthly_m3_extent_v2"
OUT_DIR = "rainfall/chirps_v3/monthly_m3_extent_v2"
RECORD = f"{OUT_DIR}/_provenance/recrop-record.json"
GDAL_HTTP = {"GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR", "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif",
             "GDAL_HTTP_MAX_RETRY": "6", "GDAL_HTTP_RETRY_DELAY": "3", "GDAL_HTTP_TIMEOUT": "120",
             "GDAL_HTTP_USERAGENT": "pe-m3qa/1 (CHIRPS re-crop)"}
_lock = threading.Lock()


def source_window(src_gt, xsize, ysize, ext_union) -> list:
    """[xoff, yoff, w, h] of whole source pixels covering `ext_union` (EPSG:4326) plus one cell."""
    e = ext_union.GetEnvelope()
    x0 = math.floor((e[0] - src_gt[0]) / src_gt[1]) - 1
    x1 = math.ceil((e[1] - src_gt[0]) / src_gt[1]) + 1
    y0 = math.floor((e[3] - src_gt[3]) / src_gt[5]) - 1
    y1 = math.ceil((e[2] - src_gt[3]) / src_gt[5]) + 1
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(xsize, x1), min(ysize, y1)
    return [int(x0), int(y0), int(x1 - x0), int(y1 - y0)]


def union_window(win_a, win_b) -> list:
    x0, y0 = min(win_a[0], win_b[0]), min(win_a[1], win_b[1])
    x1, y1 = max(win_a[0] + win_a[2], win_b[0] + win_b[2]), max(win_a[1] + win_a[3], win_b[1] + win_b[3])
    return [x0, y0, x1 - x0, y1 - y0]


def _src(url: str) -> str:
    """GDAL path of a source: remote URLs through /vsicurl/ (range reads); a local path as is (offline tests)."""
    return f"/vsicurl/{url}" if url.startswith(("http://", "https://")) else url


def _month(rel: str) -> str:
    return re.search(r"(\d{4}\.\d{2})\.tif$", rel).group(1)


def _one(root: Path, rel: str, rec: dict, win: list, done: dict) -> dict:
    month = _month(rel)
    out_rel = f"{OUT_DIR}/chirps-v3.0.{month}.tif"
    out = root / out_rel
    if out_rel in done and out.is_file() and derived.sha256_file(out) == done[out_rel]["sha256"]:
        return {**done[out_rel], "resumed": True}
    c = rec["chirps"]
    url = c["retrieval_url"]
    t0 = time.monotonic()
    src = gdal.Open(_src(url))
    size = gdal.VSIStatL(_src(url)).size
    if size != c["mirror_published_source_bytes"]:
        raise RuntimeError(f"{month}: remote size {size} ≠ mirror-published {c['mirror_published_source_bytes']}")
    sgt = src.GetGeoTransform()
    old_win = c["extraction"]["source_window_px"]
    tmp = out.with_suffix(".tif.part")
    out.parent.mkdir(parents=True, exist_ok=True)
    gdal.Translate(str(tmp), src, srcWin=win, outputType=gdal.GDT_Float32, noData=-9999, format="GTiff")
    src = None
    ds = gdal.Open(str(tmp))
    a = ds.ReadAsArray()
    gt = ds.GetGeoTransform()
    exp = (sgt[0] + win[0] * sgt[1], sgt[1], 0.0, sgt[3] + win[1] * sgt[5], 0.0, sgt[5])
    nod = ds.GetRasterBand(1).GetNoDataValue()
    wkt = ds.GetProjection()
    ds = None
    o = gdal.Open(str(root / rel)).ReadAsArray()
    dy, dx = old_win[1] - win[1], old_win[0] - win[0]
    overlap = a[dy:dy + old_win[3], dx:dx + old_win[2]]
    same = overlap.shape == o.shape and bool(np.array_equal(overlap.view(np.uint32), o.view(np.uint32)))
    valid = a != -9999.0
    bad = int((~np.isfinite(a[valid]) | (a[valid] < 0)).sum())
    if tuple(gt) != exp or not same or nod != -9999.0 or bad or "4326" not in wkt and "WGS 84" not in wkt:
        os.remove(tmp)
        raise RuntimeError(f"{month}: verification failed (gt {gt} vs {exp}; overlap identical {same}; nodata {nod}; invalid {bad})")
    os.replace(tmp, out)
    return {"month": month, "path": out_rel, "retrieval_url": url, "upstream_url": c["upstream_url"],
            "source_window_px": win, "previous_window_px": old_win, "geotransform": list(exp), "remote_bytes": size,
            "mirror_published_source_bytes": c["mirror_published_source_bytes"],
            "mirror_published_source_sha256": c["mirror_published_source_sha256"],
            "bytes": out.stat().st_size, "sha256": derived.sha256_file(out), "cells": int(a.size),
            "cells_valid": int(valid.sum()), "cells_nodata": int((~valid).sum()), "overlap_bit_identical_to_original": same,
            "original_crop": rel, "original_crop_sha256": rec["sha256"], "seconds": time.monotonic() - t0}


def recrop(root: Path, droot: Path, workers: int = 4) -> dict:
    for k, v in GDAL_HTTP.items():
        gdal.SetConfigOption(k, v)
    v = derived.verify(droot, spec.EXTENTS_PRODUCT)
    if not v["registered"] or v["missing"] or v["mismatched"]:
        raise RuntimeError("corrected processing extents missing or modified in the derived area")
    ext, _ = extents.load_corrected(droot)
    union = geo.union(list(ext.values()))
    manifest = json.loads((root / "manifest.json").read_text())
    recs = {p: r for p, r in manifest["files"].items() if r.get("dataset_id") == OLD_DS}
    first = recs[sorted(recs)[0]]
    probe = gdal.Open(_src(first["chirps"]["retrieval_url"]))
    sgt, xs, ys = probe.GetGeoTransform(), probe.RasterXSize, probe.RasterYSize
    probe = None
    win = union_window(source_window(sgt, xs, ys, union), first["chirps"]["extraction"]["source_window_px"])
    rec_path = root / RECORD
    prev = json.loads(rec_path.read_text()) if rec_path.exists() else {}
    done = dict(prev.get("months", {}))
    months, errors = dict(done), {}
    t0 = time.monotonic()
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(_one, root, rel, r, win, done): rel for rel, r in sorted(recs.items())}
        for n, f in enumerate(cf.as_completed(futs)):
            try:
                r = f.result()
                with _lock:
                    months[r["path"]] = r
                    if n % 25 == 0:
                        _write(rec_path, {**prev, "status": "IN_PROGRESS", "months": dict(sorted(months.items()))})
            except Exception as exc:     # noqa: BLE001 — recorded; retried on the next run
                errors[futs[f]] = f"{type(exc).__name__}: {exc}"
    doc = {"format": "pe-m3-chirps-recrop/1", "command": "recrop-chirps",
           "retrieved_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "source": "CHIRPS v3.0 monthly final COGs on the BaobabTech data-geo mirror (third-party mirror of CHC); same URLs and "
                     "release as the original crops (per-month manifest records)",
           "method": "GDAL /vsicurl/ HTTP range reads; gdal_translate -srcwin over whole source pixels; Float32; -a_nodata -9999",
           "source_grid": {"geotransform": list(sgt), "size": [xs, ys]}, "window_px": win,
           "window_reason": "union of the three corrected processing extents plus one cell, merged with the original window",
           "extents_product": v["record"]["files"], "software": derived.software(),
           "months": dict(sorted(months.items())), "errors": errors,
           "summary": {"months": len(months), "errors": len(errors), "seconds": time.monotonic() - t0,
                       "bytes": sum(m["bytes"] for m in months.values()),
                       "overlap_bit_identical": sum(1 for m in months.values() if m["overlap_bit_identical_to_original"])}}
    doc["status"] = "OK" if not errors and len(months) == len(recs) else "INCOMPLETE"
    _write(rec_path, doc)
    return doc


def _write(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.part")
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    os.replace(tmp, path)
