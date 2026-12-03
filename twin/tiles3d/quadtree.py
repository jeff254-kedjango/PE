"""Spatial partition of a county's buildings into a quadtree of tiles (additive refinement).

A node with at most `max_per_tile` buildings is a leaf and holds them all. Otherwise it keeps its `parent_keep`
LARGEST buildings (footprint area, then candidate id) — what is worth drawing from far away — and hands the rest to
its four quadrants (0 = south-west, 1 = south-east, 2 = north-west, 3 = north-east of the node's bounds). Every
building is in exactly one tile; a tile never has more than `max_per_tile` buildings (02 §7.2: <= 5,000).
The plan is a pure function of (centroids, areas, ids, parameters): the same inventory gives the same tiles.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

MAX_DEPTH = 22


@dataclass
class Node:
    path: str
    bounds: tuple            # west, south, east, north (degrees) — the quadrant, not the content extent
    members: np.ndarray      # indices into the county arrays, ascending by candidate id
    children: list = field(default_factory=list)
    tile_no: int = -1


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

    def make(path, b, members, depth):
        node = Node(path, b, members)
        node.tile_no = len(out)
        out.append(node)
        if len(members) <= max_per_tile:
            return node
        if depth >= MAX_DEPTH or (b[2] - b[0] <= 0 and b[3] - b[1] <= 0):
            # coincident centroids that cannot be separated: chain tiles of max_per_tile (never an oversized tile)
            order = members[np.argsort(rank[members], kind="stable")]
            node.members = np.sort(order[:max_per_tile])
            node.children.append(make(path + "0", b, np.sort(order[max_per_tile:]), depth + 1))
            return node
        keep_sel = np.argsort(rank[members], kind="stable")[:parent_keep]
        mask = np.zeros(len(members), dtype=bool)
        mask[keep_sel] = True
        node.members = members[mask]
        rest = members[~mask]
        mx, my = 0.5 * (b[0] + b[2]), 0.5 * (b[1] + b[3])
        quad = (lon[rest] >= mx).astype(np.int64) + 2 * (lat[rest] >= my).astype(np.int64)
        qb = ((b[0], b[1], mx, my), (mx, b[1], b[2], my), (b[0], my, mx, b[3]), (mx, my, b[2], b[3]))
        for q in range(4):
            sub = rest[quad == q]
            if len(sub):
                node.children.append(make(path + str(q), qb[q], sub, depth + 1))
        return node

    make("r", bounds, np.arange(n, dtype=np.int64), 0)
    return out
