"""A deterministic, SYNTHETIC M3 data root for offline tests — every dataset in miniature, with a
consistent manifest. Geometry: 47 square "counties" of 0.1° on a 7 × 7 grid around 36.5°E, 1°S (two
cells unused); HydroBASINS-like basins of 0.05° draining east; rasters on coarse product-like grids.

Nothing here is real data. `patch_spec()` scales the product grids and expected counts down so the
fixture stays small; the code under test reads the same spec attributes it reads in production.
"""
from __future__ import annotations

import hashlib
import json
import math
import zipfile
from pathlib import Path

import numpy as np
from osgeo import gdal, ogr

from m3qa import geo, spec

gdal.UseExceptions()
X0, Y0, CELL = 36.15, -0.65, 0.1          # NW corner of the county grid, cell size (deg)
TARGETS = {(2, 3): ("Nairobi", "KE-30", "KE047"), (3, 3): ("Mombasa", "KE-28", "KE001"), (4, 3): ("Nakuru", "KE-31", "KE032")}
BASIN = 0.05


def patch_spec(monkey):
    """Smaller product grids and counts (applied with unittest.mock.patch.object, undone after each test)."""
    monkey(spec, "DEM", {**spec.DEM, "size": (240, 240), "pixel": 1.0 / 240.0})
    monkey(spec, "WORLDCOVER", {**spec.WORLDCOVER, "size": (240, 240), "pixel": 1.0 / 240.0})
    monkey(spec, "CHIRPS_FIRST", (2020, 11))
    monkey(spec, "CHIRPS_LAST", (2021, 1))
    monkey(spec, "SOIL_PROPERTIES", ("clay", "sand", "silt", "phh2o", "bdod"))
    monkey(spec, "SOIL_DEPTHS", ("0-5cm", "5-15cm"))
    ds = {k: dict(v) for k, v in spec.DATASETS.items()}
    ds["chirps_v3_monthly_m3_extent"]["count"] = 3
    ds["copernicus_dem_glo30_public"]["count"] = 2
    ds["esa_worldcover_2021_v200"]["count"] = 2
    ds["soilgrids_2"]["count"] = 3 * 5 * 2 * 2
    ds["soilgrids_2_native"]["count"] = 3 * 5 * 2 * 2
    ds["chirps_v3_monthly_m3_extent_v2"]["count"] = 3
    monkey(spec, "DATASETS", ds)
    monkey(spec, "EXPECTED_SELECTED_BASINS", {})


def box(w, s, e, n):
    return ogr.CreateGeometryFromWkt(f"POLYGON(({w} {s},{e} {s},{e} {n},{w} {n},{w} {s}))")


def counties(shift=0.0):
    out = []
    k = 0
    for r in range(7):
        for c in range(7):
            if (r, c) in ((6, 5), (6, 6)):
                continue
            k += 1
            w, n = X0 + c * CELL + shift, Y0 - r * CELL
            name, iso, pcode = TARGETS.get((c, r), (f"County {k:02d}", f"KE-{50 + k}", f"KE{100 + k}"))
            out.append({"name": name, "iso": iso, "pcode": pcode, "geom": box(w, n - CELL, w + CELL, n)})
    return out


def _write_vector(path: Path, driver: str, feats, fields, geom_type=ogr.wkbPolygon, layer="layer"):
    drv = ogr.GetDriverByName(driver)
    if path.exists():
        drv.DeleteDataSource(str(path))
    ds = drv.CreateDataSource(str(path))
    lyr = ds.CreateLayer(layer, srs=geo.WGS84, geom_type=geom_type)
    for f, t in fields:
        lyr.CreateField(ogr.FieldDefn(f, t))
    for attrs, g in feats:
        ft = ogr.Feature(lyr.GetLayerDefn())
        for k, v in attrs.items():
            ft.SetField(k, v)
        ft.SetGeometry(g)
        lyr.CreateFeature(ft)
    ds = None


def _zip(target: Path, files):
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            z.write(f, f.name)


