"""The flood screening run: accepted M3 inputs → terrain screening indices (+ one rainfall-forced index per provider
whose validated crops exist) → COGs, a static STAC catalogue, a checksummed manifest and the twin-ingestion bundle.

Inputs (read-only; each verified against its own registry before use):
  * the M3 DERIVED area (`dev/m3qa/derived.py` manifest): the metric surface model and its slope per county
    (EPSG:32737, 30 m), the corrected processing extents (county ∪ Level-12 upstream catchments + 2 km) and the
    selected catchments. A product whose file is missing or differs from its recorded SHA-256 stops the run.
  * optionally a VALIDATED rainfall bundle (`dev/rainfall`, pe-rainfall-bundle/1) and its data root: only a layer whose
    gate is PASS is read, each provider as its own product. Nothing is downloaded.

The hydrological domain of a county is its whole processing extent — the upstream catchments are part of it. The
county boundary is NEVER used to clip the computation; it is used only afterwards, to measure how much of the flow
reaching the county comes from outside it.

Output (a NEW directory per run, never the M3 areas):  OUT/runs/<run id>/
    <county>/<layer>_<county>_epsg32737_30m.tif      Float32 COG, NoData −9999, unit in the band
    stac/…                                           static STAC 1.0 catalogue (relative hrefs)
    flood-manifest.json                              every file with size and SHA-256, inputs, parameters, software
    flood-bundle.json                                pe-flood-bundle/1 for `python -m PE.twin.ingest_flood`
    run-log.json                                     wall-clock times (the only file that differs between two runs)

The run id is the SHA-256 of the model version, the parameters and the checksums of every input: the same inputs give
the same run id and byte-identical files; a run directory that exists is verified against the new result, never
overwritten with something else.
"""
from __future__ import annotations

import calendar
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

from . import MODEL_ID, MODEL_VERSION, TOOL, spec, terrain

gdal.UseExceptions()
COG_OPTIONS = ["COMPRESS=DEFLATE", "PREDICTOR=YES", "BLOCKSIZE=512", "OVERVIEWS=AUTO", "OVERVIEW_RESAMPLING=NEAREST",
               "NUM_THREADS=1"]
STAC_EXT = ["https://stac-extensions.github.io/projection/v1.1.0/schema.json",
            "https://stac-extensions.github.io/raster/v1.1.0/schema.json",
            "https://stac-extensions.github.io/file/v2.1.0/schema.json"]


class Refused(RuntimeError):
    """An input that cannot be used (missing, modified, wrong grid, unvalidated) — the run stops, nothing is written."""


def default_root() -> Path:
    return Path(os.environ.get("PE_M8_FLOOD_ROOT") or (Path.home() / ".local" / "share" / "pe-m8-flood"))


