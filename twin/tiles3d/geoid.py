"""EGM2008 geoid undulation N: from orthometric heights H (EGM2008, EPSG:3855) to WGS 84 ellipsoidal heights h
(EPSG:4979), h = H + N.

The M3 Copernicus GLO-30 surface model, and with it the M6 elevation grids and terrain, gives heights above the
EGM2008 geoid. 3D Tiles places content on the WGS 84 ellipsoid (OGC 3D Tiles 1.1: `region` heights and every ECEF
position are ellipsoidal). Over the three counties N is −30.4 … −12.3 m, so using H as h puts the scene 12 – 30 m too
high (14 §12.2). The Project Owner approved the correction on 2026-12-04: keep H (the source value) and convert every
scene position, h = H + N, with N evaluated where the position is.

The model is a WINDOW of the PROJ-data grid `us_nga_egm08_25.tif` (NGA EGM2008, 2.5′, node-registered, Public
Domain), extracted once by `prepare()` and stored in the project's grid convention: `<dir>/egm2008.npy` (float32,
row 0 = northernmost node) + `<dir>/egm2008.json` (where the nodes are, the SHA-256 of the array and of the source
file, provenance). A build reads only the window: deterministic and offline.

Interpolation: bilinear between the four nodes around the point — the method PROJ's `vgridshift` uses with this
grid, so the values agree with PROJ to float precision (tests and `H/geoid/proj-comparison.json`). There is no
fallback: a point outside the window, a non-finite coordinate or a non-finite node value is an error, never 0.
"""
from __future__ import annotations

import hashlib
import json
import math
import shutil
import subprocess  # nosec B404  # used only by prepare() to run GDAL (gdal_translate, gdalinfo): absolute paths from shutil.which, argument lists, no shell
import tempfile
from pathlib import Path

import numpy as np

from . import Tiles3DError

FORMAT = "pe-m6-geoid-grid/1"
MODEL = "EGM2008"
SOURCE_FILE = "us_nga_egm08_25.tif"
SOURCE_SHA256 = "4191d471eefebf24091b56dbc604353cb3b8cf8cc70e448bb9ae56a272bef17a"     # = PROJ CDN files.geojson
SOURCE_URL = "https://cdn.proj.org/us_nga_egm08_25.tif"
STEP_DEG = 2.5 / 60.0
SOURCE_CRS = "EPSG:3855 (EGM2008 height)"
TARGET_CRS = "EPSG:4979 (WGS 84 ellipsoidal height)"
RELATION = "h = H + N"
INTERPOLATION = "bilinear between the four surrounding grid nodes (as PROJ vgridshift)"
# EGM2008 lies within about −107 … +86 m everywhere on Earth: a value outside this range is not a geoid height
PLAUSIBLE_M = (-110.0, 90.0)
# the window the M6 build uses: every county and every terrain tile (z8 tiles reach 35.16 … 40.78 E, −4.21 … 1.41 N)
KENYA_WINDOW = (33.0, -6.0, 43.0, 3.0)


def array_sha256(a: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(a, dtype="<f4").tobytes()).hexdigest()


