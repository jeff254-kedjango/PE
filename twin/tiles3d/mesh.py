"""LoD1 prisms: footprint rings -> a triangle mesh (roof + walls) in a tile-local frame, as stored in a GLB.

Frame. A tile has an origin (lon, lat, h). Local coordinates are east/north/up metres at that origin, computed
through ECEF (no map projection). The GLB stores glTF axes: x = east, y = up, z = -north (a rotation, so winding is
preserved); 3D Tiles runtimes turn y-up content to z-up and apply the tile transform.

Orientation contract — every triangle is counter-clockwise seen from outside the solid:
  * roof triangles are counter-clockwise seen from above, normal = local up;
  * a wall quad follows a ring edge a->b of a ring oriented exterior counter-clockwise / holes clockwise, with
    vertices (a_bottom, b_bottom, b_top, a_top): its normal points to the right of the edge, away from the solid.
There is no floor face (the prism stands on the surface; walls go `skirt_m` below the base elevation).

float32 and slivers. Tile coordinates are stored as float32. Far from the tile origin (a county root tile spans
tens of kilometres) the spacing of float32 values reaches millimetres to centimetres, and rounding can turn a
near-degenerate triangle over, so that it winds against its normal — the class of finding the first full-scale
validation reported for three Nakuru root-level tiles on 2026-12-03 (README "History"). The mesh is therefore
finished on the STORED values: vertices closer than a tolerance are merged and near-collinear vertices dropped before
triangulation, and after rounding every triangle is re-measured; one whose altitude is below the tolerance is removed
(and counted), and a building that still has a triangle against its normal is not drawn at all (and reported).
"""
from __future__ import annotations

import numpy as np

from . import earcut, geodesy

MIN_TOLERANCE_M = 0.005        # vertices closer than this are one vertex; flatter corners than this are no corner
QUANTUM_FACTOR = 4.0           # ... or 4 float32 steps at the tile's largest coordinate, whichever is larger
MIN_AREA_M2 = 1e-3             # a footprint part smaller than this cannot be drawn
AREA_REL_TOL = 1e-6            # triangulated area must equal the ring area to this relative tolerance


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
    __slots__ = ("positions", "normals", "feature_ids", "indices", "kept", "not_drawn", "stats")


def build(geoms, z_bottom, z_top, origin, min_tolerance_m: float = MIN_TOLERANCE_M) -> Mesh:
    """`geoms[f]` = list of polygons of feature f, each a list of rings (exterior first) of (n, 2) lon/lat arrays.
    `z_bottom[f]`, `z_top[f]` = heights of the wall foot and of the roof. `origin` = (lon, lat, h) of the tile frame.

    Features that cannot be drawn are listed in `not_drawn` as (feature index, reason); `kept` lists the others in
    order and `feature_ids` number them 0..len(kept)-1.
    """
    n_feat = len(geoms)
    excluded: dict[int, str] = {}
    for _ in range(4):
        mesh = _build_once(geoms, z_bottom, z_top, origin, min_tolerance_m, excluded)
        if not mesh.stats.pop("_newly_excluded"):
            return mesh
    raise AssertionError(f"mesh did not settle for a tile of {n_feat} features")     # pragma: no cover