def sha256_file(path: Path, chunk: int = 8 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def body_sha256(doc: dict, key: str) -> str:
    body = {k: v for k, v in doc.items() if k != key}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def software() -> dict:
    return {"python": ".".join(map(str, __import__("sys").version_info[:3])), "gdal": gdal.__version__, "numpy": np.__version__,
            "proj": ".".join(map(str, (osr.GetPROJVersionMajor(), osr.GetPROJVersionMinor(), osr.GetPROJVersionMicro())))}


def _srs(epsg: int) -> osr.SpatialReference:
    s = osr.SpatialReference()
    s.ImportFromEPSG(epsg)
    s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return s


def _to_grid_crs(geom_wgs84: ogr.Geometry) -> ogr.Geometry:
    g = geom_wgs84.Clone()
    g.Transform(osr.CoordinateTransformation(_srs(4326), _srs(spec.EPSG)))
    return g


def _mask(geom, gt, xsize: int, ysize: int, wkt: str, all_touched: bool = False) -> np.ndarray:
    """True where the pixel CENTRE is inside `geom` (given in the raster's CRS, `wkt`)."""
    ds = gdal.GetDriverByName("MEM").Create("", xsize, ysize, 1, gdal.GDT_Byte)
    ds.SetGeoTransform(gt)
    ds.SetProjection(wkt)
    layer_srs = osr.SpatialReference(wkt=wkt)              # the SAME CRS on both sides: GDAL has nothing to reproject
    layer_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    mem = ogr.GetDriverByName("Memory").CreateDataSource("m")
    lyr = mem.CreateLayer("g", srs=layer_srs)
    f = ogr.Feature(lyr.GetLayerDefn())
    f.SetGeometry(geom)
    lyr.CreateFeature(f)
    gdal.RasterizeLayer(ds, [1], lyr, burn_values=[1], options=["ALL_TOUCHED=TRUE" if all_touched else "ALL_TOUCHED=FALSE"])
    return ds.GetRasterBand(1).ReadAsArray().astype(bool)


# ---- inputs ----------------------------------------------------------------------------------------------------------

def load_m3(derived_root: Path) -> dict:
    """The accepted M3 derived products this run reads, each verified against the derived manifest."""
    mpath = Path(derived_root) / "derived-manifest.json"
    if not mpath.is_file():
        raise Refused(f"no M3 derived manifest at {mpath}")
    doc = json.loads(mpath.read_text())
    out = {"manifest_sha256": sha256_file(mpath), "inputs": [], "counties": {}}
    files = {}
    for role, pid in spec.M3_PRODUCTS.items():
        rec = doc.get("products", {}).get(pid)
        if not rec:
            raise Refused(f"M3 derived product {pid!r} is not registered in {mpath}")
        for rel, f in sorted(rec["files"].items()):
            p = Path(derived_root) / rel
            if not p.is_file() or p.stat().st_size != f["bytes"] or sha256_file(p) != f["sha256"]:
                raise Refused(f"M3 derived file {rel} is missing or is not the file the derived manifest recorded")
            src, cat = spec.M3_SOURCES[role]
            out["inputs"].append({"path": f"m3-derived:{rel}", "sha256": f["sha256"], "bytes": f["bytes"], "role": f"m3_{role}",
                                  "product_id": pid, "product_created_utc": rec.get("created_utc"), "source_id": src,
                                  "catalogue_ref": cat})
            files.setdefault(role, {})[rel] = p
    ext = json.loads(next(iter(files["extents"].values())).read_text())
    cat = json.loads(next(iter(files["catchments"].values())).read_text())
    basins = {}
    for f in cat["features"]:
        for c in f["properties"].get("counties", []):
            basins.setdefault(c, []).append(int(f["properties"]["hybas_id"]))
    for f in ext["features"]:
        county = f["properties"]["county"]
        slug = county.lower()
        dem = [p for rel, p in files["dem"].items() if f"_{slug}_" in Path(rel).name]
        slope = [p for rel, p in files["slope"].items() if f"_{slug}_" in Path(rel).name]
        if len(dem) != 1 or len(slope) != 1:
            raise Refused(f"{county}: expected exactly one surface model and one slope raster in the derived manifest")
        g = ogr.CreateGeometryFromJson(json.dumps(f["geometry"]))
        out["counties"][county] = {"iso": f["properties"].get("iso"), "extent": g if g.IsValid() else g.Buffer(0),
                                   "dem": dem[0], "slope": slope[0], "basin_ids": sorted(basins.get(county, [])),
                                   "extent_basins": f["properties"].get("basins"),
                                   "buffer_m": f["properties"].get("buffer_m"),
                                   "dem_rel": dem[0].relative_to(derived_root).as_posix(),
                                   "slope_rel": slope[0].relative_to(derived_root).as_posix()}
    if not out["counties"]:
        raise Refused("the processing extents name no county")
    return out


def load_rainfall(bundle_path: Optional[Path], data_root: Optional[Path]) -> dict:
    """{provider key: {"months": {YYYY-MM: asset}, "layer": …}} for every provider whose layer PASSED validation, with
    every crop re-hashed. No bundle: no rainfall product (each stays 'not acquired' / 'not produced')."""
    if bundle_path is None:
        return {"providers": {}, "inputs": [], "bundle": None}
    if data_root is None:
        raise Refused("a rainfall bundle needs its data root (--rainfall-root)")
    doc = json.loads(Path(bundle_path).read_text())
    if doc.get("format") != "pe-rainfall-bundle/1" or doc.get("bundle_sha256") != body_sha256(doc, "bundle_sha256"):
        raise Refused("rainfall bundle: unknown format or content that does not match its declared SHA-256")
    out = {"providers": {}, "inputs": [{"path": f"rainfall-bundle:{Path(bundle_path).name}", "sha256": sha256_file(Path(bundle_path)),
                                        "bytes": Path(bundle_path).stat().st_size, "role": "rainfall_validation_bundle",
                                        "source_id": None, "catalogue_ref": None}],
           "bundle": {"sha256": doc["bundle_sha256"], "tool": doc.get("tool")}}
    for key, prov in spec.RAINFALL.items():
        lay = doc.get("layers", {}).get(prov["bundle_layer"])
        if lay is None:
            continue
        if lay.get("source_id") != prov["source_id"] or lay.get("units") != prov["units"]:
            raise Refused(f"rainfall layer {prov['bundle_layer']}: source or unit is not that provider's "
                          f"({lay.get('source_id')!r}, {lay.get('units')!r}) — providers are never substituted")
        if lay.get("gate") != "PASS":
            continue                              # not validated: not read (the product stays unproduced, and says why)
        months = {}
        for a in doc.get("raster_assets", []):
            if a["layer"] != prov["bundle_layer"]:
                continue
            p = Path(data_root) / a["path"]
            if not p.is_file() or sha256_file(p) != a["sha256"]:
                raise Refused(f"rainfall crop {a['path']} is missing or is not the file the validated bundle recorded")
            if a["attributes"].get("units") != prov["units"]:
                raise Refused(f"rainfall crop {a['path']}: unit {a['attributes'].get('units')!r} is not {prov['units']!r}")
            months[a["attributes"]["month"]] = {"path": p, "rel": a["path"], "sha256": a["sha256"], "bytes": a["bytes"],
                                                "period": a["period"], "source_file": a["attributes"].get("source"),
                                                "source_sha256": a["attributes"].get("source_sha256")}
        if months:
            out["providers"][key] = {"months": months, "version": lay.get("version"), "product": lay.get("product"),
                                     "acquired_range": lay.get("range"), "licence": lay.get("licence")}
            out["inputs"] += [{"path": f"rainfall:{m['rel']}", "sha256": m["sha256"], "bytes": m["bytes"],
                               "role": f"rainfall_{key}_monthly_crop", "source_id": prov["source_id"],
                               "catalogue_ref": prov["catalogue_ref"]} for _, m in sorted(months.items())]
    return out


def read_grid(path: Path, unit_expected: Optional[str] = None) -> dict:
    ds = gdal.Open(str(path))
    gt = ds.GetGeoTransform()
    srs = osr.SpatialReference(wkt=ds.GetProjection())
    srs.AutoIdentifyEPSG()
    b = ds.GetRasterBand(1)
    if srs.GetAuthorityCode(None) != str(spec.EPSG):
        raise Refused(f"{path.name}: CRS is EPSG:{srs.GetAuthorityCode(None)}, the run needs {spec.CRS}")
    if gt[2] or gt[4] or abs(gt[1] + gt[5]) > 1e-9 or gt[1] <= 0:
        raise Refused(f"{path.name}: the grid is rotated or its cells are not square")
    if b.GetNoDataValue() is None:
        raise Refused(f"{path.name}: no NoData value is declared — missing cells could not be told from heights")
    if unit_expected and b.GetUnitType() != unit_expected:
        raise Refused(f"{path.name}: unit {b.GetUnitType()!r}, expected {unit_expected!r}")
    arr = b.ReadAsArray()
    valid = np.isfinite(arr) & (arr != b.GetNoDataValue())
    return {"array": arr, "valid": valid, "gt": gt, "wkt": ds.GetProjection(), "size": (ds.RasterXSize, ds.RasterYSize),
            "res_m": float(gt[1])}


def month_hours(month: str) -> float:
    y, m = int(month[:4]), int(month[5:7])
    return 24.0 * calendar.monthrange(y, m)[1]


def open_rain(rain_path: Path):
    """A rainfall crop, opened only when it DECLARES EPSG:4326 (the CRS dev/rainfall writes its crops in). A crop with
    no CRS, an unreadable CRS or another CRS is refused: GDAL would otherwise place it by assuming that its CRS matches
    the other side's, and every cell of the result would be wrong or silently missing."""
    ds = gdal.Open(str(rain_path))
    wkt = ds.GetProjection()
    if not wkt or not wkt.strip():
        raise Refused(f"{Path(rain_path).name}: the rainfall crop declares no CRS — refused (a CRS is never assumed)")
    try:
        srs = osr.SpatialReference(wkt=wkt)
    except RuntimeError as exc:
        raise Refused(f"{Path(rain_path).name}: the rainfall crop's CRS cannot be read ({str(exc)[:120]}) — refused") from None
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)      # as _srs(): IsSame also compares the axis mapping
    if not srs.IsSame(_srs(4326)):
        code = srs.GetAuthorityCode(None)
        raise Refused(f"{Path(rain_path).name}: the rainfall crop's CRS is {'EPSG:' + code if code else srs.GetName()}, "
                      "not EPSG:4326 — refused, not reprojected by assumption")
    return ds


