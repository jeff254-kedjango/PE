"""Minimal ISO/EWKB reader for the two geometry types an M4 candidate can have: Polygon and MultiPolygon.

Returns coordinates exactly as stored (float64 lon, lat); Z/M ordinates are read and ignored. Anything else raises.
"""
from __future__ import annotations

import struct

import numpy as np

from . import Tiles3DError

_POLYGON, _MULTIPOLYGON = 3, 6


def _header(buf, off):
    order = buf[off]
    if order not in (0, 1):
        raise Tiles3DError("WKB: bad byte-order mark")
    e = "<" if order == 1 else ">"
    (code,) = struct.unpack_from(e + "I", buf, off + 1)
    off += 5
    has_z = bool(code & 0x80000000)
    has_m = bool(code & 0x40000000)
    if code & 0x20000000:                 # EWKB SRID
        off += 4
    base = code & 0x0FFFFFFF
    if base >= 3000:
        has_z = has_m = True
        base -= 3000
    elif base >= 2000:
        has_m = True
        base -= 2000
    elif base >= 1000:
        has_z = True
        base -= 1000
    return e, base, 2 + int(has_z) + int(has_m), off


def _polygon(buf, off, e, dims):
    (n_rings,) = struct.unpack_from(e + "I", buf, off)
    off += 4
    rings = []
    for _ in range(n_rings):
        (n,) = struct.unpack_from(e + "I", buf, off)
        off += 4
        end = off + n * dims * 8
        if end > len(buf):
            raise Tiles3DError("WKB: truncated ring")
        pts = np.frombuffer(buf, dtype=e + "f8", count=n * dims, offset=off).reshape(n, dims)[:, :2]
        rings.append(np.array(pts, dtype=np.float64))
        off = end
    return rings, off


def polygons(wkb) -> list:
    """WKB -> list of polygons; each polygon is a list of rings (exterior first), each ring an (n, 2) lon/lat array."""
    buf = bytes(wkb)
    try:
        e, kind, dims, off = _header(buf, 0)
        if kind == _POLYGON:
            rings, _ = _polygon(buf, off, e, dims)
            return [rings]
        if kind == _MULTIPOLYGON:
            (n,) = struct.unpack_from(e + "I", buf, off)
            off += 4
            out = []
            for _ in range(n):
                e2, k2, d2, off = _header(buf, off)
                if k2 != _POLYGON:
                    raise Tiles3DError("WKB: MultiPolygon member is not a Polygon")
                rings, off = _polygon(buf, off, e2, d2)
                out.append(rings)
            return out
    except (struct.error, IndexError, ValueError) as exc:
        raise Tiles3DError(f"WKB: unreadable geometry ({exc})") from None
    raise Tiles3DError(f"WKB: geometry type {kind} is not a Polygon or MultiPolygon")
