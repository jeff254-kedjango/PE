"""Raster quality per dataset and per target county, on the actual county geometries.

Zones per county: the geoBoundaries county (operational baseline), the OCHA county (independent
reference, sensitivity) and the county's M3 processing extent (the 05 §6.5 NoData scope).

Pixel inclusion rule: a pixel belongs to a zone when its CENTRE lies inside the zone polygon (GDAL
rasterisation, ALL_TOUCHED=FALSE), evaluated in the raster's own CRS. Geographic coverage is measured
separately with vectors: area(zone ∩ raster footprint) / area(zone) in EPSG:6933. Every raster is read
in bounded row blocks of the zone window: no file is read whole (WorldCover tiles are 1.3 GB decoded).
"""
from __future__ import annotations

import math
import re
import time
from pathlib import Path
from typing import Callable, Dict, List

import numpy as np
from osgeo import gdal, ogr, osr

from . import geo, spec
from .report import gate

BLOCK_ROWS = 1024
ZONES = ("county_geoboundaries", "county_ocha", "processing_extent")


class Acc:
    """Streaming statistics of one zone."""

    def __init__(self, hist_range=None, hist_bins=None, categorical=False):
        self.n = self.nodata = self.invalid = self.nonfinite = self.zeros = 0
        self.sum = self.sumsq = 0.0
        self.min = math.inf
        self.max = -math.inf
        self.categorical = categorical
        self.classes = np.zeros(256, dtype=np.int64) if categorical else None
        self.hist = np.zeros(hist_bins, dtype=np.int64) if hist_bins else None
        self.hist_range = hist_range

    def add(self, vals: np.ndarray, nodata_mask: np.ndarray, invalid_mask: np.ndarray, nonfinite: int = 0) -> None:
        self.n += vals.size
        self.nodata += int(nodata_mask.sum())
        self.nonfinite += nonfinite
        good = ~nodata_mask & ~invalid_mask
        self.invalid += int((invalid_mask & ~nodata_mask).sum())
        v = vals[good]
        if self.categorical:
            self.classes += np.bincount(v.astype(np.int64), minlength=256)[:256]
            return
        if v.size:
            v64 = v.astype(np.float64)
            self.sum += float(v64.sum())
            self.sumsq += float((v64 * v64).sum())
            self.min = min(self.min, float(v64.min()))
            self.max = max(self.max, float(v64.max()))
            self.zeros += int((v64 == 0).sum())
            if self.hist is not None:
                h, _ = np.histogram(v64, bins=self.hist.size, range=self.hist_range)
                self.hist += h

    def result(self) -> dict:
        valid = self.n - self.nodata - self.invalid
        out = {"pixels": self.n, "nodata_pixels": self.nodata, "invalid_pixels": self.invalid,
               "nonfinite_pixels": self.nonfinite, "valid_pixels": valid,
               "nodata_pct": 100 * self.nodata / self.n if self.n else None,
               "valid_pct": 100 * valid / self.n if self.n else None}
        if self.categorical:
            tot = int(self.classes.sum())
            out["classes"] = {int(k): {"pixels": int(c), "pct": 100 * c / tot if tot else 0.0}
                              for k, c in enumerate(self.classes) if c}
            return out
        if valid > 0:
            mean = self.sum / valid
            out.update({"min": self.min, "max": self.max, "mean": mean,
                        "std": math.sqrt(max(0.0, self.sumsq / valid - mean * mean)), "zero_valued_pixels": self.zeros})
            if self.hist is not None:
                cum = np.cumsum(self.hist)
                lo, hi = self.hist_range
                w = (hi - lo) / self.hist.size
                for q in (1, 50, 99):
                    k = int(np.searchsorted(cum, q / 100 * cum[-1]))
                    out[f"p{q:02d}"] = lo + (k + 0.5) * w
        return out


def _window(gt, xs, ys, env):
    """Pixel window of envelope (minx,maxx,miny,maxy) clipped to the raster (north-up)."""
    x0 = max(0, int(math.floor((env[0] - gt[0]) / gt[1])))
    x1 = min(xs, int(math.ceil((env[1] - gt[0]) / gt[1])))
    y0 = max(0, int(math.floor((env[3] - gt[3]) / gt[5])))
    y1 = min(ys, int(math.ceil((env[2] - gt[3]) / gt[5])))
    return (x0, y0, x1 - x0, y1 - y0) if x1 > x0 and y1 > y0 else None


def zone_stats(path: Path, zones: Dict[str, ogr.Geometry], classify: Callable, make_acc: Callable,
               zone_srs: osr.SpatialReference = None) -> Dict[str, dict]:
    """One pass over the window covering every zone; per-zone accumulators. `classify(vals)` →
    (nodata_mask, invalid_mask, nonfinite_count)."""
    ds = gdal.Open(str(path))
    band = ds.GetRasterBand(1)
    gt, wkt = ds.GetGeoTransform(), ds.GetProjection()
    rsrs = geo.verified_srs(wkt, Path(path).name)       # the CRS the file declares; none / unreadable → CRSError
    zone_srs = zone_srs if zone_srs is not None else geo.WGS84
    tz = {k: geo.transformed(g, rsrs, zone_srs) for k, g in zones.items()}
    accs = {k: make_acc() for k in zones}
    envs = [g.GetEnvelope() for g in tz.values()]
    env = (min(e[0] for e in envs), max(e[1] for e in envs), min(e[2] for e in envs), max(e[3] for e in envs))
    win = _window(gt, ds.RasterXSize, ds.RasterYSize, env)
    read = 0
    if win:
        x0, y0, w, h = win
        for r in range(y0, y0 + h, BLOCK_ROWS):
            rows = min(BLOCK_ROWS, y0 + h - r)
            vals = band.ReadAsArray(x0, r, w, rows)
            read += vals.nbytes
            bgt = (gt[0] + x0 * gt[1], gt[1], 0.0, gt[3] + r * gt[5], 0.0, gt[5])
            nod, inv, nonfin = classify(vals)
            for k, g in tz.items():
                m = geo.mask_for_window(g, bgt, w, rows, wkt, geom_srs=rsrs, what=Path(path).name)
                if m.any():
                    accs[k].add(vals[m], nod[m], inv[m], int(nonfin[m].sum()) if hasattr(nonfin, "sum") else 0)
    ds = None
    return {k: a for k, a in accs.items()}, read


def merge(accs: List[Acc], make_acc) -> Acc:
    out = make_acc()
    for a in accs:
        out.n += a.n; out.nodata += a.nodata; out.invalid += a.invalid; out.nonfinite += a.nonfinite
        out.zeros += a.zeros; out.sum += a.sum; out.sumsq += a.sumsq
        out.min = min(out.min, a.min); out.max = max(out.max, a.max)
        if out.classes is not None:
            out.classes += a.classes
        if out.hist is not None:
            out.hist += a.hist
    return out


def coverage_pct(zone: ogr.Geometry, footprints_wgs84: List[ogr.Geometry]) -> float:
    fp = geo.union(footprints_wgs84)
    z = geo.to_equal_area(zone)
    return 100 * geo.surface_area(z.Intersection(geo.to_equal_area(fp))) / z.GetArea()


def footprint_wgs84(path: Path) -> ogr.Geometry:
    ds = gdal.Open(str(path))
    fp = geo.footprint(ds)
    s = geo.raster_srs(ds.GetProjection())
    ds = None
    return geo.transformed(fp, geo.WGS84, s)


def raster_meta(path: Path) -> dict:
    ds = gdal.Open(str(path))
    b = ds.GetRasterBand(1)
    s = osr.SpatialReference(wkt=ds.GetProjection())
    try:
        s.AutoIdentifyEPSG()          # raises for a CRS with no EPSG equivalent (SoilGrids IGH): expected
    except RuntimeError:
        pass
    m = {"size": [ds.RasterXSize, ds.RasterYSize], "geotransform": list(ds.GetGeoTransform()),
         "data_type": gdal.GetDataTypeName(b.DataType), "nodata": b.GetNoDataValue(),
         "epsg": s.GetAuthorityCode(None), "wkt": ds.GetProjection(), "bands": ds.RasterCount,
         "registration": ds.GetMetadataItem("AREA_OR_POINT"), "layout": ds.GetMetadata("IMAGE_STRUCTURE").get("LAYOUT"),
         "scale": b.GetScale(), "offset": b.GetOffset(), "metadata": ds.GetMetadata()}
    ds = None
    return m