def _build_once(geoms, z_bottom, z_top, origin, min_tol, excluded) -> Mesh:
    lon0, lat0, h0 = origin
    e_axis, n_axis, u_axis = geodesy.enu_axes(lon0, lat0)
    rot = np.stack([e_axis, n_axis, u_axis])                  # rows: ECEF -> local ENU
    origin_ecef = geodesy.geodetic_to_ecef(lon0, lat0, h0)

    # ---- every ring vertex of the tile, once: local position on the ellipsoid (h = 0) and local up -------------
    ring_tab = []                                             # (feature, polygon, ring, start, end)
    chunks = []
    pos = 0
    for f, polys in enumerate(geoms):
        if f in excluded:
            continue
        for p, rings in enumerate(polys):
            for r, ring in enumerate(rings):
                chunks.append(ring)
                ring_tab.append((f, p, r, pos, pos + len(ring)))
                pos += len(ring)
    stats = {"vertices_merged_or_collinear": 0, "holes_dropped": 0, "parts_dropped": 0, "sliver_triangles_removed": 0,
             "tolerance_m": float(min_tol)}
    mesh = Mesh()
    mesh.stats = stats
    not_drawn = dict(excluded)
    if pos == 0:
        return _empty(mesh, geoms, not_drawn)
    lonlat = np.concatenate(chunks) if chunks else np.zeros((0, 2))
    lon_r, lat_r = np.radians(lonlat[:, 0]), np.radians(lonlat[:, 1])
    up_ecef = np.stack([np.cos(lat_r) * np.cos(lon_r), np.cos(lat_r) * np.sin(lon_r), np.sin(lat_r)], axis=1)
    p0 = (geodesy.geodetic_to_ecef(lonlat[:, 0], lonlat[:, 1], 0.0) - origin_ecef) @ rot.T
    up = up_ecef @ rot.T
    zb = np.asarray(z_bottom, dtype=np.float64)
    zt = np.asarray(z_top, dtype=np.float64)
    reach = float(np.abs(p0).max()) + float(max(np.abs(zb).max(), np.abs(zt).max()))
    quantum = float(np.spacing(np.float32(reach)))
    tol = max(float(min_tol), QUANTUM_FACTOR * quantum)
    stats["tolerance_m"], stats["float32_step_m"] = tol, quantum
    X, Y = p0[:, 0].tolist(), p0[:, 1].tolist()

    # ---- per feature: clean rings, orient, triangulate (plain Python on small rings) ----------------------------
    roof_tris, roof_feat = [], []                             # vertex-index triples; feature per triangle
    edge_a, edge_b, edge_feat = [], [], []                    # wall edges a -> b
    by_feature: dict[int, list] = {}
    for row in ring_tab:
        by_feature.setdefault(row[0], []).append(row)
    drawn = []
    for f in range(len(geoms)):
        if f in not_drawn:
            continue
        rows = by_feature.get(f, [])
        f_tris, f_edges, reason = [], [], "no_usable_ring"
        polys: dict[int, list] = {}
        for row in rows:
            polys.setdefault(row[1], []).append(row)
        for prows in polys.values():
            rings = []
            for (_f, _p, r, s, e) in prows:
                kept = _clean_ring(range(s, e), X, Y, tol)
                stats["vertices_merged_or_collinear"] += (e - s) - len(kept) - (1 if e - s > 1 else 0)
                if r == 0:
                    if len(kept) < 3 or abs(earcut.ring_area2(X, Y, kept)) * 0.5 < MIN_AREA_M2:
                        rings = None
                        reason = "degenerate_footprint_part"
                        break
                    rings.append(kept if earcut.ring_area2(X, Y, kept) > 0 else kept[::-1])
                elif len(kept) < 3 or abs(earcut.ring_area2(X, Y, kept)) * 0.5 < MIN_AREA_M2:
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
        drawn.append(f)
        roof_tris.extend(f_tris)
        roof_feat.extend([f] * len(f_tris))
        for a, b in f_edges:
            edge_a.append(a)
            edge_b.append(b)
            edge_feat.append(f)
    if not drawn:
        return _empty(mesh, geoms, not_drawn)

    # ---- assemble (vectorised): roof vertices are per (feature, ring vertex); walls are 4 vertices per edge --------
    tri = np.asarray(roof_tris, dtype=np.int64)
    tri_feat = np.asarray(roof_feat, dtype=np.int64)
    used, inverse = np.unique(tri.reshape(-1), return_inverse=True)
    vert_feat = np.empty(len(used), dtype=np.int64)
    vert_feat[inverse] = np.repeat(tri_feat, 3)
    roof_pos = p0[used] + zt[vert_feat][:, None] * up[used]
    roof_nrm = up[used]
    roof_idx = inverse.reshape(-1, 3)

    ea, eb, ef = np.asarray(edge_a), np.asarray(edge_b), np.asarray(edge_feat, dtype=np.int64)
    a_bot = p0[ea] + zb[ef][:, None] * up[ea]
    b_bot = p0[eb] + zb[ef][:, None] * up[eb]
    b_top = p0[eb] + zt[ef][:, None] * up[eb]
    a_top = p0[ea] + zt[ef][:, None] * up[ea]
    wall_pos = np.stack([a_bot, b_bot, b_top, a_top], axis=1).reshape(-1, 3)
    wn = np.cross(b_bot - a_bot, a_top - a_bot)
    wn /= np.maximum(np.linalg.norm(wn, axis=1, keepdims=True), 1e-300)
    wall_nrm = np.repeat(wn, 4, axis=0)
    base = len(roof_pos) + 4 * np.arange(len(ea), dtype=np.int64)
    wall_idx = np.stack([base, base + 1, base + 2, base, base + 2, base + 3], axis=1).reshape(-1, 3)

    pos_enu = np.concatenate([roof_pos, wall_pos])
    nrm_enu = np.concatenate([roof_nrm, wall_nrm])
    vfeat = np.concatenate([vert_feat, np.repeat(ef, 4)])
    idx = np.concatenate([roof_idx, wall_idx])
    tfeat = np.concatenate([tri_feat, np.repeat(ef, 2)])
    # glTF axes (x east, y up, z -north), float32 as stored
    positions = np.stack([pos_enu[:, 0], pos_enu[:, 2], -pos_enu[:, 1]], axis=1).astype(np.float32)
    normals = np.stack([nrm_enu[:, 0], nrm_enu[:, 2], -nrm_enu[:, 1]], axis=1)
    normals = (normals / np.linalg.norm(normals, axis=1, keepdims=True)).astype(np.float32)

    # ---- finish on the stored values: remove slivers, refuse anything that winds against its normal -----------------
    altitude, facing = measure(positions, normals, idx)
    sliver = altitude < tol
    against = (~sliver) & (facing <= 0.0)
    newly = sorted(set(tfeat[against].tolist()))
    if newly:
        for f in newly:
            excluded[f] = "winding_unresolved_after_rounding"
        mesh.stats["_newly_excluded"] = True
        return mesh
    stats["sliver_triangles_removed"] = int(sliver.sum())
    idx, tfeat = idx[~sliver], tfeat[~sliver]

    # order vertices and triangles by feature (contiguous ranges per building), renumber features 0..n-1
    order_of = {f: k for k, f in enumerate(drawn)}
    remap = np.full(len(geoms), -1, dtype=np.int64)
    for f, k in order_of.items():
        remap[f] = k
    vorder = np.argsort(remap[vfeat], kind="stable")
    new_index = np.empty(len(vorder), dtype=np.int64)
    new_index[vorder] = np.arange(len(vorder))
    torder = np.argsort(remap[tfeat], kind="stable")
    mesh.positions = np.ascontiguousarray(positions[vorder])
    mesh.normals = np.ascontiguousarray(normals[vorder])
    mesh.feature_ids = remap[vfeat][vorder].astype(np.float32)
    mesh.indices = np.ascontiguousarray(new_index[idx[torder]].astype(np.uint32))
    mesh.kept = drawn
    mesh.not_drawn = sorted(not_drawn.items())
    stats["_newly_excluded"] = False
    return mesh


