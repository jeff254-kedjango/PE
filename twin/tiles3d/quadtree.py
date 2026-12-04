"""Spatial partition of a county's buildings into a quadtree of tiles, for REPLACE refinement (format /3).

A node whose area holds at most `max_per_tile` buildings is a LEAF and its tile holds them all. Otherwise the node's
tile holds the `parent_keep` LARGEST buildings of its area (footprint area, then candidate id) — what is worth
drawing from far away — and its four quadrants (0 = south-west, 1 = south-east, 2 = north-west, 3 = north-east of the
node's bounds) partition ALL the buildings of the area again, those `parent_keep` included.

So: the leaves together hold every building exactly once; an inner tile is a thinned-out view of its subtree; and a
renderer that refines a tile REPLACES it by its children. What an inner tile gets wrong is exactly the buildings it
leaves out: `omitted_area_m2`, the footprint area of the largest of them, is what its geometric error is made of
(tileset.py). It never grows from a tile to its child: a building a child leaves out is one its parent left out. A view therefore loads the tiles it shows and none of
their ancestors (with additive refinement — formats /1, /2 — every ancestor's 1,000 buildings came along too).
No tile has more than `max_per_tile` buildings (02 §7.2: <= 5,000). The plan is a pure function of (centroids, areas,
ids, parameters): the same inventory gives the same tiles.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

MAX_DEPTH = 22


@dataclass
class Node:
    path: str
    bounds: tuple            # west, south, east, north (degrees) — the quadrant, not the content extent
    members: np.ndarray      # indices into the county arrays drawn by this tile, ascending by candidate id
    leaf: bool = True
    children: list = field(default_factory=list)
    tile_no: int = -1
    subtree_tiles: int = 1   # tiles in the subtree, this one included
    omitted_area_m2: float = 0.0   # footprint area of the largest building of the area that this tile leaves out


def plan(lon, lat, area, ids, max_per_tile: int, parent_keep: int) -> list:
    """-> nodes in depth-first pre-order (tile_no = position). `ids` must be sorted ascending and unique."""
    lon = np.asarray(lon, dtype=np.float64)
    lat = np.asarray(lat, dtype=np.float64)
    area = np.asarray(area, dtype=np.float64)
    if not (0 < parent_keep <= max_per_tile):
        raise ValueError("need 0 < parent_keep <= max_per_tile")
    n = len(lon)
    if n == 0:
        return []
    # rank by (area descending, id ascending): `ids` ascending makes a stable sort on -area exactly that
    rank = np.empty(n, dtype=np.int64)
    rank[np.argsort(-area, kind="stable")] = np.arange(n)
    bounds = (float(lon.min()), float(lat.min()), float(lon.max()), float(lat.max()))
    out: list = []

    def make(path, b, everything, depth):
        node = Node(path, b, everything)
        node.tile_no = len(out)
        out.append(node)
        if len(everything) <= max_per_tile:
            return node                                          # a leaf: all the buildings of its area
        node.leaf = False
        order = np.argsort(rank[everything], kind="stable")
        node.members = np.sort(everything[order[:parent_keep]])
        node.omitted_area_m2 = float(area[everything[order[parent_keep]]])     # the largest it does not show
        if depth >= MAX_DEPTH or (b[2] - b[0] <= 0 and b[3] - b[1] <= 0):
            # centroids that no quadrant can separate: split by candidate id instead (never an oversized tile)
            parts = [everything[k:k + max_per_tile] for k in range(0, len(everything), max_per_tile)]
            for q, sub in enumerate(parts[:4] if len(parts) <= 4 else
                                    [np.concatenate(parts[k::4]) for k in range(4)]):
                node.children.append(make(path + str(q), b, np.sort(sub), MAX_DEPTH if len(parts) <= 4 else depth + 1))
        else:
            mx, my = 0.5 * (b[0] + b[2]), 0.5 * (b[1] + b[3])
            quad = (lon[everything] >= mx).astype(np.int64) + 2 * (lat[everything] >= my).astype(np.int64)
            qb = ((b[0], b[1], mx, my), (mx, b[1], b[2], my), (b[0], my, mx, b[3]), (mx, my, b[2], b[3]))
            for q in range(4):
                sub = everything[quad == q]
                if len(sub):
                    node.children.append(make(path + str(q), qb[q], sub, depth + 1))
        node.subtree_tiles = 1 + sum(c.subtree_tiles for c in node.children)
        return node

    make("r", bounds, np.arange(n, dtype=np.int64), 0)
    return out


def leaves(nodes: list) -> list:
    return [n for n in nodes if n.leaf]
