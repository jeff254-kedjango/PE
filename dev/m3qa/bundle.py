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

BUNDLE_FORMAT = "pe-m3-ingest-bundle/1"

# M3 layers → their twin data_source ids, gate prefixes in the acceptance report, and metadata
LAYERS = {
    "dem_glo30": {"dataset": "copernicus_dem_glo30_public", "source_id": "m3.copernicus_dem_glo30",
                  "gates": ["inventory.copernicus_dem_glo30_public", "rasters.copernicus_dem_glo30_public"],
                  "crs": "EPSG:4326", "resolution_m": 30.0, "units": {"value": "m (EGM2008 orthometric), surface model"},
                  "nodata": "none declared; no fill value present (zero = sea level, valid)", "uncertainty": "NOT VERIFIED (no benchmarks, R-03)",
                  "limitations": ["Digital SURFACE Model (includes buildings and canopy) — not bare earth",
                                  "vertical accuracy not verified against benchmarks (R-03)"]},
    "worldcover_2021": {"dataset": "esa_worldcover_2021_v200", "source_id": "m3.esa_worldcover_2021_v200",
                        "gates": ["inventory.esa_worldcover_2021_v200", "rasters.esa_worldcover_2021_v200"],
                        "crs": "EPSG:4326", "resolution_m": 10.0, "units": {"value": "class code (10..100)"},
                        "nodata": "0 (declared)", "uncertainty": "product accuracy statement not assessed in M3",
                        "limitations": ["2021 epoch only"]},
    "soilgrids_2": {"dataset": "soilgrids_2", "source_id": "m3.soilgrids_2",
                    "gates": ["inventory.soilgrids_2", "rasters.soilgrids_2"], "crs": "IGH (custom WKT; ISRIC 'EPSG:152160')",
                    "resolution_m": 250.0, "units": {p: v["stored"] + f" (/ {v['factor']} → {v['conventional']})" for p, v in spec.SOIL_UNITS.items()},
                    "nodata": "none declared; fill inferred (pH 0 and bulk density 0)", "uncertainty": spec.SOIL_UNCERTAINTY_SEMANTICS,
                    "limitations": ["WCS subsets resampled off the native 250 m lattice (method NOT VERIFIED)"]},
    "chirps_v3_monthly": {"dataset": "chirps_v3_monthly_m3_extent", "source_id": "m3.chirps_v3_mirror",
                          "gates": ["inventory.chirps_v3_monthly_m3_extent", "rasters.chirps_v3_monthly_m3_extent"],
                          "crs": "EPSG:4326", "resolution_m": 5550.0, "units": {"value": "mm per month"},
                          "nodata": "-9999 (declared on the derived crops)", "uncertainty": "not provided by the product layer",
                          "limitations": ["retrieved from a third-party mirror; full-source SHA-256 mirror-published except 1981.01",
                                          "cropped to the M3 processing-extent bounding window"]},
    "hydrobasins_l12": {"dataset": "hydrobasins_africa_v1c", "source_id": "m3.hydrobasins_v1c",
                        "gates": ["inventory.hydrobasins_africa_v1c", "hydrology.hydrobasins"], "crs": "EPSG:4326",
                        "resolution_m": 450.0, "units": {"SUB_AREA": "km2", "UP_AREA": "km2"}, "nodata": "not applicable",
                        "uncertainty": "not provided", "limitations": ["15-arc-second derived catchments"]},
    "hydrorivers": {"dataset": "hydrorivers_africa_v10", "source_id": "m3.hydrorivers_v10",
                    "gates": ["inventory.hydrorivers_africa_v10", "hydrology.hydrorivers"], "crs": "EPSG:4326",
                    "resolution_m": 450.0, "units": {"LENGTH_KM": "km", "UPLAND_SKM": "km2"}, "nodata": "not applicable",
                    "uncertainty": "not provided", "limitations": ["rivers with upland ≥ 10 km² or discharge ≥ 0.1 m³/s only"]},
    "boundaries_geoboundaries": {"dataset": "geoboundaries_ken_adm1", "source_id": "m3.geoboundaries_ken_adm1",
                                 "gates": ["inventory.geoboundaries_ken_adm1", "boundaries.geoboundaries", "boundaries.crosswalk",
                                           "boundaries.targets"], "crs": "EPSG:4326", "resolution_m": None, "units": {},
                                 "nodata": "not applicable", "uncertainty": "not provided",
                                 "limitations": ["operational baseline, not a legally certified boundary (ADR-0012 OPEN)"]},
    "boundaries_ocha": {"dataset": "ocha_codab_ken", "source_id": "m3.ocha_codab_ken",
                        "gates": ["inventory.ocha_codab_ken", "boundaries.ocha"], "crs": "EPSG:4326", "resolution_m": None,
                        "units": {}, "nodata": "not applicable", "uncertainty": "not provided",
                        "limitations": ["independent reference; geometry source date 2018-07-03, accuracy review 2025-01-28"]},
    "processing_extents": {"dataset": "m3_processing_extents_level12_buffer2km", "source_id": "m3.processing_extents",
                           "gates": ["inventory.m3_processing_extents_level12_buffer2km", "extents"], "crs": "EPSG:4326",
                           "resolution_m": None, "units": {"buffer": "m"}, "nodata": "not applicable", "uncertainty": "not applicable",
                           "limitations": ["PROVISIONAL (Level 12; 2 km)", "buffer built in EPSG:6933 — not 2 km on the ground"]},
}