def _zones(targets, extents_by_county, county):
    return {"county_geoboundaries": targets["geoboundaries"][county], "county_ocha": targets["ocha"][county],
            "processing_extent": extents_by_county[county]}


def _tiled_4326(root, report, ds_id, cfg, product, targets, extents_by_county, classify, make_acc, nodata_key, perf):
    files = sorted((root / spec.DATASETS[ds_id]["dir"]).glob("*.tif"))
    metas = {f.name: raster_meta(f) for f in files}
    # grid / alignment
    mis = []
    for n, m in metas.items():
        gt = m["geotransform"]
        px = product["pixel"]
        half = px / 2 if m["registration"] == "Point" else 0.0
        ok = (tuple(m["size"]) == product["size"] and abs(gt[1] - px) < 1e-15 and abs(-gt[5] - px) < 1e-15
              and gt[2] == gt[4] == 0 and m["epsg"] == str(product["epsg"]) and m["data_type"] == product["type"]
              and abs(((gt[0] + half) / (product["size"][0] * px)) - round((gt[0] + half) / (product["size"][0] * px))) < 1e-9
              and abs(((gt[3] - half) / (product["size"][1] * px)) - round((gt[3] - half) / (product["size"][1] * px))) < 1e-9)
        if not ok:
            mis.append(n)
    fps = {}
    for n, f in zip(metas, files):        # a tile in another CRS is a misaligned tile, not a crash
        if metas[n]["epsg"] == str(product["epsg"]):
            fps[n] = footprint_wgs84(f)
        elif n not in mis:
            mis.append(n)
    files = [f for f in files if f.name in fps]
    overlap = 0.0
    names = sorted(fps)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            overlap += geo.surface_area(geo.to_equal_area(fps[a]).Intersection(geo.to_equal_area(fps[b])))
    report.add(id=f"rasters.{ds_id}.grid", requirement="every tile on the product grid (size, pixel size, CRS, type, tile origin) "
               "and tiles neither overlap nor misalign", threshold=0, authority=spec.THRESHOLDS["misaligned_tiles"]["authority"],
               measured={"tiles": len(metas), "misaligned": len(mis), "overlap_km2": overlap / 1e6,
                         "registration": sorted({str(m["registration"]) for m in metas.values()})},
               status=gate(not mis and overlap / 1e6 < 1e-6), dataset=ds_id, scope="all tiles",
               method="geotransform vs product grid; pairwise footprint overlap (EPSG:6933)", note=", ".join(mis))
    report.add(id=f"rasters.{ds_id}.resolution", requirement="actual resolution equals the product resolution exactly",
               threshold=f"{product['pixel']!r} deg", authority=spec.THRESHOLDS["resolution_exact"]["authority"],
               measured=sorted({repr(m["geotransform"][1]) for m in metas.values()}),
               status=gate(all(abs(m["geotransform"][1] - product["pixel"]) < 1e-15 for m in metas.values())),
               dataset=ds_id, scope="all tiles", method="geotransform pixel size")
    out = {"files": len(files), "bytes_read": 0, "counties": {}}
    t0 = time.monotonic()
    for county in spec.COUNTIES:
        zones = _zones(targets, extents_by_county, county)
        per = {k: [] for k in zones}
        for f in files:
            fe = fps[f.name].GetEnvelope()
            ze = [g.GetEnvelope() for g in zones.values()]
            if not any(not (e[0] > fe[1] or e[1] < fe[0] or e[2] > fe[3] or e[3] < fe[2]) for e in ze):
                continue
            accs, read = zone_stats(f, zones, classify, make_acc)
            out["bytes_read"] += read
            for k, a in accs.items():
                per[k].append(a)
        res = {}
        for k, g in zones.items():
            r = merge(per[k], make_acc).result()
            r["coverage_pct"] = coverage_pct(g, list(fps.values()))
            res[k] = r
        out["counties"][county] = res
        thr = spec.THRESHOLDS[nodata_key]["value"]
        for k in ZONES:
            r = res[k]
            ok = r["pixels"] > 0 and r["nodata_pct"] <= thr and r["coverage_pct"] >= 99.999
            report.add(id=f"rasters.{ds_id}.nodata.{county.lower()}.{k}",
                       requirement=f"NoData ≤ {thr} % and full geographic coverage ({k.replace('_', ' ')})",
                       threshold={"nodata_pct_max": thr, "coverage_pct_min": 99.999},
                       authority=spec.THRESHOLDS[nodata_key]["authority"] + ("" if k == "processing_extent" else " — county scope, reported"),
                       measured={"nodata_pct": r["nodata_pct"], "coverage_pct": r["coverage_pct"], "pixels": r["pixels"],
                                 "invalid_pixels": r["invalid_pixels"]},
                       status=gate(ok), dataset=ds_id, scope=f"{county} / {k}",
                       method="pixel-centre masks on the zone geometry; coverage by vector overlay (EPSG:6933)")
    perf[ds_id] = {"seconds": time.monotonic() - t0, "files": len(files), "bytes_read": out["bytes_read"]}
    out["tiles"] = {n: {k: v for k, v in m.items() if k not in ("wkt", "metadata")} for n, m in metas.items()}
    out["tiles_excluded_wrong_crs"] = sorted(set(metas) - set(fps))
    return out, metas


