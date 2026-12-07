#!/usr/bin/env python3
"""Resumable acquisition of shared, real M3 source inputs for the PE InSAR City Twin.

Standard-library only. Designed for Ubuntu/WSL. Downloads public foundation inputs:
  * geoBoundaries Kenya ADM1 metadata + source ZIP
  * HydroBASINS Africa standard v1c, levels 01-12
  * HydroRIVERS Africa v1.0 geodatabase ZIP
  * CHIRPS v3 monthly Africa GeoTIFFs from 1981 through the latest listed month

The script does NOT download DEM / WorldCover / SoilGrids yet. Their exact tile/subset
requests must be computed from the county and upstream-catchment geometries first.

Resumability: .part files + HTTP Range, retries/backoff, atomic rename, per-file SHA256,
atomic manifest updates, single-process lock and continued processing after individual
file failures. Re-running the same command resumes incomplete items and skips verified
files.

Network policy (M5.2 WS1). Every request — the first one and every redirect hop — goes through
one opener that accepts only https://, port 443, no user information, no IP literal, and only
an exact host + path prefix from ALLOWED_SOURCES. The host name is resolved once per
connection; every address must be globally routable (no loopback, private, link-local,
multicast, unspecified or reserved address, IPv4 or IPv6) and the connection is made to that
validated address, with TLS certificate and host-name verification against the original name.
At most MAX_REDIRECTS redirects are followed. The connection timeout is CONNECT_TIMEOUT_S; the
read inactivity timeout is at most MAX_READ_TIMEOUT_S. Every source has a finite byte limit,
enforced while streaming. Proxies are not used (no ProxyHandler): the policy is applied to the
real destination, which a proxy would hide.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import email.utils
import hashlib
import html.parser
import http.client
import ipaddress
import json
import logging
import math
import os
import random
import re
import shutil
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:
    import fcntl  # Linux/WSL
except ImportError:  # pragma: no cover - this script is explicitly for WSL/Linux
    fcntl = None

USER_AGENT = "PE-M3-Source-Acquirer/1.1 (+Weespas InSAR City Digital Twin; resumable downloader)"
CHIRPS_INDEX = "https://data.chc.ucsb.edu/products/CHIRPS/v3.0/monthly/africa/tifs/"
CHIRPS_README = "https://data.chc.ucsb.edu/products/CHIRPS/v3.0/README-CHIRPSv3.0.txt"
GEBOUNDARIES_API = "https://www.geoboundaries.org/api/current/gbOpen/KEN/ADM1/"
HYDROBASINS_URL = "https://data.hydrosheds.org/file/hydrobasins/standard/hybas_af_lev01-12_v1c.zip"
HYDRORIVERS_URL = "https://data.hydrosheds.org/file/HydroRIVERS/HydroRIVERS_v10_af.gdb.zip"

class DownloadError(RuntimeError):
    pass

class PermanentHTTPError(DownloadError):
    pass

class StorageError(DownloadError):
    pass

class RefusedDownload(DownloadError):
    """A request the network policy does not allow, or a response over its size limit. Never retried: the same
    request would be refused again, and repeating a request to a refused destination is what must not happen."""

class UnsafeURLError(RefusedDownload):
    pass

class DownloadSizeError(RefusedDownload):
    pass


# ---- network policy (M5.2 WS1 final security hardening) -------------------------------------------------------------
MIB = 1024 * 1024
HTTPS_PORT = 443
CONNECT_TIMEOUT_S = 10       # TCP connection establishment, per validated address
MAX_READ_TIMEOUT_S = 30      # read inactivity: the longest wait for the next bytes once connected
MAX_REDIRECTS = 5            # five redirects are followed; a sixth is refused

# EXACT host names (no suffix or sub-domain matching) and the path prefixes each may serve. Evidence for every row
# (observed 2026-11-30, redirects not followed automatically; the real acquisition record ~/.local/share/
# pe-m3-inputs/manifest.json): docs/insar-city-digital-twin/m5-2/ws1-bandit-closure-report.md, section 5.
ALLOWED_SOURCES: Dict[str, Tuple[str, ...]] = {
    "www.geoboundaries.org": ("/api/current/gbOpen/KEN/ADM1/",             # GEBOUNDARIES_API (metadata JSON)
                              "/data/snapshots/"),                         # the API's current staticDownloadLink
    "github.com": ("/wmgeolab/geoBoundaries/",),                           # the staticDownloadLink of the acquired
    "media.githubusercontent.com": ("/media/wmgeolab/geoBoundaries/",),    # release, and where it redirects (302)
    "data.hydrosheds.org": ("/file/hydrobasins/", "/file/HydroRIVERS/"),   # HYDROBASINS_URL, HYDRORIVERS_URL
    "data.chc.ucsb.edu": ("/products/CHIRPS/v3.0/",),                      # CHIRPS_INDEX, CHIRPS_README, the TIFFs
}


def size_limit(largest_verified_bytes: int) -> int:
    """The download limit of a source: its largest verified legitimate artifact + 25 %, rounded up to a whole MiB."""
    with_margin = -(-largest_verified_bytes * 5 // 4)
    return -(-with_margin // MIB) * MIB


# Largest verified legitimate artifact per source, in bytes (evidence: the report, section 14).
VERIFIED_SIZES: Dict[str, int] = {
    "geoboundaries_ken_adm1": 6_029_757,       # the API's current ZIP (live Content-Length); the acquired one: 5,728,988
    "hydrobasins_africa_v1c": 549_296_874,     # manifest.json; live Content-Length
    "hydrorivers_africa_v10": 116_303_789,     # manifest.json; live Content-Length
    # NOT OBSERVED (data.chc.ucsb.edu unreachable from the build host): the upper bound of one monthly Africa
    # GeoTIFF, 1500 x 1600 float32 = 9,600,000 bytes of raster before LZW compression.
    "chirps_v3_monthly_africa": 9_600_000,
}
DOWNLOAD_LIMITS: Dict[str, int] = {key: size_limit(value) for key, value in VERIFIED_SIZES.items()}
DEFAULT_DOWNLOAD_LIMIT = max(DOWNLOAD_LIMITS.values())   # a caller that names no source still has a finite limit
GEBOUNDARIES_API_LIMIT = size_limit(2_098)               # the live response (the stored copy is 1,777 bytes)
CHIRPS_INDEX_LIMIT = 15 * MIB                             # unchanged existing caps: not observable (host unreachable)
CHIRPS_README_LIMIT = 5 * MIB

_UNSAFE_URL_CHARS = re.compile(r"[\x00-\x20\x7f\\]")


def redact_url(url: Any) -> str:
    """A URL for logs and messages: user information and the query are removed, control characters replaced."""
    text = str(url)[:512]
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return "<unparseable URL>"
    netloc = parts.netloc
    if "@" in netloc:
        netloc = "<credentials-removed>@" + netloc.rsplit("@", 1)[1]
    shown = urllib.parse.urlunsplit((parts.scheme, netloc, parts.path, "<redacted>" if parts.query else "", ""))
    return "".join(ch if ch.isprintable() else "?" for ch in shown)


def validate_url(url: Any) -> urllib.parse.SplitResult:
    """Refuse (UnsafeURLError) anything but an https:// URL on port 443, with no user information and no IP
    literal, whose host is EXACTLY one in ALLOWED_SOURCES and whose path is under one of that host's prefixes."""
    shown = redact_url(url)
    if not isinstance(url, str) or not url or len(url) > 2048 or not url.isascii() or _UNSAFE_URL_CHARS.search(url):
        raise UnsafeURLError(f"Refused malformed URL: {shown}")
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise UnsafeURLError(f"Refused malformed URL: {shown}") from exc
    if parts.scheme.lower() != "https":
        raise UnsafeURLError(f"Refused URL scheme {parts.scheme!r} (only https is allowed): {shown}")
    if "@" in parts.netloc:
        raise UnsafeURLError(f"Refused URL with embedded credentials: {shown}")
    host = parts.hostname
    if not host:
        raise UnsafeURLError(f"Refused URL without a host: {shown}")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise UnsafeURLError(f"Refused IP-literal host (a host name from the allowlist is required): {shown}")
    if port is not None and port != HTTPS_PORT:
        raise UnsafeURLError(f"Refused port {port} (only {HTTPS_PORT}): {shown}")
    prefixes = ALLOWED_SOURCES.get(host)
    if prefixes is None:
        raise UnsafeURLError(f"Refused host {host!r}: not an approved source: {shown}")
    decoded = urllib.parse.unquote(parts.path)
    if any(segment in (".", "..") for segment in decoded.split("/")) or "\\" in decoded:
        raise UnsafeURLError(f"Refused path with dot segments: {shown}")
    if not (parts.path.startswith(prefixes) and decoded.startswith(prefixes)):
        raise UnsafeURLError(f"Refused path outside the approved prefixes of {host}: {shown}")
    return parts


