"""The landslide screening run: accepted M3 surface model + slope → terrain factor layers and one unitless screening
index per county → COGs, a static STAC catalogue, a checksummed manifest and the twin-ingestion bundle.

Inputs (read-only; verified against the M3 derived manifest before use — `flood.pipeline.load_m3`, the reader M8 uses):
  * the metric surface model and its slope per county (EPSG:32737, 30 m; `dev/m3qa/slope.py`) — a Digital SURFACE
    Model: buildings and canopy are in it. The slope is the M3 product, reused as it is;
  * the corrected processing extents (county ∪ Level-12 upstream catchments + 2 km, ADR-0012 union policy) and the
    selected catchments. The county boundary is NEVER used to clip; when given it is used only to count cells.
Nothing else is read: no land cover, soil, rainfall or geology (spec.INPUT_DECISIONS says why, per dataset), and no
landslide inventory — none exists. Nothing is trained. Nothing is downloaded.

Rules of the run:
  * CRS is verified, never assumed: a raster that declares no CRS, an unreadable CRS or anything but EPSG:32737 stops
    the run (m3qa.geo.require_crs). Surface model and slope must be on ONE grid (same geotransform and size).
  * No resampling at all: every output is on the M3 30 m grid, cell for cell.
  * NoData stays NoData (−9999 in the files, NaN in memory): a missing height is never zero, and a cell without a
    value is never "stable" or "low". Every layer reports its valid and missing cells per county.

Output (a NEW directory per run, never an M3 or M8 area):  OUT/runs/<run id>/
    <county>/<layer>_<county>_epsg32737_30m.tif     Float32 COG, NoData −9999, unit in the band, labels in the tags
    stac/…                                          static STAC 1.0 catalogue (relative hrefs)
    landslide-manifest.json                         every file with size and SHA-256, inputs, parameters, software
    landslide-bundle.json                           pe-landslide-bundle/1 for `python -m PE.twin.ingest_landslide`
    run-log.json                                    wall-clock times (the only file that differs between two runs)

The run id is the SHA-256 of the model version, the parameters and the checksums of every input: the same inputs give
the same run id and byte-identical files; an existing run directory is verified against the new result, never
overwritten with something else.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
from osgeo import gdal, ogr, osr

from flood import pipeline as m8                 # load_m3: the verified reader of the accepted M3 derived products
from m3qa import geo

from . import MODEL_ID, MODEL_VERSION, TOOL, spec, terrain

gdal.UseExceptions()
COG_OPTIONS = ["COMPRESS=DEFLATE", "PREDICTOR=YES", "BLOCKSIZE=512", "OVERVIEWS=AUTO", "OVERVIEW_RESAMPLING=NEAREST",
               "NUM_THREADS=1"]
STAC_EXT = ["https://stac-extensions.github.io/projection/v1.1.0/schema.json",
            "https://stac-extensions.github.io/raster/v1.1.0/schema.json",
            "https://stac-extensions.github.io/file/v2.1.0/schema.json"]
PERCENTILES = (5, 25, 50, 75, 95, 99)
SECTORS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
FIRST_COUNTY = "Nakuru"                      # 07 M9 row: the Nakuru escarpments are processed and analysed first
sha256_file = m8.sha256_file
body_sha256 = m8.body_sha256


class Refused(RuntimeError):
    """An input that cannot be used (missing, modified, no / wrong CRS, wrong grid) — the run stops, nothing is written."""


def default_root() -> Path:
    return Path(os.environ.get("PE_M9_LANDSLIDE_ROOT") or (Path.home() / ".local" / "share" / "pe-m9-landslide"))


def software() -> dict:
    return {"python": ".".join(map(str, __import__("sys").version_info[:3])), "gdal": gdal.__version__, "numpy": np.__version__,
            "proj": ".".join(map(str, (osr.GetPROJVersionMajor(), osr.GetPROJVersionMinor(), osr.GetPROJVersionMicro())))}


def grid_srs() -> osr.SpatialReference:
    return geo.srs_epsg(spec.EPSG)


def county_order(names) -> List[str]:
    names = sorted(names)
    return ([FIRST_COUNTY] if FIRST_COUNTY in names else []) + [n for n in names if n != FIRST_COUNTY]


# ---- inputs ----------------------------------------------------------------------------------------------------------

def load_m3(derived_root: Path) -> dict:
    """The accepted M3 derived products, each verified against the derived manifest (the M8 reader, unchanged)."""
    if m8.spec.M3_PRODUCTS != spec.M3_PRODUCTS:
        raise Refused("the M3 products this run declares are not the products the shared M3 reader verifies")
    try:
        return m8.load_m3(Path(derived_root))
    except m8.Refused as exc:
        raise Refused(str(exc)) from None


def open_grid(path: Path, unit_expected: str) -> dict:
    """An input raster, opened only when it DECLARES EPSG:32737, is north-up with square cells, declares NoData and
    carries the expected unit. Returns the open dataset and its grid facts (no pixel is read here)."""
    name = Path(path).name
    try:
        ds = gdal.Open(str(path))
    except RuntimeError as exc:
        raise Refused(f"{name}: cannot be opened ({str(exc)[:120]})") from None
    try:
        geo.require_crs(ds.GetProjection(), grid_srs(), name)
    except geo.CRSError as exc:
        raise Refused(str(exc)) from None
    gt = ds.GetGeoTransform()
    if gt[2] or gt[4] or abs(gt[1] + gt[5]) > 1e-9 or gt[1] <= 0:
        raise Refused(f"{name}: the grid is rotated or its cells are not square")
    b = ds.GetRasterBand(1)
    if b.GetNoDataValue() is None:
        raise Refused(f"{name}: no NoData value is declared — missing cells could not be told from values")
    if b.GetUnitType() != unit_expected:
        raise Refused(f"{name}: unit {b.GetUnitType()!r}, expected {unit_expected!r}")
    return {"ds": ds, "band": b, "gt": gt, "wkt": ds.GetProjection(), "size": (ds.RasterXSize, ds.RasterYSize),
            "res_m": float(gt[1]), "nodata": float(b.GetNoDataValue()), "name": name}


def _rows(grid: dict, r0: int, r1: int) -> np.ndarray:
    """Rows [r0, r1) as float64 with NaN where the raster has no value."""
    a = grid["band"].ReadAsArray(0, r0, grid["size"][0], r1 - r0).astype(np.float64)
    return np.where(np.isfinite(a) & (a != grid["nodata"]), a, np.nan)


def extent_mask(extent_wgs84: ogr.Geometry, grid: dict) -> np.ndarray:
    """True where the pixel CENTRE lies in the extent. The extent (EPSG:4326 in the M3 product) is transformed to the
    grid CRS explicitly; the raster's declared CRS is verified against it (never assumed)."""
    g = geo.transformed(extent_wgs84, grid_srs())
    try:
        return geo.mask_for_window(g, grid["gt"], grid["size"][0], grid["size"][1], grid["wkt"], geom_srs=grid_srs(),
                                   what=grid["name"])
    except geo.CRSError as exc:
        raise Refused(str(exc)) from None


