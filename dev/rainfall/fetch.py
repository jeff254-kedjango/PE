"""HTTPS retrieval for the rainfall providers: one policy, every hop checked, resumable, size-bounded.

Every request — and every redirect — must be https, port 443, carry no credentials in the URL, name no IP literal,
and target an EXACT host + path prefix of the provider (providers.Provider.hosts). The host name is resolved once per
connection; every address must be globally routable (no loopback, private, link-local, multicast, unspecified or
reserved address, IPv4 or IPv6, nor an IPv6 form that embeds one), and the connection is made to that validated
address with TLS certificate and host-name verification against the original name. At most MAX_REDIRECTS
redirects are followed. Connect timeout CONNECT_TIMEOUT_S; read inactivity at most MAX_READ_TIMEOUT_S. Every file has
a finite byte limit enforced while streaming. No proxy is used. Same rules as dev/scripts/download_m3_inputs.py.

NASA Earthdata Login (IMERG): the data host redirects to urs.earthdata.nasa.gov; the user's credentials (from
~/.netrc `machine urs.earthdata.nasa.gov`, or EARTHDATA_USERNAME / EARTHDATA_PASSWORD) are added ONLY to a request
for that host, over https, on its /oauth/ path, and never to any other hop, log line, error or manifest. Without
credentials the download stops before anything is sent to the login host (AuthRequired).

Downloads go to `<file>.part`; a retry resumes with Range when the server honours it; the file is renamed into
place only when its size equals the size the provider published. A refused request is never retried.
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import http.cookiejar
import ipaddress
import logging
import netrc
import os
import secrets
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple

USER_AGENT = "PE-Rainfall-Acquirer/1.0 (+Weespas digital twin; resumable)"
HTTPS_PORT = 443
CONNECT_TIMEOUT_S = 10
MAX_READ_TIMEOUT_S = 30
MAX_REDIRECTS = 5
EARTHDATA_HOST = "urs.earthdata.nasa.gov"
CHUNK = 256 * 1024
RETRY_STATUS = (408, 425, 429, 500, 502, 503, 504)


class FetchError(RuntimeError):
    """A transfer that failed; may succeed when retried."""


class Refused(FetchError):
    """A request the policy does not allow, or a response over its limit or of the wrong size. Never retried."""


class AuthRequired(Refused):
    """The provider needs NASA Earthdata Login credentials that are missing or were rejected."""


def redact(url) -> str:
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


@dataclass(frozen=True)
class Policy:
    hosts: Dict[str, Tuple[str, ...]]

    def check(self, url) -> urllib.parse.SplitResult:
        shown = redact(url)
        if not isinstance(url, str) or not url or len(url) > 4096 or not url.isascii() \
                or any(c.isspace() or ord(c) < 32 or c == "\\" for c in url):
            raise Refused(f"refused malformed URL: {shown}")
        try:
            parts = urllib.parse.urlsplit(url)
            port = parts.port
        except ValueError as exc:
            raise Refused(f"refused malformed URL: {shown}") from exc
        if parts.scheme.lower() != "https":
            raise Refused(f"refused URL scheme {parts.scheme!r} (https only): {shown}")
        if "@" in parts.netloc:
            raise Refused(f"refused URL with embedded credentials: {shown}")
        host = parts.hostname
        if not host:
            raise Refused(f"refused URL without a host: {shown}")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise Refused(f"refused IP-literal host: {shown}")
        if port is not None and port != HTTPS_PORT:
            raise Refused(f"refused port {port} (443 only): {shown}")
        prefixes = self.hosts.get(host)
        if prefixes is None:
            raise Refused(f"refused host {host!r}: not an approved source: {shown}")
        decoded = urllib.parse.unquote(parts.path)
        if any(seg in (".", "..") for seg in decoded.split("/")):
            raise Refused(f"refused path with dot segments: {shown}")
        if not (parts.path.startswith(prefixes) and decoded.startswith(prefixes)):
            raise Refused(f"refused path outside the approved prefixes of {host}: {shown}")
        return parts


_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def address_refusal(ip) -> Optional[str]:
    cands = [ip]
    if ip.version == 6:
        if ip.ipv4_mapped is not None:
            cands.append(ip.ipv4_mapped)
        if ip in _NAT64:
            cands.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
        if ip.sixtofour is not None:
            cands.append(ip.sixtofour)
        if ip.teredo is not None:
            cands.extend(ip.teredo)
    for c in cands:
        for name in ("is_unspecified", "is_loopback", "is_link_local", "is_multicast", "is_private", "is_reserved"):
            if getattr(c, name):
                return f"{name[3:].replace('_', '-')} address {c}"
        if not c.is_global:
            return f"non-global address {c}"
    return None


# seams replaced in the tests only (no external DNS, no external network there)
_RESOLVE: Callable = socket.getaddrinfo


def _dial(address, timeout):
    return socket.create_connection(address, timeout=timeout)


_TLS = ssl.create_default_context()        # CERT_REQUIRED + check_hostname; never relaxed


def _wrap_tls(sock, host):
    return _TLS.wrap_socket(sock, server_hostname=host)


def resolve(host: str, port: int):
    try:
        answers = _RESOLVE(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError) as exc:
        raise FetchError(f"{host} does not resolve ({exc.__class__.__name__})") from exc
    out = []
    for family, _t, _p, _c, sockaddr in answers:
        if family not in (socket.AF_INET, socket.AF_INET6):
            raise Refused(f"refused {host}: address family {family}")
        try:
            ip = ipaddress.ip_address(str(sockaddr[0]).split("%", 1)[0])
        except ValueError as exc:
            raise Refused(f"refused {host}: unparseable address") from exc
        why = address_refusal(ip)
        if why:
            raise Refused(f"refused {host}: it resolves to a {why}")
        if (str(ip), port) not in out:
            out.append((str(ip), port))
    if not out:
        raise FetchError(f"{host} resolves to no address")
    return out


def read_timeout(value) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return float(min(value, MAX_READ_TIMEOUT_S))
    return float(MAX_READ_TIMEOUT_S)


@dataclass(frozen=True)
class Credentials:
    username: str
    password: str

    def __repr__(self) -> str:                      # never printable
        return "Credentials(<redacted>)"

    def header(self) -> str:
        return "Basic " + base64.b64encode(f"{self.username}:{self.password}".encode()).decode()


def earthdata_credentials(netrc_path: Optional[Path] = None) -> Optional[Credentials]:
    user, pw = os.environ.get("EARTHDATA_USERNAME", ""), os.environ.get("EARTHDATA_PASSWORD", "")
    if user and pw:
        return Credentials(user, pw)
    path = Path(netrc_path or os.environ.get("NETRC") or Path.home() / ".netrc")
    try:
        auth = netrc.netrc(str(path)).authenticators(EARTHDATA_HOST)
    except (FileNotFoundError, netrc.NetrcParseError, OSError):
        return None
    if auth and auth[0] and auth[2]:
        return Credentials(auth[0], auth[2])
    return None


class Session:
    """One provider's opener: its policy, its cookie jar, its (optional) Earthdata credentials."""

    def __init__(self, policy: Policy, credentials: Optional[Credentials] = None, auth_host: Optional[str] = None):
        self.policy, self.credentials, self.auth_host = policy, credentials, auth_host
        self.jar = http.cookiejar.CookieJar()
        session = self

        class Conn(http.client.HTTPSConnection):
            def connect(self):
                if self.port != HTTPS_PORT or self.host not in session.policy.hosts:
                    raise Refused(f"refused connection to {self.host}:{self.port}")
                rt = read_timeout(self.timeout)
                last = None
                for addr in resolve(self.host, self.port):
                    try:
                        sock = _dial(addr, min(float(CONNECT_TIMEOUT_S), rt))
                    except OSError as exc:
                        last = exc
                        continue
                    try:
                        sock.settimeout(rt)
                        self.sock = _wrap_tls(sock, self.host)
                    except BaseException:
                        sock.close()
                        raise
                    return
                raise last or OSError(f"no address of {self.host} accepted a connection")

        class HTTPS(urllib.request.HTTPSHandler):
            def https_open(self, req):
                session.policy.check(req.full_url)
                return self.do_open(Conn, req, context=_TLS)

        class Redirect(urllib.request.HTTPRedirectHandler):
            max_redirections = MAX_REDIRECTS

            def redirect_request(self, req, fp, code, msg, headers, newurl):
                hops = getattr(req, "pe_hops", 0) + 1
                try:
                    if hops > MAX_REDIRECTS:
                        raise Refused(f"refused redirect {hops}: more than {MAX_REDIRECTS} redirects")
                    parts = session.policy.check(newurl)
                    if parts.hostname == session.auth_host and session.credentials is None:
                        raise AuthRequired("NASA Earthdata Login credentials are required (~/.netrc machine "
                                           f"{EARTHDATA_HOST}, or EARTHDATA_USERNAME / EARTHDATA_PASSWORD); nothing "
                                           "was sent to the login host")
                except Refused:
                    fp.close()
                    raise
                new = super().redirect_request(req, fp, code, msg, headers, newurl)
                if new is not None:
                    new.pe_hops = hops
                    new.headers.pop("Authorization", None)
                    new.unredirected_hdrs.pop("Authorization", None)
                    if parts.hostname == session.auth_host:
                        new.add_unredirected_header("Authorization", session.credentials.header())
                return new

        self.opener = urllib.request.OpenerDirector()
        for h in (HTTPS(context=_TLS), Redirect(), urllib.request.HTTPCookieProcessor(self.jar),
                  urllib.request.HTTPDefaultErrorHandler(), urllib.request.HTTPErrorProcessor(),
                  urllib.request.UnknownHandler()):
            self.opener.add_handler(h)

    def open(self, url: str, timeout, headers: Optional[dict] = None):
        self.policy.check(url)
        h = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity", **(headers or {})}
        try:
            return self.opener.open(urllib.request.Request(url, headers=h), timeout=read_timeout(timeout))
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and urllib.parse.urlsplit(exc.geturl() or "").hostname == self.auth_host:
                raise AuthRequired("NASA Earthdata Login rejected the credentials (HTTP 401), or the 'NASA GESDISC "
                                   "DATA ARCHIVE' application is not approved for the account") from None
            raise


