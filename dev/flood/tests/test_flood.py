"""Tests of dev/flood (M8 flood-hazard regional screening).

    cd dev && /usr/bin/python3 -m unittest discover -s flood/tests -t . -v

Every input is SYNTHETIC (tests/fixtures.py): small grids whose expected values are worked out by hand. They test the
software — they are not observations and not validation of any flood product. No network, no real data.
"""
from __future__ import annotations

import contextlib
import filecmp
import io
import json
import math
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from osgeo import gdal, ogr, osr

from flood import MODEL_ID, MODEL_VERSION
from flood import __main__ as cli
from flood import pipeline, spec, terrain, validation
from flood.tests import fixtures as F

gdal.UseExceptions()
ROWS, COLS, VALLEY = 40, 30, 10
CELL_KM2 = 900.0 / 1e6


def _read(path):
    ds = gdal.Open(str(path))
    b = ds.GetRasterBand(1)
    return ds, b, b.ReadAsArray()


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pe-flood-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)


# ---- terrain algorithms ----------------------------------------------------------------------------------------------

class TerrainTests(unittest.TestCase):
    def test_sink_depth_is_the_depth_below_the_spill_level(self):
        z = np.full((9, 9), 10.0, dtype=np.float32)
        z[3:6, 3:6] = 8.0
        z[4, 4] = 6.0
        cond = terrain.condition(z, np.ones(z.shape, bool))
        d = terrain.sink_depth(z, cond)
        self.assertEqual(d[4, 4], 4.0)
        self.assertTrue((d[3:6, 3:6][np.arange(9).reshape(3, 3) != 4] == 2.0).all())
        outside_bowl = np.ones(z.shape, bool)
        outside_bowl[3:6, 3:6] = False
        self.assertTrue((d[outside_bowl] == 0.0).all())
        self.assertTrue((cond.filled == 10.0).all())                      # the filled surface never goes below the spill

    def test_a_depression_open_to_the_outside_is_not_a_sink(self):
        z = np.full((7, 7), 10.0, dtype=np.float32)
        z[3, 3:] = 5.0                                                     # a trench that reaches the edge: it drains
        d = terrain.sink_depth(z, terrain.condition(z, np.ones(z.shape, bool)))
        self.assertTrue((d == 0.0).all())

    def test_contributing_area_on_a_tilted_plane_with_a_channel(self):
        z = F.tilted(ROWS, COLS, VALLEY)
        dom = np.ones(z.shape, bool)
        cond = terrain.condition(z, dom)
        acc = terrain.accumulate(cond, np.ones(z.shape))
        # every edge cell is an outlet (acc counts only what drains INTO it); interior cells drain south, the two
        # columns beside the channel drain into it sideways (drop 5 m over 30 m beats 1 m over 30 m)
        for r in (1, 5, 20, 38):
            self.assertEqual(acc[r, 20], r)                               # rows 1..r of an ordinary column
            self.assertEqual(acc[r, VALLEY - 1], 1.0)
            self.assertEqual(acc[r, VALLEY + 1], 1.0)
            self.assertEqual(acc[r, VALLEY], 3 * r)                       # channel: itself + both neighbours, rows 1..r
        self.assertEqual(acc[39, VALLEY], 1 + 3 * 38)
        # mass balance: everything leaves through the outlets, nothing is lost or counted twice
        outlets = cond.unpad(cond.receiver) == terrain.OUTLET
        self.assertEqual(acc[outlets].sum(), z.size)
        self.assertTrue((acc >= 1).all())

    def test_a_flat_drains_completely(self):
        z = np.zeros((30, 30), dtype=np.float32)
        cond = terrain.condition(z, np.ones(z.shape, bool))
        acc = terrain.accumulate(cond, np.ones(z.shape))
        outlets = cond.unpad(cond.receiver) == terrain.OUTLET
        self.assertEqual(int(outlets.sum()), 4 * 29)
        self.assertEqual(acc[outlets].sum(), 900.0)
        self.assertTrue((terrain.sink_depth(z, cond) == 0).all())

    def test_hand_is_the_height_above_the_drainage_cell_on_the_flow_path_and_absent_without_one(self):
        z = F.tilted(ROWS, COLS, VALLEY)
        dom = np.ones(z.shape, bool)
        cond = terrain.condition(z, dom)
        drainage = np.zeros(z.shape, bool)
        drainage[:, VALLEY] = True
        h = terrain.hand(cond, drainage)
        self.assertTrue((h[1:-1, VALLEY] == 0.0).all())
        self.assertTrue((h[1:-1, VALLEY - 1] == 5.0).all() and (h[1:-1, VALLEY + 1] == 5.0).all())
        # a column that never meets the channel leaves the domain without a drainage cell: NO value — not 0, not "dry"
        self.assertTrue(np.isnan(h[:, 20]).all())
        self.assertTrue(np.isnan(terrain.hand(cond, np.zeros(z.shape, bool))).all())

    def test_cells_outside_the_domain_never_get_a_value_and_a_hole_is_an_outlet_not_a_zero(self):
        z = F.tilted(ROWS, COLS, VALLEY)
        dom = np.ones(z.shape, bool)
        dom[:, :3] = False
        dom[15:18, 18:21] = False                                         # a NoData hole
        z2 = z.copy()
        z2[~dom] = np.nan
        cond = terrain.condition(z2, dom)
        acc = terrain.accumulate(cond, np.ones(z.shape))
        for arr in (terrain.sink_depth(z2, cond), acc, terrain.hand(cond, np.nan_to_num(acc) >= 3), cond.filled):
            self.assertTrue(np.isnan(arr[~dom]).all())
        self.assertTrue(np.isfinite(acc[dom]).all())
        # the cells just north of the hole drain INTO it (out of the domain); the column restarts south of it
        self.assertEqual(cond.unpad(cond.receiver)[14, 19], terrain.OUTLET)
        self.assertEqual(cond.unpad(cond.receiver)[18, 19], terrain.OUTLET)   # … and so do the cells just south of it
        self.assertEqual((acc[18, 19], acc[19, 19], acc[20, 19]), (1.0, 1.0, 2.0))

    def test_a_missing_contribution_makes_everything_downstream_missing_never_a_smaller_sum(self):
        z = F.tilted(ROWS, COLS, VALLEY)
        cond = terrain.condition(z, np.ones(z.shape, bool))
        q = np.ones(z.shape)
        q[10, 20] = np.nan
        acc = terrain.accumulate(cond, q)
        self.assertTrue(np.isfinite(acc[1:10, 20]).all())
        self.assertTrue(np.isnan(acc[10:, 20]).all())
        self.assertTrue(np.isfinite(acc[:, 21]).all())                    # the neighbouring column is untouched

    def test_twi_formula_and_floor(self):
        a = np.array([[30.0, 3000.0, np.nan, 30.0, 0.0]])
        s = np.array([[45.0, 0.0, 10.0, np.nan, 10.0]])
        t = terrain.twi(a, s, 0.001)
        self.assertAlmostEqual(t[0, 0], math.log(30.0 / 1.0), places=9)
        self.assertAlmostEqual(t[0, 1], math.log(3000.0 / 0.001), places=9)       # flat: tan β floored, never a division by 0
        self.assertTrue(np.isnan(t[0, 2:]).all())

    def test_the_result_is_deterministic(self):
        rng = np.random.RandomState(7)
        z = (rng.rand(60, 50) * 20).astype(np.float32)
        z[20:30, 20:30] = 3.0                                             # a flat, with ties everywhere
        dom = np.ones(z.shape, bool)
        a, b = terrain.condition(z, dom), terrain.condition(z.copy(), dom.copy())
        self.assertTrue(np.array_equal(a.receiver, b.receiver) and np.array_equal(a.order, b.order))
        self.assertTrue(np.array_equal(a.filled, b.filled))
        acc = terrain.accumulate(a, np.ones(z.shape))
        outlets = a.unpad(a.receiver) == terrain.OUTLET
        self.assertEqual(acc[outlets].sum(), z.size)                      # noisy terrain with pits: still a mass balance
        self.assertTrue((terrain.sink_depth(z, a) >= 0).all())


