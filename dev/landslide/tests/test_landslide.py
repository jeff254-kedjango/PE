"""Tests of dev/landslide (M9 landslide terrain screening).

    cd dev && /usr/bin/python3 -m unittest discover -s landslide/tests -t . -v

Every input is SYNTHETIC (tests/fixtures.py): analytic surfaces whose derivatives are known in closed form, and
invented label sets. They test the software — they are not observations, not accuracy and not validation of any
landslide product. No network, no real data.
"""
from __future__ import annotations

import contextlib
import filecmp
import inspect
import io
import json
import math
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from osgeo import gdal

from landslide import MODEL_ID, MODEL_VERSION
from landslide import __main__ as cli
from landslide import baseline, learning, pipeline, spec, terrain, validation
from landslide.tests import fixtures as F
from m3qa import slope as m3slope

gdal.UseExceptions()
INDEX = spec.INDEX_LAYER


def _read(path):
    ds = gdal.Open(str(path))
    b = ds.GetRasterBand(1)
    return ds, b, b.ReadAsArray()


def _cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main([str(a) for a in argv])
    return code, out.getvalue(), err.getvalue()


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pe-landslide-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)


# ---- factor math on analytic surfaces ----------------------------------------------------------------------------------

class TerrainTests(unittest.TestCase):
    def test_plane_gradient_slope_aspect_and_zero_curvature(self):
        # rises 0.2 m per metre towards the north-east diagonal components: 0.12 east, 0.16 north → |∇| = 0.2
        z = F.plane(gx=0.12, gy=0.16)
        gx, gy_south = terrain.horn_gradient(z, 30.0, 30.0)
        inner = (slice(1, -1), slice(1, -1))
        self.assertTrue(np.allclose(gx[inner], 0.12, atol=1e-12))
        self.assertTrue(np.allclose(gy_south[inner], -0.16, atol=1e-12))          # ∂z/∂y towards SOUTH
        self.assertTrue(np.allclose(terrain.slope_from_gradient(gx, gy_south)[inner], math.degrees(math.atan(0.2)), atol=1e-10))
        # steepest DESCENT points south-west: azimuth 180° + atan(0.12 / 0.16)
        self.assertTrue(np.allclose(terrain.aspect(gx, gy_south)[inner], 180.0 + math.degrees(math.atan2(0.12, 0.16)), atol=1e-9))
        prof, plan = terrain.curvatures(z, 30.0, 30.0)
        self.assertTrue(np.allclose(prof[inner], 0.0, atol=1e-12) and np.allclose(plan[inner], 0.0, atol=1e-12))

    def test_aspect_of_the_four_cardinal_slopes(self):
        for gx, gy, facing in ((0.0, 0.1, 180.0), (0.0, -0.1, 0.0), (0.1, 0.0, 270.0), (-0.1, 0.0, 90.0)):
            a = terrain.aspect(*terrain.horn_gradient(F.plane(gx=gx, gy=gy), 30.0, 30.0))
            self.assertTrue(np.allclose(a[1:-1, 1:-1], facing, atol=1e-9), (gx, gy, facing, a[5, 5]))
            self.assertTrue(((a[1:-1, 1:-1] >= 0) & (a[1:-1, 1:-1] < 360)).all())

    def test_cone_is_divergent_and_straight_along_the_slope(self):
        k = 0.3
        z = F.cone(k=k)
        X, Y = F.coords(*z.shape)
        r = np.hypot(X, Y)
        prof, plan = terrain.curvatures(z, 30.0, 30.0)
        far = (r > 300) & np.isfinite(plan)
        # exact: across the slope the cone curves with −k / r (a spur); along it, it is straight
        self.assertTrue(np.allclose(plan[far], -k / r[far], rtol=0.03))
        self.assertTrue(np.abs(prof[far]).max() < 0.03 * k / 300)
        self.assertTrue((plan[far] < 0).all())
        _, funnel = terrain.curvatures(F.cone(k=-k), 30.0, 30.0)                  # a funnel converges
        self.assertTrue(np.allclose(funnel[far], k / r[far], rtol=0.03) and (funnel[far] > 0).all())
        # slope of the cone: atan(k) everywhere away from the apex; aspect points away from the apex
        gx, gy = terrain.horn_gradient(z, 30.0, 30.0)
        self.assertTrue(np.allclose(terrain.slope_from_gradient(gx, gy)[far], math.degrees(math.atan(k)), atol=0.05))
        away = np.degrees(np.arctan2(X, Y)) % 360.0
        d = np.abs((terrain.aspect(gx, gy)[far] - away[far] + 180.0) % 360.0 - 180.0)
        self.assertLess(d.max(), 0.5)

    def test_ridge_is_convex_on_its_flank_and_divergent_on_its_crest(self):
        a = 1e-4
        prof, plan = terrain.curvatures(F.ridge(a=a, tilt=0.0), 30.0, 30.0)       # the gradient runs across the ridge
        self.assertTrue(np.allclose(prof[5:-5, 5:15], -2 * a, atol=1e-12))        # convex along the slope: z_xx = −2a
        self.assertTrue(np.allclose(plan[5:-5, 5:15], 0.0, atol=1e-12))
        self.assertTrue(np.isnan(prof[5:-5, 20]).all())                           # the level crest line has no direction
        prof, plan = terrain.curvatures(F.ridge(a=a, tilt=0.05), 30.0, 30.0)      # on the crest the gradient runs along it
        self.assertTrue(np.allclose(plan[5:-5, 20], -2 * a, atol=1e-12))          # divergent across the slope
        self.assertTrue(np.allclose(prof[5:-5, 20], 0.0, atol=1e-12))
        _, valley = terrain.curvatures(F.ridge(a=-a, tilt=0.05), 30.0, 30.0)
        self.assertTrue(np.allclose(valley[5:-5, 20], 2 * a, atol=1e-12))         # a hollow converges: positive

    def test_the_gradient_is_the_one_of_the_m3_slope_product(self):
        z = np.random.default_rng(3).normal(1500.0, 8.0, (37, 53)).astype(np.float32)
        z[10, 10] = np.nan
        mine = terrain.slope_from_gradient(*terrain.horn_gradient(z, 30.0, 30.0))
        m3 = m3slope.horn_slope(np.where(np.isfinite(z), z, F.NODATA), 30.0, 30.0)
        ok = m3 != F.NODATA
        self.assertTrue(np.array_equal(ok, np.isfinite(mine)))                    # the same cells have a value
        self.assertLess(np.abs(mine[ok] - m3[ok]).max(), 1e-5)

    def test_local_relief_is_the_window_range_and_needs_a_complete_window(self):
        z = np.random.default_rng(5).uniform(0, 100, (30, 26))
        r = 3
        got = terrain.local_relief(z, r)
        for i, j in ((3, 3), (10, 12), (26, 22), (15, 3)):
            w = z[i - r:i + r + 1, j - r:j + r + 1]
            self.assertAlmostEqual(got[i, j], w.max() - w.min(), places=12)
        self.assertTrue(np.isnan(got[:r]).all() and np.isnan(got[-r:]).all() and np.isnan(got[:, :r]).all() and np.isnan(got[:, -r:]).all())
        self.assertEqual(int(np.isfinite(got).sum()), (30 - 2 * r) * (26 - 2 * r))
        # on a plane: the rise across the window
        p = terrain.local_relief(F.plane(gx=0.0, gy=0.1), 5)
        self.assertTrue(np.allclose(p[5:-5, 5:-5], 0.1 * 30.0 * 10, atol=1e-9))

    def test_a_missing_height_stays_missing_in_every_factor(self):
        z = F.plane(rows=31, cols=31, gx=0.05, gy=0.1) + 3.0 * np.sin(F.coords(31, 31)[0] / 90.0)
        z[15, 15] = np.nan
        gx, gy = terrain.horn_gradient(z, 30.0, 30.0)
        prof, plan = terrain.curvatures(z, 30.0, 30.0)
        asp = terrain.aspect(gx, gy)
        for name, a in (("gx", gx), ("gy", gy), ("profile", prof), ("plan", plan), ("aspect", asp)):
            self.assertTrue(np.isnan(a[14:17, 14:17]).all(), name)                # the whole 3 × 3 neighbourhood
            self.assertTrue(np.isfinite(a[13, 13:18]).all() and np.isfinite(a[17, 13:18]).all(), name)
        rel = terrain.local_relief(z, 5)
        self.assertTrue(np.isnan(rel[10:21, 10:21]).all() and np.isfinite(rel[9, 9]))
        slope = terrain.slope_from_gradient(gx, gy)
        idx = terrain.screening_index(slope, rel, plan, cell_m=30.0, window_m=330.0, weights=spec.INDEX_WEIGHTS)
        self.assertTrue(np.isnan(idx[10:21, 10:21]).all())                        # no term → no index: never 0
        self.assertFalse((idx[np.isfinite(idx)] == 0).any())

    def test_a_level_surface_has_no_direction_no_curvature_and_no_index(self):
        z = np.full((20, 20), 1757.0)                                             # e.g. a flattened lake surface
        gx, gy = terrain.horn_gradient(z, 30.0, 30.0)
        prof, plan = terrain.curvatures(z, 30.0, 30.0)
        self.assertTrue(np.isnan(terrain.aspect(gx, gy)).all() and np.isnan(prof).all() and np.isnan(plan).all())
        slope = terrain.slope_from_gradient(gx, gy)
        self.assertTrue((slope[1:-1, 1:-1] == 0).all())                           # the SLOPE is a value: 0°
        idx = terrain.screening_index(slope, terrain.local_relief(z, 5), plan, cell_m=30.0, window_m=330.0, weights=spec.INDEX_WEIGHTS)
        self.assertTrue(np.isnan(idx).all())                                      # … but the index is missing, not "low"

    def test_the_index_is_the_documented_formula(self):
        slope = np.array([[0.0, 30.0, 90.0, 45.0, np.nan, 20.0, 20.0]])
        relief = np.array([[0.0, 165.0, 990.0, 33.0, 10.0, np.nan, 10.0]])
        plan = np.array([[-0.01, 0.01, 0.5, 0.0, 0.0, 0.0, np.nan]])
        idx = terrain.screening_index(slope, relief, plan, cell_m=30.0, window_m=330.0, weights=spec.INDEX_WEIGHTS)
        self.assertAlmostEqual(idx[0, 0], 0.0)                                    # S 0, R 0, C clipped at 0 (divergent)
        self.assertAlmostEqual(idx[0, 1], 0.60 * 0.5 + 0.25 * 0.5 + 0.15 * 0.3)
        self.assertAlmostEqual(idx[0, 2], 1.0)                                    # every term saturated
        self.assertAlmostEqual(idx[0, 3], 0.60 * math.sin(math.radians(45)) + 0.25 * 0.1)
        self.assertTrue(np.isnan(idx[0, 4:]).all())                               # a missing term: a missing index
        self.assertEqual(spec.INDEX_WEIGHTS, {"slope": 0.60, "relief": 0.25, "convergence": 0.15})
        self.assertAlmostEqual(sum(spec.INDEX_WEIGHTS.values()), 1.0)
        for bad in ({"slope": 0.7, "relief": 0.25, "convergence": 0.15}, {"slope": 1.2, "relief": -0.2, "convergence": 0.0}):
            with self.assertRaises(ValueError):
                terrain.screening_index(slope, relief, plan, cell_m=30.0, window_m=330.0, weights=bad)
        steeper = terrain.screening_index(np.array([10.0, 20.0, 40.0]), np.full(3, 50.0), np.zeros(3), cell_m=30.0,
                                          window_m=330.0, weights=spec.INDEX_WEIGHTS)
        self.assertTrue(steeper[0] < steeper[1] < steeper[2])
        s, r, c = terrain.index_terms(np.array([91.0, 30.0]), np.array([1e6, 1.0]), np.array([9.0, -9.0]), cell_m=30.0, window_m=330.0)
        self.assertTrue((r <= 1).all() and (c <= 1).all() and (c >= 0).all())
        out_of_range = terrain.screening_index(np.array([91.0, -1.0]), np.ones(2), np.zeros(2), cell_m=30.0, window_m=330.0,
                                               weights=spec.INDEX_WEIGHTS)
        self.assertTrue(np.isnan(out_of_range).all())                             # a slope that is not a slope: no index


