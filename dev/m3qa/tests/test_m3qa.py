"""Offline tests of the M3 validation framework on a SYNTHETIC data root (tests/fixtures.py), after the synthetic
root has been through the remediation path (fixtures.remediate: corrected extents, native SoilGrids, licence
evidence, manifest corrections, slope). Remediation-specific tests: test_remediation.py.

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
from m3qa import approvals, boundaries, extents, geo, hydrology, inventory, rasters, render, spec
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
        cls.droot = cls.tmp / "derived"
        cls.remediation = F.remediate(cls.root, cls.droot)
        monkey(spec, "CHIRPS_GRID", {**spec.CHIRPS_GRID, "size": cls.remediation["chirps_v2_size"]})   # the corrected crops
        cls.none = approvals.Approvals({"approvals": []})
        cls.all = approvals.Approvals.load(F.approve_all(cls.tmp / "approve-all.json"))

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
        shutil.copytree(self.droot, d / "derived")
        return d

    @classmethod
    def corrected(cls, droot=None):
        return extents.load_corrected(droot or cls.droot)[0]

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
        bad = {c.id: c.measured for c in r.checks if c.status in ("FAIL", "BLOCKED", "NOT_VERIFIED")}
        self.assertEqual(bad, {})
        c = self.by_id(r)
        self.assertEqual(c["inventory.ocha_codab_ken.relationships"].status, "PASS")            # registered by remediation
        self.assertEqual(c["inventory.hydrobasins_africa_v1c.relationships"].status, "PASS")
        self.assertEqual(c["licence.hydrobasins_africa_v1c"].status, "PASS_WITH_LIMITATIONS")   # needs the owner (before approvals)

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
        def mutate(m):
            for r in m["files"].values():
                if r["dataset_id"] == "copernicus_dem_glo30_public":
                    r["source_version"] = "GLO-30 Public; 10 arc-second; DSM"
            for k in [k for k, r in m["files"].items() if r["dataset_id"] == "ocha_codab_ken"]:
                del m["files"][k]
            del m["datasets"]["ocha_codab_ken"]
        self.rewrite_manifest(d, mutate)
        before = (d / "manifest.json").read_bytes()
        r = Report(); inventory.run(d, r); c = self.by_id(r)
        self.assertEqual(c["inventory.copernicus_dem_glo30_public.metadata.resolution_label"].status, "FAIL")
        self.assertEqual(c["inventory.ocha_codab_ken.manifest_record"].status, "FAIL")
        self.assertEqual(c["inventory.ocha_codab_ken.count"].status, "FAIL")
        self.assertEqual(c["inventory.ocha_codab_ken.source_metadata_sha256"].status, "PASS")
        self.assertEqual((d / "manifest.json").read_bytes(), before)                                  # read-only


# ---- 3. boundaries -----------------------------------------------------------------------------------

class TestBoundaries(Fixture):
    def test_valid_sources_crosswalk_and_discrepancies(self):
        r = Report(); out = boundaries.run(self.root, r); c = self.by_id(r)
        for k in ("boundaries.geoboundaries.count", "boundaries.ocha.count", "boundaries.geoboundaries.geometry",
                  "boundaries.ocha.geometry", "boundaries.crosswalk.one_to_one", "boundaries.targets.nakuru",
                  "boundaries.ocha.containment", "boundaries.ocha.siblings", "boundaries.geoboundaries.siblings"):
            self.assertEqual(c[k].status, "PASS", k)
        self.assertEqual(c["boundaries.geoboundaries.siblings"].measured["enclosed_gap_km2"], 0)
        self.assertEqual(c["boundaries.authority"].status, "PASS_WITH_LIMITATIONS")             # ADR-0012: owner decision
        self.assertEqual(c["boundaries.authority"].approval_id, "boundary_authority_adr0012")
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
        self.ebc = self.corrected()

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

    def original(self):
        ex, _ = geo.extents(self.root)
        return {f["county"]: f["geom"] for f in ex}

    def test_historical_wcs_soilgrids_structure_crs_fill_and_lattice(self):
        rasters.soilgrids(self.root, self.r, self.b["targets"], self.original(), {})     # the WCS subsets cover the ORIGINAL extents
        c = self.by_id(self.r)
        for k in ("crs", "grid_consistency", "resolution", "native_lattice", "nodata", "values", "texture_closure", "coverage"):
            self.assertEqual(c[f"rasters.soilgrids_2.{k}"].status, "PASS", k)
        r2 = Report(); inventory.run(self.root, r2)
        self.assertEqual(self.by_id(r2)["inventory.soilgrids_2.combinations"].status, "PASS")

    def test_historical_wcs_soilgrids_missing_combination_resampled_grid_and_implausible_values_fail(self):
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
        rasters.soilgrids(d2, r, bnd["targets"], self.original(), {})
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
        f = d / "rainfall/chirps_v3/monthly_m3_extent_v2/chirps-v3.0.2020.12.tif"
        ds = gdal.Open(str(f), gdal.GA_Update); b = ds.GetRasterBand(1); a = b.ReadAsArray(); a[3, 3] = -1.0; a[4, 4] = np.inf
        b.WriteArray(a); b.SetNoDataValue(0); ds = None
        (d / "rainfall/chirps_v3/monthly_m3_extent_v2/chirps-v3.0.2021.01.tif").unlink()
        r = Report(); bnd = boundaries.run(d, r); rasters.chirps(d, r, bnd["targets"], self.ebc, {}); c = self.by_id(r)
        self.assertEqual(c["rasters.chirps_v3_monthly_m3_extent.periods"].measured["missing"], ["2021.01"])
        self.assertEqual(c["rasters.chirps_v3_monthly_m3_extent.values"].measured["cells"], 2)
        self.assertEqual(c["rasters.chirps_v3_monthly_m3_extent.grid"].measured["nodata_not_-9999"], 1)

    # ---- M8 hardening WP-H9: a CRS is read from the input and verified, never assumed --------------------------------

    def _rewrite(self, path, wkt):
        ds = gdal.Open(str(path)); a = ds.ReadAsArray(); gt = ds.GetGeoTransform(); b = ds.GetRasterBand(1)
        nodata, dtype, md = b.GetNoDataValue(), b.DataType, ds.GetMetadata(); ds = None
        path.unlink()
        ds = gdal.GetDriverByName("GTiff").Create(str(path), a.shape[1], a.shape[0], 1, dtype)
        ds.SetGeoTransform(gt)
        if wkt:
            ds.SetProjection(wkt)
        ds.SetMetadata(md)
        ds.GetRasterBand(1).SetNoDataValue(nodata) if nodata is not None else None
        ds.GetRasterBand(1).WriteArray(a); ds = None

    def test_a_chirps_raster_without_a_crs_or_in_another_crs_blocks_the_phase_and_yields_no_statistic(self):
        # same grid, same values: only the CRS the file declares differs — the zones (EPSG:4326) must not be laid on it
        for wkt, msg in (("", "no CRS is declared"), (geo.srs_epsg(32737).ExportToWkt(), "CRS is EPSG:32737, the operation needs EPSG:4326")):
            for month in ("2020.11", "2021.01"):                 # the fixture's first file (it builds the masks) and its last
                with self.subTest(crs=wkt[:20], month=month):
                    d = self.copy() / "data"
                    self._rewrite(d / f"rainfall/chirps_v3/monthly_m3_extent_v2/chirps-v3.0.{month}.tif", wkt)
                    r = Report(); bnd = boundaries.run(d, r)
                    with self.assertRaisesRegex(geo.CRSError, f"chirps-v3.0.{month}.tif: {msg}"):
                        rasters.chirps(d, r, bnd["targets"], self.ebc, {})
                    self.assertFalse([c.id for c in r.checks if c.id.startswith("rasters.chirps")])      # nothing reported as measured

    def test_a_chirps_raster_without_a_crs_makes_the_whole_run_incomplete(self):
        d = self.copy()
        self._rewrite(d / "data/rainfall/chirps_v3/monthly_m3_extent_v2/chirps-v3.0.2020.12.tif", "")
        o = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, o, True)
        self.assertEqual(cli.run(d / "data", d / "work", o, derived_root=d / "derived", approvals=self.all), 1)
        acc = json.loads((o / "acceptance.json").read_text())
        self.assertEqual(acc["meta"]["m3_decision"], "INCOMPLETE")
        blocked = {c["id"]: c for c in acc["checks"] if c["status"] == "BLOCKED"}
        self.assertIn("CRSError: 1 of", blocked["phase.rasters_chirps"]["measured"])
        self.assertIn("chirps-v3.0.2020.12.tif: no CRS is declared", blocked["phase.rasters_chirps"]["measured"])
        self.assertEqual(acc["meta"]["gates"]["chirps_v3"]["status"], "BLOCKED")

    def test_a_dem_tile_without_a_crs_fails_the_grid_check_and_is_never_read_for_statistics(self):
        d = self.copy() / "data"
        tiles = sorted((d / "elevation/copernicus_glo30").glob("*.tif"))
        self._rewrite(tiles[0], "")
        r = Report(); bnd = boundaries.run(d, r)
        with mock.patch.object(rasters, "zone_stats", wraps=rasters.zone_stats) as zs:
            rasters.dem(d, r, bnd["targets"], self.ebc, {})
        c = self.by_id(r)
        self.assertEqual(c["rasters.copernicus_dem_glo30_public.grid"].status, "FAIL")
        self.assertIn(tiles[0].name, c["rasters.copernicus_dem_glo30_public.grid"].note)
        self.assertNotIn(tiles[0], [call.args[0] for call in zs.call_args_list])

    def test_a_boundary_layer_without_a_crs_is_refused_with_an_explicit_error(self):
        d = self.copy() / "data"
        tmp = d.parent / "v"; tmp.mkdir()
        feats = F.counties()
        F._write_vector(tmp / "geoBoundaries-KEN-ADM1.shp", "ESRI Shapefile",
                        [({"shapeName": f["name"], "shapeISO": f["iso"], "shapeID": str(i)}, f["geom"]) for i, f in enumerate(feats)],
                        [(k, ogr.OFTString) for k in ("shapeName", "shapeISO", "shapeID")])
        members = [p for p in sorted(tmp.glob("geoBoundaries-KEN-ADM1.*")) if p.suffix != ".prj"]      # the CRS sidecar is absent
        self.assertEqual(len(members), 3)
        F._zip(d / "boundaries/geoboundaries/geoBoundaries-KEN-ADM1-all.zip", members)
        with self.assertRaisesRegex(geo.CRSError, "boundaries.geoboundaries: the layer declares no CRS"):
            boundaries.run(d, Report())


class TestCrsVerification(unittest.TestCase):
    """geo.mask_for_window / rasters.zone_stats: both CRSs explicit and verified; no fixture root needed."""
    GT = (36.0, 0.05, 0.0, 0.0, 0.0, -0.05)

    def setUp(self):
        self.poly = F.box(36.2, -0.6, 36.6, -0.2)                # 8 × 8 cell centres of a 20 × 20 0.05° grid
        self.wgs84 = geo.WGS84.ExportToWkt()
        self.messages = []
        gdal.PushErrorHandler(lambda cls, no, msg: self.messages.append(msg))        # RECORDS every GDAL message of this thread
        self.addCleanup(gdal.PopErrorHandler)

    def test_valid_matching_crs_gives_the_pixel_centre_mask_and_gdal_has_nothing_to_assume(self):
        m = geo.mask_for_window(self.poly, self.GT, 20, 20, self.wgs84, geom_srs=geo.WGS84)
        self.assertEqual((int(m.sum()), bool(m[4:12, 4:12].all())), (64, True))
        self.assertEqual(self.messages, [])                      # in particular no "assuming matching coordinate systems"

    def test_missing_unreadable_and_incompatible_crs_are_refused(self):
        utm = geo.srs_epsg(32737)
        cases = (("", geo.WGS84, "no CRS is declared"), ("   ", geo.WGS84, "no CRS is declared"),
                 ("GEOGCS[broken", geo.WGS84, "declared CRS cannot be read"),
                 (utm.ExportToWkt(), geo.WGS84, "CRS is EPSG:32737, the operation needs EPSG:4326"),      # raster in another CRS
                 (self.wgs84, utm, "CRS is EPSG:4326, the operation needs EPSG:32737"))                   # geometry in another CRS
        for wkt, gsrs, msg in cases:
            with self.subTest(msg=msg), self.assertRaisesRegex(geo.CRSError, f"t.tif: .*{msg}"):
                geo.mask_for_window(self.poly, self.GT, 20, 20, wkt, geom_srs=gsrs, what="t.tif")

    def test_the_geometry_crs_must_be_stated_there_is_no_default(self):
        with self.assertRaises(TypeError):
            geo.mask_for_window(self.poly, self.GT, 20, 20, self.wgs84)

    def test_zone_statistics_reproject_the_zone_explicitly_and_refuse_a_raster_without_a_crs(self):
        tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, tmp, True)
        utm = geo.srs_epsg(32737)
        a = np.arange(400, dtype=np.float32).reshape(20, 20)
        gt = (250020.0, 30.0, 0.0, 9860010.0, 0.0, -30.0)
        F._raster(tmp / "utm.tif", a, gt, utm.ExportToWkt())
        zone_utm = F.box(250020.0 + 95, 9860010.0 - 410, 250020.0 + 385, 9860010.0 - 110)     # centres: cols 3..12, rows 4..13
        zone_wgs = geo.transformed(zone_utm, geo.WGS84, utm)
        classify = lambda v: (np.zeros(v.shape, bool), np.zeros(v.shape, bool), np.zeros(v.shape, bool))
        acc = lambda: rasters.Acc((0, 400), 100)
        same, _ = rasters.zone_stats(tmp / "utm.tif", {"z": zone_utm}, classify, acc, zone_srs=utm)       # valid, matching
        repro, _ = rasters.zone_stats(tmp / "utm.tif", {"z": zone_wgs}, classify, acc)                    # valid, reprojected
        self.assertEqual(same["z"].result()["pixels"], 100)
        self.assertEqual((repro["z"].result()["pixels"], repro["z"].result()["min"], repro["z"].result()["max"]),
                         (100, float(a[4, 3]), float(a[13, 12])))
        self.assertEqual(self.messages, [])
        F._raster(tmp / "none.tif", a, gt, "")
        with self.assertRaisesRegex(geo.CRSError, "none.tif: no CRS is declared"):
            rasters.zone_stats(tmp / "none.tif", {"z": zone_wgs}, classify, acc)


# ---- 5/6. hydrology -----------------------------------------------------------------------------------

class TestHydrology(Fixture):
    def _run(self, root, work):
        r = Report(); b = boundaries.run(root, r)
        ebc = self.corrected()
        h = hydrology.hydrobasins(root, r, b["targets"], ebc, work, {})
        hr = hydrology.hydrorivers(root, r, ebc, h["basins"], h["selection"], {})
        return r, h, hr

    def test_selection_reproduced_closed_and_rivers_consistent(self):
        r, h, hr = self._run(self.root, self.work)
        c = self.by_id(r)
        for cty in spec.COUNTIES:
            self.assertEqual(c[f"hydrology.hydrobasins.selection.{cty.lower()}"].status, "PASS")
            self.assertEqual(c[f"hydrology.hydrobasins.closure.{cty.lower()}"].status, "PASS")
            self.assertEqual(c[f"hydrology.hydrobasins.union_selection.{cty.lower()}"].status, "PASS")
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


# ---- 9. end to end, decision and failure handling --------------------------------------------------------

class TestEndToEnd(Fixture):
    def test_full_run_is_deterministic_and_outputs_are_complete(self):
        outs = []
        for _ in range(2):
            o = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, o, True)
            cli.run(self.root, self.work, o, derived_root=self.droot, approvals=self.none)
            outs.append(o)
        a = [json.loads((o / "acceptance.json").read_text()) for o in outs]
        for d in a:
            d["meta"].pop("generated_utc")
        self.assertEqual(a[0], a[1])
        self.assertEqual((outs[0] / "ingest-bundle.json").read_bytes(), (outs[1] / "ingest-bundle.json").read_bytes())
        bundle = json.loads((outs[0] / "ingest-bundle.json").read_text())
        self.assertEqual(bundle["format"], "pe-m3-ingest-bundle/3")
        self.assertEqual(bundle["distribution_clearance"], "NOT_CLEARED — PENDING OWNER LEGAL REVIEW")
        self.assertTrue(bundle["raster_assets"] and all(a["sha256"] for a in bundle["raster_assets"]))
        self.assertEqual(len([x for x in bundle["boundaries"] if x["source"] == "ocha"]), 47)
        self.assertEqual({e["county"] for e in bundle["extents"]}, set(spec.COUNTIES))
        cat = json.loads((outs[0] / "stac/catalog.json").read_text())
        self.assertEqual(len(cat["links"]), 4)
        item = json.loads(next((outs[0] / "stac/dem_glo30").glob("elevation*.json")).read_text())
        self.assertTrue(item["assets"]["data"]["file:checksum"].startswith("1220"))
        self.assertEqual(a[0]["meta"]["m3_decision"], "INCOMPLETE")        # owner decisions outstanding
        awaiting = sorted(c["id"] for c in a[0]["checks"] if c["status"] == "NOT_VERIFIED")
        self.assertTrue(all("AWAITING OWNER APPROVAL" in c["note"] for c in a[0]["checks"] if c["id"] in awaiting))

    def test_with_every_owner_decision_approved_the_synthetic_root_is_accepted(self):
        o = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, o, True)
        self.assertEqual(cli.run(self.root, self.work, o, derived_root=self.droot, approvals=self.all), 0)
        acc = json.loads((o / "acceptance.json").read_text())
        self.assertEqual(acc["meta"]["m3_decision"], "ACCEPTED_WITH_LIMITATIONS")       # approved limitations remain limitations
        self.assertIn("PENDING", acc["meta"]["external_distribution"])                  # technical acceptance ≠ distribution clearance
        self.assertNotIn("licensing_legal_review", acc["meta"]["gates"])
        pwl = [c for c in acc["checks"] if c["status"] == "PASS_WITH_LIMITATIONS"]
        self.assertTrue(pwl and all(c["approval_ref"].startswith(c["approval_id"]) for c in pwl))

    def test_missing_source_blocks_and_never_passes(self):
        d = self.copy()
        (d / "data/hydrology/hydrobasins/hybas_af_lev01-12_v1c.zip").unlink()
        o = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, o, True)
        self.assertEqual(cli.run(d / "data", d / "work", o, derived_root=d / "derived", approvals=self.all), 1)
        acc = json.loads((o / "acceptance.json").read_text())
        self.assertEqual(acc["meta"]["m3_decision"], "INCOMPLETE")
        self.assertEqual(acc["meta"]["gates"]["phases_ran"]["status"], "BLOCKED")
        self.assertEqual(acc["meta"]["gates"]["processing_extents"]["status"], "BLOCKED")     # depends on hydrobasins
        self.assertIn("hydrobasins", {e["phase"] for e in acc["errors"]})

    def test_cli_refuses_output_inside_the_data_root_and_a_missing_manifest(self):
        self.assertEqual(cli.main(["validate", "--data-root", str(self.root), "--out", str(self.root / "out")]), 2)
        self.assertEqual(cli.main(["validate", "--data-root", str(self.root), "--derived-root", str(self.root / "d"),
                                   "--out", str(self.tmp / "o")]), 2)
        empty = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, empty, True)
        self.assertEqual(cli.main(["validate", "--data-root", str(empty), "--out", str(empty.parent / "x-out")]), 2)

    def test_decision_rule_and_gate_dependencies(self):
        g = lambda *s: {f"g{i}": {"status": x} for i, x in enumerate(s)}
        self.assertEqual(render.decision(g("PASS", "PASS"), uncovered_not_passing=[]), "ACCEPTED")
        self.assertEqual(render.decision(g("PASS", "PASS_WITH_LIMITATIONS"), uncovered_not_passing=[]), "ACCEPTED_WITH_LIMITATIONS")   # only ever an APPROVED one
        for bad in ("FAIL", "NOT_VERIFIED", "BLOCKED"):
            self.assertEqual(render.decision(g("PASS", bad), uncovered_not_passing=[]), "INCOMPLETE")
        r = Report()
        r.add(id="extents.x", requirement="", threshold="", authority="", measured=1, status="PASS", dataset="", scope="", method="")
        r.add(id="hydrology.hydrobasins.x", requirement="", threshold="", authority="", measured=1, status="FAIL", dataset="", scope="", method="")
        gates = render.gates(r)
        self.assertEqual(gates["processing_extents"]["own_status"], "PASS")
        self.assertEqual(gates["processing_extents"]["status"], "FAIL")                 # a dependency fails → the gate fails
        self.assertEqual(gates["boundaries"]["status"], "NOT_VERIFIED")                 # no evidence is never PASS

    # ---- M8 hardening WP-H1: the decision can never conceal a failure; decision and counts are consistent -------------

    def _accepted_run(self, extra=None):
        """validate with every owner decision approved; `extra(report)` may add a check while the phases run."""
        import contextlib
        import io
        o = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, o, True)
        real = rasters.worldcover

        def worldcover(root, report, *a, **k):
            if extra:
                extra(report)
            return real(root, report, *a, **k)
        buf = io.StringIO()
        with mock.patch.object(rasters, "worldcover", worldcover), contextlib.redirect_stdout(buf):
            rc = cli.run(self.root, self.work, o, derived_root=self.droot, approvals=self.all)
        return rc, json.loads((o / "acceptance.json").read_text()), buf.getvalue(), (o / "acceptance.md").read_text()

    def test_accepted_decision_and_failure_counts_are_consistent_and_traceable_to_check_ids(self):
        rc, acc, printed, md = self._accepted_run()
        self.assertEqual((rc, acc["meta"]["m3_decision"]), (0, "ACCEPTED_WITH_LIMITATIONS"))
        acct, status = acc["meta"]["check_accounting"], {c["id"]: c["status"] for c in acc["checks"]}
        failed = sorted(i for i, s in status.items() if s in render.NOT_PASSING)
        # the synthetic root's one FAIL is the superseded WCS SoilGrids record: still a FAIL, documented as non-gating
        self.assertEqual(failed, ["historical.rasters.soilgrids_2.coverage"])
        self.assertEqual(status["historical.rasters.soilgrids_2.coverage"], "FAIL")           # never relabelled
        self.assertEqual(acc["summary"]["FAIL"], 1)
        self.assertEqual(acct["not_passing_gating"], [])
        self.assertEqual(acct["not_passing_uncovered"], [])
        self.assertEqual(list(acct["not_passing_non_gating"]), failed)
        self.assertIn("§F.1", acct["not_passing_non_gating"][failed[0]])                      # the documented basis is cited
        for s, n in acc["summary"].items():                                                   # the three relations partition the summary
            self.assertEqual(sum(acct["counts"][r][s] for r in ("gating", "non_gating", "uncovered")), n, s)
        self.assertTrue(all(not g["failing_checks"] for g in acc["meta"]["gates"].values()))
        line = next(l for l in printed.splitlines() if l.startswith("not passing, by relation"))
        self.assertIn("gating: FAIL 0, NOT_VERIFIED 0, BLOCKED 0;", line)
        self.assertIn("recorded only): FAIL 1, NOT_VERIFIED 0, BLOCKED 0 [historical.rasters.soilgrids_2.coverage]", line)
        self.assertIn("INCOMPLETE if any): FAIL 0, NOT_VERIFIED 0, BLOCKED 0", line)
        self.assertIn("| non-gating (superseded historical inputs: recorded, gate nothing) | 1 | 0 | 0 | "
                      "`historical.rasters.soilgrids_2.coverage` |", md)

    def test_a_failure_that_no_gate_reads_and_no_exemption_covers_makes_the_run_incomplete(self):
        # (every status × id shape is covered without a full run in TestDecisionAccounting)
        for bad_id, statuses in (("rasters.dataset_under_no_gate.coverage", ("FAIL",)),
                                 ("historical.rasters.some_other_dataset.coverage", ("NOT_VERIFIED",))):
            for st in statuses:
                with self.subTest(id=bad_id, status=st):
                    rc, acc, printed, _ = self._accepted_run(lambda rep: rep.add(
                        id=bad_id, requirement="synthetic negative case", threshold=1, authority="PRODUCT", measured=0,
                        status=st, dataset="synthetic", scope="synthetic", method="injected by the test"))
                    self.assertEqual((rc, acc["meta"]["m3_decision"]), (1, "INCOMPLETE"))
                    self.assertEqual(acc["meta"]["check_accounting"]["not_passing_uncovered"], [bad_id])
                    self.assertEqual({c["id"]: c["status"] for c in acc["checks"]}[bad_id], st)
                    self.assertIn(f"[{bad_id}]", printed)
                    # the gate table alone would have accepted it: that is exactly what must not decide
                    self.assertEqual(render.decision(acc["meta"]["gates"], uncovered_not_passing=[]), "ACCEPTED_WITH_LIMITATIONS")
                    # and the production path did hand the uncovered id to the decision
                    self.assertEqual(render.decision(acc["meta"]["gates"],
                                                     uncovered_not_passing=acc["meta"]["check_accounting"]["not_passing_uncovered"]),
                                     "INCOMPLETE")


class TestDecisionAccounting(unittest.TestCase):
    """render.accounting / render.decision on hand-built reports and on the committed final M3 evidence (read only)."""

    @staticmethod
    def _report(extra=()):
        r = Report()
        for g, cfg in render.GATES.items():                       # one passing check under every mandatory gate
            if g != "phases_ran":
                r.add(id=next(p for p in cfg["checks"] if not p.startswith("phase")) + ".x", requirement="", threshold="",
                      authority="", measured=1, status="PASS", dataset="", scope="", method="")
        for cid, st in extra:
            r.add(id=cid, requirement="", threshold="", authority="", measured=0, status=st, dataset="", scope="", method="")
        return r

    def _decide(self, r):
        acct = render.accounting(r)
        return render.decision(render.gates(r), uncovered_not_passing=acct["not_passing_uncovered"]), acct

    def test_the_uncovered_failures_cannot_be_left_out_of_the_decision(self):
        """Fail closed by construction (M8 hardening completion, H1): no default, keyword-only, type-checked."""
        import inspect
        p = inspect.signature(render.decision).parameters["uncovered_not_passing"]
        self.assertIs(p.default, inspect.Parameter.empty)
        self.assertEqual(p.kind, inspect.Parameter.KEYWORD_ONLY)
        g = render.gates(self._report())
        self.assertEqual({v["status"] for v in g.values()}, {"PASS"})          # the gate table alone would accept
        with self.assertRaises(TypeError):
            render.decision(g)                                                  # omitted
        with self.assertRaises(TypeError):
            render.decision(g, ["rasters.dataset_under_no_gate.coverage"])      # positional: not silently mis-bound
        for wrong in (None, "", "rasters.x", 0, False, {"rasters.x": "FAIL"}, [None], [""], [1], iter(["rasters.x"])):
            with self.subTest(wrong=repr(wrong)[:40]), self.assertRaises(TypeError):
                render.decision(g, uncovered_not_passing=wrong)                 # never read as "nothing uncovered"
        for kind in (list, tuple, set, frozenset):
            self.assertEqual(render.decision(g, uncovered_not_passing=kind()), "ACCEPTED")
            self.assertEqual(render.decision(g, uncovered_not_passing=kind(["rasters.dataset_under_no_gate.coverage"])), "INCOMPLETE")

    def test_every_caller_passes_the_accounting_to_the_decision(self):
        """Every call of render.decision in the repository's Python names the keyword; the production caller
        (m3qa.__main__.run) passes the `not_passing_uncovered` of the accounting of the SAME report."""
        import ast
        repo = Path(__file__).resolve().parents[3]
        calls = []
        for path in sorted(p for d in ("dev", "twin", "ops", "ci") for p in (repo / d).rglob("*.py")
                           if "node_modules" not in p.parts and ".venv" not in p.parts):
            try:
                tree = ast.parse(path.read_text(errors="replace"))
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "decision" \
                        and isinstance(node.func.value, ast.Name) and node.func.value.id == "render":
                    calls.append((path.relative_to(repo).as_posix(), node))
        production = [(f, n) for f, n in calls if "/tests/" not in f]
        self.assertEqual([f for f, _ in production], ["dev/m3qa/__main__.py"])
        node = production[0][1]
        self.assertEqual(len(node.args), 1)
        self.assertEqual([k.arg for k in node.keywords], ["uncovered_not_passing"])
        self.assertEqual(ast.unparse(node.keywords[0].value), "acct['not_passing_uncovered']")
        src = (repo / "dev/m3qa/__main__.py").read_text()
        self.assertEqual(src.count("acct = render.accounting(report)"), 1)
        self.assertLess(src.index("gates = render.gates(report)"), src.index("acct = render.accounting(report)"))
        self.assertLess(src.index("acct = render.accounting(report)"), src.index("render.decision(gates, uncovered_not_passing="))
        self.assertGreater(len(calls), 3)
        for f, n in calls:
            if any(isinstance(a, ast.Starred) for a in n.args) or any(k.arg is None for k in n.keywords):
                self.fail(f"{f}:{n.lineno}: decision() called with * / ** arguments")
            if "uncovered_not_passing" not in [k.arg for k in n.keywords]:
                # the only calls without it are the ones asserting that it raises
                self.assertEqual(f, "dev/m3qa/tests/test_m3qa.py")

    def test_relations(self):
        self.assertEqual(render.relation("rasters.soilgrids_2_native.nodata"), "gating")
        self.assertEqual(render.relation("historical.rasters.soilgrids_2.coverage"), "non_gating")
        self.assertEqual(render.relation("historical.rasters.soilgrids_2"), "non_gating")
        for cid in ("historical.rasters.soilgrids_2_native.nodata", "historical.rasters.soilgrids_20.x", "historical.extents.x",
                    "historical", "rasters.soilgrids_2.coverage", "licence.soilgrids_2x", "anything.else"):
            self.assertEqual(render.relation(cid), "uncovered", cid)

    def test_all_gates_passing_is_accepted_and_only_then(self):
        d, acct = self._decide(self._report())
        self.assertEqual(d, "ACCEPTED")
        self.assertEqual((acct["not_passing_gating"], acct["not_passing_non_gating"], acct["not_passing_uncovered"]), ([], {}, []))

    def test_no_failure_is_concealed_whatever_its_id(self):
        for st in render.NOT_PASSING:
            d, acct = self._decide(self._report([("rasters.dataset_under_no_gate.x", st)]))      # no gate reads it
            self.assertEqual(d, "INCOMPLETE", st)
            self.assertEqual(acct["not_passing_uncovered"], ["rasters.dataset_under_no_gate.x"])
            d, acct = self._decide(self._report([("extents.buffer.y", st)]))                     # a gate reads it
            self.assertEqual(d, "INCOMPLETE", st)
            self.assertEqual(acct["not_passing_gating"], ["extents.buffer.y"])
        d, acct = self._decide(self._report([("historical.rasters.soilgrids_2.resolution", "FAIL")]))
        self.assertEqual(d, "ACCEPTED")                                # the one documented exemption — and it is stated
        self.assertEqual(list(acct["not_passing_non_gating"]), ["historical.rasters.soilgrids_2.resolution"])
        self.assertEqual(acct["counts"]["non_gating"]["FAIL"], 1)

    def test_every_not_passing_check_is_listed_exactly_once_and_statuses_are_untouched(self):
        extra = [("rasters.dataset_under_no_gate.x", "FAIL"), ("extents.buffer.y", "NOT_VERIFIED"),
                 ("historical.rasters.soilgrids_2.resolution", "FAIL"), ("boundaries.z", "BLOCKED")]
        r = self._report(extra)
        before = {c.id: c.status for c in r.checks}
        acct = render.accounting(r)
        listed = acct["not_passing_gating"] + list(acct["not_passing_non_gating"]) + acct["not_passing_uncovered"]
        self.assertEqual(sorted(listed), sorted(i for i, _ in extra))
        self.assertEqual(len(listed), len(set(listed)))
        self.assertEqual({c.id: c.status for c in r.checks}, before)
        summary = r.to_dict({})["summary"]
        for s, n in summary.items():
            self.assertEqual(sum(acct["counts"][k][s] for k in acct["counts"]), n, s)

    def test_the_committed_final_m3_evidence_is_consistent_under_the_stated_rule(self):
        """dev/bench/results/m3/final/acceptance.json (real data, 2026-11-24): ACCEPTED_WITH_LIMITATIONS with FAIL 3.
        Read only. Its three FAILs are exactly the superseded-WCS records; no gate fails and nothing is uncovered."""
        from m3qa.report import Check
        p = Path(__file__).resolve().parents[2] / "bench/results/m3/final/acceptance.json"
        if not p.is_file():
            self.skipTest(f"{p} not present")
        doc = json.loads(p.read_text())
        r = Report(checks=[Check(**c) for c in doc["checks"]])
        d, acct = self._decide(r)
        self.assertEqual((d, doc["meta"]["m3_decision"], doc["summary"]["FAIL"]), ("ACCEPTED_WITH_LIMITATIONS",) * 2 + (3,))
        self.assertEqual(list(acct["not_passing_non_gating"]), ["historical.rasters.soilgrids_2.coverage",
                                                                "historical.rasters.soilgrids_2.native_lattice",
                                                                "historical.rasters.soilgrids_2.resolution"])
        self.assertEqual((acct["not_passing_gating"], acct["not_passing_uncovered"]), ([], []))
        self.assertEqual(render.gates(r), doc["meta"]["gates"])                # the recorded gate table is reproduced


if __name__ == "__main__":
    unittest.main()