_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def address_refusal(ip: Any) -> Optional[str]:
    """Why a resolved address may not be connected to, or None for a globally routable unicast address. IPv6
    forms that carry an IPv4 address (IPv4-mapped, NAT64, 6to4, Teredo) are judged by that address as well."""
    embedded: List[Any] = []
    if ip.version == 6:
        if ip.ipv4_mapped is not None:
            embedded.append(ip.ipv4_mapped)
        if ip in _NAT64:
            embedded.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
        if ip.sixtofour is not None:
            embedded.append(ip.sixtofour)
        if ip.teredo is not None:
            embedded.extend(ip.teredo)
    for candidate in [ip] + embedded:
        for name in ("is_unspecified", "is_loopback", "is_link_local", "is_multicast", "is_private", "is_reserved"):
            if getattr(candidate, name):
                return f"{name[3:].replace('_', '-')} address {candidate}"
        if not candidate.is_global:
            return f"non-global address {candidate}"
    return None


_RESOLVE = socket.getaddrinfo          # replaced in the tests only (no external DNS is used there)


def resolve_destination(host: str, port: int) -> List[Tuple[str, int]]:
    """The addresses to connect to: ALL A/AAAA answers must be acceptable, otherwise the destination is refused."""
    try:
        answers = _RESOLVE(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError) as exc:
        raise UnsafeURLError(f"Refused {host}: the name does not resolve ({exc.__class__.__name__})") from exc
    addresses: List[Tuple[str, int]] = []
    for family, _type, _proto, _canon, sockaddr in answers:
        if family not in (socket.AF_INET, socket.AF_INET6):
            raise UnsafeURLError(f"Refused {host}: unexpected address family {family}")
        try:
            ip = ipaddress.ip_address(str(sockaddr[0]).split("%", 1)[0])
        except ValueError as exc:
            raise UnsafeURLError(f"Refused {host}: unparseable resolved address") from exc
        reason = address_refusal(ip)
        if reason:
            raise UnsafeURLError(f"Refused {host}: it resolves to a {reason}")
        if (str(ip), port) not in addresses:
            addresses.append((str(ip), port))
    if not addresses:
        raise UnsafeURLError(f"Refused {host}: the name resolves to no address")
    return addresses


_TLS_CONTEXT = ssl.create_default_context()   # CERT_REQUIRED + check_hostname; never relaxed


def _dial(address: Tuple[str, int], timeout: float) -> socket.socket:
    return socket.create_connection(address, timeout=timeout)


def _wrap_tls(sock: socket.socket, host: str) -> Any:
    return _TLS_CONTEXT.wrap_socket(sock, server_hostname=host)


def effective_read_timeout(timeout: Any) -> float:
    if isinstance(timeout, (int, float)) and not isinstance(timeout, bool) and 0 < timeout:
        return float(min(timeout, MAX_READ_TIMEOUT_S))
    return float(MAX_READ_TIMEOUT_S)


class _PolicyHTTPSConnection(http.client.HTTPSConnection):
    """Connects only to an approved host on 443, to an address validated in this call (the name is not looked up
    a second time), within CONNECT_TIMEOUT_S; then verifies TLS against the host name; reads time out after the
    read inactivity timeout."""

    def connect(self) -> None:
        if self.port != HTTPS_PORT or self.host not in ALLOWED_SOURCES:
            raise UnsafeURLError(f"Refused connection to {self.host}:{self.port}")
        addresses = resolve_destination(self.host, self.port)
        read_timeout = effective_read_timeout(self.timeout)
        connect_timeout = min(float(CONNECT_TIMEOUT_S), read_timeout)
        last_error: Optional[OSError] = None
        for address in addresses:
            try:
                sock = _dial(address, connect_timeout)
            except OSError as exc:
                last_error = exc
                continue
            try:
                sock.settimeout(read_timeout)
                self.sock = _wrap_tls(sock, self.host)
            except BaseException:
                sock.close()
                raise
            return
        raise last_error or OSError(f"no address of {self.host} accepted a connection")


class _PolicyHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self) -> None:
        super().__init__(context=_TLS_CONTEXT)

    def https_open(self, req: urllib.request.Request) -> Any:
        validate_url(req.full_url)
        return self.do_open(_PolicyHTTPSConnection, req, context=_TLS_CONTEXT)


