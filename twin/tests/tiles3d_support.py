"""ARTIFICIAL helpers for the M6 tile tests: synthetic elevation grids and terrain, a naive mesher that reproduces the
historical winding defect, and tools to damage a COPY of a built output. Nothing here describes a real building."""
from __future__ import annotations

import hashlib
import json
import shutil
import struct
import zlib
from pathlib import Path

import numpy as np

from PE.twin.tiles3d import ORTHOMETRIC_DATUM, durable, earcut, elevation, geodesy, geoid, glb

from . import inventory_fixture as F

CELL = 1.0 / 3600.0


def write_grids(directory: Path, boxes: dict | None = None, margin: float = 0.01, flat_m: float | None = None) -> Path:
    """A `pe-m6-elevation-grid/1` grid per fixture county: a tilted plane (so base elevations differ), no NaN —
    or, with `flat_m`, a level surface at that elevation (what write_terrain's constant tiles encode)."""
    directory.mkdir(parents=True, exist_ok=True)
    for county, (w, s, e, n) in (boxes or F.COUNTY_BOX).items():
        w, s, e, n = w - margin, s - margin, e + margin, n + margin
        cols, rows = int(round((e - w) / CELL)) + 1, int(round((n - s) / CELL)) + 1
        jj, ii = np.meshgrid(np.arange(cols), np.arange(rows))
        data = ((1500.0 + 0.5 * jj + 0.25 * ii) if flat_m is None else np.full(jj.shape, flat_m)).astype(np.float32)
        np.save(directory / f"{county}.npy", data)
        meta = {"format": elevation.GRID_FORMAT, "county": county, "crs": "EPSG:4326", "west": w - CELL / 2,
                "north": n + CELL / 2, "dx": CELL, "dy": CELL, "rows": rows, "cols": cols, "nan_cells": 0,
                "min_m": float(data.min()), "max_m": float(data.max()), "sha256": elevation.array_sha256(data),
                "source": "ARTIFICIAL test grid", "surface": "ARTIFICIAL plane standing in for a DSM — a digital "
                "SURFACE model, not bare earth", "vertical_datum": ORTHOMETRIC_DATUM}
        (directory / f"{county}.json").write_text(json.dumps(meta))
    return directory


# The SYNTHETIC geoid of the tests: a tilted plane through −16 m at Nairobi with the gradients of the real EGM2008
# over Kenya (a few metres per degree), so that N differs from building to building and from pixel to pixel.
GEOID_BOX = (36.0, -4.5, 40.0, 0.0)


def synthetic_n(lon, lat):
    return -16.0 + 2.5 * (np.asarray(lon, dtype=np.float64) - 36.8) - 3.5 * (np.asarray(lat, dtype=np.float64) + 1.3)


def write_geoid(directory: Path, box=GEOID_BOX, n=synthetic_n) -> Path:
    """A `pe-m6-geoid-grid/1` window on 2.5′ nodes whose values are `n(lon, lat)` — SYNTHETIC, labelled as such."""
    w, s, e, nn = box
    step = geoid.STEP_DEG
    cols, rows = int(round((e - w) / step)) + 1, int(round((nn - s) / step)) + 1
    lon = w + np.arange(cols) * step
    lat = nn - np.arange(rows) * step
    data = n(lon[None, :], lat[:, None])
    geoid.write(directory, data, w, nn, step, step,
                {"file": "SYNTHETIC", "sha256": "0" * 64, "url": "none", "licence": "test data",
                 "producer": "twin/tests/tiles3d_support.write_geoid: a plane, NOT EGM2008"}, "2.5 arc-minute (synthetic)")
    return directory


