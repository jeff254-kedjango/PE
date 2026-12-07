"""SYNTHETIC inputs with the exact structure the flood run reads (never real terrain, rainfall or flood observations):
an M3 derived area (surface model + slope per county on an EPSG:32737 grid, processing extents, selected catchments,
derived-manifest.json) and a validated rainfall bundle (pe-rainfall-bundle/1) with monthly crops on a 0.0375° / 0.1°
EPSG:4326 lattice.

The terrain is a plane tilted to the south with a valley along one column, so every expected value can be worked out
by hand: all flow runs south, the county is the SOUTHERN half of the grid and its catchment the whole grid — the
catchment crosses the county boundary.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
from osgeo import gdal, ogr, osr

gdal.UseExceptions()
EPSG = 32737
X0, Y0 = 250020.0, 9860010.0            # NW corner (multiples of 30 m), near Nairobi in UTM 37S
NODATA = -9999.0


def srs(epsg):
    s = osr.SpatialReference()
    s.ImportFromEPSG(epsg)
    s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return s


def sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def raster(path: Path, arr, gt, epsg=EPSG, nodata=NODATA, unit=None, dtype=gdal.GDT_Float32) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    ds = gdal.GetDriverByName("GTiff").Create(str(path), arr.shape[1], arr.shape[0], 1, dtype, ["COMPRESS=DEFLATE"])
    ds.SetGeoTransform(gt)
    if epsg is not None:
        ds.SetProjection(srs(epsg).ExportToWkt())
    b = ds.GetRasterBand(1)
    if nodata is not None:
        b.SetNoDataValue(nodata)
    if unit:
        b.SetUnitType(unit)
    b.WriteArray(arr)
    ds = None
    return path


def tilted(rows=40, cols=30, valley_col=10, drop_m=1.0, valley_m=5.0) -> np.ndarray:
    """Heights fall `drop_m` per row to the south; column `valley_col` is `valley_m` lower: a straight channel."""
    z = (1000.0 + drop_m * (rows - 1 - np.arange(rows)))[:, None] + np.zeros((1, cols))
    z[:, valley_col] -= valley_m
    return z.astype(np.float32)


def wgs84_box(x0, y0, x1, y1) -> dict:
    """GeoJSON polygon (EPSG:4326) of a rectangle given in the grid CRS."""
    ring = ogr.Geometry(ogr.wkbLinearRing)
    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)):
        ring.AddPoint_2D(x, y)
    p = ogr.Geometry(ogr.wkbPolygon)
    p.AddGeometry(ring)
    p.Segmentize(60.0)
    p.Transform(osr.CoordinateTransformation(srs(EPSG), srs(4326)))
    return json.loads(p.ExportToJson())


def horn_slope(z, res):
    import math
    out = np.full(z.shape, NODATA, dtype=np.float32)
    a, b, c = z[:-2, :-2], z[:-2, 1:-1], z[:-2, 2:]
    d, f = z[1:-1, :-2], z[1:-1, 2:]
    g, h, i = z[2:, :-2], z[2:, 1:-1], z[2:, 2:]
    dzdx = ((c + 2 * f + i) - (a + 2 * d + g)) / (8.0 * res)
    dzdy = ((g + 2 * h + i) - (a + 2 * b + c)) / (8.0 * res)
    out[1:-1, 1:-1] = np.degrees(np.arctan(np.sqrt(dzdx ** 2 + dzdy ** 2))).astype(np.float32)
    return out


def derived_root(root: Path, *, z=None, res=30.0, county="Nairobi", iso="KE-30", dem_nodata=NODATA, dem_epsg=EPSG,
                 slope_shift_cells=0, margin_cells=2, counties=None) -> dict:
    """A derived area. The processing extent of a county is the grid minus `margin_cells` all round. `counties`
    ((name, iso), …) writes the same terrain once per county (default: the one county given)."""
    z = tilted() if z is None else z
    rows, cols = z.shape
    gt = (X0, res, 0.0, Y0, 0.0, -res)
    m = margin_cells * res
    box = (X0 + m, Y0 - rows * res + m, X0 + cols * res - m, Y0 - m)
    dems, slopes, feats, cats = [], [], [], []
    for name, code in (counties or ((county, iso),)):
        slug = name.lower()
        dems.append(raster(root / f"slope/m3_dem_glo30_dsm_{slug}_epsg32737_30m.tif", z, gt, epsg=dem_epsg, nodata=dem_nodata, unit="metre"))
        sgt = (X0 + slope_shift_cells * res, res, 0.0, Y0, 0.0, -res)
        slopes.append(raster(root / f"slope/m3_slope_dsm_glo30_{slug}_epsg32737_30m.tif", horn_slope(z.astype(np.float64), res), sgt,
                             unit="degree"))
        feats.append({"type": "Feature", "properties": {"county": name, "iso": code, "level": 12, "buffer_m": 2000.0, "basins": 2,
                                                        "basin_ids": [1, 2]}, "geometry": wgs84_box(*box)})
    names = [f["properties"]["county"] for f in feats]
    ext = root / "extents/m3_processing_extents_level12_geodesic2km_v2.geojson"
    ext.parent.mkdir(parents=True, exist_ok=True)
    ext.write_text(json.dumps({"type": "FeatureCollection", "name": "synthetic", "features": feats}))
    cat = root / "hydrology/m3_selected_catchments_level12_repaired.geojson"
    cat.parent.mkdir(parents=True, exist_ok=True)
    cat.write_text(json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"hybas_id": i, "counties": names}, "geometry": wgs84_box(*box)} for i in (1, 2)]}))
    products = {"m3_dem_glo30_dsm_epsg32737_30m": dems, "m3_slope_dsm_glo30_epsg32737_30m": slopes,
                "m3_processing_extents_level12_geodesic2km_v2": [ext], "m3_selected_catchments_level12_repaired": [cat]}
    doc = {"format": "pe-m3-derived-manifest/1", "history": [], "products": {
        pid: {"product_id": pid, "created_utc": "2026-01-01T00:00:00+00:00", "description": "SYNTHETIC TEST FIXTURE",
              "files": {f.relative_to(root).as_posix(): {"bytes": f.stat().st_size, "sha256": sha(f)} for f in files},
              "inputs": {}, "parameters": {}, "software": {}} for pid, files in products.items()}}
    (root / "derived-manifest.json").write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    return {"root": root, "z": z, "gt": gt, "res": res, "dem": dems[0], "slope": slopes[0], "extent_box": box, "county": names[0],
            "rows": rows, "cols": cols}


def rainfall_bundle(root: Path, *, providers=("tamsat",), months=("2020-03", "2020-04"), value_mm=None, gate="PASS",
                    nodata_cells=(), source_override=None, crop_epsg=4326) -> Path:
    """A validated rainfall bundle whose crops cover the fixture grid. TAMSAT: monthly totals in mm on 0.0375°;
    IMERG: mean rate in mm/hr on 0.1°. `value_mm[month]` is the uniform value written (TAMSAT mm; IMERG mm/hr)."""
    specs = {"tamsat": ("rainfall_tamsat_v3_1_monthly", "rain.tamsat_v3_1", "mm", 0.0375, "tamsat_v3_1_monthly", "3.1"),
             "imerg": ("rainfall_imerg_v07b_monthly", "rain.gpm_imerg_v07b", "mm/hr", 0.1, "imerg_v07b_monthly", "07 (V07B)")}
    value_mm = value_mm or {}
    files, assets, layers = {}, [], {}
    for prov in providers:
        layer, source, unit, step, dataset, version = specs[prov]
        n = int(round(1.2 / step))
        gt = (36.0, step, 0.0, -0.6, 0.0, -step)                     # covers the fixture grid (≈ 36.75°E, 1.27°S)
        layers[layer] = {"provider": prov, "source_id": source_override or source, "dataset": dataset, "product": f"{prov} monthly",
                         "version": version, "units": unit, "gate": gate, "range": [months[0], months[-1]],
                         "licence": "SYNTHETIC TEST FIXTURE", "limitations": ["SYNTHETIC test bundle"], "inputs": []}
        for k, month in enumerate(months):
            v = value_mm.get(month, 50.0 * (k + 1) if prov == "tamsat" else 0.1 * (k + 1))
            arr = np.full((n, n), v, dtype=np.float32)
            for (r, c) in nodata_cells:
                arr[r, c] = NODATA
            rel = f"processed/{dataset}/{prov}.{month}.tif"
            p = raster(root / rel, arr, gt, epsg=crop_epsg, unit=unit)      # crop_epsg=None: a crop that declares NO CRS
            y, mth = int(month[:4]), int(month[5:7])
            nxt = f"{y + 1}-01-01" if mth == 12 else f"{y}-{mth + 1:02d}-01"
            files[rel] = {"sha256": sha(p), "bytes": p.stat().st_size}
            if gate == "PASS":
                assets.append({"layer": layer, "dataset": dataset, "area": "PE_RAINFALL_DATA_ROOT", "path": rel, "sha256": sha(p),
                               "bytes": p.stat().st_size, "crs": "EPSG:4326", "bbox_wgs84": [36.0, -1.8, 37.2, -0.6],
                               "period": [f"{month}-01", nxt],
                               "attributes": {"units": unit, "month": month, "provider": prov, "source": f"source/{prov}/{month}",
                                              "source_sha256": "0" * 64}})
    doc = {"format": "pe-rainfall-bundle/1", "tool": "dev/rainfall SYNTHETIC", "layers": layers, "files": files,
           "raster_assets": assets, "rule": "never merged"}
    doc["bundle_sha256"] = hashlib.sha256(json.dumps(doc, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    out = root / "bundles" / "rainfall-bundle-synthetic.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc))
    return out