def dem(root, report, targets, extents_by_county, perf) -> dict:
    p = spec.DEM
    cand = np.array(p["documented_nodata_candidates"], dtype=np.float32)
    lo, hi = p["plausible_m"]

    def classify(v):
        nonfin = ~np.isfinite(v)
        nod = nonfin | np.isin(v, cand)
        inv = ~nod & ((v < lo) | (v > hi))
        return nod, inv, nonfin
    out, metas = _tiled_4326(root, report, "copernicus_dem_glo30_public", spec.DATASETS["copernicus_dem_glo30_public"], p,
                             targets, extents_by_county, classify, lambda: Acc((-100.0, 6000.0), 6100),
                             "dem_nodata_pct", perf)
    declared = sorted({str(m["nodata"]) for m in metas.values()})
    report.add(id="rasters.copernicus_dem_glo30_public.nodata_encoding",
               requirement="NoData interpretation established from metadata and actual encoding (zero / negative never assumed NoData)",
               threshold="documented", authority="PRODUCT",
               measured={"declared_nodata": declared, "counted_as_nodata": "non-finite or a documented fill value " + str(p["documented_nodata_candidates"]),
                         "documented_fill_found": sum(r[k]["nodata_pixels"] for r in out["counties"].values() for k in ZONES)},
               status=gate(declared == ["None"] and all(r[k]["nonfinite_pixels"] == 0 for r in out["counties"].values() for k in ZONES)),
               dataset="copernicus_dem_glo30_public", scope="11 tiles",
               method="band metadata + value scan",
               note="No NoData is declared in the files. Zero is a valid elevation (sea level; ocean pixels are 0) and is NOT "
                    "treated as NoData; it is reported as zero_valued_pixels. The −32767 fill value is the Copernicus DEM handbook "
                    "value — its text was not re-read in M3 (NOT VERIFIED); no such value occurs in the zones.")
    implaus = {c: {k: out["counties"][c][k]["invalid_pixels"] for k in ZONES} for c in spec.COUNTIES}
    report.add(id="rasters.copernicus_dem_glo30_public.implausible", requirement=f"elevations within {lo}..{hi} m",
               threshold=0, authority=spec.THRESHOLDS["implausible_cells"]["authority"], measured=implaus,
               status=gate(all(v == 0 for d in implaus.values() for v in d.values())),
               dataset="copernicus_dem_glo30_public", scope="3 counties", method="value range per zone")
    report.add(id="rasters.copernicus_dem_glo30_public.surface_model",
               requirement="the layer is labelled a Digital SURFACE Model (not bare earth)", threshold="DSM",
               authority="APPROVED (07 M3 row: DEM (DSM labelled); 02 §7.2)",
               measured=sorted({"DSM" if "DSM" in n else "?" for n in metas}), status=gate(all("DSM" in n for n in metas)),
               dataset="copernicus_dem_glo30_public", scope="11 tiles", method="product file names (Copernicus_DSM_COG_10_…)")
    from . import licences as _lic
    ev = root / "licences/copernicus_dem/cdse_cop_dem_collection.html"
    spec_txt = {}
    if ev.exists():
        t = _lic.text_of(ev)
        for k, ph in (("absolute_vertical", "Absolute vertical accuracy < 4m (90% linear error)"),
                      ("relative_vertical", "Relative vertical accuracy < 2m for slopes below or equal 20%; < 4m for slopes above 20%"),
                      ("absolute_horizontal", "Absolute horizontal accuracy < 6m (90% circular error)")):
            spec_txt[k] = ph if ph in t else None
    report.add(id="rasters.copernicus_dem_glo30_public.provider_accuracy_specification",
               requirement="provider-published accuracy specification recorded with its source (PROVIDER-REPORTED, not measured locally)",
               threshold="recorded", authority="INFORMATIONAL (provider specification; CDSE COP-DEM collection page, stored evidence)",
               measured=spec_txt, status="INFORMATIONAL", dataset="copernicus_dem_glo30_public", scope="product-wide (global)",
               method="phrase found in licences/copernicus_dem/cdse_cop_dem_collection.html",
               note="These are global provider specifications. They are not an independent measurement in Nairobi, Mombasa or Nakuru.")
    report.add(id="rasters.copernicus_dem_glo30_public.vertical_accuracy",
               requirement="vertical accuracy vs surveyed / GNSS benchmarks", threshold="reported",
               authority="APPROVED (05 §6.5: reported where obtainable)", measured=None, status="PASS_WITH_LIMITATIONS",
               approval_id="dem_vertical_accuracy_not_obtainable",
               dataset="copernicus_dem_glo30_public", scope="3 counties", method="none available",
               note="No surveyed or GNSS benchmarks in hand (risk R-03): local vertical accuracy is NOT independently verified. Owner-approved "
                    "limitation: regional environmental and geographic use only; a Digital SURFACE Model (not bare-earth DTM); not validated "
                    "for cadastral survey, engineering design or precise site-level flood depth. The provider's specification "
                    "(provider_accuracy_specification) is not a substitute for independent benchmarks.")
    return out


def worldcover(root, report, targets, extents_by_county, perf) -> dict:
    p = spec.WORLDCOVER
    valid = np.zeros(256, dtype=bool)
    valid[list(p["classes"])] = True

    def classify(v):
        nod = v == p["nodata"]
        return nod, ~nod & ~valid[v], np.zeros(v.shape, dtype=bool)
    out, metas = _tiled_4326(root, report, "esa_worldcover_2021_v200", spec.DATASETS["esa_worldcover_2021_v200"], p, targets,
                             extents_by_county, classify, lambda: Acc(categorical=True), "worldcover_nodata_pct", perf)
    declared = sorted({str(m["nodata"]) for m in metas.values()})
    legend_ok = all("10  Tree cover" in (m["metadata"].get("legend") or "") for m in metas.values())
    report.add(id="rasters.esa_worldcover_2021_v200.nodata_encoding", requirement="NoData declared as 0 (product encoding)",
               threshold=0, authority="PRODUCT (WorldCover v200: 0 = no data)", measured={"declared": declared, "legend_in_metadata": legend_ok},
               status=gate(declared == ["0.0"] and legend_ok), dataset="esa_worldcover_2021_v200", scope="6 tiles", method="band metadata")
    inv = {c: {k: out["counties"][c][k]["invalid_pixels"] for k in ZONES} for c in spec.COUNTIES}
    report.add(id="rasters.esa_worldcover_2021_v200.classes", requirement="every value is a documented WorldCover class (or NoData 0)",
               threshold=0, authority="PRODUCT (11 classes 10..100)", measured=inv,
               status=gate(all(v == 0 for d in inv.values() for v in d.values())), dataset="esa_worldcover_2021_v200",
               scope="3 counties", method="class lookup")
    out["licence"] = sorted({m["metadata"].get("license", "") for m in metas.values()})
    out["algorithm_version"] = sorted({m["metadata"].get("algorithm_version", "") for m in metas.values()})
    for c in spec.COUNTIES:
        for k in ZONES:
            cls = out["counties"][c][k].get("classes", {})
            out["counties"][c][k]["classes"] = {f"{v} {p['classes'].get(v, 'INVALID')}": d for v, d in sorted(cls.items())}
    return out


_SOIL_NAME = re.compile(r"^(?P<prop>[a-z0-9]+)_(?P<depth>\d+-\d+cm)_(?P<stat>mean|uncertainty)\.tif$")