# ---- one county -------------------------------------------------------------------------------------------------------

def compute_county(dem: dict, slope: dict, in_extent: np.ndarray, *, block_rows: int = spec.BLOCK_ROWS,
                   relief_radius: int = spec.RELIEF_RADIUS_CELLS, weights: Optional[dict] = None) -> dict:
    """Every layer of one county as a float32 array (NaN = no value) and the facts of the computation.

    Row blocks with a halo of `relief_radius` rows: every window is complete at a block seam, so the result does not
    depend on `block_rows`. The domain is: pixel centre in the processing extent AND a valid surface height."""
    if dem["gt"] != slope["gt"] or dem["size"] != slope["size"]:
        raise Refused(f"the slope raster is not on the surface model's grid ({slope['size']} at {slope['gt']} vs "
                      f"{dem['size']} at {dem['gt']}) — refused, nothing is resampled")
    xs, ys = dem["size"]
    if in_extent.shape != (ys, xs):
        raise Refused("the extent mask is not on the surface model's grid")
    res = dem["res_m"]
    weights = dict(weights or spec.INDEX_WEIGHTS)
    window_m = (2 * relief_radius + 1) * res
    halo = max(1, relief_radius)
    layers = {k: np.full((ys, xs), np.nan, dtype=np.float32) for k in spec.LAYERS}
    slope_all = np.full((ys, xs), np.nan, dtype=np.float32)
    z_all = np.full((ys, xs), np.nan, dtype=np.float32)
    domain = np.zeros((ys, xs), dtype=bool)
    zero_gradient = 0
    worst, mask_diff, compared = 0.0, 0, 0
    for r0 in range(0, ys, block_rows):
        r1 = min(ys, r0 + block_rows)
        h0, h1 = max(0, r0 - halo), min(ys, r1 + halo)
        z = _rows(dem, h0, h1)
        cut = slice(r0 - h0, r0 - h0 + (r1 - r0))
        gx, gy = terrain.horn_gradient(z, res, res)
        gx, gy = gx[cut], gy[cut]
        prof, plan = terrain.curvatures(z, res, res)
        prof, plan = prof[cut], plan[cut]
        relief = terrain.local_relief(z, relief_radius)[cut]
        zb = z[cut]
        del z
        dom = in_extent[r0:r1] & np.isfinite(zb)
        s = _rows(slope, r0, r1)
        # the slope product must BE the slope of this surface model: checked on every cell, not sampled
        mine = terrain.slope_from_gradient(gx, gy)
        both = np.isfinite(mine) & np.isfinite(s)
        if both.any():
            worst = max(worst, float(np.abs(mine[both] - s[both]).max()))
        compared += int(both.sum())
        mask_diff += int((np.isfinite(mine) != np.isfinite(s)).sum())
        asp = terrain.aspect(gx, gy)
        with np.errstate(invalid="ignore"):
            zero_gradient += int((dom & (gx == 0) & (gy == 0)).sum())
        idx = terrain.screening_index(s, relief, plan, cell_m=res, window_m=window_m, weights=weights)
        for key, arr in (("landslide_factor_aspect", asp), ("landslide_factor_profile_curvature", prof),
                         ("landslide_factor_plan_curvature", plan), ("landslide_factor_local_relief", relief),
                         (spec.INDEX_LAYER, idx)):
            layers[key][r0:r1] = np.where(dom, arr, np.nan)
        slope_all[r0:r1] = np.where(dom, s, np.nan)
        z_all[r0:r1] = np.where(dom, zb, np.nan)
        domain[r0:r1] = dom
    if not domain.any():
        raise Refused("no valid surface cell inside the processing extent")
    if worst > spec.SLOPE_CONSISTENCY_TOL_DEG or mask_diff:
        raise Refused(f"the slope raster is not the Horn slope of the surface model it is paired with (largest difference "
                      f"{worst:.6f}°, {mask_diff} cells valid in one and missing in the other) — inputs are not aligned")
    facts = {"grid_cells": int(xs * ys), "extent_cells": int(in_extent.sum()), "domain_cells": int(domain.sum()),
             "extent_cells_without_surface": int(in_extent.sum() - domain.sum()),
             "raster_cells_outside_extent": int(xs * ys - in_extent.sum()),
             "zero_gradient_cells_in_domain": zero_gradient, "clipped_at_county_boundary": False,
             "slope_product_check": {"rule": "the M3 slope equals Horn's slope of the M3 surface model on every cell",
                                     "cells_compared": compared, "largest_abs_difference_deg": worst,
                                     "cells_valid_in_only_one": mask_diff, "tolerance_deg": spec.SLOPE_CONSISTENCY_TOL_DEG}}
    return {"layers": layers, "slope": slope_all, "height": z_all, "domain": domain, "facts": facts}


