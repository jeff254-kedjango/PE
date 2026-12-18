"""The malware-scanning boundary of shop-floor attachments (AC-C12-5).

    scan(path) → ScanResult(verdict, engine, detail)       verdict ∈ clean | infected | error

RULE: a file is released only on ``clean``. ``infected`` and ``error`` (the engine is not configured, not reachable,
timed out, answered something unexpected) both keep it quarantined — an attachment is never released because
scanning could not be done.

Engines (``SHOPFLOOR_SCANNER``):

  ``clamd``       PRODUCTION. Streams the file to a ClamAV daemon over its documented INSTREAM protocol on a unix
                  socket or a local TCP port (``SHOPFLOOR_CLAMD_ADDRESS``; default unix:/run/clamav/clamd.ctl).
                  Standard library sockets only: no dependency, no SaaS, the file never leaves the host. The daemon
                  itself is infrastructure (``apt install clamav-daemon`` + signature updates by freshclam) and is
                  NOT installed on the development host — see the acceptance record's production blockers.
  ``local-test``  DEVELOPMENT / TEST ONLY — refused when APP_ENV is production. A deterministic engine that
                  recognises the EICAR standard anti-malware test file (the 68-byte string, anywhere in the first
                  megabyte, as ClamAV reports "Eicar-Signature") and declares everything else clean. It proves the
                  quarantine → scan → release pipeline; it detects NO real malware and its "clean" means nothing
                  about safety — which is why production refuses it.
  (unset)         No engine: every scan is ``error`` → nothing is ever released (fail closed).

There is no bypass flag: no setting releases an unscanned file, in any environment.
"""
from __future__ import annotations

import socket
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from PE.weespas.shopfloor import config as cfg

CLEAN, INFECTED, ERROR = "clean", "infected", "error"

# The EICAR standard anti-malware test file, assembled so that this source file is not itself flagged.
EICAR = ("X5O!P%@AP[4\\PZX54(P^)7CC)7}$" + "EICAR-STANDARD-ANTIVIRUS-TEST-FILE!" + "$H+H*").encode("ascii")

_TIMEOUT_S = 20.0
_CHUNK = 64 * 1024


@dataclass(frozen=True)
class ScanResult:
    verdict: str
    engine: str
    detail: str = ""           # a signature name or a failure code — never file content


class LocalTestScanner:
    name = "local-test (EICAR only; development)"

    def scan(self, path: Path) -> ScanResult:
        if cfg.is_production():
            return ScanResult(ERROR, self.name, "test-engine-refused-in-production")
        try:
            with open(path, "rb") as fh:
                head = fh.read(1024 * 1024)
        except OSError:
            return ScanResult(ERROR, self.name, "unreadable")
        if EICAR in head:
            return ScanResult(INFECTED, self.name, "Eicar-Signature")
        return ScanResult(CLEAN, self.name)


class ClamdScanner:
    name = "clamd"

    def __init__(self, address: str):
        self.address = address

    def _connect(self) -> socket.socket:
        kind, _, rest = self.address.partition(":")
        if kind == "unix":
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(_TIMEOUT_S)
            s.connect(rest)
            return s
        if kind == "tcp":
            host, _, port = rest.rpartition(":")
            if host not in ("127.0.0.1", "localhost", "::1"):
                # the file must not leave the host through this setting: a remote scanner is a decision, not a default
                raise OSError("clamd address must be local")
            return socket.create_connection((host, int(port)), timeout=_TIMEOUT_S)
        raise OSError("unsupported clamd address")

    def scan(self, path: Path) -> ScanResult:
        try:
            with self._connect() as s, open(path, "rb") as fh:
                s.sendall(b"zINSTREAM\0")
                while True:
                    chunk = fh.read(_CHUNK)
                    if not chunk:
                        break
                    s.sendall(struct.pack("!L", len(chunk)) + chunk)
                s.sendall(struct.pack("!L", 0))
                reply = b""
                while not reply.endswith(b"\0") and len(reply) < 4096:
                    part = s.recv(4096)
                    if not part:
                        break
                    reply += part
        except (OSError, ValueError):
            return ScanResult(ERROR, self.name, "unreachable")
        text = reply.rstrip(b"\0").decode("ascii", "replace").strip()
        if text == "stream: OK":
            return ScanResult(CLEAN, self.name)
        if text.startswith("stream: ") and text.endswith(" FOUND"):
            return ScanResult(INFECTED, self.name, text[len("stream: "):-len(" FOUND")][:120])
        return ScanResult(ERROR, self.name, "unexpected-reply")


class NoScanner:
    name = "none"

    def scan(self, path: Path) -> ScanResult:
        return ScanResult(ERROR, self.name, "no-scanner-configured")


_override: Optional[object] = None


def use(scanner: Optional[object]) -> None:
    """Tests: use this engine (None: the configured one)."""
    global _override
    _override = scanner


def engine():
    if _override is not None:
        return _override
    name = cfg.scanner_name()
    if name == "clamd":
        return ClamdScanner(cfg.clamd_address())
    if name == "local-test" and not cfg.is_production():
        return LocalTestScanner()
    return NoScanner()


def scan(path: Path) -> ScanResult:
    try:
        result = engine().scan(Path(path))
    except Exception:                                   # noqa: BLE001 — an engine that raises has not said "clean"
        return ScanResult(ERROR, getattr(engine(), "name", "unknown"), "engine-exception")
    if not isinstance(result, ScanResult) or result.verdict not in (CLEAN, INFECTED, ERROR):
        return ScanResult(ERROR, getattr(engine(), "name", "unknown"), "invalid-verdict")
    return result


def status() -> dict:
    e = engine()
    return {"engine": e.name, "configured": not isinstance(e, NoScanner),
            "production_grade": isinstance(e, ClamdScanner)}
