"""Delivery of the M6 3D content to the web client: LoD1 building tiles (OGC 3D Tiles 1.1, twin/tiles3d) and the
terrain tiles (Terrarium PNG over the Copernicus GLO-30 DSM).

    GET /v1/3d                               what is available: tileset URL, terrain tile template, labels
    GET /v1/3d/tiles/{path}                  tileset.json, <county>/tileset.json, <county>/subtree-<path>.json,
                                             <county>/tiles/<tile>.glb
    GET /v1/3d/terrain/{z}/{x}/{y}.png       one terrain tile

Access. Every route needs the same Weespas session as the rest of /v1 (auth.authenticate): the tiles are derived
from Google, Microsoft and OpenStreetMap footprints whose distribution is NOT cleared (owner decision D-4), so there
is no anonymous or public route, no bulk download and no listing. Like every response of this API they are
`Cache-Control: no-store` (app.py): a browser keeps no copy of them; the client holds tiles in memory for the session.
A production instance refuses to start with an output whose manifest says its distribution is not cleared, or whose
identities are test identities (config.py TWIN_TILES3D_ROOT): serving them there is an owner decision, not a setting.

Files. Only a file NAMED IN THE MANIFEST is ever opened: the request path is looked up in an index built from
tileset-manifest.json / terrain-tiles.json at start-up, never joined to a directory, so there is no path to traverse.
The manifest's SHA-256 of each file is its ETag. Tiles and tilesets are sent gzip-compressed to a client that accepts
it (the files on disk stay as built and validated).

Delivery for the LC link (05 P-07; 14 §14). Two things shorten a first view without changing a stored byte:
the scene description carries the root tileset (one round trip less before the first tile request), and a client
that names `model/vnd.pe-m6-glb-delta1` in Accept is sent a tile in its wire form (twin/tiles3d/wire.py: the same
bytes with the mesh arrays stored as differences — about 40 % less to transfer, decoded exactly by the client). Any
other client — CesiumJS, a glTF reader — is sent the GLB itself, as before.
"""
from __future__ import annotations

import gzip
import json
import re
import threading
from collections import OrderedDict
from pathlib import Path

from fastapi import Depends, Request
from fastapi.responses import FileResponse, Response

from PE.twin.db import ConfigurationError

from PE.twin.tiles3d import FORMAT as TILE_FORMAT
from PE.twin.tiles3d import Tiles3DError, wire
from PE.twin.tiles3d.terrain import TERRAIN_FORMAT

from .auth import Principal, authenticate
from .errors import ApiError

_NOT_CLEARED = "internal_engineering_only"


class _Index:
    """request path -> (file, media type, etag)"""
    def __init__(self):
        self.files: dict[str, tuple[Path, str, str]] = {}
        self.info: dict = {"available": False}


def _load_tiles(root: str, production: bool) -> _Index:
    idx = _Index()
    if not root:
        return idx
    base = Path(root)
    try:
        m = json.loads((base / "tileset-manifest.json").read_text())
        if m.get("format") != TILE_FORMAT:
            # an output of another format version carries other metadata (e.g. /1 wrote an unknown surface elevation
            # as 0): it is not served as if it were the current one
            raise ConfigurationError(f"TWIN_TILES3D_ROOT names an output of format {m.get('format')!r}; this API "
                                     f"serves {TILE_FORMAT!r} — rebuild it with the current builder")
        scope = m["identity"]["scope"]
        distribution = str(m.get("distribution", ""))
        if production and (distribution.startswith(_NOT_CLEARED) or scope == "test"):
            raise ConfigurationError(
                "TWIN_TILES3D_ROOT names an M6 output that a production instance may not serve: "
                + ("its identities are TEST identities" if scope == "test" else
                   "its manifest says the distribution of the source footprints is not cleared (owner decision D-4)"))
        idx.files["tileset.json"] = (base / "tileset.json", "application/json", m["tileset_sha256"])
        # the root tileset (a few kB: one external tileset per county) travels with the scene description
        root_document = json.loads((base / "tileset.json").read_text())
        counties = {}
        for county, cm in sorted(m["counties"].items()):
            if not cm["tiles"]:
                continue
            counties[county] = {"buildings": cm["buildings"], "tiles": len(cm["tiles"])}
            idx.files[f"{county}/tileset.json"] = (base / county / "tileset.json", "application/json",
                                                   cm["tileset_sha256"])
            for ts in cm.get("tilesets", []):                # the county tree's external subtree tilesets
                idx.files[f"{county}/{ts['uri']}"] = (base / county / ts["uri"], "application/json", ts["sha256"])
            for t in cm["tiles"]:
                idx.files[f"{county}/{t['uri']}"] = (base / county / t["uri"], "model/gltf-binary", t["sha256"])
        idx.info = {"available": True, "tileset": "/v1/3d/tiles/tileset.json", "tileset_document": root_document,
                    "format": m["format"],
                    "standard": m.get("standard"), "lod": m.get("lod"),
                    "processing_run_id": m["input"]["processing_run_id"], "identity_scope": scope,
                    "distribution": distribution, "counties": counties, "buildings": m["totals"]["buildings"],
                    "height": {"nominal_height_m": m["height"]["nominal_height_m"],
                               "nominal_is": m["height"]["nominal_is"]},
                    "skirt_m": m["parameters"]["skirt_m"],
                    "elevation": {"no_data": m["elevation"]["no_data"],
                                  "buildings_without_surface_elevation":
                                      m["elevation"]["buildings_without_surface_elevation"],
                                  "vertical_reference": m["terrain"]["vertical_reference"]},
                    # 14 §13: scene heights are ellipsoidal (h = H + N); the source elevations are orthometric
                    "vertical": {"scene_heights": m["vertical"]["scene_heights"],
                                 "source_heights": m["vertical"]["source_heights"],
                                 "relation": m["vertical"]["relation"],
                                 "geoid_model": m["vertical"]["geoid"]["model"],
                                 "geoid_sha256": m["vertical"]["geoid"]["sha256"]}}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ConfigurationError(f"TWIN_TILES3D_ROOT: unreadable M6 manifest ({type(exc).__name__}: {exc})") from None
    return idx