def _raster(path: Path, arr, gt, wkt, nodata=None, dtype=gdal.GDT_Float32, md=None):
    ds = gdal.GetDriverByName("GTiff").Create(str(path), arr.shape[1], arr.shape[0], 1, dtype, ["COMPRESS=DEFLATE"])
    ds.SetGeoTransform(gt)
    ds.SetProjection(wkt)
    if md:
        ds.SetMetadata(md)
    b = ds.GetRasterBand(1)
    if nodata is not None:
        b.SetNoDataValue(nodata)
    b.WriteArray(arr)
    ds = None


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def basins():
    """0.05° basins over the county grid + two columns west; each drains to its east neighbour; the
    eastmost column is an outlet (NEXT_DOWN 0)."""
    out = {}
    cols, rows = int(0.8 / BASIN), int(0.7 / BASIN)
    for r in range(rows):
        for c in range(cols):
            hid = 1000000 + r * 100 + c
            w, n = X0 - 0.1 + c * BASIN, Y0 - r * BASIN
            out[hid] = {"geom": box(w, n - BASIN, w + BASIN, n), "next_down": 0 if c == cols - 1 else hid + 1}
    return out


def build(root: Path, work: Path, *, extent_method="geodesic") -> dict:
    root.mkdir(parents=True)
    work.mkdir(parents=True)
    files = {}

    def rec(rel, ds_id, url="synthetic://fixture", version="SYNTHETIC TEST FIXTURE"):
        p = root / rel
        files[rel] = {"dataset_id": ds_id, "source_url": url, "source_version": version, "bytes": p.stat().st_size,
                      "sha256": sha(p), "verified_utc": "2026-01-01T00:00:00+00:00", "validation": "fixture"}

    # boundaries
    gbd = root / "boundaries/geoboundaries"; gbd.mkdir(parents=True)
    tmp = root.parent / "tmp-vec"; tmp.mkdir(exist_ok=True)
    gb = counties()
    _write_vector(tmp / "geoBoundaries-KEN-ADM1.shp", "ESRI Shapefile",
                  [({"shapeName": f["name"], "shapeISO": f["iso"], "shapeID": f"ID{i}", "shapeGroup": "KEN", "shapeType": "ADM1"}, f["geom"])
                   for i, f in enumerate(gb)], [(k, ogr.OFTString) for k in ("shapeName", "shapeISO", "shapeID", "shapeGroup", "shapeType")])
    _zip(gbd / "geoBoundaries-KEN-ADM1-all.zip", sorted(tmp.glob("geoBoundaries-KEN-ADM1.*")))
    (gbd / "geoBoundaries-KEN-ADM1-metadata.json").write_text(json.dumps({"boundaryLicense": "Public Domain", "boundaryID": "TEST",
                                                                          "boundarySource": "synthetic fixture", "admUnitCount": "47"}))
    oc = counties(shift=0.002)
    ocd = root / "boundaries/ocha_codab"; ocd.mkdir(parents=True)
    _write_vector(tmp / "ken_admin1.geojson", "GeoJSON", [({"adm1_name": f["name"], "adm1_pcode": f["pcode"], "valid_on": "2019/10/31",
                                                            "version": "v01"}, f["geom"]) for f in oc],
                  [(k, ogr.OFTString) for k in ("adm1_name", "adm1_pcode", "valid_on", "version")])
    a0 = geo.union([f["geom"] for f in oc])
    _write_vector(tmp / "ken_admin0.geojson", "GeoJSON", [({"adm0_name": "Kenya", "adm0_pcode": "KE"}, a0)],
                  [("adm0_name", ogr.OFTString), ("adm0_pcode", ogr.OFTString)], geom_type=ogr.wkbMultiPolygon)
    _zip(ocd / "ken_admin_boundaries.geojson.zip", [tmp / "ken_admin1.geojson", tmp / "ken_admin0.geojson"])
    arch = ocd / "ken_admin_boundaries.geojson.zip"
    (ocd / "source_metadata.json").write_text(json.dumps({"provider": "synthetic", "licence": "CC BY-IGO", "local_sha256": sha(arch),
                                                         "resource_size_bytes": arch.stat().st_size,
                                                         "resource_url": "synthetic://hdx/ken_admin_boundaries.geojson.zip",
                                                         "resource_last_modified": "2026-01-01T00:00:00", "original_boundary_source_date": "2018-07-03",
                                                         "boundary_accuracy_review": "2025-01-28"}))
    for rel in ("boundaries/geoboundaries/geoBoundaries-KEN-ADM1-all.zip", "boundaries/geoboundaries/geoBoundaries-KEN-ADM1-metadata.json"):
        rec(rel, "geoboundaries_ken_adm1")

    # hydrology: basins (all 12 levels share the fixture layer) and rivers
    bs = basins()
    hb_fields = [(k, ogr.OFTInteger64 if k in ("HYBAS_ID", "NEXT_DOWN", "NEXT_SINK", "MAIN_BAS", "PFAF_ID") else ogr.OFTReal)
                 for k in ("HYBAS_ID", "NEXT_DOWN", "NEXT_SINK", "MAIN_BAS", "DIST_SINK", "DIST_MAIN", "SUB_AREA", "UP_AREA",
                           "PFAF_ID", "ENDO", "COAST", "ORDER", "SORT")]
    feats = [({"HYBAS_ID": h, "NEXT_DOWN": b["next_down"], "NEXT_SINK": 0, "MAIN_BAS": h - h % 100, "DIST_SINK": 0, "DIST_MAIN": 0,
               "SUB_AREA": 30.0, "UP_AREA": 30.0, "PFAF_ID": h, "ENDO": 0, "COAST": 0, "ORDER": 1, "SORT": 1}, b["geom"])
             for h, b in bs.items()]
    hbf = []
    for lv in range(1, 13):
        stem = f"hybas_af_lev{lv:02d}_v1c"
        _write_vector(tmp / f"{stem}.shp", "ESRI Shapefile", feats, hb_fields)
        hbf += sorted(tmp.glob(f"{stem}.*"))
    hd = root / "hydrology/hydrobasins"; hd.mkdir(parents=True)
    _zip(hd / "hybas_af_lev01-12_v1c.zip", hbf)
    rec("hydrology/hydrobasins/hybas_af_lev01-12_v1c.zip", "hydrobasins_africa_v1c")
    rivers = []
    for h, b in bs.items():
        c = b["geom"].Centroid()
        line = ogr.CreateGeometryFromWkt(f"MULTILINESTRING(({c.GetX() - 0.02} {c.GetY()},{c.GetX() + 0.02} {c.GetY()}))")
        rivers.append(({"HYRIV_ID": h, "NEXT_DOWN": b["next_down"], "MAIN_RIV": h - h % 100, "LENGTH_KM": 4.4, "UPLAND_SKM": 30.0,
                        "ORD_STRA": 1, "HYBAS_L12": h}, line))
    _write_vector(tmp / "rivers.shp", "ESRI Shapefile", rivers,
                  [(k, ogr.OFTInteger64 if k in ("HYRIV_ID", "NEXT_DOWN", "MAIN_RIV", "HYBAS_L12") else ogr.OFTReal)
                   for k in ("HYRIV_ID", "NEXT_DOWN", "MAIN_RIV", "LENGTH_KM", "UPLAND_SKM", "ORD_STRA", "HYBAS_L12")],
                  geom_type=ogr.wkbMultiLineString)
    rd = root / "hydrology/hydrorivers"; rd.mkdir(parents=True)
    _zip(rd / "HydroRIVERS_v10_af.gdb.zip", sorted(tmp.glob("rivers.*")))
    rec("hydrology/hydrorivers/HydroRIVERS_v10_af.gdb.zip", "hydrorivers_africa_v10")

    # recorded selection (as the acquisition stage wrote it) + processing extents
    from m3qa.hydrology import select_upstream
    up = {}
    for h, b in bs.items():
        up.setdefault(b["next_down"], []).append(h)
    for h, b in bs.items():
        b["env"] = b["geom"].GetEnvelope()
    by_name = {f["name"]: f for f in gb}
    selected, ext_feats = {}, []
    for cty in spec.COUNTIES:
        _, closure = select_upstream(by_name[cty]["geom"], bs, up, list(bs))
        selected[cty] = sorted(closure)
        core = geo.union([by_name[cty]["geom"]] + [bs[i]["geom"] for i in closure])
        if extent_method == "geodesic":
            a = geo.aeqd_for(core)
            ext = geo.transformed(geo.transformed(core, a).Buffer(2000, 32), geo.WGS84, a)
        else:      # the artifact's construction: 2000 projected metres in EPSG:6933
            ext = geo.transformed(geo.to_equal_area(core).Buffer(2000), geo.WGS84, geo.EQUAL_AREA)
        ext_feats.append(({"county": cty, "iso": by_name[cty]["iso"], "basins": len(closure), "buffer_m": 2000, "level": "12"},
                          geo.multipolygon([ext])))
    (work / "hydrobasins-fullscan-validation.json").write_text(json.dumps({"levels": {"12": {"selected_ids": selected}}}))
    gd = root / "geography"; gd.mkdir()
    _write_vector(gd / "m3_processing_extents_level12_buffer2km.geojson", "GeoJSON", ext_feats,
                  [("county", ogr.OFTString), ("iso", ogr.OFTString), ("basins", ogr.OFTInteger), ("buffer_m", ogr.OFTInteger),
                   ("level", ogr.OFTString)], geom_type=ogr.wkbMultiPolygon)
    rec("geography/m3_processing_extents_level12_buffer2km.geojson", "m3_processing_extents_level12_buffer2km")
    region = geo.union([g for _, g in ext_feats]).GetEnvelope()      # the ORIGINAL extents (as the acquisition cropped)

    # DEM (2 tiles of 1° at the patched grid), WorldCover (1 tile of 1°): region lies in lon 36..37 and lat -2..0
    wkt = geo.WGS84.ExportToWkt()
    dd = root / "elevation/copernicus_glo30"; dd.mkdir(parents=True)
    px = 1 / 240
    for top, tag in ((0, "S01"), (-1, "S02")):          # Copernicus names a tile by its SOUTH-west corner
        yy, xx = np.mgrid[0:240, 0:240]
        arr = (1500 + 2 * xx + yy).astype(np.float32)
        name = f"Copernicus_DSM_COG_10_{tag}_00_E036_00_DEM.tif"
        _raster(dd / name, arr, (36.0 - px / 2, px, 0, top + px / 2, 0, -px), wkt, md={"AREA_OR_POINT": "Point"})
        rec(f"elevation/copernicus_glo30/{name}", "copernicus_dem_glo30_public", version="GLO-30 Public; 1 arc-second; DSM; EGM2008")
    wd = root / "landcover/worldcover_2021_v200"; wd.mkdir(parents=True)
    classes = np.array([10, 20, 30, 40, 50, 60, 80, 90], dtype=np.uint8)
    arr = classes[(np.add.outer(np.arange(240), np.arange(240)) // 7) % classes.size]
    for top, tag in ((0, "S01E036"), (-1, "S02E036")):
        name = f"ESA_WorldCover_10m_2021_v200_{tag}_Map.tif"
        _raster(wd / name, arr, (36.0, 1 / 240, 0, float(top), 0, -1 / 240), wkt, nodata=0, dtype=gdal.GDT_Byte,
                md={"license": "CC-BY 4.0", "legend": "10  Tree cover\n", "AREA_OR_POINT": "Area"})
        rec(f"landcover/worldcover_2021_v200/{name}", "esa_worldcover_2021_v200")

    # SoilGrids: per-county IGH grids on the native 250 m lattice, with an inferred-fill corner
    igh = geo.IGH
    for cty in spec.COUNTIES:
        e = geo.transformed(next(g for a, g in ext_feats if a["county"] == cty), igh).GetEnvelope()
        ox, oy = spec.SOIL_NATIVE_ORIGIN
        x0 = ox + math.floor((e[0] - ox) / 250) * 250
        y0 = oy - math.floor((oy - e[3]) / 250) * 250
        w, h = int(math.ceil((e[1] - x0) / 250)) + 1, int(math.ceil((y0 - e[2]) / 250)) + 1
        cd = root / "soil/soilgrids_2" / spec.COUNTY_SLUG[cty]; cd.mkdir(parents=True)
        fill = np.zeros((h, w), dtype=bool)
        fill[:3, :3] = True
        for prop in spec.SOIL_PROPERTIES:
            for di, depth in enumerate(spec.SOIL_DEPTHS):
                k = di + 3 * spec.COUNTIES.index(cty)          # distinct per county and depth; texture still sums to 1000
                val = {"clay": 300 + k, "sand": 390 - 2 * k, "silt": 310 + k, "phh2o": 65 + k, "bdod": 130 + k, "soc": 200, "cec": 150}[prop]
                mean = np.full((h, w), val, dtype=np.int16); mean[fill] = 0
                unc = np.full((h, w), 12 + 10 * k + spec.SOIL_PROPERTIES.index(prop), dtype=np.int16); unc[fill] = 32767
                for stat, a in (("mean", mean), ("uncertainty", unc)):
                    rel = f"soil/soilgrids_2/{spec.COUNTY_SLUG[cty]}/{prop}_{depth}_{stat}.tif"
                    _raster(root / rel, a, (x0, 250.0, 0, y0, 0, -250.0), igh.ExportToWkt(), dtype=gdal.GDT_Int16)
                    rec(rel, "soilgrids_2", version=f"SoilGrids 2.0; 250 m; {prop}; {depth}; {stat}")

    # CHIRPS: 3 months, each cropped (gdal_translate -srcwin, as the acquisition did) from a local SOURCE raster on the
    # 0.05° lattice that stands in for the mirror COG (outside the data root); the crop covers the ORIGINAL extents only,
    # so the re-crop for the corrected extents must extend it
    cdir = root / "rainfall/chirps_v3/monthly_m3_extent"; cdir.mkdir(parents=True)
    sdir = root.parent / "chirps-source"; sdir.mkdir(exist_ok=True)
    cp = spec.CHIRPS_GRID["pixel"]
    cx0 = -180 + math.floor((region[0] + 180) / cp) * cp
    cy0 = 60 - math.floor((60 - region[3]) / cp) * cp
    cw, ch = int(math.ceil((region[1] - cx0) / cp)) + 1, int(math.ceil((cy0 - region[2]) / cp)) + 1
    m_ = 6
    for i, ym in enumerate(("2020.11", "2020.12", "2021.01")):
        src = (50.0 + i + 0.25 * np.add.outer(np.arange(ch + 2 * m_), np.arange(cw + 2 * m_))).astype(np.float32)
        src[m_, m_] = -9999.0
        name = f"chirps-v3.0.{ym}.tif"
        _raster(sdir / name, src, (cx0 - m_ * cp, cp, 0, cy0 + m_ * cp, 0, -cp), wkt)
        gdal.Translate(str(cdir / name), str(sdir / name), srcWin=[m_, m_, cw, ch], outputType=gdal.GDT_Float32, noData=-9999)
        rec(f"rainfall/chirps_v3/monthly_m3_extent/{name}", "chirps_v3_monthly_m3_extent", url=str(sdir / name))
        files[f"rainfall/chirps_v3/monthly_m3_extent/{name}"]["chirps"] = {
            "upstream_dataset": "CHIRPS v3.0 monthly (fixture)", "upstream_provider": "CHC (fixture)", "upstream_url": "https://chc.example",
            "retrieval_provider": "BaobabTech data-geo mirror (fixture; third-party, not CHC)", "retrieval_url": str(sdir / name),
            "mirror_published_source_sha256": sha(sdir / name), "mirror_published_source_bytes": (sdir / name).stat().st_size,
            "source_sha256_verification": "MIRROR_PUBLISHED_NOT_LOCALLY_VERIFIED: fixture",
            "extraction": {"source_window_px": [m_, m_, cw, ch]}}

    datasets = {}
    for rel, r in files.items():
        datasets.setdefault(r["dataset_id"], {"items": []})["items"].append(rel)
    datasets["chirps_v3_monthly_m3_extent"].update({"licence": "CC-BY-4.0"})
    manifest = {"schema_version": 1, "project": "SYNTHETIC M3 FIXTURE", "datasets": datasets, "files": files}
    (root / "manifest.json").write_text(json.dumps(manifest, indent=1, sort_keys=True))
    for f in tmp.iterdir():
        f.unlink()
    tmp.rmdir()
    return {"selected": selected, "chirps_size": (cw, ch)}


# ---- the M3 remediation path, run on the synthetic root ----------------------------------------------------------

SOURCE_GT = (-19949750.0, 250.0, 0.0, 8361000.0, 0.0, -250.0)      # a provider-like global lattice origin (multiple of 250 m)


def _soil_values(prop, k, stat, idx):
    if stat == "uncertainty":
        return 12 + 10 * k + idx
    return {"clay": 300 + k, "sand": 390 - 2 * k, "silt": 310 + k, "phh2o": 65 + k, "bdod": 130 + k, "soc": 200, "cec": 150}[prop]


def write_native_soil(root: Path, ext: dict) -> dict:
    """Native-lattice SoilGrids outputs exactly as soil_native.acquire writes them, with a consistent acquisition record."""
    from m3qa import soil_native
    rec = {"format": "pe-m3-soilgrids-native/1", "status": "OK", "retrieved_utc": "2026-01-01T00:00:00+00:00", "layers": {},
           "provider": "SYNTHETIC FIXTURE"}
    for p in spec.SOIL_PROPERTIES:
        for di, d in enumerate(spec.SOIL_DEPTHS):
            for st in spec.SOIL_STATS:
                name = f"{p}_{d}_{st}"
                fake = f"synthetic VRT {name}".encode()
                lay = {"layer": name, "vrt_url": f"{soil_native.BASE_URL}/{p}/{name}.vrt", "vrt_sha256": hashlib.sha256(fake).hexdigest(),
                       "vrt_bytes": len(fake), "vrt_http": {"etag": "fixture", "last_modified": "Tue, 02 Jun 2020 15:55:55 GMT",
                                                            "content_length": len(fake)},
                       "source": {"geotransform": list(SOURCE_GT), "size": [159246, 58034], "wkt": geo.IGH.ExportToWkt(), "data_type": "Int16",
                                  "nodata": -32768.0, "scale": None, "offset": None, "unit": "",
                                  "metadata": {"Code_version": "v2.0.0", "Outputs_version": "RUNFIX"} if st == "mean" else {}},
                       "outputs": {}}
                for cty in spec.COUNTIES:
                    win = soil_native.lattice_window(ext[cty], SOURCE_GT)
                    k = di + 3 * spec.COUNTIES.index(cty)
                    a = np.full((win[3], win[2]), _soil_values(p, k, st, spec.SOIL_PROPERTIES.index(p)), dtype=np.int16)
                    a[:3, :3] = -32768
                    gt = (SOURCE_GT[0] + win[0] * 250.0, 250.0, 0.0, SOURCE_GT[3] - win[1] * 250.0, 0.0, -250.0)
                    rel = f"{soil_native.OUT_DIR}/{spec.COUNTY_SLUG[cty]}/{name}.tif"
                    (root / rel).parent.mkdir(parents=True, exist_ok=True)
                    _raster(root / rel, a, gt, geo.IGH.ExportToWkt(), nodata=-32768, dtype=gdal.GDT_Int16, md=lay["source"]["metadata"] or None)
                    lay["outputs"][cty] = {"path": rel, "src_window": list(win), "bounds_igh": soil_native.window_bounds(SOURCE_GT, win),
                                           "geotransform": list(gt), "bytes": (root / rel).stat().st_size, "sha256": sha(root / rel),
                                           "cells": int(a.size), "nodata_cells": 9, "identical_to_source_window": True}
                rec["layers"][name] = lay
    out = root / soil_native.RECORD
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rec, indent=1, sort_keys=True))
    return rec