def soilgrids(root, report, targets, extents_by_county, perf) -> dict:
    """SoilGrids 2.0 WCS subsets (native IGH CRS, custom WKT — no EPSG code expected)."""
    t0 = time.monotonic()
    base = root / spec.DATASETS["soilgrids_2"]["dir"]
    out = {"counties": {}, "bytes_read": 0}
    grid_bad, res_bad, lattice_bad, crs_bad, pair_bad = [], [], [], [], []
    implausible, unexpected_fill = {}, {}
    for county in spec.COUNTIES:
        cdir = base / spec.COUNTY_SLUG[county]
        files = sorted(cdir.glob("*.tif"))
        metas = {f.name: raster_meta(f) for f in files}
        ref = next(iter(metas.values()))
        for n, m in metas.items():
            if (m["size"], m["geotransform"], m["wkt"], m["data_type"]) != (ref["size"], ref["geotransform"], ref["wkt"], "Int16"):
                grid_bad.append(f"{county}/{n}")
        gt = ref["geotransform"]
        if abs(gt[1] - spec.SOIL_NOMINAL_RES_M) > 1e-9 or abs(-gt[5] - spec.SOIL_NOMINAL_RES_M) > 1e-9:
            res_bad.append(county)
        ox, oy = spec.SOIL_NATIVE_ORIGIN
        fx, fy = (gt[0] - ox) / spec.SOIL_NOMINAL_RES_M, (oy - gt[3]) / spec.SOIL_NOMINAL_RES_M
        if abs(fx - round(fx)) > 1e-6 or abs(fy - round(fy)) > 1e-6:
            lattice_bad.append(county)
        wkt = ref["wkt"]
        if not ("Interrupted_Goode_Homolosine" in wkt or "igh" in wkt.lower() or "Goode" in wkt):
            crs_bad.append(county)
        for prop in spec.SOIL_PROPERTIES:
            for depth in spec.SOIL_DEPTHS:
                a, b = metas.get(f"{prop}_{depth}_mean.tif"), metas.get(f"{prop}_{depth}_uncertainty.tif")
                if not a or not b or (a["size"], a["geotransform"]) != (b["size"], b["geotransform"]):
                    pair_bad.append(f"{county}/{prop}_{depth}")
        # inferred fill: cells where BOTH pH and bulk density means are 0 (physically impossible)
        s = geo.raster_srs(wkt)
        zones = _zones(targets, extents_by_county, county)
        fp = footprint_wgs84(files[0])
        zone_px = {}
        res = {"grid": {k: v for k, v in ref.items() if k not in ("wkt", "metadata")}, "depths": {}}
        for depth in spec.SOIL_DEPTHS:
            ph = gdal.Open(str(cdir / f"phh2o_{depth}_mean.tif")).ReadAsArray()
            bd = gdal.Open(str(cdir / f"bdod_{depth}_mean.tif")).ReadAsArray()
            fill = (ph == 0) & (bd == 0)
            if not zone_px:
                for k, g in zones.items():
                    zone_px[k] = geo.mask_for_window(geo.transformed(g, s), gt, ref["size"][0], ref["size"][1], wkt,
                                                     geom_srs=s, what=f"{county}/{files[0].name}")
            d = {"fill_rule": "phh2o_mean == 0 AND bdod_mean == 0 (undeclared fill; inferred)", "zones": {}}
            texture = sum(gdal.Open(str(cdir / f"{p}_{depth}_mean.tif")).ReadAsArray().astype(np.int32) for p in ("clay", "sand", "silt"))
            lo_t, hi_t = spec.THRESHOLDS["texture_sum_tolerance"]["value"]
            for k, m in zone_px.items():
                n = int(m.sum())
                d["zones"][k] = {"pixels": n, "nodata_pixels": int((fill & m).sum()),
                                 "nodata_pct": 100 * float((fill & m).sum()) / n if n else None,
                                 "coverage_pct": coverage_pct(zones[k], [fp]),
                                 "texture_sum_out_of_tolerance": int((((texture < lo_t) | (texture > hi_t)) & m & ~fill).sum())}
            d["properties"] = {}
            for prop in spec.SOIL_PROPERTIES:
                u = spec.SOIL_UNITS[prop]
                for stat in spec.SOIL_STATS:
                    arr = gdal.Open(str(cdir / f"{prop}_{depth}_{stat}.tif")).ReadAsArray()
                    out["bytes_read"] += arr.nbytes
                    m = zone_px["processing_extent"] & ~fill
                    v = arr[m]
                    fill_vals = sorted(int(x) for x in np.unique(arr[fill])) if fill.any() else []
                    key = f"{county}/{prop}_{depth}_{stat}"
                    if stat == "mean":
                        lo, hi = u["plausible"]
                        bad = int(((v < lo) | (v > hi)).sum())
                    else:
                        bad = int(((v < 0) | (v == 32767)).sum())
                    if bad:
                        implausible[key] = bad
                    if fill.any() and stat == "mean" and fill_vals != [0]:
                        unexpected_fill[key] = fill_vals
                    d["properties"][f"{prop}_{stat}"] = {
                        "stored_unit": u["stored"] if stat == "mean" else "ratio x10",
                        "conversion": f"/ {u['factor']} → {u['conventional']}" if stat == "mean" else "/ 10 → ratio",
                        "min": int(v.min()) if v.size else None, "max": int(v.max()) if v.size else None,
                        "mean": float(v.mean()) if v.size else None, "implausible": bad, "fill_values": fill_vals}
            res["depths"][depth] = d
        out["counties"][county] = res
    report.add(id="rasters.soilgrids_2.crs", requirement="native WGS84 Interrupted Goode Homolosine CRS (custom WKT; no EPSG code expected)",
               threshold="IGH", authority="PRODUCT (SoilGrids 2.0)", measured={"counties_not_igh": crs_bad},
               status=gate(not crs_bad), dataset="soilgrids_2", scope="252 files", method="WKT projection name",
               note="The acquisition labels it 'EPSG:152160' (ISRIC's convention); no EPSG authority code is required.")
    report.add(id="rasters.soilgrids_2.grid_consistency", requirement="all 84 files of a county share one grid; mean and uncertainty aligned",
               threshold=0, authority=spec.THRESHOLDS["misaligned_tiles"]["authority"],
               measured={"files_off_county_grid": len(grid_bad), "misaligned_mean_uncertainty_pairs": len(pair_bad)},
               status=gate(not grid_bad and not pair_bad), dataset="soilgrids_2", scope="3 × 84 files", method="size + geotransform + WKT equality",
               note=", ".join((grid_bad + pair_bad)[:6]))
    meas_res = {c: out["counties"][c]["grid"]["geotransform"][1:6:4] for c in spec.COUNTIES}
    report.add(id="rasters.soilgrids_2.resolution", requirement="actual resolution equals the declared 250 m exactly",
               threshold="250 m", authority=spec.THRESHOLDS["resolution_exact"]["authority"], measured=meas_res,
               status=gate(not res_bad), dataset="soilgrids_2", scope="3 counties", method="geotransform pixel size",
               note=("pixel sizes differ from 250 m — the WCS subsets were RESAMPLED onto a request-aligned grid "
                     f"(counties: {res_bad})") if res_bad else "")
    report.add(id="rasters.soilgrids_2.native_lattice", requirement="subset grid lies on the native SoilGrids 250 m lattice",
               threshold="aligned", authority="PRODUCT (native grid origin −19949000, 8361750; 250 m)",
               measured={"counties_off_lattice": lattice_bad}, status=gate(not lattice_bad), dataset="soilgrids_2",
               scope="3 counties", method="(origin − native origin) / 250 integral",
               note="Off-lattice origins: MapServer WCS resampled each subset (resampling method NOT VERIFIED); values are not the "
                    "native cells. Re-acquire native-grid windows (e.g. /vsicurl/ on the SoilGrids VRTs) to resolve." if lattice_bad else "")
    nod = {c: {d: out["counties"][c]["depths"][d]["zones"]["processing_extent"]["nodata_pct"] for d in spec.SOIL_DEPTHS} for c in spec.COUNTIES}
    thr = spec.THRESHOLDS["soil_nodata_pct"]["value"]
    report.add(id="rasters.soilgrids_2.nodata", requirement=f"inferred NoData ≤ {thr} % inside each processing extent",
               threshold=thr, authority=spec.THRESHOLDS["soil_nodata_pct"]["authority"], measured=nod,
               status=gate(all(v is not None and v <= thr for d in nod.values() for v in d.values())), dataset="soilgrids_2",
               scope="3 counties × 6 depths", method="inferred fill mask within the processing-extent mask",
               note="No NoData value is declared in the files; fill is inferred (pH 0 and bulk density 0 are physically impossible).")
    cov = {c: {k: out["counties"][c]["depths"]["0-5cm"]["zones"][k]["coverage_pct"] for k in ZONES} for c in spec.COUNTIES}
    report.add(id="rasters.soilgrids_2.coverage", requirement="full geographic coverage of county and processing extent",
               threshold=99.999, authority=spec.THRESHOLDS["coverage_pct"]["authority"], measured=cov,
               status=gate(all(v >= 99.999 for d in cov.values() for v in d.values())), dataset="soilgrids_2",
               scope="3 counties × 3 zones", method="file footprint (IGH → WGS84, densified) ∩ zone, EPSG:6933")
    report.add(id="rasters.soilgrids_2.values", requirement="property-specific plausible ranges; uncertainty non-negative and not 32767 outside fill",
               threshold=0, authority=spec.THRESHOLDS["implausible_cells"]["authority"],
               measured={"files_with_implausible": len(implausible), "cells": sum(implausible.values()),
                         "files_with_unexpected_fill_values": len(unexpected_fill)},
               status=gate(not implausible and not unexpected_fill), dataset="soilgrids_2", scope="processing extents",
               method="per-property stored-value ranges (PROPOSED) outside the inferred fill",
               note=str(dict(list(implausible.items())[:6])))
    tex = {c: {d: out["counties"][c]["depths"][d]["zones"]["processing_extent"]["texture_sum_out_of_tolerance"]
               for d in spec.SOIL_DEPTHS} for c in spec.COUNTIES}
    report.add(id="rasters.soilgrids_2.texture_closure", requirement="clay + sand + silt ≈ 1000 g/kg (internal consistency)",
               threshold=spec.THRESHOLDS["texture_sum_tolerance"]["value"], authority=spec.THRESHOLDS["texture_sum_tolerance"]["authority"],
               measured=tex, status=gate(all(v == 0 for d in tex.values() for v in d.values())), dataset="soilgrids_2",
               scope="processing extents", method="per-cell sum of the three texture means")
    out["units"] = spec.SOIL_UNITS
    out["uncertainty_semantics"] = spec.SOIL_UNCERTAINTY_SEMANTICS
    perf["soilgrids_2"] = {"seconds": time.monotonic() - t0, "files": 252, "bytes_read": out["bytes_read"]}
    return out