def _load_terrain(root: str) -> _Index:
    idx = _Index()
    if not root:
        return idx
    base = Path(root)
    try:
        m = json.loads((base / "terrain-manifest.json").read_text())
        if m.get("format") != TERRAIN_FORMAT:
            # orthometric terrain (pe-m6-terrain/1) under ellipsoidal buildings would put them 12 – 30 m apart
            raise ConfigurationError(f"TWIN_TERRAIN_ROOT names terrain of format {m.get('format')!r}; this API serves "
                                     f"{TERRAIN_FORMAT!r} (WGS 84 ellipsoidal heights) — convert it with "
                                     f"`python -m PE.twin.tiles3d terrain-ellipsoidal`")
        for t in json.loads((base / "terrain-tiles.json").read_text()):
            rel = f"{int(t['z'])}/{int(t['x'])}/{int(t['y'])}.png"
            idx.files[rel] = (base / "terrain" / rel, "image/png", t["sha256"])
        extents = [c["extent"] for c in m.get("counties", {}).values()]
        idx.info = {"available": True, "tiles": "/v1/3d/terrain/{z}/{x}/{y}.png", "tile_size": 256,
                    "encoding": "terrarium", "min_zoom": m["min_zoom"], "max_zoom": m["max_zoom"],
                    "tile_scheme": m.get("tile_scheme"), "surface": m.get("surface"),
                    "vertical_datum": m["vertical_datum"],
                    "geoid_sha256": m["vertical"]["geoid"]["sha256"],
                    "bounds": ([min(e[0] for e in extents), min(e[1] for e in extents), max(e[2] for e in extents),
                                max(e[3] for e in extents)] if extents else None),
                    "counties": {k: {"extent": c["extent"]} for k, c in sorted(m.get("counties", {}).items())}}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ConfigurationError(f"TWIN_TERRAIN_ROOT: unreadable terrain manifest ({type(exc).__name__}: {exc})") from None
    return idx


_TILE_PATH = re.compile(r"(?:tileset\.json|[a-z]{1,20}/tileset\.json|[a-z]{1,20}/subtree-r[0-3]{0,24}\.json"
                        r"|[a-z]{1,20}/tiles/r[0-3]{0,24}\.glb)\Z")


class _Compressed:
    """gzip bodies of tiles already asked for, least-recently-used within a byte budget. A building tile is ~1 kB
    per building and compresses to under a third: over the LC reference link (10 Mbps) that decides whether a dense
    view arrives in seconds (05 P-07). Compressing once per file, not once per request, keeps the API's CPU out of
    the measurement."""
    def __init__(self, budget_bytes: int = 256 * 1024 * 1024):
        self.budget, self.used = budget_bytes, 0
        self.items: "OrderedDict[str, bytes]" = OrderedDict()
        self.lock = threading.Lock()

    def get(self, etag: str, path: Path, wire_form: bool = False) -> "bytes | None":
        """The gzip body of the file — or, with `wire_form`, of its wire form (tiles3d/wire.py). None when a wire form
        was asked for and the file is not a tile that has one (the caller then sends the file as it is)."""
        key = etag + "|delta1" if wire_form else etag
        with self.lock:
            data = self.items.get(key)
            if data is not None:
                self.items.move_to_end(key)
                return data
        raw = path.read_bytes()                                                  # outside the lock: it takes a while
        if wire_form:
            try:
                data = gzip.compress(wire.encode(raw), compresslevel=6, mtime=0)
            except Tiles3DError:
                return None
        else:
            data = gzip.compress(raw, compresslevel=4, mtime=0)
        with self.lock:
            if key not in self.items:
                self.items[key] = data
                self.used += len(data)
                while self.used > self.budget and len(self.items) > 1:
                    _old, dropped = self.items.popitem(last=False)
                    self.used -= len(dropped)
        return data


