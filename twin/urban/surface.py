"""M11 — the M6 terrain as a SURFACE model (read-only): elevation of the displayed surface at a point.

The M6 terrain output (`pe-m6-terrain/2`, twin/tiles3d/terrain.py) is resampled from the Copernicus GLO-30 DSM — a
digital SURFACE model (buildings and vegetation included), not bare earth. What it is good for, it is used for here:
the elevation of the surface at a point (`surface_kind: dsm_not_dtm`) and the surface the 3D scene draws. Two values
are given, both read from files the manifest lists, both verified:

  * `dsm_elevation_m`  — bilinear in the county elevation grid (1 arc-second, EGM2008 ORTHOMETRIC metres, the source
                         values unchanged; twin/tiles3d/elevation.py, content hash checked against the manifest);
  * `scene_surface_h_m` — the Terrarium tile pixel containing the point at the deepest zoom (WGS 84 ELLIPSOIDAL metres,
                         h = H + N, 1/256 m encoding; twin/tiles3d/png.py), the tile's SHA-256 checked against the
                         terrain tile list. A tile pixel is coarser than the grid (≈ 38 m at zoom 12 near the equator).

It is never used as a ground elevation: methods that need bare earth (shadow / sunlight receivers and building bases)
keep the flat-ground assumption and its downgrade (contract.terrain_gate). Without a terrain output, or outside its
coverage, the answer is `unavailable` — never 0 m.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections import OrderedDict
from pathlib import Path
from typing import Optional

import numpy as np

from PE.twin.tiles3d import Tiles3DError, elevation, png
from PE.twin.tiles3d.terrain import TERRAIN_FORMAT

from . import contract as C


class SurfaceError(Exception):
    pass


class Surface:
    def __init__(self, root):
        self.root = Path(root)
        try:
            raw = (self.root / "terrain-manifest.json").read_bytes()
            m = json.loads(raw)
            listing = json.loads((self.root / "terrain-tiles.json").read_text())
        except (OSError, ValueError) as exc:
            raise SurfaceError(f"no readable terrain manifest / tile list ({type(exc).__name__})") from None
        if m.get("format") != TERRAIN_FORMAT:
            raise SurfaceError(f"terrain of format {m.get('format')!r}, not {TERRAIN_FORMAT!r}")
        surface = str(m.get("surface", ""))
        if "DSM" not in surface or "not bare earth" not in surface:
            raise SurfaceError("the terrain manifest does not declare a DSM that is not bare earth")
        if hashlib.sha256(json.dumps(listing).encode()).hexdigest() != m.get("tile_list_sha256"):
            raise SurfaceError("terrain-tiles.json differs from the manifest's tile_list_sha256")
        self.manifest, self.manifest_sha256 = m, hashlib.sha256(raw).hexdigest()
        self.max_zoom = int(m["max_zoom"])
        self.listing = {(int(t["z"]), int(t["x"]), int(t["y"])): t for t in listing}
        self._grids: dict = {}
        self._tiles: "OrderedDict" = OrderedDict()

    def provenance(self) -> dict:
        m = self.manifest
        return {"terrain_format": m.get("format"), "terrain_manifest_sha256": self.manifest_sha256,
                "surface": m.get("surface"), "vertical_datum_tiles": m.get("vertical_datum"),
                "vertical_datum_grid": "EGM2008 orthometric height, metres (as delivered)",
                "geoid_sha256": (m.get("vertical") or {}).get("geoid", {}).get("sha256"),
                "distribution": m.get("distribution"), "surface_kind": C.DSM_NOT_DTM}

    def _county(self, lon: float, lat: float) -> Optional[str]:
        for county, c in sorted(self.manifest.get("counties", {}).items()):
            w, s, e, n = c["extent"]
            if w <= lon <= e and s <= lat <= n:
                return county
        return None

    def _grid(self, county: str):
        g = self._grids.get(county)
        if g is None:
            try:
                g = elevation.load_grid(self.root / "elevation", county, verify=True)
            except Tiles3DError as exc:
                raise SurfaceError(str(exc)) from None
            want = self.manifest["counties"][county]["grid"]["sha256"]
            if g.meta["sha256"] != want:
                raise SurfaceError(f"elevation grid {county} is not the grid the terrain manifest records")
            self._grids[county] = g
        return g

    def _tile_pixel(self, lon: float, lat: float) -> Optional[tuple]:
        z = self.max_zoom
        k = 2 ** z
        fx = (lon + 180.0) / 360.0 * k
        fy = (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * k
        x, y = int(math.floor(fx)), int(math.floor(fy))
        rec = self.listing.get((z, x, y))
        if rec is None:
            return None
        img = self._tiles.get((z, x, y))
        if img is None:
            data = (self.root / "terrain" / str(z) / str(x) / f"{y}.png").read_bytes()
            if len(data) != rec["bytes"] or hashlib.sha256(data).hexdigest() != rec["sha256"]:
                raise SurfaceError(f"terrain tile {z}/{x}/{y} differs from the tile list — refused")
            img = png.terrarium_decode(png.decode_rgb(data))
            self._tiles[(z, x, y)] = img
            while len(self._tiles) > 16:
                self._tiles.popitem(last=False)
        else:
            self._tiles.move_to_end((z, x, y))
        h, w = img.shape
        px = min(int((fx - x) * w), w - 1)
        py = min(int((fy - y) * h), h - 1)
        return f"{z}/{x}/{y}", px, py, float(img[py, px])

    def sample(self, lon: float, lat: float) -> dict:
        county = self._county(lon, lat)
        base = {"point": {"lon": lon, "lat": lat}, "surface_kind": C.DSM_NOT_DTM, "dsm_elevation_m": None,
                "scene_surface_h_m": None, "used_as_ground": False}
        lims = ["a surface model: roofs and canopy are included where they stand — not bare earth",
                "no local reference measurements: vertical accuracy not assessed here"]
        method = C.method(C.SURFACE_METHOD)
        if county is None:
            return {**base, **C.envelope(C.UNAVAILABLE, ["the point lies outside the terrain output's coverage: no "
                                                         "surface elevation (unavailable, never 0 m)"],
                                         method=method, limitations=lims, surface=self.provenance())}
        g = self._grid(county)
        val, ok = g.sample(np.array([lon]), np.array([lat]))
        if not bool(ok[0]):
            return {**base, "county": county, **C.envelope(
                C.UNAVAILABLE, ["the elevation grid holds no surface value at this point (noData): unknown, never 0 m"],
                method=method, limitations=lims, surface=self.provenance())}
        pix = self._tile_pixel(lon, lat)
        out = {**base, "county": county, "dsm_elevation_m": round(float(val[0]), 2),
               "dsm_vertical_datum": "EGM2008 orthometric height (m)", "grid_sha256": g.meta["sha256"],
               "grid_resolution": "1 arc-second (≈ 31 m)"}
        if pix is not None:
            out.update(scene_surface_h_m=round(pix[3], 2), scene_vertical_datum="WGS 84 ellipsoidal height (m), h = H + N",
                       terrain_tile=pix[0], tile_pixel=[pix[1], pix[2]])
        inputs = [{"role": "surface model", "source": g.meta.get("source"), "surface": g.meta.get("surface"),
                   "sha256": g.meta["sha256"]}]
        return {**out, **C.envelope(C.INDICATIVE, list(C.SURFACE_REASONS), inputs=inputs, method=method,
                                    limitations=lims, surface=self.provenance())}