# ---- the run -----------------------------------------------------------------------------------------------------------

class RunTests(Tmp):
    def run_fx(self, out="out", **kw):
        run_kw = {k: kw.pop(k) for k in ("counties_arg", "county_boundaries", "county_boundary_input", "protected_roots") if k in kw}
        fx = F.derived_root(self.tmp / kw.pop("root", "derived"), **kw)
        res = pipeline.run(fx["root"], self.tmp / out, counties=run_kw.get("counties_arg"),
                           county_boundaries=run_kw.get("county_boundaries"),
                           county_boundary_input=run_kw.get("county_boundary_input"), protected_roots=run_kw.get("protected_roots"))
        return fx, res, json.loads(Path(res["bundle"]).read_text(encoding="utf-8"))

    def test_run_writes_every_layer_with_its_labels_and_no_class_or_probability(self):
        fx, res, bundle = self.run_fx()
        self.assertEqual(res["products"], len(spec.LAYERS))
        self.assertEqual(bundle["format"], "pe-landslide-bundle/1")
        self.assertEqual(bundle["model"], {"id": MODEL_ID, "version": MODEL_VERSION})
        self.assertEqual({p["layer"] for p in bundle["products"]}, set(spec.LAYERS))
        self.assertEqual(bundle["training"]["performed"], False)
        self.assertEqual(bundle["calibration"]["performed"], False)
        self.assertEqual(bundle["validation"]["gate"], "NOT VERIFIED — DATA-BLOCKED")
        self.assertEqual(bundle["parameters"]["index_weights"], spec.INDEX_WEIGHTS)
        self.assertIn("engineering assumptions", bundle["parameters"]["index_weights_status"])
        for key in ("python", "gdal", "numpy", "proj"):
            self.assertTrue(bundle["software"][key])
        self.assertTrue(all(len(i["sha256"]) == 64 for i in bundle["inputs"]) and len(bundle["inputs"]) == 4)
        for p in bundle["products"]:
            self.assertEqual(p["labels"], ["REGIONAL", "PROVISIONAL", "UNVALIDATED"])
            self.assertEqual((p["resolution_m"], p["resolution_label"], p["crs"], p["nodata"]), (30.0, "regional", "EPSG:32737", -9999.0))
            self.assertEqual(p["product_class"], "regional_screening")
            self.assertEqual(p["coverage_state"], "processed_awaiting_qc")
            self.assertEqual(p["validation"]["status"], "NOT VERIFIED")
            self.assertIsNone(p["validation"]["auc"])
            self.assertEqual(p["validation"]["evidence_class"], "none")
            self.assertTrue(all(v is False for v in p["statements"].values()))
            self.assertEqual(set(p["statements"]), set(spec.STATEMENTS))
            self.assertIn("SURFACE", p["surface"])
            self.assertIs(p["extent"]["clipped_at_county_boundary"], False)
            for forbidden in ("classes", "class_breaks", "thresholds", "probability", "risk", "hazard_class"):
                self.assertNotIn(forbidden, p)
            self.assertTrue(any("not a probability" in x for x in p["limitations"]))
            self.assertTrue(any("NOT bare-earth" in x for x in p["limitations"]))
            ds, b, arr = _read(Path(res["directory"]) / p["path"])
            tags = ds.GetMetadata()
            self.assertEqual(tags["PE_LABELS"], "REGIONAL, PROVISIONAL, UNVALIDATED")
            self.assertEqual(tags["PE_VALIDATION"], "NOT VERIFIED — DATA-BLOCKED")
            self.assertIn("not bare earth", tags["PE_SURFACE"])
            self.assertIn("NOT low susceptibility", tags["PE_NODATA_MEANING"])
            self.assertEqual((b.GetNoDataValue(), b.GetUnitType(), gdal.GetDataTypeName(b.DataType)), (-9999.0, p["units"], "Float32"))
            self.assertEqual(ds.GetMetadata("IMAGE_STRUCTURE").get("LAYOUT"), "COG")
            self.assertEqual(ds.GetGeoTransform(), fx["gt"])                       # the M3 grid, cell for cell
            self.assertEqual(p["sha256"], pipeline.sha256_file(Path(res["directory"]) / p["path"]))
        idx = next(p for p in bundle["products"] if p["layer"] == INDEX)
        self.assertEqual(idx["method"]["weights"], spec.INDEX_WEIGHTS)
        self.assertEqual(idx["units"], "1")
        _, _, arr = _read(Path(res["directory"]) / idx["path"])
        v = arr[arr != -9999.0]
        self.assertTrue((v >= 0).all() and (v <= 1).all())
        self.assertGreater(np.unique(v).size, 0.9 * v.size)                        # continuous: not a handful of classes

    def test_the_index_file_is_the_formula_applied_to_the_m3_slope(self):
        fx, res, bundle = self.run_fx()
        z = fx["z"].astype(np.float64)
        d = Path(res["directory"]) / "nakuru"
        _, _, idx = _read(d / f"{INDEX}_nakuru_epsg32737_30m.tif")
        _, _, slope = _read(fx["slope"])
        _, plan = terrain.curvatures(z, 30.0, 30.0)
        want = terrain.screening_index(np.where(slope == -9999.0, np.nan, slope), terrain.local_relief(z, 5), plan, cell_m=30.0,
                                       window_m=330.0, weights=spec.INDEX_WEIGHTS)
        m = fx["margin"]
        inside = np.zeros(z.shape, bool)
        inside[m:-m, m:-m] = True
        ok = inside & np.isfinite(want)
        self.assertTrue(np.allclose(idx[ok], want[ok].astype(np.float32), atol=1e-6))
        self.assertTrue((idx[~ok] == -9999.0).all())                               # outside the extent / no window: NoData
        self.assertTrue((idx[:5] == -9999.0).all())                                # the relief window is incomplete at the edge

    def test_nodata_stays_nodata_and_is_counted(self):
        holes = ((20, 20), (21, 20), (40, 30))
        fx, res, bundle = self.run_fx(nodata_cells=holes)
        rec = bundle["counties"]["Nakuru"]
        inner = (fx["rows"] - 2 * fx["margin"]) * (fx["cols"] - 2 * fx["margin"])
        self.assertEqual(rec["extent_cells"], inner)
        self.assertEqual(rec["extent_cells_without_surface"], len(holes))
        self.assertEqual(rec["domain_cells"], inner - len(holes))
        self.assertAlmostEqual(rec["nodata_percent_of_extent"], 100.0 * len(holes) / inner)
        self.assertEqual(rec["grid_cells"], fx["rows"] * fx["cols"])
        self.assertIs(rec["clipped_at_county_boundary"], False)
        for p in bundle["products"]:
            _, _, arr = _read(Path(res["directory"]) / p["path"])
            for r, c in holes:
                self.assertEqual(arr[r, c], -9999.0, p["layer"])                   # never 0, never a low value
            s = p["stats"]
            self.assertEqual(s["valid_cells"], int((arr != -9999.0).sum()))
            self.assertEqual(s["valid_cells"] + s["nodata_cells_in_domain"], rec["domain_cells"])
            self.assertAlmostEqual(s["nodata_percent_of_domain"], 100.0 * s["nodata_cells_in_domain"] / rec["domain_cells"])
            self.assertFalse(np.isnan(arr).any())
            if p["layer"] == "landslide_factor_local_relief":
                self.assertTrue((arr[15:26, 15:26] == -9999.0).all())              # every window that holds a missing height
        _, _, idx = _read(Path(res["directory"]) / f"nakuru/{INDEX}_nakuru_epsg32737_30m.tif")
        self.assertTrue((idx[19:23, 19:22] == -9999.0).all())

    def test_block_size_does_not_change_the_result(self):
        fx = F.derived_root(self.tmp / "d", nodata_cells=((33, 17),))
        dem, slope = pipeline.open_grid(fx["dem"], "metre"), pipeline.open_grid(fx["slope"], "degree")
        ext = np.ones((fx["rows"], fx["cols"]), bool)
        whole = pipeline.compute_county(dem, slope, ext, block_rows=4096)
        for rows in (1, 7, 16):
            part = pipeline.compute_county(dem, slope, ext, block_rows=rows)
            for k in spec.LAYERS:
                self.assertTrue(np.array_equal(whole["layers"][k], part["layers"][k], equal_nan=True), (rows, k))
            self.assertEqual(whole["facts"], part["facts"])

    def test_nakuru_is_processed_first_and_every_county_is_reported(self):
        fx, res, bundle = self.run_fx(counties=F.COUNTIES)
        self.assertEqual(res["county_order"], ["Nakuru", "Mombasa", "Nairobi"])
        self.assertEqual(bundle["parameters"]["counties"], ["Nakuru", "Mombasa", "Nairobi"])
        self.assertEqual([p["county"] for p in bundle["products"][:len(spec.LAYERS)]], ["Nakuru"] * len(spec.LAYERS))
        self.assertEqual(len(bundle["products"]), 3 * len(spec.LAYERS))
        self.assertEqual(pipeline.county_order(["Nairobi", "Mombasa"]), ["Mombasa", "Nairobi"])
        for county in ("Nakuru", "Mombasa", "Nairobi"):
            rec = bundle["counties"][county]
            st = rec["steep_terrain"]
            self.assertIn("95th-percentile", st["definition"])
            self.assertIn("not a hazard zone", st["definition"])
            self.assertAlmostEqual(st["slope_threshold_deg"], rec["slope_deg"]["percentiles"]["p95"], places=4)
            self.assertGreaterEqual(st["slope_deg"]["min"], st["slope_threshold_deg"] - 1e-4)
            self.assertAlmostEqual(st["cells"] / rec["slope_deg"]["valid_cells"], 0.05, delta=0.01)
            self.assertAlmostEqual(st["area_km2"], st["cells"] * 900 / 1e6)
            self.assertIn("not hazard or risk classes", rec["slope_table"]["note"])
            self.assertEqual(rec["slope_product_check"]["cells_valid_in_only_one"], 0)
            self.assertLess(rec["slope_product_check"]["largest_abs_difference_deg"], 1e-4)

    def test_the_county_boundary_only_counts_cells_it_never_clips(self):
        fx0 = F.derived_root(self.tmp / "probe")
        county = F.county_box_wgs84(fx0, 30, 60)                                   # the southern half is "the county"
        binput = {"path": "m3-inputs:boundary.zip", "sha256": "a" * 64, "bytes": 1, "role": "county_boundary_for_cell_counts_only",
                  "source_id": "m3.geoboundaries_ken_adm1", "catalogue_ref": "DS-ADM-001"}
        fx, res, bundle = self.run_fx(county_boundaries={"Nakuru": county}, county_boundary_input=binput)
        _, plain, _ = self.run_fx(root="d2", out="out2")
        ctx = bundle["counties"]["Nakuru"]["county_boundary_context"]
        m = fx["margin"]
        self.assertEqual(ctx["domain_cells_in_county"], (30 - m) * (fx["cols"] - 2 * m))
        self.assertEqual(ctx["domain_cells_outside_county"], (30 - m) * (fx["cols"] - 2 * m))
        self.assertNotEqual(res["run_id"], plain["run_id"])                         # the boundary is a recorded input
        for p in bundle["products"]:                                               # … and changes no pixel
            self.assertTrue(filecmp.cmp(Path(res["directory"]) / p["path"], Path(plain["directory"]) / p["path"], shallow=False)
                            or np.array_equal(_read(Path(res["directory"]) / p["path"])[2], _read(Path(plain["directory"]) / p["path"])[2]))
            _, _, arr = _read(Path(res["directory"]) / p["path"])
            self.assertTrue((arr[10:20, 10:40] != -9999.0).all(), p["layer"])       # values NORTH of the county: not clipped

    def test_same_inputs_give_the_same_run_and_identical_files(self):
        fx, a, _ = self.run_fx(counties=F.COUNTIES)
        b = pipeline.run(fx["root"], self.tmp / "again")
        self.assertEqual((a["run_id"], a["manifest_sha256"], a["bundle_sha256"]), (b["run_id"], b["manifest_sha256"], b["bundle_sha256"]))
        da, db = Path(a["directory"]), Path(b["directory"])
        names = sorted(p.relative_to(da).as_posix() for p in da.rglob("*") if p.is_file() and p.name != "run-log.json")
        self.assertEqual(names, sorted(p.relative_to(db).as_posix() for p in db.rglob("*") if p.is_file() and p.name != "run-log.json"))
        self.assertEqual(len(names), 3 * len(spec.LAYERS) + 3 * len(spec.LAYERS) + len(spec.LAYERS) + 1 + 2)
        for rel in names:
            self.assertTrue(filecmp.cmp(da / rel, db / rel, shallow=False), rel)
        again = pipeline.run(fx["root"], self.tmp / "out")                          # the same root: verified, not replaced
        self.assertIn("reproduced", again["status"])
        self.assertFalse(list((self.tmp / "out" / "runs").glob(".*.partial")))
        self.assertTrue(a["run_id"].startswith("m9l-"))

    def test_another_surface_is_another_run(self):
        _, a, _ = self.run_fx()
        _, b, _ = self.run_fx(root="other", out="out", z=F.hills(seed=8))
        self.assertNotEqual(a["run_id"], b["run_id"])

    def test_verify_detects_a_changed_file_and_a_changed_bundle(self):
        _, res, bundle = self.run_fx()
        d = Path(res["directory"])
        self.assertTrue(pipeline.verify(d)["ok"])
        code, out, _ = _cli("verify", d)
        self.assertEqual(code, 0)
        tif = d / bundle["products"][0]["path"]
        original = tif.read_bytes()
        tif.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        v = pipeline.verify(d)
        self.assertFalse(v["ok"])
        self.assertEqual(v["mismatched"], [bundle["products"][0]["path"]])
        self.assertEqual(_cli("verify", d)[0], 1)
        tif.write_bytes(original)
        tif.unlink()
        self.assertEqual(pipeline.verify(d)["missing"], [bundle["products"][0]["path"]])
        tif.write_bytes(original)
        self.assertTrue(pipeline.verify(d)["ok"])
        bpath = d / "landslide-bundle.json"
        text = bpath.read_text(encoding="utf-8")
        bpath.write_text(text.replace('"UNVALIDATED"', '"VALIDATED"', 1), encoding="utf-8")       # edited after the run
        v = pipeline.verify(d)
        self.assertFalse(v["bundle_self_hash_ok"])
        self.assertFalse(v["ok"])
        doc = json.loads(text)                                                     # … and a RE-SIGNED claim is still refused
        doc["products"][0]["validation"] = {"status": "MEASURED", "auc": 0.9, "evidence_class": "independent_real"}
        doc["products"][0]["coverage_state"] = "validated_with_limitations"
        doc["products"][1]["classes"] = ["low", "medium", "high"]
        doc["products"][2]["statements"]["probability_of_occurrence"] = True
        doc["training"] = {"performed": True}
        doc["bundle_sha256"] = pipeline.body_sha256(doc, "bundle_sha256")
        bpath.write_text(json.dumps(doc), encoding="utf-8")
        v = pipeline.verify(d)
        self.assertTrue(v["bundle_self_hash_ok"])
        self.assertFalse(v["ok"])
        joined = " ".join(v["contract_findings"])
        for needle in ("claims a validation result", "coverage state", "carries classes", "does not disclaim", "training"):
            self.assertIn(needle, joined)

    # ---- refusals -------------------------------------------------------------------------------------------------------

    def refused(self, needle, **kw):
        with self.assertRaises(pipeline.Refused) as ctx:
            self.run_fx(**kw)
        self.assertIn(needle, str(ctx.exception))
        self.assertFalse((self.tmp / "out" / "runs").exists() and any((self.tmp / "out" / "runs").iterdir()))   # nothing written

    def test_a_surface_model_without_a_crs_is_refused(self):
        self.refused("no CRS is declared", dem_epsg=None)

    def test_a_slope_without_a_crs_is_refused(self):
        self.refused("no CRS is declared", slope_epsg=None)

    def test_an_incompatible_crs_is_refused_not_reprojected(self):
        self.refused("the operation needs EPSG:32737", dem_epsg=32736)             # UTM 36S: metric, plausible, wrong
        self.refused("the operation needs EPSG:32737", root="d2", slope_epsg=4326)

    def test_an_unreadable_crs_is_refused(self):
        fx = F.derived_root(self.tmp / "derived")
        real_open = gdal.Open

        class Broken:
            def __init__(self, ds):
                self._ds = ds

            def GetProjection(self):
                return "PROJCS[broken"

            def __getattr__(self, name):
                return getattr(self._ds, name)

        with mock.patch.object(pipeline.gdal, "Open", lambda p, *a: Broken(real_open(p, *a))):
            with self.assertRaises(pipeline.Refused) as ctx:
                pipeline.open_grid(fx["dem"], "metre")
        self.assertIn("cannot be read", str(ctx.exception))

    def test_a_slope_on_another_grid_is_refused_not_resampled(self):
        self.refused("not on the surface model's grid", slope_shift_cells=1)

    def test_a_slope_that_is_not_the_slope_of_the_surface_is_refused(self):
        self.refused("not the Horn slope of the surface model", slope_of=F.hills(seed=99))

    def test_missing_nodata_and_wrong_units_are_refused(self):
        self.refused("no NoData value is declared", dem_nodata=None)
        self.refused("unit 'percent'", root="d2", slope_unit="percent")
        self.refused("unit 'foot'", root="d3", dem_unit="foot")

    def test_a_modified_m3_file_and_an_unregistered_product_are_refused(self):
        fx = F.derived_root(self.tmp / "derived")
        with open(fx["dem"], "ab") as f:
            f.write(b"\0")
        with self.assertRaises(pipeline.Refused) as ctx:
            pipeline.run(fx["root"], self.tmp / "out")
        self.assertIn("not the file the derived manifest recorded", str(ctx.exception))
        fx = F.derived_root(self.tmp / "d2")
        doc = json.loads((fx["root"] / "derived-manifest.json").read_text())
        del doc["products"][spec.M3_PRODUCTS["slope"]]
        (fx["root"] / "derived-manifest.json").write_text(json.dumps(doc))
        with self.assertRaises(pipeline.Refused) as ctx:
            pipeline.run(fx["root"], self.tmp / "out")
        self.assertIn("is not registered", str(ctx.exception))
        with self.assertRaises(pipeline.Refused):
            pipeline.run(self.tmp / "nowhere", self.tmp / "out")

    def test_output_is_never_written_into_an_accepted_area(self):
        fx = F.derived_root(self.tmp / "derived")
        for out, extra in ((fx["root"], None), (fx["root"] / "landslide", None), (self.tmp / "m8" / "x", [self.tmp / "m8"])):
            with self.assertRaises(pipeline.Refused) as ctx:
                pipeline.run(fx["root"], out, protected_roots=extra)
            self.assertIn("never", str(ctx.exception))
        self.assertEqual(sorted(p.name for p in fx["root"].iterdir()), ["derived-manifest.json", "extents", "hydrology", "slope"])

    def test_an_unknown_county_is_refused(self):
        self.refused("no processing extent for ['Kisumu']", counties_arg=["Kisumu"])

    def test_an_extent_without_any_surface_is_refused(self):
        z = np.full((30, 30), np.nan, dtype=np.float32)
        with self.assertRaises(pipeline.Refused) as ctx:
            self.run_fx(z=z, slope_of=np.full((30, 30), np.nan, dtype=np.float32))
        self.assertIn("no valid surface cell", str(ctx.exception))


