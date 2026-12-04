"""The M6 terrain in WGS 84 ellipsoidal heights (`pe-m6-terrain/2`): every Terrarium tile of a verified orthometric
terrain output (`pe-m6-terrain/1`) converted pixel by pixel, h = H + N, with N (geoid.py) evaluated at each pixel's
own centre — never one value for a tile, a county or the scene.

Why a conversion and not a regeneration: the program that resampled GLO-30 into `terrain-v1` was never committed and
is not recoverable (14 §12.2); its output is verified against the GLO-30 inputs' hashes by `terrain-verify`. Keeping
its resampling exactly and adding only N changes nothing but the vertical reference. Pixel centres: a tile of zoom z
at (x, y) has pixel (row i, column j) centred at mercator (x + (j + ½)/256, y + (i + ½)/256) / 2^z — the position
GDAL's warper sampled. N varies by at most ~0.08 m/km here, i.e. < 0.01 m across one zoom-12 pixel: neighbouring tiles
meet without a step.

What is kept: the source tiles are not touched; the output lists, per tile, the source tile's SHA-256; the county
elevation grids (`elevation/`) are copied unchanged — they are the ORTHOMETRIC source values the tile builder samples
(it adds N itself, per building). The output's manifest states both references.
"""
from __future__ import annotations

import hashlib
import json
import math
import shutil
from pathlib import Path

import numpy as np

from . import ORTHOMETRIC_DATUM, Tiles3DError, durable, geoid, png, terrain
from .terrain import ELLIPSOIDAL_DATUM, SOURCE_FORMAT

FORMAT = terrain.TERRAIN_FORMAT
TILE = 256


def pixel_centres(z: int, x: int, y: int, size: int = TILE):
    """(lon°, lat°) arrays (size, size) of the pixel centres of an XYZ Web Mercator tile."""
    n = 2 ** z
    f = (np.arange(size) + 0.5) / size
    lon = (x + f) / n * 360.0 - 180.0
    lat = np.degrees(np.arctan(np.sinh(np.pi * (1.0 - 2.0 * (y + f) / n))))
    return np.broadcast_to(lon[None, :], (size, size)), np.broadcast_to(lat[:, None], (size, size))


def convert_tile(data: bytes, z: int, x: int, y: int, model: geoid.Geoid):
    """Orthometric Terrarium PNG -> (ellipsoidal Terrarium PNG, N statistics)."""
    img = png.decode_rgb(data)
    if img.shape != (TILE, TILE, 3):
        raise Tiles3DError(f"terrain tile {z}/{x}/{y} is not {TILE} x {TILE}")
    h_orth = png.terrarium_decode(img)
    lon, lat = pixel_centres(z, x, y)
    n = model.undulation(lon, lat)
    out = png.encode_rgb(png.terrarium_encode(h_orth + n))
    return out, (float(n.min()), float(n.max()))


def convert(src: Path, out: Path, geoid_dir: Path, inputs_dir: Path | None = None, log=print) -> dict:
    """Write the ellipsoidal terrain output `out` (a NEW directory) from the verified orthometric output `src`."""
    src, out = Path(src), Path(out)
    if out.exists() and any(out.iterdir()):
        raise Tiles3DError(f"{out} is not empty: an existing output is never overwritten — use a new directory")
    summary, findings = terrain.verify(src, inputs_dir, log=lambda *_: None)
    if findings:
        raise Tiles3DError(f"{src}: the source terrain does not verify ({len(findings)} finding(s), e.g. {findings[0]})")
    manifest = json.loads((src / "terrain-manifest.json").read_text())
    # converted exactly once: the source must be the orthometric format and say so
    if manifest.get("format") != SOURCE_FORMAT or manifest.get("vertical_datum") != ORTHOMETRIC_DATUM:
        raise Tiles3DError(f"{src}: terrain {manifest.get('format')!r} / {manifest.get('vertical_datum')!r} is not "
                           f"{SOURCE_FORMAT} in {ORTHOMETRIC_DATUM!r}; only orthometric terrain is converted")
    model = geoid.load(Path(geoid_dir))
    listing = json.loads((src / "terrain-tiles.json").read_text())
    out.mkdir(parents=True, exist_ok=True)
    new_list, n_lo, n_hi, total = [], math.inf, -math.inf, 0
    for k, t in enumerate(listing):
        rel = f"terrain/{t['z']}/{t['x']}/{t['y']}.png"
        data = (src / rel).read_bytes()
        conv, (lo, hi) = convert_tile(data, int(t["z"]), int(t["x"]), int(t["y"]), model)
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        sha = durable.publish(out / rel, conv)
        new_list.append({"z": t["z"], "x": t["x"], "y": t["y"], "bytes": len(conv), "sha256": sha,
                         "source_sha256": t["sha256"], "geoid_undulation_m": [round(lo, 3), round(hi, 3)]})
        n_lo, n_hi, total = min(n_lo, lo), max(n_hi, hi), total + len(conv)
        if (k + 1) % 50 == 0:
            log(f"terrain: {k + 1} / {len(listing)} tiles")
    for f in sorted((src / "elevation").iterdir()):                   # orthometric source grids, unchanged
        (out / "elevation").mkdir(exist_ok=True)
        shutil.copyfile(f, out / "elevation" / f.name)
    durable.publish_json(out / "terrain-tiles.json", new_list)
    src_manifest_sha = durable.sha256_file(src / "terrain-manifest.json")
    m = dict(manifest)
    m.update(format=FORMAT, tiles=len(new_list), tiles_bytes=total,
             # the hash terrain.verify recomputes: of the list's CONTENT as read back from the file
             tile_list_sha256=hashlib.sha256(json.dumps(json.loads((out / "terrain-tiles.json").read_text()))
                                             .encode()).hexdigest(),
             vertical_datum=ELLIPSOIDAL_DATUM,
             vertical={"tiles": ELLIPSOIDAL_DATUM, "elevation_grids": ORTHOMETRIC_DATUM + " — the source values, "
                       "unchanged; the tile builder adds N per building", "relation": geoid.RELATION,
                       "applied_at": "the centre of every pixel", "geoid": model.provenance(),
                       "geoid_undulation_range_m": [round(n_lo, 3), round(n_hi, 3)],
                       "approved": "Project Owner, 2026-12-04 (14 §13)"},
             derived_from={"format": SOURCE_FORMAT, "terrain_manifest_sha256": src_manifest_sha,
                           "tile_list_sha256": manifest["tile_list_sha256"],
                           "rule": "each tile: decode Terrarium, add N at each pixel centre, re-encode (1/256 m); "
                                   "resampling of the source unchanged"})
    durable.publish_json(out / "terrain-manifest.json", m)
    log(f"terrain: {len(new_list)} tiles converted, N {n_lo:.2f} … {n_hi:.2f} m")
    return {"tiles": len(new_list), "bytes": total, "geoid_undulation_range_m": [n_lo, n_hi],
            "source_manifest_sha256": src_manifest_sha}