def backoff(attempt: int) -> float:
    return min(2.0 * (2 ** max(0, attempt - 1)) + secrets.randbelow(2001) / 1000.0, 60.0)


def fetch_small(session: Session, url: str, limit: int, timeout=20, retries=3) -> bytes:
    """A small document (a listing, a metadata record), at most `limit` bytes."""
    last = None
    for attempt in range(1, retries + 1):
        try:
            with session.open(url, timeout) as r:
                data = r.read(limit + 1)
            if len(data) > limit:
                raise Refused(f"{redact(url)}: response over {limit} bytes")
            return data
        except Refused:
            raise
        except urllib.error.HTTPError as exc:
            if exc.code not in RETRY_STATUS:
                raise FetchError(f"HTTP {exc.code} for {redact(url)}") from None
            last = f"HTTP {exc.code}"
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            last = exc.__class__.__name__
        if attempt < retries:
            time.sleep(backoff(attempt))
    raise FetchError(f"{redact(url)}: failed after {retries} attempts ({last})")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(8 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _validator(headers) -> str:
    """The value to send as If-Range on a later resume: a strong ETag, else Last-Modified, else nothing."""
    etag = (headers.get("ETag") or "").strip()
    if etag and not etag.startswith("W/"):
        return etag
    return (headers.get("Last-Modified") or "").strip()


def download(session: Session, url: str, dest: Path, *, expected_size: int, limit: int, timeout=30,
             retries=6, sleep=time.sleep) -> dict:
    """Download `url` to `dest` via `dest.part`. Exact size `expected_size` (the provider's published size) is
    required; `limit` bounds every byte written. Returns {bytes, sha256, attempts, resumed_from}."""
    if not isinstance(expected_size, int) or expected_size <= 0:
        raise Refused(f"{redact(url)}: no published size — the file is not downloaded without one")
    if expected_size > limit:
        raise Refused(f"{redact(url)}: published size {expected_size} exceeds the limit {limit}")
    session.policy.check(url)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    # The validator (strong ETag, else Last-Modified) of the response the partial bytes came from. A resume sends it
    # as If-Range: a server whose file changed since then answers 200 with the whole new file — the partial is
    # replaced, never completed with bytes of another file. A partial without a recorded validator (the server sent
    # none, or the partial predates this) is resumed on size alone, as before, and that is reported.
    vfile = part.with_name(part.name + ".validator")
    resumed_from, last, validated_resume = 0, None, None
    for attempt in range(1, retries + 1):
        have = part.stat().st_size if part.exists() else 0
        if have > expected_size:
            part.unlink()
            have = 0
        if have == expected_size:
            break
        headers = {"Range": f"bytes={have}-"} if have else {}
        known = vfile.read_text(encoding="utf-8").strip() if have and vfile.exists() else ""
        if known:
            headers["If-Range"] = known
        try:
            with session.open(url, timeout, headers) as r:
                status = r.status
                if not (have and status == 206):
                    vfile.write_text(_validator(r.headers), encoding="utf-8")      # of the response the bytes now come from
                else:
                    validated_resume = bool(known) if validated_resume is None else (validated_resume and bool(known))
                if have and status == 206:
                    cr = r.headers.get("Content-Range", "")
                    if not cr.startswith(f"bytes {have}-") or cr.rsplit("/", 1)[-1] != str(expected_size):
                        raise Refused(f"{redact(url)}: unexpected Content-Range {cr[:60]!r} on resume")
                    mode, written = "ab", have
                    resumed_from = resumed_from or have
                elif status == 200:
                    mode, written = "wb", 0
                    total = r.headers.get("Content-Length")
                    if total is not None and total.isdigit() and int(total) != expected_size:
                        raise Refused(f"{redact(url)}: server declares {total} bytes, the provider published "
                                      f"{expected_size}")
                else:
                    raise FetchError(f"{redact(url)}: unexpected HTTP status {status}")
                with part.open(mode) as out:
                    while True:
                        chunk = r.read(min(CHUNK, limit - written + 1))
                        if not chunk:
                            break
                        if written + len(chunk) > limit:
                            raise Refused(f"{redact(url)}: response exceeds the limit of {limit} bytes")
                        out.write(chunk)
                        written += len(chunk)
                    out.flush()
                    os.fsync(out.fileno())
            if part.stat().st_size == expected_size:
                break
            last = f"incomplete: {part.stat().st_size} of {expected_size} bytes"
        except Refused:
            part.unlink(missing_ok=True)
            vfile.unlink(missing_ok=True)
            raise
        except urllib.error.HTTPError as exc:
            if exc.code == 416:
                part.unlink(missing_ok=True)
                vfile.unlink(missing_ok=True)
                last = "HTTP 416 on resume; restarting"
            elif exc.code not in RETRY_STATUS:
                raise FetchError(f"HTTP {exc.code} for {redact(url)}") from None
            else:
                last = f"HTTP {exc.code}"
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            if isinstance(exc, OSError) and getattr(exc, "errno", None) in (28, 13, 30):
                raise FetchError(f"storage failure writing {part}: {exc.strerror}") from None
            last = exc.__class__.__name__
        if attempt < retries:
            wait = backoff(attempt)
            logging.warning("rainfall download %s: %s; retry %d/%d in %.1fs (partial bytes kept)",
                            dest.name, last, attempt, retries, wait)
            sleep(wait)
    else:
        raise FetchError(f"{redact(url)}: failed after {retries} attempts ({last}); partial file kept for resume")
    if part.stat().st_size != expected_size:
        raise FetchError(f"{redact(url)}: {part.stat().st_size} of {expected_size} bytes")
    digest = sha256_file(part)
    os.replace(part, dest)
    vfile.unlink(missing_ok=True)
    return {"bytes": expected_size, "sha256": digest, "attempts": attempt, "resumed_from": resumed_from,
            # None: never resumed · True: every resume was conditional on the validator · False: a resume on size alone
            "resume_validated": validated_resume}