class _PolicyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Every redirect target passes validate_url() before it is requested; at most MAX_REDIRECTS are followed."""
    max_redirections = MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        hops = getattr(req, "policy_redirects", 0) + 1
        try:
            if hops > MAX_REDIRECTS:
                raise UnsafeURLError(f"Refused redirect {hops}: more than {MAX_REDIRECTS} redirects, "
                                     f"starting from {redact_url(req.full_url)}")
            validate_url(newurl)
        except UnsafeURLError:
            fp.close()
            raise
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            new.policy_redirects = hops
        return new


def build_opener() -> urllib.request.OpenerDirector:
    """HTTPS only: no HTTP, file, FTP, data or proxy handler is installed."""
    opener = urllib.request.OpenerDirector()
    for handler in (_PolicyHTTPSHandler(), _PolicyRedirectHandler(), urllib.request.HTTPDefaultErrorHandler(),
                    urllib.request.HTTPErrorProcessor(), urllib.request.UnknownHandler()):
        opener.add_handler(handler)
    return opener


_OPENER = build_opener()


def open_url(request: urllib.request.Request, timeout: Any) -> Any:
    """The only way this script makes a request."""
    validate_url(request.full_url)
    return _OPENER.open(request, timeout=effective_read_timeout(timeout))

class DirectoryIndexParser(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hrefs: List[str] = []
    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if tag.lower() == "a":
            values = dict(attrs)
            href = values.get("href")
            if href:
                self.hrefs.append(href)


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def human_bytes(value: Optional[int]) -> str:
    if value is None:
        return "unknown"
    amount = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if amount < 1024 or unit == "TiB":
            return f"{amount:.1f} {unit}"
        amount /= 1024
    return f"{amount:.1f} TiB"


def make_request(url: str, method: str = "GET", headers: Optional[Dict[str, str]] = None) -> urllib.request.Request:
    merged = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
    if headers:
        merged.update(headers)
    return urllib.request.Request(url, headers=merged, method=method)


def retry_delay(attempt: int, retry_after: Optional[str] = None) -> float:
    if retry_after:
        try:
            seconds = float(retry_after)
            if math.isfinite(seconds):
                return min(max(seconds, 1.0), 180.0)
            logging.debug("Ignoring non-finite Retry-After header %r; using computed backoff", retry_after[:64])
        except ValueError:
            try:
                parsed = email.utils.parsedate_to_datetime(retry_after)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=dt.timezone.utc)
                seconds = (parsed - dt.datetime.now(dt.timezone.utc)).total_seconds()
                return min(max(seconds, 1.0), 180.0)
            except (TypeError, ValueError, OverflowError, IndexError) as exc:
                # Neither a number nor an HTTP date: the header is ignored, the computed backoff below applies.
                logging.debug("Ignoring unparsable Retry-After header %r (%s); using computed backoff",
                              retry_after[:64], exc.__class__.__name__)
    jitter = random.uniform(0.0, 2.0)  # nosec B311  # retry-delay jitter that spreads reconnects; it is never a secret, token, identifier or file name
    return min(3.0 * (2 ** max(0, attempt - 1)) + jitter, 120.0)


def fetch_bytes(url: str, timeout: int, retries: int = 7, limit: int = 25 * 1024 * 1024) -> bytes:
    """Fetch a modest metadata/index response with bounded retries."""
    last_error: Optional[BaseException] = None
    for attempt in range(1, retries + 1):
        try:
            with open_url(make_request(url), timeout) as response:
                data = response.read(limit + 1)
                if len(data) > limit:
                    raise DownloadSizeError(f"Metadata response exceeded {human_bytes(limit)}: {redact_url(url)}")
                return data
        except RefusedDownload:
            raise
        except urllib.error.HTTPError as exc:
            if exc.code in (408, 425, 429, 500, 502, 503, 504):
                last_error = exc
                wait = retry_delay(attempt, exc.headers.get("Retry-After"))
                logging.warning("HTTP %s for metadata; retry %d/%d in %.1fs: %s", exc.code, attempt, retries, wait, redact_url(url))
                if attempt < retries:
                    time.sleep(wait)
                    continue
            raise PermanentHTTPError(f"HTTP {exc.code} while fetching {redact_url(url)}: {exc.reason}") from exc
        except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError, OSError) as exc:
            last_error = exc
            wait = retry_delay(attempt)
            logging.warning("Network/metadata error; retry %d/%d in %.1fs: %s (%s)", attempt, retries, wait, redact_url(url), exc)
            if attempt < retries:
                time.sleep(wait)
                continue
    raise DownloadError(f"Metadata fetch failed after {retries} attempts: {redact_url(url)}: {last_error}")


def head_size(url: str, timeout: int, retries: int = 3) -> Optional[int]:
    for attempt in range(1, retries + 1):
        try:
            req = make_request(url, method="HEAD")
            with open_url(req, timeout) as response:
                raw = response.headers.get("Content-Length")
                return int(raw) if raw and raw.isdigit() else None
        except urllib.error.HTTPError as exc:
            if exc.code in (405, 501, 403, 404):
                return None
            if exc.code in (408, 425, 429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(retry_delay(attempt, exc.headers.get("Retry-After")))
                continue
            return None
        except RefusedDownload as exc:
            # No size estimate for a refused destination; the download itself is refused (and reported) later.
            logging.warning("Size estimate skipped: %s", exc)
            return None
        except Exception:
            if attempt < retries:
                time.sleep(retry_delay(attempt))
    return None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(8 * 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def atomic_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + f".{os.getpid()}.tmp")
    with temp.open("w", encoding="utf-8") as stream:
        json.dump(payload, stream, indent=2, sort_keys=True, ensure_ascii=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


def load_manifest(path: Path, root: Path) -> Dict[str, Any]:
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("schema_version") != 1:
                raise ValueError("unsupported manifest schema")
            data.setdefault("files", {})
            data.setdefault("datasets", {})
            return data
        except Exception as exc:
            backup = path.with_suffix(path.suffix + ".invalid-" + dt.datetime.now().strftime("%Y%m%d%H%M%S"))
            shutil.copy2(path, backup)
            logging.error("Manifest could not be read (%s). Preserved as %s; starting a new manifest.", exc, backup)
    return {
        "schema_version": 1,
        "acquirer_version": "1.1",
        "project": "PE InSAR City Digital Twin — M3 source inputs",
        "data_root": str(root),
        "created_utc": utc_now(),
        "updated_utc": utc_now(),
        "policy": {
            "original_inputs_are_immutable": True,
            "shared_by_both_on_frontier_trajectories": True,
            "no_synthetic_substitution": True,
            "sha256_is_local_integrity_record_not_provider_signature": True,
        },
        "datasets": {},
        "files": {},
    }


def save_manifest(path: Path, manifest: Dict[str, Any]) -> None:
    manifest["updated_utc"] = utc_now()
    atomic_json(path, manifest)


def record_file(manifest: Dict[str, Any], root: Path, path: Path, url: str,
                dataset_id: str, validation: str, source_version: str) -> None:
    rel = path.relative_to(root).as_posix()
    manifest["files"][rel] = {
        "dataset_id": dataset_id,
        "source_url": url,
        "source_version": source_version,
        "bytes": path.stat().st_size,
        "sha256": sha256_file(path),
        "verified_utc": utc_now(),
        "validation": validation,
        "immutable_original": True,
    }
    # Dataset metadata is created before acquisition and may not yet contain an
    # "items" list. Always merge the file index into the existing metadata entry.
    dataset_entry = manifest["datasets"].setdefault(dataset_id, {})
    if not isinstance(dataset_entry, dict):
        raise DownloadError(f"Manifest dataset entry must be an object: {dataset_id}")
    items = dataset_entry.setdefault("items", [])
    if not isinstance(items, list):
        raise DownloadError(f"Manifest dataset items must be a list: {dataset_id}")
    if rel not in items:
        items.append(rel)


def validate_download(path: Path, kind: str) -> str:
    if not path.exists() or path.stat().st_size < 8:
        raise DownloadError(f"Downloaded file is missing or implausibly small: {path}")
    with path.open("rb") as stream:
        first = stream.read(8)
    if kind == "zip":
        if not zipfile.is_zipfile(path):
            raise DownloadError(f"Downloaded archive is not a valid ZIP file: {path}")
        # Check every member CRC. This is intentionally thorough; it catches truncated
        # or corrupted archives before either trajectory is allowed to consume them.
        with zipfile.ZipFile(path) as archive:
            bad = archive.testzip()
            if bad:
                raise DownloadError(f"ZIP CRC check failed for {path}: {bad}")
        return "zip central directory and member CRC checks passed"
    if kind == "tif":
        if first[:4] not in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
            raise DownloadError(f"File does not have a recognised TIFF/BigTIFF signature: {path}")
        return "TIFF/BigTIFF signature passed; raster geospatial metadata must be checked in M3 processing"
    if kind == "json":
        json.loads(path.read_text(encoding="utf-8"))
        return "JSON parse passed"
    return "non-empty file downloaded; content-specific validation pending"


def download_resumable(url: str, destination: Path, timeout: int, retries: int,
                       expected_size: Optional[int] = None,
                       max_bytes: int = DEFAULT_DOWNLOAD_LIMIT) -> Tuple[int, bool]:
    """Download to .part and atomically promote only after size/stream completion.

    The URL (and every redirect) must pass the network policy, and the file may not exceed `max_bytes`: a declared
    size above it is refused before any byte is written, and the stream is stopped before a byte beyond it is
    written. A refusal (RefusedDownload) is not retried; a refused file's .part is removed.

    Returns (bytes_written_or_present, was_already_complete).
    """
    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive whole number of bytes")
    validate_url(url)
    shown = redact_url(url)
    destination.parent.mkdir(parents=True, exist_ok=True)
    part = destination.with_name(destination.name + ".part")
    if destination.exists():
        if expected_size is None or destination.stat().st_size == expected_size:
            return destination.stat().st_size, True
        logging.warning("Existing file size differs from current server size; preserving it and downloading a fresh copy: %s", destination)
        alt = destination.with_name(destination.name + ".previous-" + dt.datetime.now().strftime("%Y%m%d%H%M%S"))
        os.replace(destination, alt)

    last_error: Optional[BaseException] = None
    for attempt in range(1, retries + 1):
        offset = part.stat().st_size if part.exists() else 0
        headers: Dict[str, str] = {}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        try:
            request = make_request(url, headers=headers)
            with open_url(request, timeout) as response:
                status = getattr(response, "status", response.getcode())
                append = False
                if offset and status == 206:
                    content_range = response.headers.get("Content-Range", "")
                    if not content_range.startswith(f"bytes {offset}-"):
                        raise DownloadError(f"Server returned an unexpected Content-Range while resuming {shown}: {content_range[:80]!r}")
                    append = True
                elif offset and status == 200:
                    # Server ignored Range. Restart safely rather than append a full body.
                    logging.warning("Server does not honour byte ranges; restarting %s from byte zero", destination.name)
                    offset = 0
                    append = False
                elif status not in (200, 206):
                    raise DownloadError(f"Unexpected HTTP status {status} for {shown}")

                content_length = response.headers.get("Content-Length")
                response_length = int(content_length) if content_length and content_length.isdigit() else None
                total_from_range: Optional[int] = None
                cr = response.headers.get("Content-Range", "")
                if "/" in cr and cr.rsplit("/", 1)[1].isdigit():
                    total_from_range = int(cr.rsplit("/", 1)[1])
                total_expected = expected_size or total_from_range or ((offset + response_length) if response_length is not None else None)
                if expected_size is not None and total_expected is not None and total_expected != expected_size:
                    raise DownloadError(f"Server size changed for {shown}: expected {expected_size}, response indicates {total_expected}")
                declared = [v for v in (total_expected, total_from_range,
                                        (offset + response_length) if response_length is not None else None) if v is not None]
                if declared and max(declared) > max_bytes:
                    raise DownloadSizeError(f"Refused {shown}: the server declares {max(declared)} bytes, above this "
                                            f"source's limit of {max_bytes} bytes; nothing was written")

                mode = "ab" if append else "wb"
                bytes_now = offset if append else 0
                last_report = time.monotonic()
                with part.open(mode) as output:
                    while True:
                        # Ask for at most one byte more than the limit allows, so an overrun is seen before it is written.
                        chunk = response.read(min(MIB, max_bytes - bytes_now + 1))
                        if not chunk:
                            break
                        if bytes_now + len(chunk) > max_bytes:
                            raise DownloadSizeError(f"Refused {shown}: the response exceeds this source's limit of "
                                                    f"{max_bytes} bytes; the transfer was stopped at the limit")
                        output.write(chunk)
                        bytes_now += len(chunk)
                        # Periodic durable checkpoint: on interruption, resume from this point.
                        if time.monotonic() - last_report >= 10:
                            output.flush()
                            os.fsync(output.fileno())
                            if total_expected:
                                pct = min(100.0, bytes_now * 100.0 / total_expected)
                                logging.info("    Progress %s / %s (%.1f%%)", human_bytes(bytes_now), human_bytes(total_expected), pct)
                            else:
                                logging.info("    Progress %s downloaded", human_bytes(bytes_now))
                            last_report = time.monotonic()
                    output.flush()
                    os.fsync(output.fileno())

                actual = part.stat().st_size
                if total_expected is not None and actual != total_expected:
                    raise DownloadError(f"Incomplete response for {shown}: expected {total_expected} bytes, received {actual}; partial file retained for resume")
                if actual == 0:
                    raise DownloadError(f"Server returned an empty file: {shown}")
                os.replace(part, destination)
                return actual, False

        except RefusedDownload:
            # Refused by policy or over the limit: not retried, and no partial file of a refused transfer is kept.
            part.unlink(missing_ok=True)
            raise
        except urllib.error.HTTPError as exc:
            if exc.code == 416 and part.exists():
                range_header = exc.headers.get("Content-Range", "")
                match = re.search(r"bytes \*/(\d+)", range_header)
                total = int(match.group(1)) if match else expected_size
                if total is not None and total <= max_bytes and part.stat().st_size == total:
                    os.replace(part, destination)
                    return total, False
                logging.warning("Range resume rejected (416); restarting this file from zero: %s", destination.name)
                part.unlink(missing_ok=True)
                last_error = exc
            elif exc.code in (408, 425, 429, 500, 502, 503, 504):
                last_error = exc
                if attempt == retries:
                    break
                wait = retry_delay(attempt, exc.headers.get("Retry-After"))
                logging.warning("HTTP %s downloading %s; retry %d/%d in %.1fs", exc.code, destination.name, attempt, retries, wait)
                time.sleep(wait)
                continue
            else:
                raise PermanentHTTPError(f"HTTP {exc.code} downloading {shown}: {exc.reason}") from exc
        except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError, ConnectionResetError,
                BrokenPipeError, http.client.IncompleteRead, http.client.RemoteDisconnected, http.client.HTTPException) as exc:
            last_error = exc
            # urllib/OS normally leaves the already-flushed partial bytes intact.
            wait = retry_delay(attempt)
            logging.warning("Connection interrupted downloading %s; partial bytes retained. Retry %d/%d in %.1fs (%s)", destination.name, attempt, retries, wait, exc)
            if attempt < retries:
                time.sleep(wait)
                continue
        except OSError as exc:
            # Disk full and permission errors should stop immediately; repeated retries
            # cannot repair them. Keep the .part file for diagnosis/resume after cleanup.
            if getattr(exc, "errno", None) in (28, 13, 30):
                raise StorageError(f"Storage/permission failure for {destination}: {exc}. Partial file retained if possible.") from exc
            last_error = exc
            if attempt < retries:
                wait = retry_delay(attempt)
                logging.warning("Filesystem error for %s; retry %d/%d in %.1fs: %s", destination.name, attempt, retries, wait, exc)
                time.sleep(wait)
                continue
        except DownloadError as exc:
            last_error = exc
            if attempt < retries:
                wait = retry_delay(attempt)
                logging.warning("Download validation/transfer issue for %s; retry %d/%d in %.1fs: %s", destination.name, attempt, retries, wait, exc)
                time.sleep(wait)
                continue

    raise DownloadError(f"Download failed after {retries} attempts: {shown}: {last_error}; partial file is retained as {part}")


def get_geo_boundaries(timeout: int, retries: int) -> Dict[str, Any]:
    raw = fetch_bytes(GEBOUNDARIES_API, timeout, retries, limit=GEBOUNDARIES_API_LIMIT)
    try:
        metadata = json.loads(raw.decode("utf-8-sig"))
    except Exception as exc:
        raise DownloadError(f"geoBoundaries API did not return valid JSON: {exc}") from exc
    required = ("boundaryID", "boundaryType", "boundaryISO", "staticDownloadLink")
    missing = [key for key in required if not metadata.get(key)]
    if missing:
        raise DownloadError(f"geoBoundaries metadata is missing required fields: {missing}")
    if metadata.get("boundaryISO") != "KEN" or metadata.get("boundaryType") != "ADM1":
        raise DownloadError("geoBoundaries API response is not Kenya ADM1")
    return metadata


def chirps_listing(timeout: int, retries: int, start_year: int, end_year: Optional[int]) -> Tuple[List[Tuple[str, str]], bytes]:
    raw = fetch_bytes(CHIRPS_INDEX, timeout, retries, limit=CHIRPS_INDEX_LIMIT)
    parser = DirectoryIndexParser()
    parser.feed(raw.decode("utf-8", errors="replace"))
    pattern = re.compile(r"^chirps-v3\.0\.(\d{4})\.(\d{2})\.tif$")
    found: List[Tuple[str, str]] = []
    for href in parser.hrefs:
        name = urllib.parse.unquote(urllib.parse.urlparse(href).path.rsplit("/", 1)[-1])
        match = pattern.match(name)
        if not match:
            continue
        year, month = int(match.group(1)), int(match.group(2))
        if month < 1 or month > 12 or year < start_year:
            continue
        if end_year is not None and year > end_year:
            continue
        url = urllib.parse.urljoin(CHIRPS_INDEX, href)
        # The index is remote input: a link is used only if it names a file directly inside the index directory.
        try:
            parts = validate_url(url)
        except UnsafeURLError as exc:
            logging.warning("Ignoring CHIRPS index link outside the policy: %s", exc)
            continue
        if parts.query or urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, "", "")) != CHIRPS_INDEX + name:
            logging.warning("Ignoring CHIRPS index link outside the index directory: %s", redact_url(url))
            continue
        found.append((name, url))
    found.sort(key=lambda item: item[0])
    if not found:
        raise DownloadError("No CHIRPS v3 monthly Africa TIFFs were found in the official directory listing")
    return found, raw


def make_dirs(root: Path) -> None:
    for rel in (
        "boundaries/geoboundaries",
        "boundaries/ocha-codab-manual",
        "hydrology/hydrobasins",
        "hydrology/hydrorivers",
        "rainfall/chirps-v3/monthly-africa",
        "licences",
        "logs",
    ):
        (root / rel).mkdir(parents=True, exist_ok=True)


@contextlib.contextmanager
def acquire_lock(lock_path: Path):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+")
    if fcntl is None:
        handle.close()
        raise DownloadError("This script requires Linux/WSL file locking support (fcntl)")
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise DownloadError(f"Another downloader appears to be running (lock: {lock_path}). Do not start a second copy.") from exc
        handle.seek(0)
        handle.truncate()
        handle.write(f"pid={os.getpid()} started={utc_now()}\n")
        handle.flush()
        yield
    finally:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def configure_logging(root: Path) -> None:
    log_file = root / "logs" / "download_m3_inputs.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(log_file, encoding="utf-8")],
        force=True,
    )


def stage_download(dataset_id: str, title: str, url: str, destination: Path, kind: str,
                   source_version: str, manifest: Dict[str, Any], manifest_path: Path,
                   root: Path, timeout: int, retries: int, dry_run: bool,
                   expected_size: Optional[int] = None) -> Optional[int]:
    if dry_run:
        logging.info("DRY RUN [%s] %s\n    URL: %s\n    TARGET: %s\n    SIZE: %s", dataset_id, title, redact_url(url), destination, human_bytes(expected_size))
        return expected_size
    logging.info("[%s] %s", dataset_id, title)
    logging.info("    Source: %s", redact_url(url))
    logging.info("    Target: %s", destination)
    if dataset_id not in DOWNLOAD_LIMITS:
        raise DownloadSizeError(f"No verified download limit is recorded for source {dataset_id!r}; refusing to download it")
    size, already = download_resumable(url, destination, timeout, retries, expected_size,
                                       max_bytes=DOWNLOAD_LIMITS[dataset_id])
    if already:
        logging.info("    Existing file retained (%s); calculating local integrity record", human_bytes(size))
    else:
        logging.info("    Download completed (%s)", human_bytes(size))
    validation = validate_download(destination, kind)
    record_file(manifest, root, destination, url, dataset_id, validation, source_version)
    save_manifest(manifest_path, manifest)
    logging.info("    SHA-256: %s", manifest["files"][destination.relative_to(root).as_posix()]["sha256"])
    logging.info("    Validation: %s", validation)
    return size


def register_existing_ocha(root: Path, manifest: Dict[str, Any], manifest_path: Path) -> int:
    folder = root / "boundaries" / "ocha-codab-manual"
    allowed_suffixes = {".zip", ".gpkg", ".geojson", ".json", ".7z"}
    files = [
        p for p in folder.rglob("*")
        if p.is_file()
        and not p.name.endswith(".part")
        and not p.name.startswith("README")
        and p.suffix.lower() in allowed_suffixes
    ]
    count = 0
    for path in files:
        rel = path.relative_to(root).as_posix()
        if rel in manifest["files"]:
            continue
        manifest["files"][rel] = {
            "dataset_id": "ocha_codab_kenya_manual",
            "source_url": "https://data.humdata.org/dataset/cod-ab-ken",
            "source_version": "manual browser download; inspect archive metadata",
            "bytes": path.stat().st_size,
            "sha256": sha256_file(path),
            "verified_utc": utc_now(),
            "validation": "SHA-256 recorded; GIS schema, date, licence and provenance review still required",
            "immutable_original": True,
        }
        dataset_entry = manifest["datasets"].setdefault("ocha_codab_kenya_manual", {})
        items = dataset_entry.setdefault("items", [])
        if rel not in items:
            items.append(rel)
        count += 1
    if count:
        save_manifest(manifest_path, manifest)
    return count


def write_manual_instructions(root: Path) -> None:
    path = root / "boundaries" / "ocha-codab-manual" / "README-MANUAL-DOWNLOAD.md"
    if path.exists():
        return
    path.write_text(
        "# Manual OCHA COD-AB Kenya boundary comparison\n\n"
        "Dataset page: https://data.humdata.org/dataset/cod-ab-ken\n\n"
        "If the HDX page requires sign-in or an interactive download, sign in in your browser and download the Kenya COD-AB package (prefer the complete shapefile ZIP or file geodatabase).\n\n"
        "Place the original downloaded archive in this directory without modifying it, then rerun the downloader. It will record the file size and SHA-256 in manifest.json. The hash proves local file consistency, not legal permission or authoritative status. Review the dataset's dates, source, licence and metadata before use.\n",
        encoding="utf-8",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Resumable WSL downloader for shared M3 real-data inputs")
    parser.add_argument("--data-root", default=os.environ.get("PE_M3_DATA_ROOT", str(Path.home() / ".local/share/pe-m3-inputs")),
                        help="Shared immutable input directory (default: $PE_M3_DATA_ROOT or ~/.local/share/pe-m3-inputs)")
    parser.add_argument("--dry-run", action="store_true", help="List downloads and estimate storage without downloading files")
    parser.add_argument("--yes", action="store_true", help="Skip final confirmation prompt")
    parser.add_argument("--skip-chirps", action="store_true", help="Download only county boundaries and hydrology; omit the full CHIRPS archive")
    parser.add_argument("--chirps-start-year", type=int, default=1981, help="First CHIRPS year (default: 1981)")
    parser.add_argument("--chirps-end-year", type=int, default=None, help="Optional last CHIRPS year; default is latest year listed by UCSB")
    parser.add_argument("--timeout", type=int, default=MAX_READ_TIMEOUT_S, help=f"Read inactivity timeout for file downloads in seconds, 5-{MAX_READ_TIMEOUT_S} (default: {MAX_READ_TIMEOUT_S}); each connection attempt times out after {CONNECT_TIMEOUT_S}s or this value, whichever is shorter")
    parser.add_argument("--retries", type=int, default=8, help="Attempts per file download (default: 8)")
    parser.add_argument("--metadata-timeout", type=int, default=15, help=f"Read inactivity timeout for API, directory-index and HEAD requests, 3-{MAX_READ_TIMEOUT_S} (default: 15); each connection attempt times out after {CONNECT_TIMEOUT_S}s or this value, whichever is shorter")
    parser.add_argument("--metadata-retries", type=int, default=2, help="Retries for metadata/index requests (default: 2)")
    parser.add_argument("--chirps-request-delay", type=float, default=1.0, help="Minimum delay between CHIRPS file requests, respecting CHC guidance (default: 1 second)")
    parser.add_argument("--reserve-gb", type=float, default=2.0, help="Keep this much free disk space after estimated downloads (default: 2 GB)")
    args = parser.parse_args()

    if (not 5 <= args.timeout <= MAX_READ_TIMEOUT_S or args.retries < 1
            or not 3 <= args.metadata_timeout <= MAX_READ_TIMEOUT_S
            or args.metadata_retries < 1 or args.chirps_request_delay < 0.5
            or args.chirps_start_year < 1981):
        parser.error(f"timeout must be 5-{MAX_READ_TIMEOUT_S}, retries >=1, metadata-timeout 3-{MAX_READ_TIMEOUT_S}, metadata-retries >=1, CHIRPS request delay >=0.5s, and CHIRPS start year >=1981")
    root = Path(args.data_root).expanduser().resolve()
    make_dirs(root)
    configure_logging(root)
    logging.info("M3 real-data acquisition starting")
    logging.info("WSL data root: %s", root)
    logging.info("Repository should remain separate: original data will NOT be written into Git")
    logging.info("Metadata timeout/retries: %ss / %s; file timeout/retries: %ss / %s; connect timeout %ss",
                 args.metadata_timeout, args.metadata_retries, args.timeout, args.retries, CONNECT_TIMEOUT_S)

    manifest_path = root / "manifest.json"
    lock_path = root / ".download_m3_inputs.lock"
    try:
        with acquire_lock(lock_path):
            manifest = load_manifest(manifest_path, root)
            manifest["data_root"] = str(root)
            register_existing_ocha(root, manifest, manifest_path)
            write_manual_instructions(root)

            # Resolve the current pinned geoBoundaries release from its official API.
            logging.info("Resolving current geoBoundaries Kenya ADM1 metadata...")
            gb_metadata = json.loads(fetch_bytes(GEBOUNDARIES_API, args.metadata_timeout, args.metadata_retries,
                                                 limit=GEBOUNDARIES_API_LIMIT).decode("utf-8-sig"))
            meta_path = root / "boundaries/geoboundaries/geoBoundaries-KEN-ADM1-metadata.json"
            if not args.dry_run:
                if not meta_path.exists():
                    meta_path.write_text(json.dumps(gb_metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                record_file(manifest, root, meta_path, GEBOUNDARIES_API, "geoboundaries_ken_adm1", "JSON parse passed", str(gb_metadata.get("boundaryID", "current")))
                save_manifest(manifest_path, manifest)
            if not gb_metadata.get("staticDownloadLink") or gb_metadata.get("boundaryISO") != "KEN" or gb_metadata.get("boundaryType") != "ADM1":
                raise DownloadError("geoBoundaries API response failed Kenya ADM1 validation")

            jobs: List[Tuple[str, str, str, Path, str, str, Optional[int]]] = []
            jobs.append(("geoboundaries_ken_adm1", "geoBoundaries Kenya ADM1 source ZIP",
                         gb_metadata["staticDownloadLink"], root / "boundaries/geoboundaries/geoBoundaries-KEN-ADM1-all.zip",
                         "zip", str(gb_metadata.get("boundaryID", "current")), None))
            jobs.append(("hydrobasins_africa_v1c", "HydroBASINS Africa standard, levels 01–12 v1c",
                         HYDROBASINS_URL, root / "hydrology/hydrobasins/hybas_af_lev01-12_v1c.zip",
                         "zip", "v1c; standard; Africa; levels 01-12", None))
            jobs.append(("hydrorivers_africa_v10", "HydroRIVERS Africa v1.0 geodatabase",
                         HYDRORIVERS_URL, root / "hydrology/hydrorivers/HydroRIVERS_v10_af.gdb.zip",
                         "zip", "v1.0; Africa", None))

            chirps_files: List[Tuple[str, str]] = []
            planning_failures: List[Tuple[str, str]] = []
            chirps_index_bytes: Optional[bytes] = None
            chirps_readme_bytes: Optional[bytes] = None
            last_chirps_request_at: Optional[float] = None
            if not args.skip_chirps:
                logging.info("Discovering available CHIRPS v3 monthly Africa files from official directory index...")
                try:
                    # Metadata/index calls use a short bounded timeout. A slow CHIRPS
                    # catalogue must never block independent boundary/hydrology inputs.
                    chirps_files, chirps_index_bytes = chirps_listing(
                        args.metadata_timeout, args.metadata_retries,
                        args.chirps_start_year, args.chirps_end_year
                    )
                    last_chirps_request_at = time.monotonic()
                    # CHC asks bulk clients to keep traffic at about one request/sec.
                    time.sleep(max(0.0, args.chirps_request_delay - (time.monotonic() - last_chirps_request_at)))
                    try:
                        chirps_readme_bytes = fetch_bytes(
                            CHIRPS_README, args.metadata_timeout,
                            args.metadata_retries, limit=CHIRPS_README_LIMIT
                        )
                    except Exception as readme_exc:
                        logging.warning("CHIRPS listing is available, but README retrieval failed; continuing without it: %s", readme_exc)
                    last_chirps_request_at = time.monotonic()
                    total_estimate = len(chirps_files) * 5.2 * 1024 * 1024
                    first_month = chirps_files[0][0].replace("chirps-v3.0.", "").replace(".tif", "")
                    last_month = chirps_files[-1][0].replace("chirps-v3.0.", "").replace(".tif", "")
                    logging.info("CHIRPS monthly Africa files discovered: %d (%s through %s)", len(chirps_files), first_month, last_month)
                    logging.info("CHIRPS approximate download size (5.2 MiB/file estimate): %s", human_bytes(int(total_estimate)))
                    logging.info("CHIRPS downloads will be sequential with at least %.1fs between file requests", args.chirps_request_delay)
                    logging.warning("Do not label monthly files FINAL solely from filenames; retain provider documentation and verify release status.")
                    if not args.dry_run and chirps_index_bytes is not None:
                        index_path = root / "rainfall/chirps-v3/monthly-africa/source-directory-index.html"
                        index_path.write_bytes(chirps_index_bytes)
                        record_file(manifest, root, index_path, CHIRPS_INDEX,
                                    "chirps_v3_monthly_africa_index", "HTML source directory snapshot retained", "v3.0")
                    if not args.dry_run and chirps_readme_bytes is not None:
                        readme_path = root / "rainfall/chirps-v3/README-CHIRPSv3.0.txt"
                        readme_path.write_bytes(chirps_readme_bytes)
                        record_file(manifest, root, readme_path, CHIRPS_README,
                                    "chirps_v3_documentation", "README retained; describes product/release cycle", "v3.0")
                    if not args.dry_run:
                        manifest["datasets"]["chirps_v3_monthly_africa"] = {
                            "title": "CHIRPS v3 monthly Africa GeoTIFFs",
                            "catalogue_url": CHIRPS_INDEX,
                            "readme_url": CHIRPS_README,
                            "start_year_requested": args.chirps_start_year,
                            "end_year_requested": args.chirps_end_year,
                            "discovery_status": "successful",
                            "file_count_discovered": len(chirps_files),
                            "first_month": first_month,
                            "last_month": last_month,
                            "readme_retrieved": chirps_readme_bytes is not None,
                            "licensing_note": "Verify current official CHIRPS terms and required attribution before production use.",
                        }
                        save_manifest(manifest_path, manifest)
                    for name, url in chirps_files:
                        jobs.append(("chirps_v3_monthly_africa", name, url,
                                     root / "rainfall/chirps-v3/monthly-africa" / name,
                                     "tif", "v3.0; monthly; Africa subset; release status must be verified", None))
                except Exception as chirps_exc:
                    error_text = str(chirps_exc)
                    logging.error("CHIRPS directory discovery is unavailable: %s", error_text)
                    logging.warning("Continuing with independent boundary and hydrology downloads. Rerun CHIRPS discovery later; no CHIRPS files will be substituted.")
                    planning_failures.append(("CHIRPS v3 directory discovery", error_text))
                    if not args.dry_run:
                        manifest["datasets"]["chirps_v3_monthly_africa"] = {
                            "title": "CHIRPS v3 monthly Africa GeoTIFFs",
                            "catalogue_url": CHIRPS_INDEX,
                            "discovery_status": "blocked",
                            "last_error": error_text,
                            "last_attempt_utc": utc_now(),
                            "note": "No files were substituted. Retry discovery when the official CHC endpoint is reachable.",
                        }
                        save_manifest(manifest_path, manifest)
            else:
                logging.info("CHIRPS discovery/download skipped by --skip-chirps")

            # Estimate sizes where the host provides HEAD. CHIRPS size uses directory-average estimate.
            known_total = 0
            unknown = 0
            for _ds, _title, url, _dest, _kind, _version, _expected in jobs:
                rel = _dest.relative_to(root).as_posix()
                recorded = manifest.get("files", {}).get(rel)
                if _dest.exists() and recorded and recorded.get("sha256") and _dest.stat().st_size == recorded.get("bytes"):
                    try:
                        if sha256_file(_dest) == recorded["sha256"]:
                            continue  # already present and verified; no additional space needed
                    except OSError:
                        pass
                if _ds == "chirps_v3_monthly_africa":
                    size = int(5.2 * 1024 * 1024)  # index files are typically ~4.5-5.8 MiB
                else:
                    size = _expected if _expected is not None else head_size(url, args.metadata_timeout, retries=1)
                if size is None:
                    unknown += 1
                else:
                    known_total += size
            free = shutil.disk_usage(root).free
            required = known_total + int(args.reserve_gb * (1024 ** 3))
            logging.info("Estimated known download volume: %s (plus %d unknown-size archive(s))", human_bytes(known_total), unknown)
            logging.info("Free space at data root: %s; reserve requested: %.1f GiB", human_bytes(free), args.reserve_gb)
            if free < required:
                raise StorageError(f"Insufficient free space: estimated downloads + reserve need at least {human_bytes(required)}, available {human_bytes(free)}. Free space or use --skip-chirps / a different --data-root.")

            if args.dry_run:
                chirps_count = 0
                for ds, title, url, dest, kind, version, size in jobs:
                    if ds == "chirps_v3_monthly_africa":
                        chirps_count += 1
                    else:
                        logging.info("DRY RUN [%s] %s -> %s (%s)", ds, redact_url(url), dest, human_bytes(size))
                if chirps_count:
                    logging.info("DRY RUN [CHIRPS] %d monthly Africa TIFFs -> %s", chirps_count,
                                 root / "rainfall/chirps-v3/monthly-africa")
                logging.info("DRY RUN complete; no dataset files downloaded.")
                if planning_failures:
                    logging.warning("Some sources could not be planned; independent datasets above remain available for a separate run:")
                    for title, error in planning_failures:
                        logging.warning("  - %s: %s", title, error)
                logging.info("Run again without --dry-run to begin/resume acquisition.")
                return 0

            if not args.yes:
                answer = input("\nProceed with these downloads? Existing completed files will be verified/skipped; interrupted files will resume. [y/N]: ").strip().lower()
                if answer not in ("y", "yes"):
                    logging.info("Cancelled by user. No download started.")
                    return 0

            manifest["datasets"].setdefault("geoboundaries_ken_adm1", {
                "title": "geoBoundaries Kenya ADM1 (47 counties)", "catalogue_url": GEBOUNDARIES_API,
                "boundary_id": gb_metadata.get("boundaryID"), "boundary_year": gb_metadata.get("boundaryYearRepresented"),
                "boundary_source": gb_metadata.get("boundarySource"), "source_license_statement": gb_metadata.get("boundaryLicense"),
                "licensing_note": "Metadata statement captured; legal/commercial suitability and boundary authority must still be reviewed.",
            })
            manifest["datasets"].setdefault("hydrobasins_africa_v1c", {
                "title": "HydroBASINS Africa standard v1c, levels 01-12", "catalogue_url": "https://www.hydrosheds.org/products/hydrobasins",
                "licensing_note": "Check current official HydroSHEDS terms and redistribution restrictions before production publication.",
            })
            manifest["datasets"].setdefault("hydrorivers_africa_v10", {
                "title": "HydroRIVERS Africa v1.0", "catalogue_url": "https://www.hydrosheds.org/products/hydrorivers",
                "licensing_note": "Check current official HydroSHEDS terms and redistribution restrictions before production publication.",
            })
            if not args.skip_chirps:
                manifest["datasets"].setdefault("chirps_v3_monthly_africa", {
                    "title": "CHIRPS v3 monthly Africa GeoTIFFs", "catalogue_url": CHIRPS_INDEX,
                    "readme_url": CHIRPS_README, "start_year_requested": args.chirps_start_year,
                    "end_year_requested": args.chirps_end_year,
                    "release_status": "Monthly Africa index has no prelim/final flag in filenames; verify provider status per month before treating as final.",
                    "licensing_note": "Verify current official CHIRPS terms and required attribution before production use.",
                })
            save_manifest(manifest_path, manifest)

            failures: List[Tuple[str, str]] = list(planning_failures)
            successes = 0
            total_jobs = len(jobs)
            for index, (ds, title, url, destination, kind, version, expected) in enumerate(jobs, start=1):
                if ds == "chirps_v3_monthly_africa" and last_chirps_request_at is not None:
                    elapsed = time.monotonic() - last_chirps_request_at
                    if elapsed < args.chirps_request_delay:
                        time.sleep(args.chirps_request_delay - elapsed)
                logging.info("========== ITEM %d/%d ==========" , index, total_jobs)
                try:
                    # For already present files, skip network HEAD if the manifest SHA still matches.
                    rel = destination.relative_to(root).as_posix()
                    existing = manifest.get("files", {}).get(rel)
                    if destination.exists():
                        if existing and existing.get("sha256"):
                            if destination.stat().st_size == existing.get("bytes") and sha256_file(destination) == existing["sha256"]:
                                logging.info("Verified existing file; skipping re-download: %s", destination.name)
                                successes += 1
                                continue
                            suffix = ".integrity-failed-"
                            logging.warning("Existing file failed manifest integrity check; preserving a timestamped copy before reacquisition: %s", destination)
                        else:
                            # A previous run may have completed the transfer and then failed
                            # while writing its manifest (for example, an older manifest-schema
                            # bug). Adopt structurally valid archives instead of downloading
                            # hundreds of MiB a second time. ZIP CRC checks validate every member.
                            try:
                                recovered_validation = validate_download(destination, kind)
                                if kind in ("zip", "json"):
                                    record_file(manifest, root, destination, url, ds,
                                                recovered_validation, version)
                                    save_manifest(manifest_path, manifest)
                                    logging.info("Recovered and registered existing completed file; no re-download: %s", destination.name)
                                    logging.info("    SHA-256: %s", manifest["files"][rel]["sha256"])
                                    logging.info("    Validation: %s", recovered_validation)
                                    successes += 1
                                    continue
                            except Exception as recovery_exc:
                                logging.warning("Existing unregistered file could not be adopted (%s); preserving it before reacquisition: %s", recovery_exc, destination)
                            suffix = ".unverified-existing-"
                            logging.warning("Existing file has no trusted manifest entry; preserving a timestamped copy before reacquisition: %s", destination)
                        backup = destination.with_name(destination.name + suffix + dt.datetime.now().strftime("%Y%m%d%H%M%S"))
                        os.replace(destination, backup)
                    # Per-item free-space check catches disk usage changes during a long run.
                    if shutil.disk_usage(root).free < int(args.reserve_gb * (1024 ** 3)):
                        raise StorageError(f"Free space dropped below reserve ({args.reserve_gb} GiB); stopping safely")
                    stage_download(ds, title, url, destination, kind, version, manifest, manifest_path,
                                   root, args.timeout, args.retries, False, expected)
                    successes += 1
                    if ds == "chirps_v3_monthly_africa":
                        last_chirps_request_at = time.monotonic()
                except KeyboardInterrupt:
                    logging.warning("Interrupted by user. Current .part file is retained; rerun the same command to resume.")
                    save_manifest(manifest_path, manifest)
                    return 130
                except StorageError:
                    raise
                except Exception as exc:
                    logging.error("FAILED [%s] %s: %s", ds, title, exc)
                    failures.append((title, str(exc)))
                    if ds == "chirps_v3_monthly_africa":
                        last_chirps_request_at = time.monotonic()
                    # Keep trying independent items; later rerun resumes any failures.
                    continue

            save_manifest(manifest_path, manifest)
            manual_count = register_existing_ocha(root, manifest, manifest_path)
            logging.info("\n========== ACQUISITION SUMMARY ==========")
            logging.info("Completed or already verified: %d/%d items", successes, total_jobs)
            logging.info("Failed items: %d", len(failures))
            logging.info("Manual OCHA files newly registered: %d", manual_count)
            logging.info("Manifest: %s", manifest_path)
            logging.info("Log: %s", root / "logs/download_m3_inputs.log")
            logging.info("Shared inputs remain outside Git; do not move or edit original files.")
            if failures:
                logging.error("Some downloads failed. Rerun the same command; completed files will be skipped and partial files resumed.")
                for title, error in failures[:30]:
                    logging.error("  - %s: %s", title, error)
                return 2
            logging.info("Foundation acquisition completed. Next: inspect boundaries/catchments and calculate exact DEM, WorldCover and SoilGrids subsets.")
            return 0
    except KeyboardInterrupt:
        logging.warning("Interrupted. Partial files are retained for resume. Re-run the same command later.")
        return 130
    except Exception as exc:
        logging.error("Acquisition stopped safely: %s", exc)
        logging.error("No completed original file was deleted. Resolve the issue and rerun the same command.")
        return 2


if __name__ == "__main__":
    sys.exit(main())
