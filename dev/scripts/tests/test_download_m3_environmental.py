"""Focused tests of the CHIRPS v3 stage of dev/scripts/download_m3_environmental.py.

    python3 -m unittest discover -s dev/scripts/tests -v

Isolation: every test uses a temporary data root and a local HTTP server on 127.0.0.1 that serves
SYNTHETIC test COGs (small grid, deterministic values) with real HTTP range semantics — single and
multipart ranges, byte accounting per file. Nothing touches the real acquisition data root or the
network, and no synthetic raster is ever registered outside a temporary directory. The real-data
January check is a separate, opt-in test (PE_CHIRPS_REAL_JANUARY=1; see README-m3-environmental.md).
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import struct
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "download_m3_environmental.py"

spec = importlib.util.spec_from_file_location("download_m3_environmental", SCRIPT)
M = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = M                     # dataclasses resolve their module through sys.modules
spec.loader.exec_module(M)

from osgeo import gdal, ogr  # noqa: E402  (system GDAL, as the script itself)

gdal.UseExceptions()
os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"
for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
    os.environ.pop(k, None)

# A small "global" grid with the CHIRPS layout (north-up, origin -180/60), 0.5 degree.
TEST_GRID = M.SourceGrid(720, 240, -180.0, 60.0, 0.5, -0.5, 4326)
TEST_BOUNDS = (35.3, -4.2, 39.7, 0.4)          # a test rectangle; the script derives the real one


def fixture_values(width: int, height: int, seed: int) -> list:
    vals = []
    for y in range(height):
        for x in range(width):
            v = float((x * 7 + y * 13 + seed * 31) % 997) / 3.0
            if (x + y + seed) % 41 == 0:
                v = -9999.0                     # source "no value" cells (not declared as NoData)
            vals.append(v)
    return vals


def write_fixture_cog(path: Path, seed: int, grid=TEST_GRID) -> None:
    mem = gdal.GetDriverByName("MEM").Create("", grid.width, grid.height, 1, gdal.GDT_Float32)
    mem.SetGeoTransform((grid.origin_x, grid.pixel_x, 0.0, grid.origin_y, 0.0, grid.pixel_y))
    srs = gdal.osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    mem.SetProjection(srs.ExportToWkt())
    vals = fixture_values(grid.width, grid.height, seed)
    mem.GetRasterBand(1).WriteRaster(0, 0, grid.width, grid.height, struct.pack(f"<{len(vals)}f", *vals))
    gdal.GetDriverByName("COG").CreateCopy(str(path), mem, options=["BLOCKSIZE=128", "COMPRESS=NONE", "OVERVIEWS=NONE"])
    mem = None


class RangeServer:
    """HTTP server with real Range semantics and per-file byte accounting."""

    def __init__(self, root: Path):
        self.root = root
        self.served: dict = {}          # path -> body bytes sent
        self.requests: list = []        # (method, path, range header, status)
        self.fail: set = set()          # paths answered 500
        self.no_range: set = set()      # paths that ignore Range (200 + full body)
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, head: bool):
                name = self.path.lstrip("/")
                rng = self.headers.get("Range")
                f = outer.root / name
                if name in outer.fail:
                    outer.requests.append((self.command, name, rng, 500))
                    self.send_response(500); self.send_header("Content-Length", "0"); self.end_headers(); return
                if not f.is_file():
                    outer.requests.append((self.command, name, rng, 404))
                    self.send_response(404); self.send_header("Content-Length", "0"); self.end_headers(); return
                data = f.read_bytes()
                total = len(data)
                if rng and name not in outer.no_range:
                    spans = []
                    for part in rng.split("=", 1)[1].split(","):
                        a, b = part.strip().split("-")
                        a = int(a); b = min(int(b) if b else total - 1, total - 1)
                        spans.append((a, b))
                    if len(spans) == 1:
                        a, b = spans[0]
                        body = data[a:b + 1]
                        self.send_response(206)
                        self.send_header("Content-Range", f"bytes {a}-{b}/{total}")
                        self.send_header("Content-Type", "application/octet-stream")
                    else:
                        boundary = "pe-test-boundary"
                        chunks = []
                        for a, b in spans:
                            chunks.append(f"--{boundary}\r\nContent-Type: application/octet-stream\r\n"
                                          f"Content-Range: bytes {a}-{b}/{total}\r\n\r\n".encode() + data[a:b + 1] + b"\r\n")
                        body = b"".join(chunks) + f"--{boundary}--\r\n".encode()
                        self.send_response(206)
                        self.send_header("Content-Type", f"multipart/byteranges; boundary={boundary}")
                    status = 206
                else:
                    body = data
                    status = 200
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Accept-Ranges", "bytes" if name not in outer.no_range else "none")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                outer.requests.append((self.command, name, rng, status))
                if not head:
                    try:
                        self.wfile.write(body)
                        outer.served[name] = outer.served.get(name, 0) + len(body)
                    except (BrokenPipeError, ConnectionResetError):
                        pass

            def do_GET(self):
                self._send(head=False)

            def do_HEAD(self):
                self._send(head=True)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}/"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def tif_gets(self, name=None):
        return [r for r in self.requests if r[0] == "GET" and r[1].endswith(".tif") and (name is None or r[1] == name)]


def month_list(n: int, start=(1981, 1)):
    out, (y, m) = [], start
    for _ in range(n):
        out.append((y, m))
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def make_manifest(base: str, months, files_dir: Path = None, *, sizes=None, hashes=None, extra=None) -> bytes:
    items = []
    for y, m in months:
        key = M.month_key(y, m)
        name = f"chirps-v3.0.{key}.tif"
        f = files_dir / name if files_dir else None
        size = (sizes or {}).get(key) or (f.stat().st_size if f and f.exists() else 1000 + m)
        digest = (hashes or {}).get(key) or (hashlib.sha256(f.read_bytes()).hexdigest() if f and f.exists()
                                             else hashlib.sha256(key.encode()).hexdigest())
        items.append({"month": key, "path": name, "size": size, "sha256": digest,
                      "source": f"https://data.chc.ucsb.edu/products/CHIRPS/v3.0/monthly/global/cogs/chirps-v3.0.{key}.cog",
                      "fetched": "2026-11-07T18:20:12Z", "check": {}})
    doc = {"dataset": "chirps", "release": "v3.0/monthly", "base": base, "generated": "2026-11-14T05:39:27Z",
           "licence": "CC-BY-4.0", "notices": ["test fixture manifest"], "files": len(items), "items": items}
    doc.update(extra or {})
    return json.dumps(doc).encode()


def read_window_values(path: Path, win) -> list:
    ds = gdal.Open(str(path))
    raw = ds.GetRasterBand(1).ReadRaster(win["xoff"], win["yoff"], win["xsize"], win["ysize"], buf_type=gdal.GDT_Float32)
    ds = None
    return list(struct.unpack(f"<{win['xsize'] * win['ysize']}f", raw))


def read_all(path: Path) -> list:
    ds = gdal.Open(str(path))
    raw = ds.GetRasterBand(1).ReadRaster(buf_type=gdal.GDT_Float32)
    n = ds.RasterXSize * ds.RasterYSize
    ds = None
    return list(struct.unpack(f"<{n}f", raw))


UNRELATED = {
    "elevation/copernicus_glo30/Copernicus_DSM_COG_10_S02_00_E036_00_DEM.tif": {
        "dataset_id": "copernicus_dem_glo30_public", "sha256": "a" * 64, "bytes": 1, "immutable_original": True},
    "landcover/worldcover_2021_v200/ESA_WorldCover_10m_2021_v200_S03E036_Map.tif": {
        "dataset_id": "esa_worldcover_2021_v200", "sha256": "b" * 64, "bytes": 2, "immutable_original": True},
    "soil/soilgrids_2/nairobi/clay_0-5cm_mean.tif": {
        "dataset_id": "soilgrids_2", "sha256": "c" * 64, "bytes": 3, "immutable_original": True},
}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pe-chirps-test-"))
        self.root = self.tmp / "data"
        self.root.mkdir()
        self.src = self.tmp / "mirror"
        self.src.mkdir()
        self.server = RangeServer(self.src)
        self.manifest_path = self.root / "manifest.json"
        self.manifest = M.load_manifest(self.manifest_path, self.root)
        self.manifest["files"].update(json.loads(json.dumps(UNRELATED)))
        self.manifest["datasets"].update({"soilgrids_2": {"items": ["soil/soilgrids_2/nairobi/clay_0-5cm_mean.tif"]}})
        M.save_manifest(self.manifest_path, self.manifest)
        self._orig = (M.backoff, M.time.sleep)
        M.backoff = lambda *a, **k: 0.0
        self.addCleanup(self._restore)

    def _restore(self):
        M.backoff = self._orig[0]
        self.server.stop()
        subprocess_chmod(self.tmp)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def fixtures(self, months, seed0=1):
        for i, (y, m) in enumerate(months):
            write_fixture_cog(self.src / f"chirps-v3.0.{M.month_key(y, m)}.tif", seed0 + i)

    def run_stage(self, months, raw=None, **kw):
        raw = raw if raw is not None else make_manifest(self.server.base, months, self.src)
        kw.setdefault("retries", 2)
        kw.setdefault("rate_delay", 0)
        kw.setdefault("timeout", 60)
        return M.run_chirps_stage(self.root, self.manifest, self.manifest_path, months, TEST_BOUNDS,
                                  manifest_url=self.server.base + "manifest.json", retrieval_base=self.server.base,
                                  grid=TEST_GRID, fetch=lambda url: raw, **kw)

    def out(self, y, m) -> Path:
        return self.root / M.CHIRPS_OUTPUT_DIR / f"chirps-v3.0.{M.month_key(y, m)}.tif"

    def rec(self, y, m) -> dict:
        return json.loads(self.manifest_path.read_text())["files"].get(
            (M.CHIRPS_OUTPUT_DIR / f"chirps-v3.0.{M.month_key(y, m)}.tif").as_posix())

    def assert_unrelated_unchanged(self):
        saved = json.loads(self.manifest_path.read_text())
        for k, v in UNRELATED.items():
            self.assertEqual(saved["files"][k], v)
        self.assertEqual(saved["datasets"]["soilgrids_2"], {"items": ["soil/soilgrids_2/nairobi/clay_0-5cm_mean.tif"]})


def subprocess_chmod(path: Path):
    for p in path.rglob("*"):
        try:
            os.chmod(p, 0o755 if p.is_dir() else 0o644)
        except OSError:
            pass


# ---- A. manifest completeness and correctness -------------------------------------------------

class TestMirrorManifest(unittest.TestCase):
    BASE = M.CHIRPS_MIRROR_BASE

    def test_default_range_resolves_to_550_months(self):
        months = list(M.chirps_months())
        self.assertEqual(len(months), 550)
        self.assertEqual((months[0], months[-1]), ((1981, 1), (2026, 10)))
        entries, meta = M.parse_mirror_manifest(make_manifest(self.BASE, months), months, self.BASE)
        self.assertEqual(len(entries), 550)
        self.assertEqual((meta["first_month"], meta["last_month"]), ("1981.01", "2026.10"))
        for key, e in entries.items():
            self.assertEqual(e["path"], f"chirps-v3.0.{key}.tif")
            self.assertGreater(e["size"], 0)
            self.assertRegex(e["sha256"], r"^[0-9a-f]{64}$")

    @unittest.skipUnless(os.environ.get("PE_CHIRPS_MIRROR_MANIFEST"), "set PE_CHIRPS_MIRROR_MANIFEST to a downloaded copy")
    def test_real_mirror_manifest_covers_the_default_range(self):
        raw = Path(os.environ["PE_CHIRPS_MIRROR_MANIFEST"]).read_bytes()
        months = list(M.chirps_months())
        entries, meta = M.parse_mirror_manifest(raw, months, self.BASE)
        self.assertEqual(len(entries), 550)
        self.assertEqual(meta["items"], 550)
        self.assertEqual(entries["1981.01"]["sha256"], "1547ec371a1fed13c53bcdf9639cc7275bd76bcd08849e0711cebb2a21274fc6")
        self.assertEqual(entries["1981.01"]["size"], 30142896)
        self.assertTrue(all(e["source"].startswith("https://data.chc.ucsb.edu/") for e in entries.values()))

    def _reject(self, raw, pattern, months=None):
        months = months or month_list(3)
        with self.assertRaises(M.MirrorManifestError) as ctx:
            M.parse_mirror_manifest(raw, months, self.BASE)
        self.assertRegex(str(ctx.exception), pattern)

    def _mutated(self, fn, months=None):
        doc = json.loads(make_manifest(self.BASE, months or month_list(3)))
        fn(doc)
        return json.dumps(doc).encode()

    def test_missing_requested_month_is_rejected(self):
        self._reject(make_manifest(self.BASE, month_list(3)), r"1 requested month.*1981\.04", month_list(4))

    def test_malformed_entries_are_rejected_together(self):
        def bad(doc):
            doc["items"][0]["sha256"] = "XYZ"
            doc["items"][1]["size"] = 0
            doc["items"][2]["path"] = "chirps-v3.0.1981.03.tiff"
        raw = self._mutated(bad)
        with self.assertRaises(M.MirrorManifestError) as ctx:
            M.parse_mirror_manifest(raw, month_list(3), self.BASE)
        msg = str(ctx.exception)
        self.assertIn("1981.01: invalid sha256", msg)
        self.assertIn("1981.02: invalid size", msg)
        self.assertIn("1981.03: filename", msg)

    def test_other_invalid_values(self):
        cases = [
            (lambda d: d["items"][0].update(sha256="A" * 64), r"invalid sha256"),          # upper-case is not the published form
            (lambda d: d["items"][0].update(sha256="a" * 63), r"invalid sha256"),
            (lambda d: d["items"][0].update(size=True), r"invalid size"),
            (lambda d: d["items"][0].update(size="30142896"), r"invalid size"),
            (lambda d: d["items"][0].update(month="1981.13"), r"invalid month"),
            (lambda d: d["items"].append(dict(d["items"][0])), r"listed more than once"),
            (lambda d: d.update(files=999), r"declares 999 files"),
            (lambda d: d.update(dataset="era5"), r"dataset is 'era5'"),
            (lambda d: d.update(release="v2.0/monthly"), r"release is"),
            (lambda d: d.update(base="https://elsewhere.example/"), r"differs from the configured retrieval base"),
            (lambda d: d["items"][0].update(source="http://insecure.example/x"), r"not an https URL"),
            (lambda d: d.pop("items"), r"no 'items' list"),
        ]
        for fn, pat in cases:
            with self.subTest(pat=pat):
                self._reject(self._mutated(fn), pat)
        self._reject(b"{not json", r"not valid JSON")
        self._reject(b"[]", r"not a JSON object")

    def test_month_option_parsing(self):
        self.assertEqual(M.parse_month("2026.10", "--chirps-end"), (2026, 10))
        for bad in ("2026-10", "2026.13", "26.10", "2026.1", ""):
            with self.subTest(bad=bad), self.assertRaises(M.AcquisitionError):
                M.parse_month(bad, "--chirps-end")
        self.assertEqual(len(list(M.chirps_months((2026, 1), (2026, 10)))), 10)


# ---- B. extent and window ------------------------------------------------------------------

class TestWindow(unittest.TestCase):
    def test_extent_is_derived_from_the_geometries(self):
        def box(w, s, e, n):
            return ogr.CreateGeometryFromWkt(f"POLYGON(({w} {s},{e} {s},{e} {n},{w} {n},{w} {s}))")
        extents = {"A": box(36.6, -1.5, 37.1, -1.1), "B": box(39.5, -4.3, 39.8, -3.9), "C": box(35.2, -1.2, 36.6, 0.45)}
        self.assertEqual(M.combined_bounds(extents), (35.2, -4.3, 39.8, 0.45))
        src = SCRIPT.read_text()
        for literal in ("35.225106", "39.787394", "-4.265717", "0.449010"):
            self.assertNotIn(literal, src, "the processing extent must not be hardcoded")

    def test_window_covers_with_whole_source_pixels(self):
        win = M.source_window(M.CHIRPS_GRID, (35.225106, -4.265717, 39.787394, 0.449010))
        self.assertEqual((win["xoff"], win["yoff"], win["xsize"], win["ysize"]), (4304, 1191, 92, 95))
        w, s, e, n = win["bounds"]
        self.assertTrue(w <= 35.225106 and s <= -4.265717 and e >= 39.787394 and n >= 0.449010)
        px = M.CHIRPS_GRID.pixel_x
        self.assertTrue(35.225106 - w < px and e - 39.787394 < px and n - 0.449010 < px and -4.265717 - s < px)
        self.assertEqual(win["geotransform"][1], px)                       # native resolution, unchanged

    def test_aligned_bounds_add_no_extra_pixel_and_out_of_grid_is_refused(self):
        win = M.source_window(TEST_GRID, (35.0, -4.0, 40.0, 0.5))
        self.assertEqual((win["xsize"], win["ysize"]), (10, 9))
        with self.assertRaises(M.AcquisitionError):
            M.source_window(TEST_GRID, (179.8, 0, 180.6, 1))
        with self.assertRaises(M.AcquisitionError):
            M.source_window(TEST_GRID, (36, 1, 35, 2))


# ---- B/C. extraction, validation, provenance, resume, failures -----------------------------------

class TestStage(Base):
    def test_extracts_months_by_range_reads_with_unchanged_values_and_full_provenance(self):
        months = month_list(3)
        self.fixtures(months)
        totals = self.run_stage(months)
        self.assertEqual((totals["success"], totals["failed"], totals["failed_months"]), (3, 0, []))
        win = M.source_window(TEST_GRID, TEST_BOUNDS)
        for (y, m) in months:
            out = self.out(y, m)
            self.assertTrue(out.is_file())
            self.assertEqual(out.parent.name, "monthly_m3_extent")
            src = self.src / out.name
            self.assertEqual(read_all(out), read_window_values(src, win))      # values copied unchanged
            ds = gdal.Open(str(out))
            self.assertEqual(ds.GetRasterBand(1).GetNoDataValue(), -9999.0)
            self.assertEqual(list(ds.GetGeoTransform()), win["geotransform"])
            self.assertEqual((ds.RasterXSize, ds.RasterYSize), (win["xsize"], win["ysize"]))
            ds = None
            r = self.rec(y, m)
            self.assertEqual(r["sha256"], hashlib.sha256(out.read_bytes()).hexdigest())
            self.assertEqual(r["bytes"], out.stat().st_size)
            c = r["chirps"]
            for k in M._REQUIRED_PROVENANCE:
                self.assertIn(k, c)
            self.assertEqual(c["mirror_published_source_sha256"], hashlib.sha256(src.read_bytes()).hexdigest())
            self.assertTrue(c["source_sha256_verification"].startswith("MIRROR_PUBLISHED_NOT_LOCALLY_VERIFIED"))
            self.assertNotEqual(c["mirror_published_source_sha256"], r["sha256"])
            self.assertIn("BaobabTech", c["retrieval_provider"])
            self.assertIn("not endorsed", c["retrieval_provider"])
            self.assertTrue(c["upstream_url"].startswith("https://data.chc.ucsb.edu/"))
            self.assertEqual(c["retrieval_url"], self.server.base + out.name)
            self.assertEqual(c["crs"], "EPSG:4326")
            self.assertEqual(c["nodata"], -9999.0)
            self.assertEqual(c["extraction"]["processing_bounds_wgs84"], list(TEST_BOUNDS))
            self.assertTrue(c["remote_size_check"]["matches_mirror_published_size"])
            # range reads only: GDAL's own count and the server's both below the source file size
            net = c["extraction"]["network"]
            self.assertIsNotNone(net)
            self.assertLess(net["downloaded_bytes"], src.stat().st_size)
            self.assertLess(self.server.served[out.name], src.stat().st_size)
            self.assertTrue(all(st == 206 for meth, n, rng, st in self.server.tif_gets(out.name)))
        ds = json.loads(self.manifest_path.read_text())["datasets"][M.CHIRPS_DATASET_ID]
        self.assertEqual(ds["status"], "COMPLETE_FOR_REQUESTED_MONTHS")
        self.assertEqual(ds["verified_months"], 3)
        self.assertTrue((self.root / ds["mirror_manifest"]["saved_copy"]).is_file())
        self.assert_unrelated_unchanged()

    def test_second_run_skips_verified_months_without_network_reads(self):
        months = month_list(3)
        self.fixtures(months)
        self.run_stage(months)
        before = json.loads(self.manifest_path.read_text())["files"]
        n = len(self.server.tif_gets())
        totals = self.run_stage(months)
        self.assertEqual((totals["skipped_verified"], totals["rebuilt"], totals["failed"]), (3, 0, 0))
        self.assertEqual(len(self.server.tif_gets()), n)                    # no tif request at all
        after = json.loads(self.manifest_path.read_text())["files"]
        self.assertEqual({k: after[k] for k in before}, before)

    def test_corrupt_or_unrecorded_or_tampered_outputs_are_rebuilt(self):
        months = month_list(4)
        self.fixtures(months)
        self.run_stage(months)
        o1, o2, o3, o4 = (self.out(*m) for m in months)
        for o in (o1, o2):
            os.chmod(o, 0o644)
        o1.write_bytes(o1.read_bytes()[: o1.stat().st_size // 2])              # truncated
        m = json.loads(self.manifest_path.read_text())
        m["files"][(M.CHIRPS_OUTPUT_DIR / o2.name).as_posix()]["sha256"] = "0" * 64   # record no longer matches
        del m["files"][(M.CHIRPS_OUTPUT_DIR / o3.name).as_posix()]                    # file without a record
        self.manifest = m
        M.save_manifest(self.manifest_path, m)
        os.chmod(o4, 0o644)
        o4.unlink()                                                                   # record without a file
        (o1.parent / (o1.name + ".tmp-99999")).write_bytes(b"leftover")              # interrupted temporary
        totals = self.run_stage(months)
        self.assertEqual((totals["success"], totals["rebuilt"], totals["failed"]), (4, 3, 0))
        for (y, mo) in months:
            out = self.out(y, mo)
            self.assertEqual(self.rec(y, mo)["sha256"], hashlib.sha256(out.read_bytes()).hexdigest())
        self.assertEqual(len(list(o1.parent.glob(o1.name + ".invalid-*"))), 1)
        self.assertEqual(list(o1.parent.glob("*.tmp-*")), [])
        self.assert_unrelated_unchanged()

    def test_mirror_file_change_triggers_rebuild(self):
        months = month_list(1)
        self.fixtures(months)
        self.run_stage(months)
        write_fixture_cog(self.src / self.out(1981, 1).name, seed=77)       # the mirror republished the month
        totals = self.run_stage(months)
        self.assertEqual(totals["rebuilt"], 1)
        win = M.source_window(TEST_GRID, TEST_BOUNDS)
        self.assertEqual(read_all(self.out(1981, 1)), read_window_values(self.src / self.out(1981, 1).name, win))

    def test_failed_month_is_reported_and_does_not_touch_verified_months(self):
        months = month_list(3)
        self.fixtures(months)
        self.run_stage(months[:1])
        rec1 = self.rec(1981, 1)
        self.server.fail.add("chirps-v3.0.1981.02.tif")
        totals = self.run_stage(months)
        self.assertEqual(totals["failed_months"], ["1981.02"])
        self.assertEqual(totals["success"], 2)
        self.assertFalse(self.out(1981, 2).exists())
        self.assertIsNone(self.rec(1981, 2))
        self.assertEqual(self.rec(1981, 1), rec1)
        self.assertIsNotNone(self.rec(1981, 3))
        self.assertEqual(list(self.out(1981, 1).parent.glob("*.tmp-*")), [])
        ds = json.loads(self.manifest_path.read_text())["datasets"][M.CHIRPS_DATASET_ID]
        self.assertEqual(ds["status"], "PARTIAL_UNTIL_EVERY_REQUESTED_MONTH_IS_VERIFIED")
        self.assert_unrelated_unchanged()

    def test_circuit_breaker_defers_later_months(self):
        months = month_list(5)
        self.fixtures(months[:1] + months[4:])
        raw = make_manifest(self.server.base, months, self.src)               # 1981.02-04 absent on the mirror (404)
        totals = self.run_stage(months, raw=raw)
        self.assertEqual(totals["failed_months"], ["1981.02", "1981.03", "1981.04"])
        self.assertEqual(totals["deferred_months"], ["1981.05"])
        self.assertIsNotNone(self.rec(1981, 1))
        self.assertIsNone(self.rec(1981, 5))

    def test_server_ignoring_ranges_is_refused_without_whole_file_reads(self):
        months = month_list(1)
        self.fixtures(months)
        name = self.out(1981, 1).name
        self.server.no_range.add(name)
        totals = self.run_stage(months)
        self.assertEqual(totals["failed_months"], ["1981.01"])
        self.assertFalse(self.out(1981, 1).exists())
        # only the 1-byte probes were attempted; gdal_translate never ran against this server
        self.assertTrue(all(rng == "bytes=0-0" for meth, n, rng, st in self.server.tif_gets(name)))

    def test_remote_size_must_equal_the_published_size(self):
        months = month_list(1)
        self.fixtures(months)
        raw = make_manifest(self.server.base, months, self.src, sizes={"1981.01": 12345})
        totals = self.run_stage(months, raw=raw)
        self.assertEqual(totals["failed_months"], ["1981.01"])
        self.assertIsNone(self.rec(1981, 1))

    def test_malformed_manifest_changes_nothing(self):
        months = month_list(2)
        self.fixtures(months)
        before = self.manifest_path.read_bytes()
        raw = make_manifest(self.server.base, months[:1], self.src)          # 1981.02 missing
        with self.assertRaises(M.MirrorManifestError):
            self.run_stage(months, raw=raw)
        self.assertFalse((self.root / M.CHIRPS_OUTPUT_DIR).exists())
        self.assertEqual(self.manifest_path.read_bytes(), before)
        self.assertEqual(self.server.tif_gets(), [])


@unittest.skipUnless(os.environ.get("PE_CHIRPS_REAL_JANUARY") == "1",
                     "opt-in network test: PE_CHIRPS_REAL_JANUARY=1 (and /tmp/chirps-v3.0.1981.01.tif present)")
class TestRealJanuary(unittest.TestCase):
    """Remote January 1981 crop from the real mirror vs a crop of the locally checksum-verified full file."""

    FULL = Path(os.environ.get("PE_CHIRPS_FULL_JANUARY", "/tmp/chirps-v3.0.1981.01.tif"))
    SHA = "1547ec371a1fed13c53bcdf9639cc7275bd76bcd08849e0711cebb2a21274fc6"
    BOUNDS = tuple(float(v) for v in os.environ.get("PE_CHIRPS_BOUNDS", "35.225106,-4.265717,39.787394,0.449010").split(","))

    def test_remote_crop_equals_local_crop_of_verified_full_file(self):
        self.assertEqual(hashlib.sha256(self.FULL.read_bytes()).hexdigest(), self.SHA)
        tmp = Path(tempfile.mkdtemp(prefix="pe-chirps-real-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        win = M.source_window(M.CHIRPS_GRID, self.BOUNDS)
        url = M.CHIRPS_MIRROR_BASE + "chirps-v3.0.1981.01.tif"
        self.assertEqual(M.probe_range(url, 30142896), 30142896)
        ex = M.extract_remote_window(url, tmp / "remote.tif", win)
        self.assertLess(ex["network"]["downloaded_bytes"], 30142896)
        import subprocess
        subprocess.run(["gdal_translate", "-q", "-of", "GTiff", "-ot", "Float32", "-srcwin", str(win["xoff"]),
                        str(win["yoff"]), str(win["xsize"]), str(win["ysize"]), "-a_nodata", "-9999", str(self.FULL),
                        str(tmp / "local.tif")], check=True)
        r = M.validate_chirps_crop(tmp / "remote.tif", win)
        l = M.validate_chirps_crop(tmp / "local.tif", win)
        self.assertEqual(r, l)
        self.assertEqual(read_all(tmp / "remote.tif"), read_all(tmp / "local.tif"))
        print("REAL-JANUARY", json.dumps({"window": [win["xoff"], win["yoff"], win["xsize"], win["ysize"]],
                                          "network": ex["network"], "validation": r,
                                          "remote_sha256": hashlib.sha256((tmp / "remote.tif").read_bytes()).hexdigest(),
                                          "local_sha256": hashlib.sha256((tmp / "local.tif").read_bytes()).hexdigest()}))


if __name__ == "__main__":
    unittest.main()
