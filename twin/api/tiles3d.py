"""Delivery of the M6 3D content to the web client: LoD1 building tiles (OGC 3D Tiles 1.1, twin/tiles3d) and the
terrain tiles (Terrarium PNG over the Copernicus GLO-30 DSM).

    GET /v1/3d                               what is available: tileset URL, terrain tile template, labels
    GET /v1/3d/tiles/{path}                  tileset.json, <county>/tileset.json, <county>/tiles/<tile>.glb
    GET /v1/3d/terrain/{z}/{x}/{y}.png       one terrain tile

Access. Every route needs the same Weespas session as the rest of /v1 (auth.authenticate): the tiles are derived
from Google, Microsoft and OpenStreetMap footprints whose distribution is NOT cleared (owner decision D-4), so there
is no anonymous or public route, no bulk download and no listing. Like every response of this API they are
`Cache-Control: no-store` (app.py): a browser keeps no copy of them; the client holds tiles in memory for the session.
A production instance refuses to start with an output whose manifest says its distribution is not cleared, or whose
identities are test identities (config.py TWIN_TILES3D_ROOT): serving them there is an owner decision, not a setting.

Files. Only a file NAMED IN THE MANIFEST is ever opened: the request path is looked up in an index built from
tileset-manifest.json / terrain-tiles.json at start-up, never joined to a directory, so there is no path to traverse.
The manifest's SHA-256 of each file is its ETag.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from fastapi import Depends, Request
from fastapi.responses import FileResponse, Response

from PE.twin.db import ConfigurationError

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
        scope = m["identity"]["scope"]
        distribution = str(m.get("distribution", ""))
        if production and (distribution.startswith(_NOT_CLEARED) or scope == "test"):
            raise ConfigurationError(
                "TWIN_TILES3D_ROOT names an M6 output that a production instance may not serve: "
                + ("its identities are TEST identities" if scope == "test" else
                   "its manifest says the distribution of the source footprints is not cleared (owner decision D-4)"))
        idx.files["tileset.json"] = (base / "tileset.json", "application/json", m["tileset_sha256"])
        counties = {}
        for county, cm in sorted(m["counties"].items()):
            if not cm["tiles"]:
                continue
            counties[county] = {"buildings": cm["buildings"], "tiles": len(cm["tiles"])}
            idx.files[f"{county}/tileset.json"] = (base / county / "tileset.json", "application/json",
                                                   cm["tileset_sha256"])
            for t in cm["tiles"]:
                idx.files[f"{county}/{t['uri']}"] = (base / county / t["uri"], "model/gltf-binary", t["sha256"])
        idx.info = {"available": True, "tileset": "/v1/3d/tiles/tileset.json", "format": m["format"],
                    "standard": m.get("standard"), "lod": m.get("lod"),
                    "processing_run_id": m["input"]["processing_run_id"], "identity_scope": scope,
                    "distribution": distribution, "counties": counties, "buildings": m["totals"]["buildings"],
                    "height": {"nominal_height_m": m["height"]["nominal_height_m"],
                               "nominal_is": m["height"]["nominal_is"]},
                    "skirt_m": m["parameters"]["skirt_m"]}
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
        for t in json.loads((base / "terrain-tiles.json").read_text()):
            rel = f"{int(t['z'])}/{int(t['x'])}/{int(t['y'])}.png"
            idx.files[rel] = (base / "terrain" / rel, "image/png", t["sha256"])
        extents = [c["extent"] for c in m.get("counties", {}).values()]
        idx.info = {"available": True, "tiles": "/v1/3d/terrain/{z}/{x}/{y}.png", "tile_size": 256,
                    "encoding": "terrarium", "min_zoom": m["min_zoom"], "max_zoom": m["max_zoom"],
                    "tile_scheme": m.get("tile_scheme"), "surface": m.get("surface"),
                    "vertical_datum": next((c["grid"].get("vertical_datum") for c in m.get("counties", {}).values()),
                                           None),
                    "bounds": ([min(e[0] for e in extents), min(e[1] for e in extents), max(e[2] for e in extents),
                                max(e[3] for e in extents)] if extents else None),
                    "counties": {k: {"extent": c["extent"]} for k, c in sorted(m.get("counties", {}).items())}}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ConfigurationError(f"TWIN_TERRAIN_ROOT: unreadable terrain manifest ({type(exc).__name__}: {exc})") from None
    return idx


_TILE_PATH = re.compile(r"(?:tileset\.json|[a-z]{1,20}/tileset\.json|[a-z]{1,20}/tiles/r[0-3]{0,24}\.glb)\Z")


def _serve(idx: _Index, key: str, request: Request, what: str):
    entry = idx.files.get(key)
    if entry is None:
        raise ApiError(404, "not_found", f"No such {what}")
    path, media, etag = entry
    headers = {"ETag": f'"{etag}"'}
    if request.headers.get("if-none-match", "").strip() in (f'"{etag}"', f'W/"{etag}"'):
        return Response(status_code=304, headers=headers)
    if not path.is_file():
        # listed in the manifest but gone from disk: the output was damaged after it was published
        raise ApiError(503, "content_unavailable", f"The {what} is listed but not present on this server")
    return FileResponse(path, media_type=media, headers=headers)


def register(app, settings, responses=None) -> None:
    tiles = _load_tiles(settings.tiles3d_root, settings.production)
    terrain = _load_terrain(settings.terrain_root)
    app.state.tiles3d, app.state.terrain = tiles, terrain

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
        return _serve(tiles, path, request, "tile")

    @app.get("/v1/3d/terrain/{z}/{x}/{y}.png", tags=["3d"], responses=responses, summary="A terrain tile (Terrarium PNG)")
    def terrain_tile(z: int, x: int, y: int, request: Request, p: Principal = Depends(authenticate)):
        if not terrain.info["available"] or not (0 <= z <= 22 and 0 <= x < 2 ** z and 0 <= y < 2 ** z):
            raise ApiError(404, "not_found", "No such terrain tile")
        return _serve(terrain, f"{z}/{x}/{y}.png", request, "terrain tile")