def chirps(root, report, targets, extents_by_county, perf) -> dict:
    t0 = time.monotonic()
    p = spec.CHIRPS_GRID
    files = sorted((root / spec.DATASETS[spec.CHIRPS_DATASET]["dir"]).glob("chirps-v3.0.*.tif"))
    ref, bad_grid, bad_vals, nodata_bad = None, [], {}, []
    months = []
    series = {c: {k: [] for k in ZONES} for c in spec.COUNTIES}
    masks = None
    crs_refused = []
    nod_pct = {c: {k: 0.0 for k in ZONES} for c in spec.COUNTIES}
    nbytes = 0
    for f in files:
        months.append(re.search(r"(\d{4}\.\d{2})\.tif$", f.name).group(1))
        ds = gdal.Open(str(f))
        b = ds.GetRasterBand(1)
        gt, wkt = ds.GetGeoTransform(), ds.GetProjection()
        try:        # the zones are EPSG:4326 and are laid on this grid untransformed: the file must DECLARE EPSG:4326
            geo.require_crs(wkt, geo.WGS84, f.name)
        except geo.CRSError as exc:
            crs_refused.append(str(exc))
            ds = None
            continue
        key = (ds.RasterXSize, ds.RasterYSize, gt, gdal.GetDataTypeName(b.DataType))
        ref = ref or key
        if key != ref or (ds.RasterXSize, ds.RasterYSize) != p["size"] or abs(gt[1] - p["pixel"]) > 0 or key[3] != p["type"]:
            bad_grid.append(f.name)
        if b.GetNoDataValue() != p["nodata"]:
            nodata_bad.append(f.name)
        a = b.ReadAsArray()
        nbytes += a.nbytes
        ds = None
        nod = a == p["nodata"]
        bad = int((~nod & (~np.isfinite(a) | (a < 0))).sum())
        if bad:
            bad_vals[f.name] = bad
        if masks is None:
            masks = {c: {k: geo.mask_for_window(g, gt, a.shape[1], a.shape[0], wkt, geom_srs=geo.WGS84, what=f.name)
                         for k, g in _zones(targets, extents_by_county, c).items()} for c in spec.COUNTIES}
        for c in spec.COUNTIES:
            for k, m in masks[c].items():
                sel = m & ~nod
                series[c][k].append(float(a[sel].mean()) if sel.any() else None)
                nod_pct[c][k] = max(nod_pct[c][k], 100 * float((m & nod).sum()) / max(1, int(m.sum())))
    if crs_refused:     # no statistic is produced under an assumed CRS: the phase is BLOCKED with the files named
        raise geo.CRSError(f"{len(crs_refused)} of {len(files)} CHIRPS rasters without a verified EPSG:4326 CRS: "
                           + "; ".join(crs_refused[:5]) + (" …" if len(crs_refused) > 5 else ""))
    want = []
    y, mo = spec.CHIRPS_FIRST
    while (y, mo) <= spec.CHIRPS_LAST:
        want.append(f"{y:04d}.{mo:02d}")
        y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
    report.add(id="rasters.chirps_v3_monthly_m3_extent.periods", requirement="exactly 550 continuous monthly rasters 1981.01–2026.10",
               threshold={"missing": 0, "duplicate": 0}, authority=spec.THRESHOLDS["missing_chirps_months"]["authority"],
               measured={"files": len(files), "missing": sorted(set(want) - set(months))[:12],
                         "unexpected": sorted(set(months) - set(want))[:12], "duplicates": len(months) - len(set(months))},
               status=gate(months == want), dataset="chirps_v3_monthly_m3_extent", scope="raster files", method="file names, ordered")
    report.add(id="rasters.chirps_v3_monthly_m3_extent.grid", requirement=f"identical {p['size'][0]} × {p['size'][1]} EPSG:4326 Float32 grid at the native 0.05° (float32) cell size, NoData −9999",
               threshold={"misaligned": 0, "nodata_mismatch": 0}, authority=spec.THRESHOLDS["misaligned_tiles"]["authority"],
               measured={"misaligned": len(bad_grid), "nodata_not_-9999": len(nodata_bad), "geotransform": list(ref[2]) if ref else None},
               status=gate(not bad_grid and not nodata_bad and ref is not None), dataset="chirps_v3_monthly_m3_extent",
               scope="550 files", method="size + geotransform + type + NoData equality",
               note="0.05000000074505806° is the float32 representation of 0.05° stored by CHC (product notice): exact for this product.")
    report.add(id="rasters.chirps_v3_monthly_m3_extent.values", requirement="valid rainfall finite and ≥ 0 mm/month",
               threshold=0, authority=spec.THRESHOLDS["implausible_cells"]["authority"],
               measured={"files_with_invalid": len(bad_vals), "cells": sum(bad_vals.values())}, status=gate(not bad_vals),
               dataset="chirps_v3_monthly_m3_extent", scope=f"{len(files)} files × {p['size'][0] * p['size'][1]} cells", method="value scan")
    thr = spec.THRESHOLDS["chirps_nodata_pct"]["value"]
    fp0 = footprint_wgs84(files[0])
    cov = {c: {k: coverage_pct(g, [fp0]) for k, g in _zones(targets, extents_by_county, c).items()} for c in spec.COUNTIES}
    gaps = {}
    g0 = gdal.Open(str(files[0])).GetGeoTransform()
    for c in spec.COUNTIES:
        for k, g in _zones(targets, extents_by_county, c).items():
            d = g.Difference(fp0)
            if d.IsEmpty() or geo.surface_area(geo.to_equal_area(d)) == 0:
                continue
            e, px, n = d.GetEnvelope(), g0[1], 0
            for i in range(math.floor((e[0] - g0[0]) / px) - 1, math.ceil((e[1] - g0[0]) / px) + 1):
                for j in range(math.floor((g0[3] - e[3]) / px) - 1, math.ceil((g0[3] - e[2]) / px) + 1):
                    pt = ogr.Geometry(ogr.wkbPoint)
                    pt.AddPoint_2D(g0[0] + (i + 0.5) * px, g0[3] - (j + 0.5) * px)
                    n += int(g.Contains(pt) and not fp0.Contains(pt))
            gaps[f"{c}/{k}"] = {"uncovered_km2": geo.surface_area(geo.to_equal_area(d)) / 1e6, "uncovered_bounds": list(e),
                                "product_cell_centres_in_zone_outside_crop": n}
    report.add(id="rasters.chirps_v3_monthly_m3_extent.coverage", requirement="full coverage per zone; NoData (worst month) reported",
               threshold={"coverage_pct_min": 99.999, "nodata_pct": "0 passes; > 0 needs an approved threshold (none exists)"},
               authority=spec.THRESHOLDS["coverage_pct"]["authority"] + "; NoData: no approved threshold",
               measured={"coverage_pct": cov, "worst_month_nodata_pct": nod_pct, "uncovered": gaps},
               status=(gate(all(v >= 99.999 for d in cov.values() for v in d.values())) if all(v == 0 for d in nod_pct.values() for v in d.values())
                       else "FAIL" if not all(v >= 99.999 for d in cov.values() for v in d.values()) else "NOT_VERIFIED"),
               dataset="chirps_v3_monthly_m3_extent", scope="3 counties × 3 zones",
               method="0.05° pixel-centre masks; crop footprint ∩ zone (EPSG:6933)",
               note="At 0.05° (~5.5 km) Mombasa county holds only a few cell centres: county-level means are coarse. No CHIRPS NoData "
                    "threshold is approved: the check passes only with 0 % NoData, otherwise it is NOT VERIFIED."
                    + (" Footprint shortfall against the corrected extents: " + "; ".join(
                        f"{k} {v['uncovered_km2']:.3f} km² ({v['product_cell_centres_in_zone_outside_crop']} CHIRPS cell centres in it)"
                        for k, v in gaps.items()) + ". Remedy: a supplementary crop of the missing edge row for all months, or owner "
                        "acceptance." if gaps else ""))
    summary = {}
    for c in spec.COUNTIES:
        summary[c] = {}
        for k in ZONES:
            vals = [v for v in series[c][k] if v is not None]
            summary[c][k] = {"cells_in_zone": int(masks[c][k].sum()), "months_with_value": len(vals),
                             "monthly_mean_mm": {"min": min(vals), "max": max(vals), "mean": sum(vals) / len(vals)} if vals else None}
    perf["chirps_v3_monthly_m3_extent"] = {"seconds": time.monotonic() - t0, "files": len(files), "bytes_read": nbytes}
    return {"counties": summary, "worst_month_nodata_pct": nod_pct, "coverage_pct": cov, "files": len(files)}


