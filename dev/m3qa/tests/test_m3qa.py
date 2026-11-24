"""Offline tests of the M3 validation framework on a SYNTHETIC data root (tests/fixtures.py).

    cd dev && python3 -m unittest discover -s m3qa/tests -v

Each test class builds the fixture once (temporary directory); failure tests mutate a copy. Nothing
touches the real data root or the network. Synthetic results here say nothing about the real data.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from osgeo import gdal, ogr

from m3qa import __main__ as cli
from m3qa import boundaries, geo, hydrology, inventory, rasters, render, spec
from m3qa.report import Report
from m3qa.tests import fixtures as F


class Fixture(unittest.TestCase):
    extent_method = "geodesic"

    @classmethod
    def setUpClass(cls):
        cls._patches = []

        def monkey(obj, name, value):
            p = mock.patch.object(obj, name, value)
            p.start()
            cls._patches.append(p)
        F.patch_spec(monkey)
        cls.tmp = Path(tempfile.mkdtemp(prefix="m3qa-"))
        cls.root, cls.work = cls.tmp / "data", cls.tmp / "work"
        cls.info = F.build(cls.root, cls.work, extent_method=cls.extent_method)
        monkey(spec, "CHIRPS_GRID", {**spec.CHIRPS_GRID, "size": cls.info["chirps_size"]})
        monkey(hydrology, "RIVERS_MEMBER", "rivers.shp")      # GDAL 3.4 cannot write a FileGDB fixture

    @classmethod
    def tearDownClass(cls):
        for p in reversed(cls._patches):
            p.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def copy(self) -> Path:
        d = Path(tempfile.mkdtemp(prefix="m3qa-copy-"))
        self.addCleanup(shutil.rmtree, d, True)
        shutil.copytree(self.root, d / "data")
        shutil.copytree(self.work, d / "work")
        return d

    @staticmethod
    def by_id(report):
        return {c.id: c for c in report.checks}

    def rewrite_manifest(self, root: Path, fn):
        m = json.loads((root / "manifest.json").read_text())
        fn(m)
        (root / "manifest.json").write_text(json.dumps(m))


# ---- 1. manifest and inventory ------------------------------------------------------------------------

class TestInventory(Fixture):
    def test_valid_fixture_passes_inventory(self):
        r = Report()
        inventory.run(self.root, r)
        bad = {c.id: c.measured for c in r.checks if c.status in ("FAIL", "BLOCKED")
               and c.id not in ("inventory.ocha_codab_ken.manifest_record",)}
        self.assertEqual(bad, {})

    def test_wrong_hash_missing_file_duplicate_item_and_unrecorded_file_are_detected(self):
        d = self.copy() / "data"
        dem = sorted((d / "elevation/copernicus_glo30").glob("*.tif"))
        # wrong hash (same size)
        b = bytearray(dem[0].read_bytes()); b[-1] ^= 0xFF; dem[0].write_bytes(bytes(b))
        # missing file
        wc = sorted((d / "landcover/worldcover_2021_v200").glob("*.tif"))[0]; wc.unlink()
        # duplicate item + record outside items + unexpected file
        def mutate(m):
            items = m["datasets"]["soilgrids_2"]["items"]; items.append(items[0])
            m["datasets"]["hydrobasins_africa_v1c"]["items"] = []
        self.rewrite_manifest(d, mutate)
        (d / "elevation/copernicus_glo30/Copernicus_DSM_COG_10_S03_00_E036_00_DEM.tif").write_bytes(b"x")
        r = Report(); inventory.run(d, r); c = self.by_id(r)
        self.assertEqual(c["inventory.copernicus_dem_glo30_public.sha256"].status, "FAIL")
        self.assertEqual(c["inventory.copernicus_dem_glo30_public.sha256"].measured["mismatched"], 1)
        self.assertEqual(c["inventory.esa_worldcover_2021_v200.relationships"].measured["missing_files"], 1)
        self.assertEqual(c["inventory.soilgrids_2.relationships"].measured["duplicate_items"], 1)
        self.assertEqual(c["inventory.hydrobasins_africa_v1c.relationships"].measured["records_not_in_items"], 1)
        self.assertEqual(c["inventory.copernicus_dem_glo30_public.relationships"].measured["unexpected_files"], 1)

    def test_missing_and_duplicate_chirps_periods_and_misclaimed_hashes(self):
        d = self.copy() / "data"
        def mutate(m):
            k = "rainfall/chirps_v3/monthly_m3_extent/chirps-v3.0.2020.12.tif"
            m["files"]["rainfall/chirps_v3/monthly_m3_extent/x/chirps-v3.0.2020.11.tif"] = dict(m["files"][k])   # duplicate month
            del m["files"][k]
            k1 = "rainfall/chirps_v3/monthly_m3_extent/chirps-v3.0.2021.01.tif"
            m["files"][k1]["chirps"]["source_sha256_verification"] = "VERIFIED"                                   # misclaim
        self.rewrite_manifest(d, mutate)
        r = Report(); inventory.run(d, r, verify_hashes=False); c = self.by_id(r)
        self.assertEqual(c["inventory.chirps_v3_monthly_m3_extent.periods.missing"].status, "FAIL")
        self.assertEqual(c["inventory.chirps_v3_monthly_m3_extent.periods.duplicate"].measured, 1)
        self.assertEqual(c["inventory.chirps_v3_monthly_m3_extent.provenance"].measured["full_source_hash_claimed_local"], 1)
        self.assertEqual(c["inventory.copernicus_dem_glo30_public.sha256"].status, "NOT_VERIFIED")   # skipped, never PASS

    def test_metadata_label_and_unregistered_ocha_are_reported_not_repaired(self):
        d = self.copy() / "data"
        self.rewrite_manifest(d, lambda m: [r.update(source_version="GLO-30 Public; 10 arc-second; DSM")
                                            for r in m["files"].values() if r["dataset_id"] == "copernicus_dem_glo30_public"])
        before = (d / "manifest.json").read_bytes()
        r = Report(); inventory.run(d, r); c = self.by_id(r)
        self.assertEqual(c["inventory.copernicus_dem_glo30_public.metadata.resolution_label"].status, "FAIL")
        self.assertEqual(c["inventory.ocha_codab_ken.manifest_record"].status, "FAIL")
        self.assertEqual(c["inventory.ocha_codab_ken.sha256"].status, "PASS")
        self.assertEqual((d / "manifest.json").read_bytes(), before)                                  # read-only


# ---- 3. boundaries -----------------------------------------------------------------------------------

class TestBoundaries(Fixture):
    def test_valid_sources_crosswalk_and_discrepancies(self):
        r = Report(); out = boundaries.run(self.root, r); c = self.by_id(r)
        for k in ("boundaries.geoboundaries.count", "boundaries.ocha.count", "boundaries.geoboundaries.geometry",
                  "boundaries.ocha.geometry", "boundaries.crosswalk.one_to_one", "boundaries.targets.nakuru",
                  "boundaries.ocha.containment", "boundaries.ocha.siblings"):
            self.assertEqual(c[k].status, "PASS", k)
        self.assertEqual(c["boundaries.crosswalk.codes"].measured["matched_counties_with_equal_code_digits"], 0)
        d = c["boundaries.discrepancy.nairobi"].measured
        self.assertAlmostEqual(d["iou"], (0.1 - 0.002) / (0.1 + 0.002), places=3)       # 0.002° shift of a 0.1° square
        self.assertEqual(set(out["targets"]["ocha"]), set(spec.COUNTIES))

    def test_invalid_missing_and_duplicate_counties_fail(self):
        d = self.copy() / "data"
        tmp = d.parent / "v"; tmp.mkdir()
        feats = F.counties()
        feats[0]["geom"] = ogr.CreateGeometryFromWkt("POLYGON((36 -1,36.1 -0.9,36.1 -1,36 -0.9,36 -1))")   # bow-tie
        feats[1]["iso"] = feats[2]["iso"]                                                                    # duplicate code
        feats = feats[:-1]                                                                                   # 46 counties
        F._write_vector(tmp / "geoBoundaries-KEN-ADM1.shp", "ESRI Shapefile",
                        [({"shapeName": f["name"], "shapeISO": f["iso"], "shapeID": str(i)}, f["geom"]) for i, f in enumerate(feats)],
                        [(k, ogr.OFTString) for k in ("shapeName", "shapeISO", "shapeID")])
        F._zip(d / "boundaries/geoboundaries/geoBoundaries-KEN-ADM1-all.zip", sorted(tmp.glob("geoBoundaries-KEN-ADM1.*")))
        r = Report(); boundaries.run(d, r); c = self.by_id(r)
        self.assertEqual(c["boundaries.geoboundaries.count"].status, "FAIL")
        self.assertEqual(c["boundaries.geoboundaries.geometry"].measured["invalid"], 1)
        self.assertEqual(c["boundaries.geoboundaries.identifiers"].status, "FAIL")


# ---- 2/4. rasters ------------------------------------------------------------------------------------

class TestRasters(Fixture):
    def setUp(self):
        self.r = Report()
        self.b = boundaries.run(self.root, self.r)
        ex, _ = geo.extents(self.root)
        self.ebc = {f["county"]: f["geom"] for f in ex}

    def test_pixel_centre_rule_and_streaming_statistics(self):
        tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, tmp, True)
        a = np.arange(100, dtype=np.float32).reshape(10, 10)
        a[0, 0] = np.nan
        a[5, 5] = -32767
        F._raster(tmp / "r.tif", a, (0, 1, 0, 10, 0, -1), geo.WGS84.ExportToWkt())
        zone = F.box(0.0, 4.6, 6.4, 10.0)                       # pixel centres x 0.5..5.5 (6), y 9.5..5.5 (5)
        def classify(v):
            nf = ~np.isfinite(v); nod = nf | (v == -32767)
            return nod, ~nod & (v > 90), nf
        accs, read = rasters.zone_stats(tmp / "r.tif", {"z": zone}, classify, lambda: rasters.Acc((0, 100), 100))
        res = accs["z"].result()
        self.assertEqual(res["pixels"], 30)
        self.assertEqual(res["nodata_pixels"], 1)                # NaN at (0,0); −32767 at (5,5) is outside
        self.assertEqual(res["nonfinite_pixels"], 1)
        self.assertEqual(res["min"], 1.0)
        self.assertLessEqual(read, a.nbytes)

    def test_dem_and_worldcover_gates_pass_on_aligned_tiles(self):
        perf = {}
        rasters.dem(self.root, self.r, self.b["targets"], self.ebc, perf)
        rasters.worldcover(self.root, self.r, self.b["targets"], self.ebc, perf)
        c = self.by_id(self.r)
        self.assertEqual(c["rasters.copernicus_dem_glo30_public.grid"].status, "PASS")
        self.assertEqual(c["rasters.copernicus_dem_glo30_public.nodata.nakuru.processing_extent"].status, "PASS")
        self.assertEqual(c["rasters.esa_worldcover_2021_v200.classes"].status, "PASS")
        self.assertEqual(c["rasters.esa_worldcover_2021_v200.nodata.mombasa.county_ocha"].status, "PASS")
        self.assertIn("copernicus_dem_glo30_public", perf)

    def test_misaligned_tile_invalid_class_and_nodata_excess_fail(self):
        d = self.copy() / "data"
        dem = sorted((d / "elevation/copernicus_glo30").glob("*.tif"))[0]
        ds = gdal.Open(str(dem)); a = ds.ReadAsArray(); gt = list(ds.GetGeoTransform()); ds = None
        gt[0] += 0.001                                             # off the product grid by 0.24 px
        F._raster(dem, a, tuple(gt), geo.WGS84.ExportToWkt(), md={"AREA_OR_POINT": "Point"})
        for wc in sorted((d / "landcover/worldcover_2021_v200").glob("*.tif")):
            ds = gdal.Open(str(wc), gdal.GA_Update); b = ds.GetRasterBand(1); a = b.ReadAsArray()
            a[:, :120] = 0; a[0:5, 150:160] = 77          # NoData over half the tile; an undocumented class
            b.WriteArray(a); ds = None
        r = Report(); bnd = boundaries.run(d, r)
        rasters.dem(d, r, bnd["targets"], self.ebc, {}); rasters.worldcover(d, r, bnd["targets"], self.ebc, {})
        c = self.by_id(r)
        self.assertEqual(c["rasters.copernicus_dem_glo30_public.grid"].status, "FAIL")
        self.assertEqual(c["rasters.esa_worldcover_2021_v200.classes"].status, "FAIL")
        self.assertEqual(c["rasters.esa_worldcover_2021_v200.nodata.nairobi.processing_extent"].status, "FAIL")

    def test_soilgrids_structure_crs_fill_and_lattice(self):
        rasters.soilgrids(self.root, self.r, self.b["targets"], self.ebc, {})
        c = self.by_id(self.r)
        for k in ("crs", "grid_consistency", "resolution", "native_lattice", "nodata", "values", "texture_closure", "coverage"):
            self.assertEqual(c[f"rasters.soilgrids_2.{k}"].status, "PASS", k)
        r2 = Report(); inventory.run(self.root, r2)
        self.assertEqual(self.by_id(r2)["inventory.soilgrids_2.combinations"].status, "PASS")

    def test_soilgrids_missing_combination_resampled_grid_and_implausible_values_fail(self):
        d = self.copy() / "data"
        cd = d / "soil/soilgrids_2/nairobi"
        (cd / "silt_5-15cm_uncertainty.tif").unlink()
        self.rewrite_manifest(d, lambda m: m["files"].pop("soil/soilgrids_2/nairobi/silt_5-15cm_uncertainty.tif"))
        r = Report(); inventory.run(d, r)
        self.assertEqual(self.by_id(r)["inventory.soilgrids_2.combinations"].measured["missing"], 1)
        d2 = self.copy() / "data"
        for f in (d2 / "soil/soilgrids_2/mombasa").glob("*.tif"):
            ds = gdal.Open(str(f)); a = ds.ReadAsArray(); gt = list(ds.GetGeoTransform()); ds = None
            gt[0] += 37.0; gt[1] = 249.8                         # resampled, off the native lattice
            if f.name == "phh2o_0-5cm_mean.tif":
                a[a > 0] = 140                                   # pH 14.0: implausible
            F._raster(f, a, tuple(gt), geo.IGH.ExportToWkt(), dtype=gdal.GDT_Int16)
        r = Report(); bnd = boundaries.run(d2, r)
        rasters.soilgrids(d2, r, bnd["targets"], self.ebc, {})
        c = self.by_id(r)
        self.assertEqual(c["rasters.soilgrids_2.resolution"].status, "FAIL")
        self.assertEqual(c["rasters.soilgrids_2.native_lattice"].status, "FAIL")
        self.assertEqual(c["rasters.soilgrids_2.values"].status, "FAIL")
        self.assertEqual(c["rasters.soilgrids_2.crs"].status, "PASS")     # custom IGH WKT, no EPSG: not rejected

    def test_chirps_continuity_grid_and_values(self):
        rasters.chirps(self.root, self.r, self.b["targets"], self.ebc, {})
        c = self.by_id(self.r)
        for k in ("periods", "grid", "values", "coverage"):
            self.assertEqual(c[f"rasters.chirps_v3_monthly_m3_extent.{k}"].status, "PASS", k)
        d = self.copy() / "data"
        f = d / "rainfall/chirps_v3/monthly_m3_extent/chirps-v3.0.2020.12.tif"
        ds = gdal.Open(str(f), gdal.GA_Update); b = ds.GetRasterBand(1); a = b.ReadAsArray(); a[3, 3] = -1.0; a[4, 4] = np.inf
        b.WriteArray(a); b.SetNoDataValue(0); ds = None
        (d / "rainfall/chirps_v3/monthly_m3_extent/chirps-v3.0.2021.01.tif").unlink()
        r = Report(); bnd = boundaries.run(d, r); rasters.chirps(d, r, bnd["targets"], self.ebc, {}); c = self.by_id(r)
        self.assertEqual(c["rasters.chirps_v3_monthly_m3_extent.periods"].measured["missing"], ["2021.01"])
        self.assertEqual(c["rasters.chirps_v3_monthly_m3_extent.values"].measured["cells"], 2)
        self.assertEqual(c["rasters.chirps_v3_monthly_m3_extent.grid"].measured["nodata_not_-9999"], 1)


# ---- 5/6. hydrology -----------------------------------------------------------------------------------

class TestHydrology(Fixture):
    def _run(self, root, work):
        r = Report(); b = boundaries.run(root, r)
        ex, _ = geo.extents(root); ebc = {f["county"]: f["geom"] for f in ex}
        h = hydrology.hydrobasins(root, r, b["targets"], ebc, work, {})
        hr = hydrology.hydrorivers(root, r, ebc, h["basins"], h["selection"], {})
        return r, h, hr

    def test_selection_reproduced_closed_and_rivers_consistent(self):
        r, h, hr = self._run(self.root, self.work)
        c = self.by_id(r)
        for cty in spec.COUNTIES:
            self.assertEqual(c[f"hydrology.hydrobasins.selection.{cty.lower()}"].status, "PASS")
            self.assertEqual(c[f"hydrology.hydrobasins.closure.{cty.lower()}"].status, "PASS")
            self.assertEqual(c[f"hydrology.hydrorivers.relationship.{cty.lower()}"].status, "PASS")
            self.assertEqual(sorted(h["selection"][cty]["closure"]), self.info["selected"][cty])
        for k in ("archive", "schema", "identifiers"):
            self.assertEqual(c[f"hydrology.hydrobasins.{k}"].status, "PASS", k)
        self.assertEqual(c["hydrology.hydrorivers.network"].status, "PASS")

    def test_wrong_recorded_selection_and_broken_topology_are_detected(self):
        d = self.copy()
        p = d / "work/hydrobasins-fullscan-validation.json"
        rec = json.loads(p.read_text()); rec["levels"]["12"]["selected_ids"]["Nairobi"] = rec["levels"]["12"]["selected_ids"]["Nairobi"][1:]
        p.write_text(json.dumps(rec))
        r, h, hr = self._run(d / "data", d / "work")
        self.assertEqual(self.by_id(r)["hydrology.hydrobasins.selection.nairobi"].status, "FAIL")
        self.assertEqual(self.by_id(r)["hydrology.hydrobasins.selection.nairobi"].measured["only_reproduced"], 1)

    def test_dangling_next_down_in_rivers_is_detected(self):
        d = self.copy()
        import zipfile
        arch = d / "data/hydrology/hydrorivers/HydroRIVERS_v10_af.gdb.zip"
        tmp = d / "r"; tmp.mkdir()
        with zipfile.ZipFile(arch) as z:
            z.extractall(tmp)
        ds = ogr.Open(str(tmp / "rivers.shp"), 1); lyr = ds.GetLayer(0); f = lyr.GetNextFeature()
        f.SetField("NEXT_DOWN", 999999999); lyr.SetFeature(f); ds = None
        arch.unlink(); F._zip(arch, sorted(tmp.glob("rivers.*")))
        r, h, hr = self._run(d / "data", d / "work")
        self.assertEqual(self.by_id(r)["hydrology.hydrorivers.network"].measured["dangling_next_down"], 1)


# ---- 7. processing extents ----------------------------------------------------------------------------

class TestExtentsGeodesic(Fixture):
    def test_correct_geodesic_buffer_passes(self):
        from m3qa import extents
        r = Report(); b = boundaries.run(self.root, r); ex, _ = geo.extents(self.root)
        h = hydrology.hydrobasins(self.root, r, b["targets"], {f["county"]: f["geom"] for f in ex}, self.work, {})
        out = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, out, True)
        extents.run(self.root, r, b["targets"], h["basins"], h["selection"], out)
        c = self.by_id(r)
        for cty in spec.COUNTIES:
            self.assertEqual(c[f"extents.contains_core.{cty.lower()}"].status, "PASS")
            self.assertEqual(c[f"extents.buffer.{cty.lower()}"].status, "PASS", c[f"extents.buffer.{cty.lower()}"].measured)
        self.assertEqual(c["extents.identity"].status, "PASS")
        self.assertTrue((out / "candidate_m3_processing_extents_level12_geodesic2km.geojson").is_file())


class TestExtentsEqualArea(Fixture):
    extent_method = "epsg6933"

    def test_equal_area_buffer_is_not_two_km_on_the_ground(self):
        from m3qa import extents
        r = Report(); b = boundaries.run(self.root, r); ex, _ = geo.extents(self.root)
        h = hydrology.hydrobasins(self.root, r, b["targets"], {f["county"]: f["geom"] for f in ex}, self.work, {})
        out = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, out, True)
        before = (self.root / spec.EXTENTS).read_bytes()
        extents.run(self.root, r, b["targets"], h["basins"], h["selection"], out)
        m = self.by_id(r)["extents.buffer.nairobi"]
        self.assertEqual(m.status, "FAIL")
        self.assertLess(m.measured["min_m"], 1800)                       # north-south ≈ 1.73 km
        self.assertGreater(m.measured["max_m"], 2250)                    # east-west ≈ 2.31 km
        self.assertEqual((self.root / spec.EXTENTS).read_bytes(), before)   # never overwritten


# ---- 9. end to end, decision and failure handling --------------------------------------------------------

class TestEndToEnd(Fixture):
    def test_full_run_is_deterministic_and_outputs_are_complete(self):
        outs = []
        for _ in range(2):
            o = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, o, True)
            cli.run(self.root, self.work, o)
            outs.append(o)
        a = [json.loads((o / "acceptance.json").read_text()) for o in outs]
        for d in a:
            d["meta"].pop("generated_utc")
        self.assertEqual(a[0], a[1])
        self.assertEqual((outs[0] / "ingest-bundle.json").read_bytes(), (outs[1] / "ingest-bundle.json").read_bytes())
        bundle = json.loads((outs[0] / "ingest-bundle.json").read_text())
        self.assertEqual(len([x for x in bundle["boundaries"] if x["source"] == "ocha"]), 47)
        self.assertEqual({e["county"] for e in bundle["extents"]}, set(spec.COUNTIES))
        cat = json.loads((outs[0] / "stac/catalog.json").read_text())
        self.assertEqual(len(cat["links"]), 4)
        item = json.loads(next((outs[0] / "stac/dem_glo30").glob("elevation*.json")).read_text())
        self.assertTrue(item["assets"]["data"]["file:checksum"].startswith("1220"))
        self.assertIn(a[0]["meta"]["m3_decision"], ("PARTIALLY_ACCEPTED", "INCOMPLETE"))   # slope derivatives + OCHA record outstanding

    def test_missing_source_blocks_and_never_passes(self):
        d = self.copy()
        (d / "data/hydrology/hydrobasins/hybas_af_lev01-12_v1c.zip").unlink()
        o = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, o, True)
        self.assertEqual(cli.run(d / "data", d / "work", o), 1)
        acc = json.loads((o / "acceptance.json").read_text())
        self.assertEqual(acc["meta"]["m3_decision"], "BLOCKED")
        self.assertIn("hydrobasins", {e["phase"] for e in acc["errors"]})

    def test_cli_refuses_output_inside_the_data_root_and_a_missing_manifest(self):
        self.assertEqual(cli.main(["validate", "--data-root", str(self.root), "--out", str(self.root / "out")]), 2)
        empty = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, empty, True)
        self.assertEqual(cli.main(["validate", "--data-root", str(empty), "--out", str(empty.parent / "x-out")]), 2)

    def test_decision_rule(self):
        self.assertEqual(render.decision({"a": "PASS", "b": "PASS"}), "ACCEPTED")
        self.assertEqual(render.decision({"a": "PASS", "b": "PASS_WITH_LIMITATIONS"}), "ACCEPTED_WITH_LIMITATIONS")
        self.assertEqual(render.decision({"a": "PASS", "b": "FAIL"}), "PARTIALLY_ACCEPTED")
        self.assertEqual(render.decision({"a": "PASS", "b": "NOT_VERIFIED"}), "PARTIALLY_ACCEPTED")
        self.assertEqual(render.decision({"a": "FAIL", "b": "BLOCKED"}), "BLOCKED")
        self.assertEqual(render.decision({"a": "FAIL"}), "INCOMPLETE")


if __name__ == "__main__":
    unittest.main()