class Geoid:
    """N(lon, lat) in metres from a node-registered grid window. `meta` is the window's JSON."""

    def __init__(self, meta: dict, data: np.ndarray):
        self.meta = meta
        self.data = np.asarray(data, dtype=np.float64)
        self.rows, self.cols = self.data.shape
        self.west, self.north = float(meta["west_node"]), float(meta["north_node"])
        self.dx, self.dy = float(meta["dx"]), float(meta["dy"])
        self.east = self.west + (self.cols - 1) * self.dx
        self.south = self.north - (self.rows - 1) * self.dy

    def provenance(self) -> dict:
        """What a build records about the model it applied (manifest, tileset extras, terrain manifest)."""
        m = self.meta
        return {"format": m["format"], "model": m["model"], "relation": RELATION, "source_crs": SOURCE_CRS,
                "target_crs": TARGET_CRS, "interpolation": INTERPOLATION, "source_file": m["source"]["file"],
                "source_sha256": m["source"]["sha256"], "source_url": m["source"]["url"],
                "licence": m["source"]["licence"], "resolution": m["resolution"],
                "window": [self.west, self.south, self.east, self.north], "sha256": m["sha256"]}

    def undulation(self, lon, lat) -> np.ndarray:
        """N in metres at each (lon°, lat°). Raises Tiles3DError for a non-finite or out-of-window coordinate."""
        lon = np.asarray(lon, dtype=np.float64)
        lat = np.asarray(lat, dtype=np.float64)
        if lon.shape != lat.shape:
            raise Tiles3DError("geoid: longitude and latitude arrays differ in shape")
        if not (np.isfinite(lon).all() and np.isfinite(lat).all()):
            raise Tiles3DError("geoid: a coordinate is not a finite number")
        # a longitude outside [−180, 180) is the same meridian written another way; one inside is used as given (the
        # modulo would change its last bit and move a point on the window's edge outside it)
        inside_range = (lon >= -180.0) & (lon < 180.0)
        lon_n = np.where(inside_range, lon, ((lon + 180.0) % 360.0) - 180.0)
        tol = 1e-9                                                # degrees (0.1 mm): the edge nodes belong to the window
        outside = ((lon_n < self.west - tol) | (lon_n > self.east + tol) | (lat < self.south - tol)
                   | (lat > self.north + tol))
        if outside.any():
            k = int(np.argmax(outside.ravel()))
            raise Tiles3DError(f"geoid: ({lon.ravel()[k]:.6f}, {lat.ravel()[k]:.6f}) is outside the {MODEL} window "
                               f"{[self.west, self.south, self.east, self.north]}")
        fx = (lon_n - self.west) / self.dx
        fy = (self.north - lat) / self.dy
        j0 = np.clip(np.floor(fx).astype(np.int64), 0, self.cols - 2)
        i0 = np.clip(np.floor(fy).astype(np.int64), 0, self.rows - 2)
        tx, ty = fx - j0, fy - i0
        d = self.data
        v = np.zeros(np.broadcast(fx, fy).shape)
        # a node contributes only with a positive weight: at a node or on an edge, a missing neighbour is not used
        for wgt, node in (((1 - tx) * (1 - ty), d[i0, j0]), (tx * (1 - ty), d[i0, j0 + 1]),
                          ((1 - tx) * ty, d[i0 + 1, j0]), (tx * ty, d[i0 + 1, j0 + 1])):
            v = v + np.where(wgt > 0, wgt * np.where(wgt > 0, node, 0.0), 0.0) + np.where(
                (wgt > 0) & ~np.isfinite(node), np.nan, 0.0)
        if not np.isfinite(v).all():
            raise Tiles3DError("geoid: a grid node used for interpolation has no value")
        return v

    def ellipsoidal(self, orthometric_h, lon, lat) -> np.ndarray:
        """h = H + N: WGS 84 ellipsoidal height of an EGM2008 orthometric height at (lon, lat)."""
        h_orth = np.asarray(orthometric_h, dtype=np.float64)
        if not np.isfinite(h_orth).all():
            raise Tiles3DError("geoid: an orthometric height is not a finite number (noData must be resolved first)")
        return h_orth + self.undulation(lon, lat)


def load(geoid_dir: Path, verify: bool = True) -> Geoid:
    geoid_dir = Path(geoid_dir)
    try:
        meta = json.loads((geoid_dir / "egm2008.json").read_text())
        data = np.load(geoid_dir / "egm2008.npy", allow_pickle=False)
    except (OSError, ValueError) as exc:
        raise Tiles3DError(f"geoid model in {geoid_dir} is unreadable ({exc})") from None
    if meta.get("format") != FORMAT or meta.get("model") != MODEL:
        raise Tiles3DError(f"{geoid_dir}/egm2008.json: not a {FORMAT} {MODEL} grid")
    if data.dtype != np.float32 or data.ndim != 2 or data.shape != (meta.get("rows"), meta.get("cols")):
        raise Tiles3DError(f"{geoid_dir}/egm2008.npy: shape or type differs from its description")
    if data.shape[0] < 2 or data.shape[1] < 2:
        raise Tiles3DError(f"{geoid_dir}: a grid needs at least 2 x 2 nodes")
    if verify and array_sha256(data) != meta.get("sha256"):
        raise Tiles3DError(f"{geoid_dir}/egm2008.npy: SHA-256 differs from egm2008.json — not the recorded model")
    finite = np.isfinite(data)
    if finite.any() and (data[finite].min() < PLAUSIBLE_M[0] or data[finite].max() > PLAUSIBLE_M[1]):
        raise Tiles3DError(f"{geoid_dir}: values outside {PLAUSIBLE_M} m are not EGM2008 geoid heights")
    return Geoid(meta, data)


