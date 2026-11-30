"""Security regression tests of dev/scripts/download_m3_inputs.py (M5.2 WS1 final security hardening).

    python3 -m unittest discover -s dev/scripts/tests -p test_download_m3_inputs.py -v

Standard library only. NOTHING here contacts an external service or uses external DNS:

  * the policy tests call validate_url() / address_refusal() directly;
  * the network tests replace exactly three seams of the script — name resolution (_RESOLVE), the TCP dial (_dial)
    and the TLS wrap (_wrap_tls). Everything between them is the real code: URL validation, the allowlist, the
    redirect handler, the address checks on the resolved answers, the timeouts, the size limits, the .part logic.
    The fake resolver answers only for the names a test lists; the dial goes to a local HTTP server on 127.0.0.1
    (it records the validated address the script asked for); the TLS wrap is the identity (the real one is checked
    separately: CERT_REQUIRED, check_hostname, server_hostname = the URL's host). No test certificate or key is made;
  * the PreFixBehaviour tests use only functions the downloader had before this change, with file:// and
    http://127.0.0.1 URLs, so they also run against the old script (PE_DOWNLOADER_UNDER_TEST=<path>) and show
    what it did: they fail there and pass here.
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import inspect
import io
import ipaddress
import json
import logging
import os
import pathlib
import socket
import ssl
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
SCRIPT = Path(os.environ.get("PE_DOWNLOADER_UNDER_TEST") or HERE.parent / "download_m3_inputs.py")

spec = importlib.util.spec_from_file_location("download_m3_inputs_under_test", SCRIPT)
M = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = M
spec.loader.exec_module(M)

for _k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ftp_proxy", "FTP_PROXY", "all_proxy", "ALL_PROXY"):
    os.environ.pop(_k, None)
os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"
logging.getLogger().addHandler(logging.NullHandler())   # the script's warnings are asserted, not printed

GLOBAL_V4 = "151.101.0.1"            # a globally routable unicast address (never dialled: the dial is redirected)
GLOBAL_V6 = "2606:4700::1"
HB = "https://data.hydrosheds.org/file/hydrobasins/standard/hybas_af_lev01-12_v1c.zip"
GB_LINK = "https://github.com/wmgeolab/geoBoundaries/raw/9469f09/releaseData/gbOpen/KEN/ADM1/geoBoundaries-KEN-ADM1-all.zip"
GB_SNAPSHOT = ("https://www.geoboundaries.org/data/snapshots/1c423398df24ddf6e730b116567d2181c9782778d0459c3f3b76ca2f9f12b6bc"
               "/gbOpen/KEN/ADM1/geoBoundaries-KEN-ADM1-all.zip")    # the API's staticDownloadLink, 2026-11-30
GB_MEDIA = ("https://media.githubusercontent.com/media/wmgeolab/geoBoundaries/9469f09592ced973a3448cf66b6100b741b64c0d/"
            "releaseData/gbOpen/KEN/ADM1/geoBoundaries-KEN-ADM1-all.zip")


def small_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("hybas_af_lev01_v1c.dbf", b"synthetic test member " * 40)
    return buf.getvalue()


# ---- a local server that plays the approved hosts ------------------------------------------------------------------
class Server:
    """Routes: (Host header, path) -> callable(handler). Records every request it receives."""

    def __init__(self) -> None:
        self.routes: dict = {}
        self.requests: list = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *args):  # silence
                pass

            def _serve(self):
                host = (self.headers.get("Host") or "").split(":")[0]
                outer.requests.append((self.command, host, self.path, dict(self.headers)))
                route = outer.routes.get((host, self.path))
                if route is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                route(self)

            do_GET = _serve
            do_HEAD = _serve

        class Quiet(ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                # A client that stops reading (the size limit, a timeout) resets the connection: expected here.
                if not isinstance(sys.exc_info()[1], (ConnectionResetError, BrokenPipeError)):
                    super().handle_error(request, client_address)

        self.httpd = Quiet(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)

    def hosts_contacted(self) -> set:
        return {host for _m, host, _p, _h in self.requests}


def body(data: bytes, status: int = 200, length: bool = True, ranges: bool = False, headers: dict | None = None):
    def respond(h):
        start = 0
        rng = h.headers.get("Range")
        if ranges and rng and rng.startswith("bytes=") and rng.endswith("-"):
            start = int(rng[6:-1])
            h.send_response(206)
            h.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
        else:
            h.send_response(status)
        if length:
            h.send_header("Content-Length", str(len(data) - start))
        for k, v in (headers or {}).items():
            h.send_header(k, v)
        h.end_headers()
        if h.command != "HEAD":
            h.wfile.write(data[start:])
    return respond


def redirect(location: str, code: int = 302):
    def respond(h):
        h.send_response(code)
        h.send_header("Location", location)
        h.send_header("Content-Length", "0")
        h.end_headers()
    return respond


def truncated(declared: int, sent: bytes):
    def respond(h):
        h.send_response(200)
        h.send_header("Content-Length", str(declared))
        h.end_headers()
        h.wfile.write(sent)
        h.wfile.flush()
        h.close_connection = True
    return respond


def stalled(declared: int, sent: bytes, stall_s: float):
    def respond(h):
        h.send_response(200)
        h.send_header("Content-Length", str(declared))
        h.end_headers()
        h.wfile.write(sent)
        h.wfile.flush()
        time.sleep(stall_s)
    return respond


class RecordingProxy:
    """A local forward proxy that records every request (CONNECT or absolute-URI) and forwards nothing: 403."""

    def __init__(self) -> None:
        self.requests: list = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *args):
                pass

            def _record(self):
                outer.requests.append((self.command, self.path, dict(self.headers)))
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_CONNECT = do_GET = do_HEAD = _record

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = f"http://proxyuser:PROXYSECRET@127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)


def proxy_environment(proxy_url: str, no_proxy: str = "") -> dict:
    env = {k: proxy_url for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")}
    env["NO_PROXY"] = env["no_proxy"] = no_proxy
    return env


class NetworkCase(unittest.TestCase):
    """The real request path of the script, with the three seams pointed at a local server."""

    def setUp(self) -> None:
        self.server = Server()
        self.addCleanup(self.server.close)
        self.dns = {host: [GLOBAL_V4] for host in ("www.geoboundaries.org", "github.com", "media.githubusercontent.com",
                                                   "data.hydrosheds.org", "data.chc.ucsb.edu")}
        self.resolved: list = []
        self.dialled: list = []
        self.tls_hosts: list = []
        self.sock_timeouts: list = []
        for name, fake in (("_RESOLVE", self._resolve), ("_dial", self._dial), ("_wrap_tls", self._wrap_tls)):
            patcher = mock.patch.object(M, name, fake)       # AttributeError on the old script: control absent
            patcher.start()
            self.addCleanup(patcher.stop)
        sleeper = mock.patch.object(M.time, "sleep", lambda s: None)
        sleeper.start()
        self.addCleanup(sleeper.stop)
        self.tmp = Path(tempfile.mkdtemp(prefix="pe-dl-test-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))

    def _resolve(self, host, port, *args, **kwargs):
        self.resolved.append(host)
        if host not in self.dns:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        out = []
        for ip in self.dns[host]:
            if ":" in ip:
                out.append((socket.AF_INET6, socket.SOCK_STREAM, 6, "", (ip, port, 0, 0)))
            else:
                out.append((socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)))
        return out

    def _dial(self, address, timeout):
        self.dialled.append((address, timeout))
        return socket.create_connection(("127.0.0.1", self.server.port), timeout=timeout)

    def _wrap_tls(self, sock, host):
        self.tls_hosts.append(host)
        self.sock_timeouts.append(sock.gettimeout())
        return sock

    def route(self, url: str, responder) -> None:
        parts = urllib.parse.urlsplit(url)
        path = parts.path + ("?" + parts.query if parts.query else "")
        self.server.routes[(parts.hostname, path)] = responder


# ---- 1. URL policy: scheme, host allowlist, credentials, IP literals, ports, paths ---------------------------------
class UrlPolicy(unittest.TestCase):
    OFFICIAL = [M.__dict__.get(n) for n in ("CHIRPS_INDEX", "CHIRPS_README", "GEBOUNDARIES_API", "HYDROBASINS_URL",
                                            "HYDRORIVERS_URL")] + [
        GB_LINK, GB_MEDIA, GB_SNAPSHOT, "https://data.chc.ucsb.edu/products/CHIRPS/v3.0/monthly/africa/tifs/chirps-v3.0.1981.01.tif",
        "https://data.hydrosheds.org:443/file/hydrobasins/standard/hybas_af_lev01-12_v1c.zip",
    ]

    def refused(self, url, why=None):
        with self.assertRaises(M.UnsafeURLError, msg=url) as ctx:
            M.validate_url(url)
        if why:
            self.assertIn(why, str(ctx.exception))
        return ctx.exception

    def test_official_https_sources_are_allowed(self):
        for url in self.OFFICIAL:
            with self.subTest(url=url):
                parts = M.validate_url(url)
                self.assertEqual(parts.scheme, "https")
                self.assertIn(parts.hostname, M.ALLOWED_SOURCES)

    def test_allowlist_is_exactly_the_evidenced_hosts(self):
        self.assertEqual(set(M.ALLOWED_SOURCES), {"www.geoboundaries.org", "github.com", "media.githubusercontent.com",
                                                  "data.hydrosheds.org", "data.chc.ucsb.edu"})

    def test_non_https_schemes_are_refused(self):
        for url in ("file:///etc/passwd", "ftp://data.hydrosheds.org/file/hydrobasins/x.zip",
                    "http://data.hydrosheds.org/file/hydrobasins/x.zip", "data:text/plain,hello",
                    "gopher://data.hydrosheds.org/file/", "HTTP://data.hydrosheds.org/file/hydrobasins/x"):
            with self.subTest(url=url):
                self.refused(url, "scheme")

    def test_malformed_urls_are_refused(self):
        for url in ("", "https://", "https:///file/hydrobasins/x", "https://data.hydrosheds.org:abc/file/hydrobasins/x",
                    "https://data.hydrosheds.org:99999/file/hydrobasins/x", "https://data.hydrosheds.org/file/hydro basins",
                    "https://data.hydrosheds.org/file/hydrobasins/x\r\nX-Injected: 1", "https://data.hydrosheds.org\\@evil.example/",
                    "https://data.hydrosheds.org/" + "a" * 2100, None, 42, b"https://data.hydrosheds.org/file/"):
            with self.subTest(url=url):
                self.refused(url)

    def test_unapproved_and_lookalike_hosts_are_refused(self):
        for host in ("evil.example", "data.hydrosheds.org.evil.example", "xdata.hydrosheds.org", "hydrosheds.org",
                     "evil.data.hydrosheds.org", "data.hydrosheds.org.", "githubusercontent.com",
                     "raw.githubusercontent.com", "gist.github.com", "www.geoboundaries.org.evil.example",
                     "data-chc.ucsb.edu", "localhost"):
            with self.subTest(host=host):
                self.refused(f"https://{host}/file/hydrobasins/x.zip", "not an approved source")
        # a Cyrillic 'а' (U+0430) in place of 'a'
        self.refused("https://dаta.hydrosheds.org/file/hydrobasins/x.zip", "malformed")

    def test_paths_outside_the_approved_prefixes_are_refused(self):
        for url in ("https://github.com/attacker/repo/raw/main/x.zip", "https://github.com/wmgeolab/other/raw/x.zip",
                    "https://github.com/wmgeolab/geoBoundaries/../../attacker/x.zip",
                    "https://github.com/wmgeolab/geoBoundaries/%2e%2e/%2E%2E/attacker/x.zip",
                    "https://data.hydrosheds.org/", "https://data.hydrosheds.org/file/other/x.zip",
                    "https://www.geoboundaries.org/api/current/gbOpen/USA/ADM1/",
                    "https://www.geoboundaries.org/data/other/x.zip", "https://www.geoboundaries.org/",
                    "https://data.chc.ucsb.edu/products/other/x.tif"):
            with self.subTest(url=url):
                self.refused(url)

    def test_embedded_credentials_are_refused_and_not_echoed(self):
        for url in ("https://user:s3cretPW@data.hydrosheds.org/file/hydrobasins/x.zip",
                    "https://s3cretPW@data.hydrosheds.org/file/hydrobasins/x.zip",
                    "https://:s3cretPW@data.hydrosheds.org/file/hydrobasins/x.zip"):
            with self.subTest(url=url):
                exc = self.refused(url, "credentials")
                self.assertNotIn("s3cretPW", str(exc))

    def test_ip_literals_are_refused(self):
        for url in ("https://151.101.0.1/file/hydrobasins/x.zip", "https://127.0.0.1/file/hydrobasins/x.zip",
                    "https://[::1]/file/hydrobasins/x.zip", "https://[2606:4700::1]/file/hydrobasins/x.zip",
                    "https://169.254.169.254/latest/meta-data/"):
            with self.subTest(url=url):
                self.refused(url, "IP-literal")
        # integer / hex IPv4 spellings are not IP literals to ipaddress, and not on the allowlist either
        for url in ("https://2130706433/file/", "https://0x7f000001/file/", "https://127.1/file/"):
            with self.subTest(url=url):
                self.refused(url)

    def test_unexpected_ports_are_refused(self):
        for port in (80, 8443, 444, 22, 0):
            with self.subTest(port=port):
                self.refused(f"https://data.hydrosheds.org:{port}/file/hydrobasins/x.zip", "port")

    def test_redaction_removes_credentials_and_query(self):
        shown = M.redact_url("https://u:s3cretPW@data.hydrosheds.org/file/x.zip?token=TOPSECRET&x=1#frag")
        self.assertNotIn("s3cretPW", shown)
        self.assertNotIn("TOPSECRET", shown)
        self.assertIn("data.hydrosheds.org/file/x.zip", shown)
        self.assertNotIn("\n", M.redact_url("https://data.hydrosheds.org/a\nb"))


# ---- 2. resolved-address policy (SSRF) -----------------------------------------------------------------------------
class AddressPolicy(unittest.TestCase):
    PROHIBITED = ["127.0.0.1", "127.255.0.9", "10.0.0.1", "172.16.5.5", "192.168.1.1", "169.254.169.254", "224.0.0.1",
                  "239.255.255.250", "0.0.0.0", "100.64.0.1", "255.255.255.255", "192.0.2.10", "198.18.0.1",
                  "::1", "::", "fe80::1", "fc00::1", "fd12:3456::1", "ff02::1", "2001:db8::1",
                  "::ffff:127.0.0.1", "::ffff:10.0.0.1", "::ffff:169.254.169.254",
                  "64:ff9b::7f00:1", "64:ff9b::a00:1", "2002:7f00:1::1", "2002:a00:1::1"]

    def test_prohibited_addresses_are_refused(self):
        for text in self.PROHIBITED:
            with self.subTest(address=text):
                self.assertIsNotNone(M.address_refusal(ipaddress.ip_address(text)))

    def test_globally_routable_addresses_are_accepted(self):
        for text in (GLOBAL_V4, "185.199.108.133", GLOBAL_V6, "2606:50c0:8000::154"):
            with self.subTest(address=text):
                self.assertIsNone(M.address_refusal(ipaddress.ip_address(text)))


# ---- 3. the real request path -------------------------------------------------------------------------------------
class DownloadFlow(NetworkCase):
    def test_official_https_download_is_preserved_end_to_end(self):
        """The legitimate M3 path: stage_download -> .part -> atomic promote -> validation -> manifest + SHA-256."""
        data = small_zip()
        self.route(HB, body(data))
        root = self.tmp / "root"
        dest = root / "hydrology/hydrobasins/hybas_af_lev01-12_v1c.zip"
        manifest_path = root / "manifest.json"
        root.mkdir()
        manifest = M.load_manifest(manifest_path, root)
        size = M.stage_download("hydrobasins_africa_v1c", "HydroBASINS", HB, dest, "zip", "v1c", manifest,
                                manifest_path, root, 30, 2, False)
        self.assertEqual(size, len(data))
        self.assertEqual(dest.read_bytes(), data)
        self.assertFalse(dest.with_name(dest.name + ".part").exists())
        rec = json.loads(manifest_path.read_text())["files"]["hydrology/hydrobasins/hybas_af_lev01-12_v1c.zip"]
        self.assertEqual(rec["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(rec["source_url"], HB)
        # the connection went to the address that was validated, on 443, with TLS verified against the URL's host
        self.assertEqual(self.dialled[0][0], (GLOBAL_V4, 443))
        self.assertEqual(self.tls_hosts, ["data.hydrosheds.org"])

    def test_valid_official_redirect_is_followed(self):
        data = small_zip()
        self.route(GB_LINK, redirect(GB_MEDIA))
        self.route(GB_MEDIA, body(data))
        dest = self.tmp / "gb.zip"
        size, already = M.download_resumable(GB_LINK, dest, 30, 1, max_bytes=M.DOWNLOAD_LIMITS["geoboundaries_ken_adm1"])
        self.assertEqual((size, already), (len(data), False))
        self.assertEqual(dest.read_bytes(), data)
        self.assertEqual(self.tls_hosts, ["github.com", "media.githubusercontent.com"])

    def test_redirect_to_unapproved_host_is_refused_without_contact(self):
        self.dns["evil.example"] = [GLOBAL_V4]
        self.route(GB_LINK, redirect("https://evil.example/x.zip"))
        self.server.routes[("evil.example", "/x.zip")] = body(b"PK\x03\x04attacker")
        dest = self.tmp / "gb.zip"
        with self.assertRaises(M.UnsafeURLError):
            M.download_resumable(GB_LINK, dest, 30, 3)
        self.assertNotIn("evil.example", self.server.hosts_contacted())
        self.assertNotIn("evil.example", self.resolved)
        self.assertFalse(dest.exists())
        self.assertEqual(len(self.server.requests), 1, "a refusal is not retried")

    def test_https_to_http_redirect_is_refused(self):
        self.route(GB_LINK, redirect(GB_MEDIA.replace("https://", "http://")))
        with self.assertRaises(M.UnsafeURLError) as ctx:
            M.download_resumable(GB_LINK, self.tmp / "gb.zip", 30, 3)
        self.assertIn("scheme", str(ctx.exception))
        self.assertNotIn("media.githubusercontent.com", self.server.hosts_contacted())

    def test_redirect_to_ip_literal_or_file_is_refused(self):
        for target in ("https://127.0.0.1/media/wmgeolab/geoBoundaries/x.zip", "https://[::1]/x", "file:///etc/passwd",
                       "ftp://media.githubusercontent.com/media/wmgeolab/geoBoundaries/x.zip"):
            with self.subTest(target=target):
                self.server.requests.clear()
                self.route(GB_LINK, redirect(target))
                with self.assertRaises(M.DownloadError):
                    M.download_resumable(GB_LINK, self.tmp / "gb.zip", 30, 1)
                self.assertEqual(len(self.server.requests), 1)
                self.assertEqual(len(self.dialled), 1, "only github.com was dialled")
                self.dialled.clear()

    def test_redirect_to_approved_host_resolving_to_prohibited_address_is_refused(self):
        for bad in ("10.0.0.5", "127.0.0.1", "::1", "169.254.169.254", "fd00::7"):
            with self.subTest(address=bad):
                self.dialled.clear()
                self.dns["media.githubusercontent.com"] = [bad]
                self.route(GB_LINK, redirect(GB_MEDIA))
                with self.assertRaises(M.UnsafeURLError):
                    M.download_resumable(GB_LINK, self.tmp / "gb.zip", 30, 3)
                self.assertEqual([a for a, _t in self.dialled], [(GLOBAL_V4, 443)], "only github.com was dialled")

    def _chain(self, hops: int) -> str:
        base = "https://github.com/wmgeolab/geoBoundaries/hop"
        for i in range(hops):
            self.route(f"{base}{i}", redirect(f"{base}{i + 1}", code=(301, 302, 303, 307)[i % 4]))
        self.route(f"{base}{hops}", body(b"PK\x03\x04 final payload"))
        return f"{base}0"

    def test_five_redirects_are_followed(self):
        dest = self.tmp / "five.bin"
        M.download_resumable(self._chain(5), dest, 30, 1)
        self.assertEqual(dest.read_bytes(), b"PK\x03\x04 final payload")
        self.assertEqual(len(self.server.requests), 6)

    def test_sixth_redirect_is_refused(self):
        dest = self.tmp / "six.bin"
        with self.assertRaises(M.UnsafeURLError) as ctx:
            M.download_resumable(self._chain(6), dest, 30, 3)
        self.assertIn("more than 5 redirects", str(ctx.exception))
        self.assertEqual(len(self.server.requests), 6, "the sixth target is never requested")
        self.assertFalse(dest.exists())

    def test_invalid_dns_is_refused(self):
        del self.dns["data.hydrosheds.org"]
        with self.assertRaises(M.UnsafeURLError) as ctx:
            M.download_resumable(HB, self.tmp / "x.zip", 30, 3)
        self.assertIn("does not resolve", str(ctx.exception))
        self.assertEqual(self.dialled, [])

    def test_resolution_to_prohibited_addresses_is_refused_before_connecting(self):
        for answers in (["127.0.0.1"], ["::1"], ["10.1.2.3"], ["192.168.0.10"], ["fd00::1"], ["169.254.169.254"],
                        ["fe80::1"], ["0.0.0.0"], ["::ffff:127.0.0.1"], ["224.0.0.251"],
                        [GLOBAL_V4, "10.0.0.1"], [GLOBAL_V6, "::1"]):
            with self.subTest(answers=answers):
                self.dns["data.hydrosheds.org"] = answers
                with self.assertRaises(M.UnsafeURLError):
                    M.download_resumable(HB, self.tmp / "x.zip", 30, 3)
                self.assertEqual(self.dialled, [])
                self.assertEqual(self.server.requests, [])

    def test_ipv6_global_answer_is_used(self):
        self.dns["data.hydrosheds.org"] = [GLOBAL_V6]
        self.route(HB, body(b"PK\x03\x04 v6"))
        M.download_resumable(HB, self.tmp / "v6.zip", 30, 1)
        self.assertEqual(self.dialled[0][0], (GLOBAL_V6, 443))

    def test_disallowed_url_is_never_contacted(self):
        for url in ("http://data.hydrosheds.org/file/hydrobasins/x.zip", "https://data.hydrosheds.org:8443/file/hydrobasins/x.zip",
                    "https://evil.example/x.zip", "https://u:p@data.hydrosheds.org/file/hydrobasins/x.zip",
                    "file:///etc/passwd", "ftp://data.hydrosheds.org/file/hydrobasins/x.zip"):
            with self.subTest(url=url):
                for call in (lambda: M.download_resumable(url, self.tmp / "x.zip", 30, 3),
                             lambda: M.fetch_bytes(url, 30, 3)):
                    with self.assertRaises(M.UnsafeURLError):
                        call()
                self.assertIsNone(M.head_size(url, 30, retries=3))
        self.assertEqual((self.resolved, self.dialled, self.server.requests), ([], [], []))

    def test_tls_verification_is_never_disabled(self):
        ctx = M._TLS_CONTEXT
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)

    def test_real_tls_wrap_verifies_against_the_url_host(self):
        """The production _wrap_tls (compiled from the script's own source, since setUp patches the seam)."""
        source = SCRIPT.read_text()
        start = source.index("def _wrap_tls(")
        end = source.index("\n\n\n", start)
        namespace = {"Any": object, "socket": socket}
        exec(compile(source[start:end], str(SCRIPT), "exec"), namespace)  # nosec B102: the script's own function
        fake = mock.Mock()
        namespace["_TLS_CONTEXT"] = fake
        namespace["_wrap_tls"]("SOCK", "data.hydrosheds.org")
        fake.wrap_socket.assert_called_once_with("SOCK", server_hostname="data.hydrosheds.org")

    def test_opener_has_no_http_file_ftp_data_or_proxy_handler(self):
        kinds = {type(h) for h in M._OPENER.handlers}
        for forbidden in (urllib.request.HTTPHandler, urllib.request.FileHandler, urllib.request.FTPHandler,
                          urllib.request.DataHandler, urllib.request.ProxyHandler, urllib.request.CacheFTPHandler):
            self.assertNotIn(forbidden, kinds)
        self.assertFalse(any(type(h) is urllib.request.HTTPSHandler for h in M._OPENER.handlers))

    def test_no_direct_urlopen_remains(self):
        source = SCRIPT.read_text()
        self.assertNotIn("urllib.request.urlopen", source)
        self.assertNotIn("build_opener(", source.replace("def build_opener(", "").replace("_OPENER = build_opener()", ""))


class SizeLimits(NetworkCase):
    LIMIT = 1000

    def spy_writes(self):
        """Record the largest .part size ever reached: proves no byte beyond the limit was written."""
        real_open = pathlib.Path.open
        peak = {"bytes": 0}

        class Tracked:
            def __init__(self, f):
                self.f = f
            def write(self, data):
                n = self.f.write(data)
                peak["bytes"] = max(peak["bytes"], self.f.tell())
                return n
            def __getattr__(self, name):
                return getattr(self.f, name)
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return self.f.__exit__(*exc)

        def tracked_open(path, mode="r", *args, **kwargs):
            f = real_open(path, mode, *args, **kwargs)
            return Tracked(f) if path.name.endswith(".part") and ("w" in mode or "a" in mode) else f

        patcher = mock.patch.object(pathlib.Path, "open", tracked_open)
        patcher.start()
        self.addCleanup(patcher.stop)
        return peak

    def test_exactly_at_the_limit_is_accepted(self):
        for length in (True, False):
            with self.subTest(content_length=length):
                self.route(HB, body(b"x" * self.LIMIT, length=length))
                dest = self.tmp / f"at-{length}.zip"
                size, _ = M.download_resumable(HB, dest, 30, 1, max_bytes=self.LIMIT)
                self.assertEqual(size, self.LIMIT)
                self.assertEqual(dest.stat().st_size, self.LIMIT)

    def test_one_byte_over_the_limit_is_refused(self):
        peak = self.spy_writes()
        for length in (True, False):
            with self.subTest(content_length=length):
                self.server.requests.clear()
                self.route(HB, body(b"x" * (self.LIMIT + 1), length=length))
                dest = self.tmp / f"over-{length}.zip"
                with self.assertRaises(M.DownloadSizeError):
                    M.download_resumable(HB, dest, 30, 3, max_bytes=self.LIMIT)
                self.assertFalse(dest.exists())
                self.assertFalse(dest.with_name(dest.name + ".part").exists())
                self.assertEqual(len(self.server.requests), 1, "a size refusal is not retried")
        self.assertLessEqual(peak["bytes"], self.LIMIT)

    def test_oversized_stream_without_length_stops_at_the_limit(self):
        peak = self.spy_writes()
        self.route(HB, body(b"y" * (5 * 1024 * 1024), length=False))
        with self.assertRaises(M.DownloadSizeError):
            M.download_resumable(HB, self.tmp / "big.zip", 30, 1, max_bytes=self.LIMIT)
        self.assertLessEqual(peak["bytes"], self.LIMIT)

    def test_declared_size_over_limit_is_refused_before_writing(self):
        peak = self.spy_writes()
        self.route(HB, body(b"z" * 4000))
        with self.assertRaises(M.DownloadSizeError) as ctx:
            M.download_resumable(HB, self.tmp / "decl.zip", 30, 1, max_bytes=self.LIMIT)
        self.assertIn("nothing was written", str(ctx.exception))
        self.assertEqual(peak["bytes"], 0)

    def test_resume_whose_total_exceeds_the_limit_is_refused(self):
        dest = self.tmp / "resume.zip"
        dest.with_name(dest.name + ".part").write_bytes(b"a" * 600)
        self.route(HB, body(b"a" * 2000, ranges=True))
        with self.assertRaises(M.DownloadSizeError):
            M.download_resumable(HB, dest, 30, 1, max_bytes=self.LIMIT)
        self.assertFalse(dest.exists())

    def test_per_source_limits_are_largest_verified_plus_25_percent_in_whole_mib(self):
        mib = 1024 * 1024
        self.assertEqual(M.DOWNLOAD_LIMITS, {"geoboundaries_ken_adm1": 8 * mib, "hydrobasins_africa_v1c": 655 * mib,
                                             "hydrorivers_africa_v10": 139 * mib, "chirps_v3_monthly_africa": 12 * mib})
        for key, verified in M.VERIFIED_SIZES.items():
            limit = M.DOWNLOAD_LIMITS[key]
            self.assertEqual(limit % mib, 0)
            self.assertGreaterEqual(limit, verified * 1.25)
            self.assertLess(limit - mib, verified * 1.25)
        self.assertEqual(M.GEBOUNDARIES_API_LIMIT, mib)
        self.assertEqual(M.DEFAULT_DOWNLOAD_LIMIT, 655 * mib)

    def test_stage_download_applies_the_source_limit(self):
        root = self.tmp / "root"
        root.mkdir()
        manifest_path = root / "manifest.json"
        manifest = M.load_manifest(manifest_path, root)
        self.route(HB, body(b"x" * 1001))
        with mock.patch.dict(M.DOWNLOAD_LIMITS, {"hydrobasins_africa_v1c": 1000}):
            with self.assertRaises(M.DownloadSizeError):
                M.stage_download("hydrobasins_africa_v1c", "HB", HB, root / "hb.zip", "zip", "v1c", manifest,
                                 manifest_path, root, 30, 2, False)
            with self.assertRaises(M.DownloadSizeError):
                M.stage_download("unknown_source", "?", HB, root / "u.zip", "zip", "v", manifest,
                                 manifest_path, root, 30, 2, False)
        self.assertFalse((root / "hb.zip").exists())
        self.assertNotIn("hb.zip", json.dumps(M.load_manifest(manifest_path, root).get("files", {})))

    def test_chirps_limit_exact_and_plus_one_through_stage_download(self):
        """The REAL configured CHIRPS limit (12 MiB, an ESTIMATE: no CHIRPS v3 Africa artifact has been measured),
        through the production stage_download path, with and without Content-Length."""
        limit = M.DOWNLOAD_LIMITS["chirps_v3_monthly_africa"]
        self.assertEqual(limit, 12 * 1024 * 1024)
        url = M.CHIRPS_INDEX + "chirps-v3.0.1981.01.tif"
        tiff_at_limit = b"II*\x00" + b"\x00" * (limit - 4)
        root = self.tmp / "root"
        root.mkdir()
        manifest_path = root / "manifest.json"
        peak = self.spy_writes()
        for length in (True, False):
            with self.subTest(content_length=length):
                manifest = M.load_manifest(manifest_path, root)
                at, over = root / f"at-{length}.tif", root / f"over-{length}.tif"
                self.route(url, body(tiff_at_limit, length=length))
                self.assertEqual(M.stage_download("chirps_v3_monthly_africa", "CHIRPS", url, at, "tif", "v3.0",
                                                  manifest, manifest_path, root, 30, 1, False), limit)
                self.assertEqual(at.stat().st_size, limit)
                self.route(url, body(tiff_at_limit + b"\x00", length=length))
                with self.assertRaises(M.DownloadSizeError):
                    M.stage_download("chirps_v3_monthly_africa", "CHIRPS", url, over, "tif", "v3.0",
                                     manifest, manifest_path, root, 30, 3, False)
                self.assertFalse(over.exists())
                self.assertFalse(over.with_name(over.name + ".part").exists())
        self.assertEqual(peak["bytes"], limit, "no byte beyond the CHIRPS limit was ever written")

    def test_metadata_limit_exact_and_plus_one(self):
        api = M.GEBOUNDARIES_API
        self.route(api, body(b"{" + b" " * 98 + b"}"))
        self.assertEqual(len(M.fetch_bytes(api, 30, 1, limit=100)), 100)
        self.route(api, body(b"{" + b" " * 99 + b"}"))
        with self.assertRaises(M.DownloadSizeError):
            M.fetch_bytes(api, 30, 3, limit=100)


class TimeoutsAndInterruptions(NetworkCase):
    def test_connect_timeout_is_10s_and_read_timeout_at_most_30s(self):
        self.route(HB, body(b"PK\x03\x04 ok"))
        M.download_resumable(HB, self.tmp / "t.zip", 60, 1)          # a caller asking for 60 s gets 30 s
        self.assertEqual(self.dialled[0][1], 10.0)
        self.assertEqual(self.sock_timeouts[0], 30.0)
        self.assertEqual((M.CONNECT_TIMEOUT_S, M.MAX_READ_TIMEOUT_S), (10, 30))
        self.assertEqual(M.effective_read_timeout(None), 30.0)
        self.assertEqual(M.effective_read_timeout(7), 7.0)

    def test_read_inactivity_fails_safely_and_is_not_reported_complete(self):
        self.route(HB, stalled(100, b"PK\x03\x04012345", stall_s=3))
        dest = self.tmp / "stall.zip"
        started = time.monotonic()
        with self.assertRaises(M.DownloadError):
            M.download_resumable(HB, dest, 1, 1)
        self.assertLess(time.monotonic() - started, 2.9, "the read timeout, not the server, ended the transfer")
        self.assertFalse(dest.exists(), "a stalled transfer is never reported complete")

    def test_interrupted_transfer_is_not_reported_complete_and_resumes(self):
        data = small_zip()
        self.route(HB, truncated(len(data), data[:100]))
        dest = self.tmp / "int.zip"
        with self.assertRaises(M.DownloadError):
            M.download_resumable(HB, dest, 30, 1)
        self.assertFalse(dest.exists())
        part = dest.with_name(dest.name + ".part")
        self.assertEqual(part.read_bytes(), data[:100])
        self.route(HB, body(data, ranges=True))
        size, _ = M.download_resumable(HB, dest, 30, 1)
        self.assertEqual((size, dest.read_bytes()), (len(data), data))
        self.assertEqual(self.server.requests[-1][3].get("Range"), "bytes=100-")

    def test_cli_rejects_timeouts_above_30s(self):
        for argv in (["--timeout", "31"], ["--metadata-timeout", "31"], ["--timeout", "60"]):
            with self.subTest(argv=argv), mock.patch.object(sys, "argv", ["download_m3_inputs.py", *argv]), \
                    mock.patch.object(M, "make_dirs", side_effect=AssertionError("arguments were accepted")), \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    M.main()
                self.assertEqual(ctx.exception.code, 2)


class Diagnostics(NetworkCase):
    def test_credentials_and_query_values_never_reach_logs_or_errors(self):
        root = self.tmp / "root"
        root.mkdir()
        manifest_path = root / "manifest.json"
        manifest = M.load_manifest(manifest_path, root)
        self.route(HB + "?token=TOPSECRETVALUE", body(b"", status=404))
        with self.assertLogs(level="DEBUG") as logs:
            for url in ("https://user:s3cretPW@data.hydrosheds.org/file/hydrobasins/x.zip", HB + "?token=TOPSECRETVALUE"):
                with self.assertRaises(M.DownloadError) as ctx:
                    M.stage_download("hydrobasins_africa_v1c", "HB", url, root / "x.zip", "zip", "v", manifest,
                                     manifest_path, root, 30, 2, False)
                self.assertNotIn("s3cretPW", str(ctx.exception))
                self.assertNotIn("TOPSECRETVALUE", str(ctx.exception))
        text = "\n".join(logs.output)
        self.assertNotIn("s3cretPW", text)
        self.assertNotIn("TOPSECRETVALUE", text)
        self.assertIn("data.hydrosheds.org/file/hydrobasins", text, "the diagnostic still names the source")

    def test_head_size_of_refused_destination_is_skipped_with_a_warning(self):
        with self.assertLogs(level="WARNING") as logs:
            self.assertIsNone(M.head_size("https://evil.example/x.zip", 30, retries=3))
        self.assertIn("not an approved source", "\n".join(logs.output))
        self.route(HB, body(b"12345"))
        self.assertEqual(M.head_size(HB, 30, retries=1), 5)

    def test_chirps_listing_uses_only_links_inside_the_index_directory(self):
        index = M.CHIRPS_INDEX
        html = "".join(f'<a href="{h}">x</a>' for h in (
            "chirps-v3.0.1981.01.tif", index + "chirps-v3.0.1981.02.tif",
            "https://evil.example/products/CHIRPS/v3.0/monthly/africa/tifs/chirps-v3.0.1981.03.tif",
            "http://data.chc.ucsb.edu/products/CHIRPS/v3.0/monthly/africa/tifs/chirps-v3.0.1981.04.tif",
            "../../global/tifs/chirps-v3.0.1981.05.tif", "sub/chirps-v3.0.1981.06.tif",
            "chirps-v3.0.1981.07.tif?x=1", "//evil.example/chirps-v3.0.1981.08.tif", "README.txt"))
        self.route(index, body(html.encode()))
        found, _raw = M.chirps_listing(30, 1, 1981, None)
        self.assertEqual(found, [("chirps-v3.0.1981.01.tif", index + "chirps-v3.0.1981.01.tif"),
                                 ("chirps-v3.0.1981.02.tif", index + "chirps-v3.0.1981.02.tif")])
        self.assertEqual(self.server.hosts_contacted(), {"data.chc.ucsb.edu"})


class TimeoutValidation(NetworkCase):
    """M5.2 WS1 acceptance: the CLI bounds, and what the connect timeout actually does."""

    def parsed(self, argv):
        """main()'s parsed arguments if they were accepted (main stops right after validation), else the exit code."""
        captured = {}
        real_parse = M.argparse.ArgumentParser.parse_args

        def spy(parser, *a, **k):
            captured["args"] = real_parse(parser, *a, **k)
            return captured["args"]

        class Accepted(Exception):
            pass

        with mock.patch.object(sys, "argv", ["download_m3_inputs.py", *argv]), \
                mock.patch.object(M.argparse.ArgumentParser, "parse_args", spy), \
                mock.patch.object(M, "make_dirs", side_effect=Accepted), \
                contextlib.redirect_stderr(io.StringIO()):
            try:
                M.main()
            except Accepted:
                return captured["args"]
            except SystemExit as exc:
                return exc.code
        self.fail("main() neither accepted nor rejected the arguments")

    def test_defaults_are_30s_and_15s(self):
        args = self.parsed([])
        self.assertEqual((args.timeout, args.metadata_timeout), (30, 15))

    def test_boundaries_are_accepted(self):
        for argv in (["--timeout", "5"], ["--timeout", "30"], ["--metadata-timeout", "3"], ["--metadata-timeout", "30"]):
            with self.subTest(argv=argv):
                self.assertNotIsInstance(self.parsed(argv), int)

    def test_negative_zero_small_large_and_non_numeric_values_are_rejected(self):
        for argv in (["--timeout", "-1"], ["--timeout", "0"], ["--timeout", "4"], ["--timeout", "31"],
                     ["--timeout", "abc"], ["--timeout", "10.5"], ["--metadata-timeout", "-5"],
                     ["--metadata-timeout", "0"], ["--metadata-timeout", "2"], ["--metadata-timeout", "31"]):
            with self.subTest(argv=argv):
                self.assertEqual(self.parsed(argv), 2)

    def test_help_states_the_implemented_rule(self):
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["download_m3_inputs.py", "--help"]), contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit):
                M.main()
        text = " ".join(out.getvalue().split())
        self.assertIn("5-30 (default: 30)", text)
        self.assertIn("3-30 (default: 15)", text)
        self.assertIn("times out after 10s or this value, whichever is shorter", text)

    def test_connect_timeout_is_min_of_10s_and_the_read_timeout(self):
        self.route(HB, body(b"PK\x03\x04 ok"))
        for requested, connect, read in ((30, 10.0, 30.0), (15, 10.0, 15.0), (5, 5.0, 5.0), (3, 3.0, 3.0)):
            with self.subTest(requested=requested):
                self.dialled.clear()
                self.sock_timeouts.clear()
                M.download_resumable(HB, self.tmp / f"c{requested}.zip", requested, 1)
                self.assertEqual(self.dialled[0][1], connect)
                self.assertEqual(self.sock_timeouts[0], read, "the read timeout is set before the TLS handshake")

    def test_connect_timeout_fails_safely_with_a_useful_redacted_diagnostic(self):
        def timing_out(address, timeout):
            self.dialled.append((address, timeout))
            raise TimeoutError("timed out")

        self.dns["data.hydrosheds.org"] = [GLOBAL_V4, GLOBAL_V6]
        url = "https://data.hydrosheds.org/file/hydrobasins/x.zip?token=TOPSECRETVALUE"
        dest = self.tmp / "ct.zip"
        with mock.patch.object(M, "_dial", timing_out), self.assertLogs(level="WARNING") as logs:
            with self.assertRaises(M.DownloadError) as ctx:
                M.download_resumable(url, dest, 30, 2)
        message = str(ctx.exception)
        self.assertIn("timed out", message)
        self.assertIn("data.hydrosheds.org/file/hydrobasins/x.zip", message)
        self.assertNotIn("TOPSECRETVALUE", message + "\n".join(logs.output))
        # every validated address is tried once per attempt, each with the 10 s limit; 2 attempts
        self.assertEqual(self.dialled, [((GLOBAL_V4, 443), 10.0), ((GLOBAL_V6, 443), 10.0)] * 2)
        self.assertFalse(dest.exists())
        self.assertFalse(dest.with_name(dest.name + ".part").exists())
        self.assertEqual(self.server.requests, [])


