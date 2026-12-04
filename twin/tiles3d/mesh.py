"""LoD1 prisms: footprint rings -> a triangle mesh (roof + walls) in a tile-local frame, as stored in a GLB.

Frame. A tile has an origin (lon, lat, h). Local coordinates are east/north/up metres at that origin, computed
through ECEF (no map projection). The GLB stores glTF axes: x = east, y = up, z = -north (a rotation, so winding is
preserved); 3D Tiles runtimes turn y-up content to z-up and apply the tile transform.

Vertices (format /3). Every ring vertex of a building gives TWO mesh vertices — one at the wall foot, one at the
roof — shared by the roof and by the two walls that meet there. No normals are stored: a prism's faces are flat, and
glTF 2.0 has a renderer compute flat normals when a primitive has none; the orientation of a face is carried by its
winding alone. (Format /2 stored a vertex per face corner with a normal: 2.5 times the vertices.)

Orientation contract — every triangle is counter-clockwise seen from outside the solid:
  * roof triangles are counter-clockwise seen from above;
  * a wall quad follows a ring edge a->b of a ring oriented exterior counter-clockwise / holes clockwise, as the
    triangles (a_foot, b_foot, b_roof) and (a_foot, b_roof, a_roof): it faces to the right of the edge, away from the
    solid. There is no floor face (the prism stands on the surface; walls go `skirt_m` below the base elevation).
Consequently no DIRECTED edge is used by two triangles (neighbours across an edge run it in opposite directions):
`directed_edge_conflicts` is the check the builder and the validator share.

Stored values first. Tile coordinates are float32. Far from the tile origin (a county's top tiles span tens of
kilometres) float32 steps by millimetres to centimetres, and rounding AFTER triangulating can turn a near-degenerate
triangle over — the class of finding the first full-scale validation reported for three Nakuru top-level tiles on
2026-12-03 (README "History"). The mesh is therefore built FROM the stored values: positions are rounded to float32
first; rings are cleaned (vertices closer than a tolerance merged, near-collinear ones dropped) and triangulated on
exactly those numbers. What the triangulation decided is what is stored; nothing can flip afterwards.
"""
from __future__ import annotations

import numpy as np

from . import earcut, geodesy

MIN_TOLERANCE_M = 0.005        # vertices closer than this are one vertex; flatter corners than this are no corner
QUANTUM_FACTOR = 4.0           # ... or 4 float32 steps at the tile's largest coordinate, whichever is larger
MIN_AREA_M2 = 1e-3             # a footprint part smaller than this cannot be drawn
AREA_REL_TOL = 1e-6            # triangulated area must equal the ring area to this relative tolerance
TO_GLTF = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, -1.0, 0.0]])    # rows: (east, north, up) -> (x, y, z)


def _clean_ring(idx, X, Y, tol):
    """Drop the closing duplicate, vertices within `tol` of their predecessor and vertices within `tol` of the
    chord of their neighbours (spikes included). Returns the kept indices (possibly fewer than 3)."""
    tol2 = tol * tol
    out = []
    for i in idx:
        if out:
            j = out[-1]
            if (X[i] - X[j]) ** 2 + (Y[i] - Y[j]) ** 2 <= tol2:
                continue
        out.append(i)
    while len(out) > 1 and (X[out[0]] - X[out[-1]]) ** 2 + (Y[out[0]] - Y[out[-1]]) ** 2 <= tol2:
        out.pop()
    changed = True
    while changed and len(out) >= 3:
        changed = False
        n = len(out)
        k = 0
        while k < len(out) and len(out) >= 3:
            n = len(out)
            a, b, c = out[k - 1], out[k], out[(k + 1) % n]
            acx, acy = X[c] - X[a], Y[c] - Y[a]
            abx, aby = X[b] - X[a], Y[b] - Y[a]
            ac2 = acx * acx + acy * acy
            if ac2 <= tol2:
                drop = True                                   # a spike: a -> b -> back to a
            else:
                cross = acx * aby - acy * abx
                t = (abx * acx + aby * acy) / ac2
                drop = cross * cross <= tol2 * ac2 and -1e-9 <= t <= 1.0 + 1e-9
                if not drop and cross * cross <= tol2 * ac2:
                    drop = True                               # b beyond the chord on its line: also a spike
            if drop:
                del out[k]
                changed = True
            else:
                k += 1
    return out


class Mesh:
    """Arrays of one tile, in glTF axes, plus what was done to get them."""
    __slots__ = ("positions", "feature_ids", "indices", "kept", "not_drawn", "stats")