# ---- remediation: SoilGrids 2.0 NATIVE-lattice layers (soil/soilgrids_2_native) ---------------------------------

def soilgrids_historical(root, report, targets, extents_by_county, perf) -> dict:
    """The superseded WCS subsets, still measured so their defect stays on record — under 'historical.' ids, which
    no gate reads."""
    from .report import Report
    r = Report()
    out = soilgrids(root, r, targets, extents_by_county, perf)
    for c in r.checks:
        c.id = "historical." + c.id
        c.dataset = "soilgrids_2 (WCS subsets, superseded)"
        report.checks.append(c)
    perf["soilgrids_2_wcs_historical"] = perf.pop("soilgrids_2", {})
    return out


def _igh_roundtrip_m(bounds) -> float:
    to = osr.CoordinateTransformation(geo.IGH, geo.WGS84)
    back = osr.CoordinateTransformation(geo.WGS84, geo.IGH)
    worst = 0.0
    for x, y in ((bounds[0], bounds[1]), (bounds[2], bounds[3]), (bounds[0], bounds[3]), (bounds[2], bounds[1])):
        lon, lat, _ = to.TransformPoint(x, y)
        x2, y2, _ = back.TransformPoint(lon, lat)
        worst = max(worst, math.hypot(x2 - x, y2 - y))
    return worst


