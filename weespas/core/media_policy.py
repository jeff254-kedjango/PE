"""Write-time validation of media URLs supplied by API clients.

WHY
    An image URL stored through the API is later loaded by every browser that views the
    listing, shop or profile it belongs to. Whoever chooses that URL therefore chooses which
    server learns each viewer's IP address, user agent and the time they looked. A media URL a
    client sends is consequently only stored if it points at media this application serves:

      * a relative upload path, ``/uploads/...`` — what the upload endpoints return
        (weespas routers/media.py, routers/me.py), served by the API's own ``/uploads`` mount;
      * an absolute ``http(s)`` URL whose ORIGIN is listed in ``MEDIA_ORIGINS`` — exact
        scheme + host + port, empty by default (no CDN or object store is configured).

    Everything else is refused: any other host (including lookalikes such as
    ``cdn.example.com.evil.example``), protocol-relative URLs (``//host/...``), embedded
    credentials, ``javascript:`` / ``data:`` / ``blob:`` / ``file:`` and every other scheme,
    dot-segments that would climb out of ``/uploads/``, backslashes, whitespace and control
    characters, and anything that is not plain printable ASCII.

HOW IT RELATES TO THE FRONTEND
    The browser is the enforcement point for what is LOADED: ``trustedMediaUrl``
    (weespas-frontend/src/utils/mediaPolicy.ts) and the ``img-src`` Content-Security-Policy
    built from the same configuration (VITE_MEDIA_ORIGINS). This module decides what may be
    STORED, and is deliberately the stricter of the two: everything accepted here is
    displayable there, never the reverse. ``MEDIA_ORIGINS`` should name the same origins as the
    frontend's ``VITE_MEDIA_ORIGINS``; if the two drift, the result fails closed either way
    (an origin missing here cannot be stored; one missing there is stored but shown as a
    placeholder). The shared cases in
    weespas-frontend/src/utils/trustedMedia.vectors.json are run against both implementations.

    Nothing here trusts a request header: the allowed origins come from configuration only.

    Rows stored before this check existed are not rewritten or deleted. The frontend refuses
    to load a disallowed URL whenever it was stored, and ``scripts/audit_media_urls.py`` lists
    them read-only.

This file is kept IDENTICAL in weespas/core/ and commerce/core/ (the two services share no
package; commerce copies small helpers by convention). tests/test_media_policy.py in each
service fails if the copies differ. Standard library only.
"""
from __future__ import annotations

import re
from typing import Iterable, Optional

UPLOADS_PREFIX = "/uploads/"

# Longest media URL accepted (the shop avatar/banner columns are VARCHAR(512)).
MAX_MEDIA_URL_LENGTH = 512

_DEFAULT_PORTS = {"http": 80, "https": 443}

# A bare origin: scheme://host[:port]. The host is restricted to the characters of a DNS
# name or dotted IPv4 literal, so no parser has to be trusted with anything exotic (no
# userinfo, IPv6 literal, percent-escape, wildcard or non-ASCII label can match).
_ORIGIN_RE = re.compile(r"^(https?)://([a-z0-9](?:[a-z0-9.-]*[a-z0-9])?)(?::([0-9]{1,5}))?$", re.IGNORECASE)

# An absolute URL: the origin part, then (optionally) a path, query or fragment.
_ABSOLUTE_RE = re.compile(
    r"^(https?)://([a-z0-9](?:[a-z0-9.-]*[a-z0-9])?)(?::([0-9]{1,5}))?(?:[/?#].*)?$",
    re.IGNORECASE | re.DOTALL,
)

# Anything outside printable ASCII, plus the backslash (which browsers read as "/").
_UNSAFE_CHARS_RE = re.compile(r"[^\x21-\x7e]|\\")

# A path segment that a browser treats as "." or ".." — literally or percent-encoded.
_DOT_SEGMENT_RE = re.compile(r"^(?:\.|%2e){1,2}$", re.IGNORECASE)


def _normalised_origin(scheme: str, host: str, port: Optional[str]) -> Optional[str]:
    scheme = scheme.lower()
    origin = f"{scheme}://{host.lower()}"
    if port is None:
        return origin
    number = int(port)
    if number > 65535:
        return None
    return origin if number == _DEFAULT_PORTS[scheme] else f"{origin}:{number}"


def parse_media_origins(value: Optional[str]) -> frozenset:
    """The origins named in a MEDIA_ORIGINS value (comma-separated), normalised.

    Raises ``ValueError`` for an entry that is not a bare ``http(s)://host[:port]`` origin — a
    path, a wildcard, a bare host name, credentials. A mistyped entry must be loud: silently
    dropping it would leave the operator believing an origin is allowed when it is not.
    """
    origins = set()
    for entry in (value or "").split(","):
        entry = entry.strip()
        if not entry:
            continue
        # "https://cdn.example.com/" (a lone trailing slash) is still just the origin.
        bare = entry[:-1] if entry.endswith("/") and entry.count("/") == 3 else entry
        match = _ORIGIN_RE.match(bare)
        origin = _normalised_origin(*match.groups()) if match else None
        if origin is None:
            raise ValueError(
                f"MEDIA_ORIGINS entry {entry!r} is not an origin: expected scheme://host[:port] "
                "with no path, wildcard or credentials"
            )
        origins.add(origin)
    return frozenset(origins)


def media_url_problem(value: object, media_origins: Iterable[str] = ()) -> Optional[str]:
    """Why ``value`` may not be stored as a media URL, or ``None`` if it may.

    ``media_origins`` is the parsed MEDIA_ORIGINS set (see ``parse_media_origins``).
    """
    if not isinstance(value, str):
        return "must be a string"
    if value == "":
        return "must not be empty"
    if len(value) > MAX_MEDIA_URL_LENGTH:
        return f"must be at most {MAX_MEDIA_URL_LENGTH} characters"
    if _UNSAFE_CHARS_RE.search(value):
        return "must not contain whitespace, control characters, backslashes or non-ASCII characters"

    if value.startswith("/"):
        # "//host/..." is a protocol-relative URL: another host, not a path.
        if not value.startswith(UPLOADS_PREFIX):
            return "a relative media URL must be an upload path starting with /uploads/"
        path = re.split(r"[?#]", value, maxsplit=1)[0]
        if any(_DOT_SEGMENT_RE.match(segment) for segment in path.split("/")):
            return "must not contain '.' or '..' path segments"
        return None

    match = _ABSOLUTE_RE.match(value)
    if not match:
        return "must be an /uploads/ path or an http(s) URL on an approved media origin"
    origin = _normalised_origin(match.group(1), match.group(2), match.group(3))
    if origin is None or origin not in frozenset(media_origins):
        return "is not on an approved media origin"
    return None


def is_allowed_media_url(value: object, media_origins: Iterable[str] = ()) -> bool:
    return media_url_problem(value, media_origins) is None


def validated_media_url(value: object, media_origins: Iterable[str] = ()) -> str:
    """``value`` with surrounding whitespace removed, if it may be stored; else ``ValueError``.

    The message names the rule, never the rejected value (which may be long or hostile).
    """
    candidate = value.strip() if isinstance(value, str) else value
    problem = media_url_problem(candidate, media_origins)
    if problem is not None:
        raise ValueError(f"media URL {problem}")
    return candidate  # type: ignore[return-value]