def _stats(arr: np.ndarray, domain_cells: int, *, circular: bool = False) -> dict:
    v = arr[np.isfinite(arr)].astype(np.float64)
    out = {"valid_cells": int(v.size), "domain_cells": int(domain_cells),
           "nodata_cells_in_domain": int(domain_cells - v.size),
           "valid_fraction_of_domain": float(v.size / max(1, int(domain_cells))),
           "nodata_percent_of_domain": float(100.0 * (domain_cells - v.size) / max(1, int(domain_cells))),
           "min": float(v.min()) if v.size else None, "max": float(v.max()) if v.size else None}
    if circular:                                 # a direction has no arithmetic mean: counts per 45° sector instead
        if v.size:
            k = (np.floor((v + 22.5) / 45.0).astype(np.int64)) % 8
            n = np.bincount(k, minlength=8)
            out["sector_cells"] = {SECTORS[i]: int(n[i]) for i in range(8)}
        else:
            out["sector_cells"] = None
        return out
    out.update({"mean": float(v.mean()) if v.size else None, "std": float(v.std()) if v.size else None,
                "percentiles": {f"p{q:02d}": float(x) for q, x in zip(PERCENTILES, np.percentile(v, PERCENTILES))} if v.size else None})
    return out


def _brief(arr: np.ndarray, mask: np.ndarray) -> dict:
    v = arr[mask & np.isfinite(arr)].astype(np.float64)
    if not v.size:
        return {"valid_cells": 0, "min": None, "max": None, "mean": None, "p50": None, "p95": None}
    return {"valid_cells": int(v.size), "min": float(v.min()), "max": float(v.max()), "mean": float(v.mean()),
            "p50": float(np.percentile(v, 50)), "p95": float(np.percentile(v, 95))}


def slope_table(slope: np.ndarray, cell_km2: float) -> dict:
    """Cells and area at or above each reporting bin of the M3 slope. Reporting bins — NOT hazard classes."""
    v = slope[np.isfinite(slope)]
    return {"note": "reporting bins of the M3 slope of the surface model — not hazard or risk classes",
            "at_or_above_deg": [{"slope_deg": float(t), "cells": int((v >= t).sum()), "area_km2": float((v >= t).sum() * cell_km2),
                                 "percent_of_valid_slope_cells": float(100.0 * (v >= t).sum() / max(1, v.size))}
                                for t in spec.SLOPE_REPORT_BINS_DEG]}