def _pdf(phrases) -> bytes:
    import zlib
    body = zlib.compress(("BT " + " ".join(f"({x}) Tj" for x in phrases) + " ET").encode("latin-1"))
    return b"%PDF-1.5\n1 0 obj << /Length " + str(len(body)).encode() + b" >>\nstream\n" + body + b"\nendstream\nendobj\n%%EOF\n"


def write_licence_evidence(root: Path, *, skip=()) -> None:
    """Synthetic provider documents that contain the cited phrases, and their index (what licences.fetch writes)."""
    from m3qa import licences as L
    phrases = {}
    for t in L.TERMS.values():
        for rel, ph in t.get("must_contain", {}).items():
            phrases.setdefault(rel, []).extend(ph)
    idx = {"format": "pe-m3-licence-evidence/1", "files": {}}
    readme = None
    for rel, url in L.DOCUMENTS.items():
        if rel in skip or rel.endswith("checksum.sha256.txt"):
            continue
        ph = phrases.get(rel, []) + [f"SYNTHETIC FIXTURE DOCUMENT {rel}"]
        data = _pdf(ph) if rel.endswith(".pdf") else (("<html><body>" + " ".join(ph) + "</body></html>") if rel.endswith(".html")
                                                     else " ".join(ph)).encode("utf-8")
        p = root / "licences" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        if rel.endswith("README.md"):
            readme = hashlib.sha256(data).hexdigest()
        idx["files"][rel] = {"url": url, "retrieved_utc": "2026-01-01T00:00:00+00:00", "bytes": len(data),
                             "sha256": hashlib.sha256(data).hexdigest()}
    rel = "soilgrids/soilgrids_checksum.sha256.txt"
    if rel not in skip:
        data = f"{readme}  README.md\n".encode()
        (root / "licences" / rel).write_bytes(data)
        idx["files"][rel] = {"url": L.DOCUMENTS[rel], "retrieved_utc": "2026-01-01T00:00:00+00:00", "bytes": len(data),
                             "sha256": hashlib.sha256(data).hexdigest()}
    (root / L.INDEX).write_text(json.dumps(idx, indent=1, sort_keys=True))