def soilgrids_native(root, report, targets, extents_by_county, perf, approvals=None) -> dict:
    """Native-lattice SoilGrids: completeness matrix, per-file identity / grid / CRS / NoData / units against the
    provider's VRT (acquisition record), coverage of county and corrected-extent zones, definitional value bounds,
    texture closure, mean vs uncertainty."""
    import json as _json
    from . import soil_native
    from .approvals import Approvals
    approvals = approvals or Approvals.load()
    t0 = time.monotonic()
    ds_id = "soilgrids_2_native"
    base = root / spec.DATASETS[ds_id]["dir"]
    rec_path = root / soil_native.RECORD
    rec = _json.loads(rec_path.read_text()) if rec_path.exists() else {"layers": {}}
    want = {(c, p, d, s) for c in spec.COUNTIES for p in spec.SOIL_PROPERTIES for d in spec.SOIL_DEPTHS for s in spec.SOIL_STATS}
    have = {}
    for f in sorted(base.glob("*/*.tif")) if base.is_dir() else []:
        m = _SOIL_NAME.match(f.name)
        cty = next((c for c in spec.COUNTIES if spec.COUNTY_SLUG[c] == f.parent.name), None)
        key = (cty, m["prop"], m["depth"], m["stat"]) if m and cty else ("?", f.parent.name, f.name, "?")
        have.setdefault(key, []).append(f)
    missing = sorted(want - set(have))
    unexpected = sorted(k for k in have if k not in want)
    dups = sorted(k for k, v in have.items() if len(v) > 1)
    matrix = {"expected": len(want), "present": len(set(have) & want), "missing": [list(k) for k in missing],
              "unexpected": [list(map(str, k)) for k in unexpected], "duplicates": [list(k) for k in dups]}
    report.add(id=f"rasters.{ds_id}.completeness", requirement="3 counties × 7 properties × 6 depths × {mean, uncertainty} = 252, "
               "no missing / duplicate / unexpected combination", threshold="252 / 0 / 0 / 0",
               authority=spec.THRESHOLDS["missing_soil_combinations"]["authority"],
               measured={k: (v if isinstance(v, int) else len(v)) for k, v in matrix.items()},
               status=gate(not missing and not unexpected and not dups and len(want) > 0), dataset=ds_id,
               scope="Nairobi, Mombasa, Nakuru", method="file-name matrix (machine-readable list in sections.rasters.soilgrids_2_native.matrix)")
    report.add(id=f"rasters.{ds_id}.depths", requirement="the six GlobalSoilMap depth intervals documented by ISRIC",
               threshold=sorted(spec.SOIL_DEPTH_TOPS_BOTTOMS), authority="PRODUCT (SoilGrids FAQ: depth intervals 0-5 … 100-200 cm)",
               measured=sorted({k[2] for k in have if k in want}),
               status=gate(set(spec.SOIL_DEPTHS) <= set(spec.SOIL_DEPTH_TOPS_BOTTOMS) and {k[2] for k in have if k in want} == set(spec.SOIL_DEPTHS)),
               dataset=ds_id, scope="all files", method="file names vs documented intervals")
    bad = {k: [] for k in ("identity", "lattice", "crs", "nodata_declaration", "dtype", "scale", "version", "stat_source", "county_grid")}
    per_file, out = {}, {"counties": {}, "bytes_read": 0, "matrix": matrix}
    roundtrip = 0.0
    county_grid = {}
    for (cty, p, d, st), fl in sorted(have.items()):
        if (cty, p, d, st) not in want:
            continue
        f = fl[0]
        rel = f.relative_to(root).as_posix()
        lay = rec["layers"].get(f"{p}_{d}_{st}")
        o = (lay or {}).get("outputs", {}).get(cty)
        meta = raster_meta(f)
        gt = meta["geotransform"]
        key = f"{cty}/{p}_{d}_{st}"
        if not lay or not o or o.get("sha256") != _sha(f) or not o.get("identical_to_source_window"):
            bad["identity"].append(key)
            continue
        sgt = lay["source"]["geotransform"]
        fx, fy = (gt[0] - sgt[0]) / 250.0, (sgt[3] - gt[3]) / 250.0
        if not (gt[1] == 250.0 and gt[5] == -250.0 and gt[2] == gt[4] == 0.0 and fx.is_integer() and fy.is_integer()
                and [int(fx), int(fy)] == o["src_window"][:2]):
            bad["lattice"].append(key)
        wkt = meta["wkt"]
        if not (("Interrupted Goode Homolosine" in wkt or "Interrupted_Goode_Homolosine" in wkt) and "WGS" in wkt):
            bad["crs"].append(key)
        if meta["nodata"] != lay["source"]["nodata"] or meta["nodata"] is None:
            bad["nodata_declaration"].append(key)
        if meta["data_type"] != lay["source"]["data_type"]:
            bad["dtype"].append(key)
        if meta["scale"] not in (None, 1.0) or meta["offset"] not in (None, 0.0):
            bad["scale"].append(key)
        md = meta["metadata"]
        smd = lay["source"]["metadata"]
        if any(md.get(k) != smd.get(k) for k in ("Code_version", "Outputs_version")) or not lay.get("vrt_sha256") \
                or not (lay.get("vrt_http") or {}).get("last_modified"):
            bad["version"].append(key)
        if not lay["vrt_url"].endswith(f"/{p}/{p}_{d}_{st}.vrt"):
            bad["stat_source"].append(key)
        bounds = (gt[0], gt[3], meta["size"][0], meta["size"][1])
        county_grid.setdefault(cty, set()).add(bounds)
        roundtrip = max(roundtrip, _igh_roundtrip_m(o["bounds_igh"]))
        per_file[key] = {"path": rel, "geotransform": gt, "size": meta["size"], "nodata": meta["nodata"], "data_type": meta["data_type"],
                         "source_vrt": lay["vrt_url"], "source_vrt_sha256": lay["vrt_sha256"], "src_window": o["src_window"],
                         "outputs_version": md.get("Outputs_version")}
    bad["county_grid"] = [c for c, g in county_grid.items() if len(g) != 1]
    checks = (("identity", "every output matches its acquisition record (SHA-256) and was verified cell-for-cell identical to the source VRT window",
               "PRODUCT (acquisition record)"),
              ("lattice", "pixel exactly 250 m, no rotation, origin on the SOURCE lattice: (origin − VRT origin) / 250 integral and equal to the recorded source window",
               "APPROVED (05 §6.5 declared vs actual resolution exact; 0 misaligned) + PRODUCT (native lattice)"),
              ("crs", "native WGS84 Interrupted Goode Homolosine (custom CRS; no EPSG code is required or invented)", "PRODUCT (SoilGrids 2.0)"),
              ("nodata_declaration", "declared NoData equals the provider's declaration in the source VRT", "PRODUCT (source VRT <NoDataValue>)"),
              ("dtype", "data type equals the source VRT band", "PRODUCT (source VRT)"),
              ("scale", "no scale / offset declared: stored integers are in the documented mapped units", "PRODUCT (SoilGrids FAQ: integer mapped units)"),
              ("version", "source identity: VRT URL, SHA-256 and HTTP Last-Modified recorded; Code_version / Outputs_version equal to the "
                          "source VRT's (ISRIC's uncertainty VRTs declare none)", "PRODUCT (source VRT metadata)"),
              ("stat_source", "mean files come from the provider's _mean layer, uncertainty files from its _uncertainty layer",
               "PRODUCT (SoilGrids layer naming)"),
              ("county_grid", "all 84 layers of a county share one window (identical bounds and size)", "APPROVED (05 §6.5 grid alignment)"))
    for k, req, auth in checks:
        report.add(id=f"rasters.{ds_id}.{k}", requirement=req, threshold=0, authority=auth,
                   measured={"files_checked": len(per_file), "failing": len(bad[k])},
                   status=gate(not bad[k] and len(per_file) == len(want)), dataset=ds_id, scope="252 files",
                   method="per-file metadata vs acquisition record / source VRT", note=", ".join(map(str, bad[k][:6])))
    report.add(id=f"rasters.{ds_id}.coordinate_operation", requirement="IGH ↔ WGS84 transformation reproducible (window corners round trip)",
               threshold="≤ 0.001 m", authority="PRODUCT (numerical consistency)",
               measured={"max_roundtrip_m": roundtrip, "operation": "+proj=igh +datum=WGS84 +units=m (PROJ); the file WKT names the "
                                                              "same Interrupted Goode Homolosine method on WGS 84"},
               status=gate(roundtrip <= 0.001 and len(per_file) > 0), dataset=ds_id, scope="window corners", method="PROJ forward + inverse")
    # values, per county, inside the zones
    masks_by_county = {}
    phys_bad, tex_bad, unc_same = {}, {}, []
    nod = {}
    cov = {}
    for cty in spec.COUNTIES:
        cdir = base / spec.COUNTY_SLUG[cty]
        files = sorted(cdir.glob("*.tif")) if cdir.is_dir() else []
        if not files:
            continue
        ref = raster_meta(files[0])
        gt, wkt = ref["geotransform"], ref["wkt"]
        zones = _zones(targets, extents_by_county, cty)
        fp = footprint_wgs84(files[0])
        masks = {k: geo.mask_for_window(geo.transformed(g, geo.IGH), gt, ref["size"][0], ref["size"][1], wkt, geom_srs=geo.IGH,
                                        what=f"{cty}/{files[0].name}") for k, g in zones.items()}
        masks_by_county[cty] = (masks["processing_extent"], gt, wkt)
        cov[cty] = {k: coverage_pct(g, [fp]) for k, g in zones.items()}
        res = {"window": {"geotransform": gt, "size": ref["size"]}, "zone_cells": {k: int(m.sum()) for k, m in masks.items()},
               "coverage_pct": cov[cty], "layers": {}}
        for d in spec.SOIL_DEPTHS:
            tex = {}
            for p in spec.SOIL_PROPERTIES:
                arrs = {}
                for st in spec.SOIL_STATS:
                    f = cdir / f"{p}_{d}_{st}.tif"
                    if not f.exists():
                        continue
                    ds = gdal.Open(str(f))
                    b = ds.GetRasterBand(1)
                    a = b.ReadAsArray()
                    nv = b.GetNoDataValue()
                    ds = None
                    out["bytes_read"] += a.nbytes
                    valid = a != nv
                    arrs[st] = (a, valid)
                    m = masks["processing_extent"]
                    v = a[m & valid].astype(np.int64)
                    key = f"{cty}/{p}_{d}_{st}"
                    nod.setdefault(key, 100.0 * float((m & ~valid).sum()) / max(1, int(m.sum())))
                    if st == "mean":
                        lo, hi = spec.SOIL_NATIVE_UNITS[p]["bounds"]
                        n_bad = int(((v < lo) | ((v > hi) if hi is not None else False)).sum())
                    else:
                        n_bad = int((v < 0).sum())
                    if n_bad:
                        phys_bad[key] = n_bad
                    u = spec.SOIL_NATIVE_UNITS[p]
                    res["layers"][f"{p}_{d}_{st}"] = {
                        "nodata_value": nv, "nodata_pct_extent": nod[key],
                        "nodata_pct_county": {z: 100.0 * float((masks[z] & ~valid).sum()) / max(1, int(masks[z].sum()))
                                              for z in ("county_geoboundaries", "county_ocha")},
                        "valid_cells_extent": int(v.size), "min": int(v.min()) if v.size else None, "max": int(v.max()) if v.size else None,
                        "mean": float(v.mean()) if v.size else None,
                        "unit": u["mapped"] if st == "mean" else "ratio (Q0.95−Q0.05)/Q0.50 × 10",
                        "conventional": (f"/{u['factor']} → {u['conventional']}" if st == "mean" else "/10 → ratio"),
                        "out_of_bounds": n_bad}
                if "mean" in arrs and "uncertainty" in arrs and np.array_equal(arrs["mean"][0], arrs["uncertainty"][0]):
                    unc_same.append(f"{cty}/{p}_{d}")
                if p in ("clay", "sand", "silt") and "mean" in arrs:
                    tex[p] = arrs["mean"]
            if len(tex) == 3:
                allv = tex["clay"][1] & tex["sand"][1] & tex["silt"][1] & masks["processing_extent"]
                ssum = tex["clay"][0].astype(np.int32) + tex["sand"][0] + tex["silt"][0]
                dev = np.abs(ssum[allv] - 1000)
                tex_bad[f"{cty}/{d}"] = {"cells": int(allv.sum()), "outside_tolerance": int((dev > spec.SOIL_TEXTURE_CLOSURE_G_KG).sum()),
                                         "max_abs_deviation": int(dev.max()) if dev.size else None,
                                         "nodata_masks_identical": bool(np.array_equal(tex["clay"][1], tex["sand"][1])
                                                                        and np.array_equal(tex["clay"][1], tex["silt"][1]))}
        out["counties"][cty] = res
    report.add(id=f"rasters.{ds_id}.coverage", requirement="full geographic coverage of both county geometries and the corrected processing extent",
               threshold=99.999, authority=spec.THRESHOLDS["coverage_pct"]["authority"], measured=cov,
               status=gate(len(cov) == len(spec.COUNTIES) and all(v >= 99.999 for d in cov.values() for v in d.values())),
               dataset=ds_id, scope="3 counties × 3 zones", method="window footprint (IGH → WGS84, densified) ∩ zone, EPSG:6933")
    # NoData: the PROVIDER's valid-data mask is the reference (owner decision soilgrids_provider_mask_policy) — no threshold
    mrec_path = root / soil_native.MASK_RECORD
    mrec = _json.loads(mrec_path.read_text()) if mrec_path.exists() else {"layers": {}}
    unverified, extra_missing, extra_valid, mismatched, zeros = [], 0, 0, [], 0
    for (cty, p, d, st) in sorted(want):
        o = (mrec["layers"].get(f"{p}_{d}_{st}") or {}).get("outputs", {}).get(cty)
        f = base / spec.COUNTY_SLUG[cty] / f"{p}_{d}_{st}.tif"
        if not o or not f.exists() or o.get("sha256") != _sha(f):
            unverified.append(f"{cty}/{p}_{d}_{st}")
            continue
        extra_missing += o["target_nodata_where_provider_valid"]
        extra_valid += o["target_valid_where_provider_nodata"]
        zeros += o["valid_zero_cells_preserved"]
        if not o["cell_for_cell_identical"] or not o["declared_nodata_equal"]:
            mismatched.append(f"{cty}/{p}_{d}_{st}")
    st_nod = ("FAIL" if extra_missing or extra_valid or mismatched else
              "NOT_VERIFIED" if unverified or not want else "PASS")
    by_c = {c: max((v for k, v in nod.items() if k.startswith(c + "/")), default=None) for c in spec.COUNTIES}
    report.add(id=f"rasters.{ds_id}.nodata", requirement="every target NoData cell is NoData in the provider's source grid; no cell missing "
               "where the provider holds a value; valid zeros preserved (provider mask is the reference — no NoData threshold)",
               threshold={"target_nodata_where_provider_valid": 0, "target_valid_where_provider_nodata": 0, "unverified_outputs": 0},
               authority="OWNER-APPROVED method (soilgrids_provider_mask_policy, M3 final remediation brief §3.3)",
               measured={"outputs_verified": len(want) - len(unverified), "outputs_unverified": len(unverified),
                         "target_nodata_where_provider_valid": extra_missing, "target_valid_where_provider_nodata": extra_valid,
                         "outputs_not_cell_identical": len(mismatched), "valid_zero_cells_preserved": zeros,
                         "worst_layer_nodata_pct_in_extent_by_county": by_c},
               status=st_nod, dataset=ds_id, scope="252 outputs", method="provider-mask verification record (independent re-read of "
               "every provider source window) + current file SHA-256",
               note=("unverified: " + ", ".join(unverified[:6])) if unverified else
                    "All NoData is provider masking (SoilGrids masks non-soil cells such as built-up land and water); per-layer shares "
                    "and their spatial structure in sections.rasters.soilgrids_2.nodata_breakdown.")
    out["nodata_breakdown"] = _nodata_breakdown(base, masks_by_county)
    report.add(id=f"rasters.{ds_id}.physical_bounds", requirement="mean values within the definitional range of the quantity in its "
               "mapped unit (fractions 0–1000 g/kg; pH×10 0–140; bulk density > 0; SOC 0–10000 dg/kg; CEC ≥ 0); uncertainty ≥ 0",
               threshold=0, authority="PRODUCT (ISRIC mapped units) + definition of the quantity", measured={"layers_with_violations": len(phys_bad),
                                                                                                          "cells": sum(phys_bad.values())},
               status=gate(not phys_bad and len(nod) > 0), dataset=ds_id, scope="processing extents", method="valid cells vs bounds",
               note=str(dict(list(phys_bad.items())[:6])) if phys_bad else "")
    report.add(id=f"rasters.{ds_id}.texture_closure", requirement="clay + sand + silt = 1000 g/kg within integer rounding (|Σ − 1000| ≤ 1)",
               threshold=spec.SOIL_TEXTURE_CLOSURE_G_KG, authority="PRODUCT (README: texture modelled as compositional data summing to 100 %; "
                                                                    "three integer-rounded means ⇒ ≤ 1 g/kg)",
               measured={"cells_outside": sum(v["outside_tolerance"] for v in tex_bad.values()),
                         "max_abs_deviation": max((v["max_abs_deviation"] or 0 for v in tex_bad.values()), default=None),
                         "nodata_masks_identical": all(v["nodata_masks_identical"] for v in tex_bad.values())},
               status=gate(bool(tex_bad) and all(v["outside_tolerance"] == 0 for v in tex_bad.values())), dataset=ds_id,
               scope="3 extents × 6 depths", method="per-cell integer sum of the three texture means")
    report.add(id=f"rasters.{ds_id}.mean_vs_uncertainty", requirement="mean and uncertainty layers are distinct products with their documented "
               "semantics (uncertainty = (Q0.95 − Q0.05) / Q0.50 × 10, dimensionless)", threshold="0 identical pairs",
               authority="PRODUCT (SoilGrids FAQ 'Uncertainty layer')", measured={"identical_pairs": len(unc_same)},
               status=gate(not unc_same and len(nod) > 0), dataset=ds_id, scope="252 files", method="array comparison per pair")
    out["per_file"] = per_file
    out["texture"] = tex_bad
    out["units"] = spec.SOIL_NATIVE_UNITS
    out["uncertainty_semantics"] = "(Q0.95 − Q0.05) / Q0.50 × 10 (SoilGrids FAQ); dimensionless ratio; not a standard deviation"
    perf[ds_id] = {"seconds": time.monotonic() - t0, "files": len(per_file), "bytes_read": out["bytes_read"]}
    return out