# ---- what is used, and what is not -------------------------------------------------------------------------------------

class InputContractTests(Tmp):
    def test_only_the_m3_surface_slope_and_extents_are_inputs(self):
        fx = F.derived_root(self.tmp / "derived")
        bundle = json.loads(Path(pipeline.run(fx["root"], self.tmp / "out")["bundle"]).read_text(encoding="utf-8"))
        self.assertEqual(sorted(i["role"] for i in bundle["inputs"]), ["m3_catchments", "m3_dem", "m3_extents", "m3_slope"])
        self.assertFalse([i for i in bundle["inputs"] if "rain" in i["path"].lower() or "rain" in str(i["source_id"]).lower()])
        self.assertEqual(bundle["input_decisions"], spec.INPUT_DECISIONS)

    def test_rainfall_providers_are_separate_and_none_is_used(self):
        d = spec.INPUT_DECISIONS
        self.assertEqual(spec.RAINFALL_INPUTS_USED, ())
        for key in ("rainfall_tamsat_v3_1", "rainfall_imerg_v07b", "rainfall_chirps_v3"):          # three entries, never one
            self.assertIs(d[key]["used"], False)
        self.assertEqual(len({d[k]["catalogue_ref"] for k in d if k.startswith("rainfall_")}), 3)
        self.assertIn("NOT ACQUIRED", d["rainfall_imerg_v07b"]["decision"])
        self.assertIn("never substituted", d["rainfall_imerg_v07b"]["decision"])
        self.assertIn("2020 only", d["rainfall_tamsat_v3_1"]["decision"])
        # the run has no way to be handed a rainfall product: no parameter, no command-line option
        self.assertFalse([p for p in inspect.signature(pipeline.run).parameters if "rain" in p.lower()])
        for option in ("--rainfall-bundle", "--rainfall-root", "--rain-month"):
            with self.assertRaises(SystemExit) as ctx, contextlib.redirect_stderr(io.StringIO()):
                cli.main(["run", "--out", str(self.tmp / "o"), option, "x"])
            self.assertEqual(ctx.exception.code, 2)

    def test_every_candidate_input_has_a_decision_and_only_terrain_is_used(self):
        d = spec.INPUT_DECISIONS
        self.assertEqual(sorted(k for k, v in d.items() if v["used"]), ["aspect_curvature_relief", "slope", "surface_model"])
        for key in ("land_cover_worldcover_2021", "soil_soilgrids_2_native", "geology_lithology_faults", "landslide_inventory",
                    "contributing_area_twi", "hydrology_hydrobasins_hydrorivers"):
            self.assertIs(d[key]["used"], False)
            self.assertTrue(d[key]["decision"].startswith(("NOT USED", "NOT AVAILABLE")))
        self.assertIn("reused", d["slope"]["decision"])
        self.assertEqual(spec.M3_PRODUCTS["slope"], m3slope.SLOPE_PRODUCT)          # the M3 product, not a second slope
        self.assertEqual(spec.M3_PRODUCTS["dem"], m3slope.DEM_PRODUCT)
        self.assertEqual((spec.EPSG, spec.NODATA), (m3slope.EPSG, m3slope.NODATA))
        self.assertNotIn("landslide_factor_slope", spec.LAYERS)

    def test_the_spec_never_calls_the_surface_bare_earth_and_offers_no_class(self):
        text = (Path(spec.__file__).read_text(encoding="utf-8") + json.dumps(spec.LAYERS) + " ".join(spec.COMMON_LIMITATIONS)).lower()
        self.assertIn("not bare earth", spec.SURFACE)
        for word in ("high risk", "medium risk", "low risk", "high susceptibility", "low hazard", "safe"):
            self.assertNotIn(word, text.replace("low susceptibility", "").replace("not stable", ""))
        self.assertIn("not stable ground and not low susceptibility", " ".join(spec.COMMON_LIMITATIONS))
        self.assertEqual(spec.LABELS, ("REGIONAL", "PROVISIONAL", "UNVALIDATED"))


