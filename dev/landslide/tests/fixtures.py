"""SYNTHETIC inputs with the exact structure the landslide run reads (never real terrain and never a landslide
observation): an M3 derived area — surface model + slope per county on an EPSG:32737 grid, processing extents, selected
catchments, derived-manifest.json — whose slope is computed by the real M3 function (m3qa.slope.horn_slope), and
analytic surfaces (plane, cone, ridge) whose derivatives are known in closed form.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
from osgeo import gdal, ogr, osr

from m3qa import slope as m3slope

gdal.UseExceptions()
EPSG = 32737
X0, Y0 = 170010.0, 9960000.0            # NW corner (multiples of 30 m), near Nakuru in UTM 37S
NODATA = -9999.0
RES = 30.0
COUNTIES = (("Nairobi", "KE-30"), ("Mombasa", "KE-28"), ("Nakuru", "KE-31"))


def srs(epsg):
    s = osr.SpatialReference()
    s.ImportFromEPSG(epsg)
    s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return s


def sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def raster(path: Path, arr, gt, epsg=EPSG, nodata=NODATA, unit=None, dtype=gdal.GDT_Float32) -> Path:
    """A GeoTIFF with an EXPLICIT CRS (epsg=None writes one that declares none — for the refusal tests)."""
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


def coords(rows: int, cols: int, res: float = RES):
    """(X east, Y north) of the cell centres in metres, the origin at the centre of the grid."""
    r, c = np.mgrid[0:rows, 0:cols]
    return (c - (cols - 1) / 2.0) * res, ((rows - 1) / 2.0 - r) * res


def plane(rows=41, cols=41, gx=0.0, gy=0.0, z0=1500.0) -> np.ndarray:
    """z = z0 + gx·X + gy·Y (gx: rise per metre towards east; gy: towards north)."""
    X, Y = coords(rows, cols)
    return z0 + gx * X + gy * Y


def cone(rows=61, cols=61, k=0.3, z0=2000.0) -> np.ndarray:
    """z = z0 − k·r: a cone with its apex at the centre (k < 0: a funnel)."""
    X, Y = coords(rows, cols)
    return z0 - k * np.hypot(X, Y)


def ridge(rows=41, cols=41, a=1e-4, tilt=0.05, z0=1800.0) -> np.ndarray:
    """z = z0 − a·X² + tilt·Y: a parabolic ridge running north–south, rising to the north (a < 0: a valley)."""
    X, Y = coords(rows, cols)
    return z0 - a * X * X + tilt * Y


def hills(rows=60, cols=50, seed=7) -> np.ndarray:
    """A smooth, non-trivial surface (sum of sines + a tilt) for the run tests: every factor varies."""
    X, Y = coords(rows, cols)
    rng = np.random.default_rng(seed)
    z = 1800.0 + 0.08 * Y + 0.03 * X
    for _ in range(4):
        kx, ky, amp, ph = rng.uniform(1e-3, 6e-3), rng.uniform(1e-3, 6e-3), rng.uniform(10, 60), rng.uniform(0, 6.28)
        z = z + amp * np.sin(kx * X + ky * Y + ph)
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


def m3_slope(z: np.ndarray, res: float = RES) -> np.ndarray:
    """The slope exactly as the M3 product is computed (dev/m3qa/slope.py), NoData where z is NoData."""
    return m3slope.horn_slope(np.where(np.isfinite(z), z, NODATA).astype(np.float32), res, res)


def derived_root(root: Path, *, z=None, res=RES, counties=(("Nakuru", "KE-31"),), dem_epsg=EPSG, slope_epsg=EPSG,
                 dem_nodata=NODATA, slope_shift_cells=0, slope_of=None, slope_unit="degree", dem_unit="metre",
                 margin_cells=2, nodata_cells=()) -> dict:
    """A derived area. The processing extent of every county is the grid minus `margin_cells` all round.
    `nodata_cells`: (row, col) heights written as NoData. `slope_of`: another surface to take the slope from (a slope
    that does not belong to the surface model)."""
    z = hills() if z is None else np.asarray(z, dtype=np.float32)
    z = z.copy()
    for r, c in nodata_cells:
        z[r, c] = np.nan
    rows, cols = z.shape
    gt = (X0, res, 0.0, Y0, 0.0, -res)
    m = margin_cells * res
    box = (X0 + m, Y0 - rows * res + m, X0 + cols * res - m, Y0 - m)
    zfile = np.where(np.isfinite(z), z, NODATA if dem_nodata is not None else 0.0).astype(np.float32)
    s = m3_slope(z if slope_of is None else np.asarray(slope_of, dtype=np.float32), res)
    dems, slopes, feats = [], [], []
    for name, code in counties:
        slug = name.lower()
        dems.append(raster(root / f"slope/m3_dem_glo30_dsm_{slug}_epsg32737_30m.tif", zfile, gt, epsg=dem_epsg, nodata=dem_nodata,
                           unit=dem_unit))
        sgt = (X0 + slope_shift_cells * res, res, 0.0, Y0, 0.0, -res)
        slopes.append(raster(root / f"slope/m3_slope_dsm_glo30_{slug}_epsg32737_30m.tif", s, sgt, epsg=slope_epsg, unit=slope_unit))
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
    write_manifest(root, {"m3_dem_glo30_dsm_epsg32737_30m": dems, "m3_slope_dsm_glo30_epsg32737_30m": slopes,
                          "m3_processing_extents_level12_geodesic2km_v2": [ext], "m3_selected_catchments_level12_repaired": [cat]})
    return {"root": root, "z": z, "gt": gt, "res": res, "dem": dems[0], "slope": slopes[0], "extent_box": box, "rows": rows,
            "cols": cols, "margin": margin_cells, "counties": names}


def write_manifest(root: Path, products: dict) -> None:
    doc = {"format": "pe-m3-derived-manifest/1", "history": [], "products": {
        pid: {"product_id": pid, "created_utc": "2026-01-01T00:00:00+00:00", "description": "SYNTHETIC TEST FIXTURE",
              "files": {f.relative_to(root).as_posix(): {"bytes": f.stat().st_size, "sha256": sha(f)} for f in files},
              "inputs": {}, "parameters": {}, "software": {}} for pid, files in products.items()}}
    (root / "derived-manifest.json").write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")


def county_box_wgs84(fx: dict, rows_from: int, rows_to: int) -> ogr.Geometry:
    """A 'county' covering rows [rows_from, rows_to) of the fixture grid, full width — smaller than the extent."""
    y1, y0 = Y0 - rows_from * fx["res"], Y0 - rows_to * fx["res"]
    return ogr.CreateGeometryFromJson(json.dumps(wgs84_box(X0, y0, X0 + fx["cols"] * fx["res"], y1)))
