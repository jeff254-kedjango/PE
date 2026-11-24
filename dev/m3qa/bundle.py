"""Outputs for integration: the INGESTION BUNDLE (consumed by twin/ingest_m3.py — boundaries, extents,
catchments, layer provenance, hashed inputs, coverage measurements and gate statuses) and a static STAC
1.0 catalogue of the raster files (ADR-0005: static catalogue first; assets stay where they are, since
no object-storage provider is approved)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Dict

from . import spec

BUNDLE_FORMAT = "pe-m3-ingest-bundle/3"

# M3 layers → their twin data_source ids, the check prefixes that form the layer gate (inventory + technical +
# licence), the layers they depend on, and descriptive metadata.
LAYERS = {
    "dem_glo30": {"dataset": "copernicus_dem_glo30_public", "source_id": "m3.copernicus_dem_glo30",
                  "gates": ["inventory.copernicus_dem_glo30_public", "rasters.copernicus_dem_glo30_public", "licence.copernicus_dem_glo30_public"],
                  "depends": [], "crs": "EPSG:4326", "resolution_m": 30.0, "units": {"value": "m (EGM2008 orthometric), surface model"},
                  "nodata": "none declared; no fill value present (zero = sea level, valid)", "uncertainty": "NOT VERIFIED (no benchmarks, R-03)",
                  "limitations": ["Digital SURFACE Model (includes buildings and canopy) — not bare earth",
                                  "vertical accuracy not verified against benchmarks (R-03)"]},
    "worldcover_2021": {"dataset": "esa_worldcover_2021_v200", "source_id": "m3.esa_worldcover_2021_v200",
                        "gates": ["inventory.esa_worldcover_2021_v200", "rasters.esa_worldcover_2021_v200", "licence.esa_worldcover_2021_v200"],
                        "depends": [], "crs": "EPSG:4326", "resolution_m": 10.0, "units": {"value": "class code (10..100)"},
                        "nodata": "0 (declared)", "uncertainty": "product accuracy statement not assessed in M3",
                        "limitations": ["2021 epoch only"]},
    "soilgrids_2": {"dataset": "soilgrids_2_native", "source_id": "m3.soilgrids_2_native",
                    "gates": ["inventory.soilgrids_2_native", "inventory.soilgrids_2_native_provenance", "rasters.soilgrids_2_native",
                              "licence.soilgrids_2"], "depends": [],
                    "crs": "Interrupted Goode Homolosine, WGS84 (custom WKT; ISRIC 'EPSG:152160')", "resolution_m": 250.0,
                    "units": {p: f"{v['mapped']} (/ {v['factor']} → {v['conventional']})" for p, v in spec.SOIL_NATIVE_UNITS.items()},
                    "nodata": "declared per layer by the provider VRT (Int16 −32768; UInt16 65535)",
                    "uncertainty": "(Q0.95 − Q0.05) / Q0.50 × 10 (SoilGrids FAQ)",
                    "limitations": ["global model: ISRIC advises against local / farm-level use"]},
    "chirps_v3_monthly": {"dataset": "chirps_v3_monthly_m3_extent_v2", "source_id": "m3.chirps_v3_mirror",
                          "gates": ["inventory.chirps_v3_monthly_m3_extent_v2", "rasters.chirps_v3_monthly_m3_extent",
                                    "licence.chirps_v3_monthly_m3_extent"],
                          "depends": [], "crs": "EPSG:4326", "resolution_m": 5550.0, "units": {"value": "mm per month"},
                          "nodata": "-9999 (declared on the derived crops)", "uncertainty": "not provided by the product layer",
                          "limitations": ["retrieved from a third-party mirror; full-source SHA-256 mirror-published except 1981.01",
                                          "re-cropped (92 × 96 cells) to the corrected processing extents; overlap bit-identical to the "
                                          "original 92 × 95 crops", "0.05° (~5.5 km) cells: county statistics in Mombasa are coarse"]},
    "hydrobasins_l12": {"dataset": "hydrobasins_africa_v1c", "source_id": "m3.hydrobasins_v1c",
                        "gates": ["inventory.hydrobasins_africa_v1c", "hydrology.hydrobasins", "licence.hydrobasins_africa_v1c"], "depends": [],
                        "crs": "EPSG:4326", "resolution_m": 450.0, "units": {"SUB_AREA": "km2", "UP_AREA": "km2"}, "nodata": "not applicable",
                        "uncertainty": "not provided", "limitations": ["15-arc-second derived catchments",
                                                                       "invalid source polygons used only as GEOS MakeValid repairs"]},
    "hydrorivers": {"dataset": "hydrorivers_africa_v10", "source_id": "m3.hydrorivers_v10",
                    "gates": ["inventory.hydrorivers_africa_v10", "hydrology.hydrorivers", "licence.hydrorivers_africa_v10"],
                    "depends": ["hydrobasins_l12"], "crs": "EPSG:4326",
                    "resolution_m": 450.0, "units": {"LENGTH_KM": "km", "UPLAND_SKM": "km2"}, "nodata": "not applicable",
                    "uncertainty": "not provided", "limitations": ["rivers with upland ≥ 10 km² or discharge ≥ 0.1 m³/s only"]},
    "boundaries_geoboundaries": {"dataset": "geoboundaries_ken_adm1", "source_id": "m3.geoboundaries_ken_adm1",
                                 "gates": ["inventory.geoboundaries_ken_adm1", "boundaries.geoboundaries", "boundaries.crosswalk",
                                           "boundaries.targets", "boundaries.authority", "licence.geoboundaries_ken_adm1"], "depends": [],
                                 "crs": "EPSG:4326", "resolution_m": None, "units": {},
                                 "nodata": "not applicable", "uncertainty": "not provided",
                                 "limitations": ["operational baseline, not a legally certified boundary (ADR-0012 OPEN)"]},
    "boundaries_ocha": {"dataset": "ocha_codab_ken", "source_id": "m3.ocha_codab_ken",
                        "gates": ["inventory.ocha_codab_ken", "boundaries.ocha", "licence.ocha_codab_ken"], "depends": [],
                        "crs": "EPSG:4326", "resolution_m": None,
                        "units": {}, "nodata": "not applicable", "uncertainty": "not provided",
                        "limitations": ["cross-check source; HDX: 'not an official administrative layer'; geometry source date 2018-07-03"]},
    "processing_extents": {"dataset": spec.EXTENTS_PRODUCT, "source_id": "m3.processing_extents",
                           "gates": ["extents"], "depends": ["boundaries_geoboundaries", "boundaries_ocha", "hydrobasins_l12"], "crs": "EPSG:4326",
                           "resolution_m": None, "units": {"buffer": "m (ground distance)"}, "nodata": "not applicable", "uncertainty": "not applicable",
                           "limitations": ["2 km buffer is provisional (02 §4.5)"]},
    "slope_dsm_glo30": {"dataset": "m3_slope_dsm_glo30_epsg32737_30m", "source_id": "m3.slope_dsm_glo30",
                        "gates": ["slope"], "depends": ["dem_glo30", "processing_extents"], "crs": "EPSG:32737", "resolution_m": 30.0,
                        "units": {"value": "degree"}, "nodata": "-9999 (declared)", "uncertainty": "inherits the unverified DEM vertical accuracy",
                        "limitations": ["slope of a Digital SURFACE Model — not bare-earth terrain",
                                        "UTM 37S grid scale −0.04 % … +0.1 % carried into tan(slope)"]},
}


def layer_gate(report, layer: str, memo=None) -> dict:
    """Gate of one layer: worst status of its own checks and of the layers it depends on."""
    memo = {} if memo is None else memo
    if layer in memo:
        return memo[layer]
    cfg = LAYERS[layer]
    sel = [c for c in report.checks if any(c.id == p or c.id.startswith(p + ".") for p in cfg["gates"]) and c.status != "INFORMATIONAL"]
    own = next((s for s in ("BLOCKED", "FAIL", "NOT_VERIFIED", "PASS_WITH_LIMITATIONS", "PASS") if s in {c.status for c in sel}), "NOT_VERIFIED")
    deps = {d: layer_gate(report, d, memo)["gate"] for d in cfg["depends"]}
    st = next(s for s in ("BLOCKED", "FAIL", "NOT_VERIFIED", "PASS_WITH_LIMITATIONS", "PASS") if s in {own, *deps.values(), "PASS"})
    res = {"gate": st, "own_gate": own, "dependencies": deps,
           "failing_checks": sorted(c.id for c in sel if c.status not in ("PASS", "PASS_WITH_LIMITATIONS")),
           # an inherited PASS_WITH_LIMITATIONS carries the approvals of the dependencies it inherits from
           "approvals": sorted({c.approval_ref for c in sel if c.status == "PASS_WITH_LIMITATIONS" and c.approval_ref}
                               | {a for d in cfg["depends"] for a in memo[d]["approvals"]}),
           "approved_limitations": sorted({f"{c.id}: {c.note}" for c in sel if c.status == "PASS_WITH_LIMITATIONS"}
                                          | {x if x.startswith("inherited from") else f"inherited from {d}: {x}"
                                             for d in cfg["depends"] for x in memo[d]["approved_limitations"]})}
    memo[layer] = res
    return res


def gate_status(report, layer: str) -> str:
    return layer_gate(report, layer)["gate"]


def _gj_line(g) -> dict:
    return json.loads(g.ExportToJson(["COORDINATE_PRECISION=9"]))


def _gj(g) -> dict:
    from . import geo
    return geo.export_valid(g, 9)


RASTER_LAYER = {"copernicus_dem_glo30_public": "dem_glo30", "esa_worldcover_2021_v200": "worldcover_2021",
                "soilgrids_2_native": "soilgrids_2", "chirps_v3_monthly_m3_extent_v2": "chirps_v3_monthly",
                "m3_slope_dsm_glo30_epsg32737_30m": "slope_dsm_glo30", "m3_dem_glo30_dsm_epsg32737_30m": "slope_dsm_glo30"}
LAYER_LICENCE = {"dem_glo30": "copernicus_dem_glo30_public", "worldcover_2021": "esa_worldcover_2021_v200", "soilgrids_2": "soilgrids_2",
                 "chirps_v3_monthly": "chirps_v3_monthly_m3_extent", "hydrobasins_l12": "hydrobasins_africa_v1c",
                 "hydrorivers": "hydrorivers_africa_v10", "boundaries_geoboundaries": "geoboundaries_ken_adm1", "boundaries_ocha": "ocha_codab_ken",
                 "processing_extents": "hydrobasins_africa_v1c", "slope_dsm_glo30": "copernicus_dem_glo30_public"}


def _period(rel: str, ds: str):
    import re
    if ds.startswith("chirps"):
        y, m = map(int, re.search(r"(\d{4})\.(\d{2})\.tif$", rel).groups())
        ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
        return [f"{y:04d}-{m:02d}-01", f"{ny:04d}-{nm:02d}-01"]
    if ds == "esa_worldcover_2021_v200":
        return ["2021-01-01", "2022-01-01"]
    return ["2011-01-01", "2016-01-01"]          # Copernicus DEM acquisition window (TanDEM-X 2011–2015) and its derivatives


def raster_assets(root: Path, droot: Path, manifest: dict, metas: Dict[str, dict]) -> list:
    """One record per raster FILE integrated in M3 (rasters stay files — ADR-0001/0005 — the database registers them)."""
    from osgeo import gdal
    from . import derived, geo
    out = []
    for rel, rec in sorted(manifest["files"].items()):
        ds = rec.get("dataset_id")
        if ds in RASTER_LAYER and rel in metas:
            m = metas[rel]
            out.append({"layer": RASTER_LAYER[ds], "dataset": ds, "path": rel, "area": "PE_M3_DATA_ROOT", "sha256": rec["sha256"],
                        "bytes": rec["bytes"], "crs": f"EPSG:{m['epsg']}" if m.get("epsg") else "IGH (custom WKT)",
                        "bbox_wgs84": m["bbox_wgs84"], "period": _period(rel, ds),
                        "attributes": {"size": m["size"], "geotransform": m["geotransform"], "data_type": m["data_type"], "nodata": m["nodata"]}})
    dm = derived.load(droot)["products"]
    for pid in ("m3_slope_dsm_glo30_epsg32737_30m", "m3_dem_glo30_dsm_epsg32737_30m"):
        for rel, f in (dm.get(pid) or {}).get("files", {}).items():
            d = gdal.Open(str(droot / rel))
            e = geo.transformed(geo.footprint(d), geo.WGS84, geo.srs_epsg(32737)).GetEnvelope()
            b = d.GetRasterBand(1)
            out.append({"layer": RASTER_LAYER[pid], "dataset": pid, "path": rel, "area": "PE_M3_DERIVED_ROOT", "sha256": f["sha256"],
                        "bytes": f["bytes"], "crs": "EPSG:32737", "bbox_wgs84": [e[0], e[2], e[1], e[3]], "period": _period(rel, pid),
                        "attributes": {"size": [d.RasterXSize, d.RasterYSize], "geotransform": list(d.GetGeoTransform()),
                                       "data_type": gdal.GetDataTypeName(b.DataType), "nodata": b.GetNoDataValue(), "unit": b.GetUnitType(),
                                       "surface": "Digital SURFACE Model — not bare earth"}})
            d = None
    return out


def build(root: Path, droot: Path, report, manifest: dict, boundary: Dict, hydro: Dict, ext: Dict, rasters: Dict, crosswalk,
          gates: Dict, approvals, slope_res, rivers: Dict = None, metas: Dict = None) -> dict:
    from . import derived
    files = {p: {"sha256": r["sha256"], "bytes": r["bytes"], "dataset_id": r["dataset_id"], "source_url": r.get("source_url"),
                 "source_version": r.get("source_version")} for p, r in sorted(manifest.get("files", {}).items())}
    dmf = derived.load(droot)["products"]
    for pid in (spec.EXTENTS_PRODUCT, spec.CATCHMENTS_PRODUCT, "m3_dem_glo30_dsm_epsg32737_30m", "m3_slope_dsm_glo30_epsg32737_30m"):
        for rel, f in (dmf.get(pid) or {}).get("files", {}).items():
            files[f"derived:{rel}"] = {"sha256": f["sha256"], "bytes": f["bytes"], "dataset_id": pid, "source_url": "PE_M3_DERIVED_ROOT",
                                       "source_version": dmf[pid]["created_utc"]}
    extra_inputs = {"processing_extents": [spec.EXTENTS_PRODUCT, spec.CATCHMENTS_PRODUCT],
                    "slope_dsm_glo30": ["m3_slope_dsm_glo30_epsg32737_30m", "m3_dem_glo30_dsm_epsg32737_30m"],
                    "hydrobasins_l12": [spec.CATCHMENTS_PRODUCT]}
    memo = {}
    layers = {}
    for name, cfg in LAYERS.items():
        g = layer_gate(report, name, memo)
        ds = {cfg["dataset"], *extra_inputs.get(name, [])}
        if name == "soilgrids_2":
            ds |= {"soilgrids_2_native_provenance", "soilgrids_2_native_mask_verification"}
        if name == "chirps_v3_monthly":
            ds.add("chirps_v3_monthly_m3_extent_v2_provenance")
        from . import licences
        layers[name] = {**{k: v for k, v in cfg.items() if k not in ("gates",)}, **g, "gate_checks": cfg["gates"],
                        "inputs": sorted(p for p, f in files.items() if f["dataset_id"] in ds),
                        "internal_use": "authorised by the owner for internal engineering and private integration "
                                        "(internal_engineering_use_authorized) — not a legal approval",
                        "distribution": licences.distribution(LAYER_LICENCE[name])}
    raw = boundary["raw"]
    counties = []
    for src_key, src in (("geoboundaries", raw["geoboundaries"]), ("ocha", raw["ocha"])):
        for f in src["features"]:
            counties.append({"source": src_key, "code": f["code"], "name": f["name"], "source_feature_id": f["source_id"],
                             "geometry": _gj(f["geom"] if f["geom"].IsValid() else f["geom"].Buffer(0))})
    coverage = []
    for layer, res in rasters.items():
        for county in spec.COUNTIES:
            for zone, r in (res.get("zones", {}).get(county) or {}).items():
                coverage.append({"layer": layer, "county": county, "zone": zone, **r})
    sec = report.sections.get("extents", {})
    union_ids = sorted({i for s in hydro["selection"].values() for i in s["union_closure"]})
    doc = {
        "format": BUNDLE_FORMAT,
        "data_root_label": "PE_M3_DATA_ROOT",
        "counties_operational_codes": spec.GEOBOUNDARIES_ISO,
        "crosswalk": [{k: c[k] for k in ("geoboundaries_code", "geoboundaries_name", "ocha_pcode", "ocha_name", "iou")} for c in crosswalk],
        "boundaries": counties,
        "extents": [{"county": c, "iso": spec.GEOBOUNDARIES_ISO[c], "geometry": _gj(g), "attributes": {k: v for k, v in ext["props"][c].items()
                                                                                                         if k != "basin_ids"},
                     "basin_ids": ext["props"][c]["basin_ids"], "buffer_m": spec.BUFFER_M,
                     "buffer_method": f"geodesic: {ext['props'][c]['buffer_method']}, {ext['props'][c]['segments_per_quadrant']} segments/quadrant",
                     "buffer_ground_m": {k: sec.get(c, {}).get("buffer", {}).get(k) for k in ("min_m", "median_m", "max_m", "samples")},
                     "boundary_policy": spec.BOUNDARY_POLICY,
                     "status": "PROVISIONAL", "gate": layers["processing_extents"]["gate"]} for c, g in ext["extents"].items()],
        "catchments": [{"hybas_id": int(i), "level": 12, "next_down": int(hydro["basins"][i]["next_down"]), "main_bas": int(hydro["basins"][i]["MAIN_BAS"]),
                        "pfaf_id": int(hydro["basins"][i]["PFAF_ID"]), "sub_area_km2": hydro["basins"][i]["SUB_AREA"],
                        "up_area_km2": hydro["basins"][i]["UP_AREA"], "source_valid": bool(hydro["basins"][i]["source_valid"]),
                        "geometry": _gj(hydro["basins"][i]["geom"])} for i in union_ids],
        "layers": layers,
        "files": files,
        "coverage": coverage,
        "owner_decisions": {"approved_ids": sorted(approvals.by_id)},
        "distribution_clearance": "NOT_CLEARED — PENDING OWNER LEGAL REVIEW",
        "rivers": [{"hyriv_id": int(i), "next_down": int(r["next_down"]), "main_riv": int(r["main_riv"]), "hybas_l12": int(r["basin"]),
                    "length_km": r["length_km"], "upland_skm": r["upland_skm"],
                    "ord_stra": None if r["ord_stra"] is None else int(r["ord_stra"]),
                    "basin_selected": int(r["basin"]) in set(union_ids), "geometry": _gj_line(r["geom"])}
                   for i, r in sorted(((rivers or {}).get("reaches") or {}).items())],
        "catchment_river_status": [{"county": c, "hybas_id": int(b), **v} for c, d in sorted(((rivers or {}).get("dispositions") or {}).items())
                                   for b, v in sorted(d.items())],
        "raster_assets": raster_assets(root, droot, manifest, metas or {}),
    }
    body = json.dumps(doc, sort_keys=True, ensure_ascii=False)
    doc["bundle_sha256"] = hashlib.sha256(body.encode()).hexdigest()
    return doc


def stac(root: Path, out: Path, manifest: dict, report, metas: Dict[str, dict]) -> int:
    """Static STAC 1.0.0: one collection per raster dataset, one item per file (checksums, grid, NoData)."""
    out.mkdir(parents=True, exist_ok=True)
    ext = ["https://stac-extensions.github.io/projection/v1.1.0/schema.json",
           "https://stac-extensions.github.io/raster/v1.1.0/schema.json",
           "https://stac-extensions.github.io/file/v2.1.0/schema.json"]
    cat = {"type": "Catalog", "stac_version": "1.0.0", "id": "pe-m3-environmental", "description":
           "PE M3 environmental rasters (static catalogue; assets are local files under the M3 data root)", "links": []}
    n = 0
    for layer in ("dem_glo30", "worldcover_2021", "soilgrids_2", "chirps_v3_monthly"):   # acquired rasters (derived: derived/stac)
        cfg = LAYERS[layer]
        cdir = out / layer
        cdir.mkdir(exist_ok=True)
        items = []
        for rel, rec in sorted(manifest["files"].items()):
            if rec.get("dataset_id") != cfg["dataset"] or rel not in metas:
                continue
            m = metas[rel]
            gt = m["geotransform"]
            x0, y0 = gt[0], gt[3]
            x1, y1 = gt[0] + m["size"][0] * gt[1], gt[3] + m["size"][1] * gt[5]
            bbox = m.get("bbox_wgs84") or [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]
            iid = rel.replace("/", "__").removesuffix(".tif")
            dt = "2021-01-01T00:00:00Z" if layer == "worldcover_2021" else None
            if layer == "chirps_v3_monthly":
                ym = rel.split("chirps-v3.0.")[1][:7]
                dt = f"{ym[:4]}-{ym[5:7]}-01T00:00:00Z"
            item = {"type": "Feature", "stac_version": "1.0.0", "stac_extensions": ext, "id": iid, "collection": layer,
                    "bbox": bbox, "geometry": {"type": "Polygon", "coordinates": [[[bbox[0], bbox[1]], [bbox[2], bbox[1]],
                                                                                   [bbox[2], bbox[3]], [bbox[0], bbox[3]], [bbox[0], bbox[1]]]]},
                    "properties": {"datetime": dt, "start_datetime": "2011-01-01T00:00:00Z" if dt is None else None,
                                   "end_datetime": "2015-12-31T23:59:59Z" if dt is None else None,
                                   "proj:epsg": int(m["epsg"]) if m.get("epsg") else None,
                                   "proj:wkt2": None if m.get("epsg") else m.get("wkt"),
                                   "proj:shape": [m["size"][1], m["size"][0]], "proj:transform": gt[1:3] + [gt[0]] + gt[4:6] + [gt[3]],
                                   "pe:m3_gate": gate_status(report, layer), "pe:source_version": rec.get("source_version"),
                                   "pe:source_url": rec.get("source_url")},
                    "assets": {"data": {"href": (root / rel).as_uri(), "type": "image/tiff; application=geotiff",
                                        "roles": ["data"], "file:size": rec["bytes"], "file:checksum": "1220" + rec["sha256"],
                                        "raster:bands": [{"data_type": m["data_type"].lower(), "nodata": m["nodata"],
                                                          "unit": json.dumps(cfg["units"], ensure_ascii=False)}]}},
                    "links": [{"rel": "collection", "href": "collection.json"}, {"rel": "root", "href": "../catalog.json"}]}
            item["properties"] = {k: v for k, v in item["properties"].items() if v is not None}
            (cdir / f"{iid}.json").write_text(json.dumps(item, indent=1, sort_keys=True) + "\n")
            items.append(iid)
            n += 1
        boxes = [json.loads((cdir / f"{i}.json").read_text())["bbox"] for i in items] or [[0, 0, 0, 0]]
        coll = {"type": "Collection", "stac_version": "1.0.0", "id": layer, "description": cfg["dataset"], "license": "various",
                "extent": {"spatial": {"bbox": [[min(b[0] for b in boxes), min(b[1] for b in boxes),
                                                 max(b[2] for b in boxes), max(b[3] for b in boxes)]]},
                           "temporal": {"interval": [[None, None]]}},
                "links": [{"rel": "root", "href": "../catalog.json"}] + [{"rel": "item", "href": f"{i}.json"} for i in items],
                "pe:limitations": cfg["limitations"], "pe:m3_gate": gate_status(report, layer)}
        (cdir / "collection.json").write_text(json.dumps(coll, indent=1, sort_keys=True) + "\n")
        cat["links"].append({"rel": "child", "href": f"{layer}/collection.json"})
    (out / "catalog.json").write_text(json.dumps(cat, indent=1, sort_keys=True) + "\n")
    return n
