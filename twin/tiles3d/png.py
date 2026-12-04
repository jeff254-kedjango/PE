"""Minimal PNG codec for the M6 terrain tiles: 8-bit RGB, non-interlaced (what the Terrarium tiles are). No third-party
image library is needed by the twin environment for this, and the encoder is deterministic (same pixels, same bytes).
"""
from __future__ import annotations

import struct
import zlib

import numpy as np

from . import Tiles3DError

SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = np.abs(p - a), np.abs(p - b), np.abs(p - c)
    return np.where((pa <= pb) & (pa <= pc), a, np.where(pb <= pc, b, c))


def decode_rgb(data: bytes) -> np.ndarray:
    """-> uint8 array (height, width, 3). Raises Tiles3DError for anything but 8-bit RGB, non-interlaced."""
    if data[:8] != SIGNATURE:
        raise Tiles3DError("not a PNG")
    i, ihdr, idat = 8, None, []
    while i + 8 <= len(data):
        n, kind = struct.unpack(">I4s", data[i:i + 8])
        body = data[i + 8:i + 8 + n]
        if len(body) != n or zlib.crc32(kind + body) != struct.unpack(">I", data[i + 8 + n:i + 12 + n])[0]:
            raise Tiles3DError("PNG chunk truncated or CRC mismatch")
        if kind == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat.append(body)
        elif kind == b"IEND":
            break
        i += 12 + n
    if ihdr is None:
        raise Tiles3DError("PNG without IHDR")
    w, h, depth, colour, _comp, _filt, interlace = ihdr
    if (depth, colour, interlace) != (8, 2, 0):
        raise Tiles3DError(f"PNG is not 8-bit RGB non-interlaced (depth {depth}, colour type {colour})")
    raw = np.frombuffer(zlib.decompress(b"".join(idat)), dtype=np.uint8)
    stride = w * 3
    if raw.size != h * (stride + 1):
        raise Tiles3DError("PNG image data has the wrong size")
    rows = raw.reshape(h, stride + 1)
    out = np.zeros((h, stride), dtype=np.int32)
    prev = np.zeros(stride, dtype=np.int32)
    for r in range(h):
        f, line = rows[r, 0], rows[r, 1:].astype(np.int32)
        if f == 0:
            cur = line
        elif f == 2:
            cur = (line + prev) & 255
        elif f == 1:                                      # Sub: a running sum along the row, per channel
            cur = (np.cumsum(line.reshape(-1, 3), axis=0) & 255).reshape(-1).astype(np.int32)
        elif f in (3, 4):                                 # Average / Paeth depend on the decoded left neighbour
            cur = np.zeros(stride, dtype=np.int32)
            left = np.zeros(3, dtype=np.int32)
            ul = np.zeros(3, dtype=np.int32)
            for x in range(0, stride, 3):
                up = prev[x:x + 3]
                pred = (left + up) // 2 if f == 3 else _paeth(left, up, ul)
                left = (line[x:x + 3] + pred) & 255
                cur[x:x + 3] = left
                ul = up
        else:
            raise Tiles3DError(f"PNG filter type {f} is not defined")
        out[r] = cur
        prev = cur
    return out.reshape(h, w, 3).astype(np.uint8)


def _chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)


def encode_rgb(img: np.ndarray) -> bytes:
    """uint8 (height, width, 3) -> PNG bytes. Per row the filter (None, Sub, Up) with the smallest sum of absolute
    residuals is used — deterministic."""
    img = np.ascontiguousarray(img, dtype=np.uint8)
    h, w, c = img.shape
    if c != 3:
        raise Tiles3DError("encode_rgb needs 3 channels")
    rows = img.reshape(h, w * 3).astype(np.int32)
    out = bytearray()
    prev = np.zeros(w * 3, dtype=np.int32)
    for r in range(h):
        line = rows[r]
        sub = (line - np.concatenate([np.zeros(3, dtype=np.int32), line[:-3]])) & 255
        upf = (line - prev) & 255
        cands = [(0, line), (1, sub), (2, upf)]
        score = [int(np.minimum(v, 256 - v).sum()) for _f, v in cands]
        f, v = cands[score.index(min(score))]
        out.append(f)
        out += v.astype(np.uint8).tobytes()
        prev = line
    return (SIGNATURE + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + _chunk(b"IDAT", zlib.compress(bytes(out), 9)) + _chunk(b"IEND", b""))


def terrarium_decode(img: np.ndarray) -> np.ndarray:
    """Terrarium RGB -> metres (float64): R·256 + G + B/256 − 32768."""
    a = img.astype(np.float64)
    return a[..., 0] * 256.0 + a[..., 1] + a[..., 2] / 256.0 - 32768.0


def terrarium_encode(h: np.ndarray) -> np.ndarray:
    """metres -> Terrarium RGB (uint8), to the nearest 1/256 m."""
    v = np.round((np.asarray(h, dtype=np.float64) + 32768.0) * 256.0).astype(np.int64)
    if v.min() < 0 or v.max() >= 256 ** 3:
        raise Tiles3DError("height outside the Terrarium range")
    return np.stack([(v >> 16) & 255, (v >> 8) & 255, v & 255], axis=-1).astype(np.uint8)
