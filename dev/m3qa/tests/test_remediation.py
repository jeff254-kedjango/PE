"""Offline tests of the M3 OUTSTANDING REMEDIATION (synthetic fixtures; nothing touches the real data, the network
or a database). Categories:

  1  inventory, provenance and licensing — manifest relationships, references, hashes, the DEM label, licence
     evidence and owner approvals, OCHA registration, failed-source provenance;
  2  SoilGrids native grid and scientific validity — lattice origin, completeness matrix, NoData declaration,
     units / scale, mean vs uncertainty, physical bounds, texture closure, NoData threshold gap;
  3  processing extents and hydrology — exact ground distances, buffers in the wrong CRS, invalid / empty geometry,
     union-policy selection, repairs recorded and sources untouched, HydroRIVERS omissions, coverage on the
     corrected extents;
  4  slope — flat, inclined (analytic), NoData neighbourhoods, edges, block seams, geographic → metric conversion,
     non-finite input, and the generated fixture rasters.

    cd dev && python3 -m unittest m3qa.tests.test_remediation -v
"""
from __future__ import annotations

import json
import math
import shutil
import tempfile
import unittest
from pathlib import Path

import numpy as np
from osgeo import gdal, ogr

from m3qa import (approvals, boundaries, derived, extents, geo, hydrology, inventory, licences, manifest_fix, rasters, slope,
                  soil_native, spec)
from m3qa.report import Report
from m3qa.tests import fixtures as F
from m3qa.tests.test_m3qa import Fixture


def _sha(p: Path) -> str:
    return derived.sha256_file(p)


# ---- 1. inventory, provenance and licensing -------------------------------------------------------------------

