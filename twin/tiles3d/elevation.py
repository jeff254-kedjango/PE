"""Elevation grids of the displayed surface: the M3 Copernicus GLO-30 DSM, resampled per county by the M6 terrain step
(`pe-m6-elevation-grid/1`: <county>.npy float32 rows north->south + <county>.json sidecar).

GLO-30 is a digital SURFACE model (it includes buildings and vegetation), not bare earth. It positions a prism's base;
it is never used to derive a building height (02 §7.2).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np

from . import Tiles3DError

GRID_FORMAT = "pe-m6-elevation-grid/1"


def array_sha256(a: np.ndarray) -> str:
    """The grid hash the sidecar and the terrain manifest record: SHA-256 of the array's C-order bytes (NOT of the
    .npy file, whose header is not part of the content)."""
    return hashlib.sha256(np.ascontiguousarray(a).tobytes()).hexdigest()


class Grid:
    def __init__(self, county: str, meta: dict, data: np.ndarray):
        self.county, self.meta, self.data = county, meta, data
        self.west, self.north, self.dx, self.dy = meta["west"], meta["north"], meta["dx"], meta["dy"]
        self.rows, self.cols = data.shape

    def provenance(self) -> dict:
        m = self.meta
        return {"grid": self.county, "sha256": m["sha256"], "source": m.get("source"), "surface": m.get("surface"),
                "vertical_datum": m.get("vertical_datum")}

    def sample(self, lon, lat):
        """Bilinear elevation at lon/lat arrays -> (elevation float64, has_value bool). Outside the grid or on a NaN
        cell there is no value: elevation 0.0 and has_value False (the caller counts it; nothing is invented)."""
        lon = np.asarray(lon, dtype=np.float64)
        lat = np.asarray(lat, dtype=np.float64)
        fx = (lon - self.west) / self.dx - 0.5       # cell centres
        fy = (self.north - lat) / self.dy - 0.5
        inside = (fx >= -0.5) & (fx <= self.cols - 0.5) & (fy >= -0.5) & (fy <= self.rows - 0.5)
        fx = np.clip(fx, 0.0, self.cols - 1.0)
        fy = np.clip(fy, 0.0, self.rows - 1.0)
        x0 = np.minimum(np.floor(fx).astype(np.int64), self.cols - 2) if self.cols > 1 else np.zeros(fx.shape, np.int64)
        y0 = np.minimum(np.floor(fy).astype(np.int64), self.rows - 2) if self.rows > 1 else np.zeros(fy.shape, np.int64)
        x1 = np.minimum(x0 + 1, self.cols - 1)
        y1 = np.minimum(y0 + 1, self.rows - 1)
        tx, ty = fx - x0, fy - y0
        d = self.data
        v = ((d[y0, x0] * (1 - tx) + d[y0, x1] * tx) * (1 - ty) + (d[y1, x0] * (1 - tx) + d[y1, x1] * tx) * ty)
        v = np.asarray(v, dtype=np.float64)
        ok = inside & np.isfinite(v)
        return np.where(ok, v, 0.0), ok


def load_grid(elevation_dir: Path, county: str, verify: bool = True) -> Grid:
    side, npy = Path(elevation_dir) / f"{county}.json", Path(elevation_dir) / f"{county}.npy"
    if not side.is_file() or not npy.is_file():
        raise Tiles3DError(f"no elevation grid for {county} in {elevation_dir} (expected {county}.json and {county}.npy)")
    meta = json.loads(side.read_text())
    if meta.get("format") != GRID_FORMAT:
        raise Tiles3DError(f"{side}: not a {GRID_FORMAT} sidecar")
    data = np.load(npy, mmap_mode="r", allow_pickle=False)
    if data.ndim != 2 or data.shape != (meta["rows"], meta["cols"]) or data.dtype != np.float32:
        raise Tiles3DError(f"{npy}: shape/dtype {data.shape}/{data.dtype} disagrees with its sidecar")
    if verify and array_sha256(data) != meta["sha256"]:
        raise Tiles3DError(f"{npy}: content hash disagrees with its sidecar (the grid changed after it was recorded)")
    return Grid(county, meta, data)