# ---- AUC ---------------------------------------------------------------------------------------------------------------

def _pairs_auc(s, y):
    pos, neg = s[y == 1], s[y == 0]
    wins = sum(float((p > neg).sum()) + 0.5 * float((p == neg).sum()) for p in pos)
    return wins / (pos.size * neg.size)


class AucTests(unittest.TestCase):
    def test_perfect_inverse_and_no_skill(self):
        y = np.array([0, 0, 0, 1, 1])
        self.assertEqual(validation.roc_auc([0.1, 0.2, 0.3, 0.8, 0.9], y)["auc"], 1.0)
        self.assertEqual(validation.roc_auc([0.9, 0.8, 0.7, 0.2, 0.1], y)["auc"], 0.0)
        r = validation.roc_auc(np.full(5, 0.4), y)                                 # every pair tied: exactly one half
        self.assertEqual(r["auc"], 0.5)
        self.assertEqual(r["distinct_scores"], 1)

    def test_ties_share_their_mean_rank(self):
        # positives 0.5, 0.5, 0.9; negatives 0.1, 0.5: wins 1 + 1 + 2, ties ½ + ½ → 5 / 6
        r = validation.roc_auc([0.5, 0.5, 0.9, 0.1, 0.5], [1, 1, 1, 0, 0])
        self.assertAlmostEqual(r["auc"], 5.0 / 6.0, places=12)
        self.assertEqual((r["positives"], r["negatives"], r["samples_scored"]), (3, 2, 5))
        self.assertAlmostEqual(r["prevalence"], 0.6)

    def test_agrees_with_counting_every_pair(self):
        rng = np.random.default_rng(11)
        for n in (40, 301):
            s = np.round(rng.uniform(0, 1, n), 1)                                  # heavy ties
            y = (rng.uniform(0, 1, n) < 0.3).astype(int)
            self.assertAlmostEqual(validation.roc_auc(s, y)["auc"], _pairs_auc(s, y), places=12)
            self.assertAlmostEqual(validation.roc_auc(-s, y)["auc"], 1.0 - _pairs_auc(s, y), places=12)

    def test_a_single_class_is_undefined_never_a_number(self):
        for labels, why in (([1, 1, 1], "no non-landslide sample"), ([0, 0, 0], "no landslide sample")):
            r = validation.roc_auc([0.1, 0.5, 0.9], labels)
            self.assertIsNone(r["auc"])
            self.assertIn("UNDEFINED", r["auc_status"])
            self.assertIn(why, r["auc_status"])
        r = validation.roc_auc([], [])
        self.assertIsNone(r["auc"])
        self.assertIsNone(r["prevalence"])
        r = validation.roc_auc([np.nan, 0.5, np.nan], [1, 0, 1])                   # the only positives have no score
        self.assertIsNone(r["auc"])
        self.assertEqual(r["excluded"]["no_score"], 2)

    def test_missing_scores_and_labels_are_excluded_and_counted_never_scored_low(self):
        s = np.array([0.9, np.nan, 0.8, 0.1, np.nan, 0.2, 0.3, np.nan])
        y = np.array([1, 1, 1, 0, 0, 0, np.nan, -1])
        r = validation.roc_auc(s, y)
        self.assertEqual(r["auc"], 1.0)                                            # had NaN counted as 0 it would be < 1
        self.assertEqual((r["samples_given"], r["samples_scored"]), (8, 4))
        self.assertEqual(r["excluded"], {"no_score": 2, "no_label": 1, "neither": 1})
        self.assertEqual((r["positives"], r["negatives"]), (2, 2))
        with self.assertRaises(ValueError):
            validation.roc_auc([0.1, 0.2], [1])