def edit_grid(directory: Path, county: str, change) -> None:
    """Change a written grid in place — `change(data, lon_of_columns, lat_of_rows)` — and re-record its hash, so that
    it is a consistent grid again (with holes, zeros, …)."""
    meta = json.loads((directory / f"{county}.json").read_text())
    data = np.load(directory / f"{county}.npy")
    lon = meta["west"] + (np.arange(data.shape[1]) + 0.5) * meta["dx"]
    lat = meta["north"] - (np.arange(data.shape[0]) + 0.5) * meta["dy"]
    change(data, lon, lat)
    np.save(directory / f"{county}.npy", data)
    meta.update(sha256=elevation.array_sha256(data), nan_cells=int(np.isnan(data).sum()),
                min_m=float(np.nanmin(data)) if np.isfinite(data).any() else None,
                max_m=float(np.nanmax(data)) if np.isfinite(data).any() else None)
    (directory / f"{county}.json").write_text(json.dumps(meta))


def terrarium_rgb(elevation_m: float) -> tuple[int, int, int]:
    """Terrarium encoding: elevation = R * 256 + G + B / 256 - 32768."""
    v = elevation_m + 32768.0
    return int(v // 256), int(v % 256), int(round((v % 1) * 256)) % 256


def _png(width=256, height=256, rgb=(128, 0, 0)) -> bytes:
    def chunk(kind, data):
        c = struct.pack(">I", len(data)) + kind + data
        return c + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def write_terrain(directory: Path, county: str = "nairobi", zoom: int = 15, elevation_m: float = 0.0,
                  geoid_dir: Path | None = None) -> Path:
    """A miniature terrain output: one county grid and the tiles of one zoom level over its extent, every tile a level
    surface at `elevation_m` (orthometric). Without `geoid_dir`: the ORTHOMETRIC source format (`pe-m6-terrain/1`)
    in `directory`. With it: that source is written beside `directory` (`<name>-orthometric`) and converted by the
    real converter into the served, ELLIPSOIDAL format (`pe-m6-terrain/2`) in `directory`."""
    from PE.twin.tiles3d import terrain, terrain_datum
    if geoid_dir is not None:
        src = write_terrain(directory.with_name(directory.name + "-orthometric"), county, zoom, elevation_m)
        terrain_datum.convert(src, directory, geoid_dir, log=lambda *_: None)
        return directory
    write_grids(directory / "elevation", {county: F.COUNTY_BOX[county]}, margin=0.0, flat_m=elevation_m)
    w, s, e, n = F.COUNTY_BOX[county]
    listing = []
    for (x, y) in terrain._tiles_over(w, s, e, n, zoom):
        p = directory / "terrain" / str(zoom) / str(x) / f"{y}.png"
        p.parent.mkdir(parents=True, exist_ok=True)
        data = _png(rgb=terrarium_rgb(elevation_m))
        p.write_bytes(data)
        listing.append({"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "x": x, "y": y, "z": zoom})
    (directory / "terrain-tiles.json").write_text(json.dumps(listing))
    manifest = {"format": terrain.SOURCE_FORMAT, "vertical_datum": ORTHOMETRIC_DATUM, "tiles": len(listing),
                "min_zoom": zoom, "max_zoom": zoom,
                "tile_scheme": "XYZ, EPSG:3857, 256 px", "encoding": "terrarium", "inputs": [],
                "surface": "ARTIFICIAL stand-in for a DSM — a digital SURFACE model, not bare earth",
                "tile_list_sha256": hashlib.sha256(json.dumps(listing).encode()).hexdigest(),
                "counties": {county: {"extent": [w, s, e, n],
                                      "grid": json.loads((directory / "elevation" / f"{county}.json").read_text())}}}
    (directory / "terrain-manifest.json").write_text(json.dumps(manifest))
    return directory


def local_to_lonlat(origin, east, north):
    """Geodetic position of a point `east`, `north` metres from `origin` in its tangent frame, on the ellipsoid."""
    m = geodesy.enu_to_ecef_matrix(origin[0], origin[1], 0.0)
    lon, lat, _h = geodesy.ecef_to_geodetic((m @ np.array([east, north, 0.0, 1.0]))[:3])
    return float(lon[0]), float(lat[0])


def ring_at(origin, points):
    """A closed lon/lat ring from metre offsets [(east, north), …] around `origin`."""
    pts = [local_to_lonlat(origin, x, y) for x, y in points]
    return np.array(pts + [pts[0]], dtype=np.float64)


def naive_roof(ring_lonlat, origin, z_top: float):
    """What a builder does that triangulates the raw ring in float64 and then just casts to float32 — no cleaning,
    no check on the stored values. Returns (positions f32, indices) of the roof in glTF axes."""
    lonlat = np.asarray(ring_lonlat)[:-1]
    e, n, u = geodesy.enu_axes(origin[0], origin[1])
    rot = np.stack([e, n, u])
    p = (geodesy.geodetic_to_ecef(lonlat[:, 0], lonlat[:, 1], z_top) - geodesy.geodetic_to_ecef(*origin)) @ rot.T
    tris = earcut.triangulate(p[:, 0].tolist(), p[:, 1].tolist(), list(range(len(p))))
    positions = np.stack([p[:, 0], p[:, 2], -p[:, 1]], axis=1).astype(np.float32)
    return positions, np.asarray(tris, dtype=np.uint32).reshape(-1, 3)


def copy_output(src: Path, dst: Path) -> Path:
    shutil.copytree(src, dst)
    return dst


def rewrite_tile(out: Path, county: str, uri: str, change, fix_manifest: bool = True) -> None:
    """Re-encode one tile of a COPY of an output after `change(arrays: dict, table: dict, extras: dict)` edited
    it, and (by default) update the manifest's size/hash/counts so that only the content itself is wrong."""
    path = out / county / uri
    t = glb.decode(path.read_bytes())
    arrays = {"positions": np.array(t.positions), "feature_ids": np.array(t.feature_ids), "indices": np.array(t.indices)}
    table = {k: (list(v) if isinstance(v, list) else np.array(v)) for k, v in t.table.items()}
    extras = {k: v for k, v in t.extras.items() if k != "format"}
    change(arrays, table, extras)
    data = glb.encode(arrays["positions"], arrays["feature_ids"], arrays["indices"], table, extras)
    path.write_bytes(data)
    if fix_manifest:
        mp = out / "tileset-manifest.json"
        m = json.loads(mp.read_text())
        for rec in m["counties"][county]["tiles"]:
            if rec["uri"] == uri:
                m["totals"]["bytes"] += len(data) - rec["bytes"]
                m["counties"][county]["bytes"] += len(data) - rec["bytes"]
                rec.update(bytes=len(data), sha256=hashlib.sha256(data).hexdigest(),
                           vertices=len(arrays["positions"]), triangles=len(arrays["indices"]))
        mp.write_text(json.dumps(m))


def manifest(out: Path) -> dict:
    return json.loads((out / "tileset-manifest.json").read_text())


def all_tiles(out: Path, leaves_only: bool = False):
    """(county, record, decoded tile) for every tile of an output. Format /3: the LEAF tiles hold every building
    exactly once; an inner tile repeats the largest buildings of its subtree (`leaves_only` leaves those out)."""
    m = manifest(out)
    for county, cm in sorted(m["counties"].items()):
        for rec in cm["tiles"]:
            if leaves_only and not rec["leaf"]:
                continue
            yield county, rec, glb.decode((out / county / rec["uri"]).read_bytes())


def table_rows(out: Path) -> dict:
    """candidate_id -> dict of its property-table values, over the whole output."""
    rows = {}
    for county, rec, t in all_tiles(out, leaves_only=True):
        refs = t.refs()
        for k in range(t.count):
            row = {name: (col[k] if isinstance(col, list) else col[k].item()) for name, col in t.table.items()}
            row["county"] = county
            row["tile"] = rec["uri"]
            row["building_ref"] = refs[k]            # what selection resolves, whether or not the tile stores the column
            assert row["candidate_id"] not in rows, "a building is in two leaf tiles"
            rows[row["candidate_id"]] = row
    return rows


def sha(path: Path) -> str:
    return durable.sha256_file(path)