def remediate(root: Path, droot: Path, *, slope_=True) -> dict:
    """The remediation commands in order, on the synthetic root: corrected extents → native SoilGrids → licence
    evidence → manifest corrections → slope."""
    from m3qa import boundaries, extents, manifest_fix, slope
    targets = boundaries.targets_only(root)
    built = extents.build_corrected(root, droot, targets)
    ext, _ = extents.load_corrected(droot)
    write_native_soil(root, ext)
    write_mask_record(root)
    from m3qa import chirps_recrop
    rc = chirps_recrop.recrop(root, droot, workers=2)
    write_licence_evidence(root)
    fix = manifest_fix.apply(root)
    w = rc["window_px"]
    out = {"extents": built, "manifest": fix, "recrop": rc, "chirps_v2_size": (w[2], w[3])}
    if slope_:
        out["slope"] = slope.build(root, droot)
    return out


def approve_all(path: Path) -> Path:
    """A SYNTHETIC copy of the owner's TECHNICAL decisions (same ids, values and scope; approver marked SYNTHETIC TEST)
    so the fixture is judged under the same rules as the real data. Legal items are never approvals."""
    from m3qa import approvals
    real = json.loads(approvals.DEFAULT.read_text())["approvals"]
    doc = {"format": "pe-m3-owner-decisions/1", "approvals": [
        {**a, "approved_by": "SYNTHETIC TEST", "reference": "fixture copy of " + a.get("reference", "")} for a in real]}
    path.write_text(json.dumps(doc))
    return path


