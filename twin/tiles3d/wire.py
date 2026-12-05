"""Wire form of a building tile: the SAME bytes, rearranged so that gzip finds what repeats (05 P-07).

A tile on disk is a GLB as built and validated; nothing here changes it. Over the LC reference link (10 Mbps) the
bytes of a dense first view are what the user waits for, and two thirds of a compressed tile are its vertex positions
and triangle indices — little-endian 32-bit values whose neighbours differ by little, which gzip cannot see because
the bytes that repeat are four apart and the values that are close are not equal. The wire form stores, for the three
mesh arrays only, the DIFFERENCE between neighbouring values, byte plane by byte plane:

    indices        uint32: v[i] - v[i-1]
    feature ids    float32 bit pattern as uint32: v[i] - v[i-1]
    positions      float32 bit patterns as uint32, per component: x and z against the previous vertex, y (up) against
                   the vertex two before — a prism's vertices alternate foot, roof, so the previous vertex is the same
                   corner at the other height and the one before it is the same height at the previous corner

    each difference is taken modulo 2^32, zig-zag coded (small negative -> small), and the array is written as all the
    lowest bytes, then all the second bytes, … (for positions: all of x, then y, then z, before the byte planes)

Every other byte of the file — header, JSON chunk, metadata columns, padding — is unchanged and in the same place, and
the length is the same. The transform is exact and reversible (`decode(encode(b)) == b` for every tile); it is not a
tile format: nothing is stored in it, the manifest, the validator and the ETag keep describing the GLB, and a client
that does not ask for it (CesiumJS, any glTF reader) is sent the GLB itself (twin/api/tiles3d.py).

Measured on the 18 tiles of the first view of the Nairobi core (format /4): 2 822 kB with gzip alone, 1 671 kB in
this form with gzip — 41 % less to transfer for the same bytes after decoding.
"""
from __future__ import annotations

import json
import struct

import numpy as np

from . import Tiles3DError

MEDIA_TYPE = "model/vnd.pe-m6-glb-delta1"       # what a client names in Accept, and the Content-Type of the answer
_POSITION_STRIDES = (1, 2, 1)                   # x east, y up, z -north (glTF axes): see the module text


def _spans(data: bytes) -> tuple[tuple[int, int], tuple[int, int], tuple[int, int]]:
    """Byte ranges (start, end) in the file of the POSITION, _FEATURE_ID_0 and index arrays. Raises Tiles3DError for
    anything that is not the one-primitive float32 / float32 / uint32 layout the builder writes."""
    try:
        if len(data) < 28 or data[:4] != b"glTF" or struct.unpack_from("<II", data, 4) != (2, len(data)):
            raise Tiles3DError("wire: not a GLB")
        jlen, jtype = struct.unpack_from("<I4s", data, 12)
        if jtype != b"JSON" or 20 + jlen + 8 > len(data):
            raise Tiles3DError("wire: bad JSON chunk")
        doc = json.loads(data[20:20 + jlen])
        blen, btype = struct.unpack_from("<I4s", data, 20 + jlen)
        start = 20 + jlen + 8
        if btype != b"BIN\x00" or start + blen != len(data):
            raise Tiles3DError("wire: bad BIN chunk")
        if len(doc["meshes"]) != 1 or len(doc["meshes"][0]["primitives"]) != 1:
            raise Tiles3DError("wire: expects one mesh with one primitive")
        prim = doc["meshes"][0]["primitives"][0]
        out = []
        for accessor, component, per in ((prim["attributes"]["POSITION"], 5126, 3),
                                         (prim["attributes"]["_FEATURE_ID_0"], 5126, 1), (prim["indices"], 5125, 1)):
            a = doc["accessors"][accessor]
            v = doc["bufferViews"][a["bufferView"]]
            if a["componentType"] != component or a.get("byteOffset", 0) or v.get("byteStride") \
                    or v["byteLength"] != a["count"] * per * 4:
                raise Tiles3DError("wire: a mesh array is not the plain 32-bit array the builder writes")
            s = start + v.get("byteOffset", 0)
            if s % 4 or s + v["byteLength"] > len(data):
                raise Tiles3DError("wire: a mesh array is misplaced")
            out.append((s, s + v["byteLength"]))
        ranges = sorted(out)
        if any(a[1] > b[0] for a, b in zip(ranges, ranges[1:])):
            raise Tiles3DError("wire: mesh arrays overlap")
        return out[0], out[1], out[2]
    except (KeyError, IndexError, TypeError, ValueError, struct.error) as exc:
        raise Tiles3DError(f"wire: malformed tile ({type(exc).__name__})") from None


def _zigzag(d: np.ndarray) -> np.ndarray:
    s = d.view(np.int32)
    return ((s << 1) ^ (s >> 31)).view(np.uint32)


def _unzigzag(z: np.ndarray) -> np.ndarray:
    return (z >> np.uint32(1)) ^ (np.uint32(0) - (z & np.uint32(1)))


def _planes(values: np.ndarray) -> bytes:
    """uint32 values -> all byte 0s, all byte 1s, all byte 2s, all byte 3s"""
    return np.ascontiguousarray(values.astype("<u4").view(np.uint8).reshape(-1, 4).T).tobytes()


def _unplanes(block: bytes) -> np.ndarray:
    return np.ascontiguousarray(np.frombuffer(block, np.uint8).reshape(4, -1).T).view("<u4").reshape(-1).astype(np.uint32)


def _delta(v: np.ndarray, stride: int) -> np.ndarray:
    d = v.copy()
    d[stride:] -= v[:-stride]                    # uint32 arithmetic: modulo 2^32
    return d


def _undelta(d: np.ndarray, stride: int) -> np.ndarray:
    v = d.copy()
    for k in range(stride):                      # each residue class is a running sum of its own
        v[k::stride] = np.cumsum(d[k::stride], dtype=np.uint32)
    return v


def encode(data: bytes) -> bytes:
    """The wire form of a GLB tile (same length). Raises Tiles3DError when the file is not such a tile."""
    pos, fid, idx = _spans(data)
    out = bytearray(data)
    p = np.frombuffer(data, "<u4", count=(pos[1] - pos[0]) // 4, offset=pos[0]).astype(np.uint32).reshape(-1, 3)
    out[pos[0]:pos[1]] = _planes(np.concatenate([_zigzag(_delta(np.ascontiguousarray(p[:, c]), s))
                                                 for c, s in enumerate(_POSITION_STRIDES)]))
    for a, b in (fid, idx):
        v = np.frombuffer(data, "<u4", count=(b - a) // 4, offset=a).astype(np.uint32)
        out[a:b] = _planes(_zigzag(_delta(v, 1)))
    return bytes(out)


def decode(wire: bytes) -> bytes:
    """The GLB a wire form was made from, byte for byte."""
    pos, fid, idx = _spans(wire)
    out = bytearray(wire)
    n = (pos[1] - pos[0]) // 12
    z = _unplanes(wire[pos[0]:pos[1]]).reshape(3, n)
    p = np.empty((n, 3), np.uint32)
    for c, s in enumerate(_POSITION_STRIDES):
        p[:, c] = _undelta(_unzigzag(z[c]), s)
    out[pos[0]:pos[1]] = p.astype("<u4").tobytes()
    for a, b in (fid, idx):
        out[a:b] = _undelta(_unzigzag(_unplanes(wire[a:b])), 1).astype("<u4").tobytes()
    return bytes(out)