def rain_on_grid(rain_path: Path, grid: dict) -> np.ndarray:
    """The provider's value of the cell that contains each grid-cell centre (nearest; no interpolation). NaN where the
    provider has no value."""
    xs, ys = grid["size"]
    gt = grid["gt"]
    open_rain(rain_path)        # the source CRS of this reprojection is the one the crop declares, verified — never assumed
    out = gdal.Warp("", str(rain_path), format="MEM", dstSRS=grid["wkt"], resampleAlg="near", errorThreshold=0,
                    outputBounds=(gt[0], gt[3] + ys * gt[5], gt[0] + xs * gt[1], gt[3]), width=xs, height=ys,
                    dstNodata=spec.NODATA, outputType=gdal.GDT_Float32, warpOptions=["INIT_DEST=NO_DATA"])
    a = out.GetRasterBand(1).ReadAsArray()
    return np.where(np.isfinite(a) & (a != np.float32(spec.NODATA)), a, np.float32(np.nan))


def extent_mean_rain(rain_path: Path, extent_wgs84: ogr.Geometry) -> Optional[float]:
    """Mean of the provider's cells whose centre lies in the extent (cells it touches when none does)."""
    ds = open_rain(rain_path)   # the EPSG:4326 extent is laid on this grid untransformed: the crop must declare EPSG:4326
    b = ds.GetRasterBand(1)
    a = b.ReadAsArray().astype(np.float64)
    ok = np.isfinite(a) & (a != b.GetNoDataValue())
    m = _mask(extent_wgs84, ds.GetGeoTransform(), ds.RasterXSize, ds.RasterYSize, ds.GetProjection())
    if not (m & ok).any():
        m = _mask(extent_wgs84, ds.GetGeoTransform(), ds.RasterXSize, ds.RasterYSize, ds.GetProjection(), all_touched=True)
    return float(a[m & ok].mean()) if (m & ok).any() else None