def _empty(mesh, geoms, not_drawn):
    for f in range(len(geoms)):
        not_drawn.setdefault(f, "no_usable_ring")
    mesh.positions = np.zeros((0, 3), np.float32)
    mesh.normals = np.zeros((0, 3), np.float32)
    mesh.feature_ids = np.zeros((0,), np.float32)
    mesh.indices = np.zeros((0, 3), np.uint32)
    mesh.kept, mesh.not_drawn = [], sorted(not_drawn.items())
    mesh.stats["_newly_excluded"] = False
    return mesh


def measure(positions, normals, indices):
    """Per triangle, from the STORED float32 values (arithmetic in float64): its smallest altitude in metres, and
    the cosine between its geometric normal (counter-clockwise rule) and the mean of its vertex normals.
    A triangle "winds against its normal" when that cosine is not positive. Used by the builder and the validator."""
    p = np.asarray(positions, dtype=np.float64)
    n = np.asarray(normals, dtype=np.float64)
    t = np.asarray(indices, dtype=np.int64).reshape(-1, 3)
    a, b, c = p[t[:, 0]], p[t[:, 1]], p[t[:, 2]]
    g = np.cross(b - a, c - a)
    area2 = np.linalg.norm(g, axis=1)
    longest = np.sqrt(np.maximum(np.maximum(((b - a) ** 2).sum(1), ((c - b) ** 2).sum(1)), ((a - c) ** 2).sum(1)))
    altitude = np.divide(area2, longest, out=np.zeros_like(area2), where=longest > 0)
    vn = n[t[:, 0]] + n[t[:, 1]] + n[t[:, 2]]
    vl = np.linalg.norm(vn, axis=1)
    dot = (g * vn).sum(1)
    facing = np.divide(dot, area2 * vl, out=np.zeros_like(dot), where=(area2 > 0) & (vl > 0))
    return altitude, facing
