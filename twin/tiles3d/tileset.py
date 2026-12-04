"""3D Tiles 1.1 tileset JSON for a county (a tree of GLB tiles) and for the root (one external tileset per county).

  * bounding volumes are `region`s (radians, metres) that enclose the tile's content AND its children;
  * `refine` is REPLACE: an inner tile is a thinned-out view of its subtree and its children replace it (format /3;
    /1 and /2 refined additively, so every view also loaded all its ancestors);
  * the county tree is cut into external subtree tilesets, so a client reads only the parts its view touches;
  * `geometricError` (metres) says what is wrong when the tile is drawn INSTEAD of its children (3D Tiles 1.1
    §"Geometric error"): an inner tile is exact for the buildings it shows and leaves the others out, so its error
    is the size of the largest building it leaves out — the side of a square of that footprint's area, times
    `error_scale`. A leaf leaves nothing out: 0. It never increases from parent to child. (Formats /1, /2 used the
    tile's ground diagonal / 20, a number unrelated to what a tile leaves out: measured on the same tiles, the first
    view of the Nairobi core was refined to 32 tiles with it and to 18 with this rule.)
    The content-less root of the root tileset carries ROOT_ERROR_FACTOR times the largest county error;
  * `transform` takes the content's local east-north-up frame to ECEF. 3D Tiles composes transforms down the tree,
    so each tile stores its frame RELATIVE to the nearest ancestor that has one.
"""
from __future__ import annotations

import numpy as np

from . import DISTRIBUTION, FORMAT, geodesy


ROOT_ERROR_FACTOR = 4.0


def content_region(rec: dict) -> list:
    w, s, e, n = rec["extent"]
    return geodesy.region(w, s, e, n, rec["z"][0], rec["z"][1])


SUBTREE_MAX_TILES = 150     # a subtree of at most this many tiles is written as its own (external) tileset JSON


def county_tileset(county: str, nodes: list, records: dict, error_scale: float, extras: dict,
                   subtree_max_tiles: int = SUBTREE_MAX_TILES) -> tuple:
    """`nodes`: quadtree nodes (pre-order); `records[path]`: the journal record of each tile (may be `empty`).
    -> (county tileset JSON, {"region", "geometric_error"}, {relative uri: external subtree tileset JSON}) — or
    (None, None, {}) when the county has no content.

    The tree is cut into files: a subtree of at most `subtree_max_tiles` tiles whose parent's subtree is larger is
    written as an external tileset (`subtree-<path>.json`, beside the county's `tileset.json`) and referenced by a tile whose content IS that tileset (3D Tiles 1.1 §"External tilesets"). A client then reads the county's top levels and the
    one or two subtrees its view touches, not a megabyte of JSON describing the whole county.
    """
    asset = {"version": "1.1", "extras": dict(extras, county=county, format=FORMAT, distribution=DISTRIBUTION)}
    subtrees: dict = {}

    def build(node, parent_abs, parent_size):
        rec = records[node.path]
        has_content = not rec.get("empty")
        abs_m = geodesy.from_column_major(rec["transform"]) if has_content else parent_abs
        kids = [k for k in (build(c, abs_m, node.subtree_tiles) for c in node.children) if k is not None]
        regions = ([content_region(rec)] if has_content else []) + [k["boundingVolume"]["region"] for k in kids]
        if not regions:
            return None
        reg = geodesy.region_union(regions)
        tile = {"boundingVolume": {"region": reg},
                "geometricError": round(error_scale * float(np.sqrt(node.omitted_area_m2)), 3) if kids else 0.0}
        if has_content:
            rel = abs_m if parent_abs is None else np.linalg.solve(parent_abs, abs_m)
            tile["transform"] = geodesy.column_major(rel)
            tile["content"] = {"uri": rec["uri"]}
        if kids:
            tile["children"] = kids
        if kids and parent_size is not None and node.subtree_tiles <= subtree_max_tiles < parent_size:
            uri = f"subtree-{node.path}.json"         # beside tileset.json: tile content URIs stay "tiles/<path>.glb"
            tile["refine"] = "REPLACE"
            subtrees[uri] = {"asset": dict(asset, tilesetVersion=f"{extras['processing_run_id']}:{county}:{node.path}"),
                             "geometricError": tile["geometricError"], "root": tile}
            # the tile that stands for the subtree in its parent: same volume and error, the tileset as its content;
            # the subtree root's transform stays relative to the parent's frame, as 3D Tiles composes it
            return {"boundingVolume": {"region": reg}, "geometricError": tile["geometricError"], "content": {"uri": uri}}
        return tile

    root = build(nodes[0], None, None) if nodes else None
    if root is None:
        return None, None, {}
    root["refine"] = "REPLACE"
    top_error = root["geometricError"]
    doc = {"asset": dict(asset, tilesetVersion=f"{extras['processing_run_id']}:{county}"),
           "geometricError": top_error, "root": root}
    return doc, {"region": root["boundingVolume"]["region"], "geometric_error": top_error}, subtrees


def root_tileset(counties: dict, extras: dict) -> dict:
    """`counties`: name -> {"region", "geometric_error"} of each county that has content."""
    children = [{"boundingVolume": {"region": c["region"]}, "geometricError": c["geometric_error"],
                 "content": {"uri": f"{name}/tileset.json"}} for name, c in sorted(counties.items())]
    # The root has no content of its own: its error is what is missing when NOTHING is drawn, so it is larger than
    # any county's and the root is refined (the county roots — each county's largest buildings — appear) from
    # further away than the county roots themselves are refined.
    top = round(ROOT_ERROR_FACTOR * max(c["geometric_error"] for c in counties.values()), 3)
    return {"asset": {"version": "1.1", "tilesetVersion": extras["processing_run_id"],
                      "extras": dict(extras, format=FORMAT, distribution=DISTRIBUTION)},
            "geometricError": top,
            "root": {"boundingVolume": {"region": geodesy.region_union(c["region"] for c in counties.values())},
                     "geometricError": top, "refine": "REPLACE", "children": children}}


def walk(tile: dict, parent=None, parent_abs=None):
    """Yield (tile, parent tile, absolute transform or None) for every tile of a tileset tree."""
    abs_m = parent_abs
    if "transform" in tile:
        m = geodesy.from_column_major(tile["transform"])
        abs_m = m if parent_abs is None else parent_abs @ m
    yield tile, parent, abs_m
    for child in tile.get("children", []):
        yield from walk(child, tile, abs_m)