_GZIP_MEDIA = ("model/gltf-binary", "application/json")      # PNG terrain tiles are compressed already
_GZIP_MIN_BYTES = 2048


def _accepts_gzip(request: Request) -> bool:
    for part in request.headers.get("accept-encoding", "").split(","):
        name, _, params = part.strip().partition(";")
        if name.strip().lower() in ("gzip", "*"):
            q = params.strip().lower().replace(" ", "")
            return not (q.startswith("q=0") and float(q[2:] or 0) == 0.0) if q.startswith("q=") else True
    return False


def _accepts_wire_form(request: Request) -> bool:
    """The client names the wire form of a tile in Accept (and has not refused it with q=0)."""
    for part in request.headers.get("accept", "").split(","):
        name, _, params = part.strip().partition(";")
        if name.strip().lower() == wire.MEDIA_TYPE:
            q = params.strip().lower().replace(" ", "")
            try:
                return float(q[2:]) > 0.0 if q.startswith("q=") else True
            except ValueError:
                return False
    return False


def _serve(idx: _Index, key: str, request: Request, what: str, compressed: "_Compressed | None" = None):
    entry = idx.files.get(key)
    if entry is None:
        raise ApiError(404, "not_found", f"No such {what}")
    path, media, etag = entry
    headers = {"ETag": f'"{etag}"', "Vary": "Accept-Encoding"}
    if request.headers.get("if-none-match", "").strip() in (f'"{etag}"', f'W/"{etag}"'):
        return Response(status_code=304, headers=headers)
    if not path.is_file():
        # listed in the manifest but gone from disk: the output was damaged after it was published
        raise ApiError(503, "content_unavailable", f"The {what} is listed but not present on this server")
    if compressed is not None and media in _GZIP_MEDIA and _accepts_gzip(request) and path.stat().st_size >= _GZIP_MIN_BYTES:
        if media == "model/gltf-binary" and _accepts_wire_form(request):
            # the same tile in its wire form (exactly reversible): another representation of the resource, hence the
            # weak validator and Vary: Accept. Only ever together with gzip — the form exists to compress better.
            body = compressed.get(etag, path, wire_form=True)
            if body is not None:
                return Response(body, media_type=wire.MEDIA_TYPE,
                                headers={"ETag": f'W/"{etag}"', "Vary": "Accept, Accept-Encoding", "Content-Encoding": "gzip"})
        # the same representation, compressed for the wire: a weak validator (RFC 9110 §8.8.1)
        return Response(compressed.get(etag, path), media_type=media,
                        headers={"ETag": f'W/"{etag}"', "Vary": "Accept-Encoding", "Content-Encoding": "gzip"})
    return FileResponse(path, media_type=media, headers=headers)


def register(app, settings, responses=None) -> None:
    tiles = _load_tiles(settings.tiles3d_root, settings.production)
    terrain = _load_terrain(settings.terrain_root)
    if (tiles.info.get("available") and terrain.info.get("available")
            and tiles.info["vertical"]["geoid_sha256"] != terrain.info["geoid_sha256"]):
        raise ConfigurationError("TWIN_TILES3D_ROOT and TWIN_TERRAIN_ROOT were converted with different geoid models: "
                                 "buildings and terrain would not meet")
    app.state.tiles3d, app.state.terrain = tiles, terrain
    compressed = _Compressed()

    @app.get("/v1/3d", tags=["3d"], responses=responses, summary="What 3D content this instance serves")
    def scene(p: Principal = Depends(authenticate)):
        return {"buildings": tiles.info, "terrain": terrain.info,
                "note": "Building heights are LoD1 prisms: a height stated by a source is unverified, and a building "
                        "without one is drawn at a nominal height and must be shown as 'height unknown'. The terrain "
                        "is a surface model (DSM), not bare earth."}

    @app.get("/v1/3d/tiles/{path:path}", tags=["3d"], responses=responses,
             summary="A tileset JSON or a GLB tile of the LoD1 building tiles")
    def tile(path: str, request: Request, p: Principal = Depends(authenticate)):
        if not tiles.info["available"] or not _TILE_PATH.match(path):
            raise ApiError(404, "not_found", "No such tile")
        return _serve(tiles, path, request, "tile", compressed)

    @app.get("/v1/3d/terrain/{z}/{x}/{y}.png", tags=["3d"], responses=responses, summary="A terrain tile (Terrarium PNG)")
    def terrain_tile(z: int, x: int, y: int, request: Request, p: Principal = Depends(authenticate)):
        if not terrain.info["available"] or not (0 <= z <= 22 and 0 <= x < 2 ** z and 0 <= y < 2 ** z):
            raise ApiError(404, "not_found", "No such terrain tile")
        return _serve(terrain, f"{z}/{x}/{y}.png", request, "terrain tile")
