"""SoilGrids 2.0 NATIVE-LATTICE acquisition (replaces the request-aligned WCS subsets, which stay untouched).

Method (ISRIC's documented access path for regional extracts: the global VRT mosaics on files.isric.org):
for each county, the corrected processing extent is projected into the native Interrupted Goode Homolosine
CRS, its envelope is widened by one cell and snapped OUTWARD to the native 250 m lattice; that lattice window
is copied with an INTEGER source window (gdal_translate -srcwin) from each layer's VRT. An integer source
window is a pure copy of the native cells: no resampling. Each output is then compared cell-by-cell with a
second read of the same window from the source VRT, and its geotransform is checked against the source
lattice. Native NoData, data type and the VRT's metadata (code / outputs version) are carried over.

Writes ONLY:  DATA_ROOT/soil/soilgrids_2_native/<county>/<prop>_<depth>_<stat>.tif   (new directory)
              DATA_ROOT/soil/soilgrids_2_native/_provenance/acquisition-record.json
Resumable: an output already recorded with a matching SHA-256 is not fetched again.
"""
from __future__ import annotations

import concurrent.futures as cf
import hashlib
import json
import math
import os
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from osgeo import gdal

from . import derived, extents, geo, spec

BASE_URL = "https://files.isric.org/soilgrids/latest/data"
OUT_DIR = "soil/soilgrids_2_native"
RECORD = f"{OUT_DIR}/_provenance/acquisition-record.json"
LATTICE_M = 250.0
CREATION = ["COMPRESS=DEFLATE", "PREDICTOR=2", "TILED=YES", "BLOCKXSIZE=256", "BLOCKYSIZE=256"]
GDAL_HTTP = {"GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR", "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".vrt,.tif,.ovr",
             "GDAL_HTTP_MAX_RETRY": "6", "GDAL_HTTP_RETRY_DELAY": "3", "GDAL_HTTP_TIMEOUT": "120", "VSI_CACHE": "TRUE",
             "VSI_CACHE_SIZE": str(64 << 20), "CPL_VSIL_CURL_CHUNK_SIZE": str(1 << 20), "GDAL_HTTP_USERAGENT": "pe-m3qa/1"}


def layer_url(prop: str, depth: str, stat: str) -> str:
    return f"{BASE_URL}/{prop}/{prop}_{depth}_{stat}.vrt"


def lattice_window(extent_wgs84, gt) -> tuple:
    """(xoff, yoff, xsize, ysize) of the native-lattice window that covers the extent plus one cell."""
    e = geo.transformed(extent_wgs84, geo.IGH).GetEnvelope()
    x0 = math.floor((e[0] - gt[0]) / LATTICE_M) - 1
    x1 = math.ceil((e[1] - gt[0]) / LATTICE_M) + 1
    y0 = math.floor((gt[3] - e[3]) / LATTICE_M) - 1
    y1 = math.ceil((gt[3] - e[2]) / LATTICE_M) + 1
    return int(x0), int(y0), int(x1 - x0), int(y1 - y0)


def window_bounds(gt, win) -> list:
    """Projected (IGH) bounds of a window: identical for every layer whatever its VRT origin."""
    x0, y0, w, h = win
    return [gt[0] + x0 * LATTICE_M, gt[3] - (y0 + h) * LATTICE_M, gt[0] + (x0 + w) * LATTICE_M, gt[3] - y0 * LATTICE_M]


def _head(url: str) -> dict:
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "pe-m3qa/1"})
    with urllib.request.urlopen(req, timeout=60) as r:  # nosec B310  # only caller _one_layer passes layer_url(): the https constant BASE_URL + property/depth/statistic names from spec.SOIL_* constants
        return {"etag": r.headers.get("ETag"), "last_modified": r.headers.get("Last-Modified"),
                "content_length": int(r.headers.get("Content-Length") or 0)}


def _download(url: str, tries: int = 5) -> bytes:
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "pe-m3qa/1"})
            with urllib.request.urlopen(req, timeout=300) as r:  # nosec B310  # callers _one_layer / _verify_layer pass layer_url(): the https constant BASE_URL + property/depth/statistic names from spec.SOIL_* constants
                return r.read()
        except Exception as exc:     # noqa: BLE001 — retried, then raised
            last = exc
            time.sleep(5 * (i + 1))
    raise last