def gate_status(report, layer: str) -> str:
    sts = [report.status_of(p) for p in LAYERS[layer]["gates"]]
    for worst in ("BLOCKED", "FAIL", "NOT_VERIFIED", "PASS_WITH_LIMITATIONS"):
        if worst in sts:
            return worst
    return "PASS"


def _gj(g) -> dict:
    return json.loads(g.ExportToJson(["COORDINATE_PRECISION=7"]))


def build(root: Path, report, manifest: dict, boundary: Dict, hydro: Dict, ext: Dict, rasters: Dict, crosswalk) -> dict:
    files = {p: {"sha256": r["sha256"], "bytes": r["bytes"], "dataset_id": r["dataset_id"], "source_url": r.get("source_url"),
                 "source_version": r.get("source_version")} for p, r in sorted(manifest.get("files", {}).items())}
    ocha_meta = json.loads((root / spec.OCHA_METADATA).read_text())
    files[spec.OCHA_ARCHIVE] = {"sha256": ocha_meta.get("local_sha256"), "bytes": ocha_meta.get("resource_size_bytes"),
                                "dataset_id": "ocha_codab_ken", "source_url": ocha_meta.get("resource_url"),
                                "source_version": f"resource modified {ocha_meta.get('resource_last_modified')}",
                                "note": "NOT in manifest.json; hash from source_metadata.json, recomputed by the validator"}
    layers = {}
    for name, cfg in LAYERS.items():
        layers[name] = {**{k: v for k, v in cfg.items() if k != "gates"}, "gate": gate_status(report, name),
                        "gate_checks": cfg["gates"],
                        "inputs": sorted(p for p, f in files.items() if f["dataset_id"] == cfg["dataset"])}
    raw = boundary["raw"]
    counties = []
    for src_key, src in (("geoboundaries", raw["geoboundaries"]), ("ocha", raw["ocha"])):
        for f in src["features"]:
            counties.append({"source": src_key, "code": f["code"], "name": f["name"], "source_feature_id": f["source_id"],
                             "geometry": _gj(f["geom"] if f["geom"].IsValid() else f["geom"].Buffer(0))})
    checks = {c.id: c for c in report.checks}
    coverage = []
    for layer, res in rasters.items():
        for county in spec.COUNTIES:
            for zone, r in (res.get("zones", {}).get(county) or {}).items():
                coverage.append({"layer": layer, "county": county, "zone": zone, **r})
    doc = {
        "format": BUNDLE_FORMAT,
        "data_root_label": "PE_M3_DATA_ROOT",
        "counties_operational_codes": spec.GEOBOUNDARIES_ISO,
        "crosswalk": [{k: c[k] for k in ("geoboundaries_code", "geoboundaries_name", "ocha_pcode", "ocha_name", "iou")} for c in crosswalk],
        "boundaries": counties,
        "extents": [{"county": c, "iso": spec.GEOBOUNDARIES_ISO[c], "geometry": _gj(g), "attributes": ext["attributes"][c],
                     "basin_ids": hydro["selection"][c]["closure"], "buffer_m": spec.BUFFER_M,
                     "buffer_crs": "EPSG:6933 (equal-area)",
                     "buffer_ground_m": getattr(checks.get(f"extents.buffer.{c.lower()}"), "measured", None),
                     "status": "PROVISIONAL_PENDING_OCHA_BOUNDARY_CROSSCHECK_AND_LICENCE_REVIEW",
                     "gate": report.status_of(f"extents.buffer.{c.lower()}")} for c, g in ext["existing"].items()],
        "catchments": [{"hybas_id": int(i), "level": 12, "next_down": int(b["next_down"]), "main_bas": int(b["MAIN_BAS"]),
                        "pfaf_id": int(b["PFAF_ID"]), "sub_area_km2": b["SUB_AREA"], "up_area_km2": b["UP_AREA"],
                        "geometry": _gj(b["geom"])} for i, b in sorted(hydro["basins"].items())],
        "layers": layers,
        "files": files,
        "coverage": coverage,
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
    for layer in ("dem_glo30", "worldcover_2021", "soilgrids_2", "chirps_v3_monthly"):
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