def steep_summary(res: dict, cell_km2: float, grid: dict) -> dict:
    """Statistics over the STEEP-TERRAIN PORTION of a county, defined from its own data: the domain cells whose M3
    slope is at or above the county's own 95th-percentile slope. A descriptive subset — not a mapped escarpment, not
    a hazard zone, not a class."""
    slope = res["slope"]
    v = slope[np.isfinite(slope)]
    if not v.size:
        return {"definition": None, "cells": 0}
    t = float(np.percentile(v, spec.STEEP_PERCENTILE))
    with np.errstate(invalid="ignore"):
        steep = slope >= t
    rows = np.flatnonzero(steep.any(axis=1))
    cols = np.flatnonzero(steep.any(axis=0))
    gt = grid["gt"]
    box = _bbox_wgs84((gt[0] + cols[0] * gt[1], gt[3] + (rows[-1] + 1) * gt[5], gt[0] + (cols[-1] + 1) * gt[1], gt[3] + rows[0] * gt[5]))
    asp = res["layers"]["landslide_factor_aspect"]
    return {"definition": f"domain cells whose M3 slope is at or above the county's own {spec.STEEP_PERCENTILE:g}th-percentile "
                          f"slope ({t:.4f}°) — a descriptive subset derived from the data, not a mapped escarpment, not a "
                          f"hazard zone and not a class",
            "slope_threshold_deg": t, "cells": int(steep.sum()), "area_km2": float(steep.sum() * cell_km2),
            "bbox_wgs84": box, "surface_height_m": _brief(res["height"], steep), "slope_deg": _brief(slope, steep),
            "local_relief_m": _brief(res["layers"]["landslide_factor_local_relief"], steep),
            "plan_curvature_per_m": _brief(res["layers"]["landslide_factor_plan_curvature"], steep),
            "profile_curvature_per_m": _brief(res["layers"]["landslide_factor_profile_curvature"], steep),
            "screening_index": _brief(res["layers"][spec.INDEX_LAYER], steep),
            "aspect_sector_cells": _stats(np.where(steep, asp, np.nan), int(steep.sum()), circular=True)["sector_cells"],
            "cells_without_index": int((steep & ~np.isfinite(res["layers"][spec.INDEX_LAYER])).sum())}


def write_cog(path: Path, arr: np.ndarray, grid: dict, *, unit: str, tags: dict) -> None:
    xs, ys = grid["size"]
    mem = gdal.GetDriverByName("MEM").Create("", xs, ys, 1, gdal.GDT_Float32)
    mem.SetGeoTransform(grid["gt"])
    mem.SetProjection(grid["wkt"])
    b = mem.GetRasterBand(1)
    b.SetNoDataValue(spec.NODATA)
    b.SetUnitType(unit)
    b.WriteArray(np.where(np.isfinite(arr), arr, np.float32(spec.NODATA)).astype(np.float32))
    mem.SetMetadata({k: str(v) for k, v in sorted(tags.items())})
    path.parent.mkdir(parents=True, exist_ok=True)
    gdal.Translate(str(path), mem, format="COG", creationOptions=COG_OPTIONS)
    aux = Path(str(path) + ".aux.xml")
    if aux.exists():
        aux.unlink()


def _bbox_wgs84(bounds) -> List[float]:
    """west, south, east, north (EPSG:4326) of a rectangle (xmin, ymin, xmax, ymax) given in the grid CRS."""
    x0, y0, x1, y1 = bounds
    ring = ogr.Geometry(ogr.wkbLinearRing)
    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)):
        ring.AddPoint_2D(x, y)
    p = ogr.Geometry(ogr.wkbPolygon)
    p.AddGeometry(ring)
    p.Segmentize(max(abs(x1 - x0), abs(y1 - y0)) / 64.0)
    e = geo.transformed(p, geo.srs_epsg(4326), grid_srs()).GetEnvelope()
    return [e[0], e[2], e[1], e[3]]


def grid_bbox_wgs84(grid: dict) -> List[float]:
    xs, ys = grid["size"]
    gt = grid["gt"]
    return _bbox_wgs84((gt[0], gt[3] + ys * gt[5], gt[0] + xs * gt[1], gt[3]))


def resolution_label(res_m: float) -> str:
    return "regional" if res_m >= spec.REGIONAL_FROM_M else "local"


def validation_block() -> dict:
    """What every product says about validation in this version: nothing is verified, and why."""
    return {"status": spec.VALIDATION_NOT_VERIFIED, "gate": spec.VALIDATION_GATE, "evidence_class": "none", "auc": None,
            "method": "ROC AUC of the screening index against a held-out landslide inventory (05 §6.7, provisional "
                      "target ≥ 0.75; dev/landslide/validation.py)",
            "reason": "no independent, authorised landslide inventory is available (DS-LS-004 unavailable; DS-LS-001 / "
                      "DS-LS-002 not acquired): no observation exists to compare with"}


# ---- the run ---------------------------------------------------------------------------------------------------------

