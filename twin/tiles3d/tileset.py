"""3D Tiles 1.1 tileset JSON for a county (a tree of GLB tiles) and for the root (one external tileset per county).

  * bounding volumes are `region`s (radians, metres) that enclose the tile's content AND its children;
  * `refine` is ADD: a parent's buildings stay when its children load (each building is in exactly one tile);
  * `geometricError` (metres) is the ground diagonal of what the tile's subtree covers divided by `error_divisor`
    for a tile with children, 0 for a leaf; it never increases from parent to child. The content-less root of the
    root tileset carries ROOT_ERROR_FACTOR times the largest county error;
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


def county_tileset(county: str, nodes: list, records: dict, error_divisor: float, extras: dict) -> tuple[dict, dict]:
    """`nodes`: quadtree nodes (pre-order); `records[path]`: the journal record of each tile (may be `empty`).
    -> (tileset JSON, {"region", "geometric_error"}) — or (None, None) when the county has no content."""
    def build(node, parent_abs):
        rec = records[node.path]
        has_content = not rec.get("empty")
        abs_m = geodesy.from_column_major(rec["transform"]) if has_content else parent_abs
        kids = [k for k in (build(c, abs_m) for c in node.children) if k is not None]
        regions = ([content_region(rec)] if has_content else []) + [k["boundingVolume"]["region"] for k in kids]
        if not regions:
            return None
        reg = geodesy.region_union(regions)
        tile = {"boundingVolume": {"region": reg},
                "geometricError": round(geodesy.region_diagonal_m(reg) / error_divisor, 3) if kids else 0.0}
        if has_content:
            rel = abs_m if parent_abs is None else np.linalg.solve(parent_abs, abs_m)
            tile["transform"] = geodesy.column_major(rel)
            tile["content"] = {"uri": rec["uri"]}
        if kids:
            tile["children"] = kids
        return tile

    root = build(nodes[0], None) if nodes else None
    if root is None:
        return None, None
    root["refine"] = "ADD"
    top_error = max(root["geometricError"],
                    round(geodesy.region_diagonal_m(root["boundingVolume"]["region"]) / error_divisor, 3))
    doc = {"asset": {"version": "1.1", "tilesetVersion": f"{extras['processing_run_id']}:{county}",
                     "extras": dict(extras, county=county, format=FORMAT, distribution=DISTRIBUTION)},
           "geometricError": top_error, "root": root}
    return doc, {"region": root["boundingVolume"]["region"], "geometric_error": top_error}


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
                     "geometricError": top, "refine": "ADD", "children": children}}


def walk(tile: dict, parent=None, parent_abs=None):
    """Yield (tile, parent tile, absolute transform or None) for every tile of a tileset tree."""
    abs_m = parent_abs
    if "transform" in tile:
        m = geodesy.from_column_major(tile["transform"])
        abs_m = m if parent_abs is None else parent_abs @ m
    yield tile, parent, abs_m
    for child in tile.get("children", []):
        yield from walk(child, tile, abs_m)