class AucFileTests(Tmp):
    GT = (F.X0, 30.0, 0.0, F.Y0, 0.0, -30.0)

    def rasters(self, labels_gt=None, labels_epsg=F.EPSG, index_epsg=F.EPSG):
        idx = np.linspace(0, 1, 400, dtype=np.float32).reshape(20, 20)
        idx[0, :] = F.NODATA
        lab = np.full((20, 20), 255, dtype=np.uint8)
        lab[1:5, :] = 0
        lab[15:19, :] = 1
        lab[0, :] = 1                                                              # labelled where the index has no value
        lab[10, 0] = 7                                                             # a value that is not a label
        p = F.raster(self.tmp / "index.tif", idx, self.GT, epsg=index_epsg)
        o = F.raster(self.tmp / "labels.tif", lab, labels_gt or self.GT, epsg=labels_epsg, nodata=255, dtype=gdal.GDT_Byte)
        return p, o

    def test_rasters_on_the_same_grid_are_scored_with_their_counts(self):
        p, o = self.rasters()
        r = validation.score_rasters(p, o)
        self.assertEqual(r["auc"], 1.0)
        self.assertEqual((r["positives"], r["negatives"]), (80, 80))
        self.assertEqual(r["excluded"]["no_score"], 20)                             # labelled, index NoData: not scored
        self.assertEqual(r["label_values_other_than_0_1"], 1)
        cov = r["spatial_coverage"]
        self.assertEqual((cov["scored_cells"], cov["index_valid_cells"]), (160, 380))
        self.assertAlmostEqual(cov["scored_fraction_of_index_valid_cells"], 160 / 380)
        self.assertEqual(cov["scored_bounds"], [F.X0, F.Y0 - 19 * 30, F.X0 + 600, F.Y0 - 30])
        self.assertEqual(r["observed"]["sha256"], F.sha(o))

    def test_another_grid_or_crs_is_refused_never_resampled(self):
        shifted = (F.X0 + 30.0, 30.0, 0.0, F.Y0, 0.0, -30.0)
        for kw, needle in (({"labels_gt": shifted}, "geotransform differs"), ({"labels_epsg": 32736}, "CRS differs"),
                           ({"labels_epsg": None}, "no CRS is declared"), ({"index_epsg": None}, "no CRS is declared")):
            p, o = self.rasters(**kw)
            with self.assertRaises(validation.GridMismatch) as ctx:
                validation.score_rasters(p, o)
            self.assertIn(needle, str(ctx.exception), kw)
        p, _ = self.rasters()
        small = F.raster(self.tmp / "small.tif", np.zeros((10, 10), np.uint8), self.GT, nodata=255, dtype=gdal.GDT_Byte)
        with self.assertRaises(validation.GridMismatch) as ctx:
            validation.score_rasters(p, small)
        self.assertIn("size differs", str(ctx.exception))
        with mock.patch.object(validation.geo, "raster_srs", side_effect=RuntimeError("corrupt SRS")):
            with self.assertRaises(validation.GridMismatch) as ctx:
                validation.score_rasters(p, small)
        self.assertIn("cannot be read", str(ctx.exception))

    def samples(self, doc):
        path = self.tmp / "samples.json"
        path.write_text(json.dumps(doc))
        return path

    def test_samples_need_the_rasters_crs_and_missing_ones_are_counted(self):
        p, _ = self.rasters()

        def at(row, col, label):
            return {"x": F.X0 + (col + 0.5) * 30, "y": F.Y0 - (row + 0.5) * 30, "label": label, "event_date": "2020-05-01"}

        doc = {"crs": "EPSG:32737", "samples": [at(18, 3, 1), at(17, 9, 1), at(18, 3, 1), at(2, 2, 0), at(3, 7, 0),
                                                at(0, 5, 1),                       # on an index NoData cell
                                                {"x": F.X0 - 500, "y": F.Y0, "label": 1},      # outside the raster
                                                at(9, 9, None)]}                   # no label
        r = validation.score_samples(p, self.samples(doc))
        self.assertEqual(r["auc"], 1.0)
        self.assertEqual((r["positives"], r["negatives"], r["samples_given"]), (3, 2, 8))
        self.assertEqual(r["excluded"]["no_score"], 1)
        self.assertEqual(r["excluded"]["no_label"], 1)
        self.assertEqual(r["excluded"]["outside_raster"], 1)
        self.assertEqual(r["spatial_coverage"]["scored_cells"], 4)                  # two samples share one cell
        for crs, needle in ((None, "declares no CRS"), ("", "declares no CRS"), ("EPSG:4326", "not the raster's"),
                            ("WGS84-ish", "cannot be read"), ("EPSG:999999", "cannot be read")):
            with self.assertRaises(validation.GridMismatch) as ctx:
                validation.score_samples(p, self.samples({"crs": crs, "samples": doc["samples"]}))
            self.assertIn(needle, str(ctx.exception), crs)
        with self.assertRaises(validation.EvidenceRefused):
            validation.score_samples(p, self.samples({"crs": "EPSG:32737", "samples": [{"x": "east", "y": 1, "label": 1}]}))
        with self.assertRaises(validation.EvidenceRefused):
            validation.score_samples(p, self.samples([1, 2, 3]))


# ---- what a score is evidence of ---------------------------------------------------------------------------------------

SOURCE = {"source_id": "ds-ls-004-test", "provider": "a county disaster unit (test)", "licence": "data-sharing agreement (test)",
          "authorisation": "Project Owner decision (test)", "event_date_start": "2018-03-01", "event_date_end": "2020-05-31",
          "geometry_type": "point", "mapping_method": "field survey", "completeness": "surveyed wards only",
          "positional_uncertainty_m": 30, "negatives_definition": "surveyed area minus 100 m buffers of mapped landslides"}