def parameters(names: List[str]) -> dict:
    return {"crs": spec.CRS, "nodata": spec.NODATA, "counties": names, "resampling": "none — every output is on the M3 30 m grid",
            "domain": "valid surface cells whose centre lies in the M3 processing extent (county ∪ Level-12 upstream "
                      "catchments + 2 km); never clipped at the county boundary",
            "slope": "the M3 slope product (Horn 1981, degrees), reused; checked cell by cell against Horn's slope of the "
                     "surface model",
            "aspect": "atan2 of the Horn (1981) derivatives; degrees clockwise from grid north; no value where the gradient is zero",
            "curvature": "Zevenbergen & Thorne (1987) 3 × 3 second derivatives; profile = along the slope direction, plan = "
                         "across it; positive = concave / convergent; no value where the gradient is zero",
            "relief_radius_cells": spec.RELIEF_RADIUS_CELLS, "edge_rule": "a cell whose window leaves the raster or holds a "
                                                                          "missing height has no value",
            "index_formula": spec.INDEX_FORMULA, "index_weights": dict(spec.INDEX_WEIGHTS),
            "index_weights_status": "engineering assumptions — not calibrated, not trained, not Owner-approved",
            "steep_percentile": spec.STEEP_PERCENTILE, "slope_report_bins_deg": list(spec.SLOPE_REPORT_BINS_DEG),
            "slope_consistency_tolerance_deg": spec.SLOPE_CONSISTENCY_TOL_DEG, "block_rows": spec.BLOCK_ROWS,
            "cog": COG_OPTIONS}