class EnvironmentProxy(NetworkCase):
    """M5.2 WS1 acceptance: proxy variables in the environment do not change where the downloader connects.
    The policy is "proxies are not used": every connection goes directly to the validated address of the approved
    host, so the address checks and TLS verification apply to the real destination, not to a proxy."""

    def setUp(self) -> None:
        super().setUp()
        self.proxy = RecordingProxy()
        self.addCleanup(self.proxy.close)

    def run_with_proxy(self, fn, no_proxy: str = "", proxy_url: str | None = None):
        env = proxy_environment(proxy_url or self.proxy.url, no_proxy)
        with mock.patch.dict(os.environ, env), mock.patch.object(M, "_OPENER", M.build_opener()):
            return fn()          # the opener is rebuilt INSIDE the proxy environment

    def test_opener_built_in_a_proxy_environment_has_no_proxy_handler(self):
        opener = self.run_with_proxy(M.build_opener)
        self.assertFalse(any(isinstance(h, urllib.request.ProxyHandler) for h in opener.handlers))

    def test_configured_https_proxy_is_not_used_the_destination_is_reached_directly(self):
        data = small_zip()
        self.route(HB, body(data))
        dest = self.tmp / "p.zip"
        size, _ = self.run_with_proxy(lambda: M.download_resumable(HB, dest, 30, 1))
        self.assertEqual((size, dest.read_bytes()), (len(data), data))
        self.assertEqual(self.proxy.requests, [])
        self.assertEqual(self.dialled[0][0], (GLOBAL_V4, 443))
        self.assertEqual(self.resolved, ["data.hydrosheds.org"])

    def test_malformed_proxy_configuration_does_not_change_the_connection(self):
        self.route(HB, body(b"PK\x03\x04 ok"))
        for bad in ("::::not a url", "http://[bad", "socks5://127.0.0.1:1", "http://127.0.0.1:0", "http://:@:"):
            with self.subTest(proxy=bad):
                self.dialled.clear()
                self.run_with_proxy(lambda: M.download_resumable(HB, self.tmp / "m.zip", 30, 1), proxy_url=bad)
                self.assertEqual(self.dialled[0][0], (GLOBAL_V4, 443))
                (self.tmp / "m.zip").unlink()

    def test_no_proxy_for_a_permitted_destination_gives_the_same_direct_connection(self):
        self.route(HB, body(b"PK\x03\x04 ok"))
        for no_proxy in ("data.hydrosheds.org", ".hydrosheds.org", "*", ""):
            with self.subTest(no_proxy=no_proxy):
                self.dialled.clear()
                self.run_with_proxy(lambda: M.download_resumable(HB, self.tmp / "n.zip", 30, 1), no_proxy=no_proxy)
                self.assertEqual(self.dialled[0][0], (GLOBAL_V4, 443))
                (self.tmp / "n.zip").unlink()
        self.assertEqual(self.proxy.requests, [])

    def test_prohibited_destinations_are_refused_and_nothing_reaches_the_proxy(self):
        self.dns["evil.example"] = [GLOBAL_V4]
        for url in ("https://evil.example/x.zip", "http://data.hydrosheds.org/file/hydrobasins/x.zip",
                    "https://data.hydrosheds.org:8443/file/hydrobasins/x.zip", "https://127.0.0.1/file/hydrobasins/x.zip"):
            with self.subTest(url=url):
                with self.assertRaises(M.UnsafeURLError):
                    self.run_with_proxy(lambda: M.download_resumable(url, self.tmp / "x.zip", 30, 3))
        self.dns["data.hydrosheds.org"] = ["10.0.0.7"]           # approved name, internal address
        with self.assertRaises(M.UnsafeURLError):
            self.run_with_proxy(lambda: M.download_resumable(HB, self.tmp / "x.zip", 30, 3))
        self.assertEqual((self.proxy.requests, self.dialled, self.server.requests), ([], [], []))

    def test_tls_verification_stays_enabled_in_a_proxy_environment(self):
        self.route(HB, body(b"PK\x03\x04 ok"))
        self.run_with_proxy(lambda: M.download_resumable(HB, self.tmp / "t.zip", 30, 1))
        self.assertEqual(self.tls_hosts, ["data.hydrosheds.org"])
        self.assertEqual(M._TLS_CONTEXT.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(M._TLS_CONTEXT.check_hostname)

    def test_credentials_reach_neither_the_proxy_nor_the_logs_nor_the_server(self):
        self.route(HB, body(b"PK\x03\x04 ok"))
        with self.assertLogs(level="DEBUG") as logs:
            with self.assertRaises(M.UnsafeURLError) as ctx:
                self.run_with_proxy(lambda: M.download_resumable(
                    "https://user:URLSECRET@data.hydrosheds.org/file/hydrobasins/x.zip", self.tmp / "c.zip", 30, 1))
            logging.getLogger().warning("marker")              # assertLogs needs one record even if none leaked
            self.run_with_proxy(lambda: M.download_resumable(HB, self.tmp / "c.zip", 30, 1))
        text = "\n".join(logs.output) + str(ctx.exception)
        for secret in ("URLSECRET", "PROXYSECRET", "proxyuser"):
            self.assertNotIn(secret, text)
        self.assertEqual(self.proxy.requests, [])
        for _m, _host, _path, headers in self.server.requests:
            self.assertFalse({k.lower() for k in headers} & {"proxy-authorization", "authorization"})

    def test_unsafe_redirect_cannot_use_the_proxy_to_bypass_the_policy(self):
        for target in ("http://media.githubusercontent.com/media/wmgeolab/geoBoundaries/x.zip",
                       "https://evil.example/x.zip", "https://169.254.169.254/latest/meta-data/"):
            with self.subTest(target=target):
                self.route(GB_LINK, redirect(target))
                with self.assertRaises(M.UnsafeURLError):
                    self.run_with_proxy(lambda: M.download_resumable(GB_LINK, self.tmp / "r.zip", 30, 3))
        self.assertEqual(self.proxy.requests, [])
        self.assertEqual({address for (address, _port), _t in self.dialled}, {GLOBAL_V4}, "only github.com was dialled")


# ---- 4. B110 / B311 -----------------------------------------------------------------------------------------------
class RetryDelay(unittest.TestCase):
    def test_unparsable_retry_after_is_logged_and_the_backoff_applies(self):
        for header in ("garbage", "Wed, 99 Foo 2026", "nan", "-inf"):
            with self.subTest(header=header), self.assertLogs(level="DEBUG") as logs:
                wait = M.retry_delay(1, header)
                self.assertTrue(3.0 <= wait <= 5.0, wait)
                self.assertIn("Retry-After", "\n".join(logs.output))

    def test_parsable_retry_after_is_honoured_and_bounded(self):
        self.assertEqual(M.retry_delay(1, "10"), 10.0)
        self.assertEqual(M.retry_delay(1, "100000"), 180.0)
        self.assertEqual(M.retry_delay(1, "Wed, 21 Oct 2015 07:28:00 GMT"), 1.0)

    def test_jitter_is_bounded_backoff_and_the_only_use_of_random(self):
        for attempt, low, high in ((1, 3.0, 5.0), (2, 6.0, 8.0), (3, 12.0, 14.0), (10, 120.0, 120.0)):
            for _ in range(200):
                self.assertTrue(low <= M.retry_delay(attempt) <= high)
        source = SCRIPT.read_text()
        self.assertEqual(source.count("random."), 1, "random is used for retry jitter only")
        self.assertIn("random.uniform(", inspect.getsource(M.retry_delay))


# ---- 5. what the old script did (runs against both; PE_DOWNLOADER_UNDER_TEST=<old copy>) -------------------------
class PreFixBehaviour(unittest.TestCase):
    """Only functions that existed before the fix, and only file:// and http://127.0.0.1 URLs."""

    def setUp(self):
        self.server = Server()
        self.addCleanup(self.server.close)
        self.tmp = Path(tempfile.mkdtemp(prefix="pe-dl-old-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        sleeper = mock.patch.object(M.time, "sleep", lambda s: None)
        sleeper.start()
        self.addCleanup(sleeper.stop)
        self.server.routes[("127.0.0.1", "/file/hydrobasins/x.zip")] = body(b"PK\x03\x04 internal-only content")

    def test_file_url_is_not_downloaded(self):
        src = self.tmp / "local-secret.txt"
        src.write_bytes(b"local file content")
        dest = self.tmp / "out.bin"
        with self.assertRaises(M.DownloadError):
            M.download_resumable(src.as_uri(), dest, 5, 1)
        self.assertFalse(dest.exists())

    def test_file_url_is_not_fetched(self):
        src = self.tmp / "local.json"
        src.write_bytes(b"{}")
        with self.assertRaises(M.DownloadError):
            M.fetch_bytes(src.as_uri(), 5, 1)

    def test_plain_http_to_loopback_is_not_contacted(self):
        url = f"http://127.0.0.1:{self.server.port}/file/hydrobasins/x.zip"
        dest = self.tmp / "out.zip"
        with self.assertRaises(M.DownloadError):
            M.download_resumable(url, dest, 5, 1)
        self.assertIsNone(M.head_size(url, 5, retries=1))
        self.assertEqual(self.server.requests, [])
        self.assertFalse(dest.exists())

    def test_unparsable_retry_after_is_not_silently_dropped(self):
        with self.assertLogs(level="DEBUG"):
            M.retry_delay(1, "garbage")

    def test_environment_proxy_is_not_contacted(self):
        """d3539c2 and earlier: urllib's default opener sent every request through HTTP(S)_PROXY."""
        proxy = RecordingProxy()
        self.addCleanup(proxy.close)
        with mock.patch.dict(os.environ, proxy_environment(proxy.url)):
            with self.assertRaises(M.DownloadError):
                M.fetch_bytes("https://data.hydrosheds.org/file/hydrobasins/x.zip", 5, 1)
        self.assertEqual(proxy.requests, [])

    def test_cli_rejects_read_timeout_above_30s(self):
        with mock.patch.object(sys, "argv", ["download_m3_inputs.py", "--timeout", "60"]), \
                mock.patch.object(M, "make_dirs", side_effect=AssertionError("arguments were accepted")), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                M.main()


if __name__ == "__main__":
    logging.basicConfig(level=logging.CRITICAL)
    unittest.main()