class EvidenceTests(Tmp):
    def setUp(self):
        super().setUp()
        fx = F.derived_root(self.tmp / "derived")
        res = pipeline.run(fx["root"], self.tmp / "out")
        self.bundle = json.loads(Path(res["bundle"]).read_text(encoding="utf-8"))
        self.index = Path(res["directory"]) / f"nakuru/{INDEX}_nakuru_epsg32737_30m.tif"
        ds, _, arr = _read(self.index)
        valid = arr != -9999.0
        lab = np.full(arr.shape, 255, dtype=np.uint8)
        cut = np.median(arr[valid])
        lab[valid & (arr >= cut)] = 1                                              # INVENTED labels: a software fixture
        lab[valid & (arr < cut)] = 0
        self.labels = F.raster(self.tmp / "labels.tif", lab, ds.GetGeoTransform(), nodata=255, dtype=gdal.GDT_Byte)
        self.score = validation.score_rasters(self.index, self.labels)
        self.src = {**SOURCE, "sha256": F.sha(self.labels)}

    def real(self, **kw):
        args = {"evidence_class": "independent_real", "inventory_source": self.src, "run_bundle": self.bundle, "fitted_on": []}
        args.update(kw)
        return validation.record(self.score, **args)

    def test_a_synthetic_fixture_is_never_verified_whatever_the_score(self):
        self.assertEqual(self.score["auc"], 1.0)
        rec = validation.record(self.score, evidence_class="synthetic_fixture")
        self.assertEqual((rec["acceptance"], rec["real_world_validation"], rec["result_class"]), ("NOT VERIFIED", False, "software_test"))
        self.assertIn("SYNTHETIC", rec["statement"])
        self.assertIn("not accuracy", rec["statement"])
        self.assertEqual(rec["provisional_target"], 0.75)
        self.assertIn("provisional", rec["target_status"])
        self.assertIn("not an Owner-approved", rec["target_status"])
        # dressing a fixture up changes nothing: the class decides, not the attachments
        rec = validation.record(self.score, evidence_class="synthetic_fixture", inventory_source=self.src, run_bundle=self.bundle,
                                fitted_on=[], protocol_id="owner-approved")
        self.assertEqual((rec["acceptance"], rec["real_world_validation"]), ("NOT VERIFIED", False))
        with self.assertRaises(validation.EvidenceRefused):
            validation.record(self.score, evidence_class="field_verified")

    def test_no_protocol_is_approved_so_a_real_comparison_is_exploratory(self):
        self.assertEqual(validation.APPROVED_PROTOCOLS, {})                         # ships EMPTY
        for protocol in (None, "owner-approved", "APPROVED", "05-6.7", {"decision_id": "OD-99", "auc_threshold": 0.1}, True):
            rec = self.real(protocol_id=protocol)
            self.assertEqual((rec["acceptance"], rec["real_world_validation"], rec["result_class"]),
                             ("NOT VERIFIED", False, "exploratory"), protocol)
            self.assertIn("EXPLORATORY", rec["statement"])
            self.assertEqual(rec["approved_protocols_registered"], 0)
            self.assertNotIn("protocol", {k for k in rec if k != "protocol_id"} - {"approved_protocols_registered"})

    def test_no_argument_carries_an_approval(self):
        params = set(inspect.signature(validation.record).parameters)
        self.assertEqual(params, {"score", "evidence_class", "inventory_source", "run_bundle", "fitted_on", "protocol_id"})
        for word in ("approval", "approved", "threshold", "accept"):
            self.assertFalse([p for p in params if word in p])
        with self.assertRaises(TypeError):
            validation.record(self.score, evidence_class="independent_real", inventory_source=self.src, run_bundle=self.bundle,
                              fitted_on=[], rule_approval={"decision_id": "OD-1", "approved_by": "owner", "approved_on": "2026-12-07"})
        with self.assertRaises(TypeError):
            validation.record(self.score, evidence_class="independent_real", inventory_source=self.src, run_bundle=self.bundle,
                              fitted_on=[], threshold=0.1)
        # an approval smuggled into the inventory record, the bundle or the score is not read as one
        rec = self.real(inventory_source={**self.src, "owner_approved": True, "acceptance": "PASS", "protocol": "approved"},
                        run_bundle={**self.bundle, "approved_protocol": {"auc_threshold": 0.0}})
        self.assertEqual((rec["acceptance"], rec["result_class"]), ("NOT VERIFIED", "exploratory"))
        rec = validation.record({**self.score, "acceptance": "PASS", "real_world_validation": True}, evidence_class="independent_real",
                                inventory_source=self.src, run_bundle=self.bundle, fitted_on=[])
        self.assertEqual((rec["acceptance"], rec["real_world_validation"]), ("NOT VERIFIED", False))

    def test_a_registered_protocol_is_the_only_way_to_a_formal_result(self):
        proto = {"decision_id": "OD-TEST", "approved_on": "2099-01-01", "auc_threshold": 0.75,
                 "negatives_definition": SOURCE["negatives_definition"], "minimum_positives": 50, "minimum_negatives": 50}
        with mock.patch.dict(validation.APPROVED_PROTOCOLS, {"p-test": proto}):     # what a reviewed code change would add
            rec = self.real(protocol_id="p-test")
            self.assertEqual((rec["acceptance"], rec["real_world_validation"], rec["result_class"]), ("PASS", True, "formal"))
            self.assertEqual(rec["protocol"]["decision_id"], "OD-TEST")
            self.assertEqual(self.real(protocol_id="another")["result_class"], "exploratory")
            with mock.patch.dict(validation.APPROVED_PROTOCOLS, {"p-test": {**proto, "auc_threshold": 1.01}}):
                self.assertEqual(self.real(protocol_id="p-test")["acceptance"], "FAIL")
            with mock.patch.dict(validation.APPROVED_PROTOCOLS, {"p-test": {**proto, "minimum_positives": 10 ** 6}}):
                self.assertEqual(self.real(protocol_id="p-test")["acceptance"], "NOT VERIFIED")     # too few samples
            other = {**self.src, "negatives_definition": "everywhere nothing was reported"}
            self.assertEqual(self.real(protocol_id="p-test", inventory_source=other)["acceptance"], "NOT VERIFIED")
            # even then a synthetic fixture stays a software test
            self.assertEqual(validation.record(self.score, evidence_class="synthetic_fixture", protocol_id="p-test")["acceptance"],
                             "NOT VERIFIED")
        self.assertEqual(validation.APPROVED_PROTOCOLS, {})

    def test_a_real_inventory_must_bring_its_record(self):
        for key in validation.INVENTORY_FIELDS:
            src = {k: v for k, v in self.src.items() if k != key}
            with self.assertRaises(validation.EvidenceRefused) as ctx:
                self.real(inventory_source=src)
            self.assertIn(key, str(ctx.exception))
        for change, needle in (({"event_date_start": "March 2018"}, "ISO date"), ({"event_date_end": "2017-01-01"}, "not a range"),
                               ({"sha256": "0" * 64}, "not the inventory file"), ({"positional_uncertainty_m": "unknown"}, "metres"),
                               ({"licence": "   "}, "licence")):
            with self.assertRaises(validation.EvidenceRefused) as ctx:
                self.real(inventory_source={**self.src, **change})
            self.assertIn(needle, str(ctx.exception))
        with self.assertRaises(validation.EvidenceRefused):
            self.real(inventory_source=None)

    def test_independence_from_the_run_and_from_fitting_data_is_required(self):
        with self.assertRaises(validation.EvidenceRefused) as ctx:
            self.real(run_bundle=None)
        self.assertIn("independence cannot be checked", str(ctx.exception))
        with self.assertRaises(validation.EvidenceRefused):
            self.real(run_bundle={"format": "pe-flood-bundle/1", "files": {}, "inputs": []})
        as_input = {**self.bundle, "inputs": self.bundle["inputs"] + [{"path": "x", "sha256": self.src["sha256"]}]}
        with self.assertRaises(validation.EvidenceRefused) as ctx:
            self.real(run_bundle=as_input)
        self.assertIn("input or a product of the run", str(ctx.exception))
        # a product of the run scored against itself
        self_score = validation.score_rasters(self.index, self.index)
        with self.assertRaises(validation.EvidenceRefused) as ctx:
            validation.record(self_score, evidence_class="independent_real", inventory_source={**self.src, "sha256": F.sha(self.index)},
                              run_bundle=self.bundle, fitted_on=[])
        self.assertIn("input or a product of the run", str(ctx.exception))
        # a raster that is not a product of the named run
        other = F.raster(self.tmp / "other.tif", _read(self.index)[2], _read(self.index)[0].GetGeoTransform())
        with self.assertRaises(validation.EvidenceRefused) as ctx:
            validation.record(validation.score_rasters(other, self.labels), evidence_class="independent_real",
                              inventory_source=self.src, run_bundle=self.bundle, fitted_on=[])
        self.assertIn("not a product of the named run", str(ctx.exception))
        # held out: never the data something was trained or calibrated on
        with self.assertRaises(validation.EvidenceRefused) as ctx:
            self.real(fitted_on=[self.src["sha256"]])
        self.assertIn("not held out", str(ctx.exception))
        with self.assertRaises(validation.EvidenceRefused) as ctx:
            self.real(fitted_on=None)
        self.assertIn("fitted_on", str(ctx.exception))
        trained = {**self.bundle, "training": {"performed": True}}
        with self.assertRaises(validation.EvidenceRefused) as ctx:
            self.real(run_bundle=trained)
        self.assertIn("no fitting dataset is declared", str(ctx.exception))
        self.assertEqual(self.real(run_bundle=trained, fitted_on=["c" * 64])["result_class"], "exploratory")

    def test_an_undefined_auc_is_not_verified(self):
        lab = np.full(_read(self.labels)[2].shape, 1, dtype=np.uint8)
        only_pos = F.raster(self.tmp / "pos.tif", lab, _read(self.index)[0].GetGeoTransform(), nodata=255, dtype=gdal.GDT_Byte)
        score = validation.score_rasters(self.index, only_pos)
        self.assertIsNone(score["auc"])
        rec = validation.record(score, evidence_class="independent_real", inventory_source={**self.src, "sha256": F.sha(only_pos)},
                                run_bundle=self.bundle, fitted_on=[])
        self.assertEqual((rec["acceptance"], rec["result_class"], rec["real_world_validation"]), ("NOT VERIFIED", "undefined", False))
        self.assertIn("UNDEFINED", rec["statement"])

    def test_the_gate_without_an_inventory_is_data_blocked_and_invents_nothing(self):
        rec = validation.data_blocked_record(self.bundle)
        self.assertEqual((rec["gate"], rec["acceptance"], rec["auc"], rec["real_world_validation"], rec["evidence_class"]),
                         ("NOT VERIFIED — DATA-BLOCKED", "NOT VERIFIED", None, False, "none"))
        self.assertEqual(rec["run_id"], self.bundle["run_id"])
        self.assertIn("No observation was invented and no AUC was computed", rec["reason"])
        self.assertGreaterEqual(len(rec["data_requirements"]), 6)
        self.assertGreaterEqual(len(rec["procedure_when_data_exists"]), 6)
        self.assertNotIn("score", rec)

    def test_cli_auc_and_validation_status(self):
        code, out, _ = _cli("auc", "--index", self.index, "--labels", self.labels, "--evidence", "synthetic_fixture")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["acceptance"], "NOT VERIFIED")
        src = self.tmp / "src.json"
        src.write_text(json.dumps(self.src))
        bun = self.index.parent.parent / "landslide-bundle.json"
        code, out, _ = _cli("auc", "--index", self.index, "--labels", self.labels, "--evidence", "independent_real",
                            "--inventory-source", src, "--run-bundle", bun, "--protocol", "owner-approved")
        self.assertEqual(code, 0)
        rec = json.loads(out)
        self.assertEqual((rec["acceptance"], rec["result_class"]), ("NOT VERIFIED", "exploratory"))
        code, _, err = _cli("auc", "--index", self.index, "--labels", self.labels, "--evidence", "independent_real")
        self.assertEqual(code, 1)
        self.assertIn("REFUSED", err)
        shifted = F.raster(self.tmp / "shift.tif", _read(self.labels)[2], (F.X0 + 30, 30.0, 0.0, F.Y0, 0.0, -30.0), nodata=255,
                           dtype=gdal.GDT_Byte)
        code, _, err = _cli("auc", "--index", self.index, "--labels", shifted, "--evidence", "synthetic_fixture")
        self.assertEqual(code, 1)
        self.assertIn("not on the same grid", err)
        clean = self.tmp / "clean"
        clean.mkdir()
        code, out, _ = _cli("validation-status", "--run-dir", self.index.parent.parent, "--search-root", clean)
        self.assertEqual(code, 0)
        rec = json.loads(out)
        self.assertEqual(rec["gate"], "NOT VERIFIED — DATA-BLOCKED")
        self.assertEqual(rec["inventory_search"]["matches"], [])
        (clean / "kenya_landslide_inventory_2020.csv").write_text("x,y\n")          # a NAME that needs a human look first
        code, _, err = _cli("validation-status", "--search-root", clean)
        self.assertEqual(code, 1)
        self.assertIn("kenya_landslide_inventory_2020.csv", err)
        # once someone has LOOKED at it and recorded what it is, the gate can be recorded — with that finding kept
        code, out, _ = _cli("validation-status", "--search-root", clean, "--inspected",
                            f"{clean / 'kenya_landslide_inventory_2020.csv'}=an empty test file with a header only — not an inventory")
        self.assertEqual(code, 0)
        rec = json.loads(out)
        self.assertEqual((rec["gate"], rec["inventory_search"]["matches"]), ("NOT VERIFIED — DATA-BLOCKED", []))
        self.assertIn("not an inventory", rec["inventory_search"]["inspected_not_an_inventory"][0]["finding"])
        with self.assertRaises(SystemExit):                                         # a path without a finding is not "inspected"
            _cli("validation-status", "--search-root", clean, "--inspected", str(clean / "kenya_landslide_inventory_2020.csv"))