class TestInventoryProvenanceLicensing(Fixture):
    def test_missing_item_relationships_are_detected_and_the_fix_restores_them(self):
        d = self.copy() / "data"
        self.rewrite_manifest(d, lambda m: [m["datasets"][k].pop("items") for k in ("hydrobasins_africa_v1c", "hydrorivers_africa_v10")])
        r = Report(); inventory.run(d, r); c = self.by_id(r)
        for k in ("hydrobasins_africa_v1c", "hydrorivers_africa_v10"):
            self.assertEqual(c[f"inventory.{k}.relationships"].status, "FAIL")
            self.assertEqual(c[f"inventory.{k}.relationships"].measured["records_not_in_items"], 1)
        out = manifest_fix.apply(d)
        self.assertEqual(sorted(o["path"] for o in out["operations"]),
                         ["/datasets/hydrobasins_africa_v1c/items", "/datasets/hydrorivers_africa_v10/items"])
        r = Report(); inventory.run(d, r); c = self.by_id(r)
        self.assertEqual(c["inventory.hydrobasins_africa_v1c.relationships"].status, "PASS")

    def test_unknown_files_wrong_references_and_hash_mismatches_fail(self):
        d = self.copy() / "data"
        def mutate(m):
            k = next(p for p, r in m["files"].items() if r["dataset_id"] == "esa_worldcover_2021_v200")
            m["files"]["landcover/worldcover_2021_v200/nowhere.tif"] = {**m["files"][k]}       # record of a non-existent file
            m["datasets"]["esa_worldcover_2021_v200"]["items"].append("landcover/worldcover_2021_v200/nowhere.tif")
            m["files"]["x/y.tif"] = {**m["files"][k], "dataset_id": "not_a_dataset"}            # dangling dataset reference
        self.rewrite_manifest(d, mutate)
        (d / "licences/ocha/stray.txt").write_text("unregistered")                              # unknown file in a dataset dir
        f = next((d / "landcover/worldcover_2021_v200").glob("*.tif"))
        b = bytearray(f.read_bytes()); b[100] ^= 1; f.write_bytes(bytes(b))                     # hash mismatch, same size
        r = Report(); inventory.run(d, r); c = self.by_id(r)
        self.assertEqual(c["inventory.esa_worldcover_2021_v200.relationships"].measured["missing_files"], 1)
        self.assertEqual(c["inventory.esa_worldcover_2021_v200.sha256"].measured["mismatched"], 1)
        self.assertEqual(c["inventory.licence_evidence.relationships"].measured["unexpected_files"], 1)
        self.assertEqual(c["inventory.manifest.dataset_references"].measured["file_records_with_unregistered_dataset"], ["not_a_dataset"])
        for k in ("relationships", "sha256"):
            self.assertEqual(c[f"inventory.esa_worldcover_2021_v200.{k}"].status, "FAIL")

    def test_wrong_dem_resolution_label_is_detected_corrected_with_a_change_record_and_the_original_preserved(self):
        d = self.copy() / "data"
        self.rewrite_manifest(d, lambda m: [r.update(source_version="GLO-30 Public; 10 arc-second; DSM; EGM2008")
                                            for r in m["files"].values() if r["dataset_id"] == "copernicus_dem_glo30_public"])
        before = _sha(d / "manifest.json")
        r = Report(); inventory.run(d, r)
        self.assertEqual(self.by_id(r)["inventory.copernicus_dem_glo30_public.metadata.resolution_label"].status, "FAIL")
        dem_before = {p.name: _sha(p) for p in (d / "elevation/copernicus_glo30").glob("*.tif")}
        out = manifest_fix.apply(d)
        self.assertEqual(out["manifest_sha256_before"], before)
        self.assertEqual(_sha(d / out["preserved_copy"]), before)                               # byte-for-byte original
        ops = [o for o in out["operations"] if o["path"].endswith("/source_version")]
        self.assertEqual(len(ops), 2)
        self.assertTrue(all("10 arc-second" in o["old"] and "1 arc-second" in o["new"] for o in ops))
        self.assertTrue((d / out["change_record"]).is_file())
        self.assertEqual({p.name: _sha(p) for p in (d / "elevation/copernicus_glo30").glob("*.tif")}, dem_before)  # rasters untouched
        r = Report(); inventory.run(d, r)
        self.assertEqual(self.by_id(r)["inventory.copernicus_dem_glo30_public.metadata.resolution_label"].status, "PASS")
        self.assertEqual(manifest_fix.apply(d)["summary"]["operations"], 0)                     # idempotent

    def test_manifest_fix_refuses_when_a_relied_on_file_does_not_match_its_record(self):
        d = self.copy() / "data"
        before = (d / "manifest.json").read_bytes()
        f = d / spec.HYDROBASINS_ARCHIVE
        f.write_bytes(f.read_bytes() + b"x")
        with self.assertRaisesRegex(RuntimeError, "does not match its manifest record"):
            manifest_fix.apply(d)
        self.assertEqual((d / "manifest.json").read_bytes(), before)

    def test_missing_ambiguous_or_altered_licence_evidence_prevents_acceptance(self):
        d = self.copy() / "data"
        self.assertEqual(licences.assess(d, "soilgrids_2")["status"], "PASS")
        self.assertEqual(licences.assess(d, "soilgrids_2")["provider_published_checksum"]["match"], True)
        (d / "licences/soilgrids/soilgrids_README.md").unlink()
        self.assertEqual(licences.assess(d, "soilgrids_2")["status"], "BLOCKED")               # evidence missing
        p = d / "licences/chirps/chc_chirps3.html"
        p.write_text("<html>terms changed</html>")
        self.assertEqual(licences.assess(d, "chirps_v3_monthly_m3_extent")["status"], "FAIL")  # checksum ≠ index
        idx = json.loads((d / licences.INDEX).read_text())
        idx["files"]["chirps/chc_chirps3.html"]["sha256"] = _sha(p)
        (d / licences.INDEX).write_text(json.dumps(idx))
        a = licences.assess(d, "chirps_v3_monthly_m3_extent")
        self.assertEqual(a["status"], "FAIL")                                                   # cited phrase not found
        self.assertTrue(any("cited phrase not found" in x for x in a["problems"]))
        g = licences.assess(d, "geoboundaries_ken_adm1")                                        # aggregator claim only
        self.assertEqual((g["status"], g["approval_id"]), ("PASS_WITH_LIMITATIONS", "licence:geoboundaries_ken_adm1"))
        self.assertNotEqual(licences.assess(d, "hydrobasins_africa_v1c")["status"], "PASS")     # custom terms: never auto PASS

    def test_limitations_need_an_explicit_owner_approval(self):
        r = Report()
        kw = dict(requirement="", threshold="", authority="", measured=1, dataset="", scope="", method="")
        r.add(id="a", status="PASS_WITH_LIMITATIONS", approval_id="x", **kw)
        r.add(id="b", status="PASS_WITH_LIMITATIONS", approval_id="y", **kw)
        r.add(id="c", status="PASS_WITH_LIMITATIONS", **kw)                                      # no approval route at all
        ap = approvals.Approvals({"approvals": [
            {"id": "x", "decision": "APPROVED", "approved_by": "owner", "date": "2026-01-01", "reference": "minute 1"},
            {"id": "y", "decision": "REJECTED", "approved_by": "owner", "date": "2026-01-01"},
            {"id": "z", "decision": "APPROVED"}]})                                                # incomplete entry: ignored
        r.apply_approvals(ap)
        c = self.by_id(r)
        self.assertEqual((c["a"].status, c["a"].approval_ref.split(" — ")[0]), ("PASS_WITH_LIMITATIONS", "x"))
        self.assertEqual(c["b"].status, "NOT_VERIFIED")
        self.assertIn("AWAITING OWNER APPROVAL 'y'", c["b"].note)
        self.assertEqual(c["c"].status, "NOT_VERIFIED")
        self.assertEqual(sorted(ap.by_id), ["x"])
        real = approvals.Approvals.load()                                                       # the committed register
        self.assertEqual(real.by_id, {}, "no approval may be recorded by tooling")

    def test_unregistered_ocha_cannot_pass_its_layer_gate_and_failed_provenance_is_not_accepted(self):
        from m3qa import bundle
        d = self.copy()
        def mutate(m):
            for k in [k for k, r in m["files"].items() if r["dataset_id"] == "ocha_codab_ken"]:
                del m["files"][k]
            del m["datasets"]["ocha_codab_ken"]
        self.rewrite_manifest(d / "data", mutate)
        r = Report(); inventory.run(d / "data", r); boundaries.run(d / "data", r)
        r.apply_approvals(self.all)
        g = bundle.layer_gate(r, "boundaries_ocha")
        self.assertEqual(g["gate"], "FAIL")
        self.assertIn("inventory.ocha_codab_ken.count", g["failing_checks"])
        self.assertEqual(bundle.layer_gate(r, "processing_extents")["dependencies"]["boundaries_ocha"], "FAIL")