def open_vrt(url: str, data: bytes):
    """Open the downloaded VRT from memory. Its tile references are relative to the VRT's URL; they are made
    absolute (/vsicurl/<directory of the VRT>/…) so GDAL reads exactly the tiles the provider's VRT names.
    The SHA-256 recorded is that of the UNMODIFIED bytes received."""
    base = url.rsplit("/", 1)[0]
    txt = data.decode("utf-8").replace('<SourceFilename relativeToVRT="1">./', f'<SourceFilename relativeToVRT="0">/vsicurl/{base}/')
    mem = f"/vsimem/{hashlib.sha256(url.encode()).hexdigest()}.vrt"
    gdal.FileFromMemBuffer(mem, txt.encode("utf-8"))
    return gdal.Open(mem), mem


def _sha(p: Path) -> str:
    return derived.sha256_file(p)


def _net_bytes() -> int:
    tot = 0
    for line in Path("/proc/net/dev").read_text().splitlines()[2:]:
        name, data = line.split(":", 1)
        if not name.strip().startswith("lo"):
            tot += int(data.split()[0])
    return tot


def _one_layer(root: Path, prop: str, depth: str, stat: str, windows_wgs84: dict, done: dict) -> dict:
    url = layer_url(prop, depth, stat)
    rec = {"layer": f"{prop}_{depth}_{stat}", "vrt_url": url, "outputs": {}}
    want = {c: f"{OUT_DIR}/{spec.COUNTY_SLUG[c]}/{prop}_{depth}_{stat}.tif" for c in spec.COUNTIES}
    if all(rel in done and (root / rel).is_file() and _sha(root / rel) == done[rel]["sha256"] for rel in want.values()):
        return {**done["_layers"][rec["layer"]], "resumed": True}
    t0 = time.monotonic()
    rec["vrt_http"] = _head(url)
    data = _download(url)
    if rec["vrt_http"]["content_length"] and len(data) != rec["vrt_http"]["content_length"]:
        raise RuntimeError(f"{url}: received {len(data)} bytes, HEAD said {rec['vrt_http']['content_length']}")
    rec["vrt_sha256"], rec["vrt_bytes"] = hashlib.sha256(data).hexdigest(), len(data)
    src, mem = open_vrt(url, data)
    gt = src.GetGeoTransform()
    b = src.GetRasterBand(1)
    rec["source"] = {"geotransform": list(gt), "size": [src.RasterXSize, src.RasterYSize], "wkt": src.GetProjection(),
                     "data_type": gdal.GetDataTypeName(b.DataType), "nodata": b.GetNoDataValue(),
                     "scale": b.GetScale(), "offset": b.GetOffset(), "unit": b.GetUnitType(),
                     "metadata": {k: v for k, v in src.GetMetadata().items() if k in ("Code_version", "Outputs_version", "Model",
                                                                                      "WoSIS_version", "Transformation")}}
    if not (gt[1] == LATTICE_M and gt[5] == -LATTICE_M and gt[2] == gt[4] == 0.0
            and (gt[0] / LATTICE_M).is_integer() and (gt[3] / LATTICE_M).is_integer()):
        raise RuntimeError(f"{url}: source grid is not the 250 m lattice anchored on multiples of 250 m: {gt}")
    for county, ext in windows_wgs84.items():
        win = lattice_window(ext, gt)
        rel = want[county]
        out = root / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".tif.part")
        gdal.Translate(str(tmp), src, srcWin=list(win), format="GTiff", creationOptions=CREATION)
        dst = gdal.Open(str(tmp))
        dgt = dst.GetGeoTransform()
        expect = (gt[0] + win[0] * LATTICE_M, LATTICE_M, 0.0, gt[3] - win[1] * LATTICE_M, 0.0, -LATTICE_M)
        a = dst.GetRasterBand(1).ReadAsArray()
        s = b.ReadAsArray(*win)
        same = bool(np.array_equal(a, s))
        dnod = dst.GetRasterBand(1).GetNoDataValue()
        dst = None
        if tuple(dgt) != expect or not same or dnod != b.GetNoDataValue():
            os.remove(tmp)
            raise RuntimeError(f"{rel}: window copy check failed (geotransform {dgt} vs {expect}, identical={same}, nodata {dnod})")
        os.replace(tmp, out)
        rec["outputs"][county] = {"path": rel, "src_window": list(win), "bounds_igh": window_bounds(gt, win),
                                  "geotransform": list(expect), "bytes": out.stat().st_size, "sha256": _sha(out),
                                  "cells": int(a.size), "nodata_cells": int((a == b.GetNoDataValue()).sum()),
                                  "identical_to_source_window": same}
    src = None
    gdal.Unlink(mem)
    rec["seconds"] = time.monotonic() - t0
    return rec


