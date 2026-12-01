"""Tests of dev/rainfall (TAMSAT 3.1 and NASA GPM IMERG V07B).

    cd dev && /usr/bin/python3 -m unittest discover -s rainfall/tests -t . -v

No external service, no external DNS. Provider files are SYNTHETIC with each provider's exact structure
(tests/fixtures.py). Network tests replace three seams of rainfall.fetch — name resolution, the TCP dial and the TLS
wrap — and point them at a local HTTP server that plays the provider hosts, NASA CMR and NASA Earthdata Login; the
policy, redirect, credential, resume, size-limit, processing and validation code is the production code.

Opt-in real-data check: PE_RAINFALL_REAL_TAMSAT=/path/to/rfe2020_01.v3.1.nc (a file downloaded from the provider).
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import logging
import os
import shutil
import socket
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import numpy as np
from osgeo import gdal, ogr

from rainfall import __main__ as cli
from rainfall import fetch, grid, pipeline
from rainfall import providers as P
from rainfall.tests import fixtures as F

gdal.UseExceptions()
logging.getLogger().addHandler(logging.NullHandler())
for _k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
    os.environ.pop(_k, None)
GLOBAL_V4 = "151.101.0.1"
BOUNDS = (35.5, -2.0, 37.0, -1.0)
USER, PASSWORD = "edl-test-user", "EDL-TEST-SECRET-123"


def extent(bounds=BOUNDS):
    ring = ogr.Geometry(ogr.wkbLinearRing)
    x0, y0, x1, y1 = bounds
    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)):
        ring.AddPoint_2D(x, y)
    poly = ogr.Geometry(ogr.wkbPolygon)
    poly.AddGeometry(ring)
    multi = ogr.Geometry(ogr.wkbMultiPolygon)
    multi.AddGeometry(poly)
    return multi, bounds, {"source": "test bounds", "counties": []}


def cells(tif: Path):
    ds = gdal.Open(str(tif))
    gt, a = ds.GetGeoTransform(), ds.GetRasterBand(1).ReadAsArray()
    for r in range(a.shape[0]):
        for c in range(a.shape[1]):
            yield gt[0] + (c + 0.5) * gt[1], gt[3] + (r + 0.5) * gt[5], float(a[r, c])


def unit_of(tif: Path) -> str:
    ds = gdal.Open(str(tif))                       # held: a band must not outlive its dataset (GDAL 3.4 bindings)
    unit = ds.GetRasterBand(1).GetUnitType()
    ds = None
    return unit


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pe-rain-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)


# ---- providers ------------------------------------------------------------------------------------------------------
class Providers(unittest.TestCase):
    def test_limits_are_largest_verified_plus_25_percent_in_whole_mib(self):
        self.assertEqual(P.TAMSAT.download_limit, 8 * P.MIB)     # 6,401,934 B (rfe2010_04) * 1.25 = 8,002,418 B
        self.assertEqual(P.IMERG.download_limit, 24 * P.MIB)     # 19,573,535 B (2016-05) * 1.25 = 24,466,919 B
        for p in P.PROVIDERS.values():
            self.assertGreaterEqual(p.download_limit, p.largest_verified_bytes * 1.25)
            self.assertLess(p.download_limit - P.MIB, p.largest_verified_bytes * 1.25)

    def test_file_names_and_urls_are_the_providers_own(self):
        self.assertEqual(P.TAMSAT.url(2020, 1),
                         "https://gws-access.jasmin.ac.uk/public/tamsat/rfe/data/v3.1/monthly/2020/01/rfe2020_01.v3.1.nc")
        self.assertEqual(P.IMERG.url(2020, 2), "https://gpm1.gesdisc.eosdis.nasa.gov/data/GPM_L3/GPM_3IMERGM.07/2020/"
                                               "3B-MO.MS.MRG.3IMERG.20200201-S000000-E235959.02.V07B.HDF5")
        for p in P.PROVIDERS.values():
            fetch.Policy(p.hosts).check(p.url(2020, 1))
            if p.metadata_url(2020, 1):
                fetch.Policy(p.hosts).check(p.metadata_url(2020, 1))

    def test_units_are_kept_and_the_monthly_total_conversion_is_explicit(self):
        self.assertEqual((P.TAMSAT.units, P.IMERG.units), ("mm", "mm/hr"))
        self.assertEqual(P.monthly_total_mm(P.TAMSAT, 81.7, 2020, 1), 81.7)
        self.assertEqual(P.IMERG.to_monthly_total_factor(2020, 1), 744.0)       # 31 days × 24 h
        self.assertEqual(P.IMERG.to_monthly_total_factor(2020, 2), 696.0)       # leap February
        self.assertEqual(P.IMERG.to_monthly_total_factor(2021, 2), 672.0)

    def test_the_providers_are_distinct_layers_and_sources(self):
        self.assertNotEqual(P.TAMSAT.layer, P.IMERG.layer)
        self.assertNotEqual(P.TAMSAT.source_id, P.IMERG.source_id)
        self.assertNotEqual(P.TAMSAT.estimation_method, P.IMERG.estimation_method)
        for p in P.PROVIDERS.values():
            self.assertIn("satellite-derived estimate", p.estimation_method)

    def test_ranges_outside_the_verified_archive_are_refused(self):
        with self.assertRaises(ValueError):
            P.check_range(P.TAMSAT, (1982, 12), (1983, 2))
        with self.assertRaises(ValueError):
            P.check_range(P.IMERG, (2025, 9), (2025, 10))
        with self.assertRaises(ValueError):
            P.parse_month("2020-13")
        self.assertEqual(list(P.months((2019, 11), (2020, 2))), [(2019, 11), (2019, 12), (2020, 1), (2020, 2)])


# ---- grid: reading, orientation, refusal ----------------------------------------------------------------------------
class Grid(Tmp):
    def test_tamsat_crop_is_georeferenced_cell_for_cell(self):
        src = F.tamsat_file(self.tmp / "rfe2020_01.v3.1.nc", 2020, 1)
        out = self.tmp / "t.tif"
        facts = grid.crop(P.TAMSAT, src, out, 2020, 1, BOUNDS)
        n = 0
        for x, y, v in cells(out):
            col = round((x + 19.0125) / 0.0375) - F.TAMSAT_LON0
            row = round((38.025 - y) / 0.0375) - F.TAMSAT_LAT0
            self.assertAlmostEqual(v, F.tamsat_value(row, col), places=3)
            n += 1
        self.assertEqual(n, facts["cells"])
        gt = gdal.Open(str(out)).GetGeoTransform()
        self.assertAlmostEqual(gt[1], 0.0375, places=12)
        self.assertLessEqual(gt[0], BOUNDS[0])
        self.assertGreaterEqual(gt[3], BOUNDS[3])
        self.assertEqual(unit_of(out), "mm")

    def test_a_south_first_tamsat_file_is_flipped_not_mirrored(self):
        src = F.tamsat_file(self.tmp / "rfe2020_01.v3.1.nc", 2020, 1, lat_step=0.0375)
        out = self.tmp / "t.tif"
        grid.crop(P.TAMSAT, src, out, 2020, 1, BOUNDS)
        for x, y, v in cells(out):
            col = round((x + 19.0125) / 0.0375) - F.TAMSAT_LON0
            row = round((38.025 - y) / 0.0375) - F.TAMSAT_LAT0
            self.assertAlmostEqual(v, F.tamsat_value(row, col), places=3)

    def test_imerg_lon_lat_order_is_transposed_and_south_first_is_flipped(self):
        src = F.imerg_file(self.tmp / P.IMERG.file_name(2020, 1), 2020, 1)
        out = self.tmp / "i.tif"
        facts = grid.crop(P.IMERG, src, out, 2020, 1, BOUNDS)
        self.assertEqual(facts["stored_axes"], ["time", "lon", "lat"])
        self.assertEqual(facts["source_file_facts"]["driver"], "HDF5")
        for x, y, v in cells(out):
            i = round((x + 179.95) / 0.1) - F.IMERG_LON0
            j = round((y + 89.95) / 0.1) - F.IMERG_LAT0
            self.assertAlmostEqual(v, F.imerg_value(i, j), places=5)
        self.assertEqual(unit_of(out), "mm/hr")

    def test_fill_and_nan_become_nodata_and_valid_values_are_untouched(self):
        src = F.tamsat_file(self.tmp / "rfe2020_01.v3.1.nc", 2020, 1, nan_cells=[(50, 30)], fill_cells=[(51, 31)])
        out = self.tmp / "t.tif"
        grid.crop(P.TAMSAT, src, out, 2020, 1, BOUNDS)
        a = grid.read_band(out)
        self.assertEqual(int((a == grid.NODATA).sum()), 2)
        self.assertTrue(np.all(np.isfinite(a)))

    def test_wrong_unit_spacing_time_driver_and_bounds_are_refused(self):
        p = self.tmp
        with self.assertRaisesRegex(grid.GridError, "refused, not converted"):
            grid.crop(P.TAMSAT, F.tamsat_file(p / "a.nc", 2020, 1, unit="mm/day"), p / "o.tif", 2020, 1, BOUNDS)
        with self.assertRaisesRegex(grid.GridError, "refused, not converted"):
            grid.crop(P.IMERG, F.imerg_file(p / "b.HDF5", 2020, 1, unit="mm"), p / "o.tif", 2020, 1, BOUNDS)
        with self.assertRaisesRegex(grid.GridError, "is not in 2020-02"):
            grid.crop(P.TAMSAT, F.tamsat_file(p / "c.nc", 2020, 1), p / "o.tif", 2020, 2, BOUNDS)
        with self.assertRaisesRegex(grid.GridError, "cannot be opened as HDF5"):
            grid.crop(P.IMERG, F.tamsat_file(p / "d.nc", 2020, 1), p / "o.tif", 2020, 1, BOUNDS)
        with self.assertRaisesRegex(grid.GridError, "not inside the provider grid"):
            grid.crop(P.TAMSAT, F.tamsat_file(p / "e.nc", 2020, 1), p / "o.tif", 2020, 1, (30.0, -2.0, 37.0, -1.0))
        with self.assertRaises(grid.GridError):                  # a TAMSAT-shaped file is not on IMERG's 0.1° grid
            grid.crop(P.IMERG, F.tamsat_file(p / "f.HDF5", 2020, 1, unit="mm/hr"), p / "o.tif", 2020, 1, BOUNDS)
        self.assertFalse((p / "o.tif").exists())

    @unittest.skipUnless(os.environ.get("PE_RAINFALL_REAL_TAMSAT"), "opt-in: PE_RAINFALL_REAL_TAMSAT=<real file>")
    def test_real_tamsat_file(self):  # pragma: no cover - needs a provider file
        src = Path(os.environ["PE_RAINFALL_REAL_TAMSAT"])
        y, m = int(src.name[3:7]), int(src.name[8:10])
        out = self.tmp / "real.tif"
        facts = grid.crop(P.TAMSAT, src, out, y, m, (35.2279, -4.2681, 39.7847, 0.4514))
        ds = gdal.OpenEx(str(src), gdal.OF_MULTIDIM_RASTER, allowed_drivers=["netCDF"])
        rg = ds.GetRootGroup()
        lat, lon = rg.OpenMDArray("lat").ReadAsArray(), rg.OpenMDArray("lon").ReadAsArray()
        rfe = rg.OpenMDArray("rfe").ReadAsArray()[0]
        for x, yy, v in cells(out):
            i, j = int(np.argmin(abs(lat - yy))), int(np.argmin(abs(lon - x)))
            self.assertLess(abs(lat[i] - yy), 1e-6)
            self.assertLess(abs(lon[j] - x), 1e-6)
            ref = rfe[i, j]
            self.assertEqual(v, grid.NODATA) if ref == -9999 else self.assertAlmostEqual(v, float(ref), places=4)
        self.assertEqual(facts["source_file_facts"]["unit"], "mm")
        # the provider's own file declares the version this tool is for
        self.assertEqual(facts["source_file_facts"]["declared_identity"]["version_check"], "declared: title contains 'Version 3.1'")

    def test_a_file_that_declares_another_product_version_is_refused_and_an_undeclared_one_is_recorded(self):
        ok = grid.crop(P.TAMSAT, F.tamsat_file(self.tmp / "a" / "rfe2020_01.v3.1.nc", 2020, 1), self.tmp / "a.tif", 2020, 1, BOUNDS)
        self.assertEqual(ok["source_file_facts"]["declared_identity"],
                         {"title": F.TAMSAT_TITLE, "version_check": "declared: title contains 'Version 3.1'"})
        # the same name and URL, but the file says it is version 3.0: the name is not the identity
        other = F.tamsat_file(self.tmp / "b" / "rfe2020_01.v3.1.nc", 2020, 1, title="TAMSAT Rainfall Estimate (RFE) - Version 3.0")
        with self.assertRaisesRegex(grid.GridError, "another product or version, refused"):
            grid.crop(P.TAMSAT, other, self.tmp / "b.tif", 2020, 1, BOUNDS)
        self.assertFalse((self.tmp / "b.tif").exists())
        # no title at all: read, and recorded as not declared — never as declared
        bare = F.tamsat_file(self.tmp / "c" / "rfe2020_01.v3.1.nc", 2020, 1, title=None)
        facts = grid.crop(P.TAMSAT, bare, self.tmp / "c.tif", 2020, 1, BOUNDS)
        self.assertIn("not declared", facts["source_file_facts"]["declared_identity"]["version_check"])
        # IMERG: nothing is asserted about a real granule's attributes until one has been read
        self.assertIsNone(P.IMERG.identity_attribute)
        f2 = grid.crop(P.IMERG, F.imerg_file(self.tmp / "d" / P.IMERG.file_name(2020, 1), 2020, 1), self.tmp / "d.tif", 2020, 1, BOUNDS)
        self.assertIn("not asserted", f2["source_file_facts"]["declared_identity"]["version_check"])
        # the crop itself is unchanged by the check: identity lives in the manifest, not in the pixels or the TIFF tags
        self.assertEqual((self.tmp / "a.tif").read_bytes(), (self.tmp / "c.tif").read_bytes())


# ---- network: local server playing the providers ---------------------------------------------------------------------
class Server:
    def __init__(self):
        self.routes, self.requests = {}, []
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a):
                pass

            def _serve(self):
                host = (self.headers.get("Host") or "").split(":")[0]
                outer.requests.append((self.command, host, self.path, dict(self.headers)))
                path = self.path
                route = outer.routes.get((host, path)) or outer.routes.get((host, path.split("?", 1)[0]))
                if route is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                route(self)

            do_GET = do_HEAD = _serve

        class Q(ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                if not isinstance(sys.exc_info()[1], (ConnectionResetError, BrokenPipeError)):
                    super().handle_error(request, client_address)

        self.httpd = Q(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def hosts(self):
        return {h for _, h, _, _ in self.requests}


def body(data: bytes, ranges=True, declare=None, cookie=None, login=None, last_modified=None, etag=None):
    def respond(h):
        if cookie and cookie not in (h.headers.get("Cookie") or ""):
            h.send_response(302)
            h.send_header("Location", login)
            h.send_header("Content-Length", "0")
            h.end_headers()
            return
        rng = h.headers.get("Range")
        cond = h.headers.get("If-Range")
        if cond is not None and cond not in (etag, last_modified):
            rng = None                                   # RFC 9110 §13.1.5: the validator does not match — the whole file
        if ranges and rng and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            start, end = int(a), (int(b) if b else len(data) - 1)
            h.send_response(206)
            h.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
            part = data[start:end + 1]
        else:
            h.send_response(200)
            part = data
        h.send_header("Content-Length", str(declare if declare is not None else len(part)))
        if last_modified:
            h.send_header("Last-Modified", last_modified)
        if etag:
            h.send_header("ETag", etag)
        h.end_headers()
        if h.command != "HEAD":
            h.wfile.write(part)
    return respond


def redirect(location):
    def respond(h):
        h.send_response(302)
        h.send_header("Location", location)
        h.send_header("Content-Length", "0")
        h.end_headers()
    return respond


class Net(Tmp):
    def setUp(self):
        super().setUp()
        self.server = Server()
        self.addCleanup(self.server.close)
        self.dns = {h: [GLOBAL_V4] for p in P.PROVIDERS.values() for h in p.hosts}
        self.dialled = []
        for name, fake in (("_RESOLVE", self._resolve), ("_dial", self._dial), ("_wrap_tls", lambda s, h: s)):
            pt = mock.patch.object(fetch, name, fake)
            pt.start()
            self.addCleanup(pt.stop)
        pt = mock.patch.object(fetch.time, "sleep", lambda s: None)
        pt.start()
        self.addCleanup(pt.stop)

    def _resolve(self, host, port, *a, **k):
        if host not in self.dns:
            raise socket.gaierror(socket.EAI_NONAME, "unknown")
        return [((socket.AF_INET6 if ":" in ip else socket.AF_INET), socket.SOCK_STREAM, 6, "",
                 (ip, port, 0, 0) if ":" in ip else (ip, port)) for ip in self.dns[host]]

    def _dial(self, address, timeout):
        self.dialled.append((address, timeout))
        return socket.create_connection(("127.0.0.1", self.server.port), timeout=timeout)

    def route(self, url, responder):
        u = urllib.parse.urlsplit(url)
        self.server.routes[(u.hostname, u.path + ("?" + u.query if u.query else ""))] = responder


class Policy(Net):
    def test_only_https_exact_hosts_and_prefixes_are_allowed(self):
        pol = fetch.Policy(P.TAMSAT.hosts)
        pol.check(P.TAMSAT.url(2020, 1))
        for bad in ("http://gws-access.jasmin.ac.uk/public/tamsat/rfe/data/v3.1/monthly/2020/01/x.nc",
                    "https://gws-access.jasmin.ac.uk:8443/public/tamsat/rfe/data/v3.1/monthly/x.nc",
                    "https://evil.gws-access.jasmin.ac.uk/public/tamsat/rfe/data/v3.1/monthly/x.nc",
                    "https://gws-access.jasmin.ac.uk.evil.example/public/tamsat/rfe/data/v3.1/monthly/x.nc",
                    "https://gws-access.jasmin.ac.uk/public/other/x.nc",
                    "https://gws-access.jasmin.ac.uk/public/tamsat/rfe/data/v3.1/monthly/../../../x",
                    "https://u:p@gws-access.jasmin.ac.uk/public/tamsat/rfe/data/v3.1/monthly/x.nc",
                    "https://130.246.0.1/public/tamsat/rfe/data/v3.1/monthly/x.nc", "file:///etc/passwd", "",
                    "https://urs.earthdata.nasa.gov/oauth/authorize"):
            with self.subTest(url=bad), self.assertRaises(fetch.Refused):
                pol.check(bad)

    def test_prohibited_addresses_are_refused_before_connecting(self):
        for bad in ("127.0.0.1", "10.1.1.1", "169.254.169.254", "::1", "fd00::1", "::ffff:10.0.0.1", "64:ff9b::a00:1"):
            with self.subTest(address=bad):
                self.dns["gws-access.jasmin.ac.uk"] = [bad]
                with self.assertRaises(fetch.Refused):
                    pipeline.published_size_tamsat(pipeline.session_for(P.TAMSAT), P.TAMSAT.url(2020, 1), 30)
        self.assertEqual(self.dialled, [])

    def test_redirect_off_the_allowlist_is_refused_without_contact(self):
        self.dns["evil.example"] = [GLOBAL_V4]
        self.route(P.TAMSAT.url(2020, 1), redirect("https://evil.example/x.nc"))
        with self.assertRaises(fetch.Refused):
            fetch.download(pipeline.session_for(P.TAMSAT), P.TAMSAT.url(2020, 1), self.tmp / "x.nc",
                           expected_size=10, limit=100)
        self.assertNotIn("evil.example", self.server.hosts())
        self.assertFalse((self.tmp / "x.nc.part").exists())

    def test_the_size_probe_retries_a_transient_failure(self):
        data = b"x" * 4321
        calls = {"n": 0}

        def flaky(h):
            calls["n"] += 1
            if calls["n"] == 1:
                h.send_response(503)
                h.send_header("Content-Length", "0")
                h.end_headers()
            else:
                body(data)(h)
        self.route(P.TAMSAT.url(2020, 1), flaky)
        self.assertEqual(pipeline.published_size_tamsat(pipeline.session_for(P.TAMSAT), P.TAMSAT.url(2020, 1), 30), 4321)
        self.assertEqual(calls["n"], 2)

    def test_tls_stays_verified(self):
        import ssl
        self.assertEqual(fetch._TLS.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(fetch._TLS.check_hostname)


class Download(Net):
    URL = P.TAMSAT.url(2020, 1)

    def test_resume_after_an_interruption(self):
        data = bytes(range(256)) * 400
        part = self.tmp / "f.nc.part"
        part.write_bytes(data[:1000])
        self.route(self.URL, body(data))
        got = fetch.download(pipeline.session_for(P.TAMSAT), self.URL, self.tmp / "f.nc", expected_size=len(data),
                             limit=P.TAMSAT.download_limit)
        self.assertEqual((self.tmp / "f.nc").read_bytes(), data)
        self.assertEqual(got["resumed_from"], 1000)
        self.assertEqual(self.server.requests[-1][3].get("Range"), "bytes=1000-")

    def test_a_resume_is_conditional_and_a_file_replaced_on_the_server_is_restarted_never_spliced(self):
        """An interrupted transfer leaves the partial AND the validator of the response it came from. If the server's
        file is replaced by another of the SAME size before the resume, completing the partial would splice two files
        (TAMSAT publishes no checksum that would catch it): the resume sends If-Range, and the whole new file is taken."""
        old, new = b"A" * 6000, b"B" * 6000
        LM1, LM2 = "Sat, 11 Apr 2020 18:02:10 GMT", "Sun, 12 Apr 2020 09:00:00 GMT"
        state = {"cut": True}

        def first_then_cut(h):                                         # 200, declares 6000 bytes, sends 2500, closes
            if state["cut"]:
                state["cut"] = False
                h.send_response(200)
                h.send_header("Content-Length", "6000")
                h.send_header("Last-Modified", LM1)
                h.end_headers()
                h.wfile.write(old[:2500])
                return
            body(new, last_modified=LM2)(h)                            # the file was replaced meanwhile
        self.route(self.URL, first_then_cut)
        dest = self.tmp / "v.nc"
        got = fetch.download(pipeline.session_for(P.TAMSAT), self.URL, dest, expected_size=6000, limit=8192, retries=3)
        self.assertEqual(dest.read_bytes(), new)                       # the new file, whole — not 2500 old + 3500 new bytes
        resume = self.server.requests[-1][3]
        self.assertEqual((resume.get("Range"), resume.get("If-Range")), ("bytes=2500-", LM1))
        self.assertEqual(got["resumed_from"], 0)                       # nothing of the old partial was kept
        self.assertFalse((self.tmp / "v.nc.part.validator").exists())  # no sidecar is left behind
        self.assertFalse((self.tmp / "v.nc.part").exists())

    def test_an_unchanged_file_is_resumed_with_its_validator_and_an_old_partial_without_one_is_reported(self):
        data = bytes(range(256)) * 40
        for name, validator in (("etag", {"etag": '"abc123"'}), ("lm", {"last_modified": "Sat, 11 Apr 2020 18:02:10 GMT"})):
            with self.subTest(validator=name):
                part = self.tmp / f"{name}.nc.part"
                part.write_bytes(data[:1000])
                (self.tmp / f"{name}.nc.part.validator").write_text(next(iter(validator.values())))
                self.route(self.URL, body(data, **validator))
                got = fetch.download(pipeline.session_for(P.TAMSAT), self.URL, self.tmp / f"{name}.nc", expected_size=len(data),
                                     limit=P.TAMSAT.download_limit)
                self.assertEqual((self.tmp / f"{name}.nc").read_bytes(), data)
                self.assertEqual((got["resumed_from"], got["resume_validated"]), (1000, True))
                self.assertEqual(self.server.requests[-1][3].get("If-Range"), next(iter(validator.values())))
        # a weak ETag is not a resume validator (RFC 9110): Last-Modified is used, or nothing
        self.assertEqual(fetch._validator({"ETag": 'W/"x"', "Last-Modified": "LM"}), "LM")
        self.assertEqual(fetch._validator({"ETag": 'W/"x"'}), "")
        # a partial left by an earlier version (no validator recorded): resumed on size alone — and said so
        part = self.tmp / "old.nc.part"
        part.write_bytes(data[:1000])
        self.route(self.URL, body(data, last_modified="Sat, 11 Apr 2020 18:02:10 GMT"))
        got = fetch.download(pipeline.session_for(P.TAMSAT), self.URL, self.tmp / "old.nc", expected_size=len(data),
                             limit=P.TAMSAT.download_limit)
        self.assertEqual((got["resumed_from"], got["resume_validated"]), (1000, False))
        self.assertIsNone(self.server.requests[-1][3].get("If-Range"))

    def test_wrong_published_size_and_over_limit_are_refused_and_nothing_is_kept(self):
        data = b"x" * 5000
        self.route(self.URL, body(data, ranges=False))
        s = pipeline.session_for(P.TAMSAT)
        with self.assertRaises(fetch.Refused):                      # server declares 5000, provider published 4000
            fetch.download(s, self.URL, self.tmp / "a.nc", expected_size=4000, limit=10_000)
        with self.assertRaises(fetch.Refused):
            fetch.download(s, self.URL, self.tmp / "b.nc", expected_size=20_000, limit=10_000)
        self.route(self.URL, body(data, ranges=False, declare=""))  # no length declared: the stream is cut at the limit
        with self.assertRaises(fetch.Refused):
            fetch.download(s, self.URL, self.tmp / "c.nc", expected_size=4000, limit=4000)
        for n in "abc":
            self.assertFalse((self.tmp / f"{n}.nc").exists())
            self.assertFalse((self.tmp / f"{n}.nc.part").exists())

    def test_exactly_at_the_limit_is_accepted(self):
        data = b"y" * 4096
        self.route(self.URL, body(data))
        fetch.download(pipeline.session_for(P.TAMSAT), self.URL, self.tmp / "e.nc", expected_size=4096, limit=4096)
        self.assertEqual((self.tmp / "e.nc").stat().st_size, 4096)

    def test_a_transfer_that_stays_short_is_not_reported_complete(self):
        def short(h):
            h.send_response(200)
            h.send_header("Content-Length", "4096")
            h.end_headers()
            h.wfile.write(b"z" * 100)
        self.route(self.URL, short)
        with self.assertRaises(fetch.FetchError):
            fetch.download(pipeline.session_for(P.TAMSAT), self.URL, self.tmp / "s.nc", expected_size=4096, limit=8192,
                           retries=2)
        self.assertFalse((self.tmp / "s.nc").exists())


class Earthdata(Net):
    URL = P.IMERG.url(2020, 1)
    LOGIN = ("https://urs.earthdata.nasa.gov/oauth/authorize/?client_id=x&response_type=code&redirect_uri="
             "https%3A%2F%2Fgpm1.gesdisc.eosdis.nasa.gov%2Fdata-redirect&state=s")

    def setUp(self):
        super().setUp()
        self.data = b"\x89HDF\r\n\x1a\n" + b"g" * 3000
        expected = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()

        def authorize(h):
            if h.headers.get("Authorization") == expected:
                redirect("https://gpm1.gesdisc.eosdis.nasa.gov/data-redirect?code=abc&state=s")(h)
            else:
                h.send_response(401)
                h.send_header("Content-Length", "0")
                h.end_headers()

        def callback(h):
            h.send_response(302)
            h.send_header("Set-Cookie", "gesdisc_session=ok; Path=/; Secure")
            h.send_header("Location", self.URL)
            h.send_header("Content-Length", "0")
            h.end_headers()
        self.route(self.URL, body(self.data, cookie="gesdisc_session=ok", login=self.LOGIN))
        self.route("https://urs.earthdata.nasa.gov/oauth/authorize/", authorize)
        self.route("https://gpm1.gesdisc.eosdis.nasa.gov/data-redirect", callback)

    def session(self, creds):
        return fetch.Session(fetch.Policy(P.IMERG.hosts), creds, fetch.EARTHDATA_HOST)

    def test_the_login_flow_sends_credentials_to_the_login_host_only(self):
        got = fetch.download(self.session(fetch.Credentials(USER, PASSWORD)), self.URL, self.tmp / "g.HDF5",
                             expected_size=len(self.data), limit=P.IMERG.download_limit)
        self.assertEqual((self.tmp / "g.HDF5").read_bytes(), self.data)
        self.assertEqual(got["bytes"], len(self.data))
        for _m, host, _p, headers in self.server.requests:
            sent = "Authorization" in headers
            self.assertEqual(sent, host == "urs.earthdata.nasa.gov", f"Authorization to {host}: {sent}")

    def test_without_credentials_nothing_reaches_the_login_host(self):
        with self.assertRaises(fetch.AuthRequired):
            fetch.download(self.session(None), self.URL, self.tmp / "g.HDF5", expected_size=len(self.data), limit=10 ** 6)
        self.assertNotIn("urs.earthdata.nasa.gov", self.server.hosts())

    def test_rejected_credentials_are_reported_and_never_echoed(self):
        with self.assertLogs(level="DEBUG") as logs, self.assertRaises(fetch.AuthRequired) as ctx:
            logging.getLogger().warning("marker")
            fetch.download(self.session(fetch.Credentials(USER, "wrong-password")), self.URL, self.tmp / "g.HDF5",
                           expected_size=len(self.data), limit=10 ** 6)
        text = str(ctx.exception) + "\n".join(logs.output)
        self.assertIn("rejected", text)
        self.assertNotIn("wrong-password", text)
        self.assertEqual(repr(fetch.Credentials(USER, PASSWORD)), "Credentials(<redacted>)")

    def test_credentials_come_from_netrc_or_environment(self):
        rc = self.tmp / "netrc"
        rc.write_text(f"machine urs.earthdata.nasa.gov login {USER} password {PASSWORD}\n")
        rc.chmod(0o600)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("EARTHDATA_USERNAME", None)
            os.environ.pop("EARTHDATA_PASSWORD", None)
            self.assertEqual(fetch.earthdata_credentials(rc), fetch.Credentials(USER, PASSWORD))
            self.assertIsNone(fetch.earthdata_credentials(self.tmp / "absent"))
        with mock.patch.dict(os.environ, {"EARTHDATA_USERNAME": "a", "EARTHDATA_PASSWORD": "b"}):
            self.assertEqual(fetch.earthdata_credentials(self.tmp / "absent"), fetch.Credentials("a", "b"))


# ---- pipeline: acquire → process → validate → bundle -----------------------------------------------------------------
def cmr_record(name: str, nbytes: int, checksum=None) -> bytes:
    info = {"Name": "Not provided", "Size": nbytes / 1048576, "SizeUnit": "MB"}
    if checksum is not None:
        info["Checksum"] = checksum
    return json.dumps({"hits": 1, "items": [{"umm": {"GranuleUR": f"GPM_3IMERGM.07:{name}", "DataGranule": {
        "ArchiveAndDistributionInformation": [info]}}}]}).encode()


class Pipeline(Net):
    MONTHS = ((2020, 1), (2020, 2), (2020, 3))

    def serve_tamsat(self, **kw):
        for y, m in self.MONTHS:
            data = F.tamsat_file(self.tmp / "srv" / P.TAMSAT.file_name(y, m), y, m, **kw).read_bytes()
            self.route(P.TAMSAT.url(y, m), body(data))

    def serve_imerg(self):
        for y, m in self.MONTHS:
            data = F.imerg_file(self.tmp / "srv" / P.IMERG.file_name(y, m), y, m).read_bytes()
            self.route(P.IMERG.url(y, m), body(data))
            self.route(P.IMERG.metadata_url(y, m), body(cmr_record(P.IMERG.file_name(y, m), len(data)), ranges=False))

    def run_all(self, p, root):
        acq = pipeline.acquire(p, (2020, 1), (2020, 3), root, session=pipeline.session_for(p, credentials=fetch.Credentials(USER, PASSWORD)))
        proc = pipeline.process(p, (2020, 1), (2020, 3), root, extent=extent())
        return acq, proc, pipeline.validate(p, (2020, 1), (2020, 3), root)

    def test_tamsat_end_to_end_and_resumable(self):
        self.serve_tamsat()
        root = self.tmp / "root"
        acq, proc, rep = self.run_all(P.TAMSAT, root)
        self.assertEqual(acq["downloaded"], ["2020-01", "2020-02", "2020-03"])
        self.assertEqual(proc["processed"], ["2020-01", "2020-02", "2020-03"])
        self.assertEqual(rep["status"], "PASS", json.dumps(rep["checks"], indent=1))
        n = len(self.server.requests)
        acq2, proc2, rep2 = self.run_all(P.TAMSAT, root)                 # re-run: nothing fetched, nothing redone
        self.assertEqual((acq2["downloaded"], proc2["processed"]), ([], []))
        self.assertEqual(len(self.server.requests), n)
        man = pipeline.load_manifest(root)
        rec = man["files"][pipeline.source_rel(P.TAMSAT, 2020, 1)]
        self.assertEqual((rec["provider"], rec["version"], rec["published_size"]), ("tamsat", "3.1", rec["bytes"]))
        crop = man["files"][pipeline.processed_rel(P.TAMSAT, 2020, 1)]
        self.assertEqual((crop["units"], crop["to_monthly_total_mm_factor"], crop["crs"]), ("mm", 1.0, "EPSG:4326"))

    def test_imerg_end_to_end_through_the_login_flow(self):
        self.serve_imerg()
        expected = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
        login = ("https://urs.earthdata.nasa.gov/oauth/authorize/?client_id=x&redirect_uri="
                 "https%3A%2F%2Fgpm1.gesdisc.eosdis.nasa.gov%2Fdata-redirect&state=s")
        for y, m in self.MONTHS:
            data = (self.tmp / "srv" / P.IMERG.file_name(y, m)).read_bytes()
            self.route(P.IMERG.url(y, m), body(data, cookie="s=ok", login=login + f"{y}{m:02d}"))
        state = {}

        def authorize(h):
            if h.headers.get("Authorization") != expected:
                h.send_response(401)
                h.send_header("Content-Length", "0")
                h.end_headers()
                return
            st = urllib.parse.parse_qs(urllib.parse.urlsplit(h.path).query)["state"][0]
            redirect(f"https://gpm1.gesdisc.eosdis.nasa.gov/data-redirect?code=c&state={st}")(h)

        def callback(h):
            st = urllib.parse.parse_qs(urllib.parse.urlsplit(h.path).query)["state"][0][1:]
            state["n"] = state.get("n", 0) + 1
            h.send_response(302)
            h.send_header("Set-Cookie", "s=ok; Path=/; Secure")
            h.send_header("Location", P.IMERG.url(int(st[:4]), int(st[4:])))
            h.send_header("Content-Length", "0")
            h.end_headers()
        self.route("https://urs.earthdata.nasa.gov/oauth/authorize/", authorize)
        self.route("https://gpm1.gesdisc.eosdis.nasa.gov/data-redirect", callback)
        root = self.tmp / "root"
        acq, proc, rep = self.run_all(P.IMERG, root)
        self.assertEqual(acq["failed"], {})
        self.assertEqual(rep["status"], "PASS", json.dumps(rep["checks"], indent=1))
        self.assertEqual(state["n"], 1, "one login per session: the cookie carries the later months")
        crop = pipeline.load_manifest(root)["files"][pipeline.processed_rel(P.IMERG, 2020, 1)]
        self.assertEqual((crop["units"], crop["to_monthly_total_mm_factor"]), ("mm/hr", 744.0))

    def test_imerg_without_credentials_is_blocked_and_says_why(self):
        self.serve_imerg()
        for y, m in self.MONTHS:
            data = (self.tmp / "srv" / P.IMERG.file_name(y, m)).read_bytes()
            self.route(P.IMERG.url(y, m), body(data, cookie="s=ok", login="https://urs.earthdata.nasa.gov/oauth/authorize/?x=1"))
        out = pipeline.acquire(P.IMERG, (2020, 1), (2020, 3), self.tmp / "root",
                               session=pipeline.session_for(P.IMERG, credentials=None))
        self.assertEqual(list(out["failed"]), ["2020-01"])
        self.assertTrue(out["failed"]["2020-01"].startswith("BLOCKED: NASA Earthdata Login credentials are required"))
        self.assertNotIn("urs.earthdata.nasa.gov", self.server.hosts())

    def test_a_cmr_record_for_another_file_is_refused(self):
        self.serve_imerg()
        self.route(P.IMERG.metadata_url(2020, 1), body(cmr_record("3B-MO.other.HDF5", 10), ranges=False))
        out = pipeline.acquire(P.IMERG, (2020, 1), (2020, 1), self.tmp / "root",
                               session=pipeline.session_for(P.IMERG, credentials=fetch.Credentials(USER, PASSWORD)))
        self.assertIn("is not GPM_3IMERGM.07:", out["failed"]["2020-01"])

    def test_implausible_values_fail_validation_and_the_bundle_holds_no_asset(self):
        n = F.TAMSAT_N
        self.serve_tamsat(values=np.full((n, n), 5000.0, dtype="float32"))         # 5 m in a month: implausible
        root = self.tmp / "root"
        _, _, rep = self.run_all(P.TAMSAT, root)
        self.assertEqual(rep["status"], "FAIL")
        self.assertEqual([c["id"] for c in rep["checks"] if c["status"] == "FAIL"], ["tamsat.values"])
        _, doc = pipeline.bundle([(P.TAMSAT, (2020, 1), (2020, 3))], root)
        self.assertEqual(doc["layers"][P.TAMSAT.layer]["gate"], "FAIL")
        self.assertEqual(doc["raster_assets"], [])

    def test_a_missing_month_fails_completeness(self):
        self.serve_tamsat()
        del self.server.routes[("gws-access.jasmin.ac.uk", urllib.parse.urlsplit(P.TAMSAT.url(2020, 2)).path)]
        root = self.tmp / "root"
        acq, _, rep = self.run_all(P.TAMSAT, root)
        self.assertIn("2020-02", acq["failed"])
        self.assertEqual(next(c for c in rep["checks"] if c["id"] == "tamsat.months_complete")["status"], "FAIL")

    def test_bundle_keeps_the_providers_apart_and_is_self_authenticating(self):
        self.serve_tamsat()
        self.serve_imerg()
        root = self.tmp / "root"
        self.run_all(P.TAMSAT, root)
        self.run_all(P.IMERG, root)
        path, doc = pipeline.bundle([(P.TAMSAT, (2020, 1), (2020, 3)), (P.IMERG, (2020, 1), (2020, 3))], root)
        self.assertEqual({k: v["gate"] for k, v in doc["layers"].items()},
                         {P.TAMSAT.layer: "PASS", P.IMERG.layer: "PASS"})
        self.assertEqual(len(doc["raster_assets"]), 6)
        self.assertEqual({a["attributes"]["units"] for a in doc["raster_assets"] if a["layer"] == P.TAMSAT.layer}, {"mm"})
        self.assertEqual({a["attributes"]["units"] for a in doc["raster_assets"] if a["layer"] == P.IMERG.layer}, {"mm/hr"})
        self.assertEqual(pipeline.body_sha256(json.loads(path.read_text())), doc["bundle_sha256"])
        self.assertIn("never merged", doc["rule"])


    # ---- published checksum (IMERG: NASA CMR granule record) ---------------------------------------------------------
    def _serve_one_imerg(self, checksum_for):
        data = F.imerg_file(self.tmp / "srv" / P.IMERG.file_name(2020, 1), 2020, 1).read_bytes()
        self.route(P.IMERG.url(2020, 1), body(data))
        self.route(P.IMERG.metadata_url(2020, 1), body(cmr_record(P.IMERG.file_name(2020, 1), len(data), checksum_for(data)),
                                                       ranges=False))
        root = self.tmp / "root"
        out = pipeline.acquire(P.IMERG, (2020, 1), (2020, 1), root,
                               session=pipeline.session_for(P.IMERG, credentials=fetch.Credentials(USER, PASSWORD)))
        return root, out, pipeline.load_manifest(root)["files"].get(pipeline.source_rel(P.IMERG, 2020, 1))

    def test_a_published_checksum_is_verified_and_recorded(self):
        for algorithm, name in (("MD5", "md5"), ("SHA-256", "sha256"), ("SHA-512", "sha512")):
            with self.subTest(algorithm=algorithm):
                self.setUp()
                root, out, rec = self._serve_one_imerg(
                    lambda d: {"Value": hashlib.new(name, d, usedforsecurity=False).hexdigest().upper(), "Algorithm": algorithm})
                self.assertEqual(out["failed"], {})
                self.assertIs(rec["published_checksum_verified"], True)
                self.assertTrue(rec["published_checksum"].startswith(algorithm + ":"))
                self.assertEqual((rec["provider"], rec["version"], rec["product"], rec["published_size_source"]),
                                 ("imerg", P.IMERG.version, P.IMERG.product, "NASA CMR granule record"))
                self.doCleanups()

    def test_a_file_of_the_published_size_but_not_the_published_content_is_not_kept(self):
        root, out, rec = self._serve_one_imerg(lambda d: {"Value": "0" * 32, "Algorithm": "MD5"})
        self.assertIn("content differs from the published checksum MD5:" + "0" * 32, out["failed"]["2020-01"])
        self.assertIsNone(rec)                                                        # not recorded …
        self.assertFalse((root / pipeline.source_rel(P.IMERG, 2020, 1)).exists())     # … and not on disk
        self.assertEqual(pipeline.process(P.IMERG, (2020, 1), (2020, 1), root, extent=extent())["not_acquired"], ["2020-01"])

    def test_no_checksum_or_an_unknown_algorithm_is_recorded_as_not_verified_never_as_verified(self):
        root, out, rec = self._serve_one_imerg(lambda d: None)
        self.assertEqual((out["failed"], rec["published_checksum"], rec["published_checksum_verified"]), ({}, "not published", None))
        self.doCleanups()
        self.setUp()
        root, out, rec = self._serve_one_imerg(lambda d: {"Value": "abc", "Algorithm": "Fletcher-64"})
        self.assertEqual((out["failed"], rec["published_checksum"], rec["published_checksum_verified"]),
                         ({}, "Fletcher-64:abc", None))
        self.assertIn("not verified", rec["published_checksum_detail"])

    # ---- reproducibility ---------------------------------------------------------------------------------------------
    def test_the_same_provider_files_give_the_same_crops_and_the_same_bundle(self):
        self.serve_tamsat()
        self.serve_imerg()
        shas, bundles = [], []
        for name in ("root-a", "root-b"):                                   # two independent data roots, processed separately
            root = self.tmp / name
            self.run_all(P.TAMSAT, root)
            self.run_all(P.IMERG, root)
            man = pipeline.load_manifest(root)
            shas.append({rel: r["sha256"] for rel, r in man["files"].items() if r["role"] in ("processed_crop", "provider_original")})
            path, doc = pipeline.bundle([(P.TAMSAT, (2020, 1), (2020, 3)), (P.IMERG, (2020, 1), (2020, 3))], root)
            bundles.append((path.name, doc["bundle_sha256"], path.read_bytes()))
            self.assertTrue(all(r.get("gdal_version") == gdal.__version__ for r in man["files"].values() if r["role"] == "processed_crop"))
        self.assertEqual(len(shas[0]), 12)
        self.assertEqual(shas[0], shas[1])                                  # byte-identical crops
        self.assertEqual(bundles[0], bundles[1])                            # one bundle: same name, SHA-256 and bytes
        # bundling again in the same root writes the same file — the twin sees "already ingested", not a new generation
        root = self.tmp / "root-a"
        with mock.patch.object(pipeline, "utc_now", return_value="2099-01-01T00:00:00+00:00"):   # any later time: no clock value is part of the bundle
            path, doc = pipeline.bundle([(P.TAMSAT, (2020, 1), (2020, 3)), (P.IMERG, (2020, 1), (2020, 3))], root)
        self.assertEqual((path.name, doc["bundle_sha256"], path.read_bytes()), bundles[0])
        self.assertEqual(len(list((root / "bundles").iterdir())), 1)
        self.assertNotIn("created_utc", doc)
        self.assertNotIn("generated_utc", json.dumps(doc))

    # ---- the validation gate -----------------------------------------------------------------------------------------
    def test_validation_is_recorded_with_the_crops_it_checked_and_a_changed_crop_is_no_longer_validated(self):
        self.serve_tamsat()
        root = self.tmp / "root"
        self.assertEqual(pipeline.validated_crops(pipeline.load_manifest(root), "tamsat"), {})
        pipeline.acquire(P.TAMSAT, (2020, 1), (2020, 3), root, session=pipeline.session_for(P.TAMSAT))
        pipeline.process(P.TAMSAT, (2020, 1), (2020, 3), root, extent=extent())
        self.assertEqual(pipeline.validated_crops(pipeline.load_manifest(root), "tamsat"), {})      # processed is not validated
        rep = pipeline.validate(P.TAMSAT, (2020, 1), (2020, 3), root)
        man = pipeline.load_manifest(root)
        rec = man["validations"]["tamsat_v3_1_monthly:2020-01_2020-03"]
        self.assertEqual((rec["status"], rec["failing_checks"], rec["provider"]), ("PASS", [], "tamsat"))
        self.assertEqual(rec["report_sha256"], fetch.sha256_file(root / rec["report"]))
        good = pipeline.validated_crops(man, "tamsat")
        self.assertEqual(good, {f"2020-0{m}": man["files"][pipeline.processed_rel(P.TAMSAT, 2020, m)]["sha256"] for m in (1, 2, 3)})
        self.assertEqual(pipeline.validated_crops(man, "imerg"), {})                                # the other provider: nothing
        # a crop edited after validation: its integrity check fails, and the FAIL takes the months out of the gate
        crop = root / pipeline.processed_rel(P.TAMSAT, 2020, 2)
        crop.write_bytes(crop.read_bytes() + b"x")
        rep = pipeline.validate(P.TAMSAT, (2020, 1), (2020, 3), root)
        self.assertEqual([c["id"] for c in rep["checks"] if c["status"] == "FAIL"], ["tamsat.crop_integrity"])
        self.assertEqual(pipeline.validated_crops(pipeline.load_manifest(root), "tamsat"), {})

    def test_a_provider_file_changed_after_it_was_recorded_fails_source_integrity_and_is_not_reprocessed(self):
        self.serve_tamsat()
        root = self.tmp / "root"
        self.run_all(P.TAMSAT, root)
        src = root / pipeline.source_rel(P.TAMSAT, 2020, 1)
        data = bytearray(src.read_bytes())
        data[-1] ^= 0xFF                                                    # same size, other content
        src.write_bytes(bytes(data))
        rep = pipeline.validate(P.TAMSAT, (2020, 1), (2020, 3), root)
        self.assertIn("tamsat.source_integrity", [c["id"] for c in rep["checks"] if c["status"] == "FAIL"])
        (root / pipeline.processed_rel(P.TAMSAT, 2020, 1)).unlink()
        proc = pipeline.process(P.TAMSAT, (2020, 1), (2020, 1), root, extent=extent())
        self.assertEqual(proc["failed"], {"2020-01": "source file missing or changed since it was recorded"})

    def test_nodata_inside_the_extent_above_the_limit_fails_for_imerg_and_within_the_limit_passes_for_tamsat(self):
        # IMERG is global: any NoData cell inside the extents is a defect (limit 0 %). TAMSAT is NoData over the ocean.
        n = F.IMERG_N
        v = np.array([[F.imerg_value(i, j) for j in range(n)] for i in range(n)], dtype="float32")
        v[:, :] = np.where(np.arange(n * n).reshape(n, n) % 7 == 0, -9999.9, v)      # provider fill scattered over the grid
        for y, m in self.MONTHS:
            data = F.imerg_file(self.tmp / "srv" / P.IMERG.file_name(y, m), y, m, values=v).read_bytes()
            self.route(P.IMERG.url(y, m), body(data))
            self.route(P.IMERG.metadata_url(y, m), body(cmr_record(P.IMERG.file_name(y, m), len(data)), ranges=False))
        root = self.tmp / "root"
        _, proc, rep = self.run_all(P.IMERG, root)
        self.assertEqual(proc["failed"], {})
        self.assertEqual([c["id"] for c in rep["checks"] if c["status"] == "FAIL"], ["imerg.nodata_in_extent"])
        crop = pipeline.load_manifest(root)["files"][pipeline.processed_rel(P.IMERG, 2020, 1)]
        self.assertGreater(crop["nodata_cells_inside_extent"], 0)
        a = grid.read_band(root / pipeline.processed_rel(P.IMERG, 2020, 1))
        self.assertTrue(np.all((a == grid.NODATA) | (a >= 0)))               # the fill became NoData, never a rainfall value

    def test_imerg_wrong_month_and_truncated_files_are_refused_and_leave_no_crop(self):
        self.serve_imerg()
        root = self.tmp / "root"
        acq = pipeline.acquire(P.IMERG, (2020, 1), (2020, 3), root,
                               session=pipeline.session_for(P.IMERG, credentials=fetch.Credentials(USER, PASSWORD)))
        self.assertEqual(acq["failed"], {})
        man = pipeline.load_manifest(root)
        # 2020-01's record now points at a file whose time is March: recorded consistently, so only the reader can tell
        jan, mar = root / pipeline.source_rel(P.IMERG, 2020, 1), root / pipeline.source_rel(P.IMERG, 2020, 3)
        jan.write_bytes(mar.read_bytes())
        man["files"][pipeline.source_rel(P.IMERG, 2020, 1)].update(bytes=jan.stat().st_size, sha256=fetch.sha256_file(jan))
        # 2020-02 is cut in half (recorded consistently too): not a readable granule
        feb = root / pipeline.source_rel(P.IMERG, 2020, 2)
        feb.write_bytes(feb.read_bytes()[: feb.stat().st_size // 2])
        man["files"][pipeline.source_rel(P.IMERG, 2020, 2)].update(bytes=feb.stat().st_size, sha256=fetch.sha256_file(feb))
        pipeline.save_manifest(root, man)
        proc = pipeline.process(P.IMERG, (2020, 1), (2020, 3), root, extent=extent())
        self.assertEqual(proc["processed"], ["2020-03"])
        self.assertEqual(sorted(proc["failed"]), ["2020-01", "2020-02"])
        for m in (1, 2):
            self.assertFalse((root / pipeline.processed_rel(P.IMERG, 2020, m)).exists())
        rep = pipeline.validate(P.IMERG, (2020, 1), (2020, 3), root)
        self.assertEqual(next(c for c in rep["checks"] if c["id"] == "imerg.months_complete")["status"], "FAIL")

    def test_imerg_download_resumes_after_an_interruption(self):
        data = F.imerg_file(self.tmp / "srv" / P.IMERG.file_name(2020, 1), 2020, 1).read_bytes()
        self.route(P.IMERG.url(2020, 1), body(data))
        self.route(P.IMERG.metadata_url(2020, 1), body(cmr_record(P.IMERG.file_name(2020, 1), len(data),
                                                                  {"Value": hashlib.sha256(data).hexdigest(), "Algorithm": "SHA-256"}),
                                                       ranges=False))
        root = self.tmp / "root"
        part = root / (pipeline.source_rel(P.IMERG, 2020, 1) + ".part")
        part.parent.mkdir(parents=True)
        part.write_bytes(data[:777])                                         # what an interrupted run left
        out = pipeline.acquire(P.IMERG, (2020, 1), (2020, 1), root,
                               session=pipeline.session_for(P.IMERG, credentials=fetch.Credentials(USER, PASSWORD)))
        rec = pipeline.load_manifest(root)["files"][pipeline.source_rel(P.IMERG, 2020, 1)]
        self.assertEqual((out["failed"], rec["resumed_from"], rec["published_checksum_verified"]), ({}, 777, True))
        self.assertEqual((root / pipeline.source_rel(P.IMERG, 2020, 1)).read_bytes(), data)


class Cli(Tmp):
    def test_timeout_bounds_and_unknown_provider_are_usage_errors(self):
        for argv in (["plan", "--provider", "tamsat", "--timeout", "31"], ["plan", "--provider", "tamsat", "--timeout", "4"],
                     ["plan", "--provider", "chirps"], ["plan", "--provider", "imerg", "--end", "2030-01"]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
                cli.main(argv)
            self.assertEqual(ctx.exception.code, 2)

    def test_plan_makes_no_request(self):
        out = io.StringIO()
        with mock.patch.object(fetch, "_dial", side_effect=AssertionError("network used")), \
                mock.patch.dict(os.environ, {"NETRC": str(self.tmp / "absent")}), contextlib.redirect_stdout(out):
            os.environ.pop("EARTHDATA_USERNAME", None)
            self.assertEqual(cli.main(["plan", "--provider", "tamsat", "--provider", "imerg"]), 0)
        self.assertIn('"credentials_found": false', out.getvalue())


if __name__ == "__main__":
    unittest.main()