def write(geoid_dir: Path, data: np.ndarray, west_node: float, north_node: float, dx: float, dy: float,
          source: dict, resolution: str) -> dict:
    """Write a window (also used by tests for SYNTHETIC grids; `source` says what the values are)."""
    geoid_dir = Path(geoid_dir)
    geoid_dir.mkdir(parents=True, exist_ok=True)
    a = np.ascontiguousarray(data, dtype=np.float32)
    meta = {"format": FORMAT, "model": MODEL, "rows": int(a.shape[0]), "cols": int(a.shape[1]),
            "west_node": float(west_node), "north_node": float(north_node), "dx": float(dx), "dy": float(dy),
            "registration": "node (AREA_OR_POINT=Point): row 0 / column 0 is the node AT north_node / west_node",
            "units": "metre", "relation": RELATION, "source_crs": SOURCE_CRS, "target_crs": TARGET_CRS,
            "interpolation": INTERPOLATION, "resolution": resolution, "source": source, "sha256": array_sha256(a),
            "min_m": float(np.nanmin(a)), "max_m": float(np.nanmax(a))}
    np.save(geoid_dir / "egm2008.npy", a, allow_pickle=False)
    (geoid_dir / "egm2008.json").write_text(json.dumps(meta, indent=1, sort_keys=True) + "\n")
    return meta


def prepare(source_tif: Path, out_dir: Path, window=KENYA_WINDOW) -> dict:
    """Extract `window` (west, south, east, north; degrees, on 2.5′ nodes) of the PROJ-data EGM2008 grid into
    `out_dir`. The source must be the verified file (SHA-256 = PROJ CDN index). Uses GDAL's gdal_translate."""
    source_tif = Path(source_tif)
    sha = hashlib.sha256(source_tif.read_bytes()).hexdigest()
    if sha != SOURCE_SHA256:
        raise Tiles3DError(f"{source_tif}: SHA-256 {sha} is not that of {SOURCE_FILE} ({SOURCE_SHA256})")
    translate, info_tool = shutil.which("gdal_translate"), shutil.which("gdalinfo")
    if not translate or not info_tool:
        raise Tiles3DError("gdal_translate and gdalinfo (GDAL) are needed to read the GeoTIFF source")
    w, s, e, n = window
    nodes = [v / STEP_DEG for v in (w, s, e, n)]
    if any(abs(v - round(v)) > 1e-9 for v in nodes) or not (w < e and s < n):
        raise Tiles3DError(f"window {window} is not on 2.5′ nodes, or empty")
    col0, row0 = round((w + 180.0) / STEP_DEG), round((90.0 - n) / STEP_DEG)
    cols, rows = round((e - w) / STEP_DEG) + 1, round((n - s) / STEP_DEG) + 1
    with tempfile.TemporaryDirectory() as tmp:
        raw = Path(tmp) / "w.f32"
        subprocess.run([translate, "-q", "-srcwin", str(col0), str(row0), str(cols), str(rows), "-of", "ENVI",  # nosec B603  # argument list, no shell: gdal_translate resolved by shutil.which; integers computed here, the source file verified by SHA-256 above, a temporary output path
                        "-ot", "Float32", str(source_tif), str(raw)], check=True)
        info = subprocess.run([info_tool, str(raw)], check=True, capture_output=True, text=True).stdout  # nosec B603  # argument list, no shell: gdalinfo resolved by shutil.which on the temporary file just written
        a = np.fromfile(raw, dtype="<f4").reshape(rows, cols)
    origin = next(line for line in info.splitlines() if line.startswith("Origin = "))
    ox, oy = (float(v) for v in origin.split("(")[1].rstrip(")").split(","))
    if abs(ox + STEP_DEG / 2 - w) > 1e-9 or abs(oy - STEP_DEG / 2 - n) > 1e-9:
        raise Tiles3DError(f"the extracted window starts at {origin}, not at the node ({w}, {n})")
    source = {"file": SOURCE_FILE, "sha256": SOURCE_SHA256, "url": SOURCE_URL,
              "producer": "NGA EGM2008, gridded by GeographicLib, packaged by PROJ-data (us_nga)",
              "licence": "Public Domain (PROJ-data us_nga/us_nga_README.txt)",
              "window_pixels": {"col0": col0, "row0": row0, "cols": cols, "rows": rows}}
    return write(out_dir, a, w, n, STEP_DEG, STEP_DEG, source, "2.5 arc-minute")


def nodes_for_test(lon: float, lat: float, half: int = 1):
    """(west_node, north_node) of a (2·half+2)-node square window around a point — for building test fixtures."""
    j = math.floor((lon + 180.0) / STEP_DEG) - half
    i = math.floor((90.0 - lat) / STEP_DEG) - half
    return -180.0 + j * STEP_DEG, 90.0 - i * STEP_DEG