# ---- one county -------------------------------------------------------------------------------------------------------

def compute_county(dem: dict, slope: dict, extent_grid: ogr.Geometry, *, county_grid: Optional[ogr.Geometry] = None,
                   rain: Optional[Dict[str, np.ndarray]] = None, drainage_area_km2: float = spec.DRAINAGE_AREA_KM2,
                   min_tan: float = spec.TWI_MIN_TAN_SLOPE, emit=None) -> dict:
    """Every layer of one county as a float32 array (NaN = no value), and the measurements that go into its record.
    `rain`: {provider key: monthly total in mm on the grid (NaN = no value)}. `emit(layer, array)` receives each layer
    as soon as it exists (the run writes it and lets it go: bounded memory); without it the layers are returned."""
    if dem["gt"] != slope["gt"] or dem["size"] != slope["size"]:
        raise Refused("the slope raster is not on the surface model's grid")
    xs, ys = dem["size"]
    res = dem["res_m"]
    cell_m2 = res * res
    in_extent = _mask(extent_grid, dem["gt"], xs, ys, dem["wkt"])
    domain = in_extent & dem["valid"]
    if not domain.any():
        raise Refused("no valid surface cell inside the processing extent")
    layers = {}

    def out(layer, arr):
        arr = arr.astype(np.float32)
        if emit is None:
            layers[layer] = arr
        else:
            emit(layer, arr)

    z = np.where(domain, dem["array"], np.nan).astype(np.float32)
    cond = terrain.condition(z, domain)
    out("flood_terrain_sink_depth", terrain.sink_depth(z, cond))
    del z
    cells = terrain.accumulate(cond, np.ones((ys, xs), dtype=np.float32))
    area_km2 = cells * cell_m2 / 1e6
    with np.errstate(invalid="ignore"):
        drainage = area_km2 >= drainage_area_km2            # NaN (outside the domain) is never drainage
    out("flood_terrain_upstream_area", area_km2)
    out("flood_terrain_hand", terrain.hand(cond, drainage))
    out("flood_terrain_twi", terrain.twi(cells * cell_m2 / res, np.where(slope["valid"], slope["array"], np.nan), min_tan))
    del cells
    for key, mm in sorted((rain or {}).items()):
        out(spec.RAINFALL_LAYERS[key], terrain.accumulate(cond, mm.astype(np.float64) / 1000.0 * cell_m2))
    facts = {"grid_cells": int(xs * ys), "extent_cells": int(in_extent.sum()), "domain_cells": int(domain.sum()),
             "extent_cells_without_surface": int((in_extent & ~dem["valid"]).sum()),
             "outlet_cells": int((cond.unpad(cond.receiver) == terrain.OUTLET)[domain].sum()),
             "modelled_drainage_cells": int(drainage.sum()),
             "clipped_at_county_boundary": False}
    if county_grid is not None:
        in_county = _mask(county_grid, dem["gt"], xs, ys, dem["wkt"]) & domain
        outside = terrain.accumulate(cond, np.where(in_county, 0.0, 1.0))        # upstream cells that are NOT in the county
        inflow = in_county & (outside > 0)
        facts["upstream_context"] = {
            "county_cells": int(in_county.sum()), "domain_cells_outside_county": int((domain & ~in_county).sum()),
            "county_cells_receiving_flow_from_outside_county": int(inflow.sum()),
            "largest_upstream_area_outside_county_km2": float(np.nanmax(outside[in_county]) * cell_m2 / 1e6) if in_county.any() else 0.0,
            "largest_upstream_area_in_county_km2": float(np.nanmax(area_km2[in_county])) if in_county.any() else 0.0}
    return {"layers": layers, "domain": domain, "facts": facts}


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