# ---- 2. SoilGrids native grid and scientific validity -----------------------------------------------------------

class TestSoilGridsNative(Fixture):
    def _run(self, d, ap=None):
        r = Report(); b = boundaries.run(d, r)
        out = rasters.soilgrids_native(d, r, b["targets"], self.corrected(), {}, ap or self.none)
        return self.by_id(r), out

    def _rewrite(self, f, fn_arr=None, gt=None, nodata="keep", md=None):
        ds = gdal.Open(str(f)); a = ds.ReadAsArray(); g = list(ds.GetGeoTransform()); nv = ds.GetRasterBand(1).GetNoDataValue()
        meta = ds.GetMetadata(); ds = None
        if fn_arr:
            a = fn_arr(a)
        F._raster(f, a, tuple(gt or g), geo.IGH.ExportToWkt(), nodata=nv if nodata == "keep" else nodata, dtype=gdal.GDT_Int16,
                  md=md if md is not None else (meta or None))

    def _resync(self, d, rels):
        """Update the acquisition record for deliberately altered outputs (to isolate the check under test)."""
        rec = json.loads((d / soil_native.RECORD).read_text())
        for L in rec["layers"].values():
            for o in L["outputs"].values():
                if o["path"] in rels:
                    o["sha256"] = _sha(d / o["path"])
        (d / soil_native.RECORD).write_text(json.dumps(rec))

    def test_native_outputs_pass_every_grid_and_value_check(self):
        c, out = self._run(self.root, self.all)
        for k in ("completeness", "depths", "identity", "lattice", "crs", "nodata_declaration", "dtype", "scale", "version",
                  "stat_source", "county_grid", "coordinate_operation", "coverage", "physical_bounds", "texture_closure",
                  "mean_vs_uncertainty", "nodata"):
            self.assertEqual(c[f"rasters.soilgrids_2_native.{k}"].status, "PASS", (k, c[f"rasters.soilgrids_2_native.{k}"].measured))
        self.assertEqual(out["matrix"]["missing"], [])

    def test_a_near_250_m_or_off_lattice_grid_is_rejected(self):
        d = self.copy() / "data"
        rel = f"{soil_native.OUT_DIR}/nairobi/clay_0-5cm_mean.tif"
        g = list(gdal.Open(str(d / rel)).GetGeoTransform())
        self._rewrite(d / rel, gt=(g[0] + 10.0, 250.0, 0, g[3], 0, -250.0))                      # right pixel size, origin 10 m off
        rel2 = f"{soil_native.OUT_DIR}/mombasa/sand_0-5cm_mean.tif"
        g2 = list(gdal.Open(str(d / rel2)).GetGeoTransform())
        self._rewrite(d / rel2, gt=(g2[0], 249.8, 0, g2[3], 0, -249.8))                         # "about 250 m"
        self._resync(d, {rel, rel2})
        c, _ = self._run(d)
        self.assertEqual(c["rasters.soilgrids_2_native.lattice"].status, "FAIL")
        self.assertEqual(c["rasters.soilgrids_2_native.lattice"].measured["failing"], 2)

    def test_missing_duplicate_and_unexpected_combinations_are_listed(self):
        d = self.copy() / "data"
        (d / f"{soil_native.OUT_DIR}/nakuru/silt_5-15cm_uncertainty.tif").unlink()
        shutil.copy(d / f"{soil_native.OUT_DIR}/nakuru/clay_0-5cm_mean.tif", d / f"{soil_native.OUT_DIR}/nakuru/nitrogen_0-5cm_mean.tif")
        c, out = self._run(d)
        self.assertEqual(c["rasters.soilgrids_2_native.completeness"].status, "FAIL")
        self.assertEqual(out["matrix"]["missing"], [["Nakuru", "silt", "5-15cm", "uncertainty"]])
        self.assertEqual(out["matrix"]["unexpected"], [["Nakuru", "nitrogen", "0-5cm", "mean"]])

    def test_nodata_declaration_scale_and_identity_are_checked_against_the_source(self):
        d = self.copy() / "data"
        a = f"{soil_native.OUT_DIR}/nairobi/phh2o_0-5cm_mean.tif"
        self._rewrite(d / a, nodata=0)                                                          # not the provider's −32768
        b = f"{soil_native.OUT_DIR}/nairobi/bdod_0-5cm_mean.tif"
        ds = gdal.Open(str(d / b), gdal.GA_Update); ds.GetRasterBand(1).SetScale(0.01); ds = None   # undocumented scaling
        self._resync(d, {a, b})
        e = f"{soil_native.OUT_DIR}/mombasa/clay_0-5cm_mean.tif"
        self._rewrite(d / e, fn_arr=lambda x: np.where(x == -32768, x, x + 1).astype(np.int16))   # altered: not the recorded bytes
        c, _ = self._run(d)
        self.assertEqual(c["rasters.soilgrids_2_native.nodata_declaration"].measured["failing"], 1)
        self.assertEqual(c["rasters.soilgrids_2_native.scale"].measured["failing"], 1)
        self.assertEqual(c["rasters.soilgrids_2_native.identity"].status, "FAIL")

    def test_mean_and_uncertainty_are_distinguished(self):
        d = self.copy() / "data"
        m = f"{soil_native.OUT_DIR}/nairobi/clay_0-5cm_mean.tif"
        u = f"{soil_native.OUT_DIR}/nairobi/clay_0-5cm_uncertainty.tif"
        shutil.copy(d / m, d / u)
        self._resync(d, {u})
        c, _ = self._run(d)
        self.assertEqual(c["rasters.soilgrids_2_native.mean_vs_uncertainty"].measured["identical_pairs"], 1)
        rec = json.loads((d / soil_native.RECORD).read_text())
        rec["layers"]["clay_0-5cm_uncertainty"]["vrt_url"] = rec["layers"]["clay_0-5cm_mean"]["vrt_url"]
        (d / soil_native.RECORD).write_text(json.dumps(rec))
        c, _ = self._run(d)
        self.assertEqual(c["rasters.soilgrids_2_native.stat_source"].status, "FAIL")

    def test_physical_bounds_and_texture_closure_use_documented_rules(self):
        d = self.copy() / "data"
        p = f"{soil_native.OUT_DIR}/nairobi/phh2o_0-5cm_mean.tif"
        self._rewrite(d / p, fn_arr=lambda a: np.where(a == -32768, a, 150).astype(np.int16))   # pH 15.0: outside the pH scale
        s = f"{soil_native.OUT_DIR}/nakuru/sand_5-15cm_mean.tif"
        self._rewrite(d / s, fn_arr=lambda a: np.where(a == -32768, a, a + 2).astype(np.int16))  # Σ texture = 1002 g/kg
        self._resync(d, {p, s})
        c, out = self._run(d)
        self.assertEqual(c["rasters.soilgrids_2_native.physical_bounds"].status, "FAIL")
        self.assertEqual(c["rasters.soilgrids_2_native.texture_closure"].status, "FAIL")
        self.assertEqual(c["rasters.soilgrids_2_native.texture_closure"].measured["max_abs_deviation"], 2)
        self.assertEqual(out["counties"]["Nairobi"]["layers"]["phh2o_0-5cm_mean"]["conventional"], "/10 → pH")

    def test_nodata_inside_the_extent_needs_an_approved_threshold(self):
        d = self.copy() / "data"
        rels = set()
        for f in sorted((d / soil_native.OUT_DIR / "nairobi").glob("*.tif")):
            self._rewrite(f, fn_arr=lambda a: np.where(np.arange(a.shape[1])[None, :] % 7 == 0, -32768, a).astype(np.int16))
            rels.add(f.relative_to(d).as_posix())
        self._resync(d, rels)
        c, _ = self._run(d, self.none)
        self.assertEqual(c["rasters.soilgrids_2_native.nodata"].status, "NOT_VERIFIED")           # the threshold gap is reported
        self.assertGreater(c["rasters.soilgrids_2_native.nodata"].measured["worst_layer_pct"], 10)
        ap = approvals.Approvals({"approvals": [{"id": "soilgrids_nodata_threshold", "decision": "APPROVED", "approved_by": "t",
                                                 "date": "2026-01-01", "value": 5.0}]})
        c, _ = self._run(d, ap)
        self.assertEqual(c["rasters.soilgrids_2_native.nodata"].status, "FAIL")                   # an approved 5 % threshold is applied