def directed_edge_conflicts(indices) -> np.ndarray:
    """Indices of the triangles that use a directed edge another triangle uses too (or repeat a vertex). In a
    consistently oriented surface there is none: two faces that share an edge run it in opposite directions."""
    t = np.asarray(indices, dtype=np.int64).reshape(-1, 3)
    if not len(t):
        return np.zeros(0, dtype=np.int64)
    n = int(t.max()) + 1
    keys = np.concatenate([t[:, 0] * n + t[:, 1], t[:, 1] * n + t[:, 2], t[:, 2] * n + t[:, 0]])
    owner = np.tile(np.arange(len(t)), 3)
    order = np.argsort(keys, kind="stable")
    sk = keys[order]
    dup = np.zeros(len(sk), dtype=bool)
    same = sk[1:] == sk[:-1]
    dup[1:] |= same
    dup[:-1] |= same
    bad = set(owner[order][dup].tolist())
    bad.update(np.nonzero((t[:, 0] == t[:, 1]) | (t[:, 1] == t[:, 2]) | (t[:, 0] == t[:, 2]))[0].tolist())
    return np.array(sorted(bad), dtype=np.int64)


def build(geoms, z_bottom, z_top, origin, min_tolerance_m: float = MIN_TOLERANCE_M) -> Mesh:
    """`geoms[f]` = list of polygons of feature f, each a list of rings (exterior first) of (n, 2) lon/lat arrays.
    `z_bottom[f]`, `z_top[f]` = heights of the wall foot and of the roof. `origin` = (lon, lat, h) of the tile frame.

    Features that cannot be drawn are listed in `not_drawn` as (feature index, reason); `kept` lists the others in
    order and `feature_ids` number them 0..len(kept)-1.
    """
    lon0, lat0, h0 = origin
    e_axis, n_axis, u_axis = geodesy.enu_axes(lon0, lat0)
    rot = np.stack([e_axis, n_axis, u_axis])                  # rows: ECEF -> local ENU
    origin_ecef = geodesy.geodetic_to_ecef(lon0, lat0, h0)

    # ---- every ring vertex of the tile, once: its stored (float32, glTF axes) position at the foot and at the roof --
    ring_tab = []                                             # (feature, polygon, ring, start, end)
    chunks, feat_of = [], []
    pos = 0
    for f, polys in enumerate(geoms):
        for p, rings in enumerate(polys):
            for r, ring in enumerate(rings):
                chunks.append(ring)
                ring_tab.append((f, p, r, pos, pos + len(ring)))
                feat_of.append(np.full(len(ring), f, dtype=np.int64))
                pos += len(ring)
    stats = {"vertices_merged_or_collinear": 0, "holes_dropped": 0, "parts_dropped": 0, "tolerance_m": float(min_tolerance_m)}
    mesh = Mesh()
    mesh.stats = stats
    not_drawn: dict[int, str] = {}
    if pos == 0:
        return _empty(mesh, geoms, not_drawn)
    lonlat = np.concatenate(chunks)
    vfeat = np.concatenate(feat_of)
    lon_r, lat_r = np.radians(lonlat[:, 0]), np.radians(lonlat[:, 1])
    up = np.stack([np.cos(lat_r) * np.cos(lon_r), np.cos(lat_r) * np.sin(lon_r), np.sin(lat_r)], axis=1) @ rot.T
    p0 = (geodesy.geodetic_to_ecef(lonlat[:, 0], lonlat[:, 1], 0.0) - origin_ecef) @ rot.T
    zb = np.asarray(z_bottom, dtype=np.float64)[vfeat]
    zt = np.asarray(z_top, dtype=np.float64)[vfeat]
    foot32 = ((p0 + zb[:, None] * up) @ TO_GLTF.T).astype(np.float32)
    roof32 = ((p0 + zt[:, None] * up) @ TO_GLTF.T).astype(np.float32)
    reach = float(max(np.abs(foot32).max(), np.abs(roof32).max()))
    quantum = float(np.spacing(np.float32(reach)))
    tol = max(float(min_tolerance_m), QUANTUM_FACTOR * quantum)
    stats["tolerance_m"], stats["float32_step_m"] = tol, quantum
    # the plane everything is decided in: east / north of the STORED roof vertices (float32 values, exact in float64)
    X = roof32[:, 0].astype(np.float64).tolist()
    Y = (-roof32[:, 2].astype(np.float64)).tolist()

    by_feature: dict[int, list] = {}
    for row in ring_tab:
        by_feature.setdefault(row[0], []).append(row)
    drawn, src_all, fid_all, idx_all = [], [], [], []
    n_vert = 0
    for f in range(len(geoms)):
        f_tris, f_edges, reason = [], [], "no_usable_ring"
        polys: dict[int, list] = {}
        for row in by_feature.get(f, []):
            polys.setdefault(row[1], []).append(row)
        for prows in polys.values():
            rings = []
            for (_f, _p, r, s, e) in prows:
                kept = _clean_ring(range(s, e), X, Y, tol)
                stats["vertices_merged_or_collinear"] += (e - s) - len(kept) - (1 if e - s > 1 else 0)
                small = len(kept) < 3 or abs(earcut.ring_area2(X, Y, kept)) * 0.5 < MIN_AREA_M2
                if r == 0:
                    if small:
                        rings = None
                        reason = "degenerate_footprint_part"
                        break
                    rings.append(kept if earcut.ring_area2(X, Y, kept) > 0 else kept[::-1])
                elif small:
                    stats["holes_dropped"] += 1
                else:
                    rings.append(kept if earcut.ring_area2(X, Y, kept) < 0 else kept[::-1])
            if rings is None:
                stats["parts_dropped"] += 1
                continue
            tris = earcut.triangulate(X, Y, rings[0], rings[1:])
            want = sum(earcut.ring_area2(X, Y, r) for r in rings)            # holes are negative
            got = sum((X[b] - X[a]) * (Y[c] - Y[a]) - (X[c] - X[a]) * (Y[b] - Y[a]) for a, b, c in tris)
            if not tris or abs(got - want) > max(AREA_REL_TOL * abs(want), 1e-6):
                stats["parts_dropped"] += 1
                reason = "triangulation_failed"
                continue
            f_tris.extend(tris)
            for ring in rings:
                f_edges.extend(zip(ring, ring[1:] + ring[:1]))
        if not f_tris:
            not_drawn[f] = reason
            continue
        # mesh vertices of the feature: (foot, roof) per ring vertex, in ring order — plain Python on small rings
        local = {}
        for a, _b in f_edges:
            if a not in local:
                local[a] = len(local)
        base = n_vert
        f_idx = []
        for a, b, c in f_tris:                                   # roof: the roof vertices, counter-clockwise from above
            f_idx.append((base + 2 * local[a] + 1, base + 2 * local[b] + 1, base + 2 * local[c] + 1))
        for a, b in f_edges:                                     # walls: (a_foot, b_foot, b_roof), (a_foot, b_roof, a_roof)
            ia, ib = base + 2 * local[a], base + 2 * local[b]
            f_idx.append((ia, ib, ib + 1))
            f_idx.append((ia, ib + 1, ia + 1))
        seen = set()
        consistent = True
        for a, b, c in f_idx:
            for edge in ((a, b), (b, c), (c, a)):
                if edge in seen or edge[0] == edge[1]:
                    consistent = False
                seen.add(edge)
        if not consistent:
            # overlapping triangles of a ring that crosses itself below the area tolerance: not a consistent surface
            not_drawn[f] = "triangulation_inconsistent"
            continue
        src_all.extend(local.keys())
        fid_all.extend([len(drawn)] * (2 * len(local)))
        idx_all.extend(f_idx)
        n_vert += 2 * len(local)
        drawn.append(f)
    if not drawn:
        return _empty(mesh, geoms, not_drawn)
    src = np.asarray(src_all, dtype=np.int64)
    verts = np.empty((2 * len(src), 3), dtype=np.float32)
    verts[0::2], verts[1::2] = foot32[src], roof32[src]
    mesh.positions = np.ascontiguousarray(verts)
    mesh.feature_ids = np.repeat(np.asarray(fid_all[0::2], dtype=np.float32), 2)
    mesh.indices = np.ascontiguousarray(np.asarray(idx_all, dtype=np.uint32).reshape(-1, 3))
    mesh.kept = drawn
    mesh.not_drawn = sorted(not_drawn.items())
    return mesh


def _empty(mesh, geoms, not_drawn):
    for f in range(len(geoms)):
        not_drawn.setdefault(f, "no_usable_ring")
    mesh.positions = np.zeros((0, 3), np.float32)
    mesh.feature_ids = np.zeros((0,), np.float32)
    mesh.indices = np.zeros((0, 3), np.uint32)
    mesh.kept, mesh.not_drawn = [], sorted(not_drawn.items())
    return mesh


def triangle_measures(positions, indices):
    """Per triangle, from the STORED float32 values (arithmetic in float64): twice its area vector (the geometric
    normal by the counter-clockwise rule, not normalised) and its smallest altitude in metres."""
    p = np.asarray(positions, dtype=np.float64)
    t = np.asarray(indices, dtype=np.int64).reshape(-1, 3)
    a, b, c = p[t[:, 0]], p[t[:, 1]], p[t[:, 2]]
    g = np.cross(b - a, c - a)
    area2 = np.linalg.norm(g, axis=1)
    longest = np.sqrt(np.maximum(np.maximum(((b - a) ** 2).sum(1), ((c - b) ** 2).sum(1)), ((a - c) ** 2).sum(1)))
    return g, np.divide(area2, longest, out=np.zeros_like(area2), where=longest > 0)