def _stats(arr: np.ndarray, domain_cells: int) -> dict:
    v = arr[np.isfinite(arr)].astype(np.float64)
    return {"valid_cells": int(v.size), "domain_cells": int(domain_cells),
            "valid_fraction_of_domain": float(v.size / max(1, int(domain_cells))),
            "min": float(v.min()) if v.size else None, "max": float(v.max()) if v.size else None,
            "mean": float(v.mean()) if v.size else None}


def _bbox_wgs84(grid: dict) -> List[float]:
    xs, ys = grid["size"]
    gt = grid["gt"]
    ring = ogr.Geometry(ogr.wkbLinearRing)
    x0, y0, x1, y1 = gt[0], gt[3], gt[0] + xs * gt[1], gt[3] + ys * gt[5]
    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)):
        ring.AddPoint_2D(x, y)
    p = ogr.Geometry(ogr.wkbPolygon)
    p.AddGeometry(ring)
    p.Segmentize(max(abs(x1 - x0), abs(y1 - y0)) / 64.0)
    p.Transform(osr.CoordinateTransformation(_srs(spec.EPSG), _srs(4326)))
    e = p.GetEnvelope()
    return [e[0], e[2], e[1], e[3]]


def resolution_label(res_m: float) -> str:
    return "regional" if res_m >= spec.REGIONAL_FROM_M else "local"


# ---- the run ---------------------------------------------------------------------------------------------------------

