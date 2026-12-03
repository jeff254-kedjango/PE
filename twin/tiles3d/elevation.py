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
NEAREST_REACH_CELLS = 64          # how far (grid cells, ~2 km at 1 arc-second) a drawing fallback is looked for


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
        """Bilinear elevation at lon/lat arrays -> (elevation float64, has_value bool).

        A value exists only where every grid cell that CONTRIBUTES to the interpolation holds one. Without a value
        the elevation returned is NaN — never 0, which is a real elevation (the Mombasa grid reaches 0 m):
          * a point outside the grid's footprint (beyond the outer edge of the outer cells) has no value;
          * a point whose interpolation needs a NaN (NoData) cell has no value, even when the other cells have one —
            nothing is filled in from the neighbours;
          * a cell with weight 0 does not contribute (a point exactly on a cell centre uses that cell alone);
          * between the outer cell centres and the grid's edge the nearest centres are used (no extrapolation).
        """
        lon = np.asarray(lon, dtype=np.float64)
        lat = np.asarray(lat, dtype=np.float64)
        fx = (lon - self.west) / self.dx - 0.5       # cell centres
        fy = (self.north - lat) / self.dy - 0.5
        with np.errstate(invalid="ignore"):
            inside = (fx >= -0.5) & (fx <= self.cols - 0.5) & (fy >= -0.5) & (fy <= self.rows - 0.5)
        fx = np.clip(np.where(inside, fx, 0.0), 0.0, self.cols - 1.0)
        fy = np.clip(np.where(inside, fy, 0.0), 0.0, self.rows - 1.0)
        x0 = np.minimum(np.floor(fx).astype(np.int64), max(self.cols - 2, 0))
        y0 = np.minimum(np.floor(fy).astype(np.int64), max(self.rows - 2, 0))
        x1 = np.minimum(x0 + 1, self.cols - 1)
        y1 = np.minimum(y0 + 1, self.rows - 1)
        tx, ty = fx - x0, fy - y0
        d = self.data
        total = np.zeros(fx.shape, dtype=np.float64)
        ok = inside.copy()
        for yy, xx, w in ((y0, x0, (1 - tx) * (1 - ty)), (y0, x1, tx * (1 - ty)), (y1, x0, (1 - tx) * ty),
                          (y1, x1, tx * ty)):
            cell = np.asarray(d[yy, xx], dtype=np.float64)
            used = w > 0
            ok &= ~(used & ~np.isfinite(cell))
            total += np.where(used & np.isfinite(cell), cell * w, 0.0)
        return np.where(ok, total, np.nan), ok


    def nearest_value(self, lon: float, lat: float, reach_cells: int = NEAREST_REACH_CELLS):
        """The value of the nearest cell that has one, within `reach_cells` cells of the point -> (value, True), or
        (nan, False). Used ONLY to decide where to draw a building whose elevation is unknown — never as its
        elevation."""
        if not (np.isfinite(lon) and np.isfinite(lat)):
            return float("nan"), False
        col = int(np.floor((lon - self.west) / self.dx))
        row = int(np.floor((self.north - lat) / self.dy))
        r0, r1 = max(row - reach_cells, 0), min(row + reach_cells + 1, self.rows)
        c0, c1 = max(col - reach_cells, 0), min(col + reach_cells + 1, self.cols)
        if r0 >= r1 or c0 >= c1:
            return float("nan"), False
        window = np.asarray(self.data[r0:r1, c0:c1], dtype=np.float64)
        rr, cc = np.nonzero(np.isfinite(window))
        if not len(rr):
            return float("nan"), False
        d2 = (rr + r0 - row) ** 2 + (cc + c0 - col) ** 2
        k = int(np.lexsort((cc, rr, d2))[0])                      # nearest; ties broken by row, then column
        if d2[k] > reach_cells * reach_cells:
            return float("nan"), False
        return float(window[rr[k], cc[k]]), True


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