def _write_record(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.part")
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    os.replace(tmp, path)


def acquire(root: Path, droot: Path, workers: int = 8) -> dict:
    """Acquire the 252 native-lattice outputs for the corrected extents (registered in the derived area)."""
    for k, v in GDAL_HTTP.items():
        gdal.SetConfigOption(k, v)
    v = derived.verify(droot, spec.EXTENTS_PRODUCT)
    if not v["registered"] or v["missing"] or v["mismatched"]:
        raise RuntimeError("the corrected processing extents are not registered/intact in the derived area: run build-extents")
    ext, _ = extents.load_corrected(droot)
    rec_path = root / RECORD
    prev = json.loads(rec_path.read_text()) if rec_path.exists() else {}
    done = {o["path"]: o for L in prev.get("layers", {}).values() for o in L.get("outputs", {}).values()}
    done["_layers"] = prev.get("layers", {})
    t0, n0 = time.monotonic(), _net_bytes()
    jobs = [(p, d, s) for p in spec.SOIL_PROPERTIES for d in spec.SOIL_DEPTHS for s in spec.SOIL_STATS]
    layers, errors = {}, {}
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(_one_layer, root, p, d, s, ext, done): f"{p}_{d}_{s}" for p, d, s in jobs}
        for f in cf.as_completed(futs):
            try:
                layers[futs[f]] = f.result()
                _write_record(rec_path, {**prev, "status": "IN_PROGRESS",
                                         "layers": dict(sorted({**prev.get("layers", {}), **layers}.items()))})
            except Exception as exc:     # noqa: BLE001 — recorded; the layer is retried on the next run
                errors[futs[f]] = f"{type(exc).__name__}: {exc}"
    outs = [o for L in layers.values() for o in L.get("outputs", {}).values()]
    doc = {"command": "acquire-soilgrids", "format": "pe-m3-soilgrids-native/1",
           "retrieved_utc": prev.get("retrieved_utc") if not [L for L in layers.values() if not L.get("resumed")]
           else datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "provider": "ISRIC — World Soil Information", "service": f"{BASE_URL} (SoilGrids 2.0 global VRT mosaics, WebDAV)",
           "method": __doc__.split("\n\n")[1].replace("\n", " "),
           "extents_product": v["record"]["files"], "software": derived.software(),
           "layers": dict(sorted({**prev.get("layers", {}), **layers}.items())), "errors": errors,
           "summary": {"layers": len(layers), "outputs": len(outs), "errors": len(errors),
                       "output_bytes": sum(o["bytes"] for o in outs),
                       "vrt_bytes": sum(L.get("vrt_bytes", 0) for L in layers.values() if not L.get("resumed")),
                       "tile_bytes_note": "tile bytes are not separately counted by GDAL; see host_network_rx_bytes",
                       "host_network_rx_bytes": _net_bytes() - n0, "seconds": time.monotonic() - t0}}
    doc["status"] = "OK" if not errors and len(outs) == len(jobs) * len(spec.COUNTIES) else "INCOMPLETE"
    _write_record(rec_path, doc)
    return doc


# ---- provider valid-data mask verification (owner decision: the provider mask is the NoData acceptance reference) ----

MASK_RECORD = f"{OUT_DIR}/_provenance/provider-mask-verification.json"