def run(derived_root: Path, out_root: Path, *, rainfall_bundle: Optional[Path] = None, rainfall_root: Optional[Path] = None,
        rain_month: Optional[str] = None, counties: Optional[List[str]] = None,
        county_boundaries: Optional[Dict[str, ogr.Geometry]] = None, county_boundary_input: Optional[dict] = None,
        log=lambda *_: None) -> dict:
    """Runs the screening for `counties` (default: every county of the processing extents). `county_boundaries`
    (WGS84 geometries by county) are used ONLY to measure upstream context — never to clip."""
    t_all = time.monotonic()
    out_abs = Path(out_root).resolve()
    for label, root in (("M3 derived area", derived_root), ("rainfall data root", rainfall_root)):
        if root is not None and (out_abs == Path(root).resolve() or Path(root).resolve() in out_abs.parents):
            raise Refused(f"the output root is inside the {label}: flood products are written to their own directory, "
                          f"never into an accepted input area")
    m3 = load_m3(Path(derived_root))
    rf = load_rainfall(rainfall_bundle, rainfall_root)
    names = sorted(m3["counties"]) if not counties else list(counties)
    unknown = [c for c in names if c not in m3["counties"]]
    if unknown:
        raise Refused(f"no processing extent for {unknown}")
    params = {"crs": spec.CRS, "nodata": spec.NODATA, "drainage_area_km2": spec.DRAINAGE_AREA_KM2,
              "twi_min_tan_slope": spec.TWI_MIN_TAN_SLOPE, "counties": names,
              "depression_filling": "Priority-Flood (Barnes, Lehman & Mulla 2014), seeded from every domain cell touching the outside",
              "flow_direction": "D8 steepest descent on the filled surface (O'Callaghan & Mark 1984); flats and filled "
                                "depressions drain along the flood order", "neighbour_order": "E, SE, S, SW, W, NW, N, NE",
              "domain": "valid surface cells whose centre lies in the M3 processing extent (county ∪ Level-12 upstream "
                        "catchments + 2 km); never clipped at the county boundary",
              "rainfall_sampling": "the provider cell containing each grid-cell centre (nearest; no interpolation, no blending)",
              "rain_month_rule": rain_month or "per provider and county: the acquired month with the highest mean over the "
                                               "provider cells whose centre lies in the processing extent",
              "cog": COG_OPTIONS}
    inputs = sorted(m3["inputs"] + rf["inputs"] + ([county_boundary_input] if county_boundary_input else []),
                    key=lambda i: i["path"])
    run_key = {"model": [MODEL_ID, MODEL_VERSION], "parameters": params, "inputs": [[i["path"], i["sha256"]] for i in inputs]}
    run_id = "m8f-" + hashlib.sha256(json.dumps(run_key, sort_keys=True).encode()).hexdigest()[:20]
    final = Path(out_root) / "runs" / run_id
    work = Path(out_root) / "runs" / f".{run_id}.partial"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    products, county_records, timings = [], {}, {}
    try:
        for county in names:
            t0 = time.monotonic()
            c = m3["counties"][county]
            slug = county.lower()
            dem, slope = read_grid(c["dem"], "metre"), read_grid(c["slope"], "degree")
            label = resolution_label(dem["res_m"])
            rain, rain_meta = {}, {}
            for key, prov in sorted(rf["providers"].items()):
                if rain_month:
                    month = rain_month if rain_month in prov["months"] else None
                else:
                    means = {m: extent_mean_rain(a["path"], c["extent"]) for m, a in sorted(prov["months"].items())}
                    means = {m: v for m, v in means.items() if v is not None}
                    month = max(sorted(means), key=lambda m: means[m]) if means else None
                if month is None:
                    continue
                a = prov["months"][month]
                mm = rain_on_grid(a["path"], dem)
                if spec.RAINFALL[key]["units"] == "mm/hr":
                    mm = mm * month_hours(month)
                rain[key] = mm
                rain_meta[key] = {"month": month, "asset": a, "provider": prov}
            log(f"{county}: grid {dem['size'][0]}x{dem['size'][1]} at {dem['res_m']:g} m ({label}); rainfall {sorted(rain)}")
            bbox = _bbox_wgs84(dem)
            n_domain = int((_mask(_to_grid_crs(c["extent"]), dem["gt"], *dem["size"], dem["wkt"]) & dem["valid"]).sum())

            def emit(layer, arr, county=county, c=c, slug=slug, dem=dem, label=label, rain_meta=rain_meta, bbox=bbox, n_domain=n_domain):
                L = spec.LAYERS[layer]
                key = L.get("rainfall")
                if key:
                    meta = rain_meta[key]
                    scenario = {"id": f"{key}-monthly-{meta['month']}", "rainfall_provider": key,
                                "rainfall_source_id": spec.RAINFALL[key]["source_id"],
                                "rainfall_product": f"{meta['provider'].get('product')} {meta['provider'].get('version')}",
                                "rainfall_acquired_range": meta["provider"].get("acquired_range"),
                                "description": f"{spec.RAINFALL[key]['name']} estimate of the rainfall total of {meta['month']} "
                                               f"(a historical month chosen among the acquired months; not a design storm)"}
                    period = list(meta["asset"]["period"])
                    used = [f"rainfall:{meta['asset']['rel']}"]
                else:
                    scenario, period, used = dict(spec.TERRAIN_SCENARIO), list(spec.TERRAIN_EPOCH), []
                rel = f"{slug}/{layer}_{slug}_epsg{spec.EPSG}_{dem['res_m']:g}m.tif"
                limitations = list(spec.COMMON_LIMITATIONS) + list(L["limitations"])
                write_cog(work / rel, arr, dem, unit=L["units"], tags={
                    "PE_PRODUCT_CLASS": "REGIONAL SCREENING — not a validated hydraulic model, not a site-level depth, not a warning",
                    "PE_LAYER": layer, "PE_RUN_ID": run_id, "PE_MODEL": f"{MODEL_ID} {MODEL_VERSION}", "PE_UNITS": L["units"],
                    "PE_QUANTITY": L["quantity"], "PE_SCENARIO": scenario["id"], "PE_SCENARIO_DATE": f"{period[0]}/{period[1]}",
                    "PE_RETURN_PERIOD": spec.RETURN_PERIOD_NOT_ESTABLISHED, "PE_VALIDATION": spec.VALIDATION_NOT_VERIFIED,
                    "PE_RESOLUTION_LABEL": label, "PE_COUNTY": county, "PE_SURFACE": "Digital SURFACE Model — not bare earth"})
                p = work / rel
                products.append({
                    "layer": layer, "title": L["title"], "quantity": L["quantity"], "county": county, "county_iso": c["iso"],
                    "path": rel, "sha256": sha256_file(p), "bytes": p.stat().st_size, "storage_area": spec.STORAGE_AREA,
                    "crs": spec.CRS, "resolution_m": dem["res_m"], "resolution_label": label, "units": L["units"],
                    "nodata": spec.NODATA, "data_type": "float32", "bbox_wgs84": bbox,
                    "grid": {"origin": [dem["gt"][0], dem["gt"][3]], "size": list(dem["size"]), "pixel_m": [dem["gt"][1], -dem["gt"][5]]},
                    "product_class": spec.PRODUCT_CLASS, "scenario": scenario, "scenario_date": period,
                    "return_period": spec.RETURN_PERIOD_NOT_ESTABLISHED, "return_period_basis": None,
                    "validation": {"status": spec.VALIDATION_NOT_VERIFIED, "evidence_class": "none", "csi": None,
                                   "method": "Critical Success Index = hits / (hits + misses + false alarms) against "
                                             "independently mapped event extents (05 §6.7; dev/flood/validation.py)",
                                   "reason": "no independently mapped, authorised flood event extent is acquired"},
                    "statements": {"validated_hydraulic_model": False, "site_level_depth": False, "authoritative_warning": False},
                    "coverage_state": "processed_awaiting_qc", "limitations": limitations,
                    "model": {"id": MODEL_ID, "version": MODEL_VERSION}, "run_id": run_id,
                    "inputs": sorted([f"m3-derived:{c['dem_rel']}", f"m3-derived:{c['slope_rel']}"]
                                     + [i["path"] for i in m3["inputs"] if i["role"] in ("m3_extents", "m3_catchments")] + used),
                    "extent": {"kind": "M3 processing extent (county ∪ Level-12 upstream catchments + 2 km)",
                               "product_id": spec.M3_PRODUCTS["extents"], "basins": c["extent_basins"],
                               "clipped_at_county_boundary": False},
                    "stats": _stats(arr, n_domain)})

            res = compute_county(dem, slope, _to_grid_crs(c["extent"]), rain=rain, emit=emit,
                                 county_grid=_to_grid_crs(county_boundaries[county]) if county_boundaries and county in county_boundaries else None)
            county_records[county] = {"iso": c["iso"], "grid": {"size": list(dem["size"]), "resolution_m": dem["res_m"]},
                                      "resolution_label": label, "basin_ids": c["basin_ids"], **res["facts"],
                                      "rainfall_months": {k: v["month"] for k, v in sorted(rain_meta.items())}}
            timings[county] = round(time.monotonic() - t0, 1)
            log(f"{county}: done in {timings[county]} s")
            del res, dem, slope
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)        # nothing half-written is left behind
        raise
    products.sort(key=lambda p: (p["county"], p["layer"]))
    not_produced = [{"layer": spec.RAINFALL_LAYERS[key], "county": county, "rainfall_provider": key,
                     "reason": "no validated crop of this provider is available to the run (not acquired, or its "
                               "validation did not pass)"}
                    for key in sorted(spec.RAINFALL) for county in names
                    if not any(p["layer"] == spec.RAINFALL_LAYERS[key] and p["county"] == county for p in products)]
    stac_files = write_stac(work, run_id, products)
    files = {p["path"]: {"sha256": p["sha256"], "bytes": p["bytes"]} for p in products}
    files.update({rel: {"sha256": sha256_file(work / rel), "bytes": (work / rel).stat().st_size} for rel in stac_files})
    common = {"tool": TOOL, "model": {"id": MODEL_ID, "version": MODEL_VERSION}, "run_id": run_id, "parameters": params,
              "software": software(), "inputs": inputs, "m3_derived_manifest_sha256": m3["manifest_sha256"],
              "rainfall_bundle": rf["bundle"], "counties": county_records, "not_produced": not_produced,
              "rule": "screening products only; rainfall providers are separate products, never blended or substituted"}
    manifest = {"format": spec.MANIFEST_FORMAT, **common, "files": dict(sorted(files.items()))}
    manifest["manifest_sha256"] = body_sha256(manifest, "manifest_sha256")
    bundle = {"format": spec.BUNDLE_FORMAT, **common, "products": products,
              "files": {p["path"]: files[p["path"]] for p in products}}
    bundle["bundle_sha256"] = body_sha256(bundle, "bundle_sha256")
    for name, doc in (("flood-manifest.json", manifest), ("flood-bundle.json", bundle)):
        (work / name).write_text(json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    status = "created"
    if final.exists():
        old = json.loads((final / "flood-manifest.json").read_text(encoding="utf-8"))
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
            "bundle": str(final / "flood-bundle.json"), "bundle_sha256": bundle["bundle_sha256"],
            "products": len(products), "not_produced": not_produced, "counties": county_records,
            "seconds_total": round(time.monotonic() - t_all, 1)}