# ---- 3. processing extents and hydrology ----------------------------------------------------------------------

class TestExtentsAndHydrology(Fixture):
    def _validate(self, d):
        r = Report(); b = boundaries.run(d / "data", r)
        ebc = self.corrected(d / "derived")
        h = hydrology.hydrobasins(d / "data", r, b["targets"], ebc, d / "work", {})
        hydrology.associations(r, b["targets"], ebc, h["basins"], h["selection"], d / "derived")
        sel = {c: {"closure": s["union_closure"]} for c, s in h["selection"].items()}
        orig = {f["county"]: f["geom"] for f in geo.extents(d / "data")[0]}
        extents.validate_corrected(d / "data", d / "derived", r, b["targets"], h["basins"], sel, orig)
        return r

    def test_ground_distance_measurement_is_exact_against_an_independent_geodesic(self):
        for lon, lat, dx, dy in ((36.8, -1.3, 0.018, 0.0), (36.8, -1.3, 0.0, -0.018), (39.6, -4.0, 0.0127, 0.0127), (35.5, 0.4, -0.02, 0.01)):
            line = ogr.CreateGeometryFromWkt(f"LINESTRING({lon + dx} {lat + dy - 0.5},{lon + dx} {lat + dy + 0.5})" if dx else
                                             f"LINESTRING({lon - 0.5} {lat + dy},{lon + 0.5} {lat + dy})")
            d, _ = geo.ground_distance_to_boundary(lon, lat, geo._chunks(line), 1.0)       # production chunking (densified)
            # nearest point of an axis-parallel line from the point: same lat (meridian line) / same lon (parallel line)
            ref = geo.vincenty_m(lat, lon, lat, lon + dx) if dx else geo.vincenty_m(lat, lon, lat + dy, lon)
            self.assertLess(abs(d - ref), 0.01, (lon, lat, d, ref))     # measured agreement: < 0.1 mm

    def test_corrected_extents_pass_within_the_proposed_tolerance_only_with_owner_approval(self):
        d = self.copy()
        r = self._validate(d)
        c = self.by_id(r)
        for cty in spec.COUNTIES:
            k = f"extents.buffer.{cty.lower()}"
            self.assertEqual(c[k].status, "PASS_WITH_LIMITATIONS")
            self.assertLessEqual(abs(c[k].measured["min_m"] - 2000), 1.0)
            self.assertEqual(c[k].measured["samples_inside_core"], 0)
            self.assertEqual(len(c[k].measured["sectors"]), 8, "every direction sampled")
            for x in ("selection", "contains_core", "reproducible"):
                self.assertEqual(c[f"extents.{x}.{cty.lower()}"].status, "PASS", x)
            self.assertEqual(c[f"extents.original_artifact.{cty.lower()}"].status, "INFORMATIONAL")
        r.apply_approvals(self.none)
        self.assertEqual(self.by_id(r)["extents.buffer.nairobi"].status, "NOT_VERIFIED")

    def test_a_2000_unit_buffer_in_epsg6933_is_rejected(self):
        from m3qa.tests.make_bundle import break_extents
        d = self.copy()
        before = (d / "data" / spec.EXTENTS).read_bytes()
        break_extents(d / "derived", d / "data")
        c = self.by_id(self._validate(d))
        m = c["extents.buffer.nairobi"]
        self.assertEqual(m.status, "FAIL")
        self.assertLess(m.measured["min_m"], 1800)                          # north–south ≈ 1.73 km
        self.assertGreater(m.measured["max_m"], 2250)                       # east–west ≈ 2.31 km
        self.assertEqual(c["extents.reproducible.nairobi"].status, "FAIL")
        self.assertEqual((d / "data" / spec.EXTENTS).read_bytes(), before)  # the original artifact is never touched

    def test_a_tampered_derived_extent_is_not_used(self):
        d = self.copy()
        p = d / "derived" / spec.DERIVED_EXTENTS
        p.write_text(p.read_text().replace('"level": 12', '"level": 11'))
        r = Report(); b = boundaries.run(d / "data", r)
        self.assertEqual(extents.validate_corrected(d / "data", d / "derived", r, b["targets"], {}, {}, {}), {})
        self.assertEqual(self.by_id(r)["extents.registered"].status, "FAIL")

    def test_invalid_and_empty_geometries_are_handled(self):
        bow = ogr.CreateGeometryFromWkt("POLYGON((36 -1,36.1 -0.9,36.1 -1,36 -0.9,36 -1))")
        fixed, rec = geo.repair(bow)
        self.assertTrue(rec["repaired"] and fixed.IsValid())
        self.assertGreater(rec["area_km2_after"], rec["area_km2_buffer0_alternative"])          # MakeValid keeps both lobes
        ok, rec2 = geo.repair(F.box(36, -1, 36.1, -0.9))
        self.assertFalse(rec2["repaired"])
        self.assertTrue(ogr.CreateGeometryFromJson(json.dumps(geo.export_valid(fixed, 9))).IsValid())
        core = F.box(36.0, -1.0, 36.1, -0.9)
        m = geo.measure_ground_buffer(F.box(36.02, -0.98, 36.08, -0.92), core)                 # an "extent" inside its core
        self.assertEqual(m["samples_inside_core"], m["samples"])
        self.assertEqual(m["max_m"], 0.0)
        empty = ogr.Geometry(ogr.wkbMultiPolygon)
        self.assertEqual(geo.surface_area(empty), 0.0)

    def test_union_selection_is_reproducible_repairs_are_recorded_and_sources_untouched(self):
        d = self.copy()
        arch = d / "data" / spec.HYDROBASINS_ARCHIVE
        before = _sha(arch)
        tgt = boundaries.targets_only(d / "data")
        a = extents.build_corrected(d / "data", d / "derived2", tgt)
        b = extents.build_corrected(d / "data", d / "derived3", tgt)
        self.assertEqual(a["selection"], b["selection"])
        self.assertEqual(_sha(d / "derived2" / spec.DERIVED_EXTENTS), _sha(d / "derived3" / spec.DERIVED_EXTENTS))
        self.assertEqual(_sha(arch), before)
        rec = derived.load(d / "derived2")["products"][spec.CATCHMENTS_PRODUCT]
        self.assertEqual(rec["inputs"][spec.HYDROBASINS_ARCHIVE], before)
        self.assertIn("repairs", rec)
        for cty in spec.COUNTIES:
            s = a["selection"][cty]
            self.assertEqual(set(s["seeds"]), set(s["seeds_geoboundaries"]) | set(s["seeds_ocha"]))
            self.assertTrue(set(s["seeds"]) <= set(s["closure"]))

    def test_hydrorivers_omissions_below_the_product_threshold_are_expected_others_are_listed(self):
        r = Report(); b = boundaries.run(self.root, r); ebc = self.corrected()
        h = hydrology.hydrobasins(self.root, r, b["targets"], ebc, self.work, {})
        sel = h["selection"]["Nairobi"]["union_closure"]
        small, big = sel[0], sel[1]
        h["basins"][small]["UP_AREA"] = 5.0                                  # < 10 km²: HydroRIVERS maps no stream here
        import zipfile
        tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, tmp, True)
        shutil.copytree(self.root, tmp / "data")
        arch = tmp / "data" / spec.HYDRORIVERS_ARCHIVE
        x = tmp / "x"; x.mkdir()
        with zipfile.ZipFile(arch) as z:
            z.extractall(x)
        ds = ogr.Open(str(x / "rivers.shp"), 1); lyr = ds.GetLayer(0)
        for f in list(lyr):
            if f.GetField("HYBAS_L12") in (small, big):
                lyr.DeleteFeature(f.GetFID())
        ds = None
        arch.unlink(); F._zip(arch, sorted(x.glob("rivers.*")))
        r2 = Report()
        hydrology.hydrorivers(tmp / "data", r2, ebc, h["basins"], h["selection"], {})
        c = self.by_id(r2)["hydrology.hydrorivers.omissions.nairobi"]
        self.assertEqual(c.measured["without_reach"], 2)
        self.assertEqual(c.measured["explained"], 1)
        self.assertEqual(c.measured["for_review"], [big])
        self.assertEqual(c.status, "NOT_VERIFIED")                           # listed for review, not a missing-data FAIL

    def test_raster_coverage_is_recalculated_on_the_corrected_extents(self):
        r = Report(); b = boundaries.run(self.root, r)
        orig = {f["county"]: f["geom"] for f in geo.extents(self.root)[0]}
        new = self.corrected()
        a = rasters.dem(self.root, Report(), b["targets"], orig, {})
        z = rasters.dem(self.root, Report(), b["targets"], new, {})
        for cty in spec.COUNTIES:
            self.assertNotEqual(a["counties"][cty]["processing_extent"]["pixels"], z["counties"][cty]["processing_extent"]["pixels"])
            self.assertGreaterEqual(z["counties"][cty]["processing_extent"]["coverage_pct"], 99.999)