def _verify_layer(root: Path, prop: str, depth: str, stat: str) -> dict:
    url = layer_url(prop, depth, stat)
    data = _download(url)
    src, mem = open_vrt(url, data)
    b = src.GetRasterBand(1)
    snod = b.GetNoDataValue()
    gt = src.GetGeoTransform()
    out = {"layer": f"{prop}_{depth}_{stat}", "vrt_url": url, "vrt_sha256": hashlib.sha256(data).hexdigest(), "provider_nodata": snod,
           "outputs": {}}
    for cty in spec.COUNTIES:
        rel = f"{OUT_DIR}/{spec.COUNTY_SLUG[cty]}/{prop}_{depth}_{stat}.tif"
        ds = gdal.Open(str(root / rel))
        g = ds.GetGeoTransform()
        t = ds.GetRasterBand(1).ReadAsArray()
        tnod = ds.GetRasterBand(1).GetNoDataValue()
        ds = None
        xoff, yoff = (g[0] - gt[0]) / LATTICE_M, (gt[3] - g[3]) / LATTICE_M
        if not (xoff.is_integer() and yoff.is_integer()):
            raise RuntimeError(f"{rel}: not on the provider lattice")
        s = b.ReadAsArray(int(xoff), int(yoff), t.shape[1], t.shape[0])
        smask, tmask = s == snod, t == tnod
        out["outputs"][cty] = {
            "path": rel, "sha256": _sha(root / rel), "src_window": [int(xoff), int(yoff), t.shape[1], t.shape[0]],
            "cells": int(t.size), "identical_cells": int((s == t).sum()), "cell_for_cell_identical": bool(np.array_equal(s, t)),
            "provider_nodata_cells": int(smask.sum()), "target_nodata_cells": int(tmask.sum()),
            "target_nodata_where_provider_valid": int((tmask & ~smask).sum()),
            "target_valid_where_provider_nodata": int((~tmask & smask).sum()),
            "valid_zero_cells_preserved": int(((t == 0) & ~tmask & (s == 0)).sum()),
            "declared_nodata_equal": tnod == snod}
    src = None
    gdal.Unlink(mem)
    return out


def verify_masks(root: Path, workers: int = 8) -> dict:
    """Second, independent pass over every native output against the provider's source grid (network)."""
    for k, v in GDAL_HTTP.items():
        gdal.SetConfigOption(k, v)
    path = root / MASK_RECORD
    prev = json.loads(path.read_text()) if path.exists() else {}
    layers = dict(prev.get("layers", {}))
    todo = [(p, d, s) for p in spec.SOIL_PROPERTIES for d in spec.SOIL_DEPTHS for s in spec.SOIL_STATS
            if not (f"{p}_{d}_{s}" in layers and all(
                (root / o["path"]).is_file() and _sha(root / o["path"]) == o["sha256"] for o in layers[f"{p}_{d}_{s}"]["outputs"].values()))]
    t0, errors = time.monotonic(), {}
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(_verify_layer, root, p, d, s): f"{p}_{d}_{s}" for p, d, s in todo}
        for f in cf.as_completed(futs):
            try:
                layers[futs[f]] = f.result()
                _write_record(path, {"status": "IN_PROGRESS", "layers": dict(sorted(layers.items()))})
            except Exception as exc:     # noqa: BLE001
                errors[futs[f]] = f"{type(exc).__name__}: {exc}"
    outs = [o for L in layers.values() for o in L["outputs"].values()]
    doc = {"format": "pe-m3-soilgrids-provider-mask/1", "command": "verify-soilgrids",
           "verified_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "method": "each output re-read against a fresh download of its provider VRT: cell-for-cell equality, provider vs target "
                     "NoData masks, valid zeros", "software": derived.software(), "layers": dict(sorted(layers.items())),
           "errors": errors,
           "summary": {"outputs": len(outs), "cell_for_cell_identical": sum(o["cell_for_cell_identical"] for o in outs),
                       "target_nodata_where_provider_valid": sum(o["target_nodata_where_provider_valid"] for o in outs),
                       "target_valid_where_provider_nodata": sum(o["target_valid_where_provider_nodata"] for o in outs),
                       "valid_zero_cells_preserved": sum(o["valid_zero_cells_preserved"] for o in outs),
                       "seconds": time.monotonic() - t0}}
    doc["status"] = "OK" if not errors and len(outs) == 3 * len(spec.SOIL_PROPERTIES) * len(spec.SOIL_DEPTHS) * len(spec.SOIL_STATS) else "INCOMPLETE"
    _write_record(path, doc)
    return doc
