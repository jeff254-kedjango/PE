"""Slope derivatives of the Copernicus DEM GLO-30 — a Digital SURFACE Model: the slope is of the reflective
surface (buildings, canopy included), NOT of bare-earth terrain. Products are named `slope_dsm_…` accordingly.

Architecture followed (no new storage or framework):
  * ADR-0002: planar measurement / grids in EPSG:32737 (UTM 37S, metres); heights EGM2008 (m).
  * ADR-0005 + 02 §5: rasters as COG, indexed by a STATIC STAC 1.0 catalogue. No object-storage provider is
    approved (Q-02 OPEN), so assets live in the M3 derived area with local file:// hrefs — the same convention
    as the M3 source-raster catalogue.
  * 02 §4.6: a derived product declares its output resolution and resampling method.

Method, per county (corrected processing extent):
  1. the 11 GLO-30 tiles are mosaicked as a VRT (adjacent tiles abut: no seam, no overlap);
  2. warped to EPSG:32737 at 30 m on a grid aligned to multiples of 30 m (target-aligned), covering the
     extent's envelope plus a 3-cell margin; bilinear resampling; exact per-pixel transformation (error
     threshold 0); cells without source data are NoData (−9999) — zero is a valid height (sea level);
  3. slope = atan(√(∂z/∂x² + ∂z/∂y²)) in degrees, ∂z/∂x, ∂z/∂y by Horn (1981) on the 3×3 window, horizontal
     spacing from the geotransform (m) and vertical in m (scale 1). A cell is NoData when any of its nine
     cells is NoData / non-finite or it lies on the raster edge (no extrapolation). Computed in row blocks
     with a one-row halo, so the block seams are exact.
  4. Float32 COGs (DEFLATE, predictor 3), unit 'degree', NoData −9999; registered with checksums, inputs,
     parameters and software in the derived manifest, and as STAC items.

Known, quantified limitation: EPSG:32737 grid distances differ from ground distances by the UTM scale factor
(≈ −0.04 % on the central meridian 39°E to ≈ +0.1 % at 36°E), so tan(slope) carries the same relative error
(≤ 0.03° at 45°) — the planar error ADR-0002 accepted and 08 §8 measured.
"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path

import numpy as np
from osgeo import gdal, osr

from . import derived, extents, geo, spec

NODATA = -9999.0
RES_M = 30.0
MARGIN_CELLS = 3
EPSG = 32737
BLOCK_ROWS = 1024
SLOPE_PRODUCT = "m3_slope_dsm_glo30_epsg32737_30m"
DEM_PRODUCT = "m3_dem_glo30_dsm_epsg32737_30m"
# intermediates are written once and read once (into the COG): uncompressed — compression there is pure overhead and
# does not change the final COG, which is encoded from the pixel values
INTERMEDIATE = ["TILED=YES", "COMPRESS=NONE", "BIGTIFF=IF_SAFER"]
# counties built concurrently (1 = sequential); chosen from the alternating benchmark (M3 final evidence)
COUNTY_WORKERS = 1        # sequential: 3 concurrent counties contended with GDAL's own threading (median 34.3 s vs 27.2 s)
COG = ["COMPRESS=DEFLATE", "PREDICTOR=YES", "BLOCKSIZE=512", "OVERVIEWS=AUTO", "RESAMPLING=AVERAGE", "NUM_THREADS=ALL_CPUS"]


def horn_slope(z: np.ndarray, dx: float, dy: float, nodata: float = NODATA) -> np.ndarray:
    """Slope (degrees) by Horn (1981). `z` in metres, dx / dy cell sizes in metres (positive). Edge cells and cells
    with a NoData / non-finite neighbour are NoData."""
    z = z.astype(np.float64)
    bad = ~np.isfinite(z) | (z == nodata)
    out = np.full(z.shape, nodata, dtype=np.float32)
    if z.shape[0] < 3 or z.shape[1] < 3:
        return out
    a, b, c = z[:-2, :-2], z[:-2, 1:-1], z[:-2, 2:]
    d, f = z[1:-1, :-2], z[1:-1, 2:]
    g, h, i = z[2:, :-2], z[2:, 1:-1], z[2:, 2:]
    dzdx = ((c + 2 * f + i) - (a + 2 * d + g)) / (8.0 * dx)
    dzdy = ((g + 2 * h + i) - (a + 2 * b + c)) / (8.0 * dy)
    s = np.degrees(np.arctan(np.sqrt(dzdx * dzdx + dzdy * dzdy)))
    nb = np.zeros_like(bad)
    for r in (0, 1, 2):
        for q in (0, 1, 2):
            nb[1:-1, 1:-1] |= bad[r:r + z.shape[0] - 2, q:q + z.shape[1] - 2]
    inner = out[1:-1, 1:-1]
    with np.errstate(invalid="ignore"):
        inner[:] = np.where(nb[1:-1, 1:-1] | ~np.isfinite(s), nodata, s).astype(np.float32)
    return out


def slope_file(dem_path: Path, out_tif: Path, block_rows: int = BLOCK_ROWS) -> dict:
    """Streaming Horn slope of a metric DEM GeoTIFF into a GeoTIFF (same grid). Exact across block seams."""
    src = gdal.Open(str(dem_path))
    b = src.GetRasterBand(1)
    gt = src.GetGeoTransform()
    if gt[2] or gt[4]:
        raise ValueError("rotated grids are not supported")
    dx, dy = abs(gt[1]), abs(gt[5])
    nod = b.GetNoDataValue()
    nod = NODATA if nod is None else nod
    xs, ys = src.RasterXSize, src.RasterYSize
    dst = gdal.GetDriverByName("GTiff").Create(str(out_tif), xs, ys, 1, gdal.GDT_Float32, INTERMEDIATE)
    dst.SetGeoTransform(gt)
    dst.SetProjection(src.GetProjection())
    ob = dst.GetRasterBand(1)
    ob.SetNoDataValue(NODATA)
    ob.SetUnitType("degree")
    for r0 in range(0, ys, block_rows):
        r1 = min(ys, r0 + block_rows)
        h0, h1 = max(0, r0 - 1), min(ys, r1 + 1)
        z = b.ReadAsArray(0, h0, xs, h1 - h0)
        s = horn_slope(np.where(z == nod, NODATA, z), dx, dy)
        if h0 == r0 and r0 != 0:
            raise AssertionError("halo")
        top = r0 - h0
        blk = s[top:top + (r1 - r0)]
        # a halo row that is a raster edge stays NoData; a halo row inside the raster made the block-edge rows exact
        ob.WriteArray(blk, 0, r0)
    dst.FlushCache()
    dst = src = None
    return {"dx_m": dx, "dy_m": dy, "size": [xs, ys]}


def _to_cog(src: Path, dst: Path, resampling: str) -> None:
    opts = [o if not o.startswith("RESAMPLING=") else f"RESAMPLING={resampling}" for o in COG]
    gdal.Translate(str(dst), str(src), format="COG", creationOptions=opts)


def grid_for(extent_wgs84) -> tuple:
    """outputBounds (xmin, ymin, xmax, ymax) in EPSG:32737 on multiples of 30 m covering the extent + margin."""
    utm = geo.srs_epsg(EPSG)
    e = geo.transformed(extent_wgs84, utm).GetEnvelope()
    m = MARGIN_CELLS * RES_M
    return (math.floor((e[0] - m) / RES_M) * RES_M, math.floor((e[2] - m) / RES_M) * RES_M,
            math.ceil((e[1] + m) / RES_M) * RES_M, math.ceil((e[3] + m) / RES_M) * RES_M)


def build(root: Path, droot: Path) -> dict:
    t_all = time.monotonic()
    v = derived.verify(droot, spec.EXTENTS_PRODUCT)
    if not v["registered"] or v["missing"] or v["mismatched"]:
        raise RuntimeError("corrected processing extents missing or modified in the derived area: run build-extents")
    ext, _ = extents.load_corrected(droot)
    manifest = json.loads((root / "manifest.json").read_text())
    tiles = sorted(p for p, r in manifest["files"].items() if r.get("dataset_id") == "copernicus_dem_glo30_public")
    inputs = {}
    for rel in tiles:
        sha = derived.sha256_file(root / rel)
        if sha != manifest["files"][rel]["sha256"]:
            raise RuntimeError(f"{rel}: DEM tile does not match its manifest SHA-256")
        inputs[rel] = sha
    for rel, f in v["record"]["files"].items():
        inputs[f"derived:{rel}"] = f["sha256"]
    vrt = "/vsimem/m3_dem_glo30.vrt"
    gdal.BuildVRT(vrt, [str(root / t) for t in tiles])
    outdir = droot / "slope"
    outdir.mkdir(parents=True, exist_ok=True)
    per, slope_files, dem_files = {}, [], []
    gdal.SetConfigOption("GDAL_NUM_THREADS", "ALL_CPUS")
    def one(county):
        t0 = time.monotonic()
        slug = spec.COUNTY_SLUG[county]
        bounds = grid_for(ext[county])
        tmp_dem = outdir / f".{slug}_dem.tif"
        gdal.Warp(str(tmp_dem), vrt, dstSRS=f"EPSG:{EPSG}", xRes=RES_M, yRes=RES_M, outputBounds=bounds,
                  resampleAlg="bilinear", dstNodata=NODATA, errorThreshold=0, multithread=True, warpMemoryLimit=512,
                  outputType=gdal.GDT_Float32, creationOptions=INTERMEDIATE,
                  warpOptions=["INIT_DEST=NO_DATA"])
        t_warp = time.monotonic() - t0
        tmp_slope = outdir / f".{slug}_slope.tif"
        t1 = time.monotonic()
        info = slope_file(tmp_dem, tmp_slope)
        t_slope = time.monotonic() - t1
        dem_cog = outdir / f"m3_dem_glo30_dsm_{slug}_epsg32737_30m.tif"
        slope_cog = outdir / f"m3_slope_dsm_glo30_{slug}_epsg32737_30m.tif"
        ds = gdal.Open(str(tmp_dem), gdal.GA_Update)
        ds.GetRasterBand(1).SetUnitType("metre")
        ds.SetMetadata({"PE_PRODUCT": DEM_PRODUCT, "PE_SURFACE": "Digital SURFACE Model (Copernicus DEM GLO-30) — not bare earth",
                        "PE_VERTICAL_DATUM": "EGM2008 (m)", "PE_RESAMPLING": "bilinear", "PE_SOURCE": "Copernicus DEM GLO-30 Public, 11 tiles"})
        ds = None
        ds = gdal.Open(str(tmp_slope), gdal.GA_Update)
        ds.SetMetadata({"PE_PRODUCT": SLOPE_PRODUCT, "PE_SURFACE": "slope of a Digital SURFACE Model — not bare-earth terrain slope",
                        "PE_ALGORITHM": "Horn (1981) 3x3, degrees; edge / NoData-neighbour cells NoData",
                        "PE_UNITS": "degree", "PE_SOURCE": dem_cog.name})
        ds = None
        t2 = time.monotonic()
        _to_cog(tmp_dem, dem_cog, "BILINEAR")
        _to_cog(tmp_slope, slope_cog, "AVERAGE")
        t_cog = time.monotonic() - t2
        tmp_dem.unlink()
        tmp_slope.unlink()
        px = info["size"][0] * info["size"][1]
        per[county] = {"bounds_epsg32737": list(bounds), "size": info["size"], "pixels": px,
                       "seconds": {"warp": t_warp, "slope": t_slope, "cog": t_cog, "total": time.monotonic() - t0},
                       "slope_mpix_per_s": px / 1e6 / max(1e-9, t_slope)}

        return county, slope_cog, dem_cog

    # the three counties are independent; COUNTY_WORKERS > 1 builds them concurrently (same output files, checked by
    # SHA-256) — measured slower here because GDAL warp / COG already use every core
    import concurrent.futures as cf
    import os
    workers = int(os.environ.get("PE_M3_SLOPE_WORKERS", str(COUNTY_WORKERS)))
    with cf.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        done = dict((c, (sc, dc)) for c, sc, dc in pool.map(one, spec.COUNTIES))
    for county in spec.COUNTIES:
        slope_files.append(done[county][0])
        dem_files.append(done[county][1])
    gdal.Unlink(vrt)
    params = {"dst_crs": f"EPSG:{EPSG}", "resolution_m": RES_M, "grid": "multiples of 30 m (target-aligned)",
              "margin_cells": MARGIN_CELLS, "resampling": "bilinear", "warp_error_threshold": 0, "nodata": NODATA,
              "algorithm": "Horn (1981) 3x3; slope = atan(|∇z|) in degrees; horizontal spacing from the geotransform; z scale 1",
              "edges": "raster-edge and NoData-neighbour cells are NoData", "block_rows": BLOCK_ROWS,
              "cog": COG, "surface": "DSM (not bare earth)"}
    derived.register(droot, DEM_PRODUCT, dem_files, inputs=inputs, parameters={k: params[k] for k in
                     ("dst_crs", "resolution_m", "grid", "margin_cells", "resampling", "warp_error_threshold", "nodata", "cog")},
                     description="Copernicus DEM GLO-30 (DSM) resampled to EPSG:32737 30 m per county processing extent (input of slope)",
                     kind="raster", extra={"per_county": per})
    dem_rec = derived.load(droot)["products"][DEM_PRODUCT]
    derived.register(droot, SLOPE_PRODUCT, slope_files,
                     inputs={**{f"derived:{k}": v["sha256"] for k, v in dem_rec["files"].items()}, **inputs},
                     parameters=params, kind="raster", extra={"per_county": per},
                     description="Slope (degrees) of the Copernicus DEM GLO-30 DIGITAL SURFACE MODEL per county processing extent, "
                                 "EPSG:32737 30 m — not bare-earth terrain slope")
    stac = write_stac(droot)
    return {"command": "build-slope", "outputs": [p.relative_to(droot).as_posix() for p in slope_files + dem_files],
            "per_county": per, "stac_items": stac, "seconds_total": time.monotonic() - t_all,
            "summary": {"counties": len(per), "pixels": sum(p["pixels"] for p in per.values())}}


def write_stac(droot: Path) -> int:
    """Static STAC 1.0 catalogue of the derived rasters (ADR-0005: static first; local hrefs, provider open)."""
    doc = derived.load(droot)
    out = droot / "stac"
    out.mkdir(exist_ok=True)
    ext = ["https://stac-extensions.github.io/projection/v1.1.0/schema.json",
           "https://stac-extensions.github.io/raster/v1.1.0/schema.json",
           "https://stac-extensions.github.io/file/v2.1.0/schema.json"]
    cat = {"type": "Catalog", "stac_version": "1.0.0", "id": "pe-m3-derived",
           "description": "PE M3 derived rasters (static catalogue; assets are local files in the M3 derived area)", "links": []}
    n = 0
    for pid, unit, desc in ((SLOPE_PRODUCT, "degree", "slope of the DSM (not bare earth)"), (DEM_PRODUCT, "metre", "DSM height, EGM2008")):
        rec = doc["products"].get(pid)
        if not rec:
            continue
        cdir = out / pid
        cdir.mkdir(exist_ok=True)
        items, boxes = [], []
        for rel, f in sorted(rec["files"].items()):
            ds = gdal.Open(str(droot / rel))
            gt = ds.GetGeoTransform()
            fp = geo.transformed(geo.footprint(ds), geo.WGS84, geo.srs_epsg(EPSG)).GetEnvelope()
            bbox = [fp[0], fp[2], fp[1], fp[3]]
            boxes.append(bbox)
            iid = Path(rel).stem
            item = {"type": "Feature", "stac_version": "1.0.0", "stac_extensions": ext, "id": iid, "collection": pid, "bbox": bbox,
                    "geometry": {"type": "Polygon", "coordinates": [[[bbox[0], bbox[1]], [bbox[2], bbox[1]], [bbox[2], bbox[3]],
                                                                     [bbox[0], bbox[3]], [bbox[0], bbox[1]]]]},
                    "properties": {"datetime": None, "start_datetime": "2011-01-01T00:00:00Z", "end_datetime": "2015-12-31T23:59:59Z",
                                   "proj:epsg": EPSG, "proj:shape": [ds.RasterYSize, ds.RasterXSize],
                                   "proj:transform": [gt[1], gt[2], gt[0], gt[4], gt[5], gt[3]],
                                   "pe:product": pid, "pe:surface": "Digital SURFACE Model — not bare earth",
                                   "pe:parameters": rec["parameters"], "pe:inputs": rec["inputs"], "created": rec["created_utc"]},
                    "assets": {"data": {"href": (droot / rel).as_uri(), "type": "image/tiff; application=geotiff; profile=cloud-optimized",
                                        "roles": ["data"], "title": desc, "file:size": f["bytes"], "file:checksum": "1220" + f["sha256"],
                                        "raster:bands": [{"data_type": "float32", "nodata": NODATA, "unit": unit,
                                                          "spatial_resolution": RES_M}]}},
                    "links": [{"rel": "collection", "href": "collection.json"}, {"rel": "root", "href": "../catalog.json"}]}
            ds = None
            (cdir / f"{iid}.json").write_text(json.dumps(item, indent=1, sort_keys=True) + "\n")
            items.append(iid)
            n += 1
        coll = {"type": "Collection", "stac_version": "1.0.0", "id": pid, "description": rec["description"],
                "license": "proprietary", "pe:licence_note": "derived from Copernicus WorldDEM-30 (ESA custom licence); see the M3 licence evidence",
                "extent": {"spatial": {"bbox": [[min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes),
                                                 max(b[3] for b in boxes)]]},
                           "temporal": {"interval": [["2011-01-01T00:00:00Z", "2015-12-31T23:59:59Z"]]}},
                "links": [{"rel": "root", "href": "../catalog.json"}] + [{"rel": "item", "href": f"{i}.json"} for i in items]}
        (cdir / "collection.json").write_text(json.dumps(coll, indent=1, sort_keys=True) + "\n")
        cat["links"].append({"rel": "child", "href": f"{pid}/collection.json"})
    (out / "catalog.json").write_text(json.dumps(cat, indent=1, sort_keys=True) + "\n")
    return n


def validate_file(slope_path: Path, dem_path: Path, extent_wgs84, block_rows: int = 1024) -> dict:
    """Checks of one slope output against its DEM and the county extent; independent re-computation with GDAL's
    own `gdaldem slope` (Horn) on the same metric DEM. Streamed in row blocks (bounded memory); the statistics are
    the same full-raster statistics as a whole-array computation."""
    import tempfile
    s = gdal.Open(str(slope_path))
    d = gdal.Open(str(dem_path))
    b = s.GetRasterBand(1)
    gt = s.GetGeoTransform()
    srs = osr.SpatialReference(wkt=s.GetProjection())
    srs.AutoIdentifyEPSG()
    nod = b.GetNoDataValue()
    xs, ys = s.RasterXSize, s.RasterYSize
    ext_utm = geo.transformed(extent_wgs84, geo.srs_epsg(EPSG))
    tmpdir = tempfile.mkdtemp(prefix="m3-slope-ref-")
    ref_path = str(Path(tmpdir) / "ref.tif")
    ref = gdal.DEMProcessing(ref_path, d, "slope", alg="Horn", scale=1.0, computeEdges=False,
                             creationOptions=["TILED=YES", "COMPRESS=NONE"])
    rb = ref.GetRasterBand(1)
    rn = rb.GetNoDataValue()
    n = n_valid = n_ext = n_ext_nod = nonfinite = oor = 0
    vmin, vmax, vsum = math.inf, -math.inf, 0.0
    diff = None
    masks_equal = True
    first = last = None
    left_ok = right_ok = True
    for r0 in range(0, ys, block_rows):
        h = min(block_rows, ys - r0)
        arr = b.ReadAsArray(0, r0, xs, h)
        rr = rb.ReadAsArray(0, r0, xs, h)
        valid = arr != nod
        bgt = (gt[0], gt[1], 0.0, gt[3] + r0 * gt[5], 0.0, gt[5])
        mask = geo.mask_for_window(ext_utm, bgt, xs, h, s.GetProjection(), geom_srs=geo.srs_epsg(EPSG), what=Path(slope_path).name)
        n += arr.size
        n_valid += int(valid.sum())
        n_ext += int(mask.sum())
        n_ext_nod += int((mask & ~valid).sum())
        nonfinite += int((~np.isfinite(arr)).sum())
        v = arr[valid].astype(np.float64)
        if v.size:
            vmin, vmax, vsum = min(vmin, float(v.min())), max(vmax, float(v.max())), vsum + float(v.sum())
            oor += int(((v < 0) | (v >= 90)).sum())
        both = valid & (rr != rn)
        if both.any():
            dd = float(np.abs(arr[both].astype(np.float64) - rr[both]).max())
            diff = dd if diff is None else max(diff, dd)
        masks_equal = masks_equal and bool(np.array_equal(~valid, rr == rn))
        left_ok = left_ok and bool((arr[:, 0] == nod).all())
        right_ok = right_ok and bool((arr[:, -1] == nod).all())
        if r0 == 0:
            first = bool((arr[0] == nod).all())
        if r0 + h == ys:
            last = bool((arr[-1] == nod).all())
    ref = rb = None
    import shutil
    shutil.rmtree(tmpdir, ignore_errors=True)
    struct = s.GetMetadata("IMAGE_STRUCTURE")
    out = {"readable": True, "epsg": srs.GetAuthorityCode(None), "pixel_m": [gt[1], -gt[5]],
           "grid_aligned_30m": all(abs(x / RES_M - round(x / RES_M)) < 1e-9 for x in (gt[0], gt[3])),
           "size": [xs, ys], "same_grid_as_dem": gt == d.GetGeoTransform(),
           "data_type": gdal.GetDataTypeName(b.DataType), "nodata": nod, "unit": b.GetUnitType(),
           "layout": struct.get("LAYOUT"), "pixels": int(n), "valid_pct": 100 * n_valid / n,
           "nodata_pct": 100 * (n - n_valid) / n, "extent_pixels": int(n_ext),
           "extent_nodata_pixels": int(n_ext_nod), "nonfinite": int(nonfinite),
           "min_deg": vmin if n_valid else None, "max_deg": vmax if n_valid else None,
           "mean_deg": (vsum / n_valid) if n_valid else None, "out_of_range": int(oor),
           "edge_rows_cols_nodata": bool(first and last and left_ok and right_ok),
           "gdaldem_max_abs_diff_deg": diff, "nodata_mask_equals_gdaldem": masks_equal,
           "surface_label": s.GetMetadataItem("PE_SURFACE")}
    s = d = None
    return out


def checks(root: Path, droot: Path, report, extents_by_county: dict, manifest: dict) -> dict:
    """Validation of the slope derivatives for the M3 acceptance report (check ids 'slope.*')."""
    from .report import gate
    ds_id = SLOPE_PRODUCT
    vs, vd = derived.verify(droot, SLOPE_PRODUCT), derived.verify(droot, DEM_PRODUCT)
    reg = all(v["registered"] and not v["missing"] and not v["mismatched"] for v in (vs, vd))
    report.add(id="slope.registered", requirement="slope and metric-DEM products registered in the derived area; every file present with its SHA-256",
               threshold="registered, intact", authority="APPROVED (07 M3 row: slope derivatives; M3 remediation D4)",
               measured={"slope": {k: vs[k] for k in ("registered", "files", "missing", "mismatched")},
                         "dem": {k: vd[k] for k in ("registered", "files", "missing", "mismatched")}},
               status=gate(reg and vs["files"] == len(spec.COUNTIES)), dataset=ds_id, scope="derived area", method="derived-manifest.json")
    if not reg:
        return {}
    tiles = {p: r["sha256"] for p, r in manifest["files"].items() if r.get("dataset_id") == "copernicus_dem_glo30_public"}
    inp = vs["record"]["inputs"]
    prov_ok = all(inp.get(p) == h for p, h in tiles.items()) and len(tiles) > 0 and any(k.startswith("derived:slope/m3_dem") for k in inp)
    report.add(id="slope.provenance", requirement="slope records its source DEM tiles (SHA-256 equal to the manifest), the metric DEM, the "
               "algorithm, resampling, grid and software", threshold="complete", authority="APPROVED (ADR-0004 provenance; 02 §4.6)",
               measured={"dem_tiles": len(tiles), "dem_tiles_matching": sum(1 for p, h in tiles.items() if inp.get(p) == h),
                         "algorithm": vs["record"]["parameters"].get("algorithm"), "resampling": vs["record"]["parameters"].get("resampling"),
                         "software": vs["record"]["software"]},
               status=gate(prov_ok), dataset=ds_id, scope="3 counties", method="derived manifest inputs vs data manifest")
    res, per = {}, {}
    for county in spec.COUNTIES:
        slug = spec.COUNTY_SLUG[county]
        sp = droot / f"slope/m3_slope_dsm_glo30_{slug}_epsg32737_30m.tif"
        dp = droot / f"slope/m3_dem_glo30_dsm_{slug}_epsg32737_30m.tif"
        r = validate_file(sp, dp, extents_by_county[county])
        per[county] = r
    def all_(f):
        return all(f(r) for r in per.values())
    rows = (
        ("grid", "EPSG:32737, 30 m × 30 m, origin on multiples of 30 m, same grid as its metric DEM",
         "APPROVED (ADR-0002: EPSG:32737 for grids; 05 §6.5 exact resolution / alignment)",
         {c: {k: r[k] for k in ("epsg", "pixel_m", "grid_aligned_30m", "same_grid_as_dem", "size")} for c, r in per.items()},
         all_(lambda r: r["epsg"] == "32737" and r["pixel_m"] == [RES_M, RES_M] and r["grid_aligned_30m"] and r["same_grid_as_dem"])),
        ("encoding", "Float32 COG, unit degree, NoData −9999", "APPROVED (ADR-0005 COG; 02 §4.6 declared units)",
         {c: {k: r[k] for k in ("data_type", "unit", "nodata", "layout")} for c, r in per.items()},
         all_(lambda r: r["data_type"] == "Float32" and r["unit"] == "degree" and r["nodata"] == NODATA and r["layout"] == "COG")),
        ("values", "finite values in [0°, 90°)", "PRODUCT (definition of slope)",
         {c: {k: r[k] for k in ("nonfinite", "out_of_range", "min_deg", "max_deg", "mean_deg")} for c, r in per.items()},
         all_(lambda r: r["nonfinite"] == 0 and r["out_of_range"] == 0 and r["min_deg"] is not None)),
        ("coverage", "every pixel whose centre lies in the corrected processing extent has a valid slope",
         "APPROVED (M3 brief: full processing extent; 05 §6.5 NoData reported per county)",
         {c: {k: r[k] for k in ("extent_pixels", "extent_nodata_pixels", "valid_pct", "nodata_pct")} for c, r in per.items()},
         all_(lambda r: r["extent_pixels"] > 0 and r["extent_nodata_pixels"] == 0)),
        ("edges", "raster-edge rows / columns are NoData (no extrapolation); NoData only outside the extent",
         "PRODUCT (documented edge rule)", {c: r["edge_rows_cols_nodata"] for c, r in per.items()},
         all_(lambda r: r["edge_rows_cols_nodata"])),
        ("surface_label", "labelled as the slope of a Digital SURFACE Model (not bare earth)", "APPROVED (07 M3 row: DSM labelled; 02 §7.2)",
         {c: r["surface_label"] for c, r in per.items()}, all_(lambda r: "SURFACE" in (r["surface_label"] or ""))),
    )
    for k, req, auth, meas, ok in rows:
        report.add(id=f"slope.{k}", requirement=req, threshold="all 3 counties", authority=auth, measured=meas, status=gate(ok),
                   dataset=ds_id, scope="3 counties", method="GDAL metadata + full-array scan; pixel-centre mask of the extent")
    report.add(id="slope.independent_recomputation", requirement="agreement with GDAL's own Horn implementation (gdaldem slope) on the same metric DEM",
               threshold="reported", authority="INFORMATIONAL (implementation cross-check; the analytic tests are in the unit suite)",
               measured={c: {"max_abs_diff_deg": r["gdaldem_max_abs_diff_deg"], "nodata_mask_identical": r["nodata_mask_equals_gdaldem"]}
                         for c, r in per.items()}, status="INFORMATIONAL", dataset=ds_id, scope="3 counties", method="gdal.DEMProcessing(slope, Horn)")
    cat = droot / "stac" / "catalog.json"
    items = sorted((droot / "stac" / SLOPE_PRODUCT).glob("m3_slope_*.json")) if cat.exists() else []
    ok_items = 0
    for it in items:
        d = json.loads(it.read_text())
        rel = Path(d["assets"]["data"]["href"].replace("file://", "")).relative_to(droot).as_posix()
        if vs["record"]["files"].get(rel, {}).get("sha256") and d["assets"]["data"]["file:checksum"] == "1220" + vs["record"]["files"][rel]["sha256"] \
                and d["properties"].get("proj:epsg") == EPSG:
            ok_items += 1
    report.add(id="slope.catalogue", requirement="one STAC 1.0 item per slope COG in the static catalogue, checksum and projection matching",
               threshold=len(spec.COUNTIES), authority="APPROVED (ADR-0005: static STAC catalogue; object-storage provider OPEN (Q-02) — local hrefs)",
               measured={"items": len(items), "matching": ok_items}, status=gate(ok_items == len(spec.COUNTIES)), dataset=ds_id,
               scope=str(cat), method="STAC item vs derived manifest")
    report.sections["slope"] = {"per_county": per, "product": vs["record"]}
    return {"per_county": per, "record": vs["record"]}