# ---- the run ---------------------------------------------------------------------------------------------------------

class RunTests(Tmp):
    def _run(self, out="out", **kw):
        if not hasattr(self, "fx"):
            self.fx = F.derived_root(self.tmp / "derived")
        return pipeline.run(self.fx["root"], self.tmp / out, **kw)

    def _county_box(self):
        """The county: the SOUTHERN half of the grid (rows 20..39). Its catchment — the extent — starts at row 2."""
        fx = self.fx
        g = ogr.CreateGeometryFromJson(json.dumps(F.wgs84_box(F.X0, F.Y0 - ROWS * 30.0, F.X0 + COLS * 30.0, F.Y0 - 20 * 30.0)))
        return {fx["county"]: g}

    def test_two_runs_on_the_same_inputs_are_byte_identical(self):
        rb = F.rainfall_bundle(self.tmp / "rain")
        a = self._run("a", rainfall_bundle=rb, rainfall_root=self.tmp / "rain")
        b = self._run("b", rainfall_bundle=rb, rainfall_root=self.tmp / "rain")
        self.assertEqual((a["run_id"], a["manifest_sha256"], a["bundle_sha256"]), (b["run_id"], b["manifest_sha256"], b["bundle_sha256"]))
        da, db = Path(a["directory"]), Path(b["directory"])
        names = sorted(p.relative_to(da).as_posix() for p in da.rglob("*") if p.is_file() and p.name != "run-log.json")
        self.assertEqual(names, sorted(p.relative_to(db).as_posix() for p in db.rglob("*") if p.is_file() and p.name != "run-log.json"))
        self.assertEqual(len([n for n in names if n.endswith(".tif")]), 5)
        for n in names:
            self.assertTrue(filecmp.cmp(da / n, db / n, shallow=False), n)
        # a third run into the SAME root reproduces the directory and replaces nothing
        before = {n: (da / n).stat().st_mtime_ns for n in names}
        c = self._run("a", rainfall_bundle=rb, rainfall_root=self.tmp / "rain")
        self.assertTrue(c["status"].startswith("reproduced"))
        self.assertEqual(before, {n: (da / n).stat().st_mtime_ns for n in names})
        self.assertTrue(pipeline.verify(da)["ok"])

    def test_the_run_id_is_bound_to_inputs_and_parameters(self):
        a = self._run("a")
        fx2 = F.derived_root(self.tmp / "derived2", z=F.tilted(ROWS, COLS, VALLEY, drop_m=2.0))
        b = pipeline.run(fx2["root"], self.tmp / "b")
        self.assertNotEqual(a["run_id"], b["run_id"])
        self.assertRegex(a["run_id"], r"^m8f-[0-9a-f]{20}$")

    def test_outputs_keep_the_grid_crs_units_and_nodata_of_the_contract(self):
        out = self._run(rainfall_bundle=F.rainfall_bundle(self.tmp / "rain"), rainfall_root=self.tmp / "rain")
        bundle = json.loads(Path(out["bundle"]).read_text())
        dem_ds, _, _ = _read(self.fx["dem"])
        for p in bundle["products"]:
            ds, b, arr = _read(Path(out["directory"]) / p["path"])
            srs = osr.SpatialReference(wkt=ds.GetProjection())
            srs.AutoIdentifyEPSG()
            self.assertEqual(srs.GetAuthorityCode(None), "32737")
            self.assertEqual(ds.GetGeoTransform(), dem_ds.GetGeoTransform(), p["layer"])          # exactly the surface model's grid
            self.assertEqual((ds.RasterXSize, ds.RasterYSize), (COLS, ROWS))
            self.assertEqual(gdal.GetDataTypeName(b.DataType), "Float32")
            self.assertEqual(b.GetNoDataValue(), -9999.0)
            self.assertEqual(b.GetUnitType(), spec.LAYERS[p["layer"]]["units"])
            self.assertEqual(ds.GetMetadata("IMAGE_STRUCTURE").get("LAYOUT"), "COG")
            self.assertEqual((p["crs"], p["nodata"], p["units"], p["resolution_m"]), ("EPSG:32737", -9999.0, b.GetUnitType(), 30.0))
            # outside the processing extent (a 2-cell margin here): NoData — never 0
            margin = np.ones(arr.shape, bool)
            margin[2:-2, 2:-2] = False
            self.assertTrue((arr[margin] == -9999.0).all(), p["layer"])
            self.assertTrue(np.isfinite(arr).all())
            self.assertIn("REGIONAL SCREENING", ds.GetMetadataItem("PE_PRODUCT_CLASS"))
            self.assertEqual(ds.GetMetadataItem("PE_RETURN_PERIOD"), "not established")
            self.assertEqual(ds.GetMetadataItem("PE_VALIDATION"), "NOT VERIFIED")
            self.assertEqual(ds.GetMetadataItem("PE_RUN_ID"), out["run_id"])
            self.assertEqual(p["stats"]["valid_cells"], int((arr != -9999.0).sum()))

    def test_values_on_the_fixture_are_the_hand_computed_ones(self):
        out = self._run(rainfall_bundle=F.rainfall_bundle(self.tmp / "rain", months=("2020-04",), value_mm={"2020-04": 200.0}),
                        rainfall_root=self.tmp / "rain")
        d = Path(out["directory"]) / "nairobi"
        _, _, area = _read(d / "flood_terrain_upstream_area_nairobi_epsg32737_30m.tif")
        _, _, vol = _read(d / "flood_rainfall_upstream_volume_tamsat_v3_1_nairobi_epsg32737_30m.tif")
        _, _, hand = _read(d / "flood_terrain_hand_nairobi_epsg32737_30m.tif")
        _, _, sink = _read(d / "flood_terrain_sink_depth_nairobi_epsg32737_30m.tif")
        _, _, twi = _read(d / "flood_terrain_twi_nairobi_epsg32737_30m.tif")
        # the domain is rows 2..37, columns 2..27; its edge cells are outlets
        self.assertAlmostEqual(float(area[20, 20]), (20 - 2) * CELL_KM2, places=9)
        self.assertAlmostEqual(float(area[36, VALLEY]), 3 * (36 - 2) * CELL_KM2, places=7)
        # 200 mm on every cell: volume = upstream cells × 900 m² × 0.2 m
        self.assertAlmostEqual(float(vol[20, 20]), 18 * 900 * 0.2, places=2)
        self.assertAlmostEqual(float(vol[36, VALLEY]), 102 * 900 * 0.2, places=1)
        # nothing reaches the 1 km² drainage threshold on this small grid: HAND has NO value anywhere — not 0
        self.assertTrue((hand == -9999.0).all())
        self.assertTrue((sink[2:-2, 2:-2] == 0).all())
        slope = math.degrees(math.atan(1.0 / 30.0))
        self.assertAlmostEqual(float(twi[20, 20]), math.log(18 * 900 / 30.0 / math.tan(math.radians(slope))), places=4)

    def test_the_upstream_catchment_is_used_and_the_county_boundary_never_clips(self):
        """The county is the southern half; its catchment starts far north of it. The contributing area inside the
        county must include the cells north of the county boundary."""
        self.fx = F.derived_root(self.tmp / "derived")
        out = pipeline.run(self.fx["root"], self.tmp / "out", county_boundaries=self._county_box())
        rec = out["counties"]["Nairobi"]
        self.assertIs(rec["clipped_at_county_boundary"], False)
        ctx = rec["upstream_context"]
        self.assertEqual(ctx["county_cells"], 18 * 26)                                    # rows 20..37 × columns 2..27
        self.assertEqual(ctx["domain_cells_outside_county"], 18 * 26)                     # rows 2..19
        self.assertGreater(ctx["county_cells_receiving_flow_from_outside_county"], 0)
        # channel at the county's southern outlet (row 37): upstream OUTSIDE the county = rows 3..19 of the channel and
        # its two neighbours = 51 cells; in total 1 + 3 × 34 = 103 cells
        self.assertAlmostEqual(ctx["largest_upstream_area_outside_county_km2"], 51 * CELL_KM2, places=9)
        self.assertAlmostEqual(ctx["largest_upstream_area_in_county_km2"], 103 * CELL_KM2, places=7)
        _, _, area = _read(Path(out["directory"]) / "nairobi" / "flood_terrain_upstream_area_nairobi_epsg32737_30m.tif")
        self.assertAlmostEqual(float(area[36, VALLEY]), 102 * CELL_KM2, places=7)
        # what a county-clipped computation WOULD give (extent = the county only): a smaller, wrong area at the same cell
        fx2 = F.derived_root(self.tmp / "clipped")
        dem, slope = pipeline.read_grid(fx2["dem"], "metre"), pipeline.read_grid(fx2["slope"], "degree")
        g = self._county_box()["Nairobi"].Clone()
        g.Transform(osr.CoordinateTransformation(F.srs(4326), F.srs(F.EPSG)))
        clipped = pipeline.compute_county(dem, slope, g)["layers"]["flood_terrain_upstream_area"]
        self.assertLess(float(clipped[36, VALLEY]), float(area[36, VALLEY]) / 2)
        for p in json.loads(Path(out["bundle"]).read_text())["products"]:
            self.assertIs(p["extent"]["clipped_at_county_boundary"], False)
            self.assertIn("upstream catchments", p["extent"]["kind"])

    def test_every_product_carries_the_complete_scenario_contract(self):
        out = self._run(rainfall_bundle=F.rainfall_bundle(self.tmp / "rain", providers=("tamsat", "imerg")),
                        rainfall_root=self.tmp / "rain")
        products = json.loads(Path(out["bundle"]).read_text())["products"]
        self.assertEqual(len(products), 6)
        complete = 0
        for p in products:
            s = p["scenario"]
            ok = (bool(s.get("id")) and bool(s.get("description")) and len(p["scenario_date"]) == 2
                  and p["scenario_date"][0] < p["scenario_date"][1] and p["return_period"] == "not established"
                  and p["return_period_basis"] is None and p["validation"]["status"] == "NOT VERIFIED"
                  and p["validation"]["csi"] is None and p["validation"]["evidence_class"] == "none"
                  and "hits / (hits + misses + false alarms)" in p["validation"]["method"]
                  and p["product_class"] == "regional_screening" and p["resolution_label"] == "regional"
                  and p["coverage_state"] == "processed_awaiting_qc"
                  and p["statements"] == {"validated_hydraulic_model": False, "site_level_depth": False, "authoritative_warning": False}
                  and p["model"] == {"id": MODEL_ID, "version": MODEL_VERSION} and p["run_id"] == out["run_id"]
                  and len(p["limitations"]) >= 5 and bool(p["inputs"]) and len(p["sha256"]) == 64)
            complete += ok
            text = " ".join(p["limitations"])
            for phrase in ("not a validated hydraulic model", "not a site-level water depth", "not an authoritative flood warning",
                           "return period: not established", "NOT VERIFIED", "Digital SURFACE Model"):
                self.assertIn(phrase, text)
        self.assertEqual(complete, len(products))                         # 100 % (05 §6.7)
        terrain_p = [p for p in products if p["layer"].startswith("flood_terrain")]
        self.assertTrue(all(p["scenario"]["id"] == "static-terrain-no-rainfall" and p["scenario_date"] == ["2011-01-01", "2016-01-01"]
                            for p in terrain_p))
        stac = Path(out["directory"]) / "stac"
        items = [json.loads(p.read_text()) for p in sorted(stac.glob("flood_*/*.json")) if p.name != "collection.json"]
        self.assertEqual(len(items), len(products))
        by_path = {p["path"]: p for p in products}
        for it in items:
            p = by_path[it["assets"]["data"]["href"].replace("../../", "")]
            self.assertEqual(it["assets"]["data"]["file:checksum"], "1220" + p["sha256"])
            self.assertEqual(it["properties"]["proj:epsg"], 32737)
            self.assertEqual(it["properties"]["pe:return_period"], "not established")
            self.assertEqual(it["properties"]["pe:validation"]["status"], "NOT VERIFIED")
            self.assertEqual(it["properties"]["pe:resolution_label"], "regional")
            self.assertTrue(it["properties"]["start_datetime"] < it["properties"]["end_datetime"])
            self.assertEqual(it["assets"]["data"]["raster:bands"][0]["nodata"], -9999.0)

    def test_a_grid_of_30_m_or_coarser_is_regional(self):
        self.assertEqual([pipeline.resolution_label(r) for r in (2.0, 10.0, 29.99, 30.0, 90.0)],
                         ["local", "local", "local", "regional", "regional"])

    def test_rainfall_providers_are_separate_products_never_blended_or_substituted(self):
        rb = F.rainfall_bundle(self.tmp / "rain", providers=("tamsat", "imerg"), months=("2020-03", "2020-04"),
                               value_mm={"2020-03": 60.0, "2020-04": 200.0})
        # IMERG values in the fixture are 60 / 200 mm/hr × hours of the month: wildly different from TAMSAT on purpose
        out = self._run(rainfall_bundle=rb, rainfall_root=self.tmp / "rain")
        products = {p["layer"]: p for p in json.loads(Path(out["bundle"]).read_text())["products"]}
        t, i = products["flood_rainfall_upstream_volume_tamsat_v3_1"], products["flood_rainfall_upstream_volume_imerg_v07b"]
        self.assertEqual((t["scenario"]["rainfall_source_id"], i["scenario"]["rainfall_source_id"]), ("rain.tamsat_v3_1", "rain.gpm_imerg_v07b"))
        self.assertEqual(t["scenario"]["id"], "tamsat_v3_1-monthly-2020-04")              # the wetter of the two acquired months
        self.assertEqual(t["scenario_date"], ["2020-04-01", "2020-05-01"])
        self.assertIn("acquired for 2020 only", " ".join(t["limitations"]))
        self.assertIn("never blended", " ".join(t["limitations"]))
        self.assertEqual([x for x in t["inputs"] if x.startswith("rainfall:")], ["rainfall:processed/tamsat_v3_1_monthly/tamsat.2020-04.tif"])
        self.assertEqual([x for x in i["inputs"] if x.startswith("rainfall:")], ["rainfall:processed/imerg_v07b_monthly/imerg.2020-04.tif"])
        d = Path(out["directory"]) / "nairobi"
        _, _, vt = _read(d / "flood_rainfall_upstream_volume_tamsat_v3_1_nairobi_epsg32737_30m.tif")
        _, _, vi = _read(d / "flood_rainfall_upstream_volume_imerg_v07b_nairobi_epsg32737_30m.tif")
        self.assertAlmostEqual(float(vt[20, 20]), 18 * 900 * 0.2, places=2)               # TAMSAT: mm as given
        self.assertAlmostEqual(float(vi[20, 20]) / (18 * 900 * 200.0 * 720 / 1000.0), 1.0, places=5)   # IMERG: mm/hr × 720 h (April)
        self.assertEqual(out["not_produced"], [])

    def test_a_provider_that_is_absent_or_unvalidated_gives_no_product_and_the_run_says_so(self):
        out = self._run("none")
        self.assertEqual(sorted(n["layer"] for n in out["not_produced"]),
                         ["flood_rainfall_upstream_volume_imerg_v07b", "flood_rainfall_upstream_volume_tamsat_v3_1"])
        self.assertEqual(out["products"], 4)
        out = self._run("tamsat-only", rainfall_bundle=F.rainfall_bundle(self.tmp / "r1"), rainfall_root=self.tmp / "r1")
        self.assertEqual([n["layer"] for n in out["not_produced"]], ["flood_rainfall_upstream_volume_imerg_v07b"])
        self.assertIn("not acquired", out["not_produced"][0]["reason"])
        out = self._run("failed-gate", rainfall_bundle=F.rainfall_bundle(self.tmp / "r2", gate="FAIL"), rainfall_root=self.tmp / "r2")
        self.assertEqual(out["products"], 4)                              # an unvalidated crop is never read
        layers = [p["layer"] for p in json.loads(Path(out["bundle"]).read_text())["products"]]
        self.assertFalse([x for x in layers if "rainfall" in x])

    def test_rainfall_nodata_makes_the_cells_downstream_nodata(self):
        # every provider cell is NoData: no rainfall value anywhere in the domain
        cells = [(r, c) for r in range(32) for c in range(32)]
        rb = F.rainfall_bundle(self.tmp / "rain", months=("2020-04",), nodata_cells=cells)
        out = self._run(rainfall_bundle=rb, rainfall_root=self.tmp / "rain", rain_month="2020-04")
        p = [x for x in json.loads(Path(out["bundle"]).read_text())["products"] if "rainfall" in x["layer"]][0]
        _, _, v = _read(Path(out["directory"]) / p["path"])
        self.assertTrue((v == -9999.0).all())                             # NoData, not a volume of zero
        self.assertEqual(p["stats"]["valid_cells"], 0)

    def test_inputs_are_recorded_with_their_checksums_and_products_point_at_them(self):
        rb = F.rainfall_bundle(self.tmp / "rain")
        out = self._run(rainfall_bundle=rb, rainfall_root=self.tmp / "rain")
        bundle = json.loads(Path(out["bundle"]).read_text())
        manifest = json.loads((Path(out["directory"]) / "flood-manifest.json").read_text())
        derived = json.loads((self.fx["root"] / "derived-manifest.json").read_text())
        recorded = {i["path"]: i for i in bundle["inputs"]}
        for pid in spec.M3_PRODUCTS.values():
            for rel, f in derived["products"][pid]["files"].items():
                self.assertEqual(recorded[f"m3-derived:{rel}"]["sha256"], f["sha256"])
                self.assertEqual(recorded[f"m3-derived:{rel}"]["product_id"], pid)
        self.assertEqual(recorded["m3-derived:slope/m3_dem_glo30_dsm_nairobi_epsg32737_30m.tif"]["source_id"], "m3.copernicus_dem_glo30")
        self.assertEqual(bundle["m3_derived_manifest_sha256"], F.sha(self.fx["root"] / "derived-manifest.json"))
        self.assertEqual(recorded["rainfall:processed/tamsat_v3_1_monthly/tamsat.2020-04.tif"]["source_id"], "rain.tamsat_v3_1")
        self.assertEqual(recorded[f"rainfall-bundle:{rb.name}"]["sha256"], F.sha(rb))
        for p in bundle["products"]:
            self.assertTrue(set(p["inputs"]) <= set(recorded))
            self.assertEqual(F.sha(Path(out["directory"]) / p["path"]), p["sha256"])
            self.assertEqual(manifest["files"][p["path"]]["sha256"], p["sha256"])
        self.assertEqual(bundle["bundle_sha256"], pipeline.body_sha256(bundle, "bundle_sha256"))
        self.assertEqual(manifest["manifest_sha256"], pipeline.body_sha256(manifest, "manifest_sha256"))
        self.assertEqual(bundle["software"]["gdal"], gdal.__version__)
        self.assertEqual(bundle["parameters"]["drainage_area_km2"], 1.0)
        # a product file changed after the run is detected
        tif = Path(out["directory"]) / bundle["products"][0]["path"]
        tif.write_bytes(tif.read_bytes() + b"x")
        v = pipeline.verify(Path(out["directory"]))
        self.assertFalse(v["ok"])
        self.assertEqual(v["mismatched"], [bundle["products"][0]["path"]])

    def test_the_accepted_inputs_are_never_written(self):
        self.fx = F.derived_root(self.tmp / "derived")
        rb = F.rainfall_bundle(self.tmp / "rain")
        snap = lambda root: {p.relative_to(root).as_posix(): (F.sha(p), p.stat().st_mtime_ns)       # noqa: E731
                             for p in sorted(root.rglob("*")) if p.is_file()}
        before = (snap(self.tmp / "derived"), snap(self.tmp / "rain"))
        pipeline.run(self.fx["root"], self.tmp / "out", rainfall_bundle=rb, rainfall_root=self.tmp / "rain")
        self.assertEqual(before, (snap(self.tmp / "derived"), snap(self.tmp / "rain")))
        for inside in (self.tmp / "derived" / "flood", self.tmp / "derived", self.tmp / "rain" / "x"):
            with self.assertRaisesRegex(pipeline.Refused, "never into an accepted input area"):
                pipeline.run(self.fx["root"], inside, rainfall_bundle=rb, rainfall_root=self.tmp / "rain")
        self.assertEqual(before, (snap(self.tmp / "derived"), snap(self.tmp / "rain")))

    def test_inputs_that_cannot_be_trusted_are_refused(self):
        fx = F.derived_root(self.tmp / "tampered")
        with open(fx["dem"], "ab") as f:
            f.write(b"x")
        with self.assertRaisesRegex(pipeline.Refused, "not the file the derived manifest recorded"):
            pipeline.run(fx["root"], self.tmp / "o1")
        with self.assertRaisesRegex(pipeline.Refused, "not on the surface model's grid"):
            pipeline.run(F.derived_root(self.tmp / "shifted", slope_shift_cells=1)["root"], self.tmp / "o2")
        with self.assertRaisesRegex(pipeline.Refused, "no NoData value"):
            pipeline.run(F.derived_root(self.tmp / "nonodata", dem_nodata=None)["root"], self.tmp / "o3")
        with self.assertRaisesRegex(pipeline.Refused, "CRS is EPSG:32736"):
            pipeline.run(F.derived_root(self.tmp / "crs", dem_epsg=32736)["root"], self.tmp / "o4")
        fx = F.derived_root(self.tmp / "ok")
        doc = json.loads((fx["root"] / "derived-manifest.json").read_text())
        del doc["products"]["m3_slope_dsm_glo30_epsg32737_30m"]
        (fx["root"] / "derived-manifest.json").write_text(json.dumps(doc))
        with self.assertRaisesRegex(pipeline.Refused, "not registered"):
            pipeline.run(fx["root"], self.tmp / "o5")
        fx = F.derived_root(self.tmp / "ok2")
        rb = F.rainfall_bundle(self.tmp / "rain")
        doc = json.loads(rb.read_text())
        doc["layers"]["rainfall_tamsat_v3_1_monthly"]["gate"] = "PASS "
        rb.write_text(json.dumps(doc))
        with self.assertRaisesRegex(pipeline.Refused, "does not match its declared SHA-256"):
            pipeline.run(fx["root"], self.tmp / "o6", rainfall_bundle=rb, rainfall_root=self.tmp / "rain")
        # another product presented under TAMSAT's layer (e.g. a CHIRPS crop) is refused, not used
        rb = F.rainfall_bundle(self.tmp / "rain2", source_override="m3.chirps_v3_mirror")
        with self.assertRaisesRegex(pipeline.Refused, "never substituted"):
            pipeline.run(fx["root"], self.tmp / "o7", rainfall_bundle=rb, rainfall_root=self.tmp / "rain2")
        rb = F.rainfall_bundle(self.tmp / "rain3")
        crop = self.tmp / "rain3" / "processed/tamsat_v3_1_monthly/tamsat.2020-04.tif"
        crop.write_bytes(crop.read_bytes() + b"x")
        with self.assertRaisesRegex(pipeline.Refused, "not the file the validated bundle recorded"):
            pipeline.run(fx["root"], self.tmp / "o8", rainfall_bundle=rb, rainfall_root=self.tmp / "rain3")
        for o in ("o1", "o2", "o3", "o4", "o5", "o6", "o7", "o8"):
            self.assertFalse(list((self.tmp / o).glob("runs/m8f-*")), o)             # nothing was published

    # ---- M8 hardening WP-H9: the CRS of a rainfall crop is read from the crop and verified, never assumed ------------------

    def test_a_rainfall_crop_without_a_crs_or_in_another_crs_is_refused_never_placed_by_assumption(self):
        fx = F.derived_root(self.tmp / "d")
        # the bundle is intact (its hashes match the crops): only the CRS the crop itself declares is wrong
        for name, epsg, msg in (("nocrs", None, "declares no CRS"), ("othercrs", 32737, "CRS is EPSG:32737, not EPSG:4326")):
            for month in (None, "2020-04"):                    # the wettest-month scan and the fixed-month reprojection
                with self.subTest(crop=name, rain_month=month):
                    rb = F.rainfall_bundle(self.tmp / f"rain-{name}-{month}", crop_epsg=epsg)
                    out = self.tmp / f"o-{name}-{month}"
                    with self.assertRaisesRegex(pipeline.Refused, msg):
                        pipeline.run(fx["root"], out, rainfall_bundle=rb, rainfall_root=self.tmp / f"rain-{name}-{month}",
                                     **({"rain_month": month} if month else {}))
                    self.assertFalse(list(out.glob("runs/m8f-*")))                         # nothing was published

    def test_open_rain_and_the_two_readers_verify_the_declared_crs(self):
        arr = np.full((20, 20), 5.0, dtype=np.float32)
        gt = (36.0, 0.05, 0.0, -0.6, 0.0, -0.05)
        ok = F.raster(self.tmp / "ok.tif", arr, gt, epsg=4326, unit="mm")
        missing = F.raster(self.tmp / "missing.tif", arr, gt, epsg=None, unit="mm")
        other = F.raster(self.tmp / "other.tif", arr, gt, epsg=32737, unit="mm")
        extent = ogr.CreateGeometryFromJson(json.dumps({"type": "Polygon", "coordinates": [[[36.2, -0.8], [36.6, -0.8], [36.6, -1.2],
                                                                                           [36.2, -1.2], [36.2, -0.8]]]}))
        grid = {"gt": (F.X0, 30.0, 0.0, F.Y0, 0.0, -30.0), "size": (COLS, ROWS), "wkt": F.srs(spec.EPSG).ExportToWkt()}
        # valid, matching CRS: the extent is laid on the crop as is; valid, DIFFERENT target CRS: an explicit reprojection
        self.assertEqual(pipeline.extent_mean_rain(ok, extent), 5.0)
        on = pipeline.rain_on_grid(ok, grid)
        self.assertEqual((on.shape, float(np.nanmin(on)), int(np.isnan(on).sum())), ((ROWS, COLS), 5.0, 0))
        for path, msg in ((missing, "declares no CRS"), (other, "not EPSG:4326")):
            for call in (lambda p: pipeline.open_rain(p), lambda p: pipeline.extent_mean_rain(p, extent),
                         lambda p: pipeline.rain_on_grid(p, grid)):
                with self.assertRaisesRegex(pipeline.Refused, msg):
                    call(path)

    def test_command_line(self):
        fx = F.derived_root(self.tmp / "derived")
        buf, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            rc = cli.main(["run", "--derived-root", str(fx["root"]), "--out", str(self.tmp / "out")])
        self.assertEqual(rc, 0)
        run_dir = json.loads(buf.getvalue())["directory"]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(cli.main(["verify", run_dir]), 0)
        with open(fx["dem"], "ab") as f:
            f.write(b"x")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["run", "--derived-root", str(fx["root"]), "--out", str(self.tmp / "out2")]), 1)
        self.assertIn("REFUSED", err.getvalue())


