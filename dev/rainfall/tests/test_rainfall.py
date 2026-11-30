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


def body(data: bytes, ranges=True, declare=None, cookie=None, login=None):
    def respond(h):
        if cookie and cookie not in (h.headers.get("Cookie") or ""):
            h.send_response(302)
            h.send_header("Location", login)
            h.send_header("Content-Length", "0")
            h.end_headers()
            return
        rng = h.headers.get("Range")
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
def cmr_record(name: str, nbytes: int) -> bytes:
    return json.dumps({"hits": 1, "items": [{"umm": {"GranuleUR": f"GPM_3IMERGM.07:{name}", "DataGranule": {
        "ArchiveAndDistributionInformation": [{"Name": "Not provided", "Size": nbytes / 1048576, "SizeUnit": "MB"}]}}}]}).encode()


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