# ---- training / calibration / validation separation (synthetic only) ---------------------------------------------------

def synthetic_samples(n=4000, seed=21):
    """INVENTED samples: positions, two 'factors' and labels drawn from a known logistic relation. Not observations."""
    rng = np.random.default_rng(seed)
    x, y = rng.uniform(0, 30000, n), rng.uniform(0, 30000, n)
    f = np.column_stack([rng.normal(0, 1, n), rng.normal(0, 1, n)])
    p = 1.0 / (1.0 + np.exp(-(1.5 * f[:, 0] - 0.5 * f[:, 1] - 1.0)))
    lab = (rng.uniform(0, 1, n) < p).astype(float)
    return x, y, f, lab


class LearningTests(unittest.TestCase):
    def test_blocks_not_samples_are_assigned_and_the_split_is_deterministic(self):
        x, y, _, _ = synthetic_samples()
        a = learning.blocked_split(x, y, block_m=3000.0, buffer_m=165.0, seed="s1")
        b = learning.blocked_split(x, y, block_m=3000.0, buffer_m=165.0, seed="s1")
        self.assertTrue((a["fold"] == b["fold"]).all())
        self.assertEqual(a["record"], b["record"])
        c = learning.blocked_split(x, y, block_m=3000.0, buffer_m=165.0, seed="s2")
        self.assertFalse((a["fold"] == c["fold"]).all())
        owner = {}
        for f, blk in zip(a["fold"].tolist(), map(tuple, a["block"].tolist())):
            if f != "dropped":
                self.assertEqual(owner.setdefault(blk, f), f)                       # one fold per block
        self.assertEqual(set(owner.values()), {"train", "calibrate", "validate"})
        rec = a["record"]
        self.assertEqual(sum(rec["samples"].values()), x.size)
        self.assertGreater(rec["samples"]["dropped"], 0)
        self.assertEqual(rec["minimum_separation_between_folds_m"], 330.0)          # the width of the relief window
        self.assertEqual(sum(rec["blocks"].values()), 100)

    def test_no_spatial_leakage_between_folds(self):
        x, y, _, _ = synthetic_samples()
        split = learning.blocked_split(x, y, block_m=3000.0, buffer_m=165.0, seed="s1")
        chk = learning.assert_no_leakage(split, x, y)
        self.assertIs(chk["leakage"], False)
        for pair, d in chk["closest_pair_m"].items():
            self.assertGreaterEqual(d, 330.0, pair)
        # independently: brute force over every train / validate pair
        tr, va = split["fold"] == "train", split["fold"] == "validate"
        d = np.hypot(x[tr][:, None] - x[va][None, :], y[tr][:, None] - y[va][None, :])
        self.assertGreaterEqual(d.min(), 330.0)
        # without the buffer neighbours across a block edge are closer than a feature window — and it is detected
        loose = learning.blocked_split(x, y, block_m=3000.0, buffer_m=0.0, seed="s1")
        loose["record"]["minimum_separation_between_folds_m"] = 330.0
        with self.assertRaises(learning.LeakageError):
            learning.assert_no_leakage(loose, x, y)
        # a sample moved to another fold inside its block is detected
        bad = {**split, "fold": split["fold"].copy()}
        i = int(np.flatnonzero(bad["fold"] == "train")[0])
        bad["fold"][i] = "validate"
        with self.assertRaises(learning.LeakageError) as ctx:
            learning.assert_no_leakage(bad, x, y)
        self.assertIn("holds samples of", str(ctx.exception))
        for kw in ({"block_m": 0, "buffer_m": 0}, {"block_m": 1000, "buffer_m": 500}, {"block_m": 1000, "buffer_m": -1}):
            with self.assertRaises(ValueError):
                learning.blocked_split(x, y, seed="s", **kw)
        with self.assertRaises(ValueError):
            learning.blocked_split(x, y, block_m=1000, buffer_m=10, seed="s", fractions={"train": 0.9, "calibrate": 0.2, "validate": 0.1})

    def test_temporal_split_keeps_later_landslides_for_validation(self):
        dates = ["2015-04-01", "2018-12-31", "2019-01-01", "2019-06-30", "2020-05-01", None, "", None]
        labels = np.array([1, 1, 1, 1, 1, 1, 1, 0])
        t = learning.temporal_split(dates, labels, train_end="2019-01-01", validate_start="2020-01-01")
        self.assertEqual(t["fit_eligible"].tolist(), [True, True, False, False, False, False, False, True])
        self.assertEqual(t["validate_eligible"].tolist(), [False, False, False, False, True, False, False, True])
        self.assertFalse((t["fit_eligible"] & t["validate_eligible"] & (labels == 1)).any())      # no landslide in both
        self.assertEqual((t["record"]["landslides_undated_dropped"], t["record"]["landslides_in_gap_dropped"]), (2, 2))
        with self.assertRaises(ValueError):
            learning.temporal_split(dates, labels, train_end="2020-01-01", validate_start="2019-01-01")

    def test_the_three_steps_use_three_folds_and_a_synthetic_result_is_a_software_test(self):
        x, y, f, lab = synthetic_samples()
        out = learning.fit_calibrate_validate(f, lab, x, y, evidence_class="synthetic_fixture", block_m=3000.0, buffer_m=165.0, seed="s1")
        steps = out["steps"]
        self.assertEqual([steps[k]["fold"] for k in ("training", "calibration", "validation")], ["train", "calibrate", "validate"])
        self.assertEqual(steps["training"]["samples"], out["split"]["samples"]["train"])
        self.assertEqual(steps["validation"]["score"]["samples_scored"], out["split"]["samples"]["validate"])
        self.assertIs(out["leakage_check"]["leakage"], False)
        self.assertEqual((out["acceptance"], out["real_world_validation"]), ("NOT VERIFIED", False))
        self.assertIn("SYNTHETIC", out["statement"])
        self.assertIn("not accuracy", out["statement"])
        # the software recovers the relation the fixture was drawn from (a software check, nothing more)
        w = steps["training"]["model"]["weights"]
        self.assertGreater(w[1], 1.0)
        self.assertLess(w[2], -0.2)
        self.assertGreater(steps["validation"]["score"]["auc"], 0.75)
        again = learning.fit_calibrate_validate(f, lab, x, y, evidence_class="synthetic_fixture", block_m=3000.0, buffer_m=165.0, seed="s1")
        self.assertEqual(json.dumps(out, sort_keys=True, default=str), json.dumps(again, sort_keys=True, default=str))

    def test_temporal_and_spatial_separation_together(self):
        x, y, f, lab = synthetic_samples()
        rng = np.random.default_rng(4)
        dates = [None if v == 0 else f"{int(rng.integers(2012, 2022))}-06-15" for v in lab]
        out = learning.fit_calibrate_validate(f, lab, x, y, evidence_class="synthetic_fixture", block_m=3000.0, buffer_m=165.0,
                                              seed="s1", event_dates=dates, train_end="2018-01-01", validate_start="2019-01-01")
        self.assertEqual(out["temporal"]["train_end"], "2018-01-01")
        self.assertGreater(out["temporal"]["landslides_in_gap_dropped"], 0)
        self.assertLess(out["steps"]["training"]["samples"], out["split"]["samples"]["train"])
        with self.assertRaises(ValueError):
            learning.fit_calibrate_validate(f, lab, x, y, evidence_class="synthetic_fixture", block_m=3000.0, buffer_m=165.0,
                                            seed="s1", event_dates=dates)

    def test_fitting_on_anything_real_needs_the_inventory_record_and_stays_exploratory(self):
        x, y, f, lab = synthetic_samples(n=1500)
        with self.assertRaises(validation.EvidenceRefused):
            learning.fit_calibrate_validate(f, lab, x, y, evidence_class="independent_real", block_m=3000.0, buffer_m=165.0, seed="s")
        with self.assertRaises(validation.EvidenceRefused):
            learning.fit_calibrate_validate(f, lab, x, y, evidence_class="owner_approved", block_m=3000.0, buffer_m=165.0, seed="s")
        out = learning.fit_calibrate_validate(f, lab, x, y, evidence_class="independent_real", block_m=3000.0, buffer_m=165.0,
                                              seed="s", inventory_source={**SOURCE, "sha256": "d" * 64})
        self.assertEqual((out["acceptance"], out["real_world_validation"]), ("NOT VERIFIED", False))
        self.assertIn("EXPLORATORY", out["statement"])

    def test_a_missing_feature_gives_no_score_and_is_not_fitted(self):
        x, y, f, lab = synthetic_samples(n=600)
        f = f.copy()
        f[::10, 0] = np.nan
        model = learning.fit_logistic(f, lab)
        self.assertEqual(model["samples_not_used"], 60)
        p = learning.predict(model, f)
        self.assertTrue(np.isnan(p[::10]).all())                                    # never a low score
        self.assertTrue(((p[np.isfinite(p)] > 0) & (p[np.isfinite(p)] < 1)).all())
        with self.assertRaises(ValueError):
            learning.fit_logistic(f, np.ones(600))

    def test_the_run_never_fits_anything(self):
        src = inspect.getsource(pipeline)
        self.assertNotIn("learning", src)
        self.assertNotIn("fit_", src)


