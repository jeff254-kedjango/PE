"""Request correlation, structured logs and secret redaction for the Weespas services.

Standard library only (plus the ASGI protocol), so every service's locked environment can use it.

  * RequestContext (pure ASGI middleware): every request gets an id — the caller's `X-Request-ID`
    when it is a plausible id (8–128 of [A-Za-z0-9._:-]), else a fresh one — that is returned in the
    response's `X-Request-ID`, attached to every log record emitted while the request runs, and
    forwarded by the services' own outbound calls when they choose to. One `http.request` record per
    request carries method, ROUTE TEMPLATE (never the raw path or query string, which can carry
    identifiers), status and duration; an optional `on_complete(method, route, status, seconds)` hook
    feeds metrics.
  * JsonFormatter: one JSON object per line (ts, level, logger, msg, service, request_id, exc).
  * RedactingFilter: the last line of defence for credentials in log text — bearer tokens, JWTs,
    passwords / secrets in key=value or JSON form, and the password of a database URL. It runs on the
    fully formatted message and on exception text.
  * configure_logging(service): installs the above on the root logger and on uvicorn's loggers.
    LOG_FORMAT=json|text (default json), LOG_LEVEL (default INFO). uvicorn's own access log is
    lowered to WARNING: it prints the raw URL, query string included, and the `http.request` record
    replaces it.
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
import re
import time
import uuid
from typing import Callable, Optional

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("pe_request_id", default="-")

_VALID_ID = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
_REDACTIONS = [
    # Authorization: Bearer <token>
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 [REDACTED]"),
    # a JWT anywhere (three base64url segments, the first two starting with eyJ = '{"')
    (re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"), "[REDACTED-JWT]"),
    # scheme://user:password@host — keep the user, drop the password
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^\s:/@]*):[^\s@/]+@"), r"\1:[REDACTED]@"),
    # key=value / key: value / "key": "value" for secret-bearing keys
    (re.compile(r"""(?ix)
        (["']?(?:[a-z0-9_-]*(?:password|passwd|secret|token|api[_-]?key|passphrase|authorization)
           [a-z0-9_-]*)["']?\s*[:=]\s*)
        (["']?)[^\s"',}&]{4,}\2"""), r"\1\2[REDACTED]\2"),
]


def _may_hold_secret(text: str) -> bool:
    """Every pattern above needs one of these substrings to match; text with none of them (most
    records, e.g. the constant `http.request`) cannot be changed by redact() — skip the regexes."""
    return ":" in text or "=" in text or "eyJ" in text or "earer" in text.lower()


def redact(text: str) -> str:
    if not _may_hold_secret(text):
        return text
    for pattern, repl in _REDACTIONS:
        text = pattern.sub(repl, text)
    return text


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:      # a malformed %-format: leave it for the formatter to report
            return True
        clean = redact(msg)
        if clean != msg or record.args:
            record.msg, record.args = clean, None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True


class RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        return True


class JsonFormatter(logging.Formatter):
    _EXTRA = ("method", "route", "status", "duration_ms", "client")

    def __init__(self, service: str):
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{int(record.msecs):03d}Z",
            "level": record.levelname,
            "logger": record.name,
            "service": self.service,
            "request_id": getattr(record, "request_id", request_id_var.get()),
            "msg": record.getMessage(),
        }
        for key in self._EXTRA:
            if hasattr(record, key):
                out[key] = getattr(record, key)
        if record.exc_info and not record.exc_text:
            record.exc_text = self.formatException(record.exc_info)
        if record.exc_text:
            out["exc"] = record.exc_text
        return json.dumps(out, ensure_ascii=False, default=str)


def configure_logging(service: str) -> None:
    """Idempotent. Replaces the root handler set, and uvicorn's, with one stderr handler."""
    fmt = os.environ.get("LOG_FORMAT", "json").strip().lower()
    level = os.environ.get("LOG_LEVEL", "INFO").strip().upper()
    handler = logging.StreamHandler()
    handler.set_name("pe-structured")
    handler.addFilter(RequestIdFilter())
    handler.addFilter(RedactingFilter())
    handler.setFormatter(JsonFormatter(service) if fmt == "json" else
                         logging.Formatter("%(asctime)s %(levelname)s %(name)s [%(request_id)s] %(message)s"))
    root = logging.getLogger()
    for h in list(root.handlers):
        if h.get_name() == "pe-structured":
            root.removeHandler(h)
    root.addHandler(handler)
    root.setLevel(level)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers = []
        lg.propagate = True
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)


_access = logging.getLogger("pe.access")


class RequestContext:
    """Pure ASGI middleware (no per-request task or body buffering)."""

    def __init__(self, app, *, on_complete: Optional[Callable[[str, str, int, float], None]] = None,
                 log_requests: bool = True):
        self.app = app
        self.on_complete = on_complete
        self.log_requests = log_requests

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        rid = None
        for k, v in scope.get("headers") or ():
            if k == b"x-request-id":
                cand = v.decode("latin-1")
                rid = cand if _VALID_ID.match(cand) else None
                break
        rid = rid or uuid.uuid4().hex
        token = request_id_var.set(rid)
        start = time.perf_counter()
        status = 500
        header = (b"x-request-id", rid.encode())

        async def _send(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message = {**message, "headers": [*message.get("headers", []), header]}
            await send(message)

        try:
            await self.app(scope, receive, _send)
        finally:
            elapsed = time.perf_counter() - start
            route = getattr(scope.get("route"), "path", None) or "<unmatched>"
            method = scope.get("method", "-")
            if self.on_complete is not None:
                try:
                    self.on_complete(method, route, status, elapsed)
                except Exception:          # metrics must never break a request
                    _access.exception("metrics hook failed")
            if self.log_requests:
                _access.info("http.request", extra={"method": method, "route": route, "status": status,
                                                    "duration_ms": round(elapsed * 1000, 2)})
            request_id_var.reset(token)