# ---- 4. slope ---------------------------------------------------------------------------------------------------

class TestSlope(unittest.TestCase):
    def test_flat_surface_has_zero_slope(self):
        s = slope.horn_slope(np.full((6, 7), 1234.5), 30.0, 30.0)
        self.assertTrue((s[1:-1, 1:-1] == 0).all())

    def test_inclined_plane_matches_the_analytic_slope(self):
        for gx, gy, dx, dy in ((0.1, 0.0, 30, 30), (0.3, 0.4, 30, 30), (1.0, 0.0, 10, 20), (0.0, -2.0, 25, 25)):
            y, x = np.mgrid[0:20, 0:30].astype(float)
            z = gx * x * dx - gy * y * dy                                     # rows run south: dz/dy = gy northward
            s = slope.horn_slope(z, dx, dy)
            exp = math.degrees(math.atan(math.hypot(gx, gy)))
            self.assertLess(np.abs(s[1:-1, 1:-1] - exp).max(), 1e-4, (gx, gy))

    def test_nodata_neighbourhoods_and_edges_are_nodata(self):
        z = np.full((9, 9), 10.0)
        z[4, 4] = slope.NODATA
        s = slope.horn_slope(z, 30, 30)
        self.assertTrue((s[3:6, 3:6] == slope.NODATA).all())                 # every cell whose window holds the NoData
        self.assertEqual(s[2, 2], 0.0)
        self.assertTrue((s[0] == slope.NODATA).all() and (s[:, -1] == slope.NODATA).all())

    def test_non_finite_input_never_produces_a_value(self):
        z = np.full((7, 7), 10.0)
        z[3, 3] = np.nan
        z[1, 5] = np.inf
        s = slope.horn_slope(z, 30, 30)
        self.assertTrue(np.isfinite(s).all())
        self.assertEqual(s[3, 3], slope.NODATA)
        self.assertEqual(s[2, 4], slope.NODATA)

    def test_block_seams_are_exact(self):
        tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, tmp, True)
        rng = np.random.default_rng(1)
        z = rng.normal(1500, 30, (157, 83)).astype(np.float32)
        z[50:53, 10:12] = slope.NODATA
        F._raster(tmp / "dem.tif", z, (500000, 30, 0, 9800000, 0, -30), geo.srs_epsg(32737).ExportToWkt(), nodata=slope.NODATA)
        whole = slope.horn_slope(z, 30, 30)
        for rows in (1, 7, 64, 1000):
            slope.slope_file(tmp / "dem.tif", tmp / f"s{rows}.tif", block_rows=rows)
            got = gdal.Open(str(tmp / f"s{rows}.tif")).ReadAsArray()
            self.assertTrue(np.array_equal(got, whole), rows)

    def test_geographic_dem_is_converted_to_metres_before_slope(self):
        """A plane rising 1 m per 100 m eastward, stored on a 1-arc-second geographic grid, warped to EPSG:32737 30 m by
        the production method: the slope is atan(0.01) = 0.573°, not the meaningless value of degrees as metres."""
        tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, tmp, True)
        px = 1 / 3600.0
        lon0, lat0 = 36.8, -1.2
        n = 600
        lons = lon0 + (np.arange(n) + 0.5) * px
        dist_e = (lons - lon0) * math.radians(1) * 6378137.0 * math.cos(math.radians(lat0 - n * px / 2))
        z = np.tile(1500 + 0.01 * dist_e, (n, 1)).astype(np.float32)
        F._raster(tmp / "geo.tif", z, (lon0, px, 0, lat0, 0, -px), geo.WGS84.ExportToWkt())
        naive = slope.horn_slope(z.astype(float), px, px)[5, 5]
        self.assertGreater(naive, 80)                                                          # what degrees-as-metres gives
        ext = F.box(lon0 + 0.03, lat0 - 0.13, lon0 + 0.13, lat0 - 0.03)
        b = slope.grid_for(ext)
        gdal.Warp(str(tmp / "utm.tif"), str(tmp / "geo.tif"), dstSRS="EPSG:32737", xRes=30, yRes=30, outputBounds=b,
                  resampleAlg="bilinear", dstNodata=slope.NODATA, errorThreshold=0)
        slope.slope_file(tmp / "utm.tif", tmp / "s.tif")
        s = gdal.Open(str(tmp / "s.tif")).ReadAsArray()
        v = s[s != slope.NODATA]
        self.assertLess(abs(float(np.median(v)) - math.degrees(math.atan(0.01))), 0.01)       # incl. the UTM scale factor
        self.assertLess(float(v.max()) - float(v.min()), 0.02)

    def test_generated_fixture_slope_rasters_validate(self):
        root = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, root, True)
        from unittest import mock
        patches = []
        def monkey(o, n, v):
            p = mock.patch.object(o, n, v); p.start(); patches.append(p)
        self.addCleanup(lambda: [p.stop() for p in reversed(patches)])
        F.patch_spec(monkey)
        info = F.build(root / "data", root / "work")
        monkey(spec, "CHIRPS_GRID", {**spec.CHIRPS_GRID, "size": info["chirps_size"]})
        monkey(hydrology, "RIVERS_MEMBER", "rivers.shp")
        F.remediate(root / "data", root / "derived")
        r = Report()
        m = json.loads((root / "data/manifest.json").read_text())
        slope.checks(root / "data", root / "derived", r, extents.load_corrected(root / "derived")[0], m)
        c = {x.id: x for x in r.checks}
        for k in ("registered", "provenance", "grid", "encoding", "values", "coverage", "edges", "surface_label", "catalogue"):
            self.assertEqual(c[f"slope.{k}"].status, "PASS", (k, c[f"slope.{k}"].measured))
        for cty in spec.COUNTIES:
            self.assertLess(c["slope.independent_recomputation"].measured[cty]["max_abs_diff_deg"], 0.01)
        # a modified slope file is detected
        f = next((root / "derived/slope").glob("m3_slope_*nairobi*.tif"))
        b = bytearray(f.read_bytes()); b[-10] ^= 1; f.write_bytes(bytes(b))
        r = Report(); slope.checks(root / "data", root / "derived", r, extents.load_corrected(root / "derived")[0], m)
        self.assertEqual({x.id: x for x in r.checks}["slope.registered"].status, "FAIL")


if __name__ == "__main__":
    unittest.main()