def write_mask_record(root: Path) -> dict:
    """The provider-mask verification record soil_native.verify_masks writes — here the 'provider grid' IS the source the
    fixture outputs were written from, so every output is identical to it."""
    from m3qa import soil_native
    rec = json.loads((root / soil_native.RECORD).read_text())
    layers = {}
    for name, lay in rec["layers"].items():
        outs = {}
        for cty, o in lay["outputs"].items():
            ds = gdal.Open(str(root / o["path"]))
            a = ds.GetRasterBand(1).ReadAsArray()
            nod = ds.GetRasterBand(1).GetNoDataValue()
            ds = None
            outs[cty] = {"path": o["path"], "sha256": sha(root / o["path"]), "src_window": o["src_window"], "cells": int(a.size),
                         "identical_cells": int(a.size), "cell_for_cell_identical": True, "provider_nodata_cells": int((a == nod).sum()),
                         "target_nodata_cells": int((a == nod).sum()), "target_nodata_where_provider_valid": 0,
                         "target_valid_where_provider_nodata": 0, "valid_zero_cells_preserved": int(((a == 0) & (a != nod)).sum()),
                         "declared_nodata_equal": True}
        layers[name] = {"layer": name, "vrt_url": lay["vrt_url"], "provider_nodata": -32768.0, "outputs": outs}
    doc = {"format": "pe-m3-soilgrids-provider-mask/1", "status": "OK", "layers": layers, "summary": {"outputs": 3 * len(layers)}}
    (root / soil_native.MASK_RECORD).write_text(json.dumps(doc, indent=1, sort_keys=True))
    return doc