def run(derived_root: Path, out_root: Path, *, counties: Optional[List[str]] = None,
        county_boundaries: Optional[Dict[str, ogr.Geometry]] = None, county_boundary_input: Optional[dict] = None,
        protected_roots: Optional[List[Path]] = None, log=lambda *_: None) -> dict:
    """Runs the screening for `counties` (default: every county of the processing extents, Nakuru first).
    `county_boundaries` (WGS84 geometries by county) are used ONLY to count cells inside / outside — never to clip.
    `protected_roots`: further accepted areas (the M3 inputs, the M8 products) the output may not be written into."""
    t_all = time.monotonic()
    out_abs = Path(out_root).resolve()
    for root in [derived_root] + list(protected_roots or []):
        r = Path(root).resolve()
        if out_abs == r or r in out_abs.parents:
            raise Refused(f"the output root is inside {r}: landslide products are written to their own directory, never "
                          f"into an accepted input area or another milestone's products")
    m3 = load_m3(Path(derived_root))
    names = county_order(m3["counties"]) if not counties else county_order(counties)
    unknown = [c for c in names if c not in m3["counties"]]
    if unknown:
        raise Refused(f"no processing extent for {unknown}")
    params = parameters(names)
    inputs = sorted(m3["inputs"] + ([county_boundary_input] if county_boundary_input else []), key=lambda i: i["path"])
    run_key = {"model": [MODEL_ID, MODEL_VERSION], "parameters": params, "inputs": [[i["path"], i["sha256"]] for i in inputs]}
    run_id = "m9l-" + hashlib.sha256(json.dumps(run_key, sort_keys=True).encode()).hexdigest()[:20]
    final = Path(out_root) / "runs" / run_id
    work = Path(out_root) / "runs" / f".{run_id}.partial"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    products, county_records, timings = [], {}, {}
    shared = [i["path"] for i in m3["inputs"] if i["role"] in ("m3_extents", "m3_catchments")]
    try:
        for county in names:
            t0 = time.monotonic()
            c = m3["counties"][county]
            slug = county.lower()
            dem, slope = open_grid(c["dem"], "metre"), open_grid(c["slope"], "degree")
            label = resolution_label(dem["res_m"])
            cell_km2 = dem["res_m"] * dem["res_m"] / 1e6
            in_extent = extent_mask(c["extent"], dem)
            log(f"{county}: grid {dem['size'][0]}x{dem['size'][1]} at {dem['res_m']:g} m ({label}); "
                f"{int(in_extent.sum())} cells in the processing extent")
            res = compute_county(dem, slope, in_extent)
            del in_extent
            n_domain = res["facts"]["domain_cells"]
            bbox = grid_bbox_wgs84(dem)
            for layer in spec.LAYERS:
                L = spec.LAYERS[layer]
                arr = res["layers"][layer]
                rel = f"{slug}/{layer}_{slug}_epsg{spec.EPSG}_{dem['res_m']:g}m.tif"
                limitations = list(spec.COMMON_LIMITATIONS) + list(L["limitations"])
                write_cog(work / rel, arr, dem, unit=L["units"], tags={
                    "PE_PRODUCT_CLASS": "REGIONAL · PROVISIONAL · UNVALIDATED screening — not a probability of occurrence, "
                                        "not a hazard classification, not a site-level assessment",
                    "PE_LABELS": ", ".join(spec.LABELS), "PE_LAYER": layer, "PE_KIND": L["kind"], "PE_RUN_ID": run_id,
                    "PE_MODEL": f"{MODEL_ID} {MODEL_VERSION}", "PE_UNITS": L["units"], "PE_QUANTITY": L["quantity"],
                    "PE_SCENARIO": spec.SCENARIO["id"], "PE_EPOCH": f"{spec.TERRAIN_EPOCH[0]}/{spec.TERRAIN_EPOCH[1]}",
                    "PE_VALIDATION": spec.VALIDATION_GATE, "PE_CALIBRATION": "none — weights are engineering assumptions",
                    "PE_RESOLUTION_LABEL": label, "PE_COUNTY": county, "PE_SURFACE": spec.SURFACE,
                    "PE_NODATA_MEANING": "no value — NOT stable ground, NOT low susceptibility"})
                p = work / rel
                rec = {
                    "layer": layer, "kind": L["kind"], "title": L["title"], "quantity": L["quantity"], "county": county,
                    "county_iso": c["iso"], "path": rel, "sha256": sha256_file(p), "bytes": p.stat().st_size,
                    "storage_area": spec.STORAGE_AREA, "crs": spec.CRS, "resolution_m": dem["res_m"], "resolution_label": label,
                    "units": L["units"], "nodata": spec.NODATA, "data_type": "float32", "bbox_wgs84": bbox,
                    "grid": {"origin": [dem["gt"][0], dem["gt"][3]], "size": list(dem["size"]), "pixel_m": [dem["gt"][1], -dem["gt"][5]]},
                    "product_class": spec.PRODUCT_CLASS, "labels": list(spec.LABELS), "surface": spec.SURFACE,
                    "scenario": dict(spec.SCENARIO), "scenario_date": list(spec.TERRAIN_EPOCH),
                    "validation": validation_block(), "statements": dict(spec.STATEMENTS),
                    "coverage_state": "processed_awaiting_qc", "limitations": limitations,
                    "model": {"id": MODEL_ID, "version": MODEL_VERSION}, "run_id": run_id,
                    "inputs": sorted([f"m3-derived:{c['dem_rel']}", f"m3-derived:{c['slope_rel']}"] + shared),
                    "extent": {"kind": "M3 processing extent (county ∪ Level-12 upstream catchments + 2 km)",
                               "product_id": spec.M3_PRODUCTS["extents"], "basins": c["extent_basins"],
                               "clipped_at_county_boundary": False},
                    "stats": _stats(arr, n_domain, circular=layer == "landslide_factor_aspect")}
                if layer == spec.INDEX_LAYER:
                    rec["method"] = {"formula": spec.INDEX_FORMULA, "weights": dict(spec.INDEX_WEIGHTS),
                                     "weights_status": "engineering assumptions — not calibrated, not trained",
                                     "basis": list(spec.INDEX_BASIS), "range": [0.0, 1.0]}
                products.append(rec)
            record = {"iso": c["iso"], "grid": {"size": list(dem["size"]), "resolution_m": dem["res_m"],
                                                "origin": [dem["gt"][0], dem["gt"][3]], "crs": spec.CRS},
                      "resolution_label": label, "basin_ids": c["basin_ids"], **res["facts"],
                      "domain_area_km2": float(n_domain * cell_km2),
                      "nodata_percent_of_extent": float(100.0 * res["facts"]["extent_cells_without_surface"]
                                                        / max(1, res["facts"]["extent_cells"])),
                      "surface_height_m": _stats(res["height"], n_domain),
                      "slope_deg": _stats(res["slope"], n_domain), "slope_table": slope_table(res["slope"], cell_km2),
                      "steep_terrain": steep_summary(res, cell_km2, dem)}
            if county_boundaries and county in county_boundaries:
                inside = extent_mask(county_boundaries[county], dem) & res["domain"]
                record["county_boundary_context"] = {
                    "note": "counted only — the computation is not clipped at the county boundary",
                    "domain_cells_in_county": int(inside.sum()), "domain_cells_outside_county": int(n_domain - inside.sum()),
                    "slope_deg_in_county": _brief(res["slope"], inside),
                    "screening_index_in_county": _brief(res["layers"][spec.INDEX_LAYER], inside)}
                del inside
            county_records[county] = record
            timings[county] = round(time.monotonic() - t0, 1)
            log(f"{county}: {n_domain} domain cells; done in {timings[county]} s")
            del res, dem, slope
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)        # nothing half-written is left behind
        raise
    products.sort(key=lambda p: (names.index(p["county"]), p["layer"]))
    stac_files = write_stac(work, run_id, products)
    files = {p["path"]: {"sha256": p["sha256"], "bytes": p["bytes"]} for p in products}
    files.update({rel: {"sha256": sha256_file(work / rel), "bytes": (work / rel).stat().st_size} for rel in stac_files})
    common = {"tool": TOOL, "model": {"id": MODEL_ID, "version": MODEL_VERSION}, "run_id": run_id, "parameters": params,
              "software": software(), "inputs": inputs, "m3_derived_manifest_sha256": m3["manifest_sha256"],
              "counties": county_records, "county_order": names, "labels": list(spec.LABELS),
              "input_decisions": {k: dict(v) for k, v in spec.INPUT_DECISIONS.items()},
              "training": {"performed": False, "reason": "no landslide inventory exists (DS-LS-004): there are no labels"},
              "calibration": {"performed": False, "reason": "no landslide inventory exists: the index weights are "
                                                            "engineering assumptions"},
              "validation": validation_block(),
              "rule": "screening products only: REGIONAL, PROVISIONAL, UNVALIDATED; a cell without a value is missing — "
                      "never stable and never low susceptibility; no classes, no probability"}
    manifest = {"format": spec.MANIFEST_FORMAT, **common, "files": dict(sorted(files.items()))}
    manifest["manifest_sha256"] = body_sha256(manifest, "manifest_sha256")
    bundle = {"format": spec.BUNDLE_FORMAT, **common, "products": products,
              "files": {p["path"]: files[p["path"]] for p in products}}
    bundle["bundle_sha256"] = body_sha256(bundle, "bundle_sha256")
    for name, doc in (("landslide-manifest.json", manifest), ("landslide-bundle.json", bundle)):
        (work / name).write_text(json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    status = "created"
    if final.exists():
        old = json.loads((final / "landslide-manifest.json").read_text(encoding="utf-8"))
        if old.get("manifest_sha256") != manifest["manifest_sha256"]:
            shutil.rmtree(work)
            raise Refused(f"run {run_id} exists in {final} with other content: the same inputs did not reproduce it")
        shutil.rmtree(work)
        status = "reproduced (identical to the existing run directory; nothing replaced)"
    else:
        os.replace(work, final)
        (final / "run-log.json").write_text(json.dumps({
            "run_id": run_id, "finished_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "seconds_total": round(time.monotonic() - t_all, 1), "seconds_per_county": timings}, indent=1) + "\n")
    return {"run_id": run_id, "status": status, "directory": str(final), "manifest_sha256": manifest["manifest_sha256"],
            "bundle": str(final / "landslide-bundle.json"), "bundle_sha256": bundle["bundle_sha256"],
            "products": len(products), "counties": county_records, "county_order": names,
            "seconds_total": round(time.monotonic() - t_all, 1)}


def write_stac(run_dir: Path, run_id: str, products: List[dict]) -> List[str]:
    """Static STAC 1.0 catalogue of the run (ADR-0005). hrefs are RELATIVE: the run directory is self-contained."""
    out = run_dir / "stac"
    out.mkdir(parents=True, exist_ok=True)
    written = []

    def dump(rel: str, doc: dict):
        p = out / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
        written.append(f"stac/{rel}")

    cat = {"type": "Catalog", "stac_version": "1.0.0", "id": f"pe-m9-landslide-{run_id}",
           "description": "PE M9 landslide terrain screening — REGIONAL, PROVISIONAL, UNVALIDATED (static catalogue; "
                          "internal engineering use)", "links": []}
    t0, t1 = f"{spec.TERRAIN_EPOCH[0]}T00:00:00Z", f"{spec.TERRAIN_EPOCH[1]}T00:00:00Z"
    for layer in sorted({p["layer"] for p in products}):
        items = [p for p in products if p["layer"] == layer]
        boxes = [p["bbox_wgs84"] for p in items]
        ids = []
        for p in items:
            iid = Path(p["path"]).stem
            b, g = p["bbox_wgs84"], p["grid"]
            dump(f"{layer}/{iid}.json", {
                "type": "Feature", "stac_version": "1.0.0", "stac_extensions": STAC_EXT, "id": iid, "collection": layer, "bbox": b,
                "geometry": {"type": "Polygon", "coordinates": [[[b[0], b[1]], [b[2], b[1]], [b[2], b[3]], [b[0], b[3]], [b[0], b[1]]]]},
                "properties": {"datetime": None, "start_datetime": t0, "end_datetime": t1, "proj:epsg": spec.EPSG,
                               "proj:shape": [g["size"][1], g["size"][0]],
                               "proj:transform": [g["pixel_m"][0], 0.0, g["origin"][0], 0.0, -g["pixel_m"][1], g["origin"][1]],
                               "pe:product_class": p["product_class"], "pe:labels": p["labels"], "pe:kind": p["kind"],
                               "pe:resolution_label": p["resolution_label"], "pe:county": p["county"], "pe:run_id": run_id,
                               "pe:model": p["model"], "pe:surface": p["surface"], "pe:scenario": p["scenario"],
                               "pe:validation": p["validation"], "pe:statements": p["statements"],
                               "pe:coverage_state": p["coverage_state"], "pe:limitations": p["limitations"],
                               "pe:inputs": p["inputs"], "pe:extent": p["extent"], "pe:method": p.get("method")},
                "assets": {"data": {"href": f"../../{p['path']}", "type": "image/tiff; application=geotiff; profile=cloud-optimized",
                                    "roles": ["data"], "title": p["title"], "file:size": p["bytes"],
                                    "file:checksum": "1220" + p["sha256"],
                                    "raster:bands": [{"data_type": "float32", "nodata": p["nodata"], "unit": p["units"],
                                                      "spatial_resolution": p["resolution_m"]}]}},
                "links": [{"rel": "collection", "href": "collection.json"}, {"rel": "root", "href": "../catalog.json"}]})
            ids.append(iid)
        dump(f"{layer}/collection.json", {
            "type": "Collection", "stac_version": "1.0.0", "id": layer,
            "description": f"{spec.LAYERS[layer]['title']} — REGIONAL, PROVISIONAL, UNVALIDATED ({spec.LAYERS[layer]['kind']})",
            "license": "proprietary", "pe:licence_note": "derived from Copernicus WorldDEM-30 and HydroSHEDS-based extents; "
                                                         "internal engineering use — distribution not cleared",
            "extent": {"spatial": {"bbox": [[min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes),
                                             max(b[3] for b in boxes)]]}, "temporal": {"interval": [[t0, t1]]}},
            "links": [{"rel": "root", "href": "../catalog.json"}] + [{"rel": "item", "href": f"{i}.json"} for i in ids]})
        cat["links"].append({"rel": "child", "href": f"{layer}/collection.json"})
    dump("catalog.json", cat)
    return sorted(written)


def contract_findings(bundle: dict) -> List[str]:
    """What a bundle says about itself that this version never allows: anything but REGIONAL / PROVISIONAL /
    UNVALIDATED, a score, a class, a probability, a validated or calibrated claim."""
    out = []
    for p in bundle.get("products", []):
        tag = f"{p.get('layer')}/{p.get('county')}"
        if list(p.get("labels") or []) != list(spec.LABELS):
            out.append(f"{tag}: labels are not {list(spec.LABELS)}")
        v = p.get("validation") or {}
        if v.get("status") != spec.VALIDATION_NOT_VERIFIED or v.get("auc") is not None or v.get("evidence_class") != "none":
            out.append(f"{tag}: claims a validation result")
        if any(p.get("statements", {}).get(k) is not False for k in spec.STATEMENTS):
            out.append(f"{tag}: does not disclaim probability / classes / calibration / validation")
        if p.get("coverage_state") != "processed_awaiting_qc":
            out.append(f"{tag}: coverage state {p.get('coverage_state')!r}")
        if p.get("resolution_label") != resolution_label(float(p.get("resolution_m") or 0)):
            out.append(f"{tag}: resolution label")
        if (p.get("extent") or {}).get("clipped_at_county_boundary") is not False:
            out.append(f"{tag}: does not state that it is not clipped at the county boundary")
        if any(k in p for k in ("classes", "class_breaks", "thresholds", "probability")):
            out.append(f"{tag}: carries classes, thresholds or a probability")
    for key in ("training", "calibration"):
        if (bundle.get(key) or {}).get("performed") is not False:
            out.append(f"bundle: {key} is not recorded as not performed")
    return out


def verify(run_dir: Path) -> dict:
    """Every file of a run against its manifest; the manifest and the bundle against their own declared SHA-256; the
    bundle against what this version may say about itself."""
    run_dir = Path(run_dir)
    man = json.loads((run_dir / "landslide-manifest.json").read_text(encoding="utf-8"))
    bun = json.loads((run_dir / "landslide-bundle.json").read_text(encoding="utf-8"))
    missing, bad = [], []
    for rel, f in man["files"].items():
        p = run_dir / rel
        if not p.is_file():
            missing.append(rel)
        elif p.stat().st_size != f["bytes"] or sha256_file(p) != f["sha256"]:
            bad.append(rel)
    m_ok = man.get("manifest_sha256") == body_sha256(man, "manifest_sha256")
    b_ok = bun.get("bundle_sha256") == body_sha256(bun, "bundle_sha256")
    agree = all(man["files"].get(rel) == f for rel, f in bun.get("files", {}).items()) and man.get("run_id") == bun.get("run_id")
    findings = contract_findings(bun)
    return {"run_id": man["run_id"], "files": len(man["files"]), "missing": missing, "mismatched": bad,
            "manifest_self_hash_ok": m_ok, "bundle_self_hash_ok": b_ok, "bundle_agrees_with_manifest": agree,
            "contract_findings": findings, "ok": not missing and not bad and m_ok and b_ok and agree and not findings}
