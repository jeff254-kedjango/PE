"""Verification of the M6 terrain output (`pe-m6-terrain/2`, ellipsoidal; `/1`, orthometric, is the source of /2 — 14 §13): Terrarium PNG tiles (XYZ, EPSG:3857, 256 px) and the
per-county elevation grids, both resampled from the M3 Copernicus GLO-30 DSM. Read-only: terrain is reused, never
regenerated here.

Hashes in the terrain manifest are of two kinds, and a plain `sha256sum` only reproduces the first:
  * input files and PNG tiles      — SHA-256 of the file bytes;
  * `tile_list_sha256`             — SHA-256 of `json.dumps(<parsed terrain-tiles.json>)` (Python default separators),
                                     i.e. of the list's content, not of the file as written;
  * elevation grid `sha256`        — SHA-256 of the float32 array's bytes, not of the .npy file (elevation.py).
"""
from __future__ import annotations

import hashlib
import json
import struct
from pathlib import Path

from . import ORTHOMETRIC_DATUM, Tiles3DError, durable, elevation

TERRAIN_FORMAT = "pe-m6-terrain/2"            # tiles in WGS 84 ellipsoidal heights: what the scene serves
SOURCE_FORMAT = "pe-m6-terrain/1"             # tiles in EGM2008 orthometric heights: verified, converted, never served
ELLIPSOIDAL_DATUM = "WGS 84 ellipsoidal height (EPSG:4979), metres: h = H + N (EGM2008 geoid undulation per pixel)"
DATUM_OF = {TERRAIN_FORMAT: ELLIPSOIDAL_DATUM, SOURCE_FORMAT: ORTHOMETRIC_DATUM}
_PNG = b"\x89PNG\r\n\x1a\n"


def tile_bounds(z: int, x: int, y: int):
    """west, south, east, north (degrees) of an XYZ Web Mercator tile."""
    import math
    n = 2 ** z

    def lat(yy):
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * yy / n))))
    return x / n * 360 - 180, lat(y + 1), (x + 1) / n * 360 - 180, lat(y)


def verify(terrain_dir: Path, inputs_dir: Path | None = None, log=print):
    terrain_dir = Path(terrain_dir)
    f: list = []
    summary = {"format": None, "tiles": 0, "bytes": 0, "min_zoom": None, "max_zoom": None, "tile_scheme": None,
               "surface": None, "inputs_listed": 0, "inputs_verified": None, "grids": {}, "findings": 0}
    try:
        manifest = json.loads((terrain_dir / "terrain-manifest.json").read_text())
        listing = json.loads((terrain_dir / "terrain-tiles.json").read_text())
    except (OSError, ValueError) as exc:
        raise Tiles3DError(f"{terrain_dir}: terrain manifest or tile list unreadable ({exc})") from None
    summary.update(format=manifest.get("format"), min_zoom=manifest.get("min_zoom"), max_zoom=manifest.get("max_zoom"),
                   tile_scheme=manifest.get("tile_scheme"), surface=manifest.get("surface"),
                   inputs_listed=len(manifest.get("inputs", [])))
    if manifest.get("format") not in DATUM_OF:
        f.append(f"terrain-manifest.json: format {manifest.get('format')!r} is not {TERRAIN_FORMAT!r} (or its "
                 f"orthometric source {SOURCE_FORMAT!r})")
    elif manifest.get("vertical_datum") != DATUM_OF[manifest["format"]]:
        f.append(f"terrain-manifest.json: a {manifest['format']} output must state the vertical datum "
                 f"{DATUM_OF[manifest['format']]!r}, not {manifest.get('vertical_datum')!r}")
    summary["vertical_datum"] = manifest.get("vertical_datum")
    if "DSM" not in str(manifest.get("surface", "")) or "not bare earth" not in str(manifest.get("surface", "")):
        f.append("terrain-manifest.json: the surface is not declared as a DSM that is not bare earth")
    if hashlib.sha256(json.dumps(listing).encode()).hexdigest() != manifest.get("tile_list_sha256"):
        f.append("terrain-tiles.json: content hash differs from the manifest's tile_list_sha256")
    if len(listing) != manifest.get("tiles"):
        f.append(f"terrain-tiles.json lists {len(listing)} tiles, the manifest says {manifest.get('tiles')}")
    listed = set()
    for t in listing:
        rel = f"terrain/{t['z']}/{t['x']}/{t['y']}.png"
        listed.add(rel)
        if not (manifest.get("min_zoom") <= t["z"] <= manifest.get("max_zoom")):
            f.append(f"{rel}: zoom outside the manifest's range")
        path = terrain_dir / rel
        if not path.is_file():
            f.append(f"{rel}: missing")
            continue
        data = path.read_bytes()
        summary["tiles"] += 1
        summary["bytes"] += len(data)
        if len(data) != t["bytes"] or hashlib.sha256(data).hexdigest() != t["sha256"]:
            f.append(f"{rel}: size or SHA-256 differs from the tile list")
        elif data[:8] != _PNG or struct.unpack(">II", data[16:24]) != (256, 256):
            f.append(f"{rel}: not a 256 x 256 PNG")
    on_disk = {str(p.relative_to(terrain_dir)) for p in (terrain_dir / "terrain").rglob("*") if p.is_file()}
    for extra in sorted(on_disk - listed):
        f.append(f"{extra}: file is not in the tile list")
    # every county extent must be covered at the deepest zoom
    max_zoom = manifest.get("max_zoom")
    have = {(t["x"], t["y"]) for t in listing if t["z"] == max_zoom}
    for county, c in sorted(manifest.get("counties", {}).items()):
        try:
            grid = elevation.load_grid(terrain_dir / "elevation", county, verify=True)
            side = json.loads((terrain_dir / "elevation" / f"{county}.json").read_text())
            if side != c["grid"]:
                f.append(f"elevation/{county}.json differs from the grid recorded in the manifest")
            summary["grids"][county] = {"rows": grid.rows, "cols": grid.cols, "sha256": grid.meta["sha256"],
                                        "nan_cells": grid.meta.get("nan_cells"),
                                        "vertical_datum": grid.meta.get("vertical_datum")}
        except Tiles3DError as exc:
            f.append(f"elevation grid {county}: {exc}")
        w, s, e, n = c["extent"]
        missing = 0
        for (x, y) in _tiles_over(w, s, e, n, max_zoom):
            if (x, y) not in have:
                missing += 1
        if missing:
            f.append(f"{county}: {missing} zoom-{max_zoom} tile(s) over the county extent are absent")
    if inputs_dir is not None:
        ok = 0
        for i in manifest.get("inputs", []):
            p = Path(inputs_dir) / i["file"]
            if not p.is_file():
                f.append(f"input {i['file']}: missing in {inputs_dir}")
            elif p.stat().st_size != i["bytes"] or durable.sha256_file(p) != i["sha256"]:
                f.append(f"input {i['file']}: size or SHA-256 differs from the manifest")
            else:
                ok += 1
        summary["inputs_verified"] = ok
    summary["findings"] = len(f)
    return summary, f


def _tiles_over(w, s, e, n, z):
    import math

    def xy(lon, lat):
        k = 2 ** z
        x = int((lon + 180) / 360 * k)
        y = int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * k)
        return min(max(x, 0), k - 1), min(max(y, 0), k - 1)
    x0, y0 = xy(w, n)
    x1, y1 = xy(e, s)
    return [(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]