def write_stac(run_dir: Path, run_id: str, products: List[dict]) -> List[str]:
    """Static STAC 1.0 catalogue of the run (ADR-0005). hrefs are RELATIVE: the run directory is self-contained and
    identical wherever it is stored."""
    out = run_dir / "stac"
    out.mkdir(parents=True, exist_ok=True)
    written = []

    def dump(rel: str, doc: dict):
        p = out / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
        written.append(f"stac/{rel}")

    cat = {"type": "Catalog", "stac_version": "1.0.0", "id": f"pe-m8-flood-{run_id}",
           "description": "PE M8 flood-hazard REGIONAL SCREENING products (static catalogue; internal engineering use)", "links": []}
    for layer in sorted({p["layer"] for p in products}):
        items = [p for p in products if p["layer"] == layer]
        boxes = [p["bbox_wgs84"] for p in items]
        ids = []
        for p in items:
            iid = Path(p["path"]).stem
            b = p["bbox_wgs84"]
            g = p["grid"]
            dump(f"{layer}/{iid}.json", {
                "type": "Feature", "stac_version": "1.0.0", "stac_extensions": STAC_EXT, "id": iid, "collection": layer, "bbox": b,
                "geometry": {"type": "Polygon", "coordinates": [[[b[0], b[1]], [b[2], b[1]], [b[2], b[3]], [b[0], b[3]], [b[0], b[1]]]]},
                "properties": {"datetime": None, "start_datetime": f"{p['scenario_date'][0]}T00:00:00Z",
                               "end_datetime": f"{p['scenario_date'][1]}T00:00:00Z", "proj:epsg": spec.EPSG,
                               "proj:shape": [g["size"][1], g["size"][0]],
                               "proj:transform": [g["pixel_m"][0], 0.0, g["origin"][0], 0.0, -g["pixel_m"][1], g["origin"][1]],
                               "pe:product_class": p["product_class"], "pe:resolution_label": p["resolution_label"],
                               "pe:county": p["county"], "pe:run_id": run_id, "pe:model": p["model"], "pe:scenario": p["scenario"],
                               "pe:scenario_date": p["scenario_date"], "pe:return_period": p["return_period"],
                               "pe:validation": p["validation"], "pe:statements": p["statements"],
                               "pe:coverage_state": p["coverage_state"], "pe:limitations": p["limitations"],
                               "pe:inputs": p["inputs"], "pe:extent": p["extent"]},
                "assets": {"data": {"href": f"../../{p['path']}", "type": "image/tiff; application=geotiff; profile=cloud-optimized",
                                    "roles": ["data"], "title": p["title"], "file:size": p["bytes"],
                                    "file:checksum": "1220" + p["sha256"],
                                    "raster:bands": [{"data_type": "float32", "nodata": p["nodata"], "unit": p["units"],
                                                      "spatial_resolution": p["resolution_m"]}]}},
                "links": [{"rel": "collection", "href": "collection.json"}, {"rel": "root", "href": "../catalog.json"}]})
            ids.append(iid)
        dump(f"{layer}/collection.json", {
            "type": "Collection", "stac_version": "1.0.0", "id": layer,
            "description": f"{spec.LAYERS[layer]['title']} — REGIONAL SCREENING ({spec.LAYERS[layer]['quantity']})",
            "license": "proprietary", "pe:licence_note": "derived from Copernicus WorldDEM-30 and HydroSHEDS-based extents; "
                                                         "internal engineering use — distribution not cleared",
            "extent": {"spatial": {"bbox": [[min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes),
                                             max(b[3] for b in boxes)]]},
                       "temporal": {"interval": [[min(f"{p['scenario_date'][0]}T00:00:00Z" for p in items),
                                                  max(f"{p['scenario_date'][1]}T00:00:00Z" for p in items)]]}},
            "links": [{"rel": "root", "href": "../catalog.json"}] + [{"rel": "item", "href": f"{i}.json"} for i in ids]})
        cat["links"].append({"rel": "child", "href": f"{layer}/collection.json"})
    dump("catalog.json", cat)
    return sorted(written)


def verify(run_dir: Path) -> dict:
    """Every file of a run against its manifest; the manifest and the bundle against their own declared SHA-256."""
    run_dir = Path(run_dir)
    man = json.loads((run_dir / "flood-manifest.json").read_text(encoding="utf-8"))
    bun = json.loads((run_dir / "flood-bundle.json").read_text(encoding="utf-8"))
    missing, bad = [], []
    for rel, f in man["files"].items():
        p = run_dir / rel
        if not p.is_file():
            missing.append(rel)
        elif p.stat().st_size != f["bytes"] or sha256_file(p) != f["sha256"]:
            bad.append(rel)
    return {"run_id": man["run_id"], "files": len(man["files"]), "missing": missing, "mismatched": bad,
            "manifest_self_hash_ok": man.get("manifest_sha256") == body_sha256(man, "manifest_sha256"),
            "bundle_self_hash_ok": bun.get("bundle_sha256") == body_sha256(bun, "bundle_sha256"),
            "ok": not missing and not bad and man.get("manifest_sha256") == body_sha256(man, "manifest_sha256")
                  and bun.get("bundle_sha256") == body_sha256(bun, "bundle_sha256")}