def _sha(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _components(mask: np.ndarray, gt, wkt) -> dict:
    """Connected regions (8-connected) of a boolean mask via GDAL polygonization: count, largest, singletons."""
    if not mask.any():
        return {"regions": 0, "largest_cells": 0, "single_cells": 0, "cells": 0}
    drv = gdal.GetDriverByName("MEM")
    ds = drv.Create("", mask.shape[1], mask.shape[0], 1, gdal.GDT_Byte)
    ds.SetGeoTransform(gt)
    ds.GetRasterBand(1).WriteArray(mask.astype(np.uint8))
    vm = ogr.GetDriverByName("Memory").CreateDataSource("c")
    lyr = vm.CreateLayer("c")
    lyr.CreateField(ogr.FieldDefn("v", ogr.OFTInteger))
    b = ds.GetRasterBand(1)
    gdal.Polygonize(b, b, lyr, 0, ["8CONNECTED=8"])
    cell = abs(gt[1] * gt[5])
    sizes = sorted((int(round(f.GetGeometryRef().GetArea() / cell)) for f in lyr), reverse=True)
    return {"regions": len(sizes), "largest_cells": sizes[0], "single_cells": sum(1 for x in sizes if x == 1), "cells": int(mask.sum()),
            "largest_share_pct": 100.0 * sizes[0] / max(1, int(mask.sum()))}


def _nodata_breakdown(base: Path, masks_by_county: dict) -> dict:
    """NoData share inside each corrected extent by county / property / depth / statistic, and the spatial structure of the
    missing cells per county (same mask in every layer is reported once, differences are listed)."""
    out = {}
    for cty, (ext_mask, gt, wkt) in masks_by_county.items():
        cdir = base / spec.COUNTY_SLUG[cty]
        per, masks = {}, {}
        for f in sorted(cdir.glob("*.tif")):
            ds = gdal.Open(str(f))
            b = ds.GetRasterBand(1)
            a = b.ReadAsArray()
            m = (a == b.GetNoDataValue()) & ext_mask
            ds = None
            per[f.stem] = 100.0 * float(m.sum()) / max(1, int(ext_mask.sum()))
            masks[f.stem] = m
        ref = next(iter(masks.values()))
        distinct = sorted(k for k, m in masks.items() if not np.array_equal(m, ref))
        union = np.logical_or.reduce(list(masks.values()))
        rows, cols = np.nonzero(union)
        out[cty] = {"extent_cells": int(ext_mask.sum()), "nodata_pct_by_layer": per,
                    "layers_with_a_different_mask": distinct, "union_mask": _components(union, gt, wkt),
                    "union_mask_bbox_px": [int(cols.min()), int(rows.min()), int(cols.max()), int(rows.max())] if rows.size else None}
    return out