# ---- CSI and the validation harness ----------------------------------------------------------------------------------

class CsiTests(Tmp):
    GT = (F.X0, 30.0, 0.0, F.Y0, 0.0, -30.0)

    def test_csi_hand_computed(self):
        pred = np.array([[1, 1, 1, 0], [1, 1, 0, 0], [0, 0, 0, 0]], bool)
        obs = np.array([[1, 1, 0, 0], [1, 0, 0, 1], [0, 0, 0, 0]], bool)
        c = validation.contingency(pred, obs)
        self.assertEqual((c["hits"], c["misses"], c["false_alarms"], c["correct_negatives"]), (3, 1, 2, 6))
        self.assertEqual(validation.csi(3, 1, 2), 0.5)
        self.assertEqual(validation.csi(7, 0, 0), 1.0)                    # perfect
        self.assertEqual(validation.csi(0, 4, 5), 0.0)                    # no overlap
        self.assertAlmostEqual(validation.csi(1, 1, 1), 1 / 3)
        self.assertEqual(validation.csi(5, 5, 0), 0.5)                    # only misses count against it too
        self.assertEqual(validation.csi(5, 0, 5), 0.5)
        # correct negatives never enter the index
        big = np.zeros((100, 100), bool)
        self.assertEqual(validation.contingency(big, big)["correct_negatives"], 10000)

    def test_no_event_is_undefined_never_one_or_zero(self):
        self.assertIsNone(validation.csi(0, 0, 0))
        z = np.zeros((4, 4), bool)
        c = validation.contingency(z, z)
        self.assertIsNone(validation.csi(c["hits"], c["misses"], c["false_alarms"]))
        with self.assertRaises(ValueError):
            validation.csi(-1, 0, 0)

    def test_cells_without_a_value_in_either_raster_are_excluded_and_counted(self):
        pred = np.array([[1, 1, 0, 0]], bool)
        obs = np.array([[1, 0, 1, 0]], bool)
        valid = np.array([[1, 0, 1, 1]], bool)
        c = validation.contingency(pred, obs, valid)
        self.assertEqual((c["hits"], c["misses"], c["false_alarms"], c["correct_negatives"], c["compared_cells"], c["excluded_cells"]),
                         (1, 1, 0, 1, 3, 1))
        with self.assertRaises(validation.GridMismatch):
            validation.contingency(pred, obs[:, :3])

    def _pair(self, pred, obs, *, obs_gt=None, obs_epsg=F.EPSG, obs_nodata=255):
        p = F.raster(self.tmp / "pred.tif", pred.astype(np.float32), self.GT)
        o = F.raster(self.tmp / "obs.tif", obs.astype(np.uint8), obs_gt or self.GT, epsg=obs_epsg, nodata=obs_nodata, dtype=gdal.GDT_Byte)
        return p, o

    def test_score_files_applies_the_rule_and_respects_nodata(self):
        hand = np.array([[0.5, 1.0, 4.0, 9.0], [2.0, -9999.0, 6.0, 1.5], [8.0, 8.0, 8.0, 8.0]])
        obs = np.array([[1, 1, 1, 0], [0, 1, 0, 255], [0, 0, 0, 0]])
        p, o = self._pair(hand, obs)
        s = validation.score_files(p, o, rule={"op": "<=", "value": 2.0})
        # flooded where HAND ≤ 2: (0,0) (0,1) (1,0) [(1,3) has no observation, (1,1) no prediction]
        self.assertEqual((s["hits"], s["misses"], s["false_alarms"], s["correct_negatives"]), (2, 1, 1, 6))
        self.assertEqual(s["csi"], 0.5)
        self.assertEqual((s["excluded_cells"], s["excluded"]), (2, {"prediction_nodata": 1, "observed_nodata": 1}))
        self.assertEqual(s["rule"], {"op": "<=", "value": 2.0})
        self.assertEqual(s["predicted"]["sha256"], F.sha(p))
        with self.assertRaises(ValueError):
            validation.score_files(p, o, rule={"op": "<", "value": 2.0})

    def test_misaligned_grids_are_refused_never_resampled_silently(self):
        a = np.zeros((6, 6))
        p, _ = self._pair(a, a)
        for name, kw in (("shifted origin", {"obs_gt": (F.X0 + 15.0, 30.0, 0.0, F.Y0, 0.0, -30.0)}),
                         ("other cell size", {"obs_gt": (F.X0, 10.0, 0.0, F.Y0, 0.0, -10.0)}),
                         ("other CRS", {"obs_epsg": 32736}), ("no CRS", {"obs_epsg": None})):
            _, o = self._pair(a, a, **kw)
            with self.assertRaises(validation.GridMismatch, msg=name) as ctx:
                validation.score_files(p, o, rule={"op": "<=", "value": 1})
            self.assertIn("refused", str(ctx.exception))
        o = F.raster(self.tmp / "small.tif", np.zeros((5, 6), np.uint8), self.GT, nodata=255, dtype=gdal.GDT_Byte)
        with self.assertRaisesRegex(validation.GridMismatch, "size differs"):
            validation.score_files(p, o, rule={"op": "<=", "value": 1})

    def test_an_explicit_alignment_is_recorded(self):
        pred = np.full((6, 6), 9.0)
        pred[:, :3] = 1.0
        p = F.raster(self.tmp / "pred.tif", pred.astype(np.float32), self.GT)
        fine = np.zeros((18, 18), np.uint8)                               # the same area at 10 m: flooded in its western half
        fine[:, :9] = 1
        o = F.raster(self.tmp / "obs10.tif", fine, (F.X0, 10.0, 0.0, F.Y0, 0.0, -10.0), nodata=255, dtype=gdal.GDT_Byte)
        with self.assertRaises(validation.GridMismatch):
            validation.score_files(p, o, rule={"op": "<=", "value": 2})
        rec = validation.to_grid(o, p, self.tmp / "obs30.tif")
        self.assertIn("nearest neighbour", rec["method"])
        self.assertEqual(rec["source_sha256"], F.sha(o))
        s = validation.score_files(p, self.tmp / "obs30.tif", rule={"op": "<=", "value": 2})
        self.assertEqual((s["hits"], s["misses"], s["false_alarms"], s["csi"]), (18, 0, 0, 1.0))

    def _scored(self, csi_one=True):
        pred = np.full((6, 6), 9.0)
        pred[:, :3] = 1.0
        obs = np.zeros((6, 6))
        obs[:, :3 if csi_one else 1] = 1
        p, o = self._pair(pred, obs)
        return validation.score_files(p, o, rule={"op": "<=", "value": 2}), p, o

    def test_a_synthetic_fixture_is_never_validation_whatever_it_scores(self):
        s, _, _ = self._scored()
        self.assertEqual(s["csi"], 1.0)
        rec = validation.record(s, evidence_class="synthetic_fixture")
        self.assertEqual((rec["acceptance"], rec["real_world_validation"], rec["evidence_class"]),
                         ("NOT VERIFIED", False, "synthetic_fixture"))
        self.assertIn("SYNTHETIC", rec["statement"])
        self.assertNotIn("observed_source", rec)
        with self.assertRaises(validation.EvidenceRefused):
            validation.record(s, evidence_class="model_output")

    SRC = {"source_id": "example.event", "event": "documented event", "event_date": "2020-05-01",
           "mapping_method": "independent mapping", "licence": "stated licence", "authorisation": "recorded authorisation"}

    @staticmethod
    def _bundle(pred, **over):
        """A minimal SYNTHETIC run bundle whose one product is the scored prediction (terrain HAND)."""
        return {"run_id": "m8f-test", "bundle_sha256": "b" * 64, "model": {"id": MODEL_ID, "version": MODEL_VERSION},
                "inputs": [{"path": "dem", "sha256": "a" * 64}], "files": {"pred.tif": {"sha256": F.sha(pred)}},
                "products": [{"layer": "flood_terrain_hand", "county_iso": "KE-30", "scenario": {"id": "terrain"},
                              "path": "pred.tif", "sha256": F.sha(pred)}], **over}

    def _approvals_file(self, *entries, raw=None):
        """TEST FIXTURE ONLY — a temporary stand-in for dev/flood/owner-approvals.json, swapped in by patching the
        module constant (there is no public way to supply approvals). Never policy: nothing here is an Owner decision."""
        path = self.tmp / f"TEST-ONLY-owner-approvals-{len(list(self.tmp.glob('TEST-ONLY-*')))}.json"
        path.write_text(raw if raw is not None else json.dumps({"format": validation.APPROVALS_FORMAT, "approvals": list(entries)}))
        return mock.patch.object(validation, "OWNER_APPROVALS", path)

    T_OK = {"id": "TEST-ONLY-threshold", "decision": "APPROVED", "kind": "csi_threshold", "metric": "csi", "threshold": 0.6,
            "approved_by": "TEST FIXTURE (not the Project Owner)", "date": "2020-01-01", "reference": "TEST-ONLY"}
    R_OK = {"id": "TEST-ONLY-rule", "decision": "APPROVED", "kind": "binary_extent_rule", "layer": "flood_terrain_hand",
            "op": "<=", "value": 2, "approved_by": "TEST FIXTURE (not the Project Owner)", "date": "2020-01-01",
            "reference": "TEST-ONLY"}

    def test_the_shipped_owner_approvals_file_is_empty(self):
        """Nothing is approved: the file the repository ships lists no approval, so no real comparison is formal."""
        shipped = Path(validation.__file__).resolve().parent / "owner-approvals.json"
        self.assertEqual(validation.OWNER_APPROVALS, shipped)
        doc = json.loads(shipped.read_text())
        self.assertEqual((doc["format"], doc["approvals"]), (validation.APPROVALS_FORMAT, []))
        self.assertEqual(sorted(doc), ["approvals", "description", "format"])
        a = validation.load_owner_approvals()
        self.assertEqual((a["csi_threshold"], a["binary_extent_rule"], a["path"]), ([], [], "dev/flood/owner-approvals.json"))
        self.assertEqual(validation.PROVISIONAL_CSI_THRESHOLD, 0.5)
        self.assertFalse(hasattr(validation, "CSI_THRESHOLD"))            # the provisional value is not an acceptance threshold

    def test_real_validation_needs_an_independent_authorised_observation(self):
        s, p, o = self._scored()
        src, bundle = self.SRC, self._bundle(p)
        with self.assertRaisesRegex(validation.EvidenceRefused, "must record"):
            validation.record(s, evidence_class="independent_real", run_bundle=bundle)
        with self.assertRaisesRegex(validation.EvidenceRefused, r"\['licence'\]"):
            validation.record(s, evidence_class="independent_real", observed_source={**src, "licence": " "}, run_bundle=bundle)
        with self.assertRaisesRegex(validation.EvidenceRefused, "independence cannot be checked"):
            validation.record(s, evidence_class="independent_real", observed_source=src)
        # the observation is one of the run's inputs (calibration / construction data) or one of its products: refused
        for own in ({**bundle, "inputs": [{"path": "obs", "sha256": F.sha(o)}]},
                    {**bundle, "files": {"pred.tif": {"sha256": F.sha(p)}, "other.tif": {"sha256": F.sha(o)}}}):
            with self.assertRaisesRegex(validation.EvidenceRefused, "not validated against itself"):
                validation.record(s, evidence_class="independent_real", observed_source=src, run_bundle=own)
        # the exact product: the prediction must be ONE product of the named run — a file of the run is not enough
        for other in ({**bundle, "files": {}}, {**bundle, "products": []},
                      {**bundle, "products": bundle["products"] * 2},
                      {**bundle, "products": [{**bundle["products"][0], "sha256": "c" * 64}]}):
            with self.assertRaisesRegex(validation.EvidenceRefused, "not a product of the named run"):
                validation.record(s, evidence_class="independent_real", observed_source=src, run_bundle=other)
        # the model scored against its own output
        s_self = validation.score_files(p, p, rule={"op": "<=", "value": 2}, observed_flooded_value=1.0)
        with self.assertRaisesRegex(validation.EvidenceRefused, "not validated against itself"):
            validation.record(s_self, evidence_class="independent_real", observed_source=src, run_bundle=bundle)
        # no flooded cell in either raster: nothing was measured — even under (test-only) approvals
        z = np.full((6, 6), 9.0)
        pz, oz = self._pair(z, np.zeros((6, 6)))
        none = validation.score_files(pz, oz, rule={"op": "<=", "value": 2})
        with self._approvals_file(self.T_OK, self.R_OK):
            rec = validation.record(none, evidence_class="independent_real", observed_source=src, run_bundle=self._bundle(pz))
        self.assertEqual((none["csi"], rec["acceptance"], rec["real_world_validation"]), (None, "NOT VERIFIED", False))
        self.assertNotIn("result_class", rec)

    def test_a_real_comparison_without_both_owner_approvals_is_exploratory_never_an_acceptance(self):
        """M8 closure: with the shipped (empty) approvals file, a real comparison is EXPLORATORY — whatever it scores."""
        s, p, o = self._scored()
        for score, pred in ((s, p), self._scored(csi_one=False)[:2]):
            rec = validation.record(score, evidence_class="independent_real", observed_source=self.SRC, run_bundle=self._bundle(pred))
            self.assertEqual((rec["acceptance"], rec["real_world_validation"], rec["result_class"], rec["threshold"]),
                             ("NOT VERIFIED", False, "exploratory", None))
            self.assertIn("EXPLORATORY", rec["statement"])
            self.assertIn("PROVISIONAL", rec["threshold_status"])                     # 0.5 is named, and not applied
            self.assertNotIn("approvals", rec)
            self.assertEqual(len(rec["missing_approvals"]), 2)
            self.assertEqual(rec["score"]["csi"], score["csi"])                       # the number is reported, not hidden
            self.assertEqual(rec["rule"], {"layer": "flood_terrain_hand", "op": "<=", "value": 2})
            self.assertEqual((rec["product"]["sha256"], rec["run"]["run_id"], rec["run"]["bundle_sha256"]),
                             (F.sha(pred), "m8f-test", "b" * 64))
            self.assertEqual(rec["record_sha256"], validation.record_sha256(rec))
        # ONE approval is not enough: an unapproved threshold, or an unapproved rule, leaves the result exploratory
        for entries, lacking in (((self.R_OK,), "csi_threshold"), ((self.T_OK,), "binary_extent_rule")):
            with self._approvals_file(*entries):
                rec = validation.record(s, evidence_class="independent_real", observed_source=self.SRC, run_bundle=self._bundle(p))
            self.assertEqual((rec["acceptance"], rec["result_class"], rec["threshold"]), ("NOT VERIFIED", "exploratory", None))
            self.assertEqual(len(rec["missing_approvals"]), 1)
            self.assertTrue(rec["missing_approvals"][0].startswith(lacking))
        # an approval of ANOTHER rule (value, operator, layer) does not approve the rule that was scored; an entry that
        # is incomplete, not APPROVED or of another metric is not an approval; two thresholds are ambiguous
        for entries in ((self.T_OK, {**self.R_OK, "value": 3}), (self.T_OK, {**self.R_OK, "op": ">="}),
                        (self.T_OK, {**self.R_OK, "layer": "flood_terrain_twi"}), (self.T_OK, {**self.R_OK, "value": True}),
                        (self.T_OK, {**self.R_OK, "decision": "PROPOSED"}), (self.T_OK, {**self.R_OK, "approved_by": " "}),
                        (self.T_OK, {k: v for k, v in self.R_OK.items() if k != "reference"}),
                        ({**self.T_OK, "metric": "f1"}, self.R_OK), ({**self.T_OK, "threshold": 0}, self.R_OK),
                        ({**self.T_OK, "threshold": "0.5"}, self.R_OK), ({**self.T_OK, "date": ""}, self.R_OK),
                        (self.T_OK, {**self.T_OK, "id": "TEST-ONLY-second", "threshold": 0.4}, self.R_OK),
                        ("approved", ["x"], None)):
            with self.subTest(entries=str(entries)[-80:]), self._approvals_file(*entries):
                rec = validation.record(s, evidence_class="independent_real", observed_source=self.SRC, run_bundle=self._bundle(p))
                self.assertEqual((rec["acceptance"], rec["real_world_validation"], rec["result_class"]),
                                 ("NOT VERIFIED", False, "exploratory"))
        # an approvals file that cannot be read is refused — never read as "nothing to check" nor as an approval
        for raw in ("{not json", json.dumps({"format": "something-else/1", "approvals": [self.T_OK, self.R_OK]}),
                    json.dumps([self.T_OK, self.R_OK]), json.dumps({"format": validation.APPROVALS_FORMAT, "approvals": "all"})):
            with self._approvals_file(raw=raw), self.assertRaisesRegex(validation.EvidenceRefused, "Owner approvals file"):
                validation.record(s, evidence_class="independent_real", observed_source=self.SRC, run_bundle=self._bundle(p))

    def test_nothing_a_caller_supplies_makes_a_result_formal(self):
        """The self-asserted approval path is gone: no argument, no option, no environment variable is an approval."""
        import inspect
        s, p, o = self._scored()
        self.assertEqual(sorted(inspect.signature(validation.record).parameters),
                         ["evidence_class", "observed_source", "run_bundle", "score"])
        fake = {"decision_id": "OD-99 (invented)", "approved_by": "Project Owner", "approved_on": "2026-12-07",
                "rule": {"op": "<=", "value": 2}}
        for kw in ({"rule_approval": fake}, {"threshold": 0.5}, {"approvals": [self.T_OK, self.R_OK]}):
            with self.assertRaises(TypeError):
                validation.record(s, evidence_class="independent_real", observed_source=self.SRC, run_bundle=self._bundle(p), **kw)
        # approval-looking content inside the caller's inputs is carried nowhere and changes nothing
        rec = validation.record({**s, "rule_approval": fake, "threshold": 0.5}, evidence_class="independent_real",
                                observed_source={**self.SRC, "rule_approval": fake, "approved_by": "Project Owner"},
                                run_bundle={**self._bundle(p), "rule_approval": fake, "approvals": [self.T_OK, self.R_OK]})
        self.assertEqual((rec["acceptance"], rec["real_world_validation"], rec["result_class"], rec["threshold"]),
                         ("NOT VERIFIED", False, "exploratory", None))
        self.assertEqual(sorted(rec["observed_source"]), sorted(self.SRC))
        # the command line: the old option is not an option any more, and none replaces it
        (self.tmp / "src.json").write_text(json.dumps(self.SRC))
        (self.tmp / "bundle.json").write_text(json.dumps(self._bundle(p)))
        (self.tmp / "approval.json").write_text(json.dumps(fake))
        base = ["csi", "--predicted", str(p), "--observed", str(o), "--op", "<=", "--value", "2", "--evidence", "independent_real",
                "--observed-source", str(self.tmp / "src.json"), "--run-bundle", str(self.tmp / "bundle.json")]
        for extra in (["--rule-approval", str(self.tmp / "approval.json")], ["--threshold", "0.5"],
                      ["--approvals", str(self.tmp / "approval.json")], ["--owner-approvals", str(self.tmp / "approval.json")]):
            with self.subTest(extra=extra[0]), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exit_:
                cli.main(base + extra)
            self.assertEqual(exit_.exception.code, 2)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), mock.patch.dict("os.environ", {"PE_FLOOD_OWNER_APPROVALS": str(self.tmp / "approval.json"),
                                                                             "PE_M3_OWNER_DECISIONS": str(self.tmp / "approval.json")}):
            rc = cli.main(base)
        rec = json.loads(buf.getvalue())
        self.assertEqual((rc, rec["acceptance"], rec["result_class"], rec["score"]["csi"]), (0, "NOT VERIFIED", "exploratory", 1.0))
        # a synthetic fixture is never validation, approvals or not
        with self._approvals_file(self.T_OK, self.R_OK):
            rec = validation.record(s, evidence_class="synthetic_fixture")
        self.assertEqual((rec["acceptance"], rec["real_world_validation"], rec["threshold"]), ("NOT VERIFIED", False, None))
        self.assertNotIn("result_class", rec)

    def test_formal_only_under_both_approvals_of_exactly_the_rule_and_the_threshold(self):
        """The positive path, under TEST-ONLY approvals in a temporary file (nothing is approved in the repository)."""
        s, p, o = self._scored()
        low, p2, _ = self._scored(csi_one=False)
        self.assertAlmostEqual(low["csi"], 1 / 3)
        with self._approvals_file(self.T_OK, self.R_OK):
            ok = validation.record(s, evidence_class="independent_real", observed_source=self.SRC, run_bundle=self._bundle(p))
            bad = validation.record(low, evidence_class="independent_real", observed_source=self.SRC, run_bundle=self._bundle(p2))
            # the same data under ANOTHER rule value is not the approved rule: exploratory
            s3 = validation.score_files(p, o, rule={"op": "<=", "value": 3})
            other = validation.record(s3, evidence_class="independent_real", observed_source=self.SRC, run_bundle=self._bundle(p))
        self.assertEqual((ok["acceptance"], ok["real_world_validation"], ok["result_class"], ok["threshold"]), ("PASS", True, "formal", 0.6))
        self.assertEqual((ok["approvals"]["csi_threshold"]["id"], ok["approvals"]["binary_extent_rule"]["id"]),
                         ("TEST-ONLY-threshold", "TEST-ONLY-rule"))
        self.assertEqual(len(ok["approvals"]["registry"]["sha256"]), 64)
        self.assertIn("TEST-ONLY-threshold", ok["threshold_status"])
        self.assertEqual((bad["acceptance"], bad["result_class"], bad["threshold"]), ("FAIL", "formal", 0.6))
        self.assertEqual((other["acceptance"], other["result_class"]), ("NOT VERIFIED", "exploratory"))
        # the threshold is the APPROVED one — not the provisional 0.5: a CSI between them fails
        pred = np.full((6, 6), 9.0)
        pred[:, :3] = 1.0
        obs = np.zeros((6, 6))
        obs[:, :3] = 1
        obs[:4, 3:5] = 1                                                   # 18 hits, 8 misses: CSI 18 / 26 = 0.69
        pm, om = self._pair(pred, obs)
        mid = validation.score_files(pm, om, rule={"op": "<=", "value": 2})
        self.assertTrue(0.5 < mid["csi"] < 0.75)
        with self._approvals_file({**self.T_OK, "threshold": 0.75}, self.R_OK):
            rec = validation.record(mid, evidence_class="independent_real", observed_source=self.SRC, run_bundle=self._bundle(pm))
        self.assertEqual((rec["acceptance"], rec["threshold"]), ("FAIL", 0.75))
        # the integrity hash covers the whole record
        self.assertEqual(ok["record_sha256"], validation.record_sha256(ok))
        self.assertNotEqual(validation.record_sha256({**ok, "acceptance": "FAIL"}), ok["record_sha256"])

    def test_csi_command(self):
        s, p, o = self._scored()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli.main(["csi", "--predicted", str(p), "--observed", str(o), "--op", "<=", "--value", "2", "--evidence", "synthetic_fixture"])
        rec = json.loads(buf.getvalue())
        self.assertEqual((rc, rec["acceptance"], rec["score"]["csi"]), (0, "NOT VERIFIED", 1.0))
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            rc = cli.main(["csi", "--predicted", str(p), "--observed", str(o), "--op", "<=", "--value", "2", "--evidence", "independent_real"])
        self.assertEqual(rc, 1)
        self.assertIn("REFUSED", err.getvalue())


class SpecTests(unittest.TestCase):
    def test_no_layer_claims_more_than_screening(self):
        self.assertEqual(spec.PRODUCT_CLASS, "regional_screening")
        text = " ".join(spec.COMMON_LIMITATIONS)
        for phrase in ("not a validated hydraulic model", "not a site-level water depth", "not an authoritative flood warning"):
            self.assertIn(phrase, text)
        self.assertIn("NOT a water depth", spec.LAYERS["flood_terrain_sink_depth"]["quantity"])
        self.assertIn("not runoff or discharge", spec.LAYERS["flood_rainfall_upstream_volume_tamsat_v3_1"]["quantity"])
        self.assertIn("not evidence that no watercourse exists", " ".join(spec.LAYERS["flood_terrain_hand"]["limitations"]))
        self.assertEqual(set(spec.RAINFALL), {"tamsat_v3_1", "imerg_v07b"})               # CHIRPS is not a provider here


if __name__ == "__main__":
    unittest.main()