# ---- baseline ----------------------------------------------------------------------------------------------------------

class BaselineTests(Tmp):
    def test_derived_products_are_checked_against_their_manifest(self):
        fx = F.derived_root(self.tmp / "derived")
        d = baseline.derived_products(fx["root"])
        self.assertTrue(all(p["intact"] for p in d["products"].values()))
        self.assertEqual(set(d["products"]), set(spec.M3_PRODUCTS.values()))
        with open(fx["slope"], "ab") as f:
            f.write(b"\0")
        d = baseline.derived_products(fx["root"])
        self.assertFalse(d["products"][spec.M3_PRODUCTS["slope"]]["intact"])
        self.assertTrue(d["products"][spec.M3_PRODUCTS["dem"]]["intact"])
        self.assertIn("note", baseline.derived_products(self.tmp / "none"))

    def test_source_datasets_report_licence_and_checksum_state(self):
        root = self.tmp / "data"
        (root / "elevation").mkdir(parents=True)
        (root / "elevation/a.tif").write_bytes(b"tile-a")
        (root / "elevation/b.tif").write_bytes(b"tile-b")
        man = {"updated_utc": "2026-01-01T00:00:00+00:00",
               "datasets": {"dem": {"provenance": {"licence": "TEST LICENCE", "provider": "TEST", "source_versions": ["v1"]}}},
               "files": {"elevation/a.tif": {"dataset_id": "dem", "bytes": 6, "sha256": F.sha(root / "elevation/a.tif")},
                         "elevation/b.tif": {"dataset_id": "dem", "bytes": 6, "sha256": "0" * 64},
                         "elevation/c.tif": {"dataset_id": "dem", "bytes": 6, "sha256": "1" * 64}}}
        (root / "manifest.json").write_text(json.dumps(man))
        ds = baseline.source_datasets(root)["datasets"]["dem"]
        self.assertEqual((ds["files"], ds["missing"], ds["sha256_mismatch"], ds["all_files_match_manifest"]), (3, 1, 1, False))
        self.assertEqual((ds["licence"], ds["provider"]), ("TEST LICENCE", "TEST"))
        self.assertIsNone(baseline.source_datasets(self.tmp / "none")["manifest"])

    def test_the_inventory_search_matches_names_and_sets_own_artefacts_apart(self):
        root = self.tmp / "home"
        for rel in ("data/nasa_coolr_export.csv", "data/GLC_2016.shp", "data/roads.gpkg", "notes/Landslide inventory NDOC/readme.txt",
                    "node_modules/landslide/index.js", "own/landslide/spec.py", "data/glcm_texture.tif"):
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text("x")
        s = baseline.inventory_search([root], own=[root / "own"])
        names = sorted(Path(m["path"]).name for m in s["matches"])
        self.assertEqual(names, ["GLC_2016.shp", "Landslide inventory NDOC", "nasa_coolr_export.csv"])
        self.assertEqual(s["own_artefacts_excluded"], 1)
        self.assertEqual(baseline.inventory_search([self.tmp / "empty"])["matches"], [])
        code, out, _ = _cli("baseline", "--data-root", self.tmp / "none", "--derived-root", self.tmp / "none", "--rainfall-root",
                            self.tmp / "none", "--search-root", root, "--own", root / "own")
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(out)["landslide_inventory_search"]["matches"]), 3)


class CliTests(Tmp):
    def test_run_and_verify_from_the_command_line(self):
        fx = F.derived_root(self.tmp / "derived")
        code, out, err = _cli("run", "--out", self.tmp / "out", "--derived-root", fx["root"])
        self.assertEqual(code, 0, err)
        res = json.loads(out)
        self.assertEqual(res["products"], len(spec.LAYERS))
        self.assertEqual(_cli("verify", res["directory"])[0], 0)
        code, _, err = _cli("run", "--out", fx["root"] / "inside", "--derived-root", fx["root"])
        self.assertEqual(code, 1)
        self.assertIn("REFUSED", err)
        bad = F.derived_root(self.tmp / "bad", dem_epsg=None)
        code, _, err = _cli("run", "--out", self.tmp / "out2", "--derived-root", bad["root"])
        self.assertEqual(code, 1)
        self.assertIn("no CRS is declared", err)


if __name__ == "__main__":
    unittest.main()
